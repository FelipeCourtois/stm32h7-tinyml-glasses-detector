"""Simulate the device image path on dataset images, without optics.

    1024x1024 dataset image
        -> area-average downscale to 240x240   (sensor and ISP integration)
        -> RGB565 by truncation                (the DCMI pixel format)
        -> placed in a 320x240 frame at the crop position
        -> preprocess_faithful()               (the firmware resize, bit-exact)
        -> int8 network input

This isolates the cost of the device colour depth and resize from everything
a real camera adds (focus, exposure, noise, distance).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

import config


def sensor_downscale(path: Path, size: int = config.CROP_SIZE) -> np.ndarray:
    """Area average (PIL BOX): each output pixel integrates its input region."""
    return np.asarray(Image.open(path).convert("RGB").resize((size, size), Image.BOX),
                      dtype=np.uint8)


def to_rgb565(rgb888: np.ndarray) -> np.ndarray:
    """Truncate to RGB565, as the sensor output format does."""
    r5 = (rgb888[..., 0] >> 3).astype(np.uint16)
    g6 = (rgb888[..., 1] >> 2).astype(np.uint16)
    b5 = (rgb888[..., 2] >> 3).astype(np.uint16)
    return (r5 << 11) | (g6 << 5) | b5


def as_device_frame(rgb565_crop: np.ndarray) -> np.ndarray:
    """Place the 240x240 square in a 320x240 frame at the firmware crop offset."""
    frame = np.zeros((config.FRAME_H, config.FRAME_W), dtype=np.uint16)
    frame[:, config.CROP_X_OFF:config.CROP_X_OFF + config.CROP_SIZE] = rgb565_crop
    return frame


def simulated_frame(path: Path) -> np.ndarray:
    """The 320x240 RGB565 frame the device would see for a dataset image."""
    return as_device_frame(to_rgb565(sensor_downscale(path)))
