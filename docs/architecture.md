# Firmware architecture

The firmware is an STM32CubeMX project for the STM32H743VIT6, built with CMake
and `arm-none-eabi-gcc`. CubeMX generates the peripheral initialization (HAL)
and the network code (X-CUBE-AI 10.2.1); the application lives in
`firmware/Core/Src/main.c`, `preprocess.c`, `ov2640.c`, `usb_stream.c` and
`cycle_timer.h`, inside the CubeMX `USER CODE` blocks so that regenerating the
project keeps it.

There is no RTOS. Each processing cycle runs the same four stages in sequence
on the Cortex-M7 at 480 MHz, with the I-cache and D-cache enabled.

## Processing cycle

```mermaid
sequenceDiagram
    participant S as OV2640
    participant D as DCMI + DMA
    participant C as Cortex-M7
    participant N as X-CUBE-AI runtime
    C->>D: start snapshot capture into frame buffer (RAM D2)
    S-->>D: next frame, 320x240 RGB565
    D-->>C: frame event interrupt
    C->>C: vertical flip, in place
    C->>C: crop 240x240, bilinear resize to 160x160, RGB565 to int8
    C->>N: ai_glasses_1_run(input, output)
    N-->>C: one int8 output, P(no glasses) = (raw + 128) / 256
```

| Stage | Mean time (`-O0`) | What happens |
|---|---:|---|
| Capture | 19.6 ms | DCMI in snapshot mode waits for the start of the next sensor frame and the DMA writes 153,600 B to the frame buffer. The D-cache lines of the buffer are invalidated before and after the transfer. |
| Vertical flip | 1.1 ms | The case holds the sensor upside down; rows are swapped in place. |
| Preprocessing | 38.9 ms | One pass over the 160x160 output pixels: centre crop of 240x240 (columns 40 to 279), bilinear interpolation in Q16.16 with 8-bit weights, RGB565 to RGB888 by bit replication, minus 128 to reach the int8 input range. |
| Inference | 126.9 ms | X-CUBE-AI runtime library (`NetworkRuntime1020_CM7_GCC.a`), int8 kernels, 29.9 M multiply-accumulates. |

The sensor delivers a frame every 23.323 ms (measured). Because the capture
starts a new snapshot only after the previous inference, a cycle always lasts
a whole number of sensor periods: the 186.6 ms of the reference firmware are
8 periods, and any optimization pays off only when it crosses a period
boundary. This is visible in [the optimization results](results.md#firmware-optimizations).

## Memory placement

The STM32H743 has 1 MB of SRAM split into regions on different buses. The
firmware places each large buffer explicitly:

| Region | Size | Contents | Used |
|---|---:|---|---:|
| Flash | 2 MB | code and the 492,460 B of network weights (`.rodata`) | 32.9% |
| AXI SRAM (RAM D1) | 512 KB | activation buffer 358,912 B, network input 76,800 B, X-CUBE-AI structures and other data | 90.7% |
| AHB SRAM (RAM D2) | 288 KB | frame buffer 153,600 B (section `.ram_d2`) | 52.1% |
| DTCM | 128 KB | stack and heap, 2 KB each | 3.1% |
| ITCM, RAM D3 | 64 KB each | unused | 0% |

![Memory occupancy per region](figures/memory-regions.svg)

Design choices behind this map:

- **Activations in RAM D1.** The activation buffer is the largest object and
  is touched by every layer; it sits in the 512 KB AXI SRAM, the only region
  large enough. Its size is the peak of simultaneously live tensors computed
  by X-CUBE-AI, and for this network it follows `14 r² + 512` bytes for an
  `r x r` input: the peak is always at the first expansion layer. The
  project kept a budget of 380,000 B for activations, which leaves 144,288 B
  of D1 for the input buffer and everything else; it holds up to r = 164.
- **Frame buffer in RAM D2.** RAM D2 sits in the same domain as the DMA
  controllers and is otherwise unused, so the camera frame goes there and does
  not compete with the network. Its clocks are off after reset and are
  enabled before the first access.
- **One frame buffer.** Two 153,600 B buffers fit neither in D1 next to the
  network nor together in D2. Double buffering would only overlap the USB
  transfer of the debug stream with compute, so the firmware keeps one.
- **Network input inside the activation buffer (optional).** The network is
  generated with `allocate-inputs`, so X-CUBE-AI reserves an input slot inside
  the activation buffer. With `NET_INPUT_IN_ACTS=1`, the preprocessing writes
  straight into that slot and the separate 76,800 B input buffer disappears:
  RAM D1 drops from 90.71% to 76.06% with no change in timing. The input is
  overwritten by the inference, which is harmless because each cycle writes a
  new one.

Two compile-time checks protect the only coupling that the generated code
does not enforce, the input size: `preprocess.h` decides how many pixels are
written, the generated `glasses_1.h` decides how large the input buffer is.
A `_Static_assert` on both fails the build if the network is regenerated for
another resolution and `PP_MODEL_SIZE` is not updated.

## Network code

`X-CUBE-AI/App` holds the network generated from
`models/glasses_detector_160_int8.tflite` with the default *balanced*
optimization. `X-CUBE-AI/App-time` holds the same model generated with the
*time* optimization, selected at build time with
`-DNET_APP_DIR=X-CUBE-AI/App-time`. The time-optimized network runs the
inference in 106.9 ms instead of 126.9 ms (0.583 instead of 0.491
multiply-accumulates per clock cycle), at the cost of a 401,184 B activation
buffer instead of 358,912 B. Combined with the input inside the activation
buffer, it ends at 84.1% of RAM D1, below the reference.

The X-CUBE-AI static analysis and generation reports for each resolution are
in [`docs/xcube-ai/`](xcube-ai). The 192x192 analysis shows 516,608 B of
activations: the network alone would take 98.5% of RAM D1.

## Application modes

`APP_MODE` selects what the firmware does after start-up:

| `APP_MODE` | Name | Purpose |
|---:|---|---|
| 1 | `MODE_SINGLE_INFERENCE` | Capture one frame, save it raw to the microSD card (FatFs), classify it and stop: the stand-alone edge use, with no host. |
| 2 | `MODE_USB_STREAM` (default) | Continuous capture and classification; each frame is sent over USB CDC with the raw output and the stage times, for the [viewer](../tools/viewer) and data collection. |
| 3 | `MODE_LATENCY_BENCH` | Equivalence tests on fixed inputs and frames, then the cycle-accurate latency bench over USART1. No USB, no SD card. |
| 4 | `MODE_POWER` | Repeats a 36 s sequence of phases (rest, full cycle, inference only, preprocessing only, capture only) for current measurement; GPIO PB0 and PB1 mark inference and capture. |

Build options, all passed as CMake cache variables (`-D<NAME>=<value>`):

| Option | Default | Effect |
|---|---|---|
| `APP_MODE` | 2 | Application mode above |
| `NET_APP_DIR` | `X-CUBE-AI/App` | Directory of the generated network, e.g. `X-CUBE-AI/App-time` |
| `NET_INPUT_IN_ACTS` | 0 | Preprocessing writes into the input slot of the activation buffer |
| `NET_INPUT_SELFTEST` | 0 | Keeps both input paths and checks, frame by frame, that they give the same input bytes and output |
| `CPU_CACHES` | 3 | Bit 0 I-cache, bit 1 D-cache: lower values disable them after start-up, to measure what they are worth |
| `POWER_AB` | 0 | In `MODE_POWER`, alternate the reference configuration with a low-power one every sequence |
| `CMAKE_BUILD_TYPE` | Debug | `Debug` is `-O0 -g3`, `Release` is `-Os` |

The measurements in this repository use the `Debug` build (`-O0`) as the
reference. The inference runs inside the precompiled X-CUBE-AI library, which
the compiler flags do not affect; only the application code (capture, flip,
preprocessing) changes with the optimization level. With `-Os` the
preprocessing drops from 38.9 ms to 11.4 ms and the inference stays at
126.9 ms.

## Timing instrumentation

Every time in this project comes from the Cortex-M7 DWT cycle counter
(`cycle_timer.h`), 2.08 ns per tick at 480 MHz. At start-up the firmware times
a 100 ms `HAL_Delay` to check the counter and the conversion. The latency
bench then:

1. runs 20 back-to-back captures with no processing in between: the interval
   between two of them is the sensor frame period;
2. processes 103 consecutive frames, discards the first 3 and reports, for
   each stage and for the whole cycle (start of one capture to the start of
   the next), the mean, minimum and maximum over the remaining 100, followed
   by one CSV row per cycle.

The output of each bench run is kept verbatim in [`data/bench/`](../data/bench).

## Low-power configuration

`POWER_AB=1` alternates the reference firmware (A) with a version (B) that
changes nothing in the computation:

- the wait for the camera frame uses `WFI` instead of polling: the core sleeps
  while DCMI and DMA move the frame and wakes on each interrupt;
- the USB OTG FS, HSI48 and SDMMC1 clocks are turned off (unused in this mode);
- USART1, I2C1, Flash, ITCM, DTCM and AXI SRAM clocks are gated while the core
  sleeps; DCMI, DMA and RAM D2 keep running.

The number of repetitions per phase is the same in A and B, so the timing does
not change. The current during capture halves and the energy per
classification drops by 8.7% ([results](results.md#power-and-energy)).
