# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Native custom-component buffer costs, excluding serialization and transport.

Run with .venv/bin/python bench/bench_component_buffers.py on Linux.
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


def component(payload, *, arrow):
    special = (
        ("table", None, (payload, payload, payload, ("style", "", "", payload)))
        if arrow
        else ("binary", payload, None)
    )
    return _blitnoi.component_instance(
        id="bench",
        component_name="bench",
        url=None,
        form_id="",
        json_args="{}",
        special_args=[special],
        tab_index=None,
    )


def bidi(payload):
    return _blitnoi.bidi_component(
        id="bench",
        component_name="bench",
        js_content="",
        js_source_path="",
        html_content="",
        css_content="",
        css_source_path="",
        form_id="",
        isolate_styles=True,
        data=payload,
        width="stretch",
        height="content",
    )


def rss():
    return int(
        Path("/proc/self/statm").read_text(encoding="ascii").split()[1]
    ) * os.sysconf("SC_PAGE_SIZE")


def main():
    payload = b"x" * (2 * 1024 * 1024)
    binary = component(payload, arrow=False)
    arrow = component(payload, arrow=True)
    bidirectional = bidi(payload)
    for label, build in (
        ("binary construct", lambda: component(payload, arrow=False)),
        ("binary copy", binary.copy),
        ("Arrow construct (4 buffers)", lambda: component(payload, arrow=True)),
        ("Arrow copy (4 buffers)", arrow.copy),
        ("v2 binary construct", lambda: bidi(payload)),
        ("v2 binary copy", bidirectional.copy),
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
