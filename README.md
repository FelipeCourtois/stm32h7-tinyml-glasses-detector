# Glasses Detector: TinyML image classification on an STM32H743

A complete embedded computer-vision system that decides, on a microcontroller,
whether the person in front of the camera is wearing glasses. An OV2640 camera
feeds an STM32H743 (Arm Cortex-M7, 480 MHz, 1 MB of SRAM), which captures,
preprocesses and classifies every frame with an int8 MobileNetV2 entirely on
the chip: no host, no network connection, no external memory.

The project covers the whole path, and measures each step on the hardware:

- **Model**: transfer learning on MobileNetV2 (alpha 0.35), post-training int8
  quantization, and a study of input resolution (96, 128, 160 and 192 pixels,
  three training seeds each).
- **Firmware**: bare-metal C on STM32 HAL, camera capture over DCMI and DMA,
  fixed-point preprocessing, X-CUBE-AI runtime, explicit placement of every
  buffer in the H7 memory domains.
- **Measurement**: cycle-accurate latency per stage (DWT counter), memory
  footprint per region from the ELF, current and energy with a power analyzer,
  and accuracy on frames captured by the device itself, not only on the
  dataset.

![Processing cycle per stage](docs/figures/latency-cycle.svg)

## Key results

Flashed configuration: 160x160 int8 model, firmware built with `-O0`.

| Metric | Value |
|---|---|
| Model size (weights, Flash) | 492,460 B |
| Activation buffer (RAM D1) | 358,912 B |
| Compute per inference | 29.9 M multiply-accumulates |
| Flash used | 32.9% of 2 MB |
| RAM D1 used | 90.7% of 512 KB |
| Inference latency | 126.9 ms, spread of 53 us over 100 runs |
| Full cycle (capture, flip, preprocessing, inference) | 186.6 ms, 5.36 frames/s |
| Optimized firmware (`-Os`, input in the activation buffer, time-optimized network) | 139.9 ms, 7.15 frames/s, RAM D1 84.1% |
| Power while processing | 0.88 W (269 mA at 3.3 V) |
| Energy per classification | 164.9 mJ, 70% of it in the inference |
| Low-power version (clock gating, WFI wait) | 153.0 mJ per classification, -8.7% |
| Accuracy, 675 test images, float32 / int8 | 87.85% / 88.00% (McNemar p = 1.00) |
| Accuracy, printed faces at 31 cm, captured by the device | 98.3% (first 96x96 model: 54.2%) |
| Accuracy, three volunteers, 120 frames | 80.0% (first 96x96 model: 63.3%) |

The main engineering finding is the trade between memory and robustness.
Moving from 96x96 to 160x160 costs 2.8x the compute and 2.8x the activation
memory, and takes RAM D1 to 90.7%; in exchange, the decision margin at the
largest test distance grows and the int8 quantization loss disappears (between
-1.5 and -3.3 points at 96x96, significant in three of four models, and no
detectable change at 160x160). The
activation memory follows exactly `14 r² + 512` bytes for an input of
`r x r`, so 192x192 (516,608 B) no longer fits next to the rest of the
firmware.

See [docs/results.md](docs/results.md) for every table and figure, and
[docs/experiments.md](docs/experiments.md) for how each one was measured.

## System

```mermaid
flowchart LR
    CAM["OV2640<br/>320x240 RGB565"] -->|DCMI + DMA| FB["Frame buffer<br/>RAM D2, 150 KB"]
    FB --> FLIP["Vertical flip<br/>in place"]
    FLIP --> PRE["Crop 240x240<br/>bilinear resize 160x160<br/>RGB565 to int8"]
    PRE --> IN["Network input<br/>RAM D1, 75 KB"]
    IN --> NN["MobileNetV2 int8<br/>X-CUBE-AI runtime<br/>activations in RAM D1"]
    NN --> OUT["P(no glasses)<br/>threshold 0.5"]
```

| Component | Part |
|---|---|
| Board | WeAct Studio MiniSTM32H7xx (STM32H743VIT6, 2 MB Flash, 1 MB SRAM) |
| Camera | OmniVision OV2640, 8-bit DVP, configured over SCCB (I2C) |
| Debug probe | ST-LINK on the SWD pins |
| Power analyzer | Nordic Power Profiler Kit II, source-meter mode, 100 kS/s |
| Enclosure | 3D-printed case that fixes the camera position ([hardware/](hardware)) |

The firmware is described in [docs/architecture.md](docs/architecture.md),
and the model and training pipeline in [docs/model.md](docs/model.md).

## Repository layout

| Path | Contents |
|---|---|
| [`firmware/`](firmware) | STM32CubeMX project (CMake), application code in `Core/Src`, generated network in `X-CUBE-AI/App` |
| [`training/`](training) | Dataset split, training, int8 conversion, evaluation, bit-exact host replica of the device preprocessing |
| [`models/`](models) | The 13 trained networks, each as float32 and int8 `.tflite`: four resolutions x three seeds, plus the first 96x96 model |
| [`analysis/`](analysis) | Scripts that turn the raw measurements into the tables and figures |
| [`data/`](data) | Raw measurements: bench logs, memory footprint, power traces, per-frame predictions ([data/README.md](data/README.md)) |
| [`docs/`](docs) | Architecture, model, experiments, results, X-CUBE-AI reports, figures |
| [`tools/viewer/`](tools/viewer) | PyQt5 viewer and data-collection tool for the USB stream |
| [`hardware/`](hardware) | STL files of the enclosure |

## Quick start

Build and flash the firmware (Arm GNU toolchain, CMake and Ninja on the path):

```bash
cd firmware
cmake --preset Debug
cmake --build build/Debug
STM32_Programmer_CLI -c port=SWD mode=UR -w build/Debug/glasses-detector-firmware.elf -v -rst
```

Watch the live result with the viewer:

```bash
pip install -r tools/viewer/requirements.txt
python tools/viewer/viewer.py
```

Regenerate every figure and table from the measurements in `data/`:

```bash
pip install -r requirements.txt
python analysis/firmware.py
python analysis/classification.py
python analysis/power.py
```

Retraining, re-evaluating and rebuilding the measurement firmware variants
are covered in [docs/reproducing.md](docs/reproducing.md).

## Limitations

The evaluation on captured images uses six printed faces and three volunteers.
It shows how the two resolutions behave on real sensor data, but it is a
description of this sample, not an estimate for a population. The flashed
160x160 model is the seed with the best result at 31 cm; the other two seeds
reach 80.0% and 75.0% there. Resolution and training run were not separated by
a controlled experiment. The dataset faces are synthetic (generated by a GAN),
which is part of why accuracy drops on camera frames.

## Background

This was my undergraduate final project in Electrical Engineering at the
University of Caxias do Sul (UCS), Brazil, 2026. The repository keeps the
engineering artifacts: code, models, raw measurements and the analysis that
produces every number above.

## License

The code written for this project is released under the [MIT License](LICENSE).
The STM32 HAL, CMSIS, USB device library, FatFs and the X-CUBE-AI runtime keep
their own licenses, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

**Resumo em português.** Sistema embarcado de visão computacional que classifica,
no próprio microcontrolador STM32H743, se a pessoa diante da câmera OV2640 usa
óculos, com uma MobileNetV2 quantizada em 8 bits executada pelo X-CUBE-AI. O
repositório reúne o firmware, o treinamento, os 13 modelos, as medições de
latência, memória e consumo de energia feitas na placa e os scripts que geram
todos os gráficos e tabelas. Com o modelo de 160 x 160, o ciclo completo dura
186,6 ms (5,36 quadros por segundo; 7,15 na versão otimizada), ocupa 90,7% da
RAM D1 e consome 164,9 mJ por classificação.
Trabalho de conclusão de curso em Engenharia Elétrica na Universidade de Caxias
do Sul (UCS), 2026.
