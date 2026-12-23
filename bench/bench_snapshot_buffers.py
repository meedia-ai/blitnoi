# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Snapshot protobuf assembly, without HTML compression or browser rendering.

Run with .venv/bin/python bench/bench_snapshot_buffers.py on Linux. A fresh
process measures each case. RSS growth is the increase in peak process RSS
for the first snapshot after building its input; timings are seven warm runs.
"""

from __future__ import annotations

import argparse
import resource
import statistics
import subprocess
import sys
import time

from blitnoi._export import snapshot
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg


def measure(count, size):
    messages = []
    for index in range(count):
        message = ForwardMsg()
        message.metadata.delta_path.extend([0, index])
        message.delta.new_element.dataframe.arrow_data.data = b"x" * size
        messages.append(message)
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    page = snapshot(messages, script_path="app.py")
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before
    length = len(page.protos)
    del page
    samples = []
    for _ in range(7):
        started = time.perf_counter()
        page = snapshot(messages, script_path="app.py")
        samples.append(time.perf_counter() - started)
        assert len(page.protos) == length
        del page
    print(
        f"{count} messages x {size // 2**20} MiB: {statistics.median(samples) * 1000:.3f} ms; peak RSS growth {peak / 1024:.3f} MiB"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", type=int)
    args = parser.parse_args()
    cases = [(1, 16 * 2**20), (16, 2**20)]
    if args.case is not None:
        measure(*cases[args.case])
    else:
        for index in range(len(cases)):
            subprocess.run([sys.executable, __file__, "--case", str(index)], check=True)


if __name__ == "__main__":
    main()
