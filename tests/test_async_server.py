# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Native awaits through the server's actual WebSocket interruption path."""

import asyncio
import sys
import time

import pytest
import session_socket
from server_utils import free_port, server

from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

websockets = session_socket.websockets_module(pytest.importorskip("websockets"))


async def receive_run(ws) -> list:
    """The page once the script has finished: (delta path, delta) pairs, in
    page order, for its elements and blocks.

    As in the browser, a delta replaces the one already at its path
    (Streamlit sometimes sends a placeholder first, depending on when its
    queue is flushed), and only the deltas of the last run stay: a run can
    be interrupted, or end early for st.rerun().
    """
    deltas = {}
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
        kind = message.WhichOneof("type")
        if kind == "new_session":
            deltas = {}
        elif kind == "delta":
            deltas[tuple(message.metadata.delta_path)] = message.delta
        elif (
            kind == "script_finished"
            and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
        ):
            return sorted(deltas.items())


@pytest.mark.parametrize("entrypoint", ["script", "callback", "fragment", "stream"])
def test_browser_rerun_wakes_pending_await(tmp_path, entrypoint):
    script = """import asyncio
import blitnoi as bn
bn.session_state.n = bn.session_state.get('n', 0) + 1
async def wait():
    bn.text('waiting')
    await asyncio.sleep(30)
if bn.session_state.n > 1:
    bn.text('ready')
else:
"""
    if entrypoint == "script":
        script += "    await wait()\n"
    elif entrypoint == "fragment":
        script += "    bn.fragment(wait)()\n"
    elif entrypoint == "stream":
        script += """    async def chunks():
        yield 'first'
        await wait()
    await bn.write_stream(chunks())
"""
    else:
        script = """import asyncio
import blitnoi as bn
async def wait():
    bn.text('waiting')
    await asyncio.sleep(30)
bn.button('Wait', on_click=wait)
bn.text('ready')
"""
    app = tmp_path / "app.py"
    app.write_text(script, encoding="utf-8")
    port = free_port()

    async def flow():
        async with websockets.connect(
            f"ws://127.0.0.1:{port}/_stcore/stream",
            subprotocols=["streamlit"],
            origin=f"http://127.0.0.1:{port}",
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            if entrypoint == "callback":
                first = await receive_run(ws)
                button = next(
                    delta.new_element.button
                    for _, delta in first
                    if delta.HasField("new_element")
                    and delta.new_element.HasField("button")
                )
                state = rerun.rerun_script.widget_states.widgets.add()
                state.id = button.id
                state.trigger_value = True
                await ws.send(rerun.SerializeToString())
                rerun.rerun_script.widget_states.widgets.clear()
            while True:
                message = ForwardMsg.FromString(await asyncio.wait_for(ws.recv(), 5))
                if (
                    message.HasField("delta")
                    and message.delta.HasField("new_element")
                    and message.delta.new_element.HasField("text")
                    and message.delta.new_element.text.body == "waiting"
                ):
                    break
            started = time.monotonic()
            await ws.send(rerun.SerializeToString())
            result = await asyncio.wait_for(receive_run(ws), 2)
            elapsed = time.monotonic() - started
            assert elapsed < 0.5
            assert any(
                delta.HasField("new_element")
                and delta.new_element.HasField("text")
                and delta.new_element.text.body == "ready"
                for _, delta in result
            )
            assert not any(
                delta.HasField("new_element")
                and delta.new_element.HasField("exception")
                for _, delta in result
            )

    with server(
        [
            sys.executable,
            "-m",
            "blitnoi",
            "run",
            str(app),
            "--server.headless=true",
            "--server.port",
            str(port),
        ],
        port,
    ):
        asyncio.run(flow())


@pytest.mark.skipif(sys.platform == "win32", reason="SIGINT and SIGTERM")
@pytest.mark.parametrize("signal_name", ["SIGINT", "SIGTERM"])
def test_server_shutdown_drains_async_sessions(tmp_path, signal_name):
    import signal

    closed = tmp_path / "generator-closed"
    app = tmp_path / "app.py"
    app.write_text(
        "import asyncio\nimport blitnoi as bn\nfrom pathlib import Path\n"
        "async def source():\n"
        "    try: yield 1\n"
        f'    finally: Path({str(closed)!r}).write_text("closed")\n'
        "bn.session_state.source = source()\n"
        "await bn.session_state.source.__anext__()\n"
        "bn.text('waiting')\n"
        "await asyncio.sleep(30)\n",
        encoding="utf-8",
    )
    port = free_port()

    async def flow(process):
        async with websockets.connect(
            f"ws://127.0.0.1:{port}/_stcore/stream",
            subprotocols=["streamlit"],
            origin=f"http://127.0.0.1:{port}",
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            while True:
                message = ForwardMsg.FromString(await asyncio.wait_for(ws.recv(), 5))
                if (
                    message.HasField("delta")
                    and message.delta.HasField("new_element")
                    and message.delta.new_element.HasField("text")
                ):
                    break
            process.send_signal(getattr(signal, signal_name))
            await asyncio.to_thread(process.wait, 5)
            assert closed.read_text(encoding="utf-8") == "closed"
            assert process.returncode == 0, process.stderr.read().decode()

    with server(
        [
            sys.executable,
            "-m",
            "blitnoi",
            "run",
            str(app),
            "--server.headless=true",
            "--server.port",
            str(port),
        ],
        port,
    ) as process:
        asyncio.run(flow(process))
