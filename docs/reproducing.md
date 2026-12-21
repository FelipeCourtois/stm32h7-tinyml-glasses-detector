# Reproducing

Three levels, from cheapest to most complete:

1. **Figures and tables** from the measurements in `data/`: Python only.
2. **Training and desktop evaluation**: Python and the Kaggle dataset.
3. **Firmware builds and on-device measurements**: the board, the camera, an
   ST-LINK, a USB-UART adapter and, for power, a Nordic PPK2.

Tested with Python 3.9 on macOS (Apple silicon), Arm GNU Toolchain 15.2.Rel1,
CMake 4.4 and Ninja; STM32CubeMX 6.16.1 with X-CUBE-AI 10.2.1 to regenerate
the network code.

## 1. Figures and tables

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python analysis/firmware.py          # latency, optimizations, caches, memory
python analysis/classification.py    # quantization, distance, six stages, volunteers
python analysis/power.py             # power phases, energy, low-power version
```

Each script prints its tables and writes SVG figures to `docs/figures/`.

## 2. Training and desktop evaluation

Download the dataset `jeffheaton/glasses-or-no-glasses` from Kaggle, extract it
into `dataset_raw/` at the repository root (about 6 GB), then:

```bash
cd training
python prepare_dataset.py            # -> dataset/{train,val,test}/{glasses,no_glasses}/

python train.py --size 160           # one model, seed 42 (about 8 min on the machine used)
python train.py --size 96 --seed 7
sh train_all.sh                      # 96, 128, 160 x seeds 42, 7, 123

python evaluate.py                   # float32 vs int8 for every model -> data/evaluation/desktop_metrics.json
python domain_gap.py                 # six-stage decomposition -> data/evaluation/domain_gap.json
python peak_memory.py                # activation upper bound per resolution
```

`train.py` writes the Keras model, the float32 and int8 `.tflite` files to
`models/` (overwriting the shipped ones of the same name) and a JSON report to
`data/training/`. The dataset location can be changed with `GD_DATASET_DIR`.

Training on a different machine or TensorFlow build will not give
bit-identical weights; the variation between seeds in
[results.md](results.md#quantization) is the scale to expect.

`eval_captures.py` recomputes the per-frame predictions on captured frames. It
needs the raw capture sessions (`GD_CAPTURES_DIR`), which are not distributed
because part of them shows people; its output, the per-frame probabilities of
every model, is in `data/evaluation/`.

## 3. Firmware

### Build

```bash
cd firmware
cmake --preset Debug                 # reference: -O0, USB stream mode
cmake --build build/Debug
```

Variants use the same source with cache variables (see
[architecture.md](architecture.md#application-modes)):

```bash
cmake -B build/bench-O0 -G Ninja -DCMAKE_TOOLCHAIN_FILE=cmake/gcc-arm-none-eabi.cmake \
      -DCMAKE_BUILD_TYPE=Debug -DAPP_MODE=3
cmake -B build/bench-Os-all -G Ninja -DCMAKE_TOOLCHAIN_FILE=cmake/gcc-arm-none-eabi.cmake \
      -DCMAKE_BUILD_TYPE=Release -DAPP_MODE=3 -DNET_INPUT_IN_ACTS=1 \
      -DNET_APP_DIR=X-CUBE-AI/App-time
cmake -B build/power-ab -G Ninja -DCMAKE_TOOLCHAIN_FILE=cmake/gcc-arm-none-eabi.cmake \
      -DCMAKE_BUILD_TYPE=Debug -DAPP_MODE=4 -DPOWER_AB=1
cmake --build build/bench-O0     # and so on
```

### Flash and run

```bash
STM32_Programmer_CLI -c port=SWD mode=UR -w build/Debug/glasses-detector-firmware.elf -v -rst
```

In the default mode the board streams over its own USB port; open
[`tools/viewer`](../tools/viewer). The UART (USART1, 115200 8N1) prints the
start-up checks and a frame-rate line every 10 frames.

### Latency bench

With a USB-UART adapter on USART1:

```bash
test/bench.sh build/bench-O0 o0      # writes ../data/bench/o0.txt and o0.csv
test/bench.sh --restore              # flash build/Debug back
```

### Memory footprint

Build each variant with `APP_MODE=2` in a directory named as the row you want
in the table, then:

```bash
python ../analysis/firmware_memory.py build/reference build/collect-Os ...
```

### Power

Flash a `APP_MODE=4` build, connect the PPK2 in source-meter mode at 3.3 V to
the 3V3 pin, disconnect the ST-LINK and USB, record at 100 kS/s in the nRF
Connect Power Profiler, save the `.ppk2` file and reduce it:

```bash
python analysis/power_extract.py reference recording.ppk2 --cycle-phase 4
python analysis/power_extract.py ab recording-ab.ppk2
```

The raw recordings (29 MB and 73 MB compressed) are left out to keep the
repository small; the reduced files in `data/power/` give the same phase means.

### Regenerating the network code

Only needed if the model changes. Open `firmware/glasses-detector-firmware.ioc`
in STM32CubeMX 6.16.1 with the X-CUBE-AI 10.2.1 pack, point the network to the
new `.tflite`, keep the name `glasses_1` and the option *allocate inputs*, and
generate. `PP_MODEL_SIZE` in `Core/Inc/preprocess.h` must match the new input
size; the build fails with a static assertion otherwise.
