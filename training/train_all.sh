#!/bin/sh
# Train the nine models of the resolution study: 96, 128 and 160, seeds 42, 7, 123.
set -eu
cd "$(dirname "$0")"
mkdir -p ../data/training/logs
for SEED in 42 7 123; do
  for SIZE in 96 128 160; do
    echo "### $(date +%H:%M:%S) ${SIZE}x${SIZE}, seed ${SEED}"
    python train.py --size "$SIZE" --seed "$SEED" > "../data/training/logs/train_${SIZE}_s${SEED}.log" 2>&1
  done
done
