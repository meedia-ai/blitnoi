# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Measure wide dataframe projection in report tables and XLSX exports.

Run with PYTHONPATH=python python bench/bench_export_columns.py on each revision.
Fixtures are prepared before timing. Digests cover the complete outputs.
"""

import gc
import hashlib
import statistics
import time
import tracemalloc

import numpy as np
import pyarrow as pa

from blitnoi import _dataframe_util, _export, _report
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsgList


def measure(name, run):
    expected = hashlib.sha256(run()).hexdigest()
    samples = []
    for _ in range(5):
        start = time.perf_counter()
        result = run()
        samples.append(time.perf_counter() - start)
        assert hashlib.sha256(result).hexdigest() == expected
        del result
    gc.collect()
    tracemalloc.start()
    try:
        result = run()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert hashlib.sha256(result).hexdigest() == expected
    print(
        f"{name}: {statistics.median(samples) * 1000:.2f} ms, {peak / 2**20:.2f} MiB, {expected[:16]}",
        flush=True,
    )


def main():
    rows = 8000
    ids = np.arange(rows)
    # Per-row histories are expensive to materialize as pandas object columns.
    history = pa.array([[int(i), int(i) + 1, int(i) + 2] for i in ids])
    table = pa.table({"id": ids, **{f"history-{i}": history for i in range(32)}})
    messages = ForwardMsgList()
    element = messages.messages.add().delta.new_element
    element.dataframe.arrow_data.data = _dataframe_util.arrow_table_bytes(table)
    element.dataframe.column_order.append("id")
    page = _export.Snapshot(messages.SerializeToString())

    def report():
        item = type(element)()
        item.CopyFrom(element)
        _report.as_table(item, 0)
        return item.SerializeToString(deterministic=True)

    measure("report table, 1 of 33 columns", report)
    measure("XLSX, 1 of 33 columns", lambda: _export.to_bytes(page, "xlsx"))


if __name__ == "__main__":
    main()
