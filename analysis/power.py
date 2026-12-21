"""Power consumption results and their figures.

Two recordings with a Nordic Power Profiler Kit II in source-meter mode
(3.3 V on the board 3V3 pin, 100 kS/s), reduced by power_extract.py to the
CSVs in data/power/. The board ran the power-measurement firmware
(APP_MODE=4), which repeats a 36 s sequence:

  rest 5 s | full cycle 10 s | rest 2 s | inference only 5 s | rest 2 s |
  preprocessing only 5 s | rest 2 s | capture only 5 s

"Rest" is the CPU in WFI with the camera on. Each phase mean excludes 0.5 s at
both edges. The energy of one processing cycle combines the phase currents with
the stage durations of the latency bench (data/bench/o0.csv).

  reference   one firmware version, 345.6 s
  ab          reference (A) and low-power version (B) alternating every
              sequence, 853.2 s. B gates the clocks of unused peripherals
              (USB OTG FS, HSI48, SDMMC1; USART1, I2C1 and memories during rest)
              and waits for the camera frame in WFI instead of polling.

Usage:
    python analysis/power.py
"""

from __future__ import annotations

import csv

import numpy as np
from matplotlib.patches import Patch

from style import DATA, GRID, INK, INK2, SERIES, STAGE, WIDTH, plt, save

VOLT = 3.3
EDGE = 0.5                      # s excluded at each phase edge
WORK = ("cycle", "inference", "preprocess", "capture")
NAME = {"rest": "Rest (WFI, camera on)", "cycle": "Full cycle", "inference": "Inference only",
        "preprocess": "Preprocessing only", "capture": "Capture only"}
SHORT = {"rest": "Rest", "cycle": "Full cycle", "inference": "Inference\nonly",
         "preprocess": "Preprocessing\nonly", "capture": "Capture\nonly"}
#: Phase offsets (s) from the start of the full cycle, A/B recording.
AB_PHASES = (("rest", -5.0, 0.0), ("cycle", 0.0, 10.08), ("rest", 10.08, 12.1),
             ("inference", 12.1, 17.17), ("rest", 17.17, 19.17), ("preprocess", 19.17, 24.21),
             ("rest", 24.21, 26.22), ("capture", 26.22, 31.24))
#: Stage durations of the power-measurement firmware (9 sensor periods), from its log, ms.
POWER_FW = {"preprocess": 40.586, "inference": 126.933, "cycle": 209.73}
BAND = "#f1f1f1"                # background of work phases


def load(name: str) -> np.ndarray:
    """10 ms means (mA); index k covers [k/100, (k+1)/100) s."""
    return np.loadtxt(DATA / "power" / f"{name}_10ms.csv", delimiter=",", skiprows=1)[:, 1]


def mean(m10: np.ndarray, t0: float, t1: float) -> float:
    return float(m10[int(round((t0 + EDGE) * 100)): int(round((t1 - EDGE) * 100))].mean())


def stage_durations() -> dict[str, float]:
    rows = list(csv.DictReader(open(DATA / "bench" / "o0.csv", encoding="utf-8")))
    return {c: np.mean([int(r[f"{c}_us"]) for r in rows if r[f"{c}_us"]]) / 1000
            for c in ("capture", "flip", "preprocess", "inference", "cycle")}


def cycle_energy(cur: dict[str, float]) -> tuple[dict[str, float], float, float]:
    """Energy (mJ) of one reference processing cycle (8 sensor periods, 186.6 ms)."""
    t = stage_durations()
    parts = {"capture": VOLT * t["capture"] * cur["capture"] / 1000,
             "preprocess": VOLT * (t["flip"] + t["preprocess"]) * cur["preprocess"] / 1000,
             "inference": VOLT * t["inference"] * cur["inference"] / 1000}
    total = sum(parts.values())
    return parts, total, t["cycle"]


# ── Reference recording ───────────────────────────────────────────────────────

def segment(m10: np.ndarray) -> list[tuple[str, float, float]]:
    active = m10 > 200
    runs, s = [], 0
    for k in range(1, len(active) + 1):
        if k == len(active) or active[k] != active[s]:
            runs.append((bool(active[s]), s / 100, k / 100))
            s = k
    phases, pos = [], None
    for work, t0, t1 in runs:
        if t0 == 0 or t1 - t0 < 1.5:          # before power-up, glitches
            continue
        if work and t1 - t0 > 8:              # the full cycle opens each sequence
            pos = 0
        if work:
            if pos is None:                   # start-up
                continue
            phases.append((WORK[pos], t0, t1))
            pos += 1
        elif pos is not None:
            phases.append(("rest", t0, t1))
    return phases


def reference() -> dict[str, float]:
    m10 = load("reference")
    phases = segment(m10)
    per = {k: [] for k in ("rest",) + WORK}
    for name, t0, t1 in phases:
        per[name].append(mean(m10, t0, t1))
    cur = {k: float(np.mean(v)) for k, v in per.items()}
    print(f"Reference recording: {len(m10) / 100:.1f} s, {len(per['capture'])} complete sequences")
    print(f"{'phase':<24}{'mA':>8}{'range mA':>16}{'W':>8}")
    for k in ("rest",) + WORK:
        v = np.array(per[k])
        print(f"{NAME[k]:<24}{v.mean():8.1f}{v.min():9.1f}-{v.max():6.1f}{VOLT * v.mean() / 1000:8.3f}")
    parts, total, t_cycle = cycle_energy(cur)
    print(f"\nEnergy of one processing cycle ({t_cycle:.2f} ms)")
    for k, e in parts.items():
        print(f"  {k:<12}{e:6.1f} mJ ({100 * e / total:4.1f}%)")
    rest = VOLT * cur["rest"] / 1000 * t_cycle
    print(f"  total {total:.1f} mJ, mean power {total / t_cycle:.3f} W; "
          f"rest floor {rest:.1f} mJ ({100 * rest / total:.1f}%)")
    pred = ((POWER_FW["cycle"] - POWER_FW["preprocess"] - POWER_FW["inference"]) * cur["capture"]
            + POWER_FW["preprocess"] * cur["preprocess"]
            + POWER_FW["inference"] * cur["inference"]) / POWER_FW["cycle"]
    print(f"  check: full-cycle current predicted from the isolated stages {pred:.1f} mA, "
          f"measured {cur['cycle']:.1f} mA")
    reference_figure(m10, phases, cur)
    return cur


def phase_strip(strip, ax, spans, x0_of) -> None:
    for name, a, b in spans:
        x0, x1 = x0_of(a), x0_of(b)
        work = name != "rest"
        strip.add_patch(plt.Rectangle((x0, 0), x1 - x0, 1, facecolor=BAND if work else "white",
                                      edgecolor=GRID, lw=0.8))
        if work or x1 - x0 > 3:
            strip.text((x0 + x1) / 2, 0.5, SHORT[name], ha="center", va="center", fontsize=7,
                       linespacing=0.95, color=INK)
        if work:
            ax.axvspan(x0, x1, color=BAND, lw=0, zorder=0)
    strip.set_ylim(0, 1)
    strip.axis("off")


def reference_figure(m10: np.ndarray, phases: list, cur: dict[str, float]) -> None:
    starts = [n for n, p in enumerate(phases) if p[0] == "cycle"]
    n0 = starts[4]                                   # fifth sequence
    t0 = phases[n0 - 1][1] - 0.4
    t1 = phases[n0 + 6][2] + 0.4
    y = m10[int(round(t0 * 100)): int(round(t1 * 100))]
    x = np.arange(len(y)) / 100

    fig = plt.figure(figsize=(WIDTH, 5.6))
    gs = fig.add_gridspec(4, 1, height_ratios=[0.2, 1.15, 0.5, 1], hspace=0.06)
    strip = fig.add_subplot(gs[0])
    ax1 = fig.add_subplot(gs[1], sharex=strip)
    gap = fig.add_subplot(gs[2])
    gap.axis("off")
    ax2 = fig.add_subplot(gs[3])

    spans = phases[n0 - 1: n0 + 7]
    phase_strip(strip, ax1, spans, lambda a: a - t0)
    for name, a, b in spans:
        if name != "rest" or b - a > 3:
            ax1.text((a + b) / 2 - t0, cur[name] - (48 if name != "rest" else 16),
                     f"{cur[name]:.0f} mA", ha="center", va="top", fontsize=8, color=INK)
    ax1.plot(x, y, color=INK, lw=0.6, zorder=2)
    ax1.set_xlim(0, x[-1])
    ax1.set_ylim(100, 310)
    ax1.set_xlabel("Time (s), 10 ms means")
    ax1.set_ylabel("Current (mA)")
    ax1.yaxis.grid(True)
    ax1.set_title("(a) One measurement sequence", loc="left", pad=30)

    # (b) two processing cycles inside the full-cycle phase, 0.5 ms means
    z = np.loadtxt(DATA / "power" / "reference_cycle_0p5ms.csv", delimiter=",", skiprows=1)[:, 1]
    z = z[4000:6000]                                 # 2 s to 3 s into the phase
    low = z < 250
    k, first = 0, None
    while k < len(low):                              # first preprocessing plateau (> 30 ms)
        if low[k]:
            j = k
            while j < len(low) and (low[j] or (j + 4 < len(low) and low[j:j + 5].any())):
                j += 1
            if (j - k) * 0.5 > 30:
                first = k
                break
            k = j
        k += 1
    t_cap = POWER_FW["cycle"] - POWER_FW["preprocess"] - POWER_FW["inference"]
    j0 = int((first * 0.5 - t_cap - 15) / 0.5)
    zz = z[j0: j0 + int((2 * POWER_FW["cycle"] + 30) / 0.5)]
    xx = np.arange(len(zz)) * 0.5
    for c in range(2):
        b0 = 15.0 + c * POWER_FW["cycle"]
        for name, d in (("capture", t_cap), ("preprocess", POWER_FW["preprocess"]),
                        ("inference", POWER_FW["inference"])):
            ax2.axvspan(b0, b0 + d, facecolor=STAGE[name], alpha=0.16, lw=0, zorder=0)
            b0 += d
    ax2.plot(xx, zz, color=INK, lw=0.6, zorder=2)
    ax2.set_xlim(0, xx[-1])
    ax2.set_ylim(220, 310)
    ax2.set_xlabel("Time (ms), 0.5 ms means")
    ax2.set_ylabel("Current (mA)")
    ax2.yaxis.grid(True)
    ax2.set_title("(b) Two processing cycles inside the full-cycle phase", loc="left", pad=24)
    ax2.legend(handles=[Patch(facecolor=STAGE[k], alpha=0.35, label=l) for k, l in
                        (("capture", "Capture"), ("preprocess", "Flip and preprocessing"),
                         ("inference", "Inference"))],
               loc="lower left", bbox_to_anchor=(0, 1.0), ncol=3, handlelength=1.2,
               borderaxespad=0.2)
    save(fig, "power-reference")


# ── A/B recording ─────────────────────────────────────────────────────────────

def sequence_starts(m10: np.ndarray) -> list[float]:
    """Start (s) of the full cycle of every complete sequence."""
    m100 = m10[: len(m10) // 10 * 10].reshape(-1, 10).mean(1)
    active = m100 > 180          # in B, the capture wait sits at the rest level
    starts, s = [], 0
    for k in range(1, len(active) + 1):
        if k == len(active) or active[k] != active[s]:
            if active[s] and (k - s) / 10 > 8:
                a0 = s * 10 - 20                     # refine on the 10 ms grid
                fine = m10[a0: a0 + 40]
                starts.append(s / 10 - 0.2 + np.argmax(fine > 200) / 100)
            s = k
    return [t for t in starts if t - 5.5 > 0 and t + 31.8 < len(m10) / 100]


def ab(ref_cur: dict[str, float]) -> None:
    m10 = load("ab")
    starts = sequence_starts(m10)
    seqs = []
    for t in starts:
        r = {}
        for name, a, b in AB_PHASES:
            r.setdefault(name, []).append(mean(m10, t + a, t + b))
        seqs.append({k: float(np.mean(v)) for k, v in r.items()})
    cfg = ["A" if s["capture"] - s["rest"] > 30 else "B" for s in seqs]
    assert cfg == ["AB"[n % 2] for n in range(len(seqs))], cfg
    res = {c: {k: float(np.mean([s[k] for s, q in zip(seqs, cfg) if q == c]))
               for k in ("rest",) + WORK} for c in "AB"}
    print(f"\nA/B recording: {len(m10) / 100:.1f} s, {cfg.count('A')} A and {cfg.count('B')} B sequences")
    print(f"{'phase':<24}{'A mA':>8}{'B mA':>8}{'B-A':>8}{'%':>8}")
    for k in ("rest",) + WORK:
        a, b = res["A"][k], res["B"][k]
        print(f"{NAME[k]:<24}{a:8.1f}{b:8.1f}{b - a:8.1f}{100 * (b / a - 1):8.1f}")
    en = {c: cycle_energy(res[c])[1] for c in "AB"}
    for c in "AB":
        parts, total, t_cycle = cycle_energy(res[c])
        print(f"  {c}: energy per reference cycle {total:.1f} mJ ({total / t_cycle:.3f} W): "
              + ", ".join(f"{k} {v:.1f}" for k, v in parts.items()))
    print(f"  reduction {en['A'] - en['B']:.1f} mJ ({100 * (1 - en['B'] / en['A']):.1f}%)")
    print(f"  (the reference recording gave {cycle_energy(ref_cur)[1]:.1f} mJ for A)")
    ab_figure(m10, starts, cfg, res)


def ab_figure(m10: np.ndarray, starts: list[float], cfg: list[str], res: dict) -> None:
    """Mean trace of each version, 210 ms moving average (one full cycle)."""
    j = 21
    ta, tb = -4.75, 31.0
    n = int(round((tb - ta) * 100)) + j - 1
    cur = {"A": [], "B": []}
    for t, c in zip(starts, cfg):
        a = int(round((t + ta) * 100)) - j // 2
        cur[c].append(np.convolve(m10[a: a + n], np.ones(j) / j, mode="valid"))
    x = np.arange(n - j + 1) / 100

    fig = plt.figure(figsize=(WIDTH, 3.4))
    gs = fig.add_gridspec(2, 1, height_ratios=[0.17, 1], hspace=0.04)
    strip = fig.add_subplot(gs[0])
    ax = fig.add_subplot(gs[1], sharex=strip)
    spans = [(nm, max(a, ta), min(b, tb)) for nm, a, b in AB_PHASES]
    phase_strip(strip, ax, spans, lambda a: a - ta)
    for c, color, label in (("A", SERIES[0], "Reference"),
                            ("B", SERIES[1], "Clock gating and WFI capture wait")):
        ax.plot(x, np.mean(cur[c], 0), color=color, lw=1.4, zorder=2 if c == "A" else 3,
                label=f"{label} (mean of {len(cur[c])} sequences)")
    for name, a, b in (spans[0],) + tuple(spans[1::2]):
        xm = (a + b) / 2 - ta
        ax.text(xm, res["A"][name] + 7, f"{res['A'][name]:.1f}", ha="center", va="bottom",
                fontsize=7.5, color=INK)
        ax.text(xm, res["B"][name] - 7, f"{res['B'][name]:.1f}", ha="center", va="top",
                fontsize=7.5, color=INK)
    ax.set_xlim(0, x[-1])
    ax.set_ylim(100, 310)
    ax.set_xlabel("Time within the 36 s measurement sequence (s)")
    ax.set_ylabel("Current (mA)")
    ax.yaxis.grid(True)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.2), ncol=2)
    save(fig, "power-ab")


def main() -> int:
    cur = reference()
    ab(cur)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
