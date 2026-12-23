# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Time XLSX export from a prepared page and trace peak Python allocations.

Run with PYTHONPATH=python python bench/bench_workbook.py on both revisions.
Input creation and verification are outside each measurement.
"""

import gc
import hashlib
import statistics
import tempfile
import time
import tracemalloc
from pathlib import Path

import numpy as np
import pandas as pd

from blitnoi import _dataframe_util, _export
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsgList


def table_snapshot(frame):
    messages = ForwardMsgList()
    message = messages.messages.add()
    message.metadata.delta_path.extend([0, 0])
    message.delta.new_element.table.arrow_data.data = (
        _dataframe_util.pandas_to_arrow_bytes(frame)
    )
    message.delta.new_element.table.hide_index = True
    return _export.Snapshot(messages.SerializeToString())


def measure(label, path, export):
    export()
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    samples = []
    for _ in range(3):
        start = time.perf_counter()
        export()
        samples.append(time.perf_counter() - start)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
    gc.collect()
    tracemalloc.start()
    try:
        export()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
    print(
        f"{label}: {statistics.median(samples) * 1000:.1f} ms, {peak / 2**20:.2f} MiB, {expected[:16]}",
        flush=True,
    )


def main():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "report.xlsx"

        def measure_table(label, frame):
            page = table_snapshot(frame)
            measure(label, path, lambda: _export.write(page, path, "xlsx"))

        data = np.arange(120_000, dtype=np.int64).reshape(-1, 6)
        measure_table(
            "20k rows x 6 integers", pd.DataFrame(data, columns=list("abcdef"))
        )
        sparse = np.full((12_000, 32), np.nan)
        sparse[:, 0] = np.arange(12_000)
        sparse[::250, 1] = 2.5
        measure_table(
            "12k rows x 32 sparse numeric columns",
            pd.DataFrame(sparse, columns=[f"c{i}" for i in range(32)]),
        )
        dates = pd.date_range("2020-01-01", periods=20_000, freq="h", tz="Europe/Paris")
        measure_table(
            "20k mixed rows",
            pd.DataFrame(
                {
                    "at": dates,
                    "day": dates.floor("D"),
                    "id": range(len(dates)),
                    "name": [f"item-{i}" for i in range(len(dates))],
                }
            ),
        )

        from blitnoi.testing.v1 import AppTest

        app = Path(folder) / "app.py"
        asset = Path(folder) / "static" / "recording.mp4"
        asset.parent.mkdir()
        with asset.open("wb") as target:
            target.truncate(64 * 2**20)
        app.write_text(
            'import blitnoi as bn\nbn.table({"x": [1, 2]})\n'
            'bn.markdown("[Recording](/app/static/recording.mp4)")\n',
            encoding="utf-8",
        )
        at = AppTest.from_file(str(app)).run()
        assert not at.exception
        measure(
            "AppTest export with a 64 MiB linked file", path, lambda: at.export(path)
        )


if __name__ == "__main__":
    main()
