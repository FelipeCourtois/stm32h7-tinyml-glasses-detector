/* USER CODE BEGIN Header */
/**
 ******************************************************************************
 * @file           : main.c
 * @brief          : Main program body
 ******************************************************************************
 * @attention
 *
 * Copyright (c) 2026 STMicroelectronics.
 * All rights reserved.
 *
 * This software is licensed under terms that can be found in the LICENSE file
 * in the root directory of this software component.
 * If no LICENSE file comes with this software, it is provided AS-IS.
 *
 ******************************************************************************
 */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "main.h"
#include "dcmi.h"
#include "dma.h"
#include "fatfs.h"
#include "i2c.h"
#include "sdmmc.h"
#include "usart.h"
#include "usb_device.h"
#include "gpio.h"

/* Private includes ----------------------------------------------------------*/
/* USER CODE BEGIN Includes */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "glasses_1.h"
#include "glasses_1_data.h"
#include "ov2640.h"
#include "preprocess.h"
#include "usb_stream.h"
#include "cycle_timer.h"
/* USER CODE END Includes */

/* Private typedef -----------------------------------------------------------*/
/* USER CODE BEGIN PTD */

/* USER CODE END PTD */

/* Private define ------------------------------------------------------------*/
/* USER CODE BEGIN PD */

/* Application operating modes ---------------------------------------------- */
#define MODE_SINGLE_INFERENCE   1   /**< @brief Capture once, save to SD, infer, stop */
#define MODE_USB_STREAM         2   /**< @brief Continuous capture + infer + USB CDC TX */
#define MODE_LATENCY_BENCH      3   /**< @brief Cycle-accurate per-stage latency, UART only */
#define MODE_POWER              4   /**< @brief Current measurement: pipeline/idle phases, GPIO markers */

/* MODE_POWER: runs on its own from power-on, for a current meter that only
 * sees the supply (Nordic PPK2, multimeter, shunt). A fixed sequence of phases
 * repeats forever, each one a single kind of work, so the average current of
 * each stage can be read by selecting that stretch of the trace:
 *
 *   idle 5 s | full cycle 10 s | idle 2 s | inference only 5 s | idle 2 s |
 *   preprocessing only 5 s | idle 2 s | capture only 5 s | (repeat, 36 s)
 *
 * "idle" is WFI with the sensor still on (SysTick wakes the core every 1 ms).
 * The full cycle is the pipeline of MODE_LATENCY_BENCH (capture, flip,
 * preprocess, inference, no USB traffic). The 10 s phase is the only long
 * work phase, which tells where the sequence starts on a screenshot. Two
 * header pins mark the stages for a logic input: POWER_INF high during each
 * inference, POWER_CAP high while waiting for and receiving a frame. The LED
 * stays fixed so it adds nothing that changes between phases. One UART line
 * per phase (repetitions and duration) allows checking it on the bench. */
#ifndef POWER_SCALE_MS
#define POWER_SCALE_MS          1000u        /* phase durations below are in seconds */
#endif
#ifndef POWER_MARKS
#define POWER_MARKS             1            /* 0: no marker pins (timing check) */
#endif
#define POWER_MARK_PORT         GPIOB
#define POWER_INF_PIN           GPIO_PIN_0   /* PB0 */
#define POWER_CAP_PIN           GPIO_PIN_1   /* PB1 */

/* POWER_AB (MODE_POWER only): the 36 s sequence alternates between
 * two configurations in the same recording, so both share the supply, the
 * temperature and the instrument:
 *
 *   A (first after power-on): the reference firmware — USB and SD
 *     initialised and clocked, peripheral clocks kept during WFI, and the
 *     capture waits for the frame in a busy loop.
 *   B: three changes that do not touch the computation —
 *     1. the capture waits for the frame with WFI (DCMI and DMA keep running in
 *        CSleep; the frame interrupt or the 1 ms SysTick wakes the core);
 *     2. USB OTG FS, its HSI48 oscillator and SDMMC1, which this mode never
 *        uses, are clocked off (as if they had not been initialised);
 *     3. the clocks of what is not needed while the core sleeps are gated in
 *        CSleep (RCC xxxLPEN = 0): USART1 (blocking TX only), I2C1, Flash,
 *        ITCM, DTCM and AXI SRAM. DMA1, DCMI, the D2 SRAMs (frame buffer) and
 *        the GPIOs stay clocked, since the capture runs during WFI.
 *
 * The UART prints "POWER seq A"/"POWER seq B" at the start of each sequence.
 * In B, the DWT cycle counter stops while the core sleeps, so the time per
 * repetition it gives for the capture and the full cycle counts only the time
 * awake; the real period is the phase duration over the repetitions, which is
 * the same as in A (measured: 209.8 ms per cycle, 23.3 ms per capture).
 * POWER_AB = 0 (default) builds exactly the reference firmware. */
#ifndef POWER_AB
#define POWER_AB                0
#endif

/* Select the active application mode at compile time. A build may override it
 * with -DAPP_MODE=<n> (cmake -DAPP_MODE=3 for the latency bench) so the bench
 * variants never require editing this line. */
#ifndef APP_MODE
#define APP_MODE                MODE_USB_STREAM
#endif

/* USER CODE END PD */

/* Private macro -------------------------------------------------------------*/
/* USER CODE BEGIN PM */

/* USER CODE END PM */

/* Private variables ---------------------------------------------------------*/

/* USER CODE BEGIN PV */

/** @defgroup FatFS_Variables FatFS
 * @{ */
FATFS FatFs;
FRESULT fres;
/** @} */

/** @defgroup AI_Variables X-CUBE-AI
 * @{ */
ai_handle glasses_net = AI_HANDLE_NULL;

AI_ALIGNED(32)
static uint8_t activations[AI_GLASSES_1_DATA_ACTIVATIONS_SIZE];

/* Where the preprocessing writes the network input. The model is generated
 * with allocate-inputs, so X-CUBE-AI reserves an input slot inside the
 * activations buffer. NET_INPUT_IN_ACTS=1 writes straight into that slot and
 * drops the separate in_data buffer (76 800 bytes of RAM D1 at 160x160);
 * 0 keeps in_data, as in the reference firmware.
 * NET_INPUT_SELFTEST=1 keeps both and checks, frame by frame, that the two
 * paths give the same input bytes and the same raw output. */
#ifndef NET_INPUT_IN_ACTS
#define NET_INPUT_IN_ACTS   0
#endif
#ifndef NET_INPUT_SELFTEST
#define NET_INPUT_SELFTEST  0
#endif
#if (NET_INPUT_IN_ACTS || NET_INPUT_SELFTEST) && !defined(AI_GLASSES_1_INPUTS_IN_ACTIVATIONS)
#error "the input slot needs the network generated with allocate-inputs"
#endif

/* CPU caches left on after start-up: bit 0 = I-Cache, bit 1 = D-Cache. The
 * CubeMX code always enables both; anything below 3 turns the missing ones
 * back off right after HAL_Init, to measure what the caches are worth.
 * 3 is the reference firmware. */
#ifndef CPU_CACHES
#define CPU_CACHES          3
#endif

#if !NET_INPUT_IN_ACTS || NET_INPUT_SELFTEST
AI_ALIGNED(32)
static ai_i8 in_data[AI_GLASSES_1_IN_1_SIZE_BYTES];
#endif

static ai_i8 *net_in;       /**< buffer the preprocessing writes into */
static ai_i8 *net_in_slot;  /**< input slot X-CUBE-AI reserves in the activations */

/* The input tensor has TWO independent sources of truth: PP_MODEL_SIZE in
 * preprocess.h, which decides how many pixels preprocess_frame() writes, and
 * AI_GLASSES_1_IN_1_SIZE_BYTES, generated by CubeMX from the .tflite, which
 * decides how large in_data is. Nothing links them.
 *
 * If one is changed without regenerating the other, preprocess_frame() overruns
 * in_data and corrupts whatever .bss follows it. Going 96 -> 160 without
 * regenerating would write 76800 bytes into a 27648-byte buffer: 48 KB of
 * silent corruption that still compiles, still flashes, and still runs.
 *
 * Fail at build time instead. */
_Static_assert(PP_MODEL_SIZE * PP_MODEL_SIZE * 3 == AI_GLASSES_1_IN_1_SIZE_BYTES,
               "preprocess.h and the X-CUBE-AI model disagree on the input size: "
               "regenerate the network in CubeMX, or fix PP_MODEL_SIZE");
_Static_assert(AI_GLASSES_1_IN_1_WIDTH == PP_MODEL_SIZE &&
               AI_GLASSES_1_IN_1_HEIGHT == PP_MODEL_SIZE,
               "the model expects a different input resolution than preprocess.h produces");

AI_ALIGNED(32)
static ai_i8 out_data[AI_GLASSES_1_OUT_1_SIZE_BYTES];

static ai_buffer *ai_input;
static ai_buffer *ai_output;
/** @} */

/* Frame buffer for DCMI capture.
 * QVGA 320x240 in RGB565 = 320 * 240 * 2 = 153600 bytes.
 * Aligned to 32 bytes for DMA compatibility with Cortex-M7 D-Cache. */
#define FRAME_W 320
#define FRAME_H 240
#define FRAME_BPP 2 /* Bytes per pixel (RGB565 = 2) */
#define FRAME_SIZE (FRAME_W * FRAME_H * FRAME_BPP)

/* Single frame buffer, parked in the D2 domain SRAM (0x30000000), which the
 * project otherwise leaves unused and where the DMA controllers themselves
 * live, so DCMI reaches it natively.
 *
 * One buffer, not a ping-pong pair: with the 160x160 model the activation
 * buffer alone is 358,912 B and holds D1 at ~91%, and two 153,600 B frames do
 * not fit together in the 288 KB of D2. Double buffering would only overlap
 * the USB transfer of the debug stream with compute; every measurement mode
 * (MODE_LATENCY_BENCH, MODE_POWER) is single-buffered by design.
 *
 * The .ram_d2 section is NOLOAD and is not zeroed by the startup code; that
 * is harmless here because DMA overwrites the buffer before any read. */
AI_ALIGNED(32)
static uint8_t frame_buffer[FRAME_SIZE] __attribute__((section(".ram_d2")));

/* Flag set by DCMI interrupt when a complete frame has been captured */
volatile uint8_t frame_captured = 0;
#if APP_MODE == MODE_POWER && POWER_AB
/** @brief Configuration B of POWER_AB in effect (see power_opt_apply()). */
static uint8_t power_opt = 0;
/** @brief Passes through the capture wait loop: millions per phase while it
 *  spins (A), a few per frame when it sleeps (B). Printed at each phase end. */
static uint32_t power_wait_iter = 0;
/** @brief The same per-phase report as the UART, kept in RAM so it can be read
 *  over SWD without a serial adapter: connect under reset (the core halts
 *  before the startup code clears .bss) and read the symbol @c power_log. */
#define POWER_LOG_N 32u
typedef struct {
    uint32_t magic;          /* 0x504F5752 "POWR" once the first phase ends */
    uint32_t phases;         /* phases ended since power-on */
    uint32_t warnings;       /* capture timeouts + inference failures */
    uint32_t rcc_b[6];       /* RCC_CR, AHB1ENR, AHB3ENR, AHB3LPENR, APB1LLPENR, APB2LPENR in B */
    struct {
        uint8_t  cfg;        /* 0 = A, 1 = B */
        uint8_t  kind;       /* 0 idle, 1 cycle, 2 inference, 3 preprocess, 4 capture */
        uint16_t n_rep;
        uint32_t ms;
        uint32_t us_each;
        uint32_t wait_iter;
        int32_t  out_raw;    /* raw network output of the last inference (-128..127) */
        uint32_t frame_sum;  /* byte sum of the last frame captured (0 if none) */
    } e[POWER_LOG_N];
} power_log_t;
power_log_t power_log __attribute__((used));
static void power_opt_apply(uint8_t on);
#endif

/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
void SystemClock_Config(void);
static void MPU_Config(void);
/* USER CODE BEGIN PFP */
/* Redirect printf output to UART */
int _write(int file, char *ptr, int len);

/* SD card read/write test */
void mount_SD_Card(void);

/* Initialize the neural network */
static int ai_init(void);

/* Run a single inference pass */
static int ai_run_inference(void);

/* Capture a single DCMI frame into dst, blocking until completion */
static int camera_capture_frame(uint8_t *dst, uint32_t timeout_ms);

/* Vertical flip RGB565 frame in place (swap rows) */
static void flip_frame_vertical(uint8_t *frame);

/* Saturating uint32 → uint8 conversion */
static inline uint8_t clamp_u8(uint32_t v) { return (v > 255u) ? 255u : (uint8_t)v; }

#if APP_MODE == MODE_USB_STREAM
/* Report a streamer return code, but only when it changes. The loop runs
 * several times a second and an unplugged cable would otherwise flood the
 * UART with the same line. */
static void usb_stream_report_rc(int rc)
{
    static int prev_rc = USB_STREAM_OK;
    if (rc != prev_rc) {
        printf("usb_stream tx rc=%d\r\n", rc);
        prev_rc = rc;
    }
}
#endif

/* Cycle-accurate per-stage latency benchmark (DWT-based, UART report) */
static void run_latency_bench(void);
static void run_fixed_input_test(int n_inputs);
static void run_fixed_frame_test(int n_frames);
#if NET_INPUT_SELFTEST
static void run_input_selftest(int n_frames);
#endif

/* USER CODE END PFP */

/* Private user code ---------------------------------------------------------*/
/* USER CODE BEGIN 0 */
/**
 * @brief  DCMI frame event callback — called by HAL when a full frame
 *         has been transferred from the camera to RAM via DMA.
 *
 * @details This interrupt fires at each VSYNC (end of frame).
 *          We set a flag that the main loop checks to process the frame.
 */
void HAL_DCMI_FrameEventCallback(DCMI_HandleTypeDef *hdcmi)
{
    frame_captured = 1;
}
/* USER CODE END 0 */

/**
  * @brief  The application entry point.
  * @retval int
  */
int main(void)
{

  /* USER CODE BEGIN 1 */

  /* USER CODE END 1 */

  /* MPU Configuration--------------------------------------------------------*/
  MPU_Config();

  /* Enable the CPU Cache */

  /* Enable I-Cache---------------------------------------------------------*/
  SCB_EnableICache();

  /* Enable D-Cache---------------------------------------------------------*/
  SCB_EnableDCache();

  /* MCU Configuration--------------------------------------------------------*/

  /* Reset of all peripherals, Initializes the Flash interface and the Systick. */
  HAL_Init();

  /* USER CODE BEGIN Init */
#if !(CPU_CACHES & 2)
  SCB_DisableDCache();   /* cleans and invalidates before turning it off */
#endif
#if !(CPU_CACHES & 1)
  SCB_DisableICache();
#endif
  /* USER CODE END Init */

  /* Configure the system clock */
  SystemClock_Config();

  /* USER CODE BEGIN SysInit */
  /* Power up the D2 domain SRAM. Its RCC_AHB2ENR enable bits come out of
   * reset cleared, so the region at 0x30000000 does not respond until this
   * runs — and the frame buffer lives there. Must happen before any access to
   * the .ram_d2 section. */
  __HAL_RCC_D2SRAM1_CLK_ENABLE();
  __HAL_RCC_D2SRAM2_CLK_ENABLE();
  __HAL_RCC_D2SRAM3_CLK_ENABLE();
  /* USER CODE END SysInit */

  /* Initialize all configured peripherals */
  MX_GPIO_Init();
  MX_DMA_Init();
  MX_DCMI_Init();
  MX_SDMMC1_SD_Init();
  MX_USART1_UART_Init();
  MX_FATFS_Init();
  MX_I2C1_Init();
  MX_USB_DEVICE_Init();
  /* USER CODE BEGIN 2 */
    printf("Peripherals init OK\r\n");

    /* Enable and sanity-check the DWT cycle counter. Timing a known 100 ms
     * HAL_Delay confirms the counter runs and the cycles-to-us conversion is
     * correct before any pipeline stage relies on it. */
    cycle_timer_init();
    {
        uint32_t c0 = cycle_timer_now();
        HAL_Delay(100);
        uint32_t cyc = cycle_timer_diff(c0, cycle_timer_now());
        printf("DWT sanity: SystemCoreClock=%lu Hz, 100ms = %lu cycles = %lu us\r\n",
               (unsigned long)SystemCoreClock,
               (unsigned long)cyc,
               (unsigned long)cycles_to_us(cyc));
    }

#if APP_MODE == MODE_SINGLE_INFERENCE
    /* Mount SD card (only needed when persisting the captured frame). */
    mount_SD_Card();
#endif

    /* Probe and bring up the OV2640 — required in both modes. */
    if (HAL_I2C_IsDeviceReady(&hi2c1, OV2640_ADDR, 3, 1000) != HAL_OK) {
        printf("FATAL: OV2640 not responding on I2C1\r\n");
        Error_Handler();
    }
    ov2640_mco1_init();
    HAL_Delay(100);
    ov2640_write_reg(&hi2c1, REG_BANK_SEL, BANK_SENSOR);
    if (ov2640_init(&hi2c1) != HAL_OK) {
        printf("FATAL: OV2640 init failed\r\n");
        Error_Handler();
    }
    printf("OV2640 init OK\r\n");

    /* Bring up the network in both modes. */
    if (ai_init() != 0) {
        printf("FATAL: AI init failed\r\n");
        Error_Handler();
    }
    printf("X-CUBE-AI ready (acts=%u B, weights=%u B)\r\n",
           (unsigned)AI_GLASSES_1_DATA_ACTIVATIONS_SIZE,
           (unsigned)AI_GLASSES_1_DATA_WEIGHTS_SIZE);

#if APP_MODE == MODE_LATENCY_BENCH
    /* Measure per-stage latency and report over UART. Runs once; the main
     * loop then idles. No SD or USB is used, so nothing pollutes the timing. */
    run_fixed_input_test(30);
    run_fixed_frame_test(10);
#if NET_INPUT_SELFTEST
    run_input_selftest(30);
#endif
    run_latency_bench();
#endif

#if APP_MODE == MODE_SINGLE_INFERENCE
    /* ── Single-shot path: capture → SD save → preprocess → infer ─── */
    HAL_Delay(2000);  /* Give the AGC/AWB time to settle. */

    printf("\r\n=== DCMI: Capturing frame ===\r\n");
    if (camera_capture_frame(frame_buffer, 3000) != 0) {
        printf("ERROR: frame capture timed out\r\n");
        Error_Handler();
    }
    printf("  Frame captured (%d bytes)\r\n", FRAME_SIZE);

    /* Persist raw RGB565 frame to SD card. */
    printf("  Saving to SD card...\r\n");
    FIL img_file;
    UINT bw;
    fres = f_open(&img_file, "frame.raw", FA_CREATE_ALWAYS | FA_WRITE);
    if (fres == FR_OK) {
        fres = f_write(&img_file, frame_buffer, FRAME_SIZE, &bw);
        f_close(&img_file);
        if (fres == FR_OK && bw == FRAME_SIZE) {
            printf("  Saved frame.raw (%u bytes)\r\n", bw);
        } else {
            printf("  ERROR: f_write failed (code %d, wrote %u)\r\n", fres, bw);
        }
    } else {
        printf("  ERROR: f_open failed (code %d)\r\n", fres);
    }

    printf("[2/3] Preprocessing...\r\n");
    preprocess_frame(frame_buffer, net_in, PP_RESIZE_BILINEAR, 0);
    printf("  Preprocess done in %lu ms\r\n", preprocess_get_time_ms());

    printf("[3/3] Running inference...\r\n");
    uint32_t t_start = HAL_GetTick();
    if (ai_run_inference() != 0) {
        printf("FATAL: Inference failed\r\n");
        Error_Handler();
    }
    uint32_t t_end = HAL_GetTick();

    int8_t output_raw = ((ai_i8 *)out_data)[0];
    float prob = (output_raw + 128) * 0.003906f;
    const char *label = (prob < 0.5f) ? "wearing_glasses" : "no_glasses";

    printf("\r\n============================================================\r\n");
    printf("  CAMERA INFERENCE RESULT\r\n");
    printf("============================================================\r\n");
    printf("  Raw int8 output:    %d\r\n", output_raw);
    printf("  Probability:        0.%03d\r\n", (int)(prob * 1000));
    printf("  Classification:     %s\r\n", label);
    printf("  Preprocess time:    %lu ms\r\n", preprocess_get_time_ms());
    printf("  Inference time:     %lu ms\r\n", t_end - t_start);
    printf("  Total pipeline:     %lu ms\r\n", preprocess_get_time_ms() + (t_end - t_start));
    printf("============================================================\r\n");
#endif /* MODE_SINGLE_INFERENCE */

#if APP_MODE == MODE_USB_STREAM
    /* Initialise the USB streamer and wait for host enumeration. */
    usb_stream_init();
    printf("Waiting for USB host enumeration...\r\n");
    if (usb_stream_wait_configured(10000) != USB_STREAM_OK) {
        printf("WARN: USB not configured after 10 s — will keep trying in loop\r\n");
    } else {
        printf("USB CDC configured. Starting frame stream.\r\n");
    }
    HAL_Delay(500);  /* Let the AGC/AWB settle before streaming. */
#endif

#if APP_MODE == MODE_POWER
    {
        GPIO_InitTypeDef gi = {0};
        __HAL_RCC_GPIOB_CLK_ENABLE();
        HAL_GPIO_WritePin(POWER_MARK_PORT, POWER_INF_PIN | POWER_CAP_PIN, GPIO_PIN_RESET);
        gi.Pin   = POWER_INF_PIN | POWER_CAP_PIN;
        gi.Mode  = GPIO_MODE_OUTPUT_PP;
        gi.Pull  = GPIO_NOPULL;
        gi.Speed = GPIO_SPEED_FREQ_LOW;
        HAL_GPIO_Init(POWER_MARK_PORT, &gi);
    }
    HAL_GPIO_WritePin(GPIOE, GPIO_PIN_3, GPIO_PIN_RESET);   /* LED fixed */
    printf("POWER mode: idle 5 | cycle 10 | idle 2 | inference 5 | idle 2 | "
           "preprocess 5 | idle 2 | capture 5 (s); PB0 = inference, PB1 = capture\r\n");
    /* One capture and preprocess so the inference-only phase always works on
     * a real input, then let the AGC/AWB settle. */
    if (camera_capture_frame(frame_buffer, 1000) == 0) {
        flip_frame_vertical(frame_buffer);
        preprocess_frame(frame_buffer, net_in, PP_RESIZE_BILINEAR, 0);
    }
    HAL_Delay(500);
#endif
  /* USER CODE END 2 */

  /* Infinite loop */
  /* USER CODE BEGIN WHILE */
    while (1) {
    /* USER CODE END WHILE */

    /* USER CODE BEGIN 3 */
#if APP_MODE == MODE_USB_STREAM
        /* ── Continuous capture → preprocess → infer → USB CDC TX ───
         *
         * Single-buffered (see frame_buffer): the packet started in the last
         * iteration must be fully on the wire before the capture below
         * overwrites the buffer it reads from, so the loop period here is
         * compute + USB transfer. MODE_LATENCY_BENCH measures the pipeline
         * alone, without the USB stream. */

        /* If the cable was unplugged or the host is not configured yet,
         * pause briefly and retry. Avoids burning CPU pushing into a
         * disconnected endpoint. */
        if (!usb_stream_is_ready()) {
            /* Drop whatever was in flight so the buffer stays free. */
            (void)usb_stream_tx_wait(0);
            HAL_GPIO_TogglePin(GPIOE, GPIO_PIN_3);
            HAL_Delay(200);
            continue;
        }

        /* 1. Wait for the previous packet to finish. This has to happen
         *    before the capture, not after the inference: with a single
         *    buffer, capturing while the streamer is still reading would
         *    tear the frame going out. */
        int rc = usb_stream_tx_wait(USB_STREAM_TX_TIMEOUT_MS);
        if (rc != USB_STREAM_OK) {
            usb_stream_report_rc(rc);
            HAL_Delay(10);
            continue;
        }

        /* 2. Capture one DCMI frame. */
        if (camera_capture_frame(frame_buffer, 1000) != 0) {
            printf("WARN: DCMI capture timeout\r\n");
            continue;
        }

        /* 3. Software vertical flip: the case holds the sensor upside down. */
        flip_frame_vertical(frame_buffer);

        /* 4. Preprocess to int8 model input. The frame is now already
         *    flipped in place, so we pass flip_v=0 here. */
        preprocess_frame(frame_buffer, net_in, PP_RESIZE_BILINEAR, 0);
        uint32_t pp_ms = preprocess_get_time_ms();

        /* 5. Run inference. */
        uint32_t inf_start = HAL_GetTick();
        if (ai_run_inference() != 0) {
            printf("WARN: inference failed\r\n");
            continue;
        }
        uint32_t inf_ms = HAL_GetTick() - inf_start;

        int8_t raw_out = ((ai_i8 *)out_data)[0];
        /* prob = (raw + 128) * scale, with scale ≈ 1/256 → equivalent to
         * (raw + 128) for the [0,255] mapping we need. */
        int prob_i = (int)raw_out + 128;
        if (prob_i < 0)   prob_i = 0;
        if (prob_i > 255) prob_i = 255;

        /* 6. Hand the frame to the streamer. It drains from the USB
         *    interrupt; the next iteration waits for it at step 1. */
        rc = usb_stream_send_frame_async(frame_buffer,
                                         raw_out,
                                         (uint8_t)prob_i,
                                         clamp_u8(pp_ms),
                                         clamp_u8(inf_ms));
        if (rc != USB_STREAM_OK) {
            usb_stream_report_rc(rc);
            HAL_Delay(10);
            continue;
        }

        /* 7. FPS report every 10 frames. */
        static uint32_t frame_count = 0;
        static uint32_t window_start = 0;
        if (window_start == 0) {
            window_start = HAL_GetTick();
        }
        frame_count++;
        if (frame_count >= 10) {
            uint32_t now = HAL_GetTick();
            uint32_t elapsed = now - window_start;
            uint32_t fps_x10 = (elapsed > 0) ? (frame_count * 10000u / elapsed) : 0;
            printf("FPS=%lu.%lu  pp=%lums  inf=%lums  out=%d\r\n",
                   fps_x10 / 10, fps_x10 % 10, pp_ms, inf_ms, raw_out);
            HAL_GPIO_TogglePin(GPIOE, GPIO_PIN_3);
            frame_count = 0;
            window_start = now;
        }

        /* Light throttle: gives the USB host a slot to drain its read
         * buffer and keeps the bus from being permanently saturated. */
        HAL_Delay(1);
#elif APP_MODE == MODE_POWER
        enum { PH_IDLE, PH_CYCLE, PH_INFER, PH_PREPROC, PH_CAPTURE };
        static const struct { uint8_t kind; uint8_t secs; } seq[] = {
            { PH_IDLE, 5 }, { PH_CYCLE, 10 }, { PH_IDLE, 2 }, { PH_INFER, 5 },
            { PH_IDLE, 2 }, { PH_PREPROC, 5 }, { PH_IDLE, 2 }, { PH_CAPTURE, 5 },
        };
        static const char *const names[] = { "idle", "cycle", "inference", "preprocess", "capture" };
        static uint32_t phase_start = 0;
        static uint32_t ph = 0;
        static uint32_t n_rep = 0;
        static uint64_t sum_cyc = 0;
        static uint32_t last_start = 0;
        uint32_t now = HAL_GetTick();
        if (phase_start == 0) {
            phase_start = now;
#if POWER_AB
            printf("POWER seq A\r\n");
#endif
            printf("POWER phase %s\r\n", names[seq[ph].kind]);
        }
        if (now - phase_start >= (uint32_t)seq[ph].secs * POWER_SCALE_MS) {
            /* Mean time per repetition: from start to start in the full
             * cycle (sensor-locked), of the work itself in the others. */
            uint32_t div = (seq[ph].kind == PH_CYCLE) ? (n_rep > 1 ? n_rep - 1 : 1)
                                                       : (n_rep ? n_rep : 1);
            printf("POWER end %s: %lu in %lu ms, %lu us each\r\n", names[seq[ph].kind],
                   (unsigned long)n_rep, (unsigned long)(now - phase_start),
                   (unsigned long)cycles_to_us((uint32_t)(sum_cyc / div)));
#if POWER_AB
            printf("POWER wait loops: %lu\r\n", (unsigned long)power_wait_iter);
            {
                uint32_t k = power_log.phases % POWER_LOG_N;
                power_log.e[k].cfg       = power_opt;
                power_log.e[k].kind      = seq[ph].kind;
                power_log.e[k].n_rep     = (uint16_t)n_rep;
                power_log.e[k].ms        = now - phase_start;
                power_log.e[k].us_each   = cycles_to_us((uint32_t)(sum_cyc / div));
                power_log.e[k].wait_iter = power_wait_iter;
                power_log.e[k].out_raw   = (seq[ph].kind == PH_CYCLE || seq[ph].kind == PH_INFER)
                                           ? (int32_t)out_data[0] : 0;
                power_log.e[k].frame_sum = 0;
                if (seq[ph].kind == PH_CYCLE || seq[ph].kind == PH_CAPTURE) {
                    /* The cycle flips the frame in place; a byte sum does not change. */
                    for (uint32_t j = 0; j < FRAME_SIZE; j++) {
                        power_log.e[k].frame_sum += frame_buffer[j];
                    }
                }
                power_log.phases++;
                power_log.magic = 0x504F5752u;
            }
            power_wait_iter = 0;
#endif
            ph = (ph + 1u) % (sizeof seq / sizeof seq[0]);
#if POWER_AB
            if (ph == 0) {
                power_opt_apply(!power_opt);
                printf("POWER seq %c\r\n", power_opt ? 'B' : 'A');
            }
            phase_start = HAL_GetTick();   /* after the switch, which waits for HSI48 */
#else
            phase_start = now;
#endif
            n_rep = 0;
            sum_cyc = 0;
            last_start = 0;
            printf("POWER phase %s\r\n", names[seq[ph].kind]);
        }

        const uint8_t kind = seq[ph].kind;
        if (kind == PH_IDLE) {
            __WFI();   /* SysTick wakes the core every 1 ms */
            continue;
        }
        const uint32_t c_start = cycle_timer_now();
        if (kind == PH_CYCLE && last_start != 0) {
            sum_cyc += cycle_timer_diff(last_start, c_start);
        }
        last_start = c_start;

        if (kind == PH_CYCLE || kind == PH_CAPTURE) {
#if POWER_MARKS
            HAL_GPIO_WritePin(POWER_MARK_PORT, POWER_CAP_PIN, GPIO_PIN_SET);
#endif
            int cap_rc = camera_capture_frame(frame_buffer, 1000);
#if POWER_MARKS
            HAL_GPIO_WritePin(POWER_MARK_PORT, POWER_CAP_PIN, GPIO_PIN_RESET);
#endif
            if (cap_rc != 0) {
                printf("WARN: DCMI capture timeout\r\n");
#if POWER_AB
                power_log.warnings++;
#endif
                continue;
            }
        }
        if (kind == PH_CYCLE || kind == PH_PREPROC) {
            flip_frame_vertical(frame_buffer);
            preprocess_frame(frame_buffer, net_in, PP_RESIZE_BILINEAR, 0);
        }
        if (kind == PH_CYCLE || kind == PH_INFER) {
#if POWER_MARKS
            HAL_GPIO_WritePin(POWER_MARK_PORT, POWER_INF_PIN, GPIO_PIN_SET);
#endif
            int inf_rc = ai_run_inference();
#if POWER_MARKS
            HAL_GPIO_WritePin(POWER_MARK_PORT, POWER_INF_PIN, GPIO_PIN_RESET);
#endif
            if (inf_rc != 0) {
                printf("WARN: inference failed\r\n");
#if POWER_AB
                power_log.warnings++;
#endif
                continue;
            }
        }
        if (kind != PH_CYCLE) {
            sum_cyc += cycle_timer_diff(c_start, cycle_timer_now());
        }
        n_rep++;
#else
        /* Single-inference mode: hold here once everything is done. */
        HAL_GPIO_TogglePin(GPIOE, GPIO_PIN_3);
        HAL_Delay(500);
#endif
    }
  /* USER CODE END 3 */
}

/**
  * @brief System Clock Configuration
  * @retval None
  */
void SystemClock_Config(void)
{
  RCC_OscInitTypeDef RCC_OscInitStruct = {0};
  RCC_ClkInitTypeDef RCC_ClkInitStruct = {0};

  /** Supply configuration update enable
  */
  HAL_PWREx_ConfigSupply(PWR_LDO_SUPPLY);

  /** Configure the main internal regulator output voltage
  */
  __HAL_PWR_VOLTAGESCALING_CONFIG(PWR_REGULATOR_VOLTAGE_SCALE0);

  while(!__HAL_PWR_GET_FLAG(PWR_FLAG_VOSRDY)) {}

  /** Initializes the RCC Oscillators according to the specified parameters
  * in the RCC_OscInitTypeDef structure.
  */
  RCC_OscInitStruct.OscillatorType = RCC_OSCILLATORTYPE_HSI48|RCC_OSCILLATORTYPE_HSE;
  RCC_OscInitStruct.HSEState = RCC_HSE_ON;
  RCC_OscInitStruct.HSI48State = RCC_HSI48_ON;
  RCC_OscInitStruct.PLL.PLLState = RCC_PLL_ON;
  RCC_OscInitStruct.PLL.PLLSource = RCC_PLLSOURCE_HSE;
  RCC_OscInitStruct.PLL.PLLM = 5;
  RCC_OscInitStruct.PLL.PLLN = 192;
  RCC_OscInitStruct.PLL.PLLP = 2;
  RCC_OscInitStruct.PLL.PLLQ = 4;
  RCC_OscInitStruct.PLL.PLLR = 2;
  RCC_OscInitStruct.PLL.PLLRGE = RCC_PLL1VCIRANGE_2;
  RCC_OscInitStruct.PLL.PLLVCOSEL = RCC_PLL1VCOWIDE;
  RCC_OscInitStruct.PLL.PLLFRACN = 0;
  if (HAL_RCC_OscConfig(&RCC_OscInitStruct) != HAL_OK)
  {
    Error_Handler();
  }

  /** Initializes the CPU, AHB and APB buses clocks
  */
  RCC_ClkInitStruct.ClockType = RCC_CLOCKTYPE_HCLK|RCC_CLOCKTYPE_SYSCLK
                              |RCC_CLOCKTYPE_PCLK1|RCC_CLOCKTYPE_PCLK2
                              |RCC_CLOCKTYPE_D3PCLK1|RCC_CLOCKTYPE_D1PCLK1;
  RCC_ClkInitStruct.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
  RCC_ClkInitStruct.SYSCLKDivider = RCC_SYSCLK_DIV1;
  RCC_ClkInitStruct.AHBCLKDivider = RCC_HCLK_DIV2;
  RCC_ClkInitStruct.APB3CLKDivider = RCC_APB3_DIV2;
  RCC_ClkInitStruct.APB1CLKDivider = RCC_APB1_DIV2;
  RCC_ClkInitStruct.APB2CLKDivider = RCC_APB2_DIV2;
  RCC_ClkInitStruct.APB4CLKDivider = RCC_APB4_DIV2;

  if (HAL_RCC_ClockConfig(&RCC_ClkInitStruct, FLASH_LATENCY_4) != HAL_OK)
  {
    Error_Handler();
  }
  HAL_RCC_MCOConfig(RCC_MCO1, RCC_MCO1SOURCE_HSE, RCC_MCODIV_1);
}

/* USER CODE BEGIN 4 */

/**
 * @brief  Redirect printf output to UART1 via the _write syscall override.
 * @param  file  File descriptor (unused, always stdout/stderr).
 * @param  ptr   Pointer to the data buffer to transmit.
 * @param  len   Number of bytes to transmit.
 * @retval Number of bytes transmitted.
 */
int _write(int file, char *ptr, int len)
{
    HAL_UART_Transmit(&huart1, (uint8_t *)ptr, len, HAL_MAX_DELAY);
    return len;
}

/**
 * @brief  Mount the FAT filesystem on the SD card.
 * @note   Uses the global FatFS variables (FatFs, fres).
 * @retval None
 */
void mount_SD_Card(void)
{
    /* Mount the FAT filesystem on the SD card */
    fres = f_mount(&FatFs, "", 1);
    if (fres != FR_OK) {
        printf("Failed to mount SD card: %d\r\n", fres);
        return;
    }
    printf("SD card mounted successfully!\r\n");
}

/**
 * @brief  Initialize the X-CUBE-AI neural network runtime.
 * @details Allocates internal structures, loads the quantized weights into
 *          memory, and binds the input (in_data, or the slot inside the
 *          activations when NET_INPUT_IN_ACTS=1) and the output (out_data) to
 *          the network. The activations buffer is used as scratch RAM during
 *          inference.
 * @retval 0 on success, -1 on error.
 */
static int ai_init(void)
{
    ai_error err;

    /* Create and initialize the network in a single call.
     * The activations buffer is used as working RAM during inference. */
    const ai_handle acts[] = {activations};
    err = ai_glasses_1_create_and_init(&glasses_net, acts, NULL);
    if (err.type != AI_ERROR_NONE) {
        printf("ERROR: ai_create_and_init failed (type=%d, code=%d)\r\n", err.type, err.code);
        return -1;
    }

    /* Get pointers to the input and output buffers managed by X-CUBE-AI.
     * These tell us where to place input data and where to read results. */
    ai_input = ai_glasses_1_inputs_get(glasses_net, NULL);
    ai_output = ai_glasses_1_outputs_get(glasses_net, NULL);

    /* With allocate-inputs the input buffer already points into the
     * activations: keep that address, whichever path is used. */
    net_in_slot = (ai_i8 *)ai_input[0].data;

#if NET_INPUT_IN_ACTS
    if (net_in_slot == NULL ||
        (uint8_t *)net_in_slot < activations ||
        (uint8_t *)net_in_slot + AI_GLASSES_1_IN_1_SIZE_BYTES > activations + sizeof(activations)) {
        printf("ERROR: input slot outside the activations buffer\r\n");
        return -1;
    }
    net_in = net_in_slot;
#else
    net_in = in_data;
    ai_input[0].data = AI_HANDLE_PTR(in_data);
#endif
    ai_output[0].data = AI_HANDLE_PTR(out_data);

    return 0;
}

/**
 * @brief  Run a single forward pass of the glasses detection model.
 * @details Executes the full MobileNetV2 int8 inference on the data currently
 *          stored in net_in[]. After completion, the raw int8 prediction is
 *          available in out_data[]. With the input in the activations, the
 *          inference overwrites it: net_in is valid only until the next run.
 * @retval 0 on success, -1 on error.
 */
static int ai_run_inference(void)
{
    ai_i32 n_batch;

    /* Execute the full forward pass of the model.
     * n_batch returns the number of batches processed (expected: 1). */
    n_batch = ai_glasses_1_run(glasses_net, &ai_input[0], &ai_output[0]);
    if (n_batch != 1) {
        ai_error err = ai_glasses_1_get_error(glasses_net);
        printf("ERROR: ai_run failed (type=%d, code=%d)\r\n", err.type, err.code);
        return -1;
    }
    return 0;
}

/**
 * @brief  Capture a single DCMI frame in snapshot mode.
 *
 * @details Invalidates the D-Cache region backing @p dst (so we don't read
 *          stale lines after the DMA write), starts DCMI in snapshot mode,
 *          then spins on the @c frame_captured flag until it is set by
 *          @ref HAL_DCMI_FrameEventCallback or the deadline expires.
 *          The cache is invalidated a second time after the transfer so the
 *          CPU sees the freshly written pixels.
 *
 * @param  dst         Destination buffer, @c FRAME_SIZE bytes, 32-byte
 *                     aligned. Must not be a buffer still in flight over USB.
 * @param  timeout_ms  Maximum time to wait for the frame, in milliseconds.
 *
 * @retval 0  Frame captured successfully.
 * @retval -1 Timeout — no frame received before the deadline.
 */
static int camera_capture_frame(uint8_t *dst, uint32_t timeout_ms)
{
    SCB_InvalidateDCache_by_Addr((uint32_t *)dst, FRAME_SIZE);

    frame_captured = 0;
    if (HAL_DCMI_Start_DMA(&hdcmi, DCMI_MODE_SNAPSHOT,
                           (uint32_t)dst, FRAME_SIZE / 4) != HAL_OK) {
        return -1;
    }

    uint32_t deadline = HAL_GetTick() + timeout_ms;
    while (!frame_captured) {
        if ((int32_t)(HAL_GetTick() - deadline) >= 0) {
            HAL_DCMI_Stop(&hdcmi);
            return -1;
        }
#if APP_MODE == MODE_POWER && POWER_AB
        power_wait_iter++;
        if (power_opt) {
            /* Sleep until the next interrupt. With PRIMASK set, a pending
             * interrupt still ends the WFI, so a frame event between the test
             * and the WFI cannot be missed. */
            __disable_irq();
            if (!frame_captured) {
                __WFI();
            }
            __enable_irq();
        }
#endif
    }
    HAL_DCMI_Stop(&hdcmi);

    SCB_InvalidateDCache_by_Addr((uint32_t *)dst, FRAME_SIZE);
    return 0;
}

#if APP_MODE == MODE_POWER && POWER_AB
/**
 * @brief  Switch between configurations A and B of POWER_AB.
 * @param  on  1 = B (optimised), 0 = A (reference).
 * @note   Called between phases, never during a capture or a UART transfer
 *         (printf is blocking and returns after the last byte).
 */
static void power_opt_apply(uint8_t on)
{
    if (on) {
        /* 2. USB OTG FS, HSI48 and SDMMC1 off. */
        __HAL_RCC_USB2_OTG_FS_CLK_DISABLE();
        __HAL_RCC_HSI48_DISABLE();
        __HAL_RCC_SDMMC1_CLK_DISABLE();
        /* 3. Clocks gated while the core sleeps. */
        __HAL_RCC_USART1_CLK_SLEEP_DISABLE();
        __HAL_RCC_I2C1_CLK_SLEEP_DISABLE();
        __HAL_RCC_FLASH_CLK_SLEEP_DISABLE();
        __HAL_RCC_ITCM_CLK_SLEEP_DISABLE();
        __HAL_RCC_DTCM1_CLK_SLEEP_DISABLE();
        __HAL_RCC_DTCM2_CLK_SLEEP_DISABLE();
        __HAL_RCC_D1SRAM1_CLK_SLEEP_DISABLE();
        power_log.rcc_b[0] = RCC->CR;
        power_log.rcc_b[1] = RCC->AHB1ENR;
        power_log.rcc_b[2] = RCC->AHB3ENR;
        power_log.rcc_b[3] = RCC->AHB3LPENR;
        power_log.rcc_b[4] = RCC->APB1LLPENR;
        power_log.rcc_b[5] = RCC->APB2LPENR;
    } else {
        __HAL_RCC_HSI48_ENABLE();
        while (__HAL_RCC_GET_FLAG(RCC_FLAG_HSI48RDY) == 0u) {}
        __HAL_RCC_USB2_OTG_FS_CLK_ENABLE();
        __HAL_RCC_SDMMC1_CLK_ENABLE();
        __HAL_RCC_USART1_CLK_SLEEP_ENABLE();
        __HAL_RCC_I2C1_CLK_SLEEP_ENABLE();
        __HAL_RCC_FLASH_CLK_SLEEP_ENABLE();
        __HAL_RCC_ITCM_CLK_SLEEP_ENABLE();
        __HAL_RCC_DTCM1_CLK_SLEEP_ENABLE();
        __HAL_RCC_DTCM2_CLK_SLEEP_ENABLE();
        __HAL_RCC_D1SRAM1_CLK_SLEEP_ENABLE();
    }
    power_opt = on;
}
#endif

/**
 * @brief  Vertical flip an RGB565 frame in place.
 *
 * @details The OV2640 module is mounted upside-down on this carrier board,
 *          so frames come out vertically inverted. Swapping rows (top↔bottom)
 *          fixes both the live USB preview and the model input.
 *
 *          Swaps whole rows so the byte ordering of each RGB565 pixel stays
 *          intact, using a single-row scratch buffer on the stack
 *          (QVGA width = 320 px × 2 B/px = 640 B).
 *
 * @param  frame  Pointer to the 153600-byte RGB565 buffer to flip in place.
 */
static void flip_frame_vertical(uint8_t *frame)
{
    enum { ROW_BYTES = FRAME_W * FRAME_BPP };  /* 640 bytes per row */
    uint8_t tmp[ROW_BYTES];

    for (uint32_t top = 0; top < FRAME_H / 2u; ++top) {
        uint32_t bot = FRAME_H - 1u - top;
        uint8_t *row_top = frame + top * ROW_BYTES;
        uint8_t *row_bot = frame + bot * ROW_BYTES;

        memcpy(tmp,     row_top, ROW_BYTES);
        memcpy(row_top, row_bot, ROW_BYTES);
        memcpy(row_bot, tmp,     ROW_BYTES);
    }
}

/* ── Latency benchmark ─────────────────────────────────────────────────── */

/** @brief Frames averaged by the benchmark, plus discarded warmup frames. */
#define BENCH_FRAMES   100
#define BENCH_WARMUP     3

/** @brief Back-to-back captures used to measure the sensor frame period. */
#define BENCH_PERIOD_FRAMES  20

/** @brief Columns of the per-frame record dumped as CSV after the run. */
enum { BENCH_COL_CAP, BENCH_COL_FLIP, BENCH_COL_PP, BENCH_COL_INF, BENCH_COL_CYCLE, BENCH_NCOL };

/** @brief Per-frame samples in cycles. Filled inside the timed loop with plain
 *  stores and printed only after it, so the UART never runs during a cycle. */
static uint32_t bench_rec[BENCH_FRAMES][BENCH_NCOL];

/** @brief Running min/mean/max accumulator for one pipeline stage (cycles). */
typedef struct {
    uint64_t sum_cyc;   /**< sum of all samples, for the mean */
    uint32_t min_cyc;   /**< smallest sample seen */
    uint32_t max_cyc;   /**< largest sample seen */
} stage_stat_t;

static inline void stage_stat_reset(stage_stat_t *s)
{
    s->sum_cyc = 0u;
    s->min_cyc = 0xFFFFFFFFu;
    s->max_cyc = 0u;
}

static inline void stage_stat_add(stage_stat_t *s, uint32_t cyc)
{
    s->sum_cyc += cyc;
    if (cyc < s->min_cyc) { s->min_cyc = cyc; }
    if (cyc > s->max_cyc) { s->max_cyc = cyc; }
}

/** @brief Print one table row: stage name + mean/min/max in microseconds. */
static void stage_stat_print(const char *name, const stage_stat_t *s, uint32_t n)
{
    uint32_t mean_cyc = (uint32_t)(s->sum_cyc / n);
    printf("  %-11s %9lu %9lu %9lu\r\n",
           name,
           (unsigned long)cycles_to_us(mean_cyc),
           (unsigned long)cycles_to_us(s->min_cyc),
           (unsigned long)cycles_to_us(s->max_cyc));
}

/**
 * @brief  Fixed pseudo-random inputs, identical in every build.
 *
 * @details The camera never gives two runs the same frames, so two builds of
 *          the network (e.g. code generated with different X-CUBE-AI
 *          optimization options) cannot be compared on captures. These inputs
 *          come from a fixed-seed LCG instead: a base level that sweeps the
 *          int8 range plus noise of varying amplitude, so the outputs spread.
 *          Prints each raw output and an FNV-1a hash of the sequence; equal
 *          hashes mean the two builds compute the same results.
 */
static void run_fixed_input_test(int n_inputs)
{
    uint32_t seed = 12345u;
    uint32_t hash = 2166136261u;

    printf("\r\n=== FIXED INPUT TEST: %d inputs ===\r\n", n_inputs);
    printf("input,raw_output\r\n");
    for (int k = 0; k < n_inputs; ++k) {
        const int base = -100 + (k * 200) / (n_inputs - 1);
        const int amp  = 8 + (k % 6) * 20;
        for (uint32_t j = 0; j < AI_GLASSES_1_IN_1_SIZE_BYTES; ++j) {
            seed = seed * 1664525u + 1013904223u;
            const int v = base + ((int)(seed >> 24) - 128) * amp / 128;
            net_in[j] = (ai_i8)(v < -128 ? -128 : (v > 127 ? 127 : v));
        }
        if (ai_run_inference() != 0) {
            printf("ERROR: inference failed at input %d\r\n", k);
            return;
        }
        const int raw = ((ai_i8 *)out_data)[0];
        hash = (hash ^ (uint8_t)raw) * 16777619u;
        printf("%d,%d\r\n", k, raw);
    }
    printf("=== FIXED INPUT TEST: hash %08lx ===\r\n", (unsigned long)hash);
}

/**
 * @brief  Fixed pseudo-random frames through flip, preprocessing and network.
 *
 * @details The fixed-input test feeds the network directly, so it says
 *          nothing about the preprocessing, which is project code and
 *          changes with the compiler options. Here the frame buffer is
 *          filled from a fixed-seed LCG instead of the camera, and goes
 *          through the same stages as a captured frame. Prints an FNV-1a hash
 *          of every network input byte and one of the raw outputs; equal
 *          hashes mean the two builds turn the same frame into the same input
 *          and the same output.
 */
static void run_fixed_frame_test(int n_frames)
{
    uint32_t seed = 54321u;
    uint32_t h_in = 2166136261u, h_out = 2166136261u;

    printf("\r\n=== FIXED FRAME TEST: %d frames ===\r\n", n_frames);
    printf("frame,raw_output\r\n");
    for (int k = 0; k < n_frames; ++k) {
        for (uint32_t j = 0; j < FRAME_SIZE; ++j) {
            seed = seed * 1664525u + 1013904223u;
            frame_buffer[j] = (uint8_t)(seed >> 24);
        }
        flip_frame_vertical(frame_buffer);
        preprocess_frame(frame_buffer, net_in, PP_RESIZE_BILINEAR, 0);
        for (uint32_t j = 0; j < AI_GLASSES_1_IN_1_SIZE_BYTES; ++j) {
            h_in = (h_in ^ (uint8_t)net_in[j]) * 16777619u;
        }
        if (ai_run_inference() != 0) {
            printf("ERROR: inference failed at frame %d\r\n", k);
            return;
        }
        const int raw = ((ai_i8 *)out_data)[0];
        h_out = (h_out ^ (uint8_t)raw) * 16777619u;
        printf("%d,%d\r\n", k, raw);
    }
    printf("=== FIXED FRAME TEST: input hash %08lx, output hash %08lx ===\r\n",
           (unsigned long)h_in, (unsigned long)h_out);
}

#if NET_INPUT_SELFTEST
/**
 * @brief  Same camera frames through both input paths: the separate in_data
 *         buffer and the slot X-CUBE-AI reserves inside the activations.
 *
 * @details For each frame the preprocessing runs twice, once into each
 *          buffer, and the two inputs are compared byte by byte before any
 *          inference touches the activations. Then each path is inferred and
 *          the raw outputs are compared. Prints one CSV line per frame and a
 *          summary; leaves the input bound to the configured path (net_in).
 */
static void run_input_selftest(int n_frames)
{
    int same_in = 0, same_out = 0;

    HAL_Delay(2000);  /* Let the sensor AGC/AWB settle, as the bench does. */
    printf("\r\n=== INPUT SELFTEST: %d frames, slot at activations + %lu B ===\r\n",
           n_frames, (unsigned long)((uint8_t *)net_in_slot - activations));
    printf("frame,input_equal,raw_in_data,raw_slot\r\n");

    for (int i = 0; i < n_frames; ++i) {
        if (camera_capture_frame(frame_buffer, 1000) != 0) {
            printf("WARN: capture timeout at frame %d — retrying\r\n", i);
            --i;
            continue;
        }
        flip_frame_vertical(frame_buffer);

        preprocess_frame(frame_buffer, in_data,     PP_RESIZE_BILINEAR, 0);
        preprocess_frame(frame_buffer, net_in_slot, PP_RESIZE_BILINEAR, 0);
        const int in_eq = memcmp(in_data, net_in_slot, AI_GLASSES_1_IN_1_SIZE_BYTES) == 0;

        /* Slot path first: the inference overwrites the slot, not in_data. */
        ai_input[0].data = AI_HANDLE_PTR(net_in_slot);
        if (ai_run_inference() != 0) { --i; continue; }
        const int raw_slot = ((ai_i8 *)out_data)[0];

        ai_input[0].data = AI_HANDLE_PTR(in_data);
        if (ai_run_inference() != 0) { --i; continue; }
        const int raw_buf = ((ai_i8 *)out_data)[0];

        same_in  += in_eq;
        same_out += (raw_buf == raw_slot);
        printf("%d,%d,%d,%d\r\n", i, in_eq, raw_buf, raw_slot);
    }

    ai_input[0].data = AI_HANDLE_PTR(net_in);
    printf("=== SELFTEST: input identical %d/%d, output identical %d/%d ===\r\n",
           same_in, n_frames, same_out, n_frames);
}
#endif

/**
 * @brief  Cycle-accurate per-stage latency benchmark based on the DWT counter.
 *
 * @details Runs the capture → flip → preprocess → infer pipeline
 *          BENCH_FRAMES times, timing each stage with the DWT cycle counter,
 *          and prints mean/min/max in microseconds over UART. The first
 *          BENCH_WARMUP frames are discarded so cold-cache effects and
 *          AGC/AWB settling do not skew the statistics.
 *
 * @note    The "capture" stage blocks on DMA completion, so its time is gated
 *          by the sensor frame period (I/O wait), not CPU work. The on-device
 *          compute cost is "preprocess + inference".
 */
static void run_latency_bench(void)
{
    stage_stat_t cap, flp, pp, inf, tot, cyc, per;
    stage_stat_reset(&cap);
    stage_stat_reset(&flp);
    stage_stat_reset(&pp);
    stage_stat_reset(&inf);
    stage_stat_reset(&tot);
    stage_stat_reset(&cyc);
    stage_stat_reset(&per);

    HAL_Delay(2000);  /* Let the sensor AGC/AWB settle before timing. */
    printf("\r\n=== LATENCY BENCH: %d frames (%d warmup) @ %lu MHz ===\r\n",
           BENCH_FRAMES, BENCH_WARMUP,
           (unsigned long)(SystemCoreClock / 1000000u));
    /* Read back from the core, not from CPU_CACHES: what actually ran. */
    printf("caches: I-Cache %s, D-Cache %s\r\n",
           (SCB->CCR & SCB_CCR_IC_Msk) ? "on" : "off",
           (SCB->CCR & SCB_CCR_DC_Msk) ? "on" : "off");

    /* Sensor frame period, measured directly: capture back to back with no
     * processing in between. Each capture waits for the next frame start, so
     * the time between consecutive returns is one frame period. */
    uint32_t prev_ret = 0u;
    for (int i = 0; i <= BENCH_PERIOD_FRAMES; ++i) {
        if (camera_capture_frame(frame_buffer, 1000) != 0) {
            printf("WARN: capture timeout in the period test — restarting it\r\n");
            stage_stat_reset(&per);
            i = -1;              /* the stale return time is not a period */
            continue;
        }
        const uint32_t ret = cycle_timer_now();
        if (i > 0) {
            stage_stat_add(&per, cycle_timer_diff(prev_ret, ret));
        }
        prev_ret = ret;
    }

    /* Full cycle, measured on its own (not as the sum of the stages): from the
     * start of one capture to the start of the next. The row it closes is the
     * previous measured frame; a failed attempt leaves no row to close. */
    uint32_t prev_start = 0u;
    int      prev_row   = -1;
    uint32_t n_cyc      = 0u;

    for (int i = 0; i < BENCH_FRAMES + BENCH_WARMUP; ++i) {
        uint32_t t0, c_cap, c_flp, c_pp, c_inf;

        const uint32_t start = cycle_timer_now();
        if (prev_row >= 0) {
            bench_rec[prev_row][BENCH_COL_CYCLE] = cycle_timer_diff(prev_start, start);
            stage_stat_add(&cyc, bench_rec[prev_row][BENCH_COL_CYCLE]);
            ++n_cyc;
        }
        prev_start = start;
        prev_row   = -1;

        /* The bench deliberately stays single-buffered: it measures the
         * pipeline on its own, with no USB traffic to overlap or contend. */
        t0 = cycle_timer_now();
        if (camera_capture_frame(frame_buffer, 1000) != 0) {
            printf("WARN: capture timeout at frame %d — retrying\r\n", i);
            --i;                 /* don't consume a slot for a failed frame */
            continue;
        }
        c_cap = cycle_timer_diff(t0, cycle_timer_now());

        t0 = cycle_timer_now();
        flip_frame_vertical(frame_buffer);
        c_flp = cycle_timer_diff(t0, cycle_timer_now());

        t0 = cycle_timer_now();
        preprocess_frame(frame_buffer, net_in, PP_RESIZE_BILINEAR, 0);
        c_pp = cycle_timer_diff(t0, cycle_timer_now());

        t0 = cycle_timer_now();
        if (ai_run_inference() != 0) {
            printf("WARN: inference failed at frame %d — retrying\r\n", i);
            --i;
            continue;
        }
        c_inf = cycle_timer_diff(t0, cycle_timer_now());

        if (i < BENCH_WARMUP) {
            continue;            /* discard warmup frames */
        }

        stage_stat_add(&cap, c_cap);
        stage_stat_add(&flp, c_flp);
        stage_stat_add(&pp,  c_pp);
        stage_stat_add(&inf, c_inf);
        stage_stat_add(&tot, c_cap + c_flp + c_pp + c_inf);

        const int row = i - BENCH_WARMUP;
        bench_rec[row][BENCH_COL_CAP]   = c_cap;
        bench_rec[row][BENCH_COL_FLIP]  = c_flp;
        bench_rec[row][BENCH_COL_PP]    = c_pp;
        bench_rec[row][BENCH_COL_INF]   = c_inf;
        bench_rec[row][BENCH_COL_CYCLE] = 0u;   /* closed by the next start */
        prev_row = row;
    }

    printf("  %-11s %9s %9s %9s\r\n", "stage", "mean_us", "min_us", "max_us");
    stage_stat_print("capture",    &cap, BENCH_FRAMES);
    stage_stat_print("flip",       &flp, BENCH_FRAMES);
    stage_stat_print("preprocess", &pp,  BENCH_FRAMES);
    stage_stat_print("inference",  &inf, BENCH_FRAMES);
    stage_stat_print("total",      &tot, BENCH_FRAMES);   /* sum of the stages */
    if (n_cyc > 0u) {
        stage_stat_print("cycle",  &cyc, n_cyc);          /* start to start   */
    }
    stage_stat_print("period",     &per, BENCH_PERIOD_FRAMES);

    /* Per-frame record, one CSV line per measured frame. The last frame has no
     * following start, so its cycle field is left empty. */
    printf("=== CSV ===\r\n");
    printf("frame,capture_us,flip_us,preprocess_us,inference_us,cycle_us\r\n");
    for (int r = 0; r < BENCH_FRAMES; ++r) {
        printf("%d,%lu,%lu,%lu,%lu,", r,
               (unsigned long)cycles_to_us(bench_rec[r][BENCH_COL_CAP]),
               (unsigned long)cycles_to_us(bench_rec[r][BENCH_COL_FLIP]),
               (unsigned long)cycles_to_us(bench_rec[r][BENCH_COL_PP]),
               (unsigned long)cycles_to_us(bench_rec[r][BENCH_COL_INF]));
        if (bench_rec[r][BENCH_COL_CYCLE] != 0u) {
            printf("%lu", (unsigned long)cycles_to_us(bench_rec[r][BENCH_COL_CYCLE]));
        }
        printf("\r\n");
    }
    printf("=== BENCH DONE ===\r\n");
}

/* USER CODE END 4 */

 /* MPU Configuration */

void MPU_Config(void)
{
  MPU_Region_InitTypeDef MPU_InitStruct = {0};

  /* Disables the MPU */
  HAL_MPU_Disable();

  /** Initializes and configures the Region and the memory to be protected
  */
  MPU_InitStruct.Enable = MPU_REGION_ENABLE;
  MPU_InitStruct.Number = MPU_REGION_NUMBER0;
  MPU_InitStruct.BaseAddress = 0x0;
  MPU_InitStruct.Size = MPU_REGION_SIZE_4GB;
  MPU_InitStruct.SubRegionDisable = 0x87;
  MPU_InitStruct.TypeExtField = MPU_TEX_LEVEL0;
  MPU_InitStruct.AccessPermission = MPU_REGION_NO_ACCESS;
  MPU_InitStruct.DisableExec = MPU_INSTRUCTION_ACCESS_DISABLE;
  MPU_InitStruct.IsShareable = MPU_ACCESS_SHAREABLE;
  MPU_InitStruct.IsCacheable = MPU_ACCESS_NOT_CACHEABLE;
  MPU_InitStruct.IsBufferable = MPU_ACCESS_NOT_BUFFERABLE;

  HAL_MPU_ConfigRegion(&MPU_InitStruct);
  /* Enables the MPU */
  HAL_MPU_Enable(MPU_PRIVILEGED_DEFAULT);

}

/**
  * @brief  This function is executed in case of error occurrence.
  * @retval None
  */
void Error_Handler(void)
{
  /* USER CODE BEGIN Error_Handler_Debug */
    /* User can add his own implementation to report the HAL error return state */
    __disable_irq();
    while (1) {
    }
  /* USER CODE END Error_Handler_Debug */
}
#ifdef USE_FULL_ASSERT
/**
  * @brief  Reports the name of the source file and the source line number
  *         where the assert_param error has occurred.
  * @param  file: pointer to the source file name
  * @param  line: assert_param error line source number
  * @retval None
  */
void assert_failed(uint8_t *file, uint32_t line)
{
  /* USER CODE BEGIN 6 */
    /* User can add his own implementation to report the file name and line number,
       ex: printf("Wrong parameters value: file %s on line %d\r\n", file, line) */
  /* USER CODE END 6 */
}
#endif /* USE_FULL_ASSERT */
