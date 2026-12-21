"""Classification results and their figures, from the CSV/JSON files in data/evaluation/.

  desktop_metrics.json    float32 vs int8 on the 675 test images (training/evaluate.py)
  captures_printed.csv    300 frames of six printed faces, 4 distances x 2 light levels
  captures_people.csv     120 frames of three volunteers (training/eval_captures.py)
  domain_gap.json         the six-stage decomposition (training/domain_gap.py)

Margin to the decision threshold is |P - 0.5|, using the median probability of
the frames of each (sheet, distance, light) cell.

Usage:
    python analysis/classification.py
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict

import numpy as np
from scipy.stats import wilcoxon

from style import DATA, GRID, INK, INK2, RESOLUTION, SERIES, WIDTH, plt, save

EVAL = DATA / "evaluation"
SEEDS = (42, 7, 123)
DISTANCES = (20.5, 25.5, 28.0, 31.0)


def read_csv(name: str) -> list[dict]:
    with open(EVAL / name, encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


# ── Quantization ──────────────────────────────────────────────────────────────

def quantization() -> None:
    m = json.loads((EVAL / "desktop_metrics.json").read_text())
    print("Float32 vs int8 on the 675 test images")
    print(f"{'model':<16}{'float32':>9}{'int8':>9}{'delta pt':>10}{'AUC f32':>9}{'AUC int8':>9}{'ECE int8':>9}{'McNemar p':>11}")
    for name, r in m.items():
        f, i = r["float32"], r["int8"]
        print(f"{name:<16}{f['accuracy'] * 100:9.2f}{i['accuracy'] * 100:9.2f}"
              f"{(i['accuracy'] - f['accuracy']) * 100:+10.2f}{f['auc']:9.3f}{i['auc']:9.3f}"
              f"{i['ece']:9.3f}{r['mcnemar']['p']:11.3f}")

    groups = [(96, ["96 baseline"] + [f"96 seed {s}" for s in SEEDS])] + \
             [(size, [f"{size} seed {s}" for s in SEEDS]) for size in (128, 160)]
    fig, ax = plt.subplots(figsize=(WIDTH, 2.7))
    x, ticks, labels = 0, [], []
    for size, names in groups:
        for n in names:
            r = m[n]
            d = (r["int8"]["accuracy"] - r["float32"]["accuracy"]) * 100
            sig = r["mcnemar"]["p"] < 0.05
            ax.vlines(x, 0, d, color=RESOLUTION[size], lw=2.5)
            ax.plot(x, d, "o", ms=7, color=RESOLUTION[size] if sig else "white",
                    mec=RESOLUTION[size], mew=1.8)
            ticks.append(x)
            labels.append("first" if "baseline" in n else f"s{n.split()[-1]}")
            x += 1
        ax.text(x - len(names) / 2 - 0.5, 1.15, f"{size}x{size}", ha="center", fontsize=9,
                fontweight="bold", color=INK)
        x += 0.8
    ax.axhline(0, color=INK, lw=0.8)
    ax.set_xticks(ticks, labels)
    ax.set_ylim(-3.8, 1.4)
    ax.set_ylabel("int8 minus float32 accuracy (pt)")
    ax.yaxis.grid(True)
    ax.set_axisbelow(True)
    ax.plot([], [], "o", color=INK2, label="Significant (McNemar p < 0.05)")
    ax.plot([], [], "o", color="white", mec=INK2, mew=1.8, label="Not significant")
    ax.legend(loc="lower right")
    ax.set_title("Accuracy change from post-training int8 quantization", loc="left", pad=16)
    save(fig, "quantization-effect")


# ── Printed sheets: resolution versus distance ────────────────────────────────

def cell_medians(rows: list[dict], column: str) -> dict[tuple, float]:
    cells = defaultdict(list)
    for r in rows:
        cells[(float(r["distance_cm"]), r["light"], r["sheet_id"])].append(float(r[column]))
    return {k: float(np.median(v)) for k, v in cells.items()}


def resolution_study() -> None:
    rows = read_csv("captures_printed.csv")
    label = {r["sheet_id"]: int(r["label"]) for r in rows}

    def accuracy(column: str, d: float) -> float:
        sel = [r for r in rows if float(r["distance_cm"]) == d]
        return 100 * np.mean([(float(r[column]) >= 0.5) == (int(r["label"]) == 1) for r in sel])

    margins = {}  # size -> {(d, light, sheet): mean margin over seeds}
    stats = {}
    for size in (96, 128, 160):
        per_seed = [cell_medians(rows, f"p_{size}_s{s}") for s in SEEDS]
        margins[size] = {k: float(np.mean([abs(m[k] - 0.5) for m in per_seed])) for k in per_seed[0]}
        stats[size] = {
            "acc": [[accuracy(f"p_{size}_s{s}", d) for s in SEEDS] for d in DISTANCES],
            "margin": [[np.mean([abs(v - 0.5) for k, v in m.items() if k[0] == d]) for m in per_seed]
                       for d in DISTANCES],
        }

    print("\nPrinted sheets: per-frame accuracy, mean of three seeds [min, max]")
    for i, d in enumerate(DISTANCES):
        print(f"  {d:4.1f} cm  " + "  ".join(
            f"{size}: {np.mean(stats[size]['acc'][i]):5.1f}% [{min(stats[size]['acc'][i]):5.1f}, "
            f"{max(stats[size]['acc'][i]):5.1f}]" for size in (96, 128, 160)))
    print("Margin |P - 0.5| versus 96x96, Wilcoxon signed-rank, pairs = (sheet, light, distance)")
    for size in (128, 160):
        for scope in ("all", 31.0):
            ks = [k for k in margins[96] if scope == "all" or k[0] == scope]
            a = np.array([margins[96][k] for k in ks])
            b = np.array([margins[size][k] for k in ks])
            print(f"  {size} vs 96, {str(scope) + (' cm' if scope != 'all' else ' distances'):>13}: "
                  f"n={len(ks):2d}  {a.mean():.3f} -> {b.mean():.3f}  p={wilcoxon(a, b).pvalue:.4f}")

    fig, axes = plt.subplots(1, 2, figsize=(WIDTH, 3.0))
    offsets = {96: -0.35, 128: 0.0, 160: 0.35}
    for ax, key, title, ylabel in ((axes[0], "acc", "(a) Accuracy per frame", "Accuracy (%)"),
                                   (axes[1], "margin", "(b) Margin to the 0.5 threshold",
                                    "Mean |P - 0.5|")):
        for size in (96, 128, 160):
            vals = np.array(stats[size][key])
            x = np.array(DISTANCES) + offsets[size]
            mean = vals.mean(1)
            ax.vlines(x, vals.min(1), vals.max(1), color=RESOLUTION[size], lw=1.6)
            ax.plot(x, mean, "-o", color=RESOLUTION[size], lw=1.8, ms=6, mec="white", mew=1.2,
                    label=f"{size}x{size}")
        ax.set_xticks(DISTANCES, [f"{d:g} cm" for d in DISTANCES])
        ax.set_xlabel("Distance from the camera")
        ax.set_ylabel(ylabel)
        ax.set_title(title, loc="left")
        ax.yaxis.grid(True)
        ax.set_axisbelow(True)
    axes[0].set_ylim(40, 103)
    axes[1].set_ylim(0, 0.5)
    axes[0].legend(loc="lower left", title="Mean of 3 seeds, bars = min-max", title_fontsize=7.5)
    fig.tight_layout()
    save(fig, "resolution-vs-distance")


# ── Six-stage decomposition ───────────────────────────────────────────────────

def domain_gap() -> None:
    g = json.loads((EVAL / "domain_gap.json").read_text())
    short = {1: "float32", 2: "int8", 3: "int8 +\ndevice path", 4: "Printed\n20.5 cm",
             5: "Printed\n31.0 cm", 6: "People"}
    fig, axes = plt.subplots(1, 2, figsize=(WIDTH, 3.1), sharey=True,
                             gridspec_kw={"wspace": 0.08})
    for ax, stages, title in ((axes[0], (1, 2, 3), "Dataset test images (n = 675)"),
                              (axes[1], (4, 5, 6), "Frames captured by the device")):
        x = np.arange(len(stages))
        for size, dx in ((96, -0.06), (160, 0.06)):
            st = [s for s in g[f"{size}x{size}"]["stages"] if s["stage"] in stages]
            acc = np.array([s["accuracy"] for s in st]) * 100
            lo = np.clip(acc - np.array([s["ci95"][0] for s in st]) * 100, 0, None)
            hi = np.clip(np.array([s["ci95"][1] for s in st]) * 100 - acc, 0, None)
            ax.errorbar(x + dx, acc, yerr=[lo, hi], color=RESOLUTION[size], lw=1.8, marker="o",
                        ms=6.5, mfc=RESOLUTION[size], mec="white", capsize=3, elinewidth=1,
                        label=f"{size}x{size}" + (" (flashed)" if size == 160 else " (first model)"))
            for stage, xi, a in zip(stages, x + dx, acc):
                if size == 160:
                    pos = dict(xytext=(7, 6), ha="left", va="bottom")
                elif stage == 6:  # the line arrives from the lower left
                    pos = dict(xytext=(9, 0), ha="left", va="center")
                else:
                    pos = dict(xytext=(-7, -6), ha="right", va="top")
                ax.annotate(f"{a:.1f}", (xi, a), textcoords="offset points", fontsize=7.5,
                            color=INK, **pos)
        ax.set_xticks(x, [short[s] for s in stages])
        ax.set_xlim(-0.5, len(stages) - 0.5)
        ax.set_title(title, loc="left", fontsize=9)
        ax.yaxis.grid(True)
        ax.set_axisbelow(True)
    axes[0].set_ylim(40, 106)
    axes[0].set_ylabel("Accuracy (%), 95% Wilson interval")
    handles, labels = axes[1].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, -0.02), ncol=2)
    save(fig, "domain-gap")
    for size in (96, 160):
        print(f"\nSix stages, {size}x{size}: " + ", ".join(
            f"{s['stage']}: {s['accuracy'] * 100:.2f}%" for s in g[f"{size}x{size}"]["stages"]))


# ── People ────────────────────────────────────────────────────────────────────

def people() -> None:
    rows = read_csv("captures_people.csv")
    cells = defaultdict(list)
    for r in rows:
        cells[(r["subject"], float(r["distance_cm"]), int(r["label"]))].append(float(r["p_device_160_s42"]))
    med = {k: float(np.median(v)) for k, v in cells.items()}
    subjects = sorted({k[0] for k in med})
    dists = sorted({k[1] for k in med})
    diffs = [med[(s, d, 1)] - med[(s, d, 0)] for s in subjects for d in dists]
    w = wilcoxon(diffs)
    print(f"\nPeople, device output (160x160): {sum(x > 0 for x in diffs)}/{len(diffs)} pairs higher "
          f"without glasses, mean difference {np.mean(diffs):.2f}, Wilcoxon p={w.pvalue:.4f}")
    for s in subjects:
        sel = [r for r in rows if r["subject"] == s]
        ok = sum((float(r["p_device_160_s42"]) >= 0.5) == (int(r["label"]) == 1) for r in sel)
        print(f"  {s}: {ok}/{len(sel)} frames correct")

    fig, axes = plt.subplots(1, len(subjects), figsize=(WIDTH, 2.7), sharey=True)
    for ax, s in zip(axes, subjects):
        for d in dists:
            ax.plot([d, d], [med[(s, d, 0)], med[(s, d, 1)]], color=GRID, lw=2, zorder=1)
        ax.plot(dists, [med[(s, d, 0)] for d in dists], "o", color=SERIES[0], ms=7, zorder=2,
                label="Wearing glasses")
        ax.plot(dists, [med[(s, d, 1)] for d in dists], "s", color=SERIES[1], ms=7, zorder=2,
                label="Without glasses")
        ax.axhline(0.5, color=INK, lw=0.8, ls=(0, (4, 3)))
        ax.set_title(f"Person {s[1:]}", loc="left", fontsize=9)
        ax.set_xticks(dists, [f"{d:g}" for d in dists])
        ax.set_xlabel("Distance (cm)")
        ax.set_xlim(20, 44)
    axes[0].set_ylim(-0.03, 1.03)
    axes[0].set_ylabel("P(no glasses), device output")
    axes[-1].text(43.5, 0.52, "threshold", ha="right", va="bottom", fontsize=7.5, color=INK2)
    axes[0].legend(loc="upper center", bbox_to_anchor=(1.6, -0.28), ncol=2)
    save(fig, "people")


def main() -> int:
    quantization()
    resolution_study()
    domain_gap()
    people()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
