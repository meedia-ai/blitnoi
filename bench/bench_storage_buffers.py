# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Time and retained RSS of native storage writes, excluding input creation.

Run .venv/bin/python bench/bench_storage_buffers.py on Linux after a release
build. Each case runs in a fresh process, writes the same 4 MiB buffer to 16
objects in memory://, and verifies their contents outside the timed region.
This isolates buffer handling and storage operations, not network latency.
"""

from __future__ import annotations

import gc
import os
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
    client = _blitnoi.StorageClient("memory://bench-storage-buffers")
    payload = bytes(range(256)) * (4 * 1024 * 1024 // 256)
    count = 16

    def write(path):
        if mode == "whole":
            client.write(path, payload)
        else:
            writer = client.writer(path)
            writer.write(payload)
            writer.close()

    # Initialize the runtime and backend before measuring.
    client.write("warmup", b"warmup")
    client.delete("warmup")
    gc.collect()
    before = rss()
    for i in range(count):
        write(str(i))
    growth = rss() - before
    for i in range(count):
        assert client.read(str(i)) == payload
        client.delete(str(i))
    samples = []
    for _ in range(7):
        started = time.perf_counter()
        for i in range(count):
            write(str(i))
        samples.append((time.perf_counter() - started) / count)
        for i in range(count):
            client.delete(str(i))
    print(
        f"{mode}: {statistics.median(samples) * 1e6:.3f} us/object; "
        f"RSS for {count}: {growth / 2**20:.3f} MiB"
    )


if __name__ == "__main__":
    if len(sys.argv) == 2:
        measure(sys.argv[1])
    else:
        for mode in ("whole", "parts"):
            subprocess.run([sys.executable, __file__, mode], check=True)
