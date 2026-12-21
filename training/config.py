"""Shared configuration: input resolution, paths and the firmware geometry.

The input resolution is a design parameter of this project, so it lives in one
place. It defaults to 160 (the model flashed on the device) and can be
overridden per process with ``GD_MODEL_SIZE``:

    GD_MODEL_SIZE=96 python evaluate.py

Only the resolutions with a published ImageNet checkpoint for MobileNetV2 are
accepted. Keras does not raise for other values: it silently loads the 224x224
weights instead, which is why the list is validated here.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Resolutions with a published ImageNet checkpoint for MobileNetV2.
SUPPORTED_SIZES = (96, 128, 160, 192, 224)

#: Resolution of the model flashed on the device.
DEFAULT_SIZE = 160

#: Class folders, in the alphabetical order Keras assigns indices by.
#: Index 1 (no glasses) is the positive class: the sigmoid output is P(no glasses).
CLASS_NAMES = ("glasses", "no_glasses")

REPO_ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = REPO_ROOT / "models"
DATA_DIR = REPO_ROOT / "data"
DATASET_DIR = Path(os.environ.get("GD_DATASET_DIR", REPO_ROOT / "dataset"))
CAPTURES_DIR = Path(os.environ.get("GD_CAPTURES_DIR", REPO_ROOT / "captures"))


def resolve_size(size: int | None = None) -> int:
    """Resolution to use: explicit argument > ``GD_MODEL_SIZE`` > 160."""
    if size is None:
        size = int(os.environ.get("GD_MODEL_SIZE", DEFAULT_SIZE))
    if size not in SUPPORTED_SIZES:
        raise ValueError(f"no MobileNetV2 ImageNet checkpoint for {size}; "
                         f"use one of {SUPPORTED_SIZES}")
    return size


MODEL_SIZE = resolve_size()

# Crop geometry, mirroring firmware/Core/Inc/preprocess.h.
FRAME_W = 320
FRAME_H = 240
CROP_SIZE = 240
CROP_X_OFF = (FRAME_W - CROP_SIZE) // 2  # 40
CROP_Y_OFF = 0


def scale_fp16(size: int | None = None) -> int:
    """Downscale factor in Q16.16, computed exactly as preprocess.c does.

    160 gives 98304 (1.5); 96 gives 163840 (2.5). Factors that are not exact
    (128 gives 1.875) are truncated in the same way on both sides.
    """
    return (CROP_SIZE << 16) // resolve_size(size)


def model_paths(size: int | None = None, seed: int = 42) -> dict[str, Path]:
    """Artifacts of a trained model. Seed 42 has no suffix."""
    size = resolve_size(size)
    stem = f"glasses_detector_{size}" if seed == 42 else f"glasses_detector_{size}_s{seed}"
    return {
        "keras": MODELS_DIR / f"{stem}.keras",
        "float32": MODELS_DIR / f"{stem}_float32.tflite",
        "int8": MODELS_DIR / f"{stem}_int8.tflite",
    }


def baseline_paths() -> dict[str, Path]:
    """The first 96x96 model, trained separately (see docs/model.md)."""
    return {
        "float32": MODELS_DIR / "glasses_detector_96_baseline_float32.tflite",
        "int8": MODELS_DIR / "glasses_detector_96_baseline_int8.tflite",
    }


def describe(size: int | None = None) -> str:
    size = resolve_size(size)
    return (f"{size}x{size} | crop {CROP_SIZE} -> {size} = {CROP_SIZE / size:.4g}x "
            f"(Q16 {scale_fp16(size)}) | input {size * size * 3} bytes")


if __name__ == "__main__":
    for s in SUPPORTED_SIZES:
        print(describe(s))
