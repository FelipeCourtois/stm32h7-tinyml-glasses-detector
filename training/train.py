"""Train the glasses classifier at a given input resolution and export TFLite.

Model: MobileNetV2 (alpha 0.35, ImageNet weights) + GAP + Dense(64, ReLU) +
Dropout(0.3) + Dense(1, sigmoid). The output is P(no glasses).

Training runs in two phases, both stopped early on validation loss with the
best weights restored:

  1. head only, base frozen          Adam 1e-3, patience 5, up to 20 epochs
  2. fine-tune from block_13 onward  Adam 1e-4, patience 7, up to 50 epochs

Class imbalance (1999 vs 1150 training images) is compensated with class
weights n / (2 * n_class).

Export: float32 and full-integer int8 TFLite. Post-training quantization is
calibrated on 400 training images (200 per class). The int8 model is checked
against the firmware contract: input scale 1.0 / zero point -128 (so the
firmware feeds ``pixel - 128``) and output scale 1/256 / zero point -128 (so
``P = (raw + 128) / 256``).

The ``Rescaling`` layer ([0, 255] -> [-1, 1]) is part of the model on purpose:
it is what lets the TFLite model take raw pixels with that input contract.

Runs on tf_keras (Keras 2), selected with TF_USE_LEGACY_KERAS=1.

Usage:
    python train.py --size 160
    python train.py --size 96 --seed 7
    python train.py --size 128 --quick      # one epoch per phase, smoke test
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

os.environ.setdefault("TF_USE_LEGACY_KERAS", "1")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")

import numpy as np  # noqa: E402
import tensorflow as tf  # noqa: E402
import tf_keras as K  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402

L = K.layers

BATCH_SIZE = 32
# Fine-tuning starts at this layer (index 120 of the stock MobileNetV2 base).
# Anchoring by name keeps the cut stable if the layer count changes.
FINE_TUNE_FROM = "block_13_depthwise"
CALIB_PER_CLASS = 200


def seed_everything(seed: int) -> None:
    os.environ["PYTHONHASHSEED"] = str(seed)
    random.seed(seed)
    np.random.seed(seed)
    tf.random.set_seed(seed)


# ── Data ──────────────────────────────────────────────────────────────────────

def load_datasets(size: int, seed: int):
    """Train/val/test splits resized with tf.image.resize (bilinear, no antialias).

    The default Keras interpolation is used on purpose: the host evaluation
    must resize exactly the same way, and PIL's antialiased bilinear does not.
    """
    root = config.DATASET_DIR
    common = dict(image_size=(size, size), batch_size=BATCH_SIZE,
                  class_names=list(config.CLASS_NAMES))
    train = K.utils.image_dataset_from_directory(root / "train", shuffle=True, seed=seed, **common)
    val = K.utils.image_dataset_from_directory(root / "val", shuffle=False, **common)
    test = K.utils.image_dataset_from_directory(root / "test", shuffle=False, **common)
    return train, val, test


def class_weights(train_dir: Path) -> dict[int, float]:
    n = [len(list((train_dir / c).glob("*.png"))) for c in config.CLASS_NAMES]
    total = sum(n)
    return {i: total / (2 * n_i) for i, n_i in enumerate(n)}


# ── Model ─────────────────────────────────────────────────────────────────────

def build_model(size: int, weights: str | None = "imagenet"):
    """Return ``(model, base)``; ``base`` is needed to freeze layers for fine-tuning."""
    inp = L.Input(shape=(size, size, 3), name="input")
    x = L.RandomFlip("horizontal", name="aug_flip")(inp)
    x = L.RandomRotation(0.08, name="aug_rotation")(x)
    x = L.RandomZoom(0.10, name="aug_zoom")(x)
    x = L.RandomBrightness(0.15, name="aug_brightness")(x)
    x = L.RandomContrast(0.15, name="aug_contrast")(x)
    x = L.Rescaling(1.0 / 127.5, offset=-1, name="normalization")(x)

    # input_shape is required even with input_tensor: without it Keras cannot
    # infer the resolution and falls back to the 224 checkpoint with a warning.
    base = K.applications.MobileNetV2(
        input_tensor=x, input_shape=(size, size, 3),
        include_top=False, weights=weights, alpha=0.35)
    base.trainable = False

    y = L.GlobalAveragePooling2D(name="gap")(base.output)
    y = L.Dense(64, activation="relu", name="dense_64")(y)
    y = L.Dropout(0.3, name="dropout")(y)
    y = L.Dense(1, activation="sigmoid", name="output")(y)
    return K.Model(inp, y, name=f"glasses_{size}"), base


# ── Conversion ────────────────────────────────────────────────────────────────

def representative_dataset(size: int):
    """Balanced calibration set: CALIB_PER_CLASS images of each class, shuffled."""
    root = config.DATASET_DIR / "train"
    images = []
    for idx, _ in enumerate(config.CLASS_NAMES):
        ds = K.utils.image_dataset_from_directory(
            root, image_size=(size, size), batch_size=1, shuffle=False,
            class_names=list(config.CLASS_NAMES), label_mode="int",
        ).unbatch().filter(lambda _, y, c=idx: y == c).take(CALIB_PER_CLASS)
        images += [img.numpy() for img, _ in ds]
    random.Random(42).shuffle(images)  # fixed order, whatever the training seed

    def gen():
        for img in images:
            yield [np.expand_dims(img, 0).astype(np.float32)]
    return gen


def to_tflite(model, size: int, int8: bool) -> bytes:
    conv = tf.lite.TFLiteConverter.from_keras_model(model)
    if int8:
        conv.optimizations = [tf.lite.Optimize.DEFAULT]
        conv.representative_dataset = representative_dataset(size)
        conv.target_spec.supported_ops = [tf.lite.OpsSet.TFLITE_BUILTINS_INT8]
        conv.inference_input_type = tf.int8
        conv.inference_output_type = tf.int8
    return conv.convert()


def quantization_params(tfl: bytes) -> dict:
    it = tf.lite.Interpreter(model_content=tfl)
    it.allocate_tensors()
    d, o = it.get_input_details()[0], it.get_output_details()[0]
    return {"in_scale": float(d["quantization"][0]), "in_zero": int(d["quantization"][1]),
            "out_scale": float(o["quantization"][0]), "out_zero": int(o["quantization"][1])}


def check_firmware_contract(p: dict) -> list[str]:
    """Problems with the quantization parameters the firmware relies on."""
    problems = []
    if abs(p["in_scale"] - 1.0) > 1e-3:
        problems.append(f"input scale {p['in_scale']:.6f}, expected 1.0")
    if p["in_zero"] != -128:
        problems.append(f"input zero point {p['in_zero']}, expected -128")
    if abs(p["out_scale"] - 1 / 256) > 1e-9:
        problems.append(f"output scale {p['out_scale']}, expected 1/256")
    if p["out_zero"] != -128:
        problems.append(f"output zero point {p['out_zero']}, expected -128")
    return problems


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--size", type=int, required=True, choices=config.SUPPORTED_SIZES)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--epochs-head", type=int, default=20)
    ap.add_argument("--epochs-finetune", type=int, default=50)
    ap.add_argument("--quick", action="store_true", help="one epoch per phase")
    args = ap.parse_args()
    if args.quick:
        args.epochs_head = args.epochs_finetune = 1

    size, seed = args.size, args.seed
    seed_everything(seed)
    t0 = time.time()
    paths = config.model_paths(size, seed)
    paths["keras"].parent.mkdir(parents=True, exist_ok=True)

    print(f"\n== Training {size}x{size}, seed {seed} "
          f"(tf {tf.__version__}, tf_keras {K.__version__})")
    train_ds, val_ds, test_ds = load_datasets(size, seed)
    cw = class_weights(config.DATASET_DIR / "train")
    print(f"   class weights: {cw}")

    model, base = build_model(size)
    assert base.name.endswith(f"_{size}"), f"loaded '{base.name}', not the {size} checkpoint"

    def callbacks(patience: int, min_lr: float):
        return [
            K.callbacks.EarlyStopping(monitor="val_loss", patience=patience,
                                      restore_best_weights=True, verbose=1),
            K.callbacks.ReduceLROnPlateau(monitor="val_loss", factor=0.5,
                                          patience=2 if patience == 5 else 3,
                                          min_lr=min_lr, verbose=1),
        ]

    print("\n-- Phase 1: head (base frozen)")
    model.compile(optimizer="adam", loss="binary_crossentropy", metrics=["accuracy"])
    model.fit(train_ds, validation_data=val_ds, epochs=args.epochs_head,
              class_weight=cw, callbacks=callbacks(5, 1e-6), verbose=2)

    cut = [layer.name for layer in base.layers].index(FINE_TUNE_FROM)
    print(f"\n-- Phase 2: fine-tuning from '{FINE_TUNE_FROM}' (index {cut})")
    base.trainable = True
    for layer in base.layers[:cut]:
        layer.trainable = False
    model.compile(optimizer=K.optimizers.Adam(1e-4),
                  loss="binary_crossentropy", metrics=["accuracy"])
    model.fit(train_ds, validation_data=val_ds, epochs=args.epochs_finetune,
              class_weight=cw, callbacks=callbacks(7, 1e-7), verbose=2)

    _, acc = model.evaluate(test_ds, verbose=0)
    print(f"\n   float32 test accuracy: {acc * 100:.2f}%")
    model.save(paths["keras"])
    report = {"size": size, "seed": seed, "base": base.name, "float32_test_acc": float(acc)}

    print("\n-- Conversion")
    for tag, int8 in (("float32", False), ("int8", True)):
        tfl = to_tflite(model, size, int8)
        paths[tag].write_bytes(tfl)
        print(f"   {tag:8s} {len(tfl) / 1024:7.0f} KB -> {paths[tag].name}")
        if int8:
            qp = quantization_params(tfl)
            report["int8_quant"] = qp
            problems = check_firmware_contract(qp)
            print("   firmware contract: " + ("OK" if not problems else "; ".join(problems)))

    report["minutes"] = round((time.time() - t0) / 60, 1)
    suffix = "" if seed == 42 else f"_s{seed}"
    out = config.DATA_DIR / "training" / f"train_report_{size}{suffix}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"\n   report: {out.relative_to(config.REPO_ROOT)} ({report['minutes']} min)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
