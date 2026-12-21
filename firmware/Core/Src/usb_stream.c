/**
 ******************************************************************************
 * @file    usb_stream.c
 * @brief   USB CDC streaming of camera frames + inference results
 * @project Glasses Detector
 ******************************************************************************
 */

#include "usb_stream.h"

#include "main.h"
#include "usb_device.h"
#include "usbd_cdc_if.h"
#include "usbd_def.h"

#include <string.h>

/* Defined in USB_DEVICE/App/usb_device.c but not re-exported by its header. */
extern USBD_HandleTypeDef hUsbDeviceFS;

/* ── Transmit state machine ──────────────────────────────────────────────
 *
 * Written by both the main loop (when starting a packet) and the USB
 * interrupt (when advancing it). The handover is one-way and guarded by
 * `busy`: the main loop only touches the other fields while `busy` is 0, and
 * the interrupt only touches them while `busy` is 1. That makes the pair safe
 * without disabling interrupts, provided `busy` is written last when arming
 * and first when disarming.
 */
static struct {
    volatile uint8_t  busy;     /**< 1 while a packet is in flight.          */
    volatile int      result;   /**< Latched outcome of the packet.          */
    volatile uint32_t sent;     /**< Payload bytes handed to the stack.      */
    const uint8_t    *payload;  /**< Frame being transmitted (not copied).   */
    uint8_t           header[USB_STREAM_HEADER_SIZE];
} tx;

/* ── Internal helpers ────────────────────────────────────────────────── */

/**
 * @brief  Queue the next payload chunk, or finish the packet.
 *
 * @details Shared by the arming path and the interrupt path. Assumes the CDC
 *          IN endpoint is idle, which is true right after a transmit-complete
 *          callback and right after the endpoint has been checked by the
 *          caller.
 *
 * @retval 1 A chunk was queued (packet still in flight).
 * @retval 0 Nothing left to send, or a hard failure — `tx.busy` was cleared.
 */
static int usb_stream_pump(void)
{
    const uint32_t remaining = USB_STREAM_FRAME_SIZE - tx.sent;

    if (remaining == 0u) {
        /* Whole payload acknowledged — packet done. */
        tx.busy = 0u;
        return 0;
    }

    const uint16_t chunk = (remaining > USB_STREAM_CHUNK_SIZE)
                               ? (uint16_t)USB_STREAM_CHUNK_SIZE
                               : (uint16_t)remaining;

    if (CDC_Transmit_FS((uint8_t *)(tx.payload + tx.sent), chunk) != USBD_OK) {
        /* The endpoint was supposed to be free. Give up on this packet rather
         * than spin inside an ISR; the next frame starts from a clean slate. */
        tx.result = USB_STREAM_ERR_USB_FAIL;
        tx.busy   = 0u;
        return 0;
    }

    tx.sent += chunk;
    return 1;
}

/* ── Public API ──────────────────────────────────────────────────────── */

int usb_stream_init(void)
{
    tx.busy    = 0u;
    tx.result  = USB_STREAM_OK;
    tx.sent    = 0u;
    tx.payload = NULL;
    return USB_STREAM_OK;
}

int usb_stream_is_ready(void)
{
    return (hUsbDeviceFS.dev_state == USBD_STATE_CONFIGURED) ? 1 : 0;
}

int usb_stream_wait_configured(uint32_t timeout_ms)
{
    const uint32_t deadline = HAL_GetTick() + timeout_ms;

    while (hUsbDeviceFS.dev_state != USBD_STATE_CONFIGURED) {
        if ((int32_t)(HAL_GetTick() - deadline) >= 0) {
            return USB_STREAM_ERR_TIMEOUT;
        }
        HAL_Delay(10);
    }
    return USB_STREAM_OK;
}

int usb_stream_tx_busy(void)
{
    return tx.busy ? 1 : 0;
}

int usb_stream_send_frame_async(const uint8_t *frame,
                                int8_t  raw_out,
                                uint8_t prob_255,
                                uint8_t pp_ms,
                                uint8_t inf_ms)
{
    if (!usb_stream_is_ready()) {
        return USB_STREAM_ERR_NOT_READY;
    }
    if (tx.busy) {
        return USB_STREAM_ERR_BUSY;
    }

    /* ── 1. Build the header in the persistent state ─────────────────────
     * It must outlive this call: USBD_CDC_SetTxBuffer stores the pointer
     * rather than copying, and the transfer is still in flight on return. */
    tx.header[0] = USB_STREAM_MAGIC_0;
    tx.header[1] = USB_STREAM_MAGIC_1;
    tx.header[2] = USB_STREAM_MAGIC_2;
    tx.header[3] = USB_STREAM_MAGIC_3;

    const uint32_t fsize = USB_STREAM_FRAME_SIZE;
    tx.header[4] = (uint8_t)(fsize         & 0xFFu);
    tx.header[5] = (uint8_t)((fsize >> 8)  & 0xFFu);
    tx.header[6] = (uint8_t)((fsize >> 16) & 0xFFu);
    tx.header[7] = (uint8_t)((fsize >> 24) & 0xFFu);

    tx.header[8]  = (uint8_t)raw_out;   /* int8 reinterpreted as unsigned */
    tx.header[9]  = prob_255;
    tx.header[10] = pp_ms;
    tx.header[11] = inf_ms;

    /* ── 2. Arm the state machine ────────────────────────────────────── */
    tx.payload = frame;
    tx.sent    = 0u;
    tx.result  = USB_STREAM_OK;
    tx.busy    = 1u;   /* written last: the ISR may fire from here on */

    /* ── 3. Kick off with the header ─────────────────────────────────── */
    if (CDC_Transmit_FS(tx.header, (uint16_t)sizeof(tx.header)) != USBD_OK) {
        tx.busy = 0u;
        return USB_STREAM_ERR_USB_FAIL;
    }

    return USB_STREAM_OK;
}

int usb_stream_tx_wait(uint32_t timeout_ms)
{
    const uint32_t deadline = HAL_GetTick() + timeout_ms;

    while (tx.busy) {
        if (!usb_stream_is_ready()) {
            /* Cable pulled or host reset mid-packet: the endpoint will never
             * drain. Abandon the packet so the buffer becomes reusable. */
            tx.busy = 0u;
            return USB_STREAM_ERR_NOT_READY;
        }
        if ((int32_t)(HAL_GetTick() - deadline) >= 0) {
            tx.busy = 0u;
            return USB_STREAM_ERR_TIMEOUT;
        }
    }

    return tx.result;
}

int usb_stream_send_frame(const uint8_t *frame,
                          int8_t  raw_out,
                          uint8_t prob_255,
                          uint8_t pp_ms,
                          uint8_t inf_ms)
{
    int rc = usb_stream_send_frame_async(frame, raw_out, prob_255,
                                         pp_ms, inf_ms);
    if (rc != USB_STREAM_OK) {
        return rc;
    }
    return usb_stream_tx_wait(USB_STREAM_TX_TIMEOUT_MS);
}

void usb_stream_on_tx_complete(void)
{
    if (!tx.busy) {
        return;   /* Not our transfer — ignore. */
    }
    (void)usb_stream_pump();
}
