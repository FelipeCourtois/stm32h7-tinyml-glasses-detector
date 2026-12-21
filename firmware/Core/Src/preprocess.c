/**
 * @file    preprocess.c
 * @brief   Image preprocessing pipeline implementation
 * @project Glasses Detector
 *
 * @details Single-pass preprocessing: for each output pixel
 *          (PP_MODEL_SIZE x PP_MODEL_SIZE), this
 *          module computes the corresponding source coordinate in the input
 *          frame (320x240), accounting for crop, resize, and vertical flip.
 *          It then extracts the RGB565 pixel, converts to RGB888, applies
 *          the INT8 offset (-128), and writes to the output buffer.
 *
 *          The model expects pixels in HWC format (height, width, channels)
 *          with values in [-128, +127]; the Rescaling layer inside the
 *          model maps them to the [-1, 1] range MobileNetV2 was trained on.
 *
 *          INT8 quantization mapping:
 *            - Input scale = 1.0, zero_point = -128
 *            - So: int8_value = (uint8_t)pixel_value - 128
 *            - Pixel value 0   → int8 -128
 *            - Pixel value 127 → int8 -1
 *            - Pixel value 255 → int8 +127
 */

#include "preprocess.h"
#include "stm32h7xx_hal.h"

/* ── Module-level variable for timing ─────────────────────────────────── */
static uint32_t preprocess_elapsed_ms = 0;

/* ── Internal helper: extract RGB888 from RGB565 pixel ────────────────── */

/**
 * @brief  Extract R, G, B (8-bit each) from a 16-bit RGB565 pixel
 *
 * @details RGB565 layout:
 *          Bit 15..11 = Red   (5 bits) → scale to 0..255
 *          Bit 10..5  = Green (6 bits) → scale to 0..255
 *          Bit  4..0  = Blue  (5 bits) → scale to 0..255
 *
 * @param  pixel  16-bit RGB565 value
 * @param  r      Pointer to store red channel (0-255)
 * @param  g      Pointer to store green channel (0-255)
 * @param  b      Pointer to store blue channel (0-255)
 */
static inline void rgb565_to_rgb888(uint16_t pixel, uint8_t *r, uint8_t *g, uint8_t *b)
{
    /* Extract 5-6-5 bit fields */
    uint8_t r5 = (pixel >> 11) & 0x1F;
    uint8_t g6 = (pixel >> 5) & 0x3F;
    uint8_t b5 = pixel & 0x1F;

    /* Scale to 8-bit: multiply then divide.
     * (val * 255) / max is exact but slow.
     * (val * 527 + 23) >> 6 is a fast approximation for 5-bit.
     * (val * 259 + 33) >> 6 is a fast approximation for 6-bit.
     * For simplicity and clarity, we use the shift+or method:
     *   5-bit → 8-bit: (val << 3) | (val >> 2)
     *   6-bit → 8-bit: (val << 2) | (val >> 4)
     */
    *r = (r5 << 3) | (r5 >> 2);
    *g = (g6 << 2) | (g6 >> 4);
    *b = (b5 << 3) | (b5 >> 2);
}

/**
 * @brief  Read a RGB565 pixel from the frame buffer at (x, y)
 *
 * @details The frame is stored as an array of bytes in little-endian
 *          RGB565 format (LBYTE_FIRST). Each pixel is 2 bytes.
 *          Row stride = frame_w * 2 bytes.
 *
 * @param  frame    Pointer to the frame buffer
 * @param  x        Pixel column (0-based)
 * @param  y        Pixel row (0-based)
 * @param  frame_w  Frame width in pixels
 * @retval 16-bit RGB565 pixel value
 */
static inline uint16_t frame_get_pixel(const uint8_t *frame, uint16_t x, uint16_t y,
                                       uint16_t frame_w)
{
    uint32_t offset = ((uint32_t)y * frame_w + x) * 2;
    /* Little-endian: low byte first */
    return (uint16_t)frame[offset] | ((uint16_t)frame[offset + 1] << 8);
}

/* ═══════════════════════════════════════════════════════════════════════
 *  PUBLIC API
 * ═══════════════════════════════════════════════════════════════════════*/

void preprocess_frame(const uint8_t *rgb565_frame, int8_t *int8_output, pp_resize_method_t method,
                      uint8_t flip_v)
{
    uint32_t t_start = HAL_GetTick();
    uint32_t out_idx = 0;

    /* Scaling factor: maps output coordinates [0..PP_MODEL_SIZE-1] to crop coordinates [0..239].
     * Using fixed-point arithmetic (16.16) for speed:
     *   scale = (crop_size << 16) / model_size = (240 << 16) / 160 = 98304 (1.5) */
    const uint32_t scale_fp16 = ((uint32_t)PP_CROP_SIZE << 16) / PP_MODEL_SIZE;

    for (uint16_t out_y = 0; out_y < PP_MODEL_SIZE; out_y++) {
        for (uint16_t out_x = 0; out_x < PP_MODEL_SIZE; out_x++) {

            /* Map output pixel to crop-space coordinate (fixed-point 16.16) */
            uint32_t crop_x_fp = out_x * scale_fp16;
            uint32_t crop_y_fp = out_y * scale_fp16;

            uint8_t r, g, b;

            if (method == PP_RESIZE_NEAREST) {
                /* ── Nearest-neighbor: round to nearest source pixel ──── */
                uint16_t crop_x = (uint16_t)((crop_x_fp + 0x8000) >> 16);
                uint16_t crop_y = (uint16_t)((crop_y_fp + 0x8000) >> 16);

                /* Clamp to crop bounds */
                if (crop_x >= PP_CROP_SIZE)
                    crop_x = PP_CROP_SIZE - 1;
                if (crop_y >= PP_CROP_SIZE)
                    crop_y = PP_CROP_SIZE - 1;

                /* Map crop coordinates to frame coordinates */
                uint16_t src_x = crop_x + PP_CROP_X_OFF;
                uint16_t src_y = flip_v ? (PP_FRAME_H - 1 - crop_y) : crop_y + PP_CROP_Y_OFF;

                /* Read pixel and convert */
                uint16_t pixel = frame_get_pixel(rgb565_frame, src_x, src_y, PP_FRAME_W);
                rgb565_to_rgb888(pixel, &r, &g, &b);

            } else {
                /* ── Bilinear interpolation ────────────────────────────── */

                /* Integer and fractional parts */
                uint16_t cx0 = (uint16_t)(crop_x_fp >> 16);
                uint16_t cy0 = (uint16_t)(crop_y_fp >> 16);
                uint16_t cx1 = cx0 + 1;
                uint16_t cy1 = cy0 + 1;

                /* Fractional part (8-bit precision for speed) */
                uint8_t fx = (uint8_t)((crop_x_fp >> 8) & 0xFF);
                uint8_t fy = (uint8_t)((crop_y_fp >> 8) & 0xFF);

                /* Clamp to crop bounds */
                if (cx1 >= PP_CROP_SIZE)
                    cx1 = PP_CROP_SIZE - 1;
                if (cy1 >= PP_CROP_SIZE)
                    cy1 = PP_CROP_SIZE - 1;

                /* Map all four neighbor coordinates to frame space */
                uint16_t sx0 = cx0 + PP_CROP_X_OFF;
                uint16_t sx1 = cx1 + PP_CROP_X_OFF;
                uint16_t sy0, sy1;

                if (flip_v) {
                    sy0 = PP_FRAME_H - 1 - cy0;
                    sy1 = PP_FRAME_H - 1 - cy1;
                } else {
                    sy0 = cy0 + PP_CROP_Y_OFF;
                    sy1 = cy1 + PP_CROP_Y_OFF;
                }

                /* Read 4 neighboring pixels */
                uint16_t p00 = frame_get_pixel(rgb565_frame, sx0, sy0, PP_FRAME_W);
                uint16_t p10 = frame_get_pixel(rgb565_frame, sx1, sy0, PP_FRAME_W);
                uint16_t p01 = frame_get_pixel(rgb565_frame, sx0, sy1, PP_FRAME_W);
                uint16_t p11 = frame_get_pixel(rgb565_frame, sx1, sy1, PP_FRAME_W);

                /* Extract RGB888 for each neighbor */
                uint8_t r00, g00, b00, r10, g10, b10;
                uint8_t r01, g01, b01, r11, g11, b11;
                rgb565_to_rgb888(p00, &r00, &g00, &b00);
                rgb565_to_rgb888(p10, &r10, &g10, &b10);
                rgb565_to_rgb888(p01, &r01, &g01, &b01);
                rgb565_to_rgb888(p11, &r11, &g11, &b11);

                /* Bilinear interpolation using 8-bit fractions.
                 * weight_00 = (256 - fx) * (256 - fy)
                 * weight_10 = fx * (256 - fy)
                 * weight_01 = (256 - fx) * fy
                 * weight_11 = fx * fy
                 * Result = (sum of weight * value) >> 16 */
                uint16_t ifx = 256 - fx;
                uint16_t ify = 256 - fy;

                r = (uint8_t)(((uint32_t)r00 * ifx * ify + (uint32_t)r10 * fx * ify +
                               (uint32_t)r01 * ifx * fy + (uint32_t)r11 * fx * fy) >>
                              16);

                g = (uint8_t)(((uint32_t)g00 * ifx * ify + (uint32_t)g10 * fx * ify +
                               (uint32_t)g01 * ifx * fy + (uint32_t)g11 * fx * fy) >>
                              16);

                b = (uint8_t)(((uint32_t)b00 * ifx * ify + (uint32_t)b10 * fx * ify +
                               (uint32_t)b01 * ifx * fy + (uint32_t)b11 * fx * fy) >>
                              16);
            }

            /* ── Convert RGB888 to INT8 ───────────────────────────────
             * The model's input quantization: scale=1.0, zero_point=-128
             * This means: int8_value = uint8_pixel - 128
             * The Rescaling layer inside the model maps it to [-1, 1]. */
            int8_output[out_idx++] = (int8_t)((int16_t)r - 128);
            int8_output[out_idx++] = (int8_t)((int16_t)g - 128);
            int8_output[out_idx++] = (int8_t)((int16_t)b - 128);
        }
    }

    preprocess_elapsed_ms = HAL_GetTick() - t_start;
}

uint32_t preprocess_get_time_ms(void)
{
    return preprocess_elapsed_ms;
}