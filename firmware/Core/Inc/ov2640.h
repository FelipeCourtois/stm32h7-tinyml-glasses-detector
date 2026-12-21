/**
 * @file    ov2640.h
 * @brief   OV2640 camera driver for STM32H743 — register definitions and API.
 *
 * @details Based on the official ST OV2640 component driver (V1.0.2) register
 *          tables and the STM324x9I-EVAL BSP initialization sequence.
 *
 *          The OV2640 has two register banks:
 *          - DSP bank  (bank select 0xFF = 0x00): digital image processing
 *          - Sensor bank (bank select 0xFF = 0x01): CMOS sensor control
 *
 *          The active bank is selected by writing to register 0xFF.
 *          All register access goes through I2C (SCCB-compatible protocol).
 *
 *          Hardware connection (WeAct MiniSTM32H7xx V1.2):
 *          - DCMI_D0=PC6, D1=PC7, D2=PE0, D3=PE1, D4=PE4, D5=PD3, D6=PE5, D7=PE6
 *          - DCMI_HSYNC=PA4, DCMI_VSYNC=PB7, DCMI_PIXCLK=PA6
 *          - MCO1/XCLK=PA8, I2C1_SCL=PB8, I2C1_SDA=PB9
 */

#ifndef OV2640_H
#define OV2640_H

#include <stdint.h>
#include "stm32h7xx_hal.h"

/* ── I2C Address ──────────────────────────────────────────────────────────
 * OV2640 7-bit address is 0x30. The STM32 HAL expects the address
 * left-shifted by 1: 0x30 << 1 = 0x60.
 * The LSB is used internally by the HAL for R/W direction. */
#define OV2640_ADDR             0x60

/** @brief  OV2640 product ID (high byte of PID register) */
#define OV2640_ID               0x26

/* ── Bank Selection ──────────────────────────────────────────────────────
 * Register 0xFF controls which register bank is active.
 * Must be written before accessing registers in the desired bank. */
#define REG_BANK_SEL            0xFF
#define BANK_DSP                0x00
#define BANK_SENSOR             0x01

/* ── DSP Bank Registers (0xFF = 0x00) ────────────────────────────────────
 * The DSP performs post-processing on the raw sensor image: scaling,
 * color conversion, JPEG compression, overlay, etc. */
#define DSP_R_BYPASS            0x05  /**< @brief DSP bypass: 0=active, 1=bypass */
#define DSP_QS                  0x44  /**< @brief JPEG quantization scale factor */
#define DSP_CTRLI               0x50  /**< @brief Scale control: H/V dividers */
#define DSP_HSIZE               0x51  /**< @brief Output image width (bits 7:0) */
#define DSP_VSIZE               0x52  /**< @brief Output image height (bits 7:0) */
#define DSP_XOFFL               0x53  /**< @brief Window X offset (bits 7:0) */
#define DSP_YOFFL               0x54  /**< @brief Window Y offset (bits 7:0) */
#define DSP_VHYX                0x55  /**< @brief High bits of HSIZE/VSIZE/XOFF/YOFF */
#define DSP_DPRP                0x56  /**< @brief Test pattern decimal point */
#define DSP_TEST                0x57  /**< @brief Test pattern: 0=disabled */
#define DSP_ZMOW                0x5A  /**< @brief Zoom output width (actual = val x 4) */
#define DSP_ZMOH                0x5B  /**< @brief Zoom output height (actual = val x 4) */
#define DSP_ZMHH                0x5C  /**< @brief High bits of ZMOW/ZMOH */
#define DSP_BPADDR              0x7C  /**< @brief SDE indirect register address */
#define DSP_BPDATA              0x7D  /**< @brief SDE indirect register data */
#define DSP_CTRL2               0x86  /**< @brief DSP control 2: DCW, SDE, UV_ADJ, UV_AVG */
#define DSP_CTRL3               0x87  /**< @brief DSP control 3: BPC, WPC */
#define DSP_SIZEL               0x8C  /**< @brief Additional low bits of image size */
#define DSP_HSIZE8              0xC0  /**< @brief Actual H size = HSIZE8 x 4 */
#define DSP_VSIZE8              0xC1  /**< @brief Actual V size = VSIZE8 x 4 */
#define DSP_CTRL0               0xC2  /**< @brief DSP control 0: AEC_EN and misc enables */
#define DSP_CTRL1               0xC3  /**< @brief DSP control 1: CIP, DMY, RAW_GMA, DG, AWB */
#define DSP_R_DVP_SP            0xD3  /**< @brief DVP output clock divider */
#define DSP_IMAGE_MODE          0xDA  /**< @brief Image mode: JPEG/RGB565/YUV422/RAW */
#define DSP_RESET               0xE0  /**< @brief Reset internal DSP modules */
#define DSP_MS_SP               0xF0  /**< @brief SCCB master speed */
#define DSP_SS_ID               0x7F  /**< @brief SCCB slave ID */
#define DSP_SS_CTRL             0xF8  /**< @brief SCCB slave control */
#define DSP_MC_BIST             0xF9  /**< @brief Built-in self test */
#define DSP_MC_AL               0xFA  /**< @brief MCU program address low */
#define DSP_MC_AH               0xFB  /**< @brief MCU program address high */
#define DSP_MC_D                0xFC  /**< @brief MCU program data */
#define DSP_P_CMD               0xFD  /**< @brief SCCB protocol command */
#define DSP_P_STATUS            0xFE  /**< @brief SCCB protocol status */
#define DSP_RA_DLMT             0xFF  /**< @brief Register bank select (same as REG_BANK_SEL) */

/** @name IMAGE_MODE (0xDA) bit definitions */
/** @{ */
#define IMAGE_MODE_Y8_DVP_EN    0x40
#define IMAGE_MODE_JPEG_EN      0x10
#define IMAGE_MODE_YUV422       0x00
#define IMAGE_MODE_RAW10        0x04
#define IMAGE_MODE_RGB565       0x08
#define IMAGE_MODE_HREF_VSYNC   0x02
#define IMAGE_MODE_LBYTE_FIRST  0x01
/** @} */

/** @name RESET (0xE0) bit definitions */
/** @{ */
#define RESET_MICROC            0x40
#define RESET_SCCB              0x20
#define RESET_JPEG              0x10
#define RESET_DVP               0x04
#define RESET_IPU               0x02
#define RESET_CIF               0x01
/** @} */

/** @name CTRL2 (0x86) bit definitions */
/** @{ */
#define CTRL2_DCW_EN            0x20  /**< @brief Down-scaling enable */
#define CTRL2_SDE_EN            0x10  /**< @brief Special Digital Effects enable */
#define CTRL2_UV_ADJ_EN         0x08  /**< @brief UV auto-adjust enable */
#define CTRL2_UV_AVG_EN         0x04  /**< @brief UV average enable */
#define CTRL2_CMX_EN            0x01  /**< @brief Color matrix enable */
/** @} */

/* ── Sensor Bank Registers (0xFF = 0x01) ─────────────────────────────────
 * Direct control of the CMOS sensor: gain, exposure, timing, windowing,
 * AGC, AEC, and identification. */
#define SENSOR_GAIN             0x00  /**< @brief AGC gain (bits 7:0) */
#define SENSOR_COM1             0x03  /**< @brief Common control 1: dummy frames */
#define SENSOR_REG04            0x04  /**< @brief Mirror, flip, AEC bits */
#define SENSOR_REG08            0x08  /**< @brief Frame exposure (bits 7:0) */
#define SENSOR_COM2             0x09  /**< @brief Common control 2: standby, drive */
#define SENSOR_PIDH             0x0A  /**< @brief Product ID high (read-only: 0x26) */
#define SENSOR_PIDL             0x0B  /**< @brief Product ID low (read-only: 0x4x) */
#define SENSOR_COM3             0x0C  /**< @brief Common control 3: band filter */
#define SENSOR_COM4             0x0D  /**< @brief Common control 4: clock frequency */
#define SENSOR_AEC              0x10  /**< @brief AEC exposure (bits 9:2) */
#define SENSOR_CLKRC            0x11  /**< @brief Clock rate control: internal prescaler */
#define SENSOR_COM7             0x12  /**< @brief Common control 7: RESET, resolution */
#define SENSOR_COM8             0x13  /**< @brief Common control 8: banding, AGC, AEC */
#define SENSOR_COM9             0x14  /**< @brief Common control 9: AGC gain ceiling */
#define SENSOR_COM10            0x15  /**< @brief Common control 10: PCLK, HREF, VSYNC */
#define SENSOR_HREFST           0x17  /**< @brief Horizontal window start */
#define SENSOR_HREFEND          0x18  /**< @brief Horizontal window end */
#define SENSOR_VSTRT            0x19  /**< @brief Vertical window start */
#define SENSOR_VEND             0x1A  /**< @brief Vertical window end */
#define SENSOR_MIDH             0x1C  /**< @brief Manufacturer ID high (read-only: 0x7F) */
#define SENSOR_MIDL             0x1D  /**< @brief Manufacturer ID low (read-only: 0xA2) */
#define SENSOR_AEW              0x24  /**< @brief Luminance signal high range (AEC) */
#define SENSOR_AEB              0x25  /**< @brief Luminance signal low range (AEC) */
#define SENSOR_VV               0x26  /**< @brief Fast mode large step range */
#define SENSOR_REG2A            0x2A  /**< @brief Line interval adjust (bits 15:8) */
#define SENSOR_FRARL            0x2B  /**< @brief Line interval adjust (bits 7:0) */
#define SENSOR_ADDVFL           0x2D  /**< @brief Extra lines (LSB) */
#define SENSOR_ADDVFH           0x2E  /**< @brief Extra lines (MSB) */
#define SENSOR_YAVG             0x2F  /**< @brief Luminance average (read-only) */
#define SENSOR_REG32            0x32  /**< @brief Extra HREF bits */
#define SENSOR_ARCOM2           0x34  /**< @brief Zoom window horizontal start */
#define SENSOR_REG45            0x45  /**< @brief AGC upper limit */
#define SENSOR_FLL              0x46  /**< @brief Frame length low */
#define SENSOR_FLH              0x47  /**< @brief Frame length high */
#define SENSOR_COM19            0x48  /**< @brief Zoom mode vertical window */
#define SENSOR_ZOOMS            0x49  /**< @brief Zoom mode vertical start */
#define SENSOR_COM22            0x4B  /**< @brief Flash light control */
#define SENSOR_COM25            0x4E  /**< @brief 50Hz/60Hz banding AEC */
#define SENSOR_BD50             0x4F  /**< @brief 50Hz banding step */
#define SENSOR_BD60             0x50  /**< @brief 60Hz banding step */
#define SENSOR_REG5D            0x5D  /**< @brief AVGsel */
#define SENSOR_REG5E            0x5E  /**< @brief AVGsel */
#define SENSOR_REG5F            0x5F  /**< @brief AVGsel */
#define SENSOR_REG60            0x60  /**< @brief AVGsel */
#define SENSOR_HISTO_LOW        0x61  /**< @brief Histogram algo low level */
#define SENSOR_HISTO_HIGH       0x62  /**< @brief Histogram algo high level */

/* ── DCMI Polarity Configuration ─────────────────────────────────────────
 * From the ST BSP reference (stm324x9i_eval_camera.c):
 *   HSYNC: Active LOW
 *   VSYNC: Active LOW
 *   PCLK:  Rising edge
 * These are the correct settings for the OV2640 in RGB565 mode. */

/* ── Public API ──────────────────────────────────────────────────────── */

/**
 * @brief  Configure MCO1 on PA8 to provide XCLK to the OV2640.
 *
 * @details The OV2640 requires an external clock (XCLK) to operate.
 *          This function configures the STM32H743 MCO1 output on PA8
 *          to provide a suitable clock frequency.
 *
 *          The GPIO is configured with VERY_HIGH speed to ensure clean
 *          edges at the output frequency. The MCO1 source is HSE (25 MHz)
 *          divided by 2 = 12.5 MHz, which is within the OV2640 operating
 *          range of 6-27 MHz.
 *
 * @note   This function MUST be called BEFORE ov2640_init(), as the camera
 *         needs XCLK to respond to I2C register writes for init.
 *         The BSP reference uses: MCO init -> 100ms delay -> camera init.
 */
void ov2640_mco1_init(void);

/**
 * @brief  Initialize the OV2640 camera module.
 *
 * @details Performs the full initialization sequence from the official
 *          ST OV2640 driver:
 *          1. Software reset (COM7 bit 7) + 200ms delay
 *          2. Write the complete QVGA 320x240 register table
 *             (sensor + DSP + resolution + RGB565 output format)
 *
 *          The register table is derived from the ST OV2640_QQVGA[]
 *          table (V1.0.2), changing only the two ZMOW/ZMOH bytes that
 *          select the second-pass DSP output resolution. Everything else
 *          (sensor timing, DSP processing, gamma, color matrix, AWB,
 *          intermediate scaler) is identical.
 *
 * @param  hi2c  Pointer to the I2C handle (must be already initialized)
 * @retval HAL_OK on success, HAL_ERROR on I2C communication failure
 */
HAL_StatusTypeDef ov2640_init(I2C_HandleTypeDef *hi2c);

/**
 * @brief  Read the OV2640 product ID.
 *
 * @param  hi2c  Pointer to the I2C handle
 * @retval Product ID high byte (expected: 0x26 for OV2640)
 */
uint8_t ov2640_read_id(I2C_HandleTypeDef *hi2c);

/**
 * @brief  Write a single register to the OV2640 via I2C (SCCB).
 *
 * @param  hi2c  Pointer to the I2C handle
 * @param  reg   Register address
 * @param  val   Value to write
 * @retval HAL_OK on success
 */
HAL_StatusTypeDef ov2640_write_reg(I2C_HandleTypeDef *hi2c,
                                    uint8_t reg, uint8_t val);

/**
 * @brief  Read a single register from the OV2640 via I2C.
 *
 * @param  hi2c  Pointer to the I2C handle
 * @param  reg   Register address to read
 * @param  val   Pointer to store the read value
 * @retval HAL_OK on success
 */
HAL_StatusTypeDef ov2640_read_reg(I2C_HandleTypeDef *hi2c,
                                   uint8_t reg, uint8_t *val);

#endif /* OV2640_H */
