# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A snapshot the server sends during a run, when its log cannot hold the
run's operations (a large element): `session_socket` gives the messages of
what it changed, as the browser shows it, so the tools that read a run in
Streamlit's protocol, `compat/run_e2e.py` among them, see the whole page."""

import asyncio
import sys

import pytest
import session_socket
from server_utils import free_port, server

from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

pytest.importorskip("websockets")

# Some 4 MB of table, beyond the log's 2 MiB (logBytes).
APP = """\
import blitnoi as st
import pandas as pd

st.text("before")
st.dataframe(pd.DataFrame({"a": [f"{i:08d}" * 12 for i in range(40_000)]}))
st.text("after")
"""


@pytest.fixture(scope="module")
def port(tmp_path_factory):
    app = tmp_path_factory.mktemp("app") / "app.py"
    app.write_text(APP, encoding="utf-8")
    port = free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(app),
        "--server.headless", "true",
        "--server.port", str(port),
        "--server.enableXsrfProtection", "false",
    ]  # fmt: skip
    with server(command, port):
        yield port


async def run(socket) -> tuple[list[str], int]:
    """Asks for a run and returns the elements it showed, by type, and its
    status."""
    rerun = BackMsg()
    rerun.rerun_script.widget_states.SetInParent()
    await socket.send(rerun.SerializeToString())
    shown = []
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(socket.recv(), timeout=60))
        kind = message.WhichOneof("type")
        if kind == "delta" and message.delta.WhichOneof("type") == "new_element":
            shown.append(message.delta.new_element.WhichOneof("type"))
        elif kind == "script_finished":
            return shown, message.script_finished


def test_a_run_s_snapshot_gives_its_elements_and_its_end(port, monkeypatch):
    replayed = []
    replay = session_socket.SessionSocket._replay

    async def counted(self, previous, snapshot):
        replayed.append(snapshot.running)
        await replay(self, previous, snapshot)

    monkeypatch.setattr(session_socket.SessionSocket, "_replay", counted)

    async def scenario():
        async with session_socket.connect(
            f"ws://127.0.0.1:{port}/_stcore/stream",
            origin=f"http://127.0.0.1:{port}",
            max_size=None,
        ) as socket:
            # The first run inserts the table, the second keeps it.
            for _ in range(2):
                shown, status = await run(socket)
                assert shown == ["text", "dataframe", "text"]
                assert status == ForwardMsg.FINISHED_SUCCESSFULLY

    asyncio.run(scenario())
    # The server did send the table's run as a snapshot.
    assert replayed
