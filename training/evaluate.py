"""Classification quality on the 675 test images, float32 versus int8.

For every model pair found under models/ (the first 96x96 model and the
retrained 96/128/160/192 models, seeds 42, 7 and 123) this reports accuracy
with its 95% Wilson interval, ROC AUC, expected calibration error, the confusion
matrix and per-class precision/recall/F1, plus an exact McNemar test between
the float32 and int8 versions on the same images.

Images are resized as in training (bilinear, no antialias) and classified with
a 0.5 threshold. Results go to data/evaluation/desktop_metrics.json.

Usage:
    python evaluate.py
"""

from __future__ import annotations

import json

import numpy as np
from sklearn.metrics import roc_auc_score

import config
from common import THRESHOLD, TFLiteModel, ece, load_split, load_tf, mcnemar, wilson


def model_pairs() -> list[tuple[str, int, dict]]:
    pairs = [("96 baseline", 96, config.baseline_paths())]
    for size in (96, 128, 160, 192):
        for seed in (42, 7, 123):
            p = config.model_paths(size, seed)
            if p["float32"].exists() and p["int8"].exists():
                pairs.append((f"{size} seed {seed}", size, p))
    return pairs


def metrics(y: np.ndarray, prob: np.ndarray) -> dict:
    pred = (prob >= THRESHOLD).astype(int)
    k = int((pred == y).sum())
    acc, lo, hi = wilson(k, len(y))
    cm = [[int(((y == t) & (pred == p)).sum()) for p in (0, 1)] for t in (0, 1)]
    per_class = {}
    for cls, name in enumerate(config.CLASS_NAMES):
        tp = cm[cls][cls]
        precision = tp / max(1, cm[0][cls] + cm[1][cls])
        recall = tp / max(1, sum(cm[cls]))
        f1 = 2 * precision * recall / max(1e-12, precision + recall)
        per_class[name] = {"precision": precision, "recall": recall, "f1": f1}
    return {"accuracy": acc, "ci95": [lo, hi], "correct": k, "n": len(y),
            "auc": float(roc_auc_score(y, prob)), "ece": ece(y, prob),
            "confusion": cm, "per_class": per_class}


def main() -> int:
    paths, y = load_split("test")
    print(f"test set: {len(y)} images ({(y == 0).sum()} glasses, {(y == 1).sum()} no glasses)\n")

    images: dict[int, np.ndarray] = {}
    results = {}
    print(f"{'model':<16}{'float32':>9}{'int8':>9}{'delta':>8}{'AUC f/i':>15}{'McNemar p':>11}")
    for name, size, paths_ in model_pairs():
        if size not in images:
            images[size] = np.stack([load_tf(p, size) for p in paths])
        probs = {}
        for tag in ("float32", "int8"):
            model = TFLiteModel(paths_[tag])
            probs[tag] = np.array([model.prob(img) for img in images[size]])
        mf, mi = metrics(y, probs["float32"]), metrics(y, probs["int8"])
        cf = (probs["float32"] >= THRESHOLD).astype(int) == y
        ci = (probs["int8"] >= THRESHOLD).astype(int) == y
        b, c, p = mcnemar(cf, ci)
        results[name] = {"size": size, "float32": mf, "int8": mi,
                         "mcnemar": {"float_only": b, "int8_only": c, "p": p}}
        print(f"{name:<16}{mf['accuracy'] * 100:8.2f}%{mi['accuracy'] * 100:8.2f}%"
              f"{(mi['accuracy'] - mf['accuracy']) * 100:+8.2f}"
              f"{mf['auc']:8.3f}/{mi['auc']:.3f}{p:11.3f}")

    out = config.DATA_DIR / "evaluation" / "desktop_metrics.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2) + "\n")
    print(f"\nwritten {out.relative_to(config.REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
