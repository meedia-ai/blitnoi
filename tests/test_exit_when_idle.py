# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A server that stops once it has had no session for a while
(docs/specs/speci_issue_7688.md, FR-6 and FR-7, AC 4 and 5):
`blitnoi.server.exitWhenIdle` counts from the server's start and from its
last session's end; without it, the server runs until interrupted."""

import asyncio
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
import session_socket

websockets = session_socket.websockets_module(pytest.importorskip("websockets"))

BLITNOI = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true"]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def app(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as bn\nbn.write('hello')\n", encoding="utf-8")
    return script


def serve(script, *flags: str):
    port = free_port()
    process = subprocess.Popen(
        [*BLITNOI, str(script), "--server.port", str(port), *flags],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 30
    while True:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
        except OSError:
            if process.poll() is not None:
                raise AssertionError(process.stderr.read().decode()) from None
            if time.monotonic() > deadline:
                process.terminate()
                raise
            time.sleep(0.1)
        else:
            return process, port


def stop(process) -> None:
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=10)


def connect(port: int):
    return websockets.connect(
        f"ws://127.0.0.1:{port}/_stcore/stream",
        subprotocols=["streamlit"],
        origin=f"http://127.0.0.1:{port}",
    )


def test_a_server_without_a_viewer_stops_after_the_idle_time(app):
    process, _port = serve(app, "--blitnoi.server.exitWhenIdle", "1")
    try:
        assert process.wait(timeout=15) == 0
        message = process.stderr.read().decode()
    finally:
        stop(process)
    assert "no session for 1 seconds" in message
    assert "blitnoi.server.exitWhenIdle" in message


def test_a_session_keeps_the_server_up_until_it_ends(app):
    process, port = serve(
        app,
        "--blitnoi.server.exitWhenIdle",
        "1",
        "--blitnoi.sessions.disconnectedTtl",
        "0",
    )

    async def hold_a_session() -> None:
        async with connect(port):
            # The session is alive while its browser is: past the idle
            # time, the server is still there.
            await asyncio.sleep(2.5)
            assert process.poll() is None
            urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")

    try:
        asyncio.run(hold_a_session())
        # Once the session ended, the count starts again.
        assert process.wait(timeout=15) == 0
    finally:
        stop(process)


def test_without_the_option_the_server_stays(app):
    process, port = serve(app)
    try:
        time.sleep(2)
        assert process.poll() is None
        urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
    finally:
        stop(process)


def test_a_negative_value_stops_the_server_at_startup(app):
    port = free_port()
    process = subprocess.Popen(
        [
            *BLITNOI,
            str(app),
            "--server.port",
            str(port),
            "--blitnoi.server.exitWhenIdle",
            "-1",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        assert process.wait(timeout=30) != 0
        message = process.stderr.read().decode()
    finally:
        stop(process)
    assert "blitnoi.server.exitWhenIdle" in message
