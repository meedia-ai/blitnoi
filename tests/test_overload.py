# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A server that cannot keep up turns new sessions away, and keeps serving
the sessions under way (docs/specs/overload.md): its admission on the session
protocol's `/_blitnoi/session`, which `session_socket.connect` speaks."""

import asyncio
import os
import sys
import urllib.request
import uuid

import pytest
import session_socket
import websockets
from server_utils import free_port, server

from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

# The server, run as the other tests run it: the console script is not on
# the path of every test run.
BLITNOI = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true"]

# A run that keeps a CPU busy: one that sleeps would make way for the next.
BUSY_APP = """\
import time

import blitnoi as st

end = time.monotonic() + 0.4
while time.monotonic() < end:
    pass
st.title("Busy")
"""
SMALL_APP = """\
import blitnoi as st

st.title("Small")
"""


def command(app, port, *options):
    return [
        *BLITNOI, str(app),
        "--server.port", str(port),
        "--server.enableXsrfProtection", "false",
        *options,
    ]  # fmt: skip


def connect(port, session_id=None):
    protocols = ["streamlit"] if session_id is None else ["streamlit", "x", session_id]
    return session_socket.connect(
        f"ws://127.0.0.1:{port}/_stcore/stream",
        subprotocols=protocols,
        origin=f"http://127.0.0.1:{port}",
    )


async def ask_for_a_run(socket) -> None:
    """As the browser does once connected: without it, no script runs."""
    rerun = BackMsg()
    rerun.rerun_script.SetInParent()
    await socket.send(rerun.SerializeToString())


async def session_id_of(socket) -> str:
    """The id the server gives the session, in its first message."""
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(socket.recv(), timeout=30))
        if message.WhichOneof("type") == "new_session":
            return message.new_session.initialize.session_id


def metrics(port) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/metrics") as answer:
        return answer.read().decode()


async def refusal(port):
    """How the server refuses the next session, or None while it takes it."""
    try:
        async with connect(port):
            return None
    except websockets.exceptions.InvalidStatus as refused:
        return refused.response


async def sessions_are_refused_while_runs_wait(port):
    # Two sessions, whose runs take turns: the second waits for the first.
    async with connect(port) as first, connect(port) as second:
        for socket in (first, second):
            await ask_for_a_run(socket)
        deadline = asyncio.get_running_loop().time() + 10
        while asyncio.get_running_loop().time() < deadline:
            response = await refusal(port)
            if response is not None:
                assert response.status_code == 503
                assert response.headers["Retry-After"] == "1"
                return
            await asyncio.sleep(0.05)
        pytest.fail("no session was refused while runs waited")


def test_a_new_session_waits_outside_while_runs_wait(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(BUSY_APP, encoding="utf-8")
    port = free_port()
    # One run at a time, which free-threaded Python does not otherwise hold to.
    env = {**os.environ, "BLITNOI_MAX_CONCURRENT_RUNS": "1"}
    options = ("--blitnoi.overload.maxWait", "0.05")
    with server(command(app, port, *options), port, env=env):
        asyncio.run(sessions_are_refused_while_runs_wait(port))

        # Once the runs are over, the next browser is let in.
        async def again():
            for _ in range(100):
                if await refusal(port) is None:
                    return
                await asyncio.sleep(0.1)
            pytest.fail("sessions were still refused once the runs were over")

        asyncio.run(again())
        assert "blitnoi_overloaded" in metrics(port)
        assert "blitnoi_refused_sessions_total" in metrics(port)


async def the_session_it_holds_comes_back(port):
    async with connect(port) as first:
        await ask_for_a_run(first)
        session_id = await session_id_of(first)
        response = await refusal(port)
        assert response is not None, "a second session was taken"
        assert response.status_code == 503
        assert "blitnoi_overloaded 1" in metrics(port)
        assert "blitnoi_refused_sessions_total 1" in metrics(port)
    # The browser of the session the server holds is let back in, where a
    # new one is not: the session stays while no browser is connected.
    assert (await refusal(port)) is not None
    # Nor is one that names a session the server does not hold, with a
    # ticket of its own: it cannot prove the session, and waits no turn.
    with pytest.raises(websockets.exceptions.InvalidStatus) as refused:
        async with websockets.connect(
            f"ws://127.0.0.1:{port}/_blitnoi/session",
            subprotocols=[
                "blitnoi.session.v1",
                "x",
                f"s1.{uuid.uuid4()}",
                "ticket",
                "tab",
            ],
            origin=f"http://127.0.0.1:{port}",
        ):
            pytest.fail("a session the server does not hold was let in")
    assert refused.value.response.status_code == 401
    async with connect(port, session_id) as again:
        await ask_for_a_run(again)
        assert await session_id_of(again) == session_id


def test_the_session_the_server_holds_is_let_back_in(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(SMALL_APP, encoding="utf-8")
    port = free_port()
    with server(command(app, port, "--blitnoi.overload.maxSessions", "1"), port):
        asyncio.run(the_session_it_holds_comes_back(port))


async def a_burst_takes_one_session(port):
    done = asyncio.Event()

    async def try_to_connect():
        try:
            async with connect(port):
                # Held open, so that each accepted browser keeps its session.
                await done.wait()
        except websockets.exceptions.InvalidStatus as refused:
            status = refused.response.status_code
        else:
            return True
        assert status == 503
        return False

    attempts = [asyncio.create_task(try_to_connect()) for _ in range(30)]
    # Refused browsers are done at once; accepted ones wait for `done`.
    deadline = asyncio.get_running_loop().time() + 10
    while asyncio.get_running_loop().time() < deadline:
        if sum(task.done() for task in attempts) == len(attempts) - 1:
            break
        await asyncio.sleep(0.05)
    done.set()
    accepted = await asyncio.gather(*attempts)
    assert sum(accepted) == 1


def test_a_burst_of_browsers_stays_within_max_sessions(tmp_path):
    # Each place is taken as the browser is let in, before its session is
    # connected: the browsers of a burst cannot all see room for themselves.
    app = tmp_path / "app.py"
    app.write_text(SMALL_APP, encoding="utf-8")
    port = free_port()
    with server(command(app, port, "--blitnoi.overload.maxSessions", "1"), port):
        asyncio.run(a_burst_takes_one_session(port))


def test_nothing_is_refused_by_default(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(BUSY_APP, encoding="utf-8")
    port = free_port()
    with server(command(app, port), port):

        async def five_sessions():
            async with (
                connect(port) as first,
                connect(port) as second,
                connect(port) as third,
                connect(port) as fourth,
            ):
                for socket in (first, second, third, fourth):
                    await ask_for_a_run(socket)
                assert await refusal(port) is None
            assert "blitnoi_overloaded" not in metrics(port)

        asyncio.run(five_sessions())
