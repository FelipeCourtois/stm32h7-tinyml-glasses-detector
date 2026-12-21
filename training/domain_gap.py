"""Decompose the accuracy loss from the dataset to real faces in six stages.

Computed for the two deployed configurations: the first 96x96 model and the
160x160 model (seed 42) flashed on the device.

  1  float32, dataset test images           675 images
  2  int8, same images                      675 images  (quantization)
  3  int8 + simulated device image path     675 images  (RGB565 + firmware resize)
  4  printed sheets at 20.5 cm              60 frames   (captures_printed.csv)
  5  printed sheets at 31.0 cm              120 frames
  6  three volunteers                       120 frames  (captures_people.csv)

Stages 1-3 share the same images and are compared with an exact McNemar test.
Stages 4-6 are different samples, so the step from 3 to 4 is not a paired test.
Stage 6 uses the device output for the 160x160 model and the bit-exact host
replica for the 96x96 one (the device ran the 160x160 model in that campaign);
the paired test between the two models uses the host replica for both.

Writes data/evaluation/domain_gap.json.

Usage:
    python domain_gap.py
"""

from __future__ import annotations

import csv
import json

import numpy as np

import config
from common import THRESHOLD, TFLiteModel, load_split, load_tf, mcnemar, wilson
from host_preprocess import preprocess_faithful
from sensor_simulator import simulated_frame

CONFIGS = [
    # (size, model paths, column in captures_printed.csv, column in captures_people.csv)
    (96, config.baseline_paths(), "p_device_96_baseline", "p_96_baseline"),
    (160, config.model_paths(160, 42), "p_160_s42", "p_device_160_s42"),
]


def correct_from_csv(name: str, column: str, distance: float | None = None) -> np.ndarray:
    with open(config.DATA_DIR / "evaluation" / name, encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh)
                if distance is None or float(r["distance_cm"]) == distance]
    return np.array([(float(r[column]) >= THRESHOLD) == (int(r["label"]) == 1) for r in rows])


def stage(n: int, name: str, correct: np.ndarray) -> dict:
    acc, lo, hi = wilson(int(correct.sum()), len(correct))
    return {"stage": n, "name": name, "correct": int(correct.sum()), "n": len(correct),
            "accuracy": acc, "ci95": [lo, hi]}


def main() -> int:
    paths, y = load_split("test")
    print("simulating the device image path for 675 images...")
    frames = [simulated_frame(p) for p in paths]

    out, vectors = {}, {}
    for size, paths_, col_printed, col_people in CONFIGS:
        f32, i8 = TFLiteModel(paths_["float32"]), TFLiteModel(paths_["int8"])
        images = [load_tf(p, size) for p in paths]
        p1 = np.array([f32.prob(img) for img in images])
        p2 = np.array([i8.prob(img) for img in images])
        p3 = np.array([i8.prob_int8(preprocess_faithful(f, size=size)) for f in frames])
        c = [(p >= THRESHOLD).astype(int) == y for p in (p1, p2, p3)]
        stages = [stage(1, "float32, test images", c[0]),
                  stage(2, "int8, test images", c[1]),
                  stage(3, "int8 + device image path", c[2]),
                  stage(4, "printed sheets, 20.5 cm", correct_from_csv("captures_printed.csv", col_printed, 20.5)),
                  stage(5, "printed sheets, 31.0 cm", correct_from_csv("captures_printed.csv", col_printed, 31.0)),
                  stage(6, "people", correct_from_csv("captures_people.csv", col_people))]
        tests = {f"{a}->{b}": dict(zip(("b", "c", "p"), mcnemar(c[a - 1], c[b - 1])))
                 for a, b in ((1, 2), (2, 3))}
        out[f"{size}x{size}"] = {"stages": stages, "mcnemar": tests}
        # The paired 96-vs-160 test uses the host replica for both models, so the
        # two columns are computed the same way (accuracy is 96/120 either way).
        vectors[size] = correct_from_csv("captures_people.csv", f"p_{size}_s42" if size == 160 else col_people)

        print(f"\n{size}x{size}")
        for s in stages:
            print(f"  {s['stage']}  {s['name']:<28}{s['accuracy'] * 100:7.2f}%  "
                  f"[{s['ci95'][0] * 100:5.1f}, {s['ci95'][1] * 100:5.1f}]  {s['correct']}/{s['n']}")
        for k, t in tests.items():
            print(f"  McNemar {k}: b={t['b']} c={t['c']} p={t['p']:.3f}")

    b, c, p = mcnemar(vectors[96], vectors[160])
    out["people_96_vs_160"] = {"b": b, "c": c, "p": p}
    print(f"\npeople, 96 vs 160 on the same 120 frames: b={b} c={c} p={p:.4f}")

    dest = config.DATA_DIR / "evaluation" / "domain_gap.json"
    dest.write_text(json.dumps(out, indent=2) + "\n")
    print(f"written {dest.relative_to(config.REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
