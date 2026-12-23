# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Time and incremental memory of dataframe pagination and widget options.

Run with: .venv/bin/python bench/bench_dataframe_memory.py
Input construction and imports are excluded. Arrow memory is measured with
its allocator; Python/pandas memory with tracemalloc, separately from timing.
"""

from __future__ import annotations

import gc
import statistics
import time
import tracemalloc

import numpy as np
import pandas as pd
import pyarrow as pa

from blitnoi._dataframe_util import to_list
from blitnoi._lazy_dataframe import (
    InMemoryDataframeSource,
    SortSpec,
    _materialize_arrow_table_index,
)


def main():
    rng = np.random.default_rng(42)
    frame = pd.DataFrame({f"c{i}": rng.random(200_000) for i in range(32)})
    table = pa.Table.from_pandas(frame)
    sort = SortSpec("c0")
    cold, warm, retained = [], [], []
    for _ in range(7):
        source = InMemoryDataframeSource(table)
        before = pa.total_allocated_bytes()
        started = time.perf_counter()
        page = source.load_rows(0, 1000, sort=sort)
        cold.append(time.perf_counter() - started)
        del page
        retained.append(pa.total_allocated_bytes() - before)
        started = time.perf_counter()
        for offset in range(0, 20_000, 1000):
            source.load_rows(offset, 1000, sort=sort)
        warm.append((time.perf_counter() - started) / 20)
        del source
    materialize, materialized_bytes = [], []
    for _ in range(7):
        before = pa.total_allocated_bytes()
        started = time.perf_counter()
        materialized = _materialize_arrow_table_index(table)
        materialize.append(time.perf_counter() - started)
        materialized_bytes.append(pa.total_allocated_bytes() - before)
        assert materialized.num_rows == table.num_rows
        del materialized
    gc.collect()
    tracemalloc.start()
    materialized = _materialize_arrow_table_index(table)
    _, index_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert materialized.num_rows == table.num_rows
    del materialized
    options = []
    for _ in range(7):
        started = time.perf_counter()
        result = to_list(frame)
        options.append(time.perf_counter() - started)
        assert len(result) == len(frame)
        del result
    gc.collect()
    tracemalloc.start()
    result = to_list(frame)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert len(result) == len(frame)
    for label, values in (
        ("First sorted page", cold),
        ("Subsequent sorted page", warm),
        ("Widget options", options),
        ("Materialize Arrow index", materialize),
    ):
        print(f"{label}: {statistics.median(values) * 1000:.3f} ms (median of 7)")
    print(
        f"Sort cache: {statistics.median(retained) / 2**20:.3f} MiB (Arrow allocator)"
    )
    print(
        f"Materialized index Arrow allocation: {statistics.median(materialized_bytes) / 2**20:.3f} MiB"
    )
    print(
        f"Materialized index Python/NumPy peak: {index_peak / 2**20:.3f} MiB (tracemalloc)"
    )
    print(f"Widget options peak: {peak / 2**20:.3f} MiB (tracemalloc)")


if __name__ == "__main__":
    main()
