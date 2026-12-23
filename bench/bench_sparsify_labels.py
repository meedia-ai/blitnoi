# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Time and Python/NumPy memory for multi-level table-label CSS.

Run .venv/bin/python bench/bench_sparsify_labels.py. Each sample uses a
fresh MultiIndex so conversion to cached Python tuples is included. Input
construction, Arrow serialization, pandas styling and browser rendering
are excluded. Tracemalloc runs separately from the seven timing samples.
"""

from __future__ import annotations

import gc
import hashlib
import statistics
import time
import tracemalloc

import numpy as np
import pandas as pd

from blitnoi._sparsify import rules


def frame(size, *, columns=False, grouped=True, repeat_every=None):
    positions = np.arange(size)
    outer = positions // (100 if grouped else 1)
    if repeat_every is not None:
        # Mostly unique groups, with one repeated pair per interval.
        outer = positions.copy()
        outer[1::repeat_every] -= 1
    index = pd.MultiIndex.from_arrays([outer, positions // 10, positions])
    return (
        pd.DataFrame(np.empty((0, len(index))), columns=index)
        if columns
        else pd.DataFrame(index=index)
    )


def measure(label, size, *, columns=False, grouped=True, repeat_every=None):
    samples = []
    digest = None
    for _ in range(7):
        data = frame(size, columns=columns, grouped=grouped, repeat_every=repeat_every)
        started = time.perf_counter()
        css = rules(data, "bench", rows=not columns, columns=columns)
        samples.append(time.perf_counter() - started)
        current = hashlib.sha256(css.encode()).hexdigest()
        assert digest is None or digest == current
        digest = current
        del css, data
    gc.collect()
    data = frame(size, columns=columns, grouped=grouped, repeat_every=repeat_every)
    tracemalloc.start()
    css = rules(data, "bench", rows=not columns, columns=columns)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert hashlib.sha256(css.encode()).hexdigest() == digest
    print(
        f"{label}: {statistics.median(samples) * 1000:.3f} ms; "
        f"peak Python/NumPy: {peak / 2**20:.3f} MiB; CSS SHA-256: {digest}"
    )


if __name__ == "__main__":
    measure("50k grouped rows", 50_000)
    measure("50k ungrouped rows", 50_000, grouped=False)
    measure("50k rows, one repeated pair", 50_000, repeat_every=50_000)
    measure("50k rows, 1% repeated labels", 50_000, repeat_every=100)
    measure("50k rows, 25% repeated labels", 50_000, repeat_every=4)
    measure("2k grouped columns", 2_000, columns=True)
    measure("2k columns, one repeated pair", 2_000, columns=True, repeat_every=2_000)
