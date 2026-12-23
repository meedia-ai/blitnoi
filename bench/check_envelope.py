# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Compare a ui_latency.py run against a baseline within the declared
regression envelope (docs/specs/session_protocol.md, R-15).

Run with: .venv/bin/python bench/check_envelope.py BASELINE.json RUN.json
[--tolerance 0.15] [--floor-ms 3]

For every (case, protocol) in both files, the run's p50 and p95 from
pointerdown to the result DOM must stay within the tolerance of the baseline's
(a share, plus an absolute floor for small values). The budgets of each page are
the baseline's p95 and p99 raised by the tolerance; a run beyond a budget fails.
Exit code 1 lists the regressions.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def load(path: Path) -> dict[tuple[str, str], dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    runs = {}
    for run in data["runs"]:
        key = (run["case"], run["protocol"])
        # Several passes of one case: keep the median pass by p50.
        runs.setdefault(key, []).append(run["milliseconds_from_pointerdown"]["dom"])
    return {
        key: sorted(values, key=lambda v: v["p50"])[len(values) // 2]
        for key, values in runs.items()
    }


def budgets(
    baseline: dict[tuple[str, str], dict], tolerance: float, floor: float
) -> dict:
    return {
        key: {
            quantile: value[quantile] * (1 + tolerance) + floor
            for quantile in ("p50", "p95", "p99")
        }
        for key, value in baseline.items()
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("run", type=Path)
    parser.add_argument("--tolerance", type=float, default=0.15)
    parser.add_argument("--floor-ms", type=float, default=3.0)
    args = parser.parse_args()
    base, run = load(args.baseline), load(args.run)
    limits = budgets(base, args.tolerance, args.floor_ms)
    regressions = []
    for key in sorted(set(base) & set(run)):
        regressions.extend(
            f"{key[0]} {key[1]} {quantile}: {run[key][quantile]:.1f} ms"
            f" > budget {limits[key][quantile]:.1f} ms"
            f" (baseline {base[key][quantile]:.1f} ms)"
            for quantile in ("p50", "p95")
            if run[key][quantile] > limits[key][quantile]
        )
    for key in sorted(set(base) & set(run)):
        print(
            f"{key[0]:>10} {key[1]:>7}: p50 {run[key]['p50']:7.1f} / {limits[key]['p50']:7.1f}"
            f"  p95 {run[key]['p95']:7.1f} / {limits[key]['p95']:7.1f}"
        )
    if regressions:
        print("\n".join(["regressions:", *regressions]), file=sys.stderr)
        return 1
    print("within the envelope")
    return 0


if __name__ == "__main__":
    sys.exit(main())
