#!/bin/sh
# Flash a latency-bench build (APP_MODE=3) and record its USART1 report.
#
# Writes two files under data/bench/:
#   <name>.txt  full UART output (equivalence tests, per-stage summary)
#   <name>.csv  one row per measured cycle, in microseconds
#
# Usage, from firmware/:
#   test/bench.sh build/bench-O0 o0                         # -O0 reference
#   test/bench.sh build/bench-Os os                         # -Os
#   test/bench.sh build/bench-O0-no-caches o0-no-caches     # -DCPU_CACHES=0
#   test/bench.sh build/bench-Os os /dev/cu.usbserial-XXXX  # explicit port
#
# Requirements: ST-LINK on SWD, a USB-UART adapter on USART1 (115200 8N1) and
# the camera connected. The scene does not affect timing.
#
# Re-flash the default (USB streaming) build afterwards:
#   test/bench.sh --restore
#
# STM32_PROGRAMMER_CLI overrides the path to STM32_Programmer_CLI.
set -eu

PROG=${STM32_PROGRAMMER_CLI:-$(command -v STM32_Programmer_CLI || true)}
[ -n "$PROG" ] || { echo "STM32_Programmer_CLI not found; set STM32_PROGRAMMER_CLI"; exit 1; }
cd "$(dirname "$0")/.."

if [ "${1:-}" = "--restore" ]; then
    "$PROG" -c port=SWD mode=UR -w build/Debug/glasses-detector-firmware.elf -v -rst
    exit 0
fi

BUILD=$1
NAME=$2
PORT=${3:-$(ls /dev/cu.usbserial* /dev/cu.wchusbserial* /dev/cu.usbmodem* /dev/ttyUSB* 2>/dev/null | head -1)}
[ -n "$PORT" ] || { echo "no serial port found; pass it as the third argument"; exit 1; }

OUT=../data/bench
mkdir -p "$OUT"
TXT="$OUT/$NAME.txt"
CSV="$OUT/$NAME.csv"

# Two readers on the same port split the bytes between them.
if command -v lsof >/dev/null && lsof "$PORT" >/dev/null 2>&1; then
    echo "port $PORT is already open by another process:"; lsof "$PORT"; exit 1
fi

# Configure and read in the same open() of the port: on macOS, settings applied
# by a separate `stty -f` may revert when the port is reopened.
( stty 115200 cs8 -cstopb -parenb raw -echo; exec cat ) < "$PORT" > "$TXT" &
READER=$!                      # port open before reset: nothing is lost
trap 'kill $READER 2>/dev/null || true' EXIT INT TERM HUP

"$PROG" -c port=SWD mode=UR -w "$BUILD/glasses-detector-firmware.elf" -v -rst

# 2 s start-up + 20 sensor periods + 103 cycles: under a minute at 160x160 with
# the caches on; with them off a single cycle can exceed one second.
n=0
until grep -q "BENCH DONE" "$TXT"; do
    n=$((n + 1))
    [ $n -le 600 ] || { echo "no 'BENCH DONE' within 600 s; see $TXT"; exit 1; }
    sleep 1
done

sed -n '/=== CSV ===/,/=== BENCH DONE ===/p' "$TXT" | sed '1d;$d' | tr -d '\r' > "$CSV"
echo "saved: $TXT and $CSV"
sed -n '/stage/,/period/p' "$TXT" | tr -d '\r'
