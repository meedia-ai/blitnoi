# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Authentication and cookies through st.App's HTTP and WebSocket proxy."""

import asyncio
import http.client
import socket
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import session_socket
import websockets as _websockets
from server_utils import free_port, server
from test_auth_server import Browser, add_user, environment, run
from websockets.datastructures import Headers

from blitnoi._app import App

websockets = session_socket.websockets_module(_websockets)

pytest.importorskip("starlette")
pytest.importorskip("uvicorn")
pytest.importorskip("httpx")


def test_websocket_proxy_preserves_separate_set_cookie_headers(tmp_path, monkeypatch):
    values = [
        "first=value; Path=/; HttpOnly; SameSite=Lax",
        "other=value; Path=/; HttpOnly",
    ]
    upstream = MagicMock()
    upstream.subprotocol = "blitnoi.session.v1"
    upstream.response = SimpleNamespace(
        headers=Headers([("Set-Cookie", value) for value in values])
    )
    upstream.__aiter__.return_value = []
    upstream.close = AsyncMock()
    upstream.close_code = 1000
    monkeypatch.setattr(_websockets, "connect", AsyncMock(return_value=upstream))
    browser = MagicMock()
    browser.scope = {"path": "/_blitnoi/session"}
    browser.headers = {}
    browser.receive = AsyncMock(return_value={"type": "websocket.disconnect"})
    browser.accept = AsyncMock()
    browser.close = AsyncMock()
    app = App(tmp_path / "main.py")
    app._server = SimpleNamespace(port=8000)
    asyncio.run(app._proxy_websocket(browser))
    browser.accept.assert_awaited_once_with(
        subprotocol="blitnoi.session.v1",
        headers=[(b"set-cookie", value.encode("latin-1")) for value in values],
    )
    upstream.close.assert_awaited_once()


@pytest.fixture(params=["on", "off"])
def proxy(tmp_path, request):
    """Uvicorn loads config beside the script, before lifespan or auto-start."""
    script = tmp_path / "main.py"
    script.write_text(
        "import blitnoi as st\n"
        'st.text("ready")\n'
        'st.image(bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001'
        "0000000108060000001f15c4890000000d49444154789c6360000002000001"
        'e221bc330000000049454e44ae426082"))\n',
        encoding="utf-8",
    )
    config_dir = tmp_path / ".streamlit"
    config_dir.mkdir()
    (config_dir / "config.toml").write_text(
        '[blitnoi.auth]\nproviders = ["password"]\nrequired = true\n'
        'publicPaths = ["/public/"]\n'
        "[blitnoi.users]\nhashMemory = 8192\nhashTime = 1\n",
        encoding="utf-8",
    )
    add_user(script, "alice")
    (tmp_path / "launcher.py").write_text(
        "from starlette.responses import JSONResponse\n"
        "from starlette.routing import Route, WebSocketRoute\n"
        "import blitnoi as st\n"
        "async def ping(request):\n"
        '    return JSONResponse({"ok": True})\n'
        "async def echo(socket):\n"
        "    await socket.accept()\n"
        "    await socket.send_text(await socket.receive_text())\n"
        "    await socket.close()\n"
        f"app = st.App({str(script)!r}, routes=[\n"
        '    Route("/api/ping", ping), Route("/public/ping", ping),\n'
        '    WebSocketRoute("/api/socket", echo),\n'
        "])\n",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "launcher:app",
        "--app-dir",
        str(tmp_path),
        "--port",
        str(port),
        "--lifespan",
        request.param,
    ]
    with server(command, port, env=environment(script)):
        yield port


def test_custom_routes_require_the_script_s_auth_configuration(proxy):
    visitor = Browser(proxy)
    assert visitor.request("GET", "/api/ping")[0] == 401
    assert visitor.request("GET", "/public/ping")[0] == 200
    assert visitor.sign_in()[0] == 303
    assert visitor.request("GET", "/api/ping")[0] == 200

    async def sockets():
        uri = f"ws://127.0.0.1:{proxy}/api/socket"
        with pytest.raises(websockets.InvalidStatus) as rejected:
            async with websockets.connect(uri):
                pytest.fail("anonymous custom WebSocket accepted")
        assert rejected.value.response.status_code == 403
        cookies = "; ".join(f"{k}={v}" for k, v in visitor.cookies.items())
        async with websockets.connect(
            uri, additional_headers={"Cookie": cookies}
        ) as ws:
            await ws.send("hello")
            assert await ws.recv() == "hello"

    asyncio.run(sockets())


def test_proxy_never_reuses_another_visitor_s_cookies(proxy):
    alice = Browser(proxy)
    assert alice.sign_in()[0] == 303

    async def image():
        async with alice.socket() as socket:
            return (await run(socket))["media"][0]

    path = asyncio.run(image())
    assert alice.request("GET", path)[0] == 200
    # This visitor has no Cookie header at all: a shared HTTPX cookie jar
    # used to add Alice's sign-in cookie and expose her protected image.
    # The image's URL is scoped to Alice's session (S-28): another visitor
    # gets nothing there, not even that it exists.
    anonymous = Browser(proxy)
    assert anonymous.request("GET", path)[0] == 404
    assert anonymous.request("GET", "/api/ping")[0] == 401
    # Giving the visitor their own XSRF cookie still grants no identity.
    anonymous.request("GET", "/_stcore/health")
    assert anonymous.request("GET", path)[0] == 404
    assert alice.request("GET", path)[0] == 200


def test_a_large_body_goes_through_the_proxy_as_it_comes(proxy):
    # 64 MB, sent in pieces with no length: the server refuses it past its
    # limit, which the proxy never held whole in memory.
    with socket.create_connection(("127.0.0.1", proxy), timeout=30) as client:
        client.sendall(
            b"POST /_blitnoi/auth/login HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
        )
        piece = b"100000\r\n" + b"x" * (1 << 20) + b"\r\n"
        try:
            for _ in range(64):
                client.sendall(piece)
        except OSError:
            pass  # Refused while the body still came.
        answer = b""
        try:
            while b"\r\n" not in answer and (more := client.recv(4096)):
                answer += more
        except OSError:
            pass
    assert answer.startswith(b"HTTP/1.1 413"), answer[:100]


def test_the_proxy_streams_the_body_it_forwards(tmp_path):
    sent = {}

    def build_request(method, url, headers, content):
        sent["content"] = content
        return object()

    upstream = MagicMock()
    upstream.headers.raw = []
    client = SimpleNamespace(
        build_request=build_request, send=AsyncMock(return_value=upstream)
    )
    request = MagicMock()
    request.scope = {"path": "/upload", "query_string": b""}
    request.headers = MagicMock()
    request.headers.raw = [(b"content-length", b"3")]
    request.headers.__contains__ = lambda _, name: name == "content-length"
    request.body = AsyncMock(side_effect=AssertionError("the body was read whole"))
    request.client = None
    app = App(tmp_path / "main.py")
    app._client = client
    asyncio.run(app._proxy_http(request))
    assert sent["content"]._chunks is request.stream.return_value


def status(port, path, host):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        connection.request("GET", path, headers={"Host": host})
        return connection.getresponse().status
    finally:
        connection.close()


@pytest.mark.parametrize("through", ["run", "app"])
def test_allowed_hosts_hold_for_http_requests(tmp_path, through):
    script = tmp_path / "main.py"
    script.write_text('import blitnoi as st\nst.text("ready")\n', encoding="utf-8")
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[server]\nallowedHosts = ["127.0.0.1", "app.example.com"]\n', encoding="utf-8"
    )
    (tmp_path / "launcher.py").write_text(
        f"import blitnoi as st\napp = st.App({str(script)!r})\n", encoding="utf-8"
    )
    port = free_port()
    if through == "run":
        command = [sys.executable, "-m", "blitnoi", "run", str(script),
                   "--server.headless", "true", "--server.port", str(port)]  # fmt: skip
    else:
        command = [sys.executable, "-m", "uvicorn", "launcher:app",
                   "--app-dir", str(tmp_path), "--port", str(port)]  # fmt: skip
    with server(command, port):
        assert status(port, "/", "app.example.com") == 200
        # A name that DNS rebinding points at this server.
        assert status(port, "/", "evil.example") == 403
        # Health checks come by the server's address.
        assert status(port, "/_stcore/health", "10.0.0.7") == 200


def test_a_server_out_of_reach_is_not_a_body_too_large(tmp_path):
    # The connection fails before any of the body went: that is no 413.
    import httpx

    async def unreachable(request, stream):
        raise httpx.ConnectError("refused")

    request = MagicMock()
    request.scope = {"path": "/upload", "query_string": b""}
    request.headers = MagicMock()
    request.headers.raw = [(b"content-length", b"3")]
    request.headers.__contains__ = lambda _, name: name == "content-length"
    request.client = None
    app = App(tmp_path / "main.py")
    app._client = SimpleNamespace(
        build_request=lambda method, url, headers, content: object(),
        send=unreachable,
    )
    with pytest.raises(httpx.ConnectError):
        asyncio.run(app._proxy_http(request))


@pytest.mark.parametrize("scheme", ["https", "http"])
def test_the_server_learns_that_the_browser_came_over_https(tmp_path, scheme):
    # Uvicorn serving TLS itself: no proxy before it says so, and an OAuth
    # callback, a navigation, has no `Origin`. Its cookies must be `Secure`.
    sent = {}

    def build_request(method, url, headers, content):
        sent["headers"] = [(name.decode(), value.decode()) for name, value in headers]
        return object()

    upstream = MagicMock()
    upstream.headers.raw = []
    request = MagicMock()
    request.scope = {"path": "/oauth2callback", "query_string": b"", "scheme": scheme}
    request.headers = MagicMock()
    # A browser's claim to the contrary does not count.
    request.headers.raw = [(b"x-forwarded-proto", b"http")]
    request.headers.get.return_value = None
    request.headers.__contains__ = lambda _, name: False
    request.client = None
    app = App(tmp_path / "main.py")
    app._client = SimpleNamespace(
        build_request=build_request, send=AsyncMock(return_value=upstream)
    )
    asyncio.run(app._proxy_http(request))
    from blitnoi._auth_routes import came_over_https

    assert came_over_https(sent["headers"]) == (scheme == "https")
    if scheme == "https":
        assert sent["headers"].count(("x-forwarded-proto", "https")) == 1
        assert ("x-forwarded-proto", "http") not in sent["headers"]
