# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Complete st.table calls with prebuilt inputs; peak Python allocations exclude input."""

import gc
import statistics
import time
import tracemalloc

import pyarrow as pa

import blitnoi as st


def measure(name, data):
    st.table(data)
    samples = []
    for _ in range(7):
        gc.collect()
        start = time.perf_counter()
        st.table(data)
        samples.append(time.perf_counter() - start)
    gc.collect()
    tracemalloc.start()
    st.table(data)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(f"{name}: {statistics.median(samples) * 1000:.2f} ms, {peak / 2**20:.2f} MiB")


if __name__ == "__main__":
    records = [{"id": i, "label": f"row-{i}"} for i in range(100_000)]
    measure("100k Python records", records)
    measure("100k Arrow records", pa.Table.from_pylist(records))
