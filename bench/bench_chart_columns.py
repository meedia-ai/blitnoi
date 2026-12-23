# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Wide-chart column lookup, and complete dataframe preparation.

Run .venv/bin/python bench/bench_chart_columns.py --baseline 9298b57.
The baseline melt function comes from that revision; all other code and
dependencies are shared. Inputs are prebuilt, both variants are warmed,
and seven samples alternate their execution order. Results must match.
This excludes Altair spec construction, Arrow encoding and browser work.
"""

import argparse
import ast
import subprocess
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

import numpy as np
import pandas as pd

from blitnoi import _built_in_charts as charts


def baseline(revision):
    source = subprocess.check_output(
        ["git", "show", f"{revision}:python/blitnoi/_built_in_charts.py"],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
    )
    tree = ast.parse(source)
    tree.body = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_melt_fast"
    ]
    if len(tree.body) != 1:
        raise ValueError(f"No _melt_fast function at {revision}")
    namespace = dict(vars(charts))
    exec(compile(tree, f"<{revision} _melt_fast>", "exec"), namespace)
    return namespace["_melt_fast"]


def measure(call, implementations):
    expected = None
    samples = [[], []]
    for iteration in range(8):
        for variant in (iteration % 2, 1 - iteration % 2):
            with patch.object(charts, "_melt_fast", implementations[variant]):
                started = perf_counter()
                result = call()
                elapsed = perf_counter() - started
            if expected is None:
                expected = result
            pd.testing.assert_frame_equal(result, expected)
            if iteration:
                samples[variant].append(elapsed * 1000)
            del result
    return [median(values) for values in samples]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="9298b57")
    args = parser.parse_args()
    implementations = baseline(args.baseline), charts._melt_fast
    print(f"Baseline {args.baseline}; pandas {pd.__version__}, NumPy {np.__version__}")
    for count in (3, 100, 1000, 5000):
        names = [f"series-{i}" for i in range(count)]
        frame = pd.DataFrame(np.arange(20 * count).reshape(20, count), columns=names)
        arrays = [
            frame.index._values,
            *[charts._column_array(frame, i) for i in range(count)],
        ]
        for label, call in (
            (
                "melt",
                lambda arrays=arrays, names=names: charts._melt_fast(
                    arrays, ["x", *names], ["x"], names, "value", "series"
                ),
            ),
            (
                "prepare",
                lambda frame=frame, names=names: charts._prep_data_fast(
                    frame, None, names, None, None, None
                )[0],
            ),
        ):
            before, after = measure(call, implementations)
            print(
                f"{label:7}, 20 rows x {count:4} columns: "
                f"{before:8.3f} -> {after:8.3f} ms ({before / after:.1f}x)"
            )


if __name__ == "__main__":
    main()
