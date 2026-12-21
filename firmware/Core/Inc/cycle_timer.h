/**
 ******************************************************************************
 * @file    cycle_timer.h
 * @brief   Cycle-accurate stopwatch based on the Cortex-M7 DWT unit.
 *
 * The DWT (Data Watchpoint & Trace) unit exposes a free-running 32-bit cycle
 * counter (CYCCNT) clocked at the CPU core frequency (480 MHz on this board).
 * That gives ~2.08 ns resolution — far finer than the 1 ms SysTick that
 * HAL_GetTick() reports — which is what we need to break the inference
 * pipeline down into per-stage timings.
 *
 * The counter is 32-bit, so it wraps every 2^32 / 480e6 ≈ 8.95 s. All our
 * stages are milliseconds long, and cycle_timer_diff() uses unsigned
 * arithmetic, so a single wrap between start/stop is handled correctly.
 *
 * This is a debug-unit feature of the core — it is NOT configured by CubeMX,
 * so nothing in the .ioc needs to change and this survives regeneration.
 ******************************************************************************
 */
#ifndef CYCLE_TIMER_H
#define CYCLE_TIMER_H

#include "stm32h7xx_hal.h"
#include <stdint.h>

/**
 * @brief Enable the DWT cycle counter. Call once, after SystemClock_Config().
 */
static inline void cycle_timer_init(void)
{
    /* Enable the trace subsystem (required before DWT can count). */
    CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
    /* Reset and start the cycle counter. */
    DWT->CYCCNT = 0u;
    DWT->CTRL  |= DWT_CTRL_CYCCNTENA_Msk;
}

/**
 * @brief Read the current cycle count.
 */
static inline uint32_t cycle_timer_now(void)
{
    return DWT->CYCCNT;
}

/**
 * @brief Cycles elapsed between two samples (wrap-safe for one wrap).
 */
static inline uint32_t cycle_timer_diff(uint32_t start, uint32_t end)
{
    return end - start;  /* unsigned wrap gives the correct delta */
}

/**
 * @brief Convert a cycle count to microseconds using the real core clock.
 *
 * Uses SystemCoreClock so it stays correct if the clock tree ever changes.
 */
static inline uint32_t cycles_to_us(uint32_t cycles)
{
    return (uint32_t)(((uint64_t)cycles * 1000000u) / SystemCoreClock);
}

#endif /* CYCLE_TIMER_H */
