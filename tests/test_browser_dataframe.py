# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The local runtime serves lazy dataframe chunks as the server's resolver does."""

import os
import subprocess
import sys


def test_browser_runtime_serves_lazy_chunks_with_revision_checks(tmp_path):
    driver = tmp_path / "driver.py"
    driver.write_text(
        """
import numpy as np
import pyarrow as pa
from blitnoi import _browser, _lazy_dataframe as lazy
from blitnoi.proto.BackMsg_pb2 import BackendOperationRequest
from blitnoi.proto.Dataframe_pb2 import SortState
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

session = _browser.Session("app.py", lambda _: None)
emitted = []
session._send = emitted.append

def ask(source_id, offset, limit, sort=None):
    request = BackendOperationRequest(request_id="r%d" % len(emitted))
    chunk = request.dataframe_chunk
    chunk.source_id, chunk.offset, chunk.limit = source_id, offset, limit
    if sort is not None:
        chunk.sort.column = sort[0]
        chunk.sort.direction = SortState.DESCENDING if sort[1] else SortState.ASCENDING
    session._backend_operation(request)
    response = emitted[-1].backend_operation_response
    assert response.request_id == request.request_id
    return response

def rows(response):
    return pa.ipc.open_stream(response.dataframe_chunk.arrow_data.data).read_all()["n"].to_pylist()

values = np.arange(3000)
versioned = lazy.source_manager.register_source(
    lazy.InMemoryDataframeSource(pa.table({"n": values})), session.id, "[0, 0]")
response = ask(versioned, 1000, 3)
assert not response.error_msg, response.error_msg
assert response.dataframe_chunk.source_id == versioned
assert response.dataframe_chunk.offset == 1000
assert rows(response) == [1000, 1001, 1002]
assert rows(ask(versioned, 0, 2, ("n", True))) == [2999, 2998]
# The server's bounds apply: no oversized or empty selection.
assert ask(versioned, 0, 0).error_msg == "invalid_selection"
assert ask(versioned, 0, 10001).error_msg == "invalid_selection"
assert ask(versioned, 0, 1, ("absent", False)).error_msg == "invalid_selection"
# A mutated borrowed buffer is refused rather than served under the old id.
values[5] = -1
assert ask(versioned, 0, 3).error_msg == "dataframe_revision_changed"
# Another session's source, or a forgotten one, is unavailable.
assert ask("unknown", 0, 3).error_msg == "dataframe_source_unavailable"
other = lazy.source_manager.register_source(
    lazy.InMemoryDataframeSource(pa.table({"n": [1]})), "other", "[0, 0]")
assert ask(other, 0, 3).error_msg == "dataframe_source_unavailable"

# An unversioned external source is read as its author serves it, in bounds.
class Rows:
    def __init__(self, table):
        self._table = table
    row_count = property(lambda self: self._table.num_rows)
    schema = property(lambda self: self._table.schema)
    sortable = True
    access_mode = lazy.AccessMode.RANDOM_ACCESS
    def load_rows(self, offset, limit, *, sort=None):
        return self._table.slice(offset, limit)

external = lazy.source_manager.register_source(Rows(pa.table({"n": [7, 8, 9]})), session.id, "[0, 1]")
assert rows(ask(external, 1, 5)) == [8, 9]
assert rows(ask(external, 10, 5)) == []
# One its author versions is verified like in-memory data.
class Versioned(Rows):
    def revision(self):
        return b"v1"
declared = lazy.source_manager.register_source(Versioned(pa.table({"n": [4, 5]})), session.id, "[0, 2]")
assert declared == lazy.revision_source_id(session.id, "[0, 2]", b"v1", 1000)
assert rows(ask(declared, 0, 5)) == [4, 5]
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(driver)],
        env={**os.environ, "BLITNOI_BROWSER": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
