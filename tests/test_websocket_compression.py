# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`server.enableWebsocketCompression`: permessage-deflate on the session
protocol's `/_blitnoi/session` (crates/blitnoi-server/src/ws_deflate.rs),
with another implementation of the extension on the other end, as Uvicorn
offers it to Streamlit's browsers. `session_socket.connect` speaks the
session protocol over the connection it opens."""

import asyncio
import sys

import pytest
import session_socket
from server_utils import free_port, server

from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

websockets = session_socket.websockets_module(pytest.importorskip("websockets"))
permessage_deflate = pytest.importorskip("websockets.extensions.permessage_deflate")

APP = """\
import blitnoi as st

for i in range(200):
    st.text(f"line {i} " + "of a report that repeats itself " * 20)
"""


def as_a_browser():
    """What Chrome and Firefox offer."""
    return [
        permessage_deflate.ClientPerMessageDeflateFactory(client_max_window_bits=True)
    ]


def connect(port: int, session_id: str | None = None, **options):
    protocols = ["streamlit"] if session_id is None else ["streamlit", "x", session_id]
    return websockets.connect(
        f"ws://127.0.0.1:{port}/_stcore/stream",
        subprotocols=protocols,
        origin=f"http://127.0.0.1:{port}",
        max_size=None,
        **options,
    )


async def run(socket) -> list[str]:
    """Asks for a run, as the browser does, and returns the texts it showed."""
    return (await run_session(socket))[1]


async def run_session(socket) -> tuple[str, list[str]]:
    """Asks for a run, and returns the session's ID and the texts."""
    rerun = BackMsg()
    rerun.rerun_script.widget_states.SetInParent()
    await socket.send(rerun.SerializeToString())
    session_id, texts, finished = "", [], False
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(socket.recv(), timeout=30))
        kind = message.WhichOneof("type")
        if kind == "new_session":
            session_id = message.new_session.initialize.session_id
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
        "--server.enableWebsocketCompression", "true",
    ]  # fmt: skip
    with server(command, port):
        yield port


def response(socket):
    """The server's answer to the handshake of a session protocol socket."""
    return socket.socket.response


def extension(socket) -> str | None:
    return response(socket).headers.get("Sec-WebSocket-Extensions")


def test_a_browser_gets_its_messages_compressed(port):
    async def scenario():
        async with connect(port, extensions=as_a_browser(), compression=None) as socket:
            assert extension(socket) == "permessage-deflate; client_no_context_takeover"
            assert response(socket).headers["Sec-WebSocket-Protocol"] == (
                "blitnoi.session.v1"
            )
            # Twice: the browser's messages start afresh, the server's go on
            # from the context of the first run.
            for _ in range(2):
                texts = await run(socket)
                assert len(texts) == 200
                assert texts[199].startswith("line 199 of a report")

    asyncio.run(scenario())


def test_the_session_comes_back_over_a_compressed_connection(port):
    async def scenario():
        browser = {"extensions": as_a_browser(), "compression": None}
        async with connect(port, **browser) as socket:
            session_id, _ = await run_session(socket)
        async with connect(port, session_id, **browser) as socket:
            assert extension(socket) is not None
            again, texts = await run_session(socket)
        assert again == session_id
        assert len(texts) == 200

    asyncio.run(scenario())


def test_an_offer_the_server_cannot_keep_leaves_the_connection_plain(port):
    async def scenario():
        # A 4 KiB window, which the server's compressor does not have.
        small_window = permessage_deflate.ClientPerMessageDeflateFactory(
            server_max_window_bits=12
        )
        async with connect(port, extensions=[small_window], compression=None) as socket:
            assert extension(socket) is None
            assert len(await run(socket)) == 200

    asyncio.run(scenario())


def test_without_the_option_nothing_is_compressed(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(APP, encoding="utf-8")
    port = free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(app),
        "--server.headless", "true",
        "--server.port", str(port),
        "--server.enableXsrfProtection", "false",
        "--server.enableWebsocketCompression", "false",
    ]  # fmt: skip

    async def scenario():
        # Not for a browser that comes through a proxy either.
        browser = {
            "extensions": as_a_browser(),
            "compression": None,
            "additional_headers": {"X-Forwarded-For": "203.0.113.7"},
        }
        async with connect(port, **browser) as socket:
            assert extension(socket) is None
            assert len(await run(socket)) == 200

    with server(command, port):
        asyncio.run(scenario())


def test_the_default_compresses_but_for_a_browser_beside_the_server(tmp_path):
    # On by default, where Streamlit's is off (docs/compatibility.md):
    # a browser reached through a proxy, or from another machine, gets its
    # messages compressed; one on the server's own machine, which has no
    # network to spare, gets them as they are until the option is set.
    app = tmp_path / "app.py"
    app.write_text(APP, encoding="utf-8")
    port = free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(app),
        "--server.headless", "true",
        "--server.port", str(port),
        "--server.enableXsrfProtection", "false",
    ]  # fmt: skip

    async def scenario():
        browser = {"extensions": as_a_browser(), "compression": None}
        async with connect(port, **browser) as beside:
            assert extension(beside) is None
            assert len(await run(beside)) == 200
        forwarded = {"X-Forwarded-For": "203.0.113.7"}
        async with connect(port, additional_headers=forwarded, **browser) as far:
            assert extension(far) == "permessage-deflate; client_no_context_takeover"
            assert len(await run(far)) == 200

    with server(command, port):
        asyncio.run(scenario())
