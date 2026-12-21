"""Latency, memory and cache results of the firmware, and their figures.

Reads the bench recordings in data/bench/ (one per firmware variant, 100 cycles
after 3 discarded, timed with the DWT cycle counter at 480 MHz) and the memory
footprint in data/memory/firmware_memory.csv.

Usage:
    python analysis/firmware.py
"""

from __future__ import annotations

import csv
import re

import numpy as np
from matplotlib.patches import Patch

from style import DATA, GRID, INK, INK2, RESOLUTION, SERIES, STAGE, STAGE_LABEL, WIDTH, plt, save

CLOCK_HZ = 480e6
MACS = {96: 10_825_154, 128: 19_175_426, 160: 29_911_490, 192: 43_033_346}
ACTIVATIONS = {96: 129_536, 128: 229_888, 160: 358_912, 192: 516_608}
WEIGHTS = 492_460
D1_BYTES = 524_288
ACT_LIMIT = 380_000
STAGES = ("capture", "flip", "preprocess", "inference")

#: 96x96 first model: summary of the bench run of the earlier firmware (per-cycle
#: data was not kept). Milliseconds.
BENCH_96 = {"capture": 30.3, "flip": 1.08, "preprocess": 14.0, "inference": 47.9, "cycle": 93.3}


def bench(name: str) -> dict:
    """Mean of each stage (ms), min/max of inference, and the sensor period."""
    rows = list(csv.DictReader(open(DATA / "bench" / f"{name}.csv", encoding="utf-8")))
    col = lambda c: np.array([int(r[f"{c}_us"]) for r in rows if r[f"{c}_us"]]) / 1000  # noqa: E731
    out = {s: col(s).mean() for s in STAGES + ("cycle",)}
    inf = col("inference")
    out["inference_spread_us"] = (inf.max() - inf.min()) * 1000
    txt = (DATA / "bench" / f"{name}.txt").read_text(encoding="utf-8", errors="replace")
    out["period"] = int(re.search(r"period\s+(\d+)", txt).group(1)) / 1000
    out["periods"] = round(out["cycle"] / out["period"])
    out["fps"] = 1000 / out["cycle"]
    return out


def memory() -> dict[str, dict[str, int]]:
    with open(DATA / "memory" / "firmware_memory.csv", encoding="utf-8") as fh:
        return {r["build"]: {k: int(v) for k, v in r.items() if k != "build"}
                for r in csv.DictReader(fh)}


def macs_per_cycle(inference_ms: float, size: int = 160) -> float:
    return MACS[size] / (inference_ms / 1000) / CLOCK_HZ


# ── Figures ───────────────────────────────────────────────────────────────────

def cycle_bars(rows: list[tuple[str, dict]], period: float, name: str, title: str) -> None:
    fig, ax = plt.subplots(figsize=(WIDTH, 0.62 * len(rows) + 1.25))
    xmax = max(r["cycle"] for _, r in rows)
    for y, (label, r) in enumerate(reversed(rows)):
        left = 0.0
        for s in STAGES:
            w = r[s]
            ax.barh(y, w, left=left, height=0.56, color=STAGE[s], edgecolor="white", lw=1.5)
            if w > 0.055 * xmax:
                ax.text(left + w / 2, y, f"{w:.1f}", ha="center", va="center", fontsize=8,
                        color="white" if s in ("capture",) else INK)
            left += w
        ax.text(left + xmax * 0.012, y, f"{r['cycle']:.1f} ms  ({1000 / r['cycle']:.2f} fps)",
                va="center", fontsize=8.5, color=INK)
    for k in range(1, int(xmax / period) + 2):
        ax.axvline(k * period, color=INK2, lw=0.6, ls=(0, (1, 2.5)), zorder=0)
    ax.set_yticks(range(len(rows)), [l for l, _ in reversed(rows)])
    ax.tick_params(axis="y", length=0)
    ax.spines["left"].set_visible(False)
    ax.set_xlim(0, xmax * 1.22)
    ax.set_xlabel(f"Time (ms). Dotted lines: multiples of the sensor frame period T = {period:.2f} ms")
    ax.set_title(title, loc="left")
    ax.legend(handles=[Patch(color=STAGE[s], label=STAGE_LABEL[s]) for s in STAGES],
              loc="upper center", bbox_to_anchor=(0.45, -0.32 if len(rows) < 3 else -0.18),
              ncol=4, handlelength=1.2)
    save(fig, name)


def d1_bars(builds: list[tuple[str, str]], mem: dict, name: str) -> None:
    fig, ax = plt.subplots(figsize=(WIDTH, 0.55 * len(builds) + 1.3))
    parts = (("Network activations", "sym_activations", SERIES[0]),
             ("Network input buffer", "sym_in_data", SERIES[1]),
             ("Other firmware data", None, "#b9b9b9"))
    for y, (label, b) in enumerate(reversed(builds)):
        m = mem[b]
        left = 0.0
        for pname, key, color in parts:
            v = m[key] if key else m["ram_d1"] - m["sym_activations"] - m["sym_in_data"]
            w = 100 * v / D1_BYTES
            if w > 0:
                ax.barh(y, w, left=left, height=0.56, color=color, edgecolor="white", lw=1.5)
                if key:
                    lim = 100 * ACT_LIMIT / D1_BYTES
                    # keep the label clear of the budget line when the segment crosses it
                    crosses = key == "sym_in_data" and left < lim < left + w
                    cx = (lim + left + w) / 2 if crosses else left + w / 2
                    ax.text(cx, y, f"{v / 1024:.1f} kB", ha="center", va="center",
                            fontsize=8, color="white" if key == "sym_activations" else INK)
            left += w
        ax.barh(y, 100 - left, left=left, height=0.56, color="white", edgecolor=GRID, lw=0.8)
        ax.text(101.2, y, f"{100 * m['ram_d1'] / D1_BYTES:.2f}%", va="center", fontsize=8.5,
                fontweight="bold")
    lim = 100 * ACT_LIMIT / D1_BYTES
    ax.axvline(lim, color=INK, lw=0.9, ls=(0, (4, 3)))
    ax.text(lim + 0.8, len(builds) - 0.42, "Activation budget (380,000 B)", ha="left",
            va="center", fontsize=7.5, color=INK2)
    ax.set_yticks(range(len(builds)), [l for l, _ in reversed(builds)])
    ax.tick_params(axis="y", length=0)
    ax.spines["left"].set_visible(False)
    ax.set_xlim(0, 108)
    ax.set_ylim(-0.5, len(builds) - 0.2)
    ax.xaxis.set_major_formatter(lambda v, _: f"{v:.0f}%")
    ax.set_xlabel("Occupancy of RAM D1 (512 kB, AXI SRAM)")
    ax.legend(handles=[Patch(color=c, label=n) for n, _, c in parts]
              + [Patch(facecolor="white", edgecolor=GRID, label="Free")],
              loc="upper center", bbox_to_anchor=(0.45, -0.22), ncol=4, handlelength=1.2)
    save(fig, name)


def caches_figure(base: dict, configs: list[tuple[str, dict]]) -> None:
    stages = ("flip", "preprocess", "inference")
    fig, ax = plt.subplots(figsize=(WIDTH, 2.9))
    x = np.arange(len(stages))
    w = 0.26
    for k, (label, r) in enumerate(configs):
        ratios = [r[s] / base[s] for s in stages]
        bars = ax.bar(x + (k - 1) * w, ratios, w * 0.92, color=SERIES[k], label=label)
        for b, v in zip(bars, ratios):
            ax.text(b.get_x() + b.get_width() / 2, v + 0.08, f"{v:.1f}x", ha="center",
                    fontsize=7.5)
    ax.axhline(1, color=INK, lw=0.8, ls=(0, (4, 3)))
    ax.set_xticks(x, [STAGE_LABEL[s] for s in stages])
    ax.set_ylabel("Time relative to both caches on")
    ax.yaxis.grid(True)
    ax.set_axisbelow(True)
    ax.set_ylim(0, 5.4)
    ax.set_title("Slowdown of each stage with the Cortex-M7 caches disabled", loc="left")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=3, title="Caches on",
              title_fontsize=8.5)
    save(fig, "caches")


def resolution_figure() -> None:
    sizes = sorted(ACTIVATIONS)
    fig, (a, b) = plt.subplots(1, 2, figsize=(WIDTH, 2.8))
    a.plot(sizes, [ACTIVATIONS[s] / 1024 for s in sizes], color=SERIES[0], lw=2, marker="o", ms=6)
    for s in sizes:
        a.annotate(f"{ACTIVATIONS[s] / 1024:.0f} kB", (s, ACTIVATIONS[s] / 1024),
                   textcoords="offset points", xytext=(8, -10), ha="left", va="top", fontsize=7.5)
    a.axhline(D1_BYTES / 1024, color=INK, lw=0.9)
    a.text(96, D1_BYTES / 1024 + 10, "RAM D1 capacity (512 kB)", fontsize=7.5, color=INK2)
    a.axhline(ACT_LIMIT / 1024, color=INK, lw=0.9, ls=(0, (4, 3)))
    a.text(96, ACT_LIMIT / 1024 + 10, "Activation budget", fontsize=7.5, color=INK2)
    a.set_ylim(0, 600)
    a.set_ylabel("Activation buffer (kB)")
    a.set_title("(a) Peak activation memory", loc="left")
    b.plot(sizes, [MACS[s] / 1e6 for s in sizes], color=SERIES[1], lw=2, marker="o", ms=6)
    for s in sizes:
        b.annotate(f"{MACS[s] / 1e6:.1f} M", (s, MACS[s] / 1e6), textcoords="offset points",
                   xytext=(8, -10), ha="left", va="top", fontsize=7.5)
    b.set_ylim(0, 50)
    b.set_ylabel("MACs per inference (millions)")
    b.set_title("(b) Compute per inference", loc="left")
    for ax in (a, b):
        ax.set_xticks(sizes, [f"{s}x{s}" for s in sizes])
        ax.set_xlim(88, 210)
        ax.set_xlabel("Input resolution")
        ax.yaxis.grid(True)
        ax.set_axisbelow(True)
    fig.tight_layout()
    save(fig, "memory-vs-resolution")


def regions_figure(m: dict) -> None:
    regions = (("Flash (2 MB)", m["flash"], 2 * 1024 * 1024, "Program and network weights"),
               ("RAM D1 (512 kB)", m["ram_d1"], 512 * 1024, "Activations and network input"),
               ("RAM D2 (288 kB)", m["ram_d2"], 288 * 1024, "Camera frame buffer"),
               ("DTCM (128 kB)", m["dtcm"], 128 * 1024, "Stack and heap"),
               ("RAM D3 (64 kB)", m["ram_d3"], 64 * 1024, "Unused"),
               ("ITCM (64 kB)", m["itcm"], 64 * 1024, "Unused"))
    fig, ax = plt.subplots(figsize=(WIDTH, 2.6))
    for y, (name, used, cap, what) in enumerate(reversed(regions)):
        pct = 100 * used / cap
        ax.barh(y, 100, height=0.55, color="white", edgecolor=GRID, lw=0.8)
        ax.barh(y, pct, height=0.55, color=SERIES[0])
        if pct > 60:
            ax.text(pct - 1.5, y, f"{what}  {pct:.1f}%", va="center", ha="right", fontsize=8,
                    color="white")
        else:
            ax.text(pct + 1.5, y, f"{pct:.1f}%  {what}", va="center", fontsize=8)
    ax.set_yticks(range(len(regions)), [r[0] for r in reversed(regions)])
    ax.tick_params(axis="y", length=0)
    ax.spines["left"].set_visible(False)
    ax.set_xlim(0, 100)
    ax.xaxis.set_major_formatter(lambda v, _: f"{v:.0f}%")
    ax.set_xlabel("Occupancy of each memory region, reference firmware (160x160 model)")
    save(fig, "memory-regions")


# ── Report ────────────────────────────────────────────────────────────────────

def main() -> int:
    ref = bench("o0")
    T = ref["period"]
    print(f"sensor frame period T = {T:.3f} ms ({1000 / T:.1f} fps)\n")
    print("Latency per stage, mean of 100 cycles (ms)")
    print(f"{'':12}{'96x96':>9}{'160x160':>10}")
    for s in STAGES + ("cycle",):
        print(f"{s:12}{BENCH_96[s]:9.1f}{ref[s]:10.2f}")
    print(f"inference spread over 100 cycles (160x160): {ref['inference_spread_us']:.0f} us")
    for size, inf in ((96, BENCH_96["inference"]), (160, ref["inference"])):
        print(f"{size}x{size}: {MACS[size] / inf / 1e3:.1f} M MAC/s, "
              f"{macs_per_cycle(inf, size):.3f} MAC/cycle")

    variants = (("Reference (-O0)", "o0", "collect-O0"),
                ("-Os", "os", "collect-Os"),
                ("Input in activations", "o0-input-in-acts-balanced", "collect-O0-input-in-acts"),
                ("Input in activations + time mode", "o0-input-in-acts-time", "collect-O0-input-in-acts-time"),
                ("-Os + input in activations", "os-input-in-acts-balanced", "collect-Os-input-in-acts"),
                ("All three", "os-input-in-acts-time", "collect-Os-input-in-acts-time"))
    mem = memory()
    print(f"\n{'variant':<36}{'D1 %':>7}{'pre ms':>8}{'inf ms':>8}{'cycle':>8}{'T':>4}{'fps':>6}{'MAC/cyc':>8}")
    results = {}
    for label, b, build in variants:
        r = bench(b)
        results[b] = r
        print(f"{label:<36}{100 * mem[build]['ram_d1'] / D1_BYTES:7.2f}{r['preprocess']:8.2f}"
              f"{r['inference']:8.2f}{r['cycle']:8.2f}{r['periods']:4d}{r['fps']:6.2f}"
              f"{macs_per_cycle(r['inference']):8.3f}")

    caches = (("Both", "o0-caches-both"), ("D-cache only", "o0-caches-dcache-only"),
              ("I-cache only", "o0-caches-icache-only"), ("None", "o0-caches-none"))
    print(f"\n{'caches on':<14}{'flip':>7}{'pre':>8}{'inf':>8}{'cycle':>8}{'T':>4}{'fps':>6}{'spread us':>10}")
    cr = {}
    for label, b in caches:
        r = bench(b)
        cr[label] = r
        print(f"{label:<14}{r['flip']:7.1f}{r['preprocess']:8.1f}{r['inference']:8.1f}"
              f"{r['cycle']:8.1f}{r['periods']:4d}{r['fps']:6.2f}{r['inference_spread_us']:10.0f}")

    print("\nfigures")
    cycle_bars([("160x160\n(flashed model)", ref), ("96x96\n(first model)", BENCH_96)], T,
               "latency-cycle", "Processing cycle per stage, -O0 build")
    cycle_bars([("Reference (-O0)", ref), ("-Os", results["os"]),
                ("Input in activations\n+ time mode (-O0)", results["o0-input-in-acts-time"]),
                ("All three", results["os-input-in-acts-time"])], T,
               "optimizations-cycle", "Processing cycle of four firmware variants, 160x160 model")
    d1_bars([("Reference", "collect-O0"), ("Input in activations", "collect-O0-input-in-acts"),
             ("Time mode,\nseparate input", "collect-O0-time"),
             ("Input in activations\n+ time mode", "collect-O0-input-in-acts-time")],
            mem, "optimizations-memory")
    caches_figure(cr["Both"], [(l, cr[l]) for l in ("D-cache only", "I-cache only", "None")])
    resolution_figure()
    regions_figure(mem["reference"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
