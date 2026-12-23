# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Compare bulk editor edits with the former scalar implementation.

Run with .venv/bin/python bench/bench_data_editor_edits.py. Input construction
and the editor's initial dataframe copy are outside the timed section. Each
sample edits a fresh copy; results and dtypes must match the scalar path.
This measures edit application, not Arrow serialization or browser latency.
"""

from statistics import median
from time import perf_counter

import numpy as np
import pandas as pd

from blitnoi._data_editor import _apply_dataframe_edits, _parse_value


def scalar_edits(frame, edits, schema):
    for row, changes in edits["edited_rows"].items():
        position = int(row)
        for column, value in changes.items():
            frame.iat[position, frame.columns.get_loc(column)] = _parse_value(
                value, schema[column]
            )


def main():
    for count in (1, 32, 1000, 10_000):
        source = pd.DataFrame(
            {
                "quantity": np.zeros(100_000, dtype=np.int64),
                "amount": np.zeros(100_000),
                "selected": np.zeros(100_000, dtype=bool),
            }
        )
        edits = {
            "edited_rows": {
                row: {"quantity": row, "amount": row / 7, "selected": True}
                for row in range(count)
            }
        }
        schema = {"quantity": "integer", "amount": "float", "selected": "boolean"}
        expected = source.copy()
        scalar_edits(expected, edits, schema)
        times = []
        for apply in (scalar_edits, _apply_dataframe_edits):
            samples = []
            for _ in range(7):
                frame = source.copy()
                started = perf_counter()
                apply(frame, edits, schema)
                samples.append(perf_counter() - started)
                pd.testing.assert_frame_equal(frame, expected)
            times.append(median(samples) * 1000)
        print(
            f"{count:>6} rows x 3: {times[0]:9.3f} -> {times[1]:9.3f} ms"
            f" ({times[0] / times[1]:.1f}x)"
        )


if __name__ == "__main__":
    main()
