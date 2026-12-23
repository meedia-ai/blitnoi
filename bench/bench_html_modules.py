# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Single-file HTML export time, Python peak memory and JavaScript reads.

Run with .venv/bin/python bench/bench_html_modules.py. Imports and page
construction are excluded. Time is the median of five exports; tracemalloc
and filesystem-read counting use separate runs. Filesystem caches are warm.
"""

from __future__ import annotations

import gc
import statistics
import time
import tracemalloc
from pathlib import Path
from unittest.mock import patch

from blitnoi import _export
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg, ForwardMsgList


def main():
    message = ForwardMsg()
    message.delta.new_element.markdown.body = "A short report."
    page = _export.Snapshot(ForwardMsgList(messages=[message]).SerializeToString())
    expected = _export._html(page)
    samples = []
    for _ in range(5):
        started = time.perf_counter()
        result = _export._html(page)
        samples.append(time.perf_counter() - started)
        assert result == expected
    del result
    gc.collect()
    tracemalloc.start()
    result = _export._html(page)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert result == expected
    reads = []
    original = Path.read_text

    def tracked(path, *args, **kwargs):
        text = original(path, *args, **kwargs)
        if path.suffix == ".js":
            reads.append(len(text.encode("utf-8")))
        return text

    with patch.object(Path, "read_text", tracked):
        assert _export._html(page) == expected
    print(
        f"HTML export: {statistics.median(samples) * 1000:.3f} ms; peak {peak / 2**20:.3f} MiB"
    )
    print(f"JavaScript: {len(reads)} reads, {sum(reads) / 2**20:.3f} MiB")


if __name__ == "__main__":
    main()
