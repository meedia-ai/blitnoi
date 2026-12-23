# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Compare batch row additions with the editor's preserved scalar fallback.

Run with .venv/bin/python bench/bench_data_editor_additions.py. Each sample
starts from a fresh copy, with copying and input construction excluded.
The scalar variant disables only the batching helper, outside the timer.
This measures additions, excluding Arrow encoding, transport and rendering.
"""

from statistics import median
from time import perf_counter
from unittest.mock import patch

import numpy as np
import pandas as pd

from blitnoi import _data_editor as editor


def main():
    batched = editor._append_numeric_rows
    for size in (1000, 100_000):
        source = pd.DataFrame(
            {
                "quantity": np.zeros(size, dtype="int64"),
                "amount": np.zeros(size),
                "selected": np.zeros(size, dtype=bool),
            }
        )
        schema = {"quantity": "integer", "amount": "float", "selected": "boolean"}
        for count in (1, 32, 1000):
            rows = [
                {"quantity": row, "amount": row / 7, "selected": row % 2 == 0}
                for row in range(count)
            ]
            expected = None
            times = []
            for implementation in (lambda *_: False, batched):
                with patch.object(editor, "_append_numeric_rows", implementation):
                    samples = []
                    for _ in range(7):
                        frame = source.copy()
                        started = perf_counter()
                        editor._apply_row_additions(frame, rows, schema)
                        samples.append(perf_counter() - started)
                        if expected is None:
                            expected = frame
                        pd.testing.assert_frame_equal(frame, expected)
                    times.append(median(samples) * 1000)
            print(
                f"{size:>6} initial rows, {count:>4} added x 3: "
                f"{times[0]:9.3f} -> {times[1]:9.3f} ms ({times[0] / times[1]:.1f}x)"
            )


if __name__ == "__main__":
    main()
