# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Time and peak Python allocations for complete st.map calls with prebuilt data."""

import gc
import statistics
import time
import tracemalloc

import numpy as np
import pandas as pd

import blitnoi as st


def measure(frame, color):
    st.map(frame, color=color)
    times = []
    for _ in range(7):
        started = time.perf_counter()
        st.map(frame, color=color)
        times.append(time.perf_counter() - started)
    gc.collect()
    tracemalloc.start()
    try:
        st.map(frame, color=color)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(
        f"{len(frame)} points, {color=}: {statistics.median(times) * 1000:.2f} ms, "
        f"{peak / 2**20:.2f} MiB",
        flush=True,
    )


if __name__ == "__main__":
    n = 50_000
    frame = pd.DataFrame(
        {
            "lat": np.linspace(-10, 10, n),
            "lon": np.linspace(10, 20, n),
            "category": np.resize(["#fa0", "#04fc", "#810056", "#6a98c0ff"], n),
        }
    )
    measure(frame, None)
    measure(frame, "category")
    measure(frame.assign(distinct=[f"#{i:06x}" for i in range(n)]), "distinct")
