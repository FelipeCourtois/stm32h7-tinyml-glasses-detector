/**
 ******************************************************************************
 * @file    usb_stream.h
 * @brief   USB CDC streaming of camera frames + inference results
 * @project Glasses Detector
 ******************************************************************************
 * @details
 *  Transmits a binary packet over the USB Virtual COM Port at every frame:
 *
 *    Offset  Size    Field
 *    ------  ------  -------------------------------------------------------
 *       0       4    Magic bytes ASCII "FRAM" (0x46 0x52 0x41 0x4D)
 *       4       4    Frame size in bytes, little-endian uint32_t (= 153600)
 *       8       1    Raw int8 inference output
 *       9       1    uint8_t prob_255 = (uint8_t)(probability * 255.0f)
 *      10       1    uint8_t preprocess_time_ms (saturated to 255)
 *      11       1    uint8_t inference_time_ms  (saturated to 255)
 *      12  153600    RGB565 frame buffer (QVGA 320x240, little-endian)
 *    -----  ------
 *    153612  total bytes per packet
 *
 *  ## Transmission model
 *
 *  The packet is pushed by the USB interrupt, not by the caller. The caller
 *  starts a packet with @ref usb_stream_send_frame_async and returns at once;
 *  every time the CDC IN endpoint drains, @ref usb_stream_on_tx_complete queues
 *  the next chunk from interrupt context until the packet is done.
 *
 *  On Full Speed the bulk ceiling is 19 packets x 64 B per 1 ms frame =
 *  1216 B/ms, so a 153612 B packet needs >= 126 ms on the wire. With two frame
 *  buffers that time could overlap the next capture and inference; this
 *  firmware has RAM for a single frame buffer next to the 160x160 network, so
 *  the main loop waits for the packet before capturing again.
 *
 *  The caller is responsible for not overwriting a buffer that is still in
 *  flight: see @ref usb_stream_tx_busy / @ref usb_stream_tx_wait.
 *
 *  ## Chunk size and zero-length packets
 *
 *  @c USBD_CDC_DataIn appends a zero-length packet whenever a transfer is an
 *  exact multiple of the 64-byte endpoint size, and only invokes the transmit
 *  complete callback afterwards. Chunks are therefore kept large (three per
 *  frame rather than thirty-eight) to keep those extra bus transactions rare.
 *  The hardware ceiling for one transfer is 1023 packets x 64 B = 65472 B,
 *  which @ref USB_STREAM_CHUNK_SIZE stays below.
 ******************************************************************************
 */

#ifndef USB_STREAM_H
#define USB_STREAM_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ── Protocol constants ──────────────────────────────────────────────── */

/** @brief Total RGB565 frame payload size in bytes (QVGA 320x240x2). */
#define USB_STREAM_FRAME_SIZE      153600u

/** @brief Size of the fixed packet header in bytes. */
#define USB_STREAM_HEADER_SIZE     12u

/** @brief Total packet size = header + frame payload. */
#define USB_STREAM_PACKET_SIZE     (USB_STREAM_HEADER_SIZE + USB_STREAM_FRAME_SIZE)

/** @brief Magic byte 0 — first byte of the ASCII tag "FRAM". */
#define USB_STREAM_MAGIC_0         0x46u   /* 'F' */
/** @brief Magic byte 1 — second byte of the ASCII tag "FRAM". */
#define USB_STREAM_MAGIC_1         0x52u   /* 'R' */
/** @brief Magic byte 2 — third byte of the ASCII tag "FRAM". */
#define USB_STREAM_MAGIC_2         0x41u   /* 'A' */
/** @brief Magic byte 3 — fourth byte of the ASCII tag "FRAM". */
#define USB_STREAM_MAGIC_3         0x4Du   /* 'M' */

/* ── Tuning knobs ────────────────────────────────────────────────────── */

/**
 * @brief Chunk size used to fragment the frame payload across USB CDC.
 *
 * @details 153600 = 3 x 51200, so the payload is sent in exactly three
 *          transfers. Must stay at or below 65472 (1023 x 64), the largest
 *          single transfer an OTG_FS bulk IN endpoint can describe.
 */
#define USB_STREAM_CHUNK_SIZE      51200u

/** @brief Deadline for a whole packet to leave the device (ms). */
#define USB_STREAM_TX_TIMEOUT_MS   500u

/* ── Return codes ────────────────────────────────────────────────────── */

/** @brief Operation completed successfully. */
#define USB_STREAM_OK              0
/** @brief Transmission failed because the host link is not configured. */
#define USB_STREAM_ERR_NOT_READY   (-1)
/** @brief CDC IN endpoint stayed busy for longer than the timeout. */
#define USB_STREAM_ERR_TIMEOUT     (-2)
/** @brief Underlying USB device stack reported a transmission failure. */
#define USB_STREAM_ERR_USB_FAIL    (-3)
/** @brief A packet is still in flight; the previous one must finish first. */
#define USB_STREAM_ERR_BUSY        (-4)

/* ── Public API ──────────────────────────────────────────────────────── */

/**
 * @brief  Initialise the USB streaming layer.
 *
 * @details Clears the transmit state machine. The USB device stack itself is
 *          already brought up by @c MX_USB_DEVICE_Init() during board setup.
 *
 * @retval ::USB_STREAM_OK on success (always succeeds today).
 */
int usb_stream_init(void);

/**
 * @brief  Block until the USB device is fully configured by the host.
 *
 * @param  timeout_ms  Maximum time to wait, in milliseconds.
 *
 * @retval ::USB_STREAM_OK          Device is configured.
 * @retval ::USB_STREAM_ERR_TIMEOUT Timeout elapsed before enumeration.
 */
int usb_stream_wait_configured(uint32_t timeout_ms);

/**
 * @brief  Return non-zero when the host has fully enumerated the device.
 *
 * @retval 1 USB device is in the CONFIGURED state.
 * @retval 0 USB device is not configured.
 */
int usb_stream_is_ready(void);

/**
 * @brief  Start transmitting a frame packet; return as soon as it is queued.
 *
 * @details Copies the metadata into an internal header, hands the first
 *          transfer to the USB stack and returns immediately. The remaining
 *          chunks are pushed from the USB interrupt as the endpoint drains.
 *
 * @warning @p frame must stay untouched until the packet completes. Poll
 *          @ref usb_stream_tx_busy, or call @ref usb_stream_tx_wait, before
 *          reusing it as a DCMI destination.
 *
 * @param  frame      Pointer to the @ref USB_STREAM_FRAME_SIZE byte RGB565
 *                    buffer. No intermediate copy is made.
 * @param  raw_out    Raw int8 output of the network (post-quantisation).
 * @param  prob_255   Probability quantised to 8 bits: @c (uint8_t)(prob*255).
 * @param  pp_ms      Last preprocessing time in ms, clamped to 255.
 * @param  inf_ms     Last inference time in ms, clamped to 255.
 *
 * @retval ::USB_STREAM_OK             Packet accepted and in flight.
 * @retval ::USB_STREAM_ERR_NOT_READY  Device is not configured by the host.
 * @retval ::USB_STREAM_ERR_BUSY       Previous packet has not finished.
 * @retval ::USB_STREAM_ERR_USB_FAIL   The stack rejected the first transfer.
 */
int usb_stream_send_frame_async(const uint8_t *frame,
                                int8_t  raw_out,
                                uint8_t prob_255,
                                uint8_t pp_ms,
                                uint8_t inf_ms);

/**
 * @brief  Report whether a packet is still being transmitted.
 *
 * @retval 1 A packet is in flight; its frame buffer must not be touched.
 * @retval 0 The transmitter is idle.
 */
int usb_stream_tx_busy(void);

/**
 * @brief  Block until the in-flight packet completes.
 *
 * @details Returns immediately when the transmitter is already idle. On
 *          timeout — or if the host disappears mid-packet — the transmit state
 *          is reset so the next frame can start cleanly, and the buffer of the
 *          abandoned packet becomes safe to reuse.
 *
 * @param  timeout_ms  Maximum time to wait, in milliseconds.
 *
 * @retval ::USB_STREAM_OK            Packet left the device.
 * @retval ::USB_STREAM_ERR_TIMEOUT   Deadline elapsed; state was reset.
 * @retval ::USB_STREAM_ERR_NOT_READY Host went away; state was reset.
 * @retval ::USB_STREAM_ERR_USB_FAIL  The stack failed mid-packet.
 */
int usb_stream_tx_wait(uint32_t timeout_ms);

/**
 * @brief  Transmit a frame packet and block until it has fully left.
 *
 * @details Convenience wrapper: @ref usb_stream_send_frame_async followed by
 *          @ref usb_stream_tx_wait. Serialises wire time with compute time,
 *          so prefer the asynchronous pair in the streaming loop.
 *
 * @param  frame      RGB565 frame buffer to send.
 * @param  raw_out    Raw int8 output of the network.
 * @param  prob_255   Probability quantised to 8 bits.
 * @param  pp_ms      Preprocessing time in ms, clamped to 255.
 * @param  inf_ms     Inference time in ms, clamped to 255.
 *
 * @return ::USB_STREAM_OK, or the first error encountered.
 */
int usb_stream_send_frame(const uint8_t *frame,
                          int8_t  raw_out,
                          uint8_t prob_255,
                          uint8_t pp_ms,
                          uint8_t inf_ms);

/**
 * @brief  Advance the packet transmission; called from the USB interrupt.
 *
 * @details Hooked into @c CDC_TransmitCplt_FS. Queues the next chunk of the
 *          packet in flight, or marks the packet complete when the payload is
 *          exhausted. Does nothing when no packet is in flight, so unrelated
 *          CDC traffic is harmless.
 *
 * @warning Runs in interrupt context.
 */
void usb_stream_on_tx_complete(void);

#ifdef __cplusplus
}
#endif

#endif /* USB_STREAM_H */
