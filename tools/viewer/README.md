# Stream viewer

Desktop tool (PyQt5) that reads the USB CDC stream of the firmware in its default
mode (`APP_MODE=2`) and shows, in real time:

- the camera frame (2x), with the 240x240 crop that actually reaches the network,
- the decision (`GLASSES` / `NO GLASSES`) and the probability of the *no glasses*
  class on a 0-1 bar with the 0.5 threshold,
- preprocessing time, inference time and frames per second.

It is also the data-collection tool used for the on-device experiments: every saved
frame carries the device's own inference result, so host-side analysis can later be
checked against what the microcontroller computed.

## Wire protocol

One packet per inference, 153,612 bytes:

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 B | Magic ASCII `FRAM` |
| 4 | 4 B | Frame size, little-endian uint32 (`153600`) |
| 8 | 1 B | int8 raw network output |
| 9 | 1 B | uint8 = `raw_output + 128` |
| 10 | 1 B | uint8 preprocessing time (ms) |
| 11 | 1 B | uint8 inference time (ms) |
| 12 | 153,600 B | RGB565 little-endian, 320 x 240 |

The probability is dequantized from byte 8 with the output parameters of the model
(scale 1/256, zero point -128): `P = (raw_output + 128) / 256`. The firmware decides
*no glasses* when `P >= 0.5`, that is, `raw_output >= 0`.

## Capturing frames

Choose an output folder, then **Save frame** (or <kbd>Space</kbd>, which is ignored
while a text field has focus). Each press writes:

- `frame_<YYYYmmdd_HHMMSS_mmm>.png` at the native 320x240. The RGB565 to RGB888
  expansion replicates high bits into low ones, so the original RGB565 values are
  recovered exactly (`r8 >> 3`, `g8 >> 2`): the PNG is a lossless container.
- one row of `capture_log.csv`:

| Column | Meaning |
|---|---|
| `timestamp`, `filename` | when and which file |
| `raw_output` | int8 from the network, the reference device value |
| `prob_byte`, `probability` | header byte 9 and the dequantized probability |
| `label` | decision taken by the firmware |
| `preprocess_ms`, `inference_ms` | device timing (whole milliseconds) |
| `print_id` | printed sheet, join key with `data/evaluation/print_set_manifest.csv` |
| `true_label` | ground truth typed by the operator (`glasses`, `no_glasses`, `n/a`) |
| `media` | `printed`, `screen`, `person` |
| `distance_cm`, `lux` | the experimental factors |
| `subject_id` | anonymous id for sessions with people |
| `frame_kind` | `sample`, `burst`, `control`, `discard` |
| `notes` | free text, e.g. the reason for a discard |

`print_id` advances automatically every N `sample` frames (default 5), so a session
of 30 sheets needs no typing. Other frame kinds are logged but do not advance it.
Discarded frames are kept and marked, never deleted.

## Install and run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python viewer.py
```

Pick the board's port (macOS `/dev/cu.usbmodem*`, Linux `/dev/ttyACM*`, Windows
`COMx`) and connect. The firmware's own USB device (VID 0x0483, PID 0x5740) is
preselected; the ST-LINK port carries the UART log, not the frame stream. The CDC
baud rate is ignored by USB.

On Linux, add yourself to `dialout` if opening the port fails with *Permission
denied*. On Debian/Ubuntu, PyQt5 may need the XCB libraries
(`libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 libxcb-render-util0
libxcb-shape0 libxcb-xinerama0 libxkbcommon-x11-0 libxcb-cursor0`).

The serial reader runs in its own `QThread` and hands parsed frames to the UI thread
through a Qt signal, so the window stays responsive if the USB endpoint stalls.
