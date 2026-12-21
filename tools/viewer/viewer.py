"""
viewer.py — Live USB CDC stream viewer for the Glasses Detector firmware.

The STM32H743 firmware pushes one binary packet per inference over the
USB virtual COM port. Packet layout (153612 bytes total):

    Offset  Size    Field
    ------  ------  ----------------------------------------------------
     0       4      Magic ASCII "FRAM"  (0x46 0x52 0x41 0x4D)
     4       4      Frame size, little-endian uint32   (153600)
     8       1      int8 raw network output
     9       1      uint8 probability byte — measured to be (raw_output + 128)
    10       1      uint8 = preprocess time in ms
    11       1      uint8 = inference time in ms
    12   153600     RGB565 little-endian, 320 x 240 pixels

Probability comes from byte 8, dequantised with the model's own output
parameters (scale 1/256, zero_point -128), not from byte 9 divided by 255.

Classification rule (matches firmware label_):
    probability  < 0.5  →  "wearing_glasses"
    probability >= 0.5  →  "no_glasses"

Run with:   python viewer.py
"""

from __future__ import annotations

import csv
import os
import re
import sys
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

import numpy as np
import serial
import serial.tools.list_ports
from PyQt5.QtCore import QRectF, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QImage, QKeySequence, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QShortcut,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

# ─── Protocol constants ────────────────────────────────────────────────────────
MAGIC = b"FRAM"
HEADER_SIZE = 12
FRAME_W = 320
FRAME_H = 240
FRAME_BYTES = FRAME_W * FRAME_H * 2  # RGB565 → 153600
PACKET_SIZE = HEADER_SIZE + FRAME_BYTES  # 153612

# ─── Preprocessing geometry ────────────────────────────────────────────────────
# These MUST mirror firmware/Core/Inc/preprocess.h. Only the pixels inside the
# crop rectangle ever reach the network; the side bands are discarded on device.
CROP_SIZE = 240                          # PP_CROP_SIZE
CROP_X_OFF = (FRAME_W - CROP_SIZE) // 2  # PP_CROP_X_OFF = 40
CROP_Y_OFF = 0                           # PP_CROP_Y_OFF
MODEL_SIZE = 160                         # PP_MODEL_SIZE (the 160x160 model is flashed)

# ─── Output dequantisation ─────────────────────────────────────────────────────
# Read from the deployed .tflite, not assumed: the output tensor carries
# scale = 1/256 and zero_point = -128 (same in the 96 and the 160 model), so
# P = (raw_output + 128) / 256.
#
# Header byte 9 is (raw_output + 128) exactly, so the older `byte9 / 255` was
# systematically ~0.4% high. It never changed a label — both rules reduce to
# raw_output >= 0 — but the campaign analyses P itself, so the bias is worth
# removing. Update these two constants if the deployed model is regenerated.
OUT_SCALE = 0.00390625
OUT_ZERO = -128

# ─── Tunables ──────────────────────────────────────────────────────────────────
SERIAL_BAUDRATE = 921_600            # CDC ignores baud but most tools want this
SERIAL_READ_TIMEOUT = 0.5            # seconds — short, so disconnect is felt fast
DISPLAY_UPSCALE = 2                  # 320x240 → 640x480 (same window box as before)
FPS_WINDOW = 10                      # frames in the moving-average window
STALE_AFTER_S = 2.0                  # no frame for this long → warn, block saving
CAPTURE_LOG = "capture_log.csv"      # sidecar written next to the saved frames

# ─── Display ───────────────────────────────────────────────────────────────────
# P is the probability of the *no glasses* class; the firmware decides
# "no glasses" when P >= 0.5 (raw_output >= 0).
THRESHOLD = 0.5
# Class colours, the same as the result figures (with / without glasses).
COLOR_WITH = "#2a78d6"
COLOR_WITHOUT = "#eb6834"
# On-screen text only. The CSV keeps the English label values, which the
# analysis scripts read.
LABEL_TEXT = {"wearing_glasses": "GLASSES", "no_glasses": "NO GLASSES"}
# The firmware's USB CDC device (usbd_desc.c): STMicroelectronics VID 0x0483,
# PID 0x5740 "STM32 Virtual ComPort". The ST-LINK's own serial port carries the
# USART text, not the frame stream, so it must not be preselected.
STREAM_VID_PID = (0x0483, 0x5740)
# One family that exists on each platform: a missing family in the stylesheet
# makes Qt scan every installed font for a substitute and print a warning.
MONO_FONT = {"win32": "Consolas", "darwin": "Menlo"}.get(sys.platform, "DejaVu Sans Mono")
CAPTURE_LOG_FIELDS = [
    "timestamp",
    "filename",
    "raw_output",     # int8 straight from the network — the canonical device value
    "prob_byte",      # header byte 9, verbatim, before any host-side division
    "probability",    # (raw_output + 128) / 256 — proper dequantisation
    "label",
    "preprocess_ms",
    "inference_ms",
    # ── Experiment metadata, typed by the operator ────────────────────────────
    # Appended after the device fields so the original column order survives.
    # print_id is the join key against data/evaluation/print_set_manifest.csv: without
    # it the paired design collapses into two independent groups, which needs
    # roughly four times the sample size for the same statistical power.
    "print_id",
    "true_label",
    "media",
    "distance_cm",
    "lux",
    "subject_id",
    "frame_kind",
    "notes",
]

# Fixed vocabularies — free text here would fragment into synonyms that no join
# can recover ("printed", "Printed", "paper"). See docs/experiments.md.
TRUE_LABELS = ["glasses", "no_glasses", "n/a"]
MEDIA_KINDS = ["printed", "screen", "person"]
FRAME_KINDS = ["sample", "burst", "control", "discard"]


def _log(msg: str) -> None:
    """Print a timestamped message to stdout."""
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def _num(value: float, decimals: int) -> str:
    """Format a number for the on-screen panel."""
    return f"{value:.{decimals}f}"


# ──────────────────────────────────────────────────────────────────────────────
# Decoding
# ──────────────────────────────────────────────────────────────────────────────
def decode_rgb565(frame_bytes: bytes) -> QImage:
    """Convert a little-endian RGB565 buffer to a Qt RGB888 QImage.

    The firmware writes pixels as the camera scans them out: two bytes per
    pixel, low byte first, packed row-major in a 320x240 frame.

    The 5/6/5 → 8/8/8 expansion below replicates the high bits into the low
    ones, which is *injective*: ``r8 >> 3`` and ``g8 >> 2`` recover the
    original 5- and 6-bit fields exactly, because the shifted copies never
    overlap. A PNG written from this image is therefore a lossless container
    for the device's RGB565 frame — which is what makes saving PNG (rather
    than a raw .bin) acceptable for data collection.

    Args:
        frame_bytes: Exactly :data:`FRAME_BYTES` bytes of RGB565 data.

    Returns:
        A :class:`QImage` in ``Format_RGB888``. The underlying numpy buffer
        is kept alive on the returned object via :func:`QImage.copy`.
    """
    if len(frame_bytes) != FRAME_BYTES:
        raise ValueError(f"frame buffer must be {FRAME_BYTES} bytes, got {len(frame_bytes)}")

    # Reinterpret as little-endian uint16. Reshape to (H, W).
    px = np.frombuffer(frame_bytes, dtype="<u2").reshape(FRAME_H, FRAME_W)

    # Extract 5/6/5 channels, then expand to 8 bits each by replicating the
    # most-significant bits into the low bits (standard upscale that maps
    # 0x1F → 0xFF and 0x00 → 0x00 monotonically).
    r5 = ((px >> 11) & 0x1F).astype(np.uint8)
    g6 = ((px >> 5)  & 0x3F).astype(np.uint8)
    b5 = ( px        & 0x1F).astype(np.uint8)

    r8 = (r5 << 3) | (r5 >> 2)
    g8 = (g6 << 2) | (g6 >> 4)
    b8 = (b5 << 3) | (b5 >> 2)

    rgb = np.ascontiguousarray(np.dstack((r8, g8, b8)))  # (H, W, 3) uint8

    img = QImage(rgb.data, FRAME_W, FRAME_H, FRAME_W * 3, QImage.Format_RGB888)
    # .copy() detaches from the temporary numpy buffer so it survives GC.
    return img.copy()


def render_display(img: QImage, show_crop: bool) -> QPixmap:
    """Build the on-screen pixmap: upscale, then optionally mark the crop.

    The overlay exists because the firmware feeds the network a 240x240
    centre crop (see :data:`CROP_X_OFF`): the 40-pixel bands on either side
    are thrown away on device, so framing a face against the full 320x240
    preview is guesswork. Dimming the discarded region makes the effective
    field of view unambiguous.

    This is a *display-only* transform. The image handed to
    :meth:`StreamViewer._save_current_frame` is the untouched 320x240 frame,
    so no overlay pixel can ever reach a saved file.

    Args:
        img: The decoded 320x240 frame, unscaled and unannotated.
        show_crop: Whether to draw the crop overlay.

    Returns:
        A pixmap of ``FRAME_W * DISPLAY_UPSCALE`` by ``FRAME_H * DISPLAY_UPSCALE``.
    """
    scaled = img.scaled(
        FRAME_W * DISPLAY_UPSCALE,
        FRAME_H * DISPLAY_UPSCALE,
        Qt.KeepAspectRatio,
        Qt.FastTransformation,
    )
    pixmap = QPixmap.fromImage(scaled)
    if not show_crop:
        return pixmap

    x0 = CROP_X_OFF * DISPLAY_UPSCALE
    y0 = CROP_Y_OFF * DISPLAY_UPSCALE
    side = CROP_SIZE * DISPLAY_UPSCALE

    painter = QPainter(pixmap)
    try:
        # Dim everything the network never sees.
        discarded = QColor(0, 0, 0, 150)
        painter.fillRect(0, 0, x0, pixmap.height(), discarded)
        painter.fillRect(x0 + side, 0, pixmap.width() - x0 - side, pixmap.height(), discarded)
        painter.fillRect(x0, 0, side, y0, discarded)
        painter.fillRect(x0, y0 + side, side, pixmap.height() - y0 - side, discarded)

        pen = QPen(QColor("#ffc107"))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(x0, y0, side - 1, side - 1)
    finally:
        painter.end()

    return pixmap


# ──────────────────────────────────────────────────────────────────────────────
# Frame metadata container
# ──────────────────────────────────────────────────────────────────────────────
@dataclass
class FrameInfo:
    """Decoded payload of one inference packet."""

    raw_output: int          # int8, range [-128, 127] — canonical device value
    prob_byte: int           # header byte 9, verbatim
    preprocess_ms: int       # 0 … 255
    inference_ms: int        # 0 … 255

    @property
    def probability(self) -> float:
        """Dequantise the network output: P = (raw - zero_point) * scale."""
        return (self.raw_output - OUT_ZERO) * OUT_SCALE

    @property
    def label(self) -> str:
        return "wearing_glasses" if self.probability < 0.5 else "no_glasses"


# ──────────────────────────────────────────────────────────────────────────────
# Serial reader thread
# ──────────────────────────────────────────────────────────────────────────────
class SerialReader(QThread):
    """Background thread that owns the serial port and emits parsed frames.

    Uses byte-stream resync: any bytes that are not part of a valid packet
    (e.g. UART debug printouts that share the wire, leftover garbage on
    first open, or a torn read) are discarded until ``MAGIC`` is found.

    Signals:
        frame_received(bytes, object): emitted once per validated packet.
            The ``bytes`` argument carries the raw :data:`FRAME_BYTES` RGB565
            buffer; the second argument is a :class:`FrameInfo`.
        error(str): emitted when the port cannot be opened or read.
        disconnected(): emitted after the reader exits cleanly, so the
            UI can update its state.
    """

    frame_received = pyqtSignal(bytes, object)
    error = pyqtSignal(str)
    disconnected = pyqtSignal()

    def __init__(self, port: str, parent=None) -> None:
        super().__init__(parent)
        self._port_name = port
        self._stop = False
        self._ser: Optional[serial.Serial] = None

    # ------------------------------------------------------------------ stop
    def stop(self) -> None:
        """Request the read loop to exit and close the port."""
        self._stop = True

    # ------------------------------------------------------------------ run
    def run(self) -> None:  # noqa: C901  — the loop is naturally branchy
        try:
            self._ser = serial.Serial(
                self._port_name,
                baudrate=SERIAL_BAUDRATE,
                timeout=SERIAL_READ_TIMEOUT,
            )
        except (serial.SerialException, OSError) as exc:
            self.error.emit(f"Could not open {self._port_name}: {exc}")
            self.disconnected.emit()
            return

        _log(f"opened {self._port_name}")
        buf = bytearray()

        try:
            while not self._stop:
                # Pull whatever the OS has buffered, with a small floor so
                # we make progress even if the serial driver returns zero.
                try:
                    chunk = self._ser.read(max(1, self._ser.in_waiting or 1))
                except (serial.SerialException, OSError) as exc:
                    self.error.emit(f"Serial port read failed: {exc}")
                    break

                if chunk:
                    buf.extend(chunk)

                # Try to extract as many complete packets as we can from buf.
                while True:
                    # 1. Find the next magic. If absent, keep only the last
                    #    3 bytes (a partial magic) and break out for more I/O.
                    idx = buf.find(MAGIC)
                    if idx < 0:
                        if len(buf) > 3:
                            del buf[:-3]
                        break

                    # 2. Drop everything before the magic — that's either
                    #    log spam or post-resync garbage.
                    if idx > 0:
                        _log(f"resync: dropped {idx} byte(s) before magic")
                        del buf[:idx]

                    # 3. Need the full packet to proceed.
                    if len(buf) < PACKET_SIZE:
                        break

                    packet = bytes(buf[:PACKET_SIZE])

                    # 4. Sanity-check the frame size field. If wrong, the
                    #    magic was a coincidence inside payload data; drop
                    #    one byte and resync.
                    frame_size = int.from_bytes(packet[4:8], "little")
                    if frame_size != FRAME_BYTES:
                        _log(f"bad frame_size={frame_size}, resyncing")
                        del buf[0]
                        continue

                    # 5. Parse header + payload and emit.
                    raw_out = int.from_bytes(packet[8:9], "little", signed=True)
                    prob_255 = packet[9]
                    pp_ms = packet[10]
                    inf_ms = packet[11]

                    info = FrameInfo(
                        raw_output=raw_out,
                        prob_byte=prob_255,
                        preprocess_ms=pp_ms,
                        inference_ms=inf_ms,
                    )
                    frame = packet[HEADER_SIZE:PACKET_SIZE]
                    self.frame_received.emit(frame, info)

                    del buf[:PACKET_SIZE]

        finally:
            try:
                if self._ser is not None:
                    self._ser.close()
            except Exception:
                pass
            _log(f"closed {self._port_name}")
            self.disconnected.emit()


# ──────────────────────────────────────────────────────────────────────────────
# Main window
# ──────────────────────────────────────────────────────────────────────────────
STYLESHEET = f"""
QMainWindow, QWidget {{ background-color: #1e1e1e; color: #e0e0e0; }}
QLabel {{ color: #e0e0e0; }}
QLabel#title {{ font-size: 16pt; font-weight: 600; }}
QLabel#sectionHeader {{ font-size: 10pt; color: #a0a0a0; padding-top: 6px; }}
QLabel#statusOk     {{ color: #4caf50; font-weight: 600; }}
QLabel#statusWarn   {{ color: #ffc107; font-weight: 600; }}
QLabel#statusBad    {{ color: #e53935; font-weight: 600; }}
QLabel#labelWith    {{ color: {COLOR_WITH}; font-size: 22pt; font-weight: 700; }}
QLabel#labelWithout {{ color: {COLOR_WITHOUT}; font-size: 22pt; font-weight: 700; }}
QLabel#labelIdle    {{ color: #6a6a6a; font-size: 22pt; font-weight: 700; }}
QLabel#probText     {{ color: #c8c8c8; }}
QLabel#cameraView   {{ background-color: #000; border: 1px solid #303030; }}
QLabel#statValue    {{ color: #ffffff; font-family: '{MONO_FONT}'; }}
QPushButton {{
    background-color: #2d2d2d; color: #e0e0e0;
    border: 1px solid #3a3a3a; padding: 6px 12px; border-radius: 3px;
}}
QPushButton:hover    {{ background-color: #0078d4; border-color: #0078d4; color: white; }}
QPushButton:pressed  {{ background-color: #005a9e; }}
QPushButton:disabled {{ background-color: #252525; color: #6a6a6a; border-color: #303030; }}
QComboBox {{
    background-color: #2d2d2d; color: #e0e0e0;
    border: 1px solid #3a3a3a; padding: 4px 8px; border-radius: 3px;
}}
QComboBox:hover {{ border-color: #0078d4; }}
QComboBox QAbstractItemView {{
    background-color: #2d2d2d; color: #e0e0e0;
    selection-background-color: #0078d4;
}}
"""


class ProbabilityBar(QWidget):
    """Probability of the *no glasses* class on a 0–1 track.

    Replaces a QProgressBar that ran 0…1000 with the format ``"%v ‰"``: the
    per-mille sign reads as a percent sign at a glance, so P = 0.5 looked like
    "500 %". Its chunk also carried a fixed green→yellow→blue gradient, which
    Qt stretches over the filled part only, so the colour never meant anything
    — and the blue end, at P = 1, was the colour of the *with glasses* label.

    Here the fill takes the colour of the decided class, a dashed tick marks
    the 0.5 threshold, and the ends of the scale say which class they mean.
    The number itself is shown by a label next to the bar, with three decimals.
    """

    TRACK_H = 18
    SCALE_H = 16

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._p: Optional[float] = None
        self.setMinimumHeight(self.TRACK_H + self.SCALE_H + 8)

    def set_probability(self, p: Optional[float]) -> None:
        """Show ``p`` (clamped to [0, 1]), or an empty track for ``None``."""
        self._p = None if p is None else min(max(p, 0.0), 1.0)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 — Qt signature
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            track = QRectF(1.5, 5.5, self.width() - 3.0, self.TRACK_H)

            painter.setPen(QPen(QColor("#3a3a3a"), 1))
            painter.setBrush(QColor("#2a2a2a"))
            painter.drawRoundedRect(track, 3, 3)

            if self._p is not None and self._p > 0:
                fill = QRectF(track.left(), track.top(),
                              track.width() * self._p, track.height())
                color = COLOR_WITHOUT if self._p >= THRESHOLD else COLOR_WITH
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(color))
                painter.drawRoundedRect(fill, 3, 3)

            x = track.left() + track.width() * THRESHOLD
            painter.setPen(QPen(QColor("#ffffff"), 1.6, Qt.DashLine))
            painter.drawLine(int(x), int(track.top() - 4), int(x), int(track.bottom() + 3))

            font = painter.font()
            font.setPointSizeF(max(font.pointSizeF() * 0.85, 7.0))
            painter.setFont(font)
            painter.setPen(QColor("#a0a0a0"))
            scale = QRectF(track.left(), track.bottom() + 3, track.width(), self.SCALE_H)
            painter.drawText(scale, Qt.AlignLeft | Qt.AlignTop, "0  glasses")
            painter.drawText(scale, Qt.AlignHCenter | Qt.AlignTop,
                             f"threshold {_num(THRESHOLD, 1)}")
            painter.drawText(scale, Qt.AlignRight | Qt.AlignTop, "no glasses  1")
        finally:
            painter.end()


class StreamViewer(QMainWindow):
    """Top-level window: camera preview + inference info panel."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Glasses Detector · stream viewer")
        self.resize(1024, 800)

        self._reader: Optional[SerialReader] = None
        self._device: Optional[str] = None
        # Arrival time of the last frame (or of the connection, before the
        # first one) — drives the "no frames" warning.
        self._last_frame_time: Optional[float] = None
        self._frames_since_connect = 0
        self._stale = False
        self._frame_count = 0
        self._frame_times: deque[float] = deque(maxlen=FPS_WINDOW)
        # The pristine 320x240 frame — this is what gets saved. Never the
        # display pixmap, which carries the upscale and the crop overlay.
        self._last_image: Optional[QImage] = None
        self._last_info: Optional[FrameInfo] = None
        self._out_dir: Optional[str] = None
        self._saved_count = 0
        # Frames saved since the print_id last advanced — drives auto-advance.
        self._group_count = 0

        self._build_ui()
        self._refresh_ports()

        self._stale_timer = QTimer(self)
        self._stale_timer.setInterval(500)
        self._stale_timer.timeout.connect(self._check_stale)
        self._stale_timer.start()

    # ───────────────────────────────────────────────────────────── UI build
    def _build_ui(self) -> None:
        central = QWidget(self)
        root = QHBoxLayout(central)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(16)

        # --- Left column: camera preview ----------------------------------
        self.camera_view = QLabel()
        self.camera_view.setObjectName("cameraView")
        self.camera_view.setFixedSize(FRAME_W * DISPLAY_UPSCALE, FRAME_H * DISPLAY_UPSCALE)
        self.camera_view.setAlignment(Qt.AlignCenter)
        self.camera_view.setText("waiting for frames…")
        # Clicking the live image is the operator's way of taking focus out of a
        # text field so SPACE saves again instead of typing a space. A QLabel
        # takes no focus by default, so the gesture would silently do nothing.
        self.camera_view.setFocusPolicy(Qt.ClickFocus)
        root.addWidget(self.camera_view, 0)

        # --- Right column: info / controls --------------------------------
        right = QVBoxLayout()
        # Tight: the right column now carries the metadata form as well, and it
        # has to stay inside a 900-px-tall laptop screen.
        right.setSpacing(5)

        title = QLabel("Glasses Detector")
        title.setObjectName("title")
        right.addWidget(title)

        # Port selector
        right.addWidget(self._section_header("CONNECTION"))
        self.port_combo = QComboBox()
        right.addWidget(self.port_combo)

        row = QHBoxLayout()
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self._refresh_ports)
        row.addWidget(self.refresh_btn)
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.clicked.connect(self._toggle_connection)
        row.addWidget(self.connect_btn)
        right.addLayout(row)

        self.status_label = QLabel("Disconnected")
        self.status_label.setObjectName("statusBad")
        right.addWidget(self.status_label)

        # View options
        right.addWidget(self._section_header("VIEW"))
        self.crop_check = QCheckBox("Show the 240×240 crop (what the network sees)")
        self.crop_check.setChecked(True)
        self.crop_check.stateChanged.connect(self._redraw_last_frame)
        right.addWidget(self.crop_check)

        # Classification
        right.addWidget(self._section_header("CLASSIFICATION"))
        self.class_label = QLabel("—")
        self.class_label.setAlignment(Qt.AlignCenter)
        self.class_label.setObjectName("labelIdle")
        right.addWidget(self.class_label)

        self.prob_bar = ProbabilityBar()
        right.addWidget(self.prob_bar)

        self.prob_value_label = QLabel("Probability of the no-glasses class: —")
        self.prob_value_label.setObjectName("probText")
        self.prob_value_label.setAlignment(Qt.AlignCenter)
        right.addWidget(self.prob_value_label)

        # Stats
        right.addWidget(self._section_header("STATISTICS"))
        self.fps_label    = self._stat_row(right, "Frames per second:")
        self.pp_label     = self._stat_row(right, "Preprocessing:")
        self.inf_label    = self._stat_row(right, "Inference:")
        self.raw_label    = self._stat_row(right, "Raw output (int8):")
        self.count_label  = self._stat_row(right, "Frames received:")

        right.addStretch(1)

        # Capture — the collection path. Saves the exact 320x240 frame plus a
        # CSV row carrying the device's own inference result, so host-side
        # analysis can later be checked against P_device.
        right.addWidget(self._section_header("CAPTURE"))
        self.outdir_btn = QPushButton("Output folder…")
        self.outdir_btn.clicked.connect(self._choose_out_dir)
        right.addWidget(self.outdir_btn)

        self.outdir_label = QLabel("(not set)")
        self.outdir_label.setWordWrap(True)
        right.addWidget(self.outdir_label)

        # Experiment metadata. Typed once per condition, written on every save.
        # Recording it here rather than transcribing it afterwards is the whole
        # point: a missing field is discovered at analysis time, when the bench
        # is already dismantled, and costs the entire collection.
        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)

        self.print_id_edit = QLineEdit("P001")
        # Typing an id by hand restarts the group; otherwise the counter would
        # advance mid-sheet and split one sheet's frames across two ids.
        self.print_id_edit.textEdited.connect(self._reset_group)
        self.true_label_combo = QComboBox()
        self.true_label_combo.addItems(TRUE_LABELS)
        self.media_combo = QComboBox()
        self.media_combo.addItems(MEDIA_KINDS)
        self.frame_kind_combo = QComboBox()
        self.frame_kind_combo.addItems(FRAME_KINDS)
        self.distance_edit = QLineEdit()
        self.distance_edit.setPlaceholderText("cm")
        self.lux_edit = QLineEdit()
        self.lux_edit.setPlaceholderText("lux")
        self.subject_edit = QLineEdit()
        self.subject_edit.setPlaceholderText("S01")
        self.notes_edit = QLineEdit()
        self.notes_edit.setPlaceholderText("notes / reason for discard")

        # Two field pairs per row — eight fields stacked vertically would push
        # the Save button off a laptop screen.
        fields = [
            ("print_id", self.print_id_edit),
            ("label", self.true_label_combo),
            ("media", self.media_combo),
            ("kind", self.frame_kind_combo),
            ("distance", self.distance_edit),
            ("lux", self.lux_edit),
            ("subject", self.subject_edit),
            ("notes", self.notes_edit),
        ]
        for i, (name, widget) in enumerate(fields):
            row, col = divmod(i, 2)
            grid.addWidget(QLabel(name), row, col * 2)
            grid.addWidget(widget, row, col * 2 + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        right.addLayout(grid)

        # Auto-advance turns 30 sheets x 5 frames into 150 keypresses and zero
        # typing. Only `sample` frames count towards the group, so the control
        # and burst blocks can be captured without touching this checkbox.
        auto_row = QHBoxLayout()
        self.autoadvance_check = QCheckBox("advance print_id every")
        self.autoadvance_check.setChecked(True)
        auto_row.addWidget(self.autoadvance_check)
        self.group_size_spin = QSpinBox()
        self.group_size_spin.setRange(1, 99)
        self.group_size_spin.setValue(5)
        auto_row.addWidget(self.group_size_spin)
        auto_row.addWidget(QLabel("frames"))
        auto_row.addStretch(1)
        right.addLayout(auto_row)

        self.saved_label = self._stat_row(right, "Frames saved:")
        self.saved_label.setText("0")

        self.save_btn = QPushButton("Save frame  (Space)")
        self.save_btn.clicked.connect(self._save_current_frame)
        self.save_btn.setEnabled(False)
        right.addWidget(self.save_btn)

        # Space is the ergonomic path: during collection both hands are busy
        # holding a print at a measured distance. It routes through a guard
        # because the metadata fields above are text inputs — without it, typing
        # a space inside "notes" would silently save a frame.
        self._save_shortcut = QShortcut(QKeySequence(Qt.Key_Space), self)
        self._save_shortcut.activated.connect(self._on_save_shortcut)

        root.addLayout(right, 1)
        self.setCentralWidget(central)

    @staticmethod
    def _section_header(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("sectionHeader")
        return lbl

    @staticmethod
    def _set_role(widget: QWidget, name: str) -> None:
        """Change a widget's object name and restyle only that widget.

        The old code re-applied the whole stylesheet to the window on every
        frame for the label colour to follow, which re-polished every widget,
        text fields included, several times a second.
        """
        if widget.objectName() == name:
            return
        widget.setObjectName(name)
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    @staticmethod
    def _stat_row(parent_layout: QVBoxLayout, name: str) -> QLabel:
        row = QHBoxLayout()
        name_lbl = QLabel(name)
        value_lbl = QLabel("—")
        value_lbl.setObjectName("statValue")
        value_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(name_lbl)
        row.addStretch(1)
        row.addWidget(value_lbl)
        parent_layout.addLayout(row)
        return value_lbl

    # ─────────────────────────────────────────────────── port management
    def _refresh_ports(self) -> None:
        """Repopulate the port dropdown with whatever pyserial finds."""
        current = self.port_combo.currentText()
        self.port_combo.clear()

        ports = list(serial.tools.list_ports.comports())
        if not ports:
            self.port_combo.addItem("(no serial port found)")
            self.connect_btn.setEnabled(False)
            return

        stream_idx = None
        for p in ports:
            description = f"{p.device}  —  {p.description or '?'}"
            self.port_combo.addItem(description, userData=p.device)
            if (p.vid, p.pid) == STREAM_VID_PID and stream_idx is None:
                stream_idx = self.port_combo.count() - 1

        # Restore the previous selection if still present; otherwise prefer the
        # board's own USB port over Bluetooth, debug and ST-LINK ports. The old
        # test `current in itemText(i)` matched the empty string on the first
        # call, so whatever port came first was selected.
        restored = False
        if current:
            for i in range(self.port_combo.count()):
                if self.port_combo.itemText(i) == current:
                    self.port_combo.setCurrentIndex(i)
                    restored = True
                    break
        if not restored and stream_idx is not None:
            self.port_combo.setCurrentIndex(stream_idx)

        self.connect_btn.setEnabled(True)

    # ─────────────────────────────────────────────────── connect/disconnect
    def _toggle_connection(self) -> None:
        if self._reader is None:
            self._connect()
        else:
            self._disconnect()

    def _connect(self) -> None:
        device = self.port_combo.currentData()
        if not device:
            QMessageBox.warning(self, "No port", "No serial port selected.")
            return

        _log(f"connecting to {device}")
        self._device = device
        self._frames_since_connect = 0
        self._last_frame_time = time.monotonic()
        self._stale = False
        self._frame_times.clear()
        self._reader = SerialReader(device)
        self._reader.frame_received.connect(self._on_frame, Qt.QueuedConnection)
        self._reader.error.connect(self._on_error, Qt.QueuedConnection)
        self._reader.disconnected.connect(self._on_disconnected, Qt.QueuedConnection)
        self._reader.start()

        self.connect_btn.setText("Disconnect")
        self.port_combo.setEnabled(False)
        self.refresh_btn.setEnabled(False)
        self.status_label.setText(f"Connected to {device}, waiting for frames")
        self._set_role(self.status_label, "statusOk")

    def _disconnect(self) -> None:
        if self._reader is None:
            return
        _log("disconnect requested")
        self._reader.stop()
        # Don't .wait() forever — give it a generous slice and let the
        # disconnected signal finalize the UI state.
        self._reader.wait(2000)

    # ─────────────────────────────────────────────────── slots
    def _on_frame(self, frame_bytes: bytes, info: FrameInfo) -> None:
        # Update FPS window using arrival timestamps.
        now = time.monotonic()
        self._frame_times.append(now)
        self._frame_count += 1
        self._frames_since_connect += 1
        self._last_frame_time = now

        if len(self._frame_times) >= 2:
            span = self._frame_times[-1] - self._frame_times[0]
            fps = (len(self._frame_times) - 1) / span if span > 0 else 0.0
        else:
            fps = 0.0

        # Decode + upscale.
        try:
            img = decode_rgb565(frame_bytes)
        except ValueError as exc:
            _log(f"decode failed: {exc}")
            return

        # Keep the pristine frame for saving; the overlay lives only on screen.
        self._last_image = img
        self._last_info = info
        self.camera_view.setPixmap(render_display(img, self.crop_check.isChecked()))

        # Classification label.
        self.class_label.setText(LABEL_TEXT[info.label])
        self._set_role(self.class_label,
                       "labelWith" if info.label == "wearing_glasses" else "labelWithout")

        # Probability + bar.
        self.prob_bar.set_probability(info.probability)
        self.prob_value_label.setText(
            f"Probability of the no-glasses class: {_num(info.probability, 3)}"
        )

        # Stats.
        self.fps_label.setText(_num(fps, 1))
        self.pp_label.setText(f"{info.preprocess_ms} ms")
        self.inf_label.setText(f"{info.inference_ms} ms")
        self.raw_label.setText(f"{info.raw_output:+d}")
        self.count_label.setText(f"{self._frame_count}")

        if self._stale or self._frames_since_connect == 1:
            self._stale = False
            self.status_label.setText(f"Connected to {self._device}")
            self._set_role(self.status_label, "statusOk")
        self.save_btn.setEnabled(True)

    def _check_stale(self) -> None:
        """Warn when the stream stops, and block saving the frozen frame.

        Without this, a board reset or a wrong port left the last frame and its
        classification on screen as if live, and SPACE would save that same
        frame again under the metadata of the next sheet.
        """
        if self._reader is None or self._last_frame_time is None:
            return
        idle = time.monotonic() - self._last_frame_time
        if idle < STALE_AFTER_S:
            return
        self._stale = True
        if self._frames_since_connect == 0:
            text = (f"Connected to {self._device}, no frame received. "
                    "Check that this is the board's USB port.")
        else:
            text = f"Connected to {self._device}, no frames for {idle:.0f} s"
        self.status_label.setText(text)
        self._set_role(self.status_label, "statusWarn")
        self.fps_label.setText("—")
        self.save_btn.setEnabled(False)

    def _on_error(self, message: str) -> None:
        _log(f"ERROR: {message}")
        QMessageBox.critical(self, "Serial port error", message)

    def _on_disconnected(self) -> None:
        _log("reader thread exited")
        self._reader = None
        self._stale = False
        self.connect_btn.setText("Connect")
        self.port_combo.setEnabled(True)
        self.refresh_btn.setEnabled(True)
        self.status_label.setText("Disconnected")
        self._set_role(self.status_label, "statusBad")
        # The last image stays on screen for reference, but it can no longer be
        # saved, and its classification is cleared so it is not read as live.
        self.save_btn.setEnabled(False)
        self.class_label.setText("—")
        self._set_role(self.class_label, "labelIdle")
        self.prob_bar.set_probability(None)
        self.prob_value_label.setText("Probability of the no-glasses class: —")
        self.fps_label.setText("—")

    # ─────────────────────────────────────────────────── redraw
    def _redraw_last_frame(self) -> None:
        """Re-render the current frame after a view option changed."""
        if self._last_image is not None:
            self.camera_view.setPixmap(
                render_display(self._last_image, self.crop_check.isChecked())
            )

    # ─────────────────────────────────────────────────── capture
    def _choose_out_dir(self) -> bool:
        """Ask for the folder that will hold the frames and the CSV log."""
        path = QFileDialog.getExistingDirectory(self, "Output folder", self._out_dir or "")
        if not path:
            return False
        self._out_dir = path
        self._reset_group()
        self.outdir_label.setText(path)
        _log(f"output folder → {path}")
        return True

    def _reset_group(self, *_args) -> None:
        """Restart the auto-advance frame group (new sheet or new condition)."""
        self._group_count = 0

    def _on_save_shortcut(self) -> None:
        """Space pressed — save, unless a text field is being typed into."""
        if isinstance(QApplication.focusWidget(), (QLineEdit, QSpinBox)):
            return
        self._save_current_frame()

    @staticmethod
    def _next_print_id(current: str) -> str:
        """P001 -> P002, preserving prefix and zero padding.

        Anything without a trailing number is returned unchanged, so a free-form
        identifier never gets mangled.
        """
        match = re.match(r"^(.*?)(\d+)$", current.strip())
        if not match:
            return current
        prefix, digits = match.groups()
        return f"{prefix}{int(digits) + 1:0{len(digits)}d}"

    def _save_current_frame(self) -> None:
        """Write the exact 320x240 frame plus one row of device metadata.

        Two things matter here and neither is cosmetic:

        1. What gets written is ``self._last_image`` — the decoded frame at
           native resolution. Saving the display pixmap instead would bake in
           the 2x nearest-neighbour upscale and the crop overlay, silently
           corrupting every image in the collection.
        2. The device's own inference result travels with the image. Without
           it there is no way to tell a host/firmware preprocessing mismatch
           apart from genuine domain shift once the campaign is over.
        """
        if self._last_image is None or self._last_info is None:
            return
        # SPACE reaches this method directly, not through the button, so the
        # button's disabled state alone did not stop a save after a disconnect
        # or while the stream was frozen.
        if not self.save_btn.isEnabled():
            _log("save ignored: no live frame")
            return
        if self._out_dir is None and not self._choose_out_dir():
            return

        # The stamp resolves to milliseconds, which is not enough on its own:
        # holding SPACE down lets key auto-repeat fire two saves inside the same
        # millisecond, and the second would overwrite the first while still
        # adding its own row to the log — one frame lost, silently, with the CSV
        # claiming otherwise. Suffix on collision instead.
        stamp = datetime.now()
        base = f"frame_{stamp.strftime('%Y%m%d_%H%M%S_%f')[:-3]}"
        filename = f"{base}.png"
        path = os.path.join(self._out_dir, filename)
        dup = 0
        while os.path.exists(path):
            dup += 1
            filename = f"{base}_{dup}.png"
            path = os.path.join(self._out_dir, filename)

        if not self._last_image.save(path, "PNG"):
            QMessageBox.warning(self, "Save failed", f"Could not write {path}")
            return

        info = self._last_info
        frame_kind = self.frame_kind_combo.currentText()
        try:
            self._append_log_row(
                {
                    "timestamp": stamp.isoformat(timespec="milliseconds"),
                    "filename": filename,
                    "raw_output": info.raw_output,
                    "prob_byte": info.prob_byte,
                    "probability": f"{info.probability:.6f}",
                    "label": info.label,
                    "preprocess_ms": info.preprocess_ms,
                    "inference_ms": info.inference_ms,
                    "print_id": self.print_id_edit.text().strip(),
                    "true_label": self.true_label_combo.currentText(),
                    "media": self.media_combo.currentText(),
                    "distance_cm": self.distance_edit.text().strip(),
                    "lux": self.lux_edit.text().strip(),
                    "subject_id": self.subject_edit.text().strip(),
                    "frame_kind": frame_kind,
                    "notes": self.notes_edit.text().strip(),
                }
            )
        except OSError as exc:
            QMessageBox.warning(self, "Log failed",
                                f"The frame was saved, but writing the CSV failed: {exc}")
            return

        self._saved_count += 1
        self.saved_label.setText(f"{self._saved_count}")
        _log(
            f"saved {filename}  raw={info.raw_output:+d}  {info.label}  "
            f"print_id={self.print_id_edit.text().strip() or '—'}  kind={frame_kind}"
        )

        # Only `sample` steps the sheet counter. The other kinds are logged
        # like any frame — a discard is never deleted, because the discard rate
        # per condition is itself a result — but none of them belongs to the
        # 30-sheet sequence, so none may consume a slot:
        #   discard   a retake; consuming a slot would desynchronise the count
        #   control   a reference capture of one sheet, outside the sequence
        #   burst     many frames of one sheet, on purpose
        # Without this, capturing the opening control block would advance the
        # id off P001 and mislabel every sheet that follows, silently.
        if frame_kind != "sample":
            return
        self._group_count += 1
        if (
            self.autoadvance_check.isChecked()
            and self._group_count >= self.group_size_spin.value()
        ):
            self._group_count = 0
            self.print_id_edit.setText(self._next_print_id(self.print_id_edit.text()))

    def _append_log_row(self, row: dict) -> None:
        """Append one row to the capture log, writing the header on creation."""
        log_path = os.path.join(self._out_dir, CAPTURE_LOG)
        new_file = not os.path.exists(log_path)
        with open(log_path, "a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=CAPTURE_LOG_FIELDS)
            if new_file:
                writer.writeheader()
            writer.writerow(row)

    # ─────────────────────────────────────────────────── close
    def closeEvent(self, event) -> None:  # noqa: N802 — Qt signature
        if self._reader is not None:
            self._reader.stop()
            self._reader.wait(2000)
        super().closeEvent(event)


# ──────────────────────────────────────────────────────────────────────────────
# Entry point
# ──────────────────────────────────────────────────────────────────────────────
def main() -> int:
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLESHEET)
    # Keep the platform's UI font and only fix the size the layout was tuned
    # for. Asking for "Segoe UI" outside Windows made Qt scan every installed
    # family for a substitute at startup and print a warning.
    font = app.font()
    font.setPointSize(9 if sys.platform == "win32" else 11)
    app.setFont(font)

    window = StreamViewer()
    window.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
