# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Telling the viewer that their session expired, a Blitnoï extension
(docs/specs/speci_issue_1628.md): `bn.ext.sessions.expired` in the first run
of a session that replaces one its browser named, gone since, and the toast
of `blitnoi.sessions.expiredNotice`; with AppTest, and against a server whose
browsers come back by the session's ID.

Over the session protocol, a browser that names a session gone since is
refused; its page then starts a new session whose Hello names the one it
gave up (`expired_session_id`), and that session's first run is told."""

import asyncio
import sys
from pathlib import Path

import pytest
import session_socket
import websockets as _websockets
from server_utils import free_port, server

from blitnoi import _config
from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg
from blitnoi.testing.v1 import AppTest

websockets = session_socket.websockets_module(_websockets)

APP = """\
import blitnoi as st

st.text(f"expired={st.ext.sessions.expired}")


@st.fragment
def part():
    st.text(f"fragment expired={st.ext.sessions.expired}")


part()
"""


@pytest.fixture(autouse=True)
def config():
    yield
    _config._reset()


@pytest.fixture
def app(tmp_path: Path) -> Path:
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    return script


# With AppTest (FR-6).


def test_a_session_is_not_expired_by_default(app):
    at = AppTest.from_file(str(app)).run()

    assert at.text[0].value == "expired=False"
    assert not at.toast


def test_expired_is_true_in_the_first_run_only(app):
    at = AppTest.from_file(str(app)).expire()

    assert at.text[0].value == "expired=True"
    assert at.text[1].value == "fragment expired=True"
    # No notice unless the option asks for one (FR-3).
    assert not at.toast
    at.run()
    assert at.text[0].value == "expired=False"


def test_the_notice_shows_as_a_toast_in_the_first_run(app):
    _config._update_config_with_toml(
        '[blitnoi.sessions]\nexpiredNotice = "Your session expired."\n', "c"
    )

    at = AppTest.from_file(str(app)).expire()

    assert [toast.value for toast in at.toast] == ["Your session expired."]
    at.run()
    assert not at.toast


def test_the_notice_is_not_scriptable():
    from blitnoi.errors import StreamlitAPIException

    with pytest.raises(StreamlitAPIException):
        _config.set_option("blitnoi.sessions.expiredNotice", "x")


# Against a server (FR-1, FR-3, AC-1 to AC-4).

BLITNOI = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true"]


def command(app: Path, port: int, *options: str) -> list[str]:
    return [
        *BLITNOI, str(app),
        "--server.port", str(port),
        "--server.enableXsrfProtection", "false",
        *options,
    ]  # fmt: skip


def connect(port: int, session_id: str | None = None, expired: str = ""):
    protocols = ["streamlit"] if session_id is None else ["streamlit", "x", session_id]
    return websockets.connect(
        f"ws://127.0.0.1:{port}/_stcore/stream",
        subprotocols=protocols,
        origin=f"http://127.0.0.1:{port}",
        expired_session_id=expired,
    )


async def run(socket) -> tuple[str, list[str], list[str]]:
    """Asks for a run, as the browser does; returns the session's ID, the
    texts the run showed and its toasts."""
    rerun = BackMsg()
    rerun.rerun_script.widget_states.SetInParent()
    await socket.send(rerun.SerializeToString())
    session_id, texts, toasts, finished = "", [], [], False
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(socket.recv(), timeout=30))
        kind = message.WhichOneof("type")
        if kind == "new_session":
            session_id = message.new_session.initialize.session_id
        elif kind == "delta":
            element = message.delta.new_element
            if element.WhichOneof("type") == "text":
                texts.append(element.text.body)
            elif element.WhichOneof("type") == "toast":
                toasts.append(element.toast.body)
        elif kind == "script_finished":
            finished = True
        elif (
            kind == "session_status_changed"
            and finished
            and not message.session_status_changed.script_is_running
        ):
            return session_id, texts, toasts


async def visit(port: int, session_id: str | None = None, expired: str = ""):
    async with connect(port, session_id, expired) as socket:
        return await run(socket)


def test_a_browser_that_gets_its_session_back_is_not_told(app):
    port = free_port()
    with server(command(app, port, "--blitnoi.sessions.disconnectedTtl", "60"), port):
        session_id, _, _ = asyncio.run(visit(port))
        same_id, texts, toasts = asyncio.run(visit(port, session_id))

        assert same_id == session_id
        assert texts[0] == "expired=False"
        assert toasts == []


def test_a_page_that_gave_up_a_session_gone_since_is_told(app):
    """FR-1, AC-1: the server restarted without a store, so the page's
    session is gone; the page's new session names it, and is told."""
    port = free_port()
    with server(command(app, port), port):
        gone, _, _ = asyncio.run(visit(port))
    with server(
        command(app, port, "--blitnoi.sessions.expiredNotice", "Your session expired."),
        port,
    ):
        session_id, texts, toasts = asyncio.run(visit(port, expired=gone))
        assert session_id != gone
        assert texts == ["expired=True", "fragment expired=True"]
        assert toasts == ["Your session expired."]
        # Told once: the next run is an ordinary one.
        _, texts, toasts = asyncio.run(visit(port, session_id))
        assert texts[0] == "expired=False"
        assert toasts == []


def test_a_session_still_here_is_not_told_expired(app):
    """A page names a session it gave up while that session is still held
    (another tab's): nothing expired."""
    port = free_port()
    with server(command(app, port, "--blitnoi.sessions.disconnectedTtl", "60"), port):
        held, _, _ = asyncio.run(visit(port))
        _, texts, _ = asyncio.run(visit(port, expired=held))
        assert texts[0] == "expired=False"
