/**
 * @file    preprocess.h
 * @brief   Image preprocessing pipeline for camera-to-model conversion
 * @project Glasses Detector
 *
 * @details This module converts a raw DCMI frame (320x240 RGB565) into the
 *          format expected by the MobileNetV2 INT8 model (PP_MODEL_SIZE squared, INT8).
 *
 *          The pipeline performs in a single pass (zero intermediate buffers):
 *            1. Vertical flip (camera is mounted upside-down)
 *            2. Center crop to square (240x240 from 320x240)
 *            3. Resize to model input size (PP_MODEL_SIZE x PP_MODEL_SIZE)
 *            4. Convert RGB565 → RGB888 → INT8 (subtract 128)
 *
 *          Two resize methods are available:
 *            - Nearest-neighbor: fastest, may have aliasing
 *            - Bilinear: better quality, slightly slower
 */

#ifndef PREPROCESS_H
#define PREPROCESS_H

#include <stdint.h>

/* ── Frame dimensions ─────────────────────────────────────────────────── */
#define PP_FRAME_W      320   /**< @brief Input frame width (QVGA) */
#define PP_FRAME_H      240   /**< @brief Input frame height (QVGA) */
/* Model input size. MUST match the .tflite fed to X-CUBE-AI: main.c carries a
 * _Static_assert that fails the build if the two ever disagree. Changing this
 * alone is not enough — regenerate the network in CubeMX as well. */
#define PP_MODEL_SIZE   160   /**< @brief Model input size (square) */

/* ── Crop parameters (center crop to square) ──────────────────────────── */
#define PP_CROP_SIZE    240   /**< @brief Crop size (min of W,H = 240) */
#define PP_CROP_X_OFF   ((PP_FRAME_W - PP_CROP_SIZE) / 2)  /**< @brief X offset: (320-240)/2 = 40 */
#define PP_CROP_Y_OFF   0     /**< @brief Y offset: (240-240)/2 = 0 */

/**
 * @brief  Resize interpolation method
 */
typedef enum {
    PP_RESIZE_NEAREST,    /**< @brief Nearest-neighbor (fast, may alias) */
    PP_RESIZE_BILINEAR    /**< @brief Bilinear interpolation (better quality) */
} pp_resize_method_t;

/**
 * @brief  Preprocess a camera frame for model inference (single-pass)
 *
 * @details Performs flip + crop + resize + color conversion in one pass.
 *          For each output pixel, maps back to the source pixel
 *          in the 320x240 frame, extracts RGB565 channels, converts to
 *          INT8, and writes directly to the output buffer.
 *
 *          No intermediate buffers are allocated. Memory cost: 0 bytes extra.
 *
 * @param  rgb565_frame  Pointer to raw DCMI frame buffer (320x240 RGB565, 153600 bytes)
 * @param  int8_output   Pointer to model input buffer (PP_MODEL_SIZE^2 x 3 INT8)
 * @param  method        Resize interpolation method (PP_RESIZE_NEAREST or PP_RESIZE_BILINEAR)
 * @param  flip_v        1 = flip vertically (upside-down correction), 0 = no flip
 */
void preprocess_frame(const uint8_t *rgb565_frame,
                      int8_t *int8_output,
                      pp_resize_method_t method,
                      uint8_t flip_v);

/**
 * @brief  Get preprocessing time of the last call to preprocess_frame()
 *
 * @details Returns the elapsed time in milliseconds, measured internally
 *          using HAL_GetTick(). Useful for performance profiling.
 *
 * @retval Preprocessing time in milliseconds
 */
uint32_t preprocess_get_time_ms(void);

#endif /* PREPROCESS_H */