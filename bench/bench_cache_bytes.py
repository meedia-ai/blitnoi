# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Cache-key hashing time and Python allocations for immutable byte arguments.

Run with .venv/bin/python bench/bench_cache_bytes.py. Inputs and imports are
excluded. Each sample uses a fresh hasher; the input buffer is reused, so its
Python hash may already be cached. Peak memory uses a separate tracemalloc run.
"""

from __future__ import annotations

import gc
import statistics
import time
import tracemalloc

from blitnoi._caching import _fast_hasher, update_hash


def hash_value(value):
    hasher = _fast_hasher()
    update_hash(value, hasher, "data")
    return hasher.digest()


def main():
    for size in (32, 1024 * 1024, 16 * 1024 * 1024):
        payload = b"x" * size
        expected = hash_value(payload)
        samples = []
        iterations = 1000 if size == 32 else 5
        for _ in range(7):
            started = time.perf_counter()
            for _ in range(iterations):
                actual = hash_value(payload)
            samples.append((time.perf_counter() - started) / iterations)
            assert actual == expected
        gc.collect()
        tracemalloc.start()
        assert hash_value(payload) == expected
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        print(
            f"{size} bytes: {statistics.median(samples) * 1e6:.3f} us; peak {peak / 2**20:.4f} MiB"
        )


if __name__ == "__main__":
    main()
