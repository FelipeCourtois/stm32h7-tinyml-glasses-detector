"""Split the Kaggle "Glasses or No Glasses" dataset into train/val/test.

Download jeffheaton/glasses-or-no-glasses from Kaggle and extract it into
``dataset_raw/`` (about 6 GB). This script copies the images into

    dataset/{train,val,test}/{glasses,no_glasses}/face-<id>.png

with a stratified 70/15/15 split (random_state=42), which gives
train 3149 (1999/1150), val 676 (429/247) and test 675 (428/247).

Usage:
    python prepare_dataset.py [--raw ../dataset_raw] [--out ../dataset]
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

import pandas as pd
from sklearn.model_selection import train_test_split

import config


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw", type=Path, default=config.REPO_ROOT / "dataset_raw")
    ap.add_argument("--out", type=Path, default=config.DATASET_DIR)
    args = ap.parse_args()

    images = args.raw / "faces-spring-2020" / "faces-spring-2020"
    df = pd.read_csv(args.raw / "train.csv", usecols=["id", "glasses"])
    print(f"{len(df)} labelled images: {(df.glasses == 1).sum()} with glasses, "
          f"{(df.glasses == 0).sum()} without")

    # Start from an empty tree, so no image from an older split survives.
    if args.out.exists():
        shutil.rmtree(args.out)

    trainval, test = train_test_split(df, test_size=0.15, random_state=42,
                                      stratify=df.glasses)
    train, val = train_test_split(trainval, test_size=round(0.15 / 0.85, 4),
                                  random_state=42, stratify=trainval.glasses)

    for split, subset in (("train", train), ("val", val), ("test", test)):
        for cls in config.CLASS_NAMES:
            (args.out / split / cls).mkdir(parents=True, exist_ok=True)
        for row in subset.itertuples():
            cls = "glasses" if row.glasses == 1 else "no_glasses"
            name = f"face-{row.id}.png"
            shutil.copy(images / name, args.out / split / cls / name)
        counts = [len(list((args.out / split / c).glob("*.png"))) for c in config.CLASS_NAMES]
        print(f"{split:5s}: {sum(counts):4d} images ({counts[0]} glasses, {counts[1]} no glasses)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
