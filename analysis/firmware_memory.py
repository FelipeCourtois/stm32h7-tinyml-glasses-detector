"""Memory footprint of firmware builds, per STM32H743 region, from the ELF.

Reads section sizes with ``arm-none-eabi-size -A`` and the size of the two
buffers that matter (``activations`` and ``in_data``) with ``arm-none-eabi-nm``,
and writes one row per build to data/memory/firmware_memory.csv.

Usage (from the repository root, after building the variants):
    python analysis/firmware_memory.py firmware/build/Debug firmware/build/collect-Os ...
"""

from __future__ import annotations

import csv
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "memory" / "firmware_memory.csv"

#: (name, start address, size in bytes), from the STM32H743 memory map.
REGIONS = (
    ("flash", 0x08000000, 2 * 1024 * 1024),
    ("dtcm", 0x20000000, 128 * 1024),
    ("ram_d1", 0x24000000, 512 * 1024),
    ("ram_d2", 0x30000000, 288 * 1024),
    ("ram_d3", 0x38000000, 64 * 1024),
    ("itcm", 0x00000000, 64 * 1024),
)
SYMBOLS = ("activations", "in_data")


def region_of(addr: int) -> str | None:
    for name, start, size in REGIONS:
        if start <= addr < start + size:
            return name
    return None


def footprint(elf: Path) -> dict[str, int]:
    out = subprocess.run(["arm-none-eabi-size", "-A", str(elf)],
                         capture_output=True, text=True, check=True).stdout
    used = dict.fromkeys((r[0] for r in REGIONS), 0)
    for line in out.splitlines()[2:]:
        parts = line.split()
        if len(parts) < 3 or not parts[2].isdigit():
            continue
        name, size, addr = parts[0], int(parts[1]), int(parts[2])
        if name.startswith((".debug", ".comment", ".ARM.attributes")):
            continue  # not loaded on the target (address 0)
        region = region_of(addr)
        if region is None or size == 0:
            continue
        used[region] += size
        if name == ".data":  # initial values are stored in Flash too
            used["flash"] += size
    nm = subprocess.run(["arm-none-eabi-nm", "--print-size", str(elf)],
                        capture_output=True, text=True, check=True).stdout
    sym = dict.fromkeys(SYMBOLS, 0)
    for line in nm.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[3] in SYMBOLS:
            sym[parts[3]] = int(parts[1], 16)
    return {**used, **{f"sym_{k}": v for k, v in sym.items()}}


def main(builds: list[str]) -> int:
    rows = []
    for b in builds:
        elf = Path(b) / "glasses-detector-firmware.elf"
        rows.append({"build": Path(b).name, **footprint(elf)})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        print(f"{r['build']:<28} flash {r['flash']:>8,}  D1 {r['ram_d1']:>8,} "
              f"({100 * r['ram_d1'] / (512 * 1024):5.2f}%)  D2 {r['ram_d2']:>8,}")
    print(f"written {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
