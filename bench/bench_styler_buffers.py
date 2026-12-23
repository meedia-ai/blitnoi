# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Native Styler buffer construction/copy costs, excluding pandas formatting.

Run with .venv/bin/python bench/bench_styler_buffers.py on Linux.
Uses a 2 MiB payload and 32 retained deltas. RSS is read from /proc;
it includes allocator effects and is not a precise allocation count.
"""

from __future__ import annotations

import gc
import os
import statistics
import time
from pathlib import Path

from blitnoi import _blitnoi


def table(payload):
    return _blitnoi.table(
        b"",
        styler_uuid="bench",
        styler_caption="",
        styler_styles="",
        styler_display_values=payload,
        border_mode=0,
        hide_index=False,
        hide_header=False,
        width="stretch",
        height="content",
    )


def rss():
    return int(
        Path("/proc/self/statm").read_text(encoding="ascii").split()[1]
    ) * os.sysconf("SC_PAGE_SIZE")


def main():
    payload = b"x" * (2 * 1024 * 1024)
    original = table(payload)
    for label, build in (
        ("construct", lambda: table(payload)),
        ("copy", original.copy),
    ):
        gc.collect()
        before = rss()
        retained = [build() for _ in range(32)]
        growth = rss() - before
        del retained
        samples = []
        for _ in range(7):
            started = time.perf_counter()
            retained = [build() for _ in range(32)]
            samples.append((time.perf_counter() - started) / 32)
            del retained
        print(
            f"{label}: {statistics.median(samples) * 1e6:.3f} us/delta; RSS for 32: {growth / 2**20:.3f} MiB"
        )


if __name__ == "__main__":
    main()
