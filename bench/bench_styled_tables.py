# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Styled table conversion with prebuilt inputs, and complete warm AppTest reruns."""

import gc
import hashlib
import statistics
import time
import tracemalloc

import numpy as np
import pandas as pd

from blitnoi import _dataframe_util as data_util
from blitnoi import _sparsify


def measure(label, call, encode):
    samples = []
    for _ in range(5):
        gc.collect()
        start = time.perf_counter()
        output = call()
        samples.append(time.perf_counter() - start)
        del output
    gc.collect()
    tracemalloc.start()
    try:
        output = call()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    payload = encode(output)
    print(
        f"{label}: {statistics.median(samples) * 1000:.2f} ms, "
        f"{peak / 2**20:.2f} MiB, {len(payload)} IPC bytes, "
        f"SHA-256 {hashlib.sha256(payload).hexdigest()}",
        flush=True,
    )


def rerun(label, script):
    from blitnoi.testing.v1 import AppTest

    app = AppTest.from_string(
        "import numpy as np\nimport pandas as pd\nimport blitnoi as st\n" + script
    )
    samples = []
    for _ in range(8):
        start = time.perf_counter()
        app.run(timeout=60)
        samples.append(time.perf_counter() - start)
        assert not app.exception, app.exception
    data = app.table[0].proto.arrow_data.data
    print(
        f"{label}: {statistics.median(samples[1:]) * 1000:.2f} ms per warm rerun, "
        f"table SHA-256 {hashlib.sha256(data).hexdigest()}"
    )


if __name__ == "__main__":
    data = pd.DataFrame(np.arange(48000).reshape(6000, 8))
    styled = data.style.format("{:,}").set_uuid("bench")
    styled._compute()
    translated = styled._translate(False, False)
    measure(
        "Formatted cells",
        lambda: data_util._display_values(data, translated),
        data_util.pandas_to_arrow_bytes,
    )
    wide = pd.DataFrame(
        index=pd.RangeIndex(50_000),
        columns=pd.MultiIndex.from_product([range(3), range(20)]),
    )
    measure(
        "Empty display values for sparsified table",
        lambda: _sparsify.styler_fields(
            wide, {"styler_uuid": None}, "bench", True, rows=True, columns=True
        ),
        lambda fields: fields["styler_display_values"],
    )
    rerun(
        "Formatted table (3,000 x 8)",
        "frame = pd.DataFrame(np.arange(24000).reshape(3000, 8))\n"
        'st.table(frame.style.format("{:,}").set_uuid("bench"))',
    )
    rerun(
        "Sparsified table (15,000 x 60)",
        "frame = pd.DataFrame(np.arange(900000).reshape(15000, 60))\n"
        "frame.columns = pd.MultiIndex.from_product([range(3), range(20)])\n"
        'st.table(frame, sparsify="columns")',
    )
