"""Run every int8 model on the frames captured by the device.

The captures are raw 320x240 RGB565 frames saved by the host viewer together
with the probability the device computed. Because the crop and the resize happen
in firmware, any model resolution can be evaluated on exactly the same frames on
the host, with the bit-exact firmware preprocessing (host_preprocess.py).

Two campaigns:

* printed sheets: six synthetic test faces printed and photographed at
  20.5, 25.5, 28.0 and 31.0 cm under ~950 lx and ~240 lx (the device ran the
  96x96 baseline during this campaign);
* people: three volunteers, with and without their own glasses, at 24, 30, 36
  and 40 cm, five frames per condition (the device ran the 160x160 model).

The frames themselves are not distributed (the people campaign contains faces).
This script produces the per-frame CSVs that are: data/evaluation/
captures_printed.csv and captures_people.csv. Every downstream analysis reads
those files.

Usage:
    GD_CAPTURES_DIR=/path/to/captures python eval_captures.py
"""

from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
from PIL import Image

import config
from common import TFLiteModel
from host_preprocess import png_rgb888_to_rgb565, preprocess_faithful

OUT_SCALE, OUT_ZERO = 1 / 256, -128

#: The six printed sheets (classes interleaved) and the eight bench conditions.
#: Folder names are those of the raw collection sessions, which are not
#: distributed; the output CSV identifies them as printed_d<mm>_lux<lx>.
SHEETS = ("P012", "P017", "P004", "P026", "P013", "P021")
PRINTED_SESSIONS = [
    ("papel_d205_lux970", 20.5, "high"), ("papel_d255_lux920", 25.5, "high"),
    ("papel_d280_lux960", 28.0, "high"), ("papel_d310_lux920", 31.0, "high"),
    ("papel_d205_lux235", 20.5, "low"), ("papel_d250_lux250", 25.5, "low"),
    ("papel_d280_lux228", 28.0, "low"), ("papel_d310_lux260", 31.0, "low"),
]
#: Capture-log values, in the viewer's vocabulary and in that of the original logs.
DISCARD = ("discard", "descarte")
NO_GLASSES = ("no_glasses", "sem_oculos")
PEOPLE_SESSIONS = ("pessoas_medicao_S01_casa", "pessoas_medicao_S02_casa",
                   "pessoas_medicao_S03_casa")


def models() -> list[tuple[str, TFLiteModel]]:
    found = [("p_96_baseline", TFLiteModel(config.baseline_paths()["int8"]))]
    for size in (96, 128, 160, 192):
        for seed in (42, 7, 123):
            p = config.model_paths(size, seed)["int8"]
            if p.exists():
                found.append((f"p_{size}_s{seed}", TFLiteModel(p)))
    return found


def host_probs(png: Path, nets) -> dict[str, float]:
    frame = png_rgb888_to_rgb565(np.asarray(Image.open(png).convert("RGB")))
    return {name: round(m.prob_int8(preprocess_faithful(frame, size=m.size)), 8)
            for name, m in nets}


def labels_of_sheets() -> dict[str, int]:
    with open(config.DATA_DIR / "evaluation" / "print_set_manifest.csv", encoding="utf-8") as fh:
        return {r["sheet_id"]: int(r["label"]) for r in csv.DictReader(fh)}


def printed_rows(nets):
    labels = labels_of_sheets()
    for folder, dist, light in PRINTED_SESSIONS:
        session = config.CAPTURES_DIR / folder
        with open(session / "capture_log.csv", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if r.get("frame_kind") in DISCARD or r["print_id"] not in SHEETS:
                    continue  # discarded warm-up frames; sheets outside the sweep
                png = session / r["filename"]
                if not png.exists():
                    continue
                yield {"session": folder.replace("papel_", "printed_"),
                       "frame": r["filename"], "sheet_id": r["print_id"],
                       "label": labels[r["print_id"]], "distance_cm": dist, "light": light,
                       "p_device_96_baseline": (int(r["raw_output"]) - OUT_ZERO) * OUT_SCALE,
                       **host_probs(png, nets)}


def people_rows(nets):
    for folder in PEOPLE_SESSIONS:
        session = config.CAPTURES_DIR / folder
        with open(session / "capture_log.csv", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                png = session / r["filename"]
                if not png.exists():
                    continue
                yield {"subject": r["subject_id"].replace("S0", "P"),
                       "label": 1 if r["true_label"] in NO_GLASSES else 0,
                       "distance_cm": float(r["distance_cm"].replace(",", ".")),
                       "p_device_160_s42": (int(r["raw_output"]) - OUT_ZERO) * OUT_SCALE,
                       **host_probs(png, nets)}


def write(rows, name: str) -> None:
    rows = list(rows)
    out = config.DATA_DIR / "evaluation" / name
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} frames -> {out.relative_to(config.REPO_ROOT)}")


def main() -> int:
    nets = models()
    print(f"{len(nets)} int8 models")
    write(printed_rows(nets), "captures_printed.csv")
    write(people_rows(nets), "captures_people.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
