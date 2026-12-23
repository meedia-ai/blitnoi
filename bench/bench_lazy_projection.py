# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Sorted, projected revision-bound pages, including both full revision checks."""

import hashlib
import statistics
import time

import numpy as np
import pyarrow as pa

from blitnoi import _lazy_dataframe as lazy


def main():
    rows = 16_000
    rng = np.random.default_rng(30)
    table = pa.table(
        {
            "order": rng.permutation(rows),
            "value": np.arange(rows),
            **{f"detail_{i}": pa.array(["x" * 512] * rows) for i in range(6)},
        }
    )
    source = lazy.InMemoryDataframeSource(table)
    manager = lazy.source_manager
    source_id = manager.register_source(source, "bench", "0")

    def page():
        return lazy.load_revision_chunk(
            "bench", source_id, 1000, 10_000, ("order", False), ["value"]
        )[0]

    expected = page()
    decoded = pa.ipc.open_stream(expected).read_all()
    assert decoded.column_names == ["value"]
    assert (
        decoded.column(0).to_pylist()
        == np.argsort(table["order"].to_numpy())[1000:11000].tolist()
    )
    samples = []
    for _ in range(7):
        started = time.perf_counter()
        actual = page()
        samples.append(time.perf_counter() - started)
        assert actual == expected
    default_pool = pa.default_memory_pool()
    pool = pa.proxy_memory_pool(default_pool)
    try:
        pa.set_memory_pool(pool)
        actual = page()
    finally:
        pa.set_memory_pool(default_pool)
    assert actual == expected
    manager.clear_all_for_session("bench")
    print(
        f"{statistics.median(samples) * 1000:.2f} ms, peak Arrow allocations "
        f"{pool.max_memory() / 2**20:.2f} MiB, {len(actual)} output bytes, "
        f"SHA-256 {hashlib.sha256(actual).hexdigest()}"
    )


if __name__ == "__main__":
    main()
