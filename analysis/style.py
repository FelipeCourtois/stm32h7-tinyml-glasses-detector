"""Shared matplotlib style and output helper for the figures in docs/figures/."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
FIGURES = ROOT / "docs" / "figures"

SURFACE, INK, INK2, GRID = "#ffffff", "#191919", "#666666", "#e3e3e3"
#: Categorical slots, in fixed order.
SERIES = ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17")
#: Ordinal blue ramp for input resolution (light -> dark = small -> large).
RESOLUTION = {96: "#84b9f3", 128: "#257de0", 160: "#0f4a96"}
#: Pipeline stages, same colours in every figure.
STAGE = {"capture": SERIES[0], "flip": SERIES[1], "preprocess": SERIES[2], "inference": SERIES[3]}
STAGE_LABEL = {"capture": "Capture (incl. wait for frame)", "flip": "Vertical flip",
               "preprocess": "Preprocessing", "inference": "Inference"}
WIDTH = 7.5  # inches

plt.rcParams.update({
    "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
    "font.family": ["DejaVu Sans"], "font.size": 9,
    "text.color": INK, "axes.labelcolor": INK2, "axes.edgecolor": GRID,
    "axes.labelsize": 9, "axes.titlesize": 10, "axes.titleweight": "bold",
    "xtick.color": INK2, "ytick.color": INK2, "xtick.labelsize": 8.5, "ytick.labelsize": 8.5,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": False, "grid.color": GRID, "grid.linewidth": 0.7,
    "legend.frameon": False, "legend.fontsize": 8.5,
    "svg.fonttype": "path",
})


def save(fig, name: str) -> None:
    FIGURES.mkdir(parents=True, exist_ok=True)
    path = FIGURES / f"{name}.svg"
    fig.savefig(path, bbox_inches="tight", pad_inches=0.08)
    plt.close(fig)
    print(f"  figure: {path.relative_to(ROOT)}")
