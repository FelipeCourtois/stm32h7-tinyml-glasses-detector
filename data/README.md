# Data

Raw measurements and per-frame results. Everything in `docs/results.md` is
computed from these files by the scripts in `analysis/`.

## `bench/`: latency

One pair of files per firmware build, as recorded from USART1 by
`firmware/test/bench.sh` (the build options of each are listed in
[docs/experiments.md](../docs/experiments.md#latency-bench)):

- `<name>.txt`: the complete UART log: start-up checks, fixed-input and
  fixed-frame tests with their hashes, sensor period, and the per-stage
  summary (mean, minimum, maximum over 100 cycles, microseconds).
- `<name>.csv`: one row per measured cycle: `frame, capture_us, flip_us,
  preprocess_us, inference_us, cycle_us`. The cycle of the last frame is empty
  (it is measured from one capture start to the next).

`fixed-frame/` keeps the equivalence-test runs of each variant.

The 96x96 latencies (capture 30.3, flip 1.08, preprocessing 14.0, inference
47.9, total 93.3 ms) come from an earlier bench version that printed only the
summary; they are transcribed in `analysis/firmware.py`.

## `memory/firmware_memory.csv`

Bytes per memory region for each build, from `arm-none-eabi-size -A`, plus the
size of the `activations` and `in_data` symbols from `arm-none-eabi-nm`.
`reference` is the binary flashed for the measurements; `collect-*` are the
optimization variants built in streaming mode.

## `power/`: current

Reduced from the PPK2 recordings by `analysis/power_extract.py`, current in mA
at 3.3 V:

- `reference_10ms.csv`: whole first recording (345.6 s), 10 ms means.
- `reference_cycle_0p5ms.csv`: 10 s of the full-cycle phase of the fifth
  sequence, 0.5 ms means (`t_ms` from the phase start).
- `ab_10ms.csv`: whole second recording (853.2 s), reference and low-power
  sequences alternating, starting with the reference.

## `evaluation/`: classification

- `desktop_metrics.json`: float32 and int8 accuracy, 95% Wilson interval,
  confusion matrix, per-class precision and recall, AUC, ECE and McNemar test
  for each model on the 675 test images (`training/evaluate.py`).
- `captures_printed.csv`: 300 frames of the six printed faces. Columns:
  `session` (distance in mm and illuminance in lx), `frame`, `sheet_id`,
  `label` (1 = no glasses), `distance_cm`, `light` (`high`, `low`),
  `p_device_96_baseline` (output of the device, first 96x96 model) and
  `p_<size>_<seed>` (probability of *no glasses* from each int8 model through
  the bit-exact host replica).
- `captures_people.csv`: 120 frames of three volunteers: `subject`, `label`,
  `distance_cm`, `p_device_160_s42` (output of the device) and the host
  probabilities of every model. No images.
- `print_set_manifest.csv`: the 30 printed faces: sheet id, dataset file,
  class, and the outputs of the first 96x96 model on the original image.
- `domain_gap.json`: the six-stage decomposition with Wilson intervals and
  McNemar tests (`training/domain_gap.py`).

## `training/`

- `runs.json`: one entry per training run (resolution, seed): epochs run and
  epoch restored in each phase, learning-rate reductions, float32 test
  accuracy, int8 quantization parameters and training time.
- `history/<size>_s<seed>.csv`: loss, accuracy and learning rate per epoch,
  both phases.

## Not included

- The Kaggle dataset (download it, see `docs/reproducing.md`).
- Captured frames: the printed-face frames are derived from the dataset, and
  the volunteer frames show people. Only the model outputs per frame are kept.
- The raw `.ppk2` power recordings (29 MB and 73 MB).
