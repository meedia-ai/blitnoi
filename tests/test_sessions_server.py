# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Durable sessions on a running server (docs/specs/speci_issue_6602.md, §8),
over Blitnoï's session protocol: a session that goes to the store as a
checkpoint, and comes back from it after a disconnection and after a
restart; one that another viewer or another version of the app cannot
resume; a tampered checkpoint that is never unpickled; the metrics.

A browser comes back by its session's ID with the ticket and the tab its
Welcome gave (S-32): `session_socket.connect` names them for a session this
process saw. A session restored from its checkpoint runs again by itself,
its first run after the resume; one taken back from memory waits for the
browser's."""

import asyncio
import os
import pickle
import sys
import time
import urllib.request
from pathlib import Path

import pytest
import session_socket
import websockets
from server_utils import free_port, server

from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

BLITNOI = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true"]
SIGNING_KEY = "k" * 40
# Where a checkpoint is in the store: its head, which names its data.
HEAD, DATA = "session-v1-head", "session-v1-data"

APP = """\
import os

import blitnoi as st

st.ext.sessions.exclude("conn")
had_unpicklable = "unpicklable" in st.session_state
if "set" in st.query_params:
    st.session_state.count = int(st.query_params["set"])
    del st.query_params["set"]
st.session_state.setdefault("count", 0)
st.session_state.setdefault("conn", "live")
if "unpicklable" not in st.session_state:
    st.session_state.unpicklable = lambda: None


@st.ext.sessions.on_resume
def rebuild():
    st.session_state.conn = "rebuilt"
    if os.environ.get("MARKER"):
        open(os.environ["MARKER"], "a").write("resumed\\n")


st.text(
    f"count={st.session_state.count} conn={st.session_state.conn} "
    f"resumed={st.ext.sessions.resumed} "
    f"unpicklable={had_unpicklable}"
)
"""


def command(app: Path, port: int, *options: str) -> list[str]:
    return [
        *BLITNOI, str(app),
        "--server.port", str(port),
        "--server.enableXsrfProtection", "false",
        "--blitnoi.sessions.backend", "store",
        "--blitnoi.sessions.namespace", "tests",
        *options,
    ]  # fmt: skip


def environment(store: Path, **more: str) -> dict[str, str]:
    """The sensitive options come from the environment, never from a flag."""
    store.mkdir(exist_ok=True)
    return {
        **os.environ,
        "STREAMLIT_BLITNOI_SESSIONS_STORE_URL": store.as_uri(),
        "STREAMLIT_BLITNOI_SESSIONS_SIGNING_KEY": SIGNING_KEY,
        **more,
    }


def connect(port: int, session_id: str | None = None, headers=None):
    """A browser's connection, that comes back to `session_id` if given."""
    protocols = ["streamlit"] if session_id is None else ["streamlit", "x", session_id]
    return session_socket.connect(
        f"ws://127.0.0.1:{port}/_stcore/stream",
        subprotocols=protocols,
        origin=f"http://127.0.0.1:{port}",
        additional_headers=headers,
    )


async def refused(port: int, session_id: str, headers=None) -> int:
    """The status a browser that names `session_id` is refused with: the
    session protocol does not resume a session it cannot prove, and the
    page then starts a new one."""
    with pytest.raises(websockets.exceptions.InvalidStatus) as refusal:
        async with connect(port, session_id, headers):
            pass
    return refusal.value.response.status_code


async def run(
    socket, query_string: str = "", *, ask: bool = True
) -> tuple[str, list[str]]:
    """Asks for a run, as the browser does, unless the session runs by
    itself, and returns the session's ID and the texts the run showed."""
    if ask:
        rerun = BackMsg()
        rerun.rerun_script.query_string = query_string
        rerun.rerun_script.widget_states.SetInParent()
        await socket.send(rerun.SerializeToString())
    session_id, texts, finished = "", [], False
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(socket.recv(), timeout=30))
        kind = message.WhichOneof("type")
        if kind == "new_session":
            session_id = message.new_session.initialize.session_id
            texts = []
        elif kind == "delta" and message.delta.new_element.WhichOneof("type") == "text":
            texts.append(message.delta.new_element.text.body)
        elif kind == "script_finished":
            finished = True
        elif (
            kind == "session_status_changed"
            and finished
            and not message.session_status_changed.script_is_running
        ):
            return session_id, texts


async def restored(socket) -> tuple[str, list[str]]:
    """The page of a session restored from its checkpoint, once the run it
    makes by itself is over. That run may end before the connection has its
    snapshot, which then holds its page, and no message of it follows: the
    texts are read from the page, as a browser shows it either way."""
    page = await socket.settled()
    texts = [element.text.body for element in page if element.HasField("text")]
    return socket.session_id, texts


def entries(store: Path, kind: str) -> list[Path]:
    folder = store / "blitnoi" / "tests" / kind
    return sorted(folder.iterdir()) if folder.exists() else []


def wait_for(condition, timeout: float = 15) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("timed out")
        time.sleep(0.05)


def metrics(port: int) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/metrics") as answer:
        return answer.read().decode()


def wait_for_eviction(port: int, count: int = 1) -> None:
    """The session's checkpoint in the store, and its eviction over: the
    server counts it, and frees its place, once it is written, not before."""
    wait_for(lambda: f"blitnoi_session_evictions_total {count}\n" in metrics(port))


@pytest.fixture
def app(tmp_path: Path) -> Path:
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    return script


def test_a_session_resumes_from_the_store_after_a_restart(app, tmp_path):
    store = tmp_path / "store"
    marker = tmp_path / "marker"
    port = free_port()
    env = environment(store, MARKER=str(marker))

    async def first():
        async with connect(port) as socket:
            session_id, texts = await run(socket, "set=5")
            assert texts == ["count=5 conn=live resumed=False unpicklable=False"]
            return session_id

    with server(command(app, port), port, env=env):
        session_id = asyncio.run(first())
        # Gone at once to the store, with evictAfter = 0 (AC-3).
        wait_for_eviction(port)
        assert "blitnoi_sessions_evicted 1" in metrics(port)
    assert len(entries(store, HEAD)) == 1

    async def again():
        async with connect(port, session_id) as socket:
            resumed_id, texts = await restored(socket)
            assert resumed_id == session_id
            # The excluded key and the unpicklable value stayed behind; the
            # callback rebuilt the first (AC-4, AC-5).
            assert texts == ["count=5 conn=rebuilt resumed=True unpicklable=False"]
            # resumed is True in exactly one run.
            _, texts = await run(socket)
            assert texts == ["count=5 conn=rebuilt resumed=False unpicklable=True"]

    port = free_port()
    with server(command(app, port), port, env=env):
        asyncio.run(again())
        scraped = metrics(port)
        assert 'blitnoi_session_resumes_total{source="store"} 1' in scraped
        assert 'blitnoi_session_store_bytes_total{direction="read"} 0' not in scraped
        # Gone again with its browser.
        wait_for_eviction(port)
    assert marker.read_text(encoding="utf-8") == "resumed\n"


def test_a_session_resumes_in_the_process_that_evicted_it(app, tmp_path):
    store = tmp_path / "store"
    port = free_port()

    async def scenario():
        async with connect(port) as socket:
            session_id, _ = await run(socket, "set=7")
        wait_for_eviction(port)
        async with connect(port, session_id) as socket:
            resumed_id, texts = await restored(socket)
        assert resumed_id == session_id
        assert texts == ["count=7 conn=rebuilt resumed=True unpicklable=False"]

    with server(command(app, port), port, env=environment(store)):
        asyncio.run(scenario())


def test_a_session_that_is_not_evicted_yet_comes_back_from_memory(app, tmp_path):
    store = tmp_path / "store"
    port = free_port()

    async def scenario():
        async with connect(port) as socket:
            session_id, _ = await run(socket, "set=3")
        async with connect(port, session_id) as socket:
            resumed_id, texts = await run(socket)
        assert resumed_id == session_id
        assert texts == ["count=3 conn=live resumed=False unpicklable=True"]

    options = ("--blitnoi.sessions.evictAfter", "60")
    with server(command(app, port, *options), port, env=environment(store)):
        asyncio.run(scenario())
        scraped = metrics(port)
        assert "blitnoi_session_evictions_total 0\n" in scraped
        assert "blitnoi_session_resumes_total" not in scraped


def test_a_tampered_checkpoint_is_never_unpickled(app, tmp_path):
    store = tmp_path / "store"
    port = free_port()
    created = tmp_path / "created"

    async def first():
        async with connect(port) as socket:
            session_id, _ = await run(socket, "set=9")
            return session_id

    with server(command(app, port), port, env=environment(store)):
        session_id = asyncio.run(first())
        wait_for_eviction(port)

    # A checkpoint's data replaced by a pickle whose __reduce__ creates a
    # file (AC-10); its head, signed, changed by a byte.
    class Exploit:
        def __reduce__(self):
            return (open, (str(created), "w"))

    from blitnoi import _sessions  # noqa: PLC0415

    (head,) = entries(store, HEAD)
    signed_head = head.read_bytes()
    head.write_bytes(signed_head[:-1] + bytes([signed_head[-1] ^ 1]))
    for data in entries(store, DATA):
        original = data.read_bytes()
        meta_length = _sessions._HEADER.unpack_from(original)[-1]
        kept = original[: _sessions._HEADER.size + meta_length]
        data.write_bytes(kept + pickle.dumps(Exploit()))

    async def again():
        # The head's signature does not match: refused.
        assert await refused(port, session_id) == 401
        head.write_bytes(signed_head)
        # The head is the one signed, but the data is not what it names:
        # refused before anything is unpickled.
        assert await refused(port, session_id) == 401
        async with connect(port) as socket:
            other_id, texts = await run(socket)
        assert other_id != session_id
        assert texts == ["count=0 conn=live resumed=False unpicklable=False"]

    port = free_port()
    with server(command(app, port), port, env=environment(store)):
        asyncio.run(again())
        scraped = metrics(port)
        assert 'blitnoi_session_resumes_refused_total{reason="signature"} 1' in scraped
        assert (
            'blitnoi_session_resumes_refused_total{reason="checkpoint_unavailable"} 1'
            in scraped
        )
    assert not created.exists()


def test_a_checkpoint_of_another_version_of_the_app_is_not_resumed(app, tmp_path):
    """A redeployment that changed the app (FR-9): the session protocol's
    checkpoint holds the app's page as this version built it, which another
    version does not take, whatever `resumeAcrossVersions` says."""
    store = tmp_path / "store"
    port = free_port()

    async def first():
        async with connect(port) as socket:
            session_id, _ = await run(socket, "set=4")
            return session_id

    with server(command(app, port), port, env=environment(store)):
        session_id = asyncio.run(first())
        wait_for_eviction(port)

    app.write_text(APP + "\n# changed\n", encoding="utf-8")

    async def again():
        assert await refused(port, session_id) == 401
        async with connect(port) as socket:
            _, texts = await run(socket)
        assert texts == ["count=0 conn=live resumed=False unpicklable=False"]

    port = free_port()
    with server(command(app, port), port, env=environment(store)):
        asyncio.run(again())
        assert 'blitnoi_session_resumes_refused_total{reason="version"} 1' in metrics(
            port
        )


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_a_restart_writes_the_connected_sessions_to_the_store(app, tmp_path):
    """A rolling restart: the server stops while a browser is connected, and
    the browser, which keeps the session's ID, resumes on the next one."""
    store = tmp_path / "store"
    port = free_port()
    options = ("--blitnoi.sessions.evictAfter", "600")

    async def first():
        socket = await connect(port)
        session_id, _ = await run(socket, "set=11")
        return socket, session_id

    loop = asyncio.new_event_loop()
    try:
        with server(command(app, port, *options), port, env=environment(store)):
            socket, session_id = loop.run_until_complete(first())
            assert "blitnoi_session_evictions_total 0\n" in metrics(port)
        # Stopped with the browser still there: its checkpoint is written.
        assert entries(store, DATA)
        loop.run_until_complete(socket.close())
    finally:
        loop.close()

    async def again():
        async with connect(port, session_id) as socket:
            resumed_id, texts = await restored(socket)
        assert resumed_id == session_id
        assert texts == ["count=11 conn=rebuilt resumed=True unpicklable=False"]

    port = free_port()
    with server(command(app, port, *options), port, env=environment(store)):
        asyncio.run(again())


@pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="needs a folder its owner cannot write to",
)
def test_a_short_outage_of_the_store_ends_no_session(app, tmp_path):
    """A connected session outlives the renewals the store does not answer,
    within its lease; a new browser is told to try again, not refused."""
    store = tmp_path / "store"
    port = free_port()

    def answers(mode: int) -> None:
        for folder in (store, *(p for p in store.rglob("*") if p.is_dir())):
            folder.chmod(mode)

    async def scenario():
        async with connect(port) as socket:
            session, _ = await run(socket, "set=7")
            await asyncio.to_thread(wait_for, lambda: entries(store, HEAD))
            await asyncio.to_thread(answers, 0o500)
            try:
                with pytest.raises(websockets.ConnectionClosed) as closed:
                    async with connect(port) as other:
                        await run(other)
                # The renewal at 10 s fails, and those that follow each 5 s.
                await asyncio.sleep(17)
            finally:
                await asyncio.to_thread(answers, 0o700)
            assert closed.value.rcvd.code == 1013
            again, texts = await run(socket)
            assert again == session
            assert texts[0].startswith("count=7 ")
            # Past the lease of the last renewal before the outage.
            await asyncio.sleep(28)
            assert (await run(socket))[0] == session
        async with connect(port) as other:
            assert (await run(other))[0] != session

    with server(command(app, port), port, env=environment(store)):
        asyncio.run(scenario())


def test_a_state_too_large_ends_the_session(app, tmp_path):
    store = tmp_path / "store"
    port = free_port()

    async def scenario():
        async with connect(port) as socket:
            session_id, _ = await run(socket, "set=2")
        wait_for(lambda: "blitnoi_sessions_too_large_total 1" in metrics(port))
        # Ended: nothing to resume, here or elsewhere.
        assert await refused(port, session_id) == 401
        async with connect(port) as socket:
            other_id, texts = await run(socket)
        assert other_id != session_id
        assert texts == ["count=0 conn=live resumed=False unpicklable=False"]

    options = ("--blitnoi.sessions.maxStateBytes", "10")
    with server(command(app, port, *options), port, env=environment(store)):
        asyncio.run(scenario())
        assert entries(store, DATA) == []


def test_a_wrong_configuration_stops_the_server(app, tmp_path):
    import subprocess  # noqa: PLC0415

    cases = [
        (("--blitnoi.sessions.disconnectedTtl", "-1"), "session-ttl-invalid", {}),
        (("--blitnoi.sessions.backend", "disk"), "session-backend-invalid", {}),
    ]
    for options, expected, extra in cases:
        result = subprocess.run(
            [*BLITNOI, str(app), "--server.port", str(free_port()), *options],
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, **extra},
            check=False,
        )
        assert result.returncode != 0, expected
        assert "Error:" in result.stderr, result.stderr
    # A store without a signing key, and without a URL (5849 FR-23).
    result = subprocess.run(
        [
            *BLITNOI, str(app), "--server.port", str(free_port()),
            "--blitnoi.sessions.backend", "store",
            "--blitnoi.sessions.namespace", "tests",
        ],
        capture_output=True, text=True, timeout=60, check=False,
        env={**os.environ, "STREAMLIT_BLITNOI_SESSIONS_STORE_URL": tmp_path.as_uri()},
    )  # fmt: skip
    assert "blitnoi.sessions.signingKey must be set" in result.stderr
    result = subprocess.run(
        [
            *BLITNOI, str(app), "--server.port", str(free_port()),
            "--blitnoi.sessions.backend", "store",
        ],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert "blitnoi.sessions.storeUrl is not set" in result.stderr


def test_another_viewer_cannot_resume_a_session(app, tmp_path):
    """With trusted user headers, a session resumes only for its viewer,
    even one that has its ticket; the checkpoint waits for the right one
    (AC-9)."""
    store = tmp_path / "store"
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[server]\ntrustedUserHeaders = { "X-Email" = "email" }\n', encoding="utf-8"
    )
    ada, eve = {"X-Email": "ada@example.com"}, {"X-Email": "eve@example.com"}
    port = free_port()

    async def scenario():
        async with connect(port, headers=ada) as socket:
            session_id, _ = await run(socket, "set=6")
        wait_for_eviction(port)
        assert await refused(port, session_id, eve) == 401
        async with connect(port, session_id, ada) as socket:
            resumed_id, texts = await restored(socket)
        assert resumed_id == session_id
        assert texts == ["count=6 conn=rebuilt resumed=True unpicklable=False"]

    with server(command(app, port), port, env=environment(store)):
        asyncio.run(scenario())
        assert 'blitnoi_session_resumes_refused_total{reason="identity"} 1' in metrics(
            port
        )


def test_an_evicted_session_does_not_count_against_occupancy(app, tmp_path):
    """With `maxSessions = 1`, a parked session holds the place; once in the
    store it does not, and it still comes back while the server is full
    (FR-2, AC-11)."""
    store = tmp_path / "store"
    port = free_port()

    async def full() -> bool:
        try:
            async with connect(port):
                return False
        except websockets.exceptions.InvalidStatus as error:
            return error.response.status_code == 503

    async def scenario():
        async with connect(port) as socket:
            session_id, _ = await run(socket, "set=8")
        wait_for_eviction(port)
        # The evicted session left its place to another browser.
        async with connect(port) as socket:
            await run(socket)
            # Full: a new browser waits, but the evicted session resumes.
            assert await full()
            async with connect(port, session_id) as again:
                resumed_id, texts = await restored(again)
            assert resumed_id == session_id
            assert texts == ["count=8 conn=rebuilt resumed=True unpicklable=False"]

    options = ("--blitnoi.overload.maxSessions", "1")
    with server(command(app, port, *options), port, env=environment(store)):
        asyncio.run(scenario())


def test_evict_writes_the_session_and_closes_its_connection(tmp_path):
    store = tmp_path / "store"
    script = tmp_path / "app.py"
    script.write_text(
        """\
import blitnoi as st

st.session_state.setdefault("count", 0)
st.session_state.count += 1
# Once: the run a resume makes has the same query string.
if st.query_params.get("leave") and st.session_state.count == 1:
    st.ext.sessions.evict()
st.text(f"count={st.session_state.count}")
""",
        encoding="utf-8",
    )
    port = free_port()

    async def scenario():
        async with connect(port) as socket:
            session_id, texts = await run(socket, "leave=1")
            assert texts == ["count=1"]
            # Once the run is over, the server closes the connection.
            with pytest.raises(websockets.exceptions.ConnectionClosed):
                await asyncio.wait_for(socket.recv(), timeout=10)
        wait_for_eviction(port)
        async with connect(port, session_id) as socket:
            resumed_id, texts = await restored(socket)
        assert resumed_id == session_id
        assert texts == ["count=2"]

    # A long evictAfter: evict() does not wait for it.
    options = ("--blitnoi.sessions.evictAfter", "600")
    with server(command(script, port, *options), port, env=environment(store)):
        asyncio.run(scenario())


def test_the_time_a_session_waits_for_its_browser(app, tmp_path):
    """Without a store: `disconnectedTtl = 0` ends a session at once, and a
    longer one keeps it (FR-1, AC-2). A session gone is refused, and the
    page starts a new one."""

    async def comes_back(port: int, pause: float) -> bool:
        async with connect(port) as socket:
            session_id, _ = await run(socket, "set=1")
        await asyncio.sleep(pause)
        try:
            async with connect(port, session_id) as socket:
                resumed_id, _ = await run(socket)
        except websockets.exceptions.InvalidStatus as refusal:
            status = refusal.response.status_code
        else:
            return resumed_id == session_id
        assert status == 401
        return False

    def plain(port: int, ttl: str) -> list[str]:
        return [
            *BLITNOI, str(app),
            "--server.port", str(port),
            "--server.enableXsrfProtection", "false",
            "--blitnoi.sessions.disconnectedTtl", ttl,
        ]  # fmt: skip

    port = free_port()
    with server(plain(port, "0"), port):
        assert not asyncio.run(comes_back(port, 0.2))
        # Nothing is written anywhere (C-1).
        assert "blitnoi_session" not in metrics(port)
    port = free_port()
    with server(plain(port, "1"), port):
        assert asyncio.run(comes_back(port, 0.2))
        assert not asyncio.run(comes_back(port, 1.5))
    port = free_port()
    with server(plain(port, "3600"), port):
        assert asyncio.run(comes_back(port, 1.5))


# The end of a session, against a server (docs/specs/speci_issue_7688.md,
# FR-3, FR-4; AC-2).

HOOKS = """\
import os

import blitnoi as st


@st.ext.sessions.on_start
def arrive():
    st.session_state.starts = st.session_state.get("starts", 0) + 1


@st.ext.sessions.on_end
def leave():
    st.session_state.left = "yes"
    with open(os.environ["MARKER"], "a") as marker:
        marker.write(f"{st.ext.sessions.ending} starts={st.session_state.starts}\\n")


# Once: the run a resume makes has the same query string.
if st.query_params.get("leave") and st.session_state.starts == 1:
    st.ext.sessions.evict()
st.text(f"starts={st.session_state.starts} left={st.session_state.get('left')}")
"""


@pytest.fixture
def hooked(tmp_path: Path) -> Path:
    script = tmp_path / "hooks.py"
    script.write_text(HOOKS, encoding="utf-8")
    return script


def test_on_end_runs_when_the_browser_leaves(hooked, tmp_path):
    marker = tmp_path / "ended"
    port = free_port()
    plain = [
        *BLITNOI, str(hooked),
        "--server.port", str(port),
        "--server.enableXsrfProtection", "false",
        "--blitnoi.sessions.disconnectedTtl", "0",
    ]  # fmt: skip

    async def scenario():
        async with connect(port) as socket:
            _, texts = await run(socket)
            assert texts == ["starts=1 left=None"]
            _, texts = await run(socket)
            assert texts == ["starts=1 left=None"]

    with server(plain, port, env={**os.environ, "MARKER": str(marker)}):
        asyncio.run(scenario())
        wait_for(marker.exists)
    assert marker.read_text(encoding="utf-8") == "closed starts=1\n"


def test_on_end_runs_before_an_eviction_and_its_writes_travel(hooked, tmp_path):
    marker = tmp_path / "ended"
    store = tmp_path / "store"
    port = free_port()

    async def scenario():
        async with connect(port) as socket:
            session_id, texts = await run(socket, "leave=1")
            assert texts == ["starts=1 left=None"]
            with pytest.raises(websockets.exceptions.ConnectionClosed):
                await asyncio.wait_for(socket.recv(), timeout=10)
        wait_for_eviction(port)
        wait_for(marker.exists)
        assert marker.read_text(encoding="utf-8") == "evicted starts=1\n"
        async with connect(port, session_id) as socket:
            resumed_id, texts = await restored(socket)
        assert resumed_id == session_id
        # The resumed session starts again, and what on_end wrote travelled.
        assert texts == ["starts=2 left=yes"]

    env = environment(store, MARKER=str(marker))
    with server(command(hooked, port), port, env=env):
        asyncio.run(scenario())
    # The end of the resumed session ran the function once more; the
    # eviction's end did not run it twice. Where the server stops in order:
    # Windows ends the process at once.
    if sys.platform != "win32":
        wait_for(lambda: marker.read_text(encoding="utf-8").count("\n") == 2)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_on_end_says_shutdown_when_the_server_stops(hooked, tmp_path):
    import signal  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    marker = tmp_path / "ended"
    port = free_port()
    plain = [
        *BLITNOI, str(hooked),
        "--server.port", str(port),
        "--server.enableXsrfProtection", "false",
    ]  # fmt: skip
    process = subprocess.Popen(
        plain, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**os.environ, "MARKER": str(marker)},
    )  # fmt: skip
    try:
        wait_for(lambda: _healthy(port))

        async def scenario():
            async with connect(port) as socket:
                await run(socket)
                process.send_signal(signal.SIGTERM)
                process.wait(timeout=30)

        asyncio.run(scenario())
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    assert marker.read_text(encoding="utf-8") == "shutdown starts=1\n"


def _healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/_stcore/health"
        ) as answer:
            return answer.read() == b"ok"
    except OSError:
        return False
