# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Measure in-process editor reruns and keyed index hashing on prepared frames.

Run with PYTHONPATH=python python bench/bench_editor_index.py on each revision.
Time and peak traced allocations are measured in separate warmed runs.
"""

import gc
import json
import statistics
import time
import tracemalloc

import numpy as np
import pandas as pd

import blitnoi as bn
from blitnoi._data_editor import _data_signature
from blitnoi._state import RunContext, SessionState, set_current


def measure(name, run):
    run()
    samples = []
    for _ in range(7):
        start = time.perf_counter()
        result = run()
        samples.append(time.perf_counter() - start)
        del result
    gc.collect()
    tracemalloc.start()
    try:
        result = run()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    print(
        f"{name}: {statistics.median(samples) * 1000:.3f} ms, {peak / 2**20:.3f} MiB",
        flush=True,
    )
    return result


def editor_rerun(size, count):
    source = pd.DataFrame(
        {"quantity": np.zeros(size, dtype=np.int64)},
        index=pd.Index(np.arange(size), name="id"),
    )
    edits = {
        "edited_rows": {i: {"_index": i + size, "quantity": i} for i in range(count)}
    }
    state = SessionState()

    def rerun(incoming):
        context = RunContext(state, "bench")
        set_current(context)
        try:
            state.on_script_will_rerun(incoming)
            result = bn.data_editor(source, key="quantities")
            state.on_script_finished(context.widget_ids)
            return result, context.widget_ids
        finally:
            set_current(None)

    _, (widget_id,) = rerun([])
    incoming = [(widget_id, "string_value", json.dumps(edits))]
    result, _ = measure(f"{count:,} of {size:,} rows edited", lambda: rerun(incoming))
    assert result.index[:count].tolist() == list(range(size, size + count))
    assert result["quantity"].iloc[:count].tolist() == list(range(count))
    assert source.index[0] == 0


def index_hash(name, index):
    frame = pd.DataFrame(index=index)

    def signature():
        return _data_signature(
            frame, "PANDAS_DATAFRAME", (), {"_index": "test"}, False, []
        )

    expected = signature()
    assert measure(name, signature) == expected


if __name__ == "__main__":
    editor_rerun(100_000, 1)
    editor_rerun(100_000, 1000)
    index_hash("1M integer labels", pd.Index(np.arange(1_000_000)))
    index_hash("1M offset range labels", pd.RangeIndex(10, 1_000_010))
    index_hash(
        "300k string labels",
        pd.Index([f"label-{i}" for i in range(300_000)], dtype="string"),
    )
