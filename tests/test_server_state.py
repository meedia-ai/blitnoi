# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""bn.ext.server_state (docs/specs/speci_issue_10067.md, step 1): the
mapping, who follows its keys, and the reruns a change asks for, then the
same against a server, with sessions of their own."""

import asyncio
import contextlib
import json
import sys
import threading
import time
import urllib.request

import pytest
import session_socket
import websockets as _websockets
from server_utils import free_port, receive_run
from server_utils import server as _server

import blitnoi as bn
from blitnoi import _blitnoi, _config, _server_state
from blitnoi._state import RunContext, SessionState, set_current
from blitnoi.errors import StreamlitAPIException
from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg
from blitnoi.testing.v1 import AppTest

websockets = session_socket.websockets_module(_websockets)

serve = (
    _server if hasattr(_server, "__wrapped__") else contextlib.contextmanager(_server)
)
state = bn.ext.server_state


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    calls = []
    monkeypatch.setattr(
        _blitnoi, "rerun_sessions", lambda targets, interval: calls.append(targets)
    )
    monkeypatch.setattr(
        _blitnoi,
        "rerun_all_sessions",
        lambda user, caller, interval: calls.append(("all", user, caller)),
    )
    state._reset()
    yield calls
    state._reset()
    set_current(None)
    _config._reset()


def run_of(session_id, read, fragment_id=None, fragment_ids=None, complete=True):
    """A run of a session that calls `read`, from a fragment or not."""
    context = RunContext(SessionState(), "hash", session_id=session_id)
    context.fragment_id = fragment_id
    set_current(context)
    try:
        read()
    finally:
        set_current(None)
    _server_state.finish_run(context, fragment_ids, complete=complete)


def write_from(session_id, change):
    context = RunContext(SessionState(), "hash", session_id=session_id)
    set_current(context)
    try:
        change()
    finally:
        set_current(None)


def test_a_mapping_with_attributes():
    state["a"] = 1
    state.b = 2

    assert (state["a"], state.b, state.get("c", 3)) == (1, 2, 3)
    assert "a" in state
    assert sorted(state) == ["a", "b"]
    assert len(state) == 2
    assert state.setdefault("a", 9) == 1
    del state.a
    assert "a" not in state
    with pytest.raises(AttributeError):
        state.missing  # noqa: B018
    with pytest.raises(StreamlitAPIException) as info:
        state[1] = "x"
    assert info.value.error_id == "server-state-key-invalid"


def test_changes_rerun_the_followers_but_the_writer(fresh):
    state["n"] = 0
    run_of("A", lambda: state["n"])
    run_of("B", lambda: state.n)
    run_of("C", lambda: None)

    write_from("A", lambda: state.__setitem__("n", 1))

    assert fresh == [[("B", None)]]


def test_fragments_rerun_alone(fresh):
    state["n"] = 0
    run_of("B", lambda: state["n"], fragment_id="f1")
    run_of("P", lambda: state["n"], fragment_id="f1")
    run_of("P", lambda: state["n"], fragment_ids=None)

    state["n"] = 1

    assert sorted(fresh[0]) == [("B", ["f1"]), ("P", None)]


def test_equal_values_and_no_rerun_notify_nobody(fresh):
    state["n"] = 1
    run_of("B", lambda: state["n"])

    state["n"] = 1
    with state.no_rerun():
        state["n"] = 2
    assert fresh == []

    state.notify("n")
    assert fresh == [[("B", None)]]


def test_the_latest_run_decides_what_a_session_follows(fresh):
    state["n"] = state["m"] = 0
    run_of("B", lambda: state["n"])
    run_of("B", lambda: state["m"])
    state["n"] = 1
    assert fresh == []

    # A run that a newer one stopped keeps what the session followed.
    run_of("B", lambda: None, complete=False)
    state["m"] = 1
    assert fresh == [[("B", None)]]


def test_keys_that_come_and_go_rerun_those_that_list_them(fresh):
    run_of("B", lambda: list(state))

    state["new"] = 1
    del state["new"]

    assert fresh == [[("B", None)], [("B", None)]]


def test_keys_expire(fresh):
    run_of("B", lambda: state.get("k"))

    state.set("k", "v", ttl=0.05)
    time.sleep(0.2)

    assert "k" not in state
    assert fresh[-1] == [("B", None)]


def test_a_timer_that_fired_late_leaves_a_renewed_value_alone(fresh):
    """The expiry of the old value waits for the guard while the key is set
    again, without a ttl: the new value stays."""
    backend = state._backend
    state.set("k", "old", ttl=0.01)
    with backend._guard:
        time.sleep(0.1)  # the timer has fired, and waits here
        state.set("k", "new")
    time.sleep(0.1)

    assert state["k"] == "new"


def test_locks_hold_per_key():
    with state.lock("n"), state.lock("n"):
        state["n"] = 1

    assert state["n"] == 1


def test_locks_make_read_modify_write_exact():
    state["n"] = 0

    def add():
        for _ in range(100):
            with state.lock("n"):
                state["n"] += 1

    threads = [threading.Thread(target=add) for _ in range(50)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert state["n"] == 5000


def test_locks_give_up_after_their_timeout():
    held, done = threading.Event(), threading.Event()

    def hold():
        with state.lock("n"):
            held.set()
            done.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(5)
    try:
        with pytest.raises(StreamlitAPIException) as info, state.lock("n", timeout=0.1):
            pass
    finally:
        done.set()
        thread.join()

    assert info.value.error_id == "server-state-lock-timeout"


def test_a_lost_lease_is_reported_to_the_holder(caplog):
    import logging

    class _Store:
        location = "redis://fake"

        def __init__(self):
            self.renewals = 0

        def acquire(self, key, token, lease_ms):
            return True

        def renew(self, key, token, lease_ms):
            # The lease expired, and the key is another replica's now.
            self.renewals += 1
            return False

        def release(self, key, token):
            pass

    store = _Store()
    backend = _server_state._Redis.__new__(_server_state._Redis)
    backend._store = store
    backend._lock_timeout = 0.3
    backend._held = threading.local()
    backend._guard = threading.Lock()
    backend._down = False
    with (
        caplog.at_level(logging.WARNING, logger="blitnoi._server_state"),
        backend.lock("seats", None),
    ):
        time.sleep(0.6)

    assert store.renewals == 1  # the renewer ended with the lease
    assert "The lock 'seats' was lost" in caplog.text


def test_request_rerun_reaches_every_session_but_the_caller(fresh):
    bn.ext.request_rerun()
    write_from("A", bn.ext.request_rerun)

    assert fresh == [("all", None, None), ("all", None, "A")]


def test_request_rerun_of_a_key_reaches_its_followers(fresh):
    run_of("B", lambda: state.get("k"))

    bn.ext.request_rerun(key="k")

    assert fresh == [[("B", None)]]


def test_request_rerun_of_a_user_needs_authentication(fresh, monkeypatch):
    with pytest.raises(StreamlitAPIException) as info:
        bn.ext.request_rerun(user="ada@example.com")
    assert info.value.error_id == "server-state-user-unknown"

    monkeypatch.setattr(_server_state, "_authentication_configured", lambda: True)
    bn.ext.request_rerun(user="ada@example.com")
    assert fresh == [("all", "ada@example.com", None)]

    with pytest.raises(StreamlitAPIException) as info:
        bn.ext.request_rerun(user="ada@example.com", key="k")
    assert info.value.error_id == "server-state-request-invalid"


def test_forgotten_sessions_rerun_no_more(fresh):
    run_of("B", lambda: state.get("n"))
    _server_state.forget_session("B")

    state["n"] = 1

    assert fresh == []


def test_app_tests_read_the_process_s_state(fresh):
    state["greeting"] = "hello"

    at = AppTest.from_string(
        "import blitnoi as bn\nbn.write(bn.ext.server_state['greeting'])\n"
    ).run()
    state["greeting"] = "hi"
    at.run()

    assert at.markdown[0].value == "hi"
    assert fresh == []


# Against a server: sessions of their own, over WebSockets.

SCRIPT = """
import blitnoi as bn

state = bn.ext.server_state
params = bn.query_params
if params.get("bump"):
    with state.lock("n"):
        for _ in range(int(params.get("times", "1"))):
            state["n"] = state.get("n", 0) + 1
watch = params.get("watch", "page")
if watch == "fragment":
    @bn.fragment
    def shown():
        bn.write(f"n={state.get('n', 0)}")

    shown()
    bn.write("outside")
elif watch == "page":
    bn.write(f"n={state.get('n', 0)}")
else:
    bn.write("not watching")
"""


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.undo()
    script = tmp_path / "app.py"
    script.write_text(SCRIPT, encoding="utf-8")
    port = free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(script),
        "--server.port", str(port), "--server.headless", "true",
    ]  # fmt: skip
    with serve(command, port):
        yield port


async def session(port, query):
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    ws = await websockets.connect(
        url, subprotocols=["streamlit"], origin=f"http://127.0.0.1:{port}"
    )
    rerun = BackMsg()
    rerun.rerun_script.SetInParent()
    rerun.rerun_script.query_string = query
    await ws.send(rerun.SerializeToString())
    return ws, await receive_run(ws)


def texts(page):
    """The texts the page shows, without its containers."""
    return [
        delta.new_element.markdown.body
        for _, delta in page
        if delta.new_element.WhichOneof("type") == "markdown"
    ]


async def next_run(ws, timeout=5):
    """The next run's elements and how it finished."""
    deltas = {}
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=timeout))
        kind = message.WhichOneof("type")
        if kind == "new_session":
            deltas = {}
        elif kind == "delta":
            deltas[tuple(message.metadata.delta_path)] = message.delta
        elif (
            kind == "script_finished"
            and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
        ):
            return sorted(deltas.items()), message.script_finished


async def quiet(ws, seconds=1.0):
    """Whether the session starts no run for a while: what a run sends after
    it finished, such as its status, is not one."""
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=left)
        except TimeoutError:
            return True
        message = ForwardMsg()
        message.ParseFromString(raw)
        if message.WhichOneof("type") == "new_session":
            return False
    return True


def test_a_change_reruns_the_sessions_that_show_it(app):
    async def scenario():
        follower, page = await session(app, "watch=page")
        assert texts(page) == ["n=0"]
        bystander, _ = await session(app, "watch=no")
        writer, _ = await session(app, "bump=1&watch=no")

        started = time.monotonic()
        page, _ = await next_run(follower)
        assert texts(page) == ["n=1"]
        assert time.monotonic() - started < 2
        assert await quiet(bystander)
        assert await quiet(writer, 0.3)
        for ws in (follower, bystander, writer):
            await ws.close()

    asyncio.run(scenario())


def test_a_fragment_that_shows_it_reruns_alone(app):
    async def scenario():
        follower, page = await session(app, "watch=fragment")
        assert texts(page) == ["n=0", "outside"]
        writer, _ = await session(app, "bump=1&watch=no")

        page, finished = await next_run(follower)

        assert finished == ForwardMsg.FINISHED_FRAGMENT_RUN_SUCCESSFULLY
        assert "n=1" in texts(page)
        assert "outside" not in texts(page)
        for ws in (follower, writer):
            await ws.close()

    asyncio.run(scenario())


def test_bursts_rerun_at_most_once_per_interval(app):
    async def scenario():
        follower, _ = await session(app, "watch=page")
        writer, _ = await session(app, "bump=1&times=1000&watch=no")

        runs = []
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            try:
                page, _ = await next_run(follower, timeout=deadline - time.monotonic())
            except TimeoutError:
                break
            runs.append(texts(page))

        assert 1 <= len(runs) <= 1 / 0.1 + 1
        assert runs[-1] == ["n=1000"]
        for ws in (follower, writer):
            await ws.close()

    asyncio.run(scenario())


# From an st.App route (FR-8, FR-12).

MAIN = """
import blitnoi as bn

bn.write(f"alert={bn.ext.server_state.get('alert', 'none')}")
"""

LAUNCHER = """
from starlette.responses import JSONResponse
from starlette.routing import Route

import blitnoi as bn


async def alert(request):
    bn.ext.server_state["alert"] = (await request.json())["message"]
    return JSONResponse({"ok": True})


async def rerun(request):
    bn.ext.request_rerun()
    return JSONResponse({"ok": True})


app = bn.App(
    "main.py",
    routes=[
        Route("/api/alert", alert, methods=["POST"]),
        Route("/api/rerun", rerun, methods=["POST"]),
    ],
)
"""


@pytest.fixture
def launched(tmp_path, monkeypatch):
    monkeypatch.undo()
    (tmp_path / "main.py").write_text(MAIN, encoding="utf-8")
    launcher = tmp_path / "launcher.py"
    launcher.write_text(LAUNCHER, encoding="utf-8")
    port = free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(launcher),
        "--server.port", str(port), "--server.headless", "true",
    ]  # fmt: skip
    with serve(command, port):
        yield port


def post(port, path, payload):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())


def test_a_route_that_changes_state_reruns_its_followers(launched):
    async def scenario():
        follower, page = await session(launched, "")
        assert texts(page) == ["alert=none"]

        assert await asyncio.to_thread(
            post, launched, "/api/alert", {"message": "fire"}
        ) == {"ok": True}
        page, _ = await next_run(follower)

        assert texts(page) == ["alert=fire"]
        await follower.close()

    asyncio.run(scenario())


def test_a_route_reruns_every_session(launched):
    async def scenario():
        first, _ = await session(launched, "")
        second, _ = await session(launched, "")

        await asyncio.to_thread(post, launched, "/api/rerun", {})

        for ws in (first, second):
            page, _ = await next_run(ws)
            assert texts(page) == ["alert=none"]
            await ws.close()

    asyncio.run(scenario())
