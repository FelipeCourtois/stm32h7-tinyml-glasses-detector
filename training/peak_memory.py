"""Estimate the activation memory of an int8 .tflite from tensor lifetimes.

Walks the operators in execution order and, at each step, sums the bytes of
every tensor that must be alive (inputs, outputs and anything read later).
Weights are constant and stay in Flash, so they are excluded. The maximum is a
quick upper bound that scales with r^2 like the real allocation; X-CUBE-AI
needs about 22% less because it fuses operators and shares buffers.

The authoritative number comes from the X-CUBE-AI analysis (reports for each
resolution in docs/xcube-ai/). For this network it is exactly 14 r^2 + 512
bytes: the peak is the first expansion layer, which holds an (r/2)^2 x 8 input
and an (r/2)^2 x 48 output at the same time, plus a 512-byte scratch area.

Usage:
    python peak_memory.py
"""

from __future__ import annotations

import numpy as np

import config
from common import Interpreter

D1_BYTES = 512 * 1024


def peak_activation_bytes(path) -> int:
    it = Interpreter(model_path=str(path))
    it.allocate_tensors()
    details = {d["index"]: d for d in it.get_tensor_details()}
    ops = it._get_ops_details()  # noqa: SLF001
    produced = {t for op in ops for t in op["outputs"]}
    inputs = {d["index"] for d in it.get_input_details()}

    def nbytes(idx: int) -> int:
        d = details.get(idx)
        if d is None or not len(d["shape"]):
            return 0
        return int(np.prod(d["shape"])) * np.dtype(d["dtype"]).itemsize

    last_use = {}
    for step, op in enumerate(ops):
        for t in op["inputs"]:
            if t in produced or t in inputs:
                last_use[t] = step
    for d in it.get_output_details():
        last_use[d["index"]] = len(ops)

    live, peak = set(), 0
    for step, op in enumerate(ops):
        live.update(t for t in op["outputs"] if t >= 0)
        live.update(t for t in op["inputs"] if t in last_use)
        peak = max(peak, sum(nbytes(t) for t in live))
        live = {t for t in live if last_use.get(t, -1) > step}
    return peak


def main() -> int:
    print(f"{'model':<34}{'lifetime peak':>14}{'14r^2+512':>12}{'of RAM D1':>11}")
    for size in (96, 128, 160, 192):
        path = config.model_paths(size)["int8"]
        if not path.exists():
            continue
        closed_form = 14 * size * size + 512
        print(f"{path.name:<34}{peak_activation_bytes(path):>14,}{closed_form:>12,}"
              f"{100 * closed_form / D1_BYTES:>10.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
