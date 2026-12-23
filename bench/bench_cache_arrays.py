# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Cache-key hashing time and Python allocations for NumPy and pandas inputs.

Run with .venv/bin/python bench/bench_cache_arrays.py. Inputs and imports are
excluded. Key benchmarks use fresh hashers and cache hits use a warmed function.
Peak memory uses a separate tracemalloc run.
"""

from __future__ import annotations

import gc
import statistics
import time
import tracemalloc

import numpy as np
import pandas as pd

import blitnoi as bn
from blitnoi._caching import _fast_hasher, update_hash


def hash_value(value):
    hasher = _fast_hasher()
    update_hash(value, hasher, "data")
    return hasher.digest()


def measure(name, function, payload):
    expected = function(payload)
    samples = []
    iterations = 5
    for _ in range(7):
        started = time.perf_counter()
        for _ in range(iterations):
            actual = function(payload)
        samples.append((time.perf_counter() - started) / iterations)
        assert actual == expected
    gc.collect()
    tracemalloc.start()
    try:
        assert function(payload) == expected
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(
        f"{name}: {statistics.median(samples) * 1000:.3f} ms, peak {peak / 2**20:.3f} MiB"
    )


def main():
    array = np.arange(400_000, dtype=np.float64).reshape(1000, 400)
    large = np.arange(9_000_000, dtype=np.float64).reshape(3000, 3000)
    for name, payload in (
        ("NumPy contiguous, 400k", array),
        ("NumPy transposed, 400k", array.T),
        ("NumPy sampled, 1M", np.arange(1_000_000, dtype=np.float64)),
        ("pandas Series, 40k", pd.Series(np.arange(40_000))),
    ):
        measure(name, hash_value, payload)

    calls = []

    @bn.cache_data(show_spinner=False)
    def cached(value):
        calls.append(1)
        return value[0, 0]

    for name, payload in (("transposed", large.T), ("strided", large[::2, ::2])):
        measure(f"cache_data hit, {name} {payload.size:,}", cached, payload)
    assert len(calls) == 2


if __name__ == "__main__":
    main()
