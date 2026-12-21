# Experiments

How each measurement in [results.md](results.md) was taken. Raw outputs are in
[`data/`](../data), described in [data/README.md](../data/README.md).

## Latency bench

**Setup.** Board with the camera connected, ST-LINK on SWD, a USB-UART adapter
on USART1 (115200 8N1). The scene in front of the camera does not affect the
timing: the network runs the same operations on every input.

**Procedure.** `firmware/test/bench.sh <build dir> <name>` flashes a build with
`APP_MODE=3`, records the UART output and writes `data/bench/<name>.txt` (full
log) and `<name>.csv` (one row per cycle, microseconds). The firmware:

1. checks the DWT counter against a 100 ms delay;
2. runs the fixed-input test (30 pseudo-random network inputs) and the
   fixed-frame test (10 pseudo-random frames through preprocessing and
   inference), printing every raw output and an FNV-1a hash of all of them;
3. measures the sensor frame period from 20 back-to-back captures;
4. runs 103 cycles, discards 3 and reports mean, minimum and maximum per stage
   and per cycle over the other 100, then one CSV row per cycle.

**Variants.** Each file in `data/bench/` is one build:

| File | Build options |
|---|---|
| `o0` | `CMAKE_BUILD_TYPE=Debug` (reference) |
| `os` | `CMAKE_BUILD_TYPE=Release` (`-Os`) |
| `o0-input-in-acts` | `NET_INPUT_IN_ACTS=1 NET_INPUT_SELFTEST=1`: also checks, on 30 frames, that both input paths give the same bytes and output (30/30) |
| `o0-input-in-acts-balanced` | `NET_INPUT_IN_ACTS=1` |
| `o0-input-in-acts-time` | `NET_INPUT_IN_ACTS=1 NET_APP_DIR=X-CUBE-AI/App-time` |
| `os-input-in-acts-balanced` | Release, `NET_INPUT_IN_ACTS=1` |
| `os-input-in-acts-time` | Release, `NET_INPUT_IN_ACTS=1 NET_APP_DIR=X-CUBE-AI/App-time` |
| `o0-caches-both`, `-dcache-only`, `-icache-only`, `-none` | `CPU_CACHES=3`, `2`, `1`, `0` |

`data/bench/fixed-frame/` holds the equivalence-test output of each variant.
The memory of each variant comes from building it with `APP_MODE=2` and
reading the ELF with `analysis/firmware_memory.py`.

The first 96x96 model was measured with an earlier version of the same bench,
which reported only the per-stage summary; its values are transcribed in
`analysis/firmware.py`.

## Power

**Setup.** Nordic Power Profiler Kit II in source-meter mode, supplying 3.3 V
to the 3V3 pin of the board, sampling at 100 kS/s. The ST-LINK and the USB
cable were disconnected, so all the current of the board, the camera included,
went through the instrument.

**Firmware.** `APP_MODE=4` repeats a 36 s sequence; each phase does only one
kind of work, so its mean current is the current of that activity:

| Phase | Duration | What runs |
|---|---:|---|
| Rest | 5 s | core in WFI, camera on |
| Full cycle | 10 s | capture, flip, preprocessing, inference, repeated |
| Rest | 2 s | |
| Inference only | 5 s | inference on a stored input |
| Rest | 2 s | |
| Preprocessing only | 5 s | flip and preprocessing of a stored frame |
| Rest | 2 s | |
| Capture only | 5 s | captures, no processing |

**Analysis** (`analysis/power.py`). Phases are found from the current itself
(10 ms means above 200 mA are work). Each phase mean excludes 0.5 s at both
edges. The energy of one processing cycle multiplies the current of each stage
by its duration in the latency bench (`data/bench/o0.csv`), at 3.3 V.

**Recordings.** The first, 345.6 s, has 9 complete sequences of the reference
firmware. The second, 853.2 s, was taken with `POWER_AB=1`: the firmware
alternates the reference configuration (A) and the low-power one (B) every
sequence, starting with A, which gives 12 A and 11 B sequences under the same
conditions. In B the capture current falls to the rest level, so sequences are
located by the start of the full-cycle phase and the fixed phase durations.

The `.ppk2` recordings are reduced to 10 ms means (and one 10 s window at
0.5 ms) by `analysis/power_extract.py`. Phase boundaries fall on the 10 ms
grid, so the phase means computed from these files equal those computed from
the raw samples.

## Printed faces

**Why printed faces.** They put the dataset distribution in front of the real
camera: the same face, with a known label, can be photographed again under
any condition, and the comparison is always of a sheet with itself.

**Print set.** 30 test-split faces (15 per class), printed on matte A4 paper,
the face about 200 mm wide (`data/evaluation/print_set_manifest.csv`). The
printed face is 0.857 of natural size (inter-pupillary distance 54 mm against
about 63 mm), so each centimetre in front of the paper corresponds to 1.167 cm
in front of a real face.

**Bench.** The device in its case on a fixed support, the sheet on a rigid
vertical holder, the distance measured from the front face of the case with a
tape measure. At the reference distance of 20.5 cm the 240x240 crop of the
network matches the edges of the printed face; the viewer shows that crop
live, which is how each sheet was positioned. Illuminance was measured with a
lux meter at the sheet.

**Conditions.** Six sheets (P004, P012, P013 with glasses; P017, P021, P026
without) at four distances and two light levels:

| Distance | Equivalent real face | Strong light | Weak light |
|---|---:|---|---|
| 20.5 cm | 23.9 cm | 970 lx, 30 frames | 235 lx, 30 frames |
| 25.5 cm | 29.8 cm | 920 lx, 30 frames | 250 lx, 30 frames |
| 28.0 cm | 32.7 cm | 960 lx, 30 frames | 228 lx, 30 frames |
| 31.0 cm | 36.2 cm | 920 lx, 60 frames | 260 lx, 60 frames |

Five frames per sheet and condition, ten at 31 cm, where the output varies
most. After each change of sheet or condition the operator waited 3 s for the
sensor automatic exposure and white balance to settle. Discard criteria were
fixed before the collection and applied without looking at the model output
(transfer artifacts, glare on the face, sheet tilted or out of the crop,
illuminance more than 10% off the nominal value); discarded frames were kept
and marked, not deleted.

The device ran the first 96x96 model during this campaign; every other model
was evaluated on the same frames with the bit-exact host replica of the
preprocessing (`training/eval_captures.py`).

## Volunteers

Three adults with their own prescription glasses (two acetate frames, one thin
metal frame), photographed with and without them at 24, 30, 36 and 40 cm, five
frames per condition, 120 frames in total, with the 160x160 model on the
device. The images are not distributed; `data/evaluation/captures_people.csv`
holds only the subject number, label, distance and the model outputs per
frame.

## Statistics

- **Wilson score interval** (95%) for every accuracy.
- **Exact McNemar test** (binomial on the discordant pairs) whenever two models
  or two stages classify the same images.
- **Wilcoxon signed-rank test** for paired margins and probabilities.
- **Expected calibration error** with 10 equal-width bins, and ROC AUC.

The samples on captured frames are small (six sheets, three people, frames of
the same sheet or person are not independent). They describe how this device
behaved under these conditions; they are not estimates for a population.
