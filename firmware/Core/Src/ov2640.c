/**
 * @file    ov2640.c
 * @brief   OV2640 camera driver implementation for STM32H743.
 *
 * @details Register configuration tables are taken VERBATIM from the official
 *          ST OV2640 component driver (V1.0.2, 02-December-2014):
 *            https://github.com/STMicroelectronics/stm32-ov2640
 *
 *          The initialization sequence follows the STM324x9I-EVAL BSP:
 *            1. Configure MCO1 on PA8 as XCLK source
 *            2. Wait for clock to stabilize
 *            3. Software reset the camera
 *            4. Write full QQVGA register table
 *            5. Append RGB565 output format configuration
 *
 *          DCMI polarity reference (from ST BSP):
 *            - HSPolarity  = DCMI_HSPOLARITY_LOW
 *            - VSPolarity  = DCMI_VSPOLARITY_LOW
 *            - PCKPolarity = DCMI_PCKPOLARITY_RISING
 *
 *          PWDN/RST note: The ST BSP (stm324x9i_eval_camera.c) uses an
 *          IO expander to drive a STANDBY (XSDN) pin HIGH to enable the
 *          camera before init. The WeAct MiniSTM32H7xx board directly
 *          ties PWDN to GND and RST to 3.3V via pull-up, so no explicit
 *          GPIO control is needed for power-down or reset. If your board
 *          has PWDN/RST connected to GPIOs, you must drive PWDN=LOW and
 *          pulse RST=LOW->HIGH before calling ov2640_init().
 */

#include "ov2640.h"
#include <stdio.h>

/* =========================================================================
 *  I2C HELPER FUNCTIONS
 * =========================================================================*/

/**
 * @brief  Write a single register to the OV2640 via I2C (SCCB).
 *
 * @details The SCCB protocol is electrically identical to I2C.
 *          Each write sends: [register address] [value].
 */
HAL_StatusTypeDef ov2640_write_reg(I2C_HandleTypeDef *hi2c,
                                    uint8_t reg, uint8_t val)
{
    uint8_t data[2] = { reg, val };
    return HAL_I2C_Master_Transmit(hi2c, OV2640_ADDR, data, 2, 100);
}

/**
 * @brief  Read a single register from the OV2640 via I2C.
 *
 * @details Two-phase transaction: write the register address first,
 *          then read the value back. These are two separate I2C operations.
 */
HAL_StatusTypeDef ov2640_read_reg(I2C_HandleTypeDef *hi2c,
                                   uint8_t reg, uint8_t *val)
{
    HAL_StatusTypeDef ret;
    ret = HAL_I2C_Master_Transmit(hi2c, OV2640_ADDR, &reg, 1, 100);
    if (ret != HAL_OK) return ret;
    return HAL_I2C_Master_Receive(hi2c, OV2640_ADDR, val, 1, 100);
}

/* =========================================================================
 *  MCO1 CLOCK CONFIGURATION
 * =========================================================================
 *
 * The OV2640 requires an external clock (XCLK) on its XVCLK pin to operate.
 * Without XCLK, the camera cannot generate PCLK, HSYNC, or VSYNC.
 *
 * On the WeAct MiniSTM32H7xx V1.2, XCLK is connected to PA8 (MCO1).
 *
 * The STM32H743 MCO1 can source from HSI, LSE, HSE, PLL1Q, or HSI48.
 * We use HSE (25 MHz) with divider /1 = 25 MHz, near the top of the
 * OV2640 operating range of 6-27 MHz.
 *
 * CRITICAL: PA8 must be configured as AF0 (MCO) with GPIO_SPEED_FREQ_VERY_HIGH.
 * Without VERY_HIGH speed, the output may not toggle fast enough and appear
 * as stuck high or stuck low — this is the most common cause of "MCO not
 * oscillating" on STM32H7.
 * =========================================================================*/

/**
 * @brief  Configure MCO1 on PA8 to provide XCLK to the OV2640.
 *
 * @details Steps:
 *          1. Enable GPIOA clock
 *          2. Configure PA8 as AF0 (MCO1) with push-pull, no pull, VERY_HIGH speed
 *          3. Call HAL_RCC_MCOConfig to route HSE/2 to MCO1
 *
 * @note   HAL_RCC_MCOConfig internally sets PA8 to AF0, but it uses the default
 *         GPIO speed (LOW). We must override the GPIO speed AFTER the HAL call
 *         to ensure VERY_HIGH speed for proper signal integrity at 12.5 MHz.
 */
void ov2640_mco1_init(void)
{
    GPIO_InitTypeDef gpio = {0};

    /* Enable GPIOA clock (PA8 = MCO1) */
    __HAL_RCC_GPIOA_CLK_ENABLE();

    /* Configure PA8 as MCO1 output (AF0) with maximum slew rate */
    gpio.Pin       = GPIO_PIN_8;
    gpio.Mode      = GPIO_MODE_AF_PP;
    gpio.Pull      = GPIO_NOPULL;
    gpio.Speed     = GPIO_SPEED_FREQ_VERY_HIGH;
    gpio.Alternate = GPIO_AF0_MCO;
    HAL_GPIO_Init(GPIOA, &gpio);

    /* Route HSE (25 MHz) / 1 = 25 MHz to MCO1.
     * The HAL function also touches the GPIO config but with default speed.
     * Our explicit GPIO init above with VERY_HIGH takes care of speed.
     * We call HAL_RCC_MCOConfig to set the RCC_CFGR bits for MCO1 source
     * and prescaler.
     *
     * Was HSE/2 = 12.5 MHz. The frame period is set by the sensor array
     * readout (total pixel clocks / XCLK), so doubling XCLK halves capture
     * time. 25 MHz is at the top of the OV2640 range (6-27 MHz). */
    HAL_RCC_MCOConfig(RCC_MCO1, RCC_MCO1SOURCE_HSE, RCC_MCODIV_1);

    /* Re-apply VERY_HIGH speed in case HAL_RCC_MCOConfig overwrote it */
    gpio.Pin       = GPIO_PIN_8;
    gpio.Mode      = GPIO_MODE_AF_PP;
    gpio.Pull      = GPIO_NOPULL;
    gpio.Speed     = GPIO_SPEED_FREQ_VERY_HIGH;
    gpio.Alternate = GPIO_AF0_MCO;
    HAL_GPIO_Init(GPIOA, &gpio);

    printf("MCO1: PA8 configured, HSE/1 = 25 MHz\r\n");
}

/* =========================================================================
 *  REGISTER CONFIGURATION TABLE — QVGA 320x240
 * =========================================================================
 *
 * Derived from the official ST OV2640_QVGA[] table (V1.0.2). The only
 * differences from the QQVGA configuration are the two zoom-output bytes
 * that program the final downscaler stage of the DSP:
 *
 *   ZMOW (reg 0x5A) = output_width  / 4
 *   ZMOH (reg 0x5B) = output_height / 4
 *
 *   QQVGA: 0x5A=0x28 (160/4=40), 0x5B=0x1E (120/4=30)
 *   QVGA:  0x5A=0x50 (320/4=80), 0x5B=0x3C (240/4=60)
 *
 * The sensor windowing and first-pass DSP scaler still emit the same
 * 800x600-class intermediate buffer that the second-pass zoom shrinks
 * to the final output, so no other register needs to change for a 4:3
 * resolution swap.
 *
 * RGB565 output format (0xDA=0x08/0x09) is appended at the end exactly
 * as in the original ST table.
 * =========================================================================*/

/**
 * @brief  Complete QVGA 320x240 initialization table for the OV2640.
 *
 * @details Bytewise identical to ST's @c OV2640_QVGA[][] except for the
 *          two ZMOW/ZMOH writes that select the output resolution. The
 *          table configures, in a single pass:
 *          - Sensor bank: clock, gain, exposure, windowing, timing
 *          - DSP bank: processing, gamma, color matrix, AWB, scaling
 *          - Output: QVGA 320x240, zoom registers
 *          - Format: RGB565 (0xDA = 0x08, then 0x09)
 */
static const uint8_t OV2640_QVGA[][2] = {
    {0xff, 0x00},
    {0x2c, 0xff},
    {0x2e, 0xdf},
    {0xff, 0x01},
    {0x3c, 0x32},
    {0x11, 0x00},
    {0x09, 0x02},
    {0x04, 0xA8},
    {0x13, 0xe5},
    {0x14, 0x48},
    {0x2c, 0x0c},
    {0x33, 0x78},
    {0x3a, 0x33},
    {0x3b, 0xfB},
    {0x3e, 0x00},
    {0x43, 0x11},
    {0x16, 0x10},
    {0x4a, 0x81},
    {0x21, 0x99},
    {0x24, 0x40},
    {0x25, 0x38},
    {0x26, 0x82},
    {0x5c, 0x00},
    {0x63, 0x00},
    {0x46, 0x3f},
    {0x0c, 0x3c},
    {0x61, 0x70},
    {0x62, 0x80},
    {0x7c, 0x05},
    {0x20, 0x80},
    {0x28, 0x30},
    {0x6c, 0x00},
    {0x6d, 0x80},
    {0x6e, 0x00},
    {0x70, 0x02},
    {0x71, 0x94},
    {0x73, 0xc1},
    {0x3d, 0x34},
    {0x5a, 0x57},
    /* Sensor array readout window. This is what sets the frame period:
     * period = total pixel clocks per frame / XCLK. UXGA (1600x1200) reads
     * ~2.4M clocks per frame; SVGA (800x600) reads ~1/4 of that. The DSP
     * downscales to QVGA either way, so reading UXGA was paying for a 2 MP
     * frame to get a thumbnail. */
    {0x12, 0x40},  /* COM7: RES = SVGA 800x600 (was 0x00 = UXGA 1600x1200) */
    {0x11, 0x00},  /* CLKRC: no prescaler */
    {0x17, 0x11},  /* HSTART                                   */
    {0x18, 0x43},  /* HSTOP:  (0x43-0x11)*16 =  800 cols (was 0x75 = 1600) */
    {0x19, 0x00},  /* VSTART                          (was 0x01)          */
    {0x1a, 0x4b},  /* VSTOP:  (0x4b-0x00)*8  =  600 rows (was 0x97 = 1200) */
    {0x32, 0x09},  /* REG32: SVGA HREF timing         (was 0x36 = UXGA)   */
    {0x03, 0x0a},  /* COM1:  SVGA vertical window     (was 0x0f = UXGA)   */
    {0x37, 0x40},
    {0x4f, 0xbb},
    {0x50, 0x9c},
    {0x5a, 0x57},
    {0x6d, 0x80},
    {0x6d, 0x38},
    {0x39, 0x02},
    {0x35, 0x88},
    {0x22, 0x0a},
    {0x37, 0x40},
    {0x23, 0x00},
    {0x34, 0xa0},
    {0x36, 0x1a},
    {0x06, 0x02},
    {0x07, 0xc0},
    {0x0d, 0xb7},
    {0x0e, 0x01},
    {0x4c, 0x00},
    /* Switch to DSP bank */
    {0xff, 0x00},
    {0xe5, 0x7f},
    {0xf9, 0xc0},
    {0x41, 0x24},
    {0xe0, 0x14},
    {0x76, 0xff},
    {0x33, 0xa0},
    {0x42, 0x20},
    {0x43, 0x18},
    {0x4c, 0x00},
    {0x87, 0xd0},
    {0x88, 0x3f},
    {0xd7, 0x03},
    {0xd9, 0x10},
    {0xd3, 0x82},
    {0xc8, 0x08},
    {0xc9, 0x80},
    /* SDE indirect: gamma curve */
    {0x7d, 0x00},
    {0x7c, 0x03},
    {0x7d, 0x48},
    {0x7c, 0x08},
    {0x7d, 0x20},
    {0x7d, 0x10},
    {0x7d, 0x0e},
    /* Gamma curve points */
    {0x90, 0x00},
    {0x91, 0x0e},
    {0x91, 0x1a},
    {0x91, 0x31},
    {0x91, 0x5a},
    {0x91, 0x69},
    {0x91, 0x75},
    {0x91, 0x7e},
    {0x91, 0x88},
    {0x91, 0x8f},
    {0x91, 0x96},
    {0x91, 0xa3},
    {0x91, 0xaf},
    {0x91, 0xc4},
    {0x91, 0xd7},
    {0x91, 0xe8},
    {0x91, 0x20},
    /* Color matrix */
    {0x92, 0x00},
    {0x93, 0x06},
    {0x93, 0xe3},
    {0x93, 0x02},
    {0x93, 0x02},
    {0x93, 0x00},
    {0x93, 0x04},
    {0x93, 0x00},
    {0x93, 0x03},
    {0x93, 0x00},
    {0x93, 0x00},
    {0x93, 0x00},
    {0x93, 0x00},
    {0x93, 0x00},
    {0x93, 0x00},
    {0x93, 0x00},
    /* Auto white balance */
    {0x96, 0x00},
    {0x97, 0x08},
    {0x97, 0x19},
    {0x97, 0x02},
    {0x97, 0x0c},
    {0x97, 0x24},
    {0x97, 0x30},
    {0x97, 0x28},
    {0x97, 0x26},
    {0x97, 0x02},
    {0x97, 0x98},
    {0x97, 0x80},
    {0x97, 0x00},
    {0x97, 0x00},
    /* DSP control */
    {0xc3, 0xef},
    {0xff, 0x00},
    /* Color calibration */
    {0xba, 0xdc},
    {0xbb, 0x08},
    {0xb6, 0x24},
    {0xb8, 0x33},
    {0xb7, 0x20},
    {0xb9, 0x30},
    {0xb3, 0xb4},
    {0xb4, 0xca},
    {0xb5, 0x43},
    {0xb0, 0x5c},
    {0xb1, 0x4f},
    {0xb2, 0x06},
    {0xc7, 0x00},
    {0xc6, 0x51},
    {0xc5, 0x11},
    {0xc4, 0x9c},
    {0xbf, 0x00},
    {0xbc, 0x64},
    /* Lens correction */
    {0xa6, 0x00},
    {0xa7, 0x1e},
    {0xa7, 0x6b},
    {0xa7, 0x47},
    {0xa7, 0x33},
    {0xa7, 0x00},
    {0xa7, 0x23},
    {0xa7, 0x2e},
    {0xa7, 0x85},
    {0xa7, 0x42},
    {0xa7, 0x33},
    {0xa7, 0x00},
    {0xa7, 0x23},
    {0xa7, 0x1b},
    {0xa7, 0x74},
    {0xa7, 0x42},
    {0xa7, 0x33},
    {0xa7, 0x00},
    {0xa7, 0x23},
    /* Image size and scaling (first pass) — DSP input is now SVGA 800x600.
     * Encoding: HSIZE8/VSIZE8 are size/8; HSIZE/VSIZE are size/4 with bit[8]
     * carried in VHYX; ZMOW/ZMOH are the QVGA output size/4 and do not change.
     * CTRLI holds the pre-divider feeding the zoom block: with a 800-wide
     * input, 320 out needs no pre-division, so only LP_DP stays set. */
    {0xc0, 0x64},  /* HSIZE8:  800/8 = 100 = 0x64   (was 0xc8 = 1600) */
    {0xc1, 0x4b},  /* VSIZE8:  600/8 =  75 = 0x4b   (was 0x96 = 1200) */
    {0x8c, 0x00},
    {0x86, 0x3d},
    {0x50, 0x80},  /* CTRLI:   LP_DP only, no H/V pre-divider (was 0x92) */
    {0x51, 0xc8},  /* HSIZE:   800/4 = 200 = 0xc8   (was 0x90 + bit8)  */
    {0x52, 0x96},  /* VSIZE:   600/4 = 150 = 0x96   (was 0x2c + bit8)  */
    {0x53, 0x00},
    {0x54, 0x00},
    {0x55, 0x00},  /* VHYX:    no size bit[8] set                      */
    {0x5a, 0x50},
    {0x5b, 0x3c},
    {0x5c, 0x00},
    {0xd3, 0x04},
    {0x7f, 0x00},
    {0xda, 0x00},
    {0xe5, 0x1f},
    {0xe1, 0x67},
    {0xe0, 0x00},
    {0xdd, 0x7f},
    {0x05, 0x00},
    /* Image size and scaling (second pass) */
    {0xff, 0x00},
    {0xe0, 0x04},
    {0xc0, 0x64},  /* HSIZE8:  800/8 = 100 = 0x64   (was 0xc8 = 1600) */
    {0xc1, 0x4b},  /* VSIZE8:  600/8 =  75 = 0x4b   (was 0x96 = 1200) */
    {0x86, 0x3d},
    {0x50, 0x80},  /* CTRLI:   LP_DP only, no H/V pre-divider (was 0x92) */
    {0x51, 0xc8},  /* HSIZE:   800/4 = 200 = 0xc8   (was 0x90 + bit8)  */
    {0x52, 0x96},  /* VSIZE:   600/4 = 150 = 0x96   (was 0x2c + bit8)  */
    {0x53, 0x00},
    {0x54, 0x00},
    {0x55, 0x00},  /* VHYX:    no size bit[8] set                      */
    {0x57, 0x00},
    {0x5a, 0x50},  /* ZMOW — QVGA output: 320/4 = 80 = 0x50            */
    {0x5b, 0x3C},  /* ZMOH — QVGA output: 240/4 = 60 = 0x3C            */
    {0x5c, 0x00},
    {0xd3, 0x04},  /* R_DVP_SP: PCLK = sysclk/4. 153600 bytes at 6.25 MHz PCLK
                    * take ~25 ms; /8 would not drain a frame within one
                    * sensor frame period. */
    {0xe0, 0x00},
    /* RGB565 output format */
    {0xFF, 0x00},
    {0x05, 0x00},
    {0xDA, 0x08},  /* IMAGE_MODE = RGB565 */
    {0xda, 0x09},  /* RGB565 + byte swap for little-endian */
    {0x98, 0x00},
    {0x99, 0x00},
    {0x00, 0x00},
};

/** @brief  Number of register entries in the QQVGA table */
#define OV2640_QVGA_SIZE  (sizeof(OV2640_QVGA) / sizeof(OV2640_QVGA[0]))

/* =========================================================================
 *  PUBLIC FUNCTIONS
 * =========================================================================*/

/**
 * @brief  Read the OV2640 product ID.
 *
 * @details Selects the sensor register bank, then reads the PIDH register.
 *          Expected value: 0x26 for OV2640.
 */
uint8_t ov2640_read_id(I2C_HandleTypeDef *hi2c)
{
    uint8_t id = 0;
    ov2640_write_reg(hi2c, DSP_RA_DLMT, BANK_SENSOR);
    ov2640_read_reg(hi2c, SENSOR_PIDH, &id);
    return id;
}

/**
 * @brief  Initialize the OV2640 with QQVGA 160x120 RGB565 configuration.
 *
 * @details Follows the exact sequence from the official ST ov2640.c driver:
 *          1. Select sensor bank
 *          2. Write COM7 = 0x80 (software reset)
 *          3. Wait 200ms for reset to complete
 *          4. Write the entire OV2640_QVGA[] table register by register
 *             with 1ms delay between each write
 *
 *          This matches ov2640_Init() in the ST driver for CAMERA_R160x120.
 *
 * @param  hi2c  Pointer to the I2C handle (must be already initialized)
 * @retval HAL_OK on success, HAL_ERROR on any I2C failure
 */
HAL_StatusTypeDef ov2640_init(I2C_HandleTypeDef *hi2c)
{
    HAL_StatusTypeDef ret;

    /* Step 1: Software reset (same as ST driver) */
    printf("  [1/2] Software reset...\r\n");
    ret = ov2640_write_reg(hi2c, DSP_RA_DLMT, BANK_SENSOR);
    if (ret != HAL_OK) return ret;

    ret = ov2640_write_reg(hi2c, SENSOR_COM7, 0x80);
    if (ret != HAL_OK) return ret;

    HAL_Delay(200);

    /* Step 2: Write the complete QVGA register table */
    printf("  [2/2] Writing QVGA 320x240 RGB565 config (%u regs)...\r\n",
           (unsigned)OV2640_QVGA_SIZE);

    for (uint32_t i = 0; i < OV2640_QVGA_SIZE; i++) {
        ret = ov2640_write_reg(hi2c, OV2640_QVGA[i][0], OV2640_QVGA[i][1]);
        if (ret != HAL_OK) {
            printf("  ERROR at reg[%lu]: 0x%02X = 0x%02X\r\n",
                   (unsigned long)i, OV2640_QVGA[i][0], OV2640_QVGA[i][1]);
            return ret;
        }
        HAL_Delay(1);
    }

    printf("  OV2640 initialized: QVGA 320x240, RGB565\r\n");
    return HAL_OK;
}
