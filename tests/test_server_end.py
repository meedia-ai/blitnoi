# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""How `blitnoi run` takes the socket of a port the system chose, and how
it ends while a script is still running."""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
import session_socket

from blitnoi import _blitnoi
from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

websockets = session_socket.websockets_module(pytest.importorskip("websockets"))

_BLITNOI_RUN = [sys.executable, "-m", "blitnoi", "run"]


def _start(app: Path, ready: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [*_BLITNOI_RUN, str(app), "--server.port", "0", "--server.headless", "true"],
        cwd=app.parent,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env={**os.environ, "STREAMLIT_BLITNOI_GATEWAY_READY_FILE": str(ready)},
    )


def _port(process: subprocess.Popen[bytes], ready: Path) -> int:
    deadline = time.monotonic() + 60
    while not ready.exists():
        if process.poll() is not None or time.monotonic() > deadline:
            process.kill()
            pytest.fail(f"no ready file:\n{process.stderr.read().decode()}")
        time.sleep(0.1)
    return int(json.loads(ready.read_text(encoding="utf-8"))["port"])


def test_the_server_serves_on_the_socket_it_was_handed(tmp_path):
    app = tmp_path / "app.py"
    app.write_text("import blitnoi as bn\nbn.text('hello')\n", encoding="utf-8")
    ready = tmp_path / "ready.json"
    process = _start(app, ready)
    try:
        port = _port(process, ready)
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/_stcore/health", timeout=5
        ) as response:
            assert response.status == 200
    finally:
        process.terminate()
        process.wait(timeout=30)
        process.stderr.close()


@pytest.mark.skipif(sys.platform != "linux", reason="SO_ACCEPTCONN")
def test_a_socket_that_does_not_listen_is_refused_and_closed():
    unbound = socket.socket()
    descriptor = unbound.fileno()
    with pytest.raises(OSError, match=r"does not listen|not a stream"):
        _blitnoi.run("app.py", ".", "127.0.0.1:0", listener=unbound)
    # The socket gave its descriptor up, and the refusal closed it.
    assert unbound.fileno() == -1
    with pytest.raises(OSError, match="Bad file descriptor"):
        os.fstat(descriptor)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_a_script_that_ignores_the_stop_does_not_hold_up_the_exit(tmp_path):
    app = tmp_path / "app.py"
    # A call that never returns to Python, where an interruption would land.
    app.write_text(
        "import time\nimport blitnoi as bn\nbn.text('started')\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    ready = tmp_path / "ready.json"
    process = _start(app, ready)
    try:
        port = _port(process, ready)

        async def start_the_run() -> None:
            async with websockets.connect(
                f"ws://127.0.0.1:{port}/_stcore/stream",
                subprotocols=["streamlit"],
                origin=f"http://127.0.0.1:{port}",
            ) as ws:
                rerun = BackMsg()
                rerun.rerun_script.SetInParent()
                await ws.send(rerun.SerializeToString())
                while True:
                    message = ForwardMsg.FromString(
                        await asyncio.wait_for(ws.recv(), 30)
                    )
                    if (
                        message.HasField("delta")
                        and message.delta.new_element.text.body == "started"
                    ):
                        return

        asyncio.run(start_the_run())
        stopped = time.monotonic()
        process.send_signal(signal.SIGTERM)
        # The sessions get five seconds, the runs left two more: well
        # before the script's sleep is over.
        assert process.wait(timeout=30) == 0
        assert time.monotonic() - stopped < 20
        assert "still running when Blitnoï stopped" in process.stderr.read().decode()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stderr.close()
