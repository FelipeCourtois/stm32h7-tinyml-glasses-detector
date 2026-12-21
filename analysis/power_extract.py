"""Reduce a Nordic PPK2 recording (.ppk2) to compact CSVs for the analysis.

A .ppk2 file is a ZIP whose ``session.raw`` holds, per sample, a float32 current
in microamps and a uint16 of digital inputs (format version 2). Both recordings
were taken at 100 kS/s in source-meter mode (3.3 V on the board 3V3 pin).

Outputs, under data/power/:
  <name>_10ms.csv       mean current of every 10 ms window, the whole recording
  <name>_cycle_0p5ms.csv  (optional) 0.5 ms means over one full-cycle phase,
                          to show the stages inside a processing cycle

Phase boundaries fall on the 10 ms grid, so phase means computed from the
10 ms file equal those computed from the raw samples.

Usage:
    python analysis/power_extract.py reference recording-1.ppk2 --cycle-phase 4
    python analysis/power_extract.py ab recording-2.ppk2
"""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "power"
FS = 100_000


def read_current_ma(path: Path) -> np.ndarray:
    with zipfile.ZipFile(path) as z:
        raw = z.read("session.raw")
    dt = np.dtype([("i", "<f4"), ("d", "<u2")])
    return np.frombuffer(raw, dtype=dt)["i"].astype(np.float64) / 1000.0


def window_means(i: np.ndarray, samples: int) -> np.ndarray:
    return i[: len(i) // samples * samples].reshape(-1, samples).mean(1)


def full_cycle_starts(m10: np.ndarray) -> list[float]:
    """Start time (s) of every full-cycle phase: the only work phase longer than 8 s."""
    active = m10 > 200
    starts, s = [], 0
    for k in range(1, len(active) + 1):
        if k == len(active) or active[k] != active[s]:
            if active[s] and (k - s) / 100 > 8:
                starts.append(s / 100)
            s = k
    return starts


def save(path: Path, header: str, t: np.ndarray, v: np.ndarray, t_fmt: str) -> None:
    np.savetxt(path, np.column_stack([t, v]), delimiter=",", header=header,
               comments="", fmt=[t_fmt, "%.3f"])
    print(f"{len(v)} rows -> {path.relative_to(ROOT)}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name")
    ap.add_argument("ppk2", type=Path)
    ap.add_argument("--cycle-phase", type=int, default=None,
                    help="index (from 0) of the full-cycle phase to export at 0.5 ms")
    args = ap.parse_args()

    i = read_current_ma(args.ppk2)
    print(f"{args.ppk2.name}: {len(i) / FS:.1f} s, mean {i.mean():.1f} mA")
    OUT.mkdir(parents=True, exist_ok=True)
    m10 = window_means(i, FS // 100)
    save(OUT / f"{args.name}_10ms.csv", "t_s,current_ma",
         np.arange(len(m10)) / 100, m10, "%.2f")

    if args.cycle_phase is not None:
        t0 = full_cycle_starts(m10)[args.cycle_phase]
        seg = i[int(t0 * FS): int((t0 + 10) * FS)]
        m05 = window_means(seg, FS // 2000)
        save(OUT / f"{args.name}_cycle_0p5ms.csv", "t_ms,current_ma",
             np.arange(len(m05)) * 0.5, m05, "%.1f")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
