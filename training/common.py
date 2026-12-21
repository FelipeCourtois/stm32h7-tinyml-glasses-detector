"""Shared helpers: test-set loading, TFLite inference and statistics."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")

try:
    from ai_edge_litert.interpreter import Interpreter
except (ImportError, OSError):
    from tensorflow.lite.python.interpreter import Interpreter

import config

THRESHOLD = 0.5


# ── Data ──────────────────────────────────────────────────────────────────────

def load_split(split: str) -> tuple[list[Path], np.ndarray]:
    """Image paths and labels (0 = glasses, 1 = no glasses), in a fixed order."""
    paths, labels = [], []
    for label, cls in enumerate(config.CLASS_NAMES):
        for f in sorted((config.DATASET_DIR / split / cls).glob("*.png")):
            paths.append(f)
            labels.append(label)
    if not paths:
        raise SystemExit(f"no images under {config.DATASET_DIR / split}; "
                         "run prepare_dataset.py or set GD_DATASET_DIR")
    return paths, np.array(labels, dtype=int)


def load_tf(path: Path, size: int) -> np.ndarray:
    """Decode and resize exactly as training does (bilinear, no antialias)."""
    import tensorflow as tf

    img = tf.io.decode_image(tf.io.read_file(str(path)), channels=3, expand_animations=False)
    img = tf.image.resize(img, (size, size), method="bilinear", antialias=False)
    return img.numpy().astype(np.float32)


# ── Inference ─────────────────────────────────────────────────────────────────

class TFLiteModel:
    """A float32 or int8 TFLite classifier returning P(no glasses)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.itp = Interpreter(model_path=str(path))
        self.itp.allocate_tensors()
        self.inp = self.itp.get_input_details()[0]
        self.out = self.itp.get_output_details()[0]
        self.size = int(self.inp["shape"][1])
        self.int8 = self.inp["dtype"] == np.int8
        if self.int8:
            self.in_scale, self.in_zero = self.inp["quantization"]
            self.out_scale, self.out_zero = self.out["quantization"]

    def prob(self, img: np.ndarray) -> float:
        """Probability for an RGB image in [0, 255], shape (size, size, 3)."""
        if self.int8:
            x = np.clip(np.round(img / self.in_scale) + self.in_zero, -128, 127).astype(np.int8)
            return self.prob_int8(x)
        self.itp.set_tensor(self.inp["index"], img[None].astype(np.float32))
        self.itp.invoke()
        return float(self.itp.get_tensor(self.out["index"])[0][0])

    def prob_int8(self, x: np.ndarray) -> float:
        """Probability for an already quantized int8 input tensor."""
        self.itp.set_tensor(self.inp["index"], x[None].astype(np.int8))
        self.itp.invoke()
        raw = int(self.itp.get_tensor(self.out["index"])[0][0])
        return (raw - self.out_zero) * self.out_scale


# ── Statistics ────────────────────────────────────────────────────────────────

def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float, float]:
    """Proportion and its 95% Wilson score interval."""
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, centre - half, centre + half


def mcnemar(correct_a: np.ndarray, correct_b: np.ndarray) -> tuple[int, int, float]:
    """Exact McNemar test on paired predictions: (b, c, p-value).

    b counts cases only A gets right, c cases only B gets right; under the null
    hypothesis b ~ Binomial(b + c, 0.5).
    """
    from scipy.stats import binomtest

    b = int(np.sum(correct_a & ~correct_b))
    c = int(np.sum(~correct_a & correct_b))
    if b + c == 0:
        return b, c, 1.0
    return b, c, float(binomtest(b, b + c, 0.5).pvalue)


def ece(y_true: np.ndarray, y_prob: np.ndarray, n_bins: int = 10) -> float:
    """Expected calibration error over the confidence of the predicted class."""
    pred = (y_prob >= THRESHOLD).astype(int)
    conf = np.where(pred == 1, y_prob, 1 - y_prob)
    hit = (pred == y_true).astype(float)
    edges = np.linspace(0.5, 1.0, n_bins + 1)
    total = 0.0
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (conf > lo) & (conf <= hi) if lo > 0.5 else (conf >= lo) & (conf <= hi)
        if m.any():
            total += m.sum() / len(conf) * abs(hit[m].mean() - conf[m].mean())
    return float(total)
