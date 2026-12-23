# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Native object-cache buffer costs with an in-memory storage backend.

Run .venv/bin/python bench/bench_object_cache_buffers.py after a release
build on Linux. Cases run in fresh processes. Inputs, signature checks,
pickling and network transfers are outside the measurement.
"""

from __future__ import annotations

import gc
import os
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

from blitnoi import _blitnoi


def rss():
    return int(
        Path("/proc/self/statm").read_text(encoding="ascii").split()[1]
    ) * os.sysconf("SC_PAGE_SIZE")


def measure(mode):
    store = _blitnoi.ObjectCacheStore("memory://bench-object-cache", "cache/", 5.0)
    store.ping()
    if mode == "write":
        payload = bytes(range(256)) * (4 * 1024 * 1024 // 256)
        count = 16
        gc.collect()
        before = rss()
        for i in range(count):
            store.store("function", str(i), payload, 0)
        growth = rss() - before
        for i in range(count):
            assert store.fetch("function", str(i), 0)[0] == payload
            store.delete("function", str(i))
        samples = []
        for _ in range(7):
            started = time.perf_counter()
            for i in range(count):
                store.store("function", str(i), payload, 0)
            samples.append((time.perf_counter() - started) / count)
            for i in range(count):
                store.delete("function", str(i))
        print(
            f"Write 4 MiB: {statistics.median(samples) * 1e6:.3f} us/object; "
            f"RSS for {count}: {growth / 2**20:.3f} MiB"
        )
    else:
        payload = bytes(range(256)) * (16 * 1024 * 1024 // 256)
        store.store("function", "key", payload, 0)
        gc.collect()
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        result = store.fetch("function", "key", 0)
        growth = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before
        assert result[0] == payload
        del result
        samples = []
        for _ in range(7):
            started = time.perf_counter()
            for _ in range(8):
                result = store.fetch("function", "key", 0)
                del result
            samples.append((time.perf_counter() - started) / 8)
        store.delete("function", "key")
        print(
            f"Read 16 MiB: {statistics.median(samples) * 1e3:.3f} ms/object; "
            f"first-read peak RSS growth: {growth / 1024:.3f} MiB"
        )


if __name__ == "__main__":
    if len(sys.argv) == 2:
        measure(sys.argv[1])
    else:
        for mode in ("write", "read"):
            subprocess.run([sys.executable, __file__, mode], check=True)
