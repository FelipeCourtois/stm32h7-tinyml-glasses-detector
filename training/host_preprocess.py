"""Bit-exact host replica of the firmware preprocessing (preprocess.c).

The firmware maps each output pixel to the 240x240 centre crop of the 320x240
RGB565 frame with a Q16.16 step, interpolates bilinearly with 8-bit weights
(two taps per axis, no antialiasing), expands RGB565 to RGB888 by bit
replication and subtracts 128. Replicating the integer arithmetic lets host
results be compared with the device output frame by frame.

The vertical flip is not applied here: the firmware flips the frame buffer in
place before preprocessing and before streaming it over USB, so saved frames
are already upright.
"""

from __future__ import annotations

import numpy as np

import config


def png_rgb888_to_rgb565(rgb888: np.ndarray) -> np.ndarray:
    """Recover the device RGB565 frame from the RGB888 PNG the host saved.

    The 5/6/5 -> 8/8/8 expansion replicates the high bits into the low ones, so
    dropping the low bits is its exact inverse.
    """
    r5 = (rgb888[..., 0] >> 3).astype(np.uint16)
    g6 = (rgb888[..., 1] >> 2).astype(np.uint16)
    b5 = (rgb888[..., 2] >> 3).astype(np.uint16)
    return (r5 << 11) | (g6 << 5) | b5


def rgb565_to_rgb888(pixel: np.ndarray) -> np.ndarray:
    """Bit-replication expansion, as in preprocess.c (0x1F -> 0xFF)."""
    r5 = (pixel >> 11) & 0x1F
    g6 = (pixel >> 5) & 0x3F
    b5 = pixel & 0x1F
    return np.stack([(r5 << 3) | (r5 >> 2), (g6 << 2) | (g6 >> 4), (b5 << 3) | (b5 >> 2)],
                    axis=-1).astype(np.int32)


def _taps(size: int):
    out = np.arange(size, dtype=np.int64)
    coord = out * config.scale_fp16(size)
    c0 = coord >> 16
    c1 = np.minimum(c0 + 1, config.CROP_SIZE - 1)
    frac = (coord >> 8) & 0xFF
    return c0, c1, frac


def _bilinear(p00, p10, p01, p11, frac):
    fx, fy = frac[None, :, None], frac[:, None, None]
    ifx, ify = 256 - fx, 256 - fy
    acc = p00 * ifx * ify + p10 * fx * ify + p01 * ifx * fy + p11 * fx * fy
    return acc >> 16  # the weights sum to 65536


def preprocess_faithful(frame_rgb565: np.ndarray, size: int | None = None) -> np.ndarray:
    """``preprocess_frame(..., PP_RESIZE_BILINEAR, flip_v=0)`` on the host.

    Args:
        frame_rgb565: (240, 320) uint16 frame.
        size: network input resolution (default: config.MODEL_SIZE).

    Returns:
        (size, size, 3) int8 tensor, ready for the int8 model.
    """
    assert frame_rgb565.shape == (config.FRAME_H, config.FRAME_W), frame_rgb565.shape
    size = config.MODEL_SIZE if size is None else size
    c0, c1, frac = _taps(size)
    sx0, sx1 = c0 + config.CROP_X_OFF, c1 + config.CROP_X_OFF
    sy0, sy1 = c0 + config.CROP_Y_OFF, c1 + config.CROP_Y_OFF
    px = lambda ys, xs: rgb565_to_rgb888(frame_rgb565[np.ix_(ys, xs)])  # noqa: E731
    rgb = _bilinear(px(sy0, sx0), px(sy0, sx1), px(sy1, sx0), px(sy1, sx1), frac)
    return (rgb.astype(np.int32) - 128).astype(np.int8)
