# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Warm st.cache_data calls with ordinary Python arguments, including key creation.

Input construction and imports are excluded. Timings and peak Python allocations
are measured separately. Only the first call for a workload may run the function.
"""

import gc
import statistics
import time
import tracemalloc

import blitnoi as st


def measure(name, value, repeat):
    calls = []

    @st.cache_data
    def cached(argument):
        calls.append(1)
        return len(argument)

    cached.clear()
    expected = cached(value)
    samples = []
    for _ in range(7):
        start = time.perf_counter()
        for _ in range(repeat):
            result = cached(value)
        samples.append((time.perf_counter() - start) / repeat)
        assert result == expected
    gc.collect()
    tracemalloc.start()
    assert cached(value) == expected
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert calls == [1]
    print(
        f"{name}: {statistics.median(samples) * 1000:.3f} ms, {peak / 1024:.1f} KiB",
        flush=True,
    )


if __name__ == "__main__":
    measure("Short key", "sales", 1000)
    measure("50k IDs", list(range(50_000)), 1)
    measure("50k labels", tuple(f"option-{i}" for i in range(50_000)), 1)
    measure("4 MiB text", "x" * (4 * 1024**2), 1)
