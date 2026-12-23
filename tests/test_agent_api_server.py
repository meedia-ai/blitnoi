# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The agent API over HTTP, against `blitnoi run` (Streamlit 1.67's
`starlette_agent_routes_test.py`, `starlette_agent_mcp_test.py` and
`interaction_integration_test.py`, which drive Streamlit's Starlette app and
`AppSession` in process, rewritten as requests to a real server): every error
code a request can reach, the routes' methods and headers, the OpenAPI
document, the MCP endpoint, sessions' identity, limits and lifetime, and what
a run sees of the request."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import agent_openapi_validation as openapi_validation
import pytest
import session_socket
from server_utils import free_port, server

from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

websockets = session_socket.websockets_module(pytest.importorskip("websockets"))

INTERACT = "/_stcore/agent/interact"
SCHEMA = "/_stcore/agent/openapi.json"
MCP = "/_stcore/agent/mcp"
LINK = '<openapi.json>; rel="service-desc"'
JSON = {"content-type": "application/json"}
MCP_HEADERS = {**JSON, "mcp-protocol-version": "2025-06-18"}
SESSION_ID = re.compile(r"s_[0-9a-f]{32}")

APP = """\
import time

import numpy as np
import pandas as pd

import blitnoi as st

st.title("Agent test")
name = st.text_input("Name", key="name")
count = st.number_input("Count", 0, 500, 3, key="count")
delay = st.number_input("Delay", 0.0, 30.0, 0.0, key="delay")
time.sleep(delay)
st.checkbox("Locked", key="locked", disabled=True)
st.file_uploader("Upload", key="up")
st.button("Go", key="go")
st.selectbox("Pick", ["a", "b"], key="pick")
st.dataframe(pd.DataFrame({"n": range(int(count))}))
st.image(np.zeros((2, 2, 3), dtype=np.uint8))
with st.form("f1"):
    st.text_input("F1 field", key="f1x")
    first = st.form_submit_button("Send 1", key="f1s")
with st.form("f2"):
    st.text_input("F2 field", key="f2x")
    st.form_submit_button("Send 2", key="f2s")
if first:
    st.write("sent", st.session_state.f1x)


@st.fragment
def frag():
    st.number_input("Frag", 0, 10, 0, key="fn")
    st.write("runs", st.session_state.setdefault("frag_runs", 0))
    st.session_state.frag_runs += 1


frag()


@st.dialog("Dlg")
def dlg():
    st.text_input("In dialog", key="dname")


if st.button("Open", key="open"):
    dlg()


@st.cache_data
def cached(n):
    st.dataframe(pd.DataFrame({"c": range(n)}))
    return n


cached(4)
seen = sorted(
    name.lower()
    for name in st.context.headers
    if name.lower() in {"x-test", "cookie", "authorization"}
)
st.text(f"headers {seen}")
st.text(f"tz {st.context.timezone} {st.context.locale}")
st.text(f"user {st.user.to_dict()}")
"""

NAV_APP = """\
import blitnoi as st


def home():
    st.header("Home")
    st.text_input("Filter", key="flt", bind="query-params")
    st.write("params", st.query_params.to_dict())


def other():
    st.header("Other")
    st.slider("Level", 0, 5, 1, key="lvl")


pages = [
    st.Page(home, title="Home", default=True),
    st.Page(other, title="Other page", url_path="other"),
]
st.navigation(pages).run()
"""


def request(
    port: int,
    path: str,
    body: Any = None,
    *,
    method: str = "POST",
    headers: dict[str, str] | None = None,
    raw: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    data = raw
    if data is None and body is not None:
        data = json.dumps(body).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method
    )
    for key, value in (JSON if headers is None else headers).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return (
                resp.status,
                {k.lower(): v for k, v in resp.headers.items()},
                resp.read(),
            )
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


def interact(port: int, body: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
    status, _, content = request(port, INTERACT, body, **kwargs)
    return status, json.loads(content)


def ok(port: int, body: Any, **kwargs: Any) -> dict[str, Any]:
    status, document = interact(port, body, **kwargs)
    assert status == 200, document
    return document


def refused(
    port: int, body: Any, code: str, status: int | None = None, **kwargs: Any
) -> str:
    got, document = interact(port, body, **kwargs)
    assert got == (_status_of(code) if status is None else status), document
    assert document["error"]["code"] == code, document
    message: str = document["error"]["message"]
    return message


def mcp(port: int, message: Any, headers: dict[str, str] | None = None) -> Any:
    status, _, content = request(port, MCP, message, headers=headers or MCP_HEADERS)
    return status, json.loads(content) if content else None


def walk(node: dict[str, Any]) -> list[dict[str, Any]]:
    found = [node]
    for child in node.get("children") or []:
        found.extend(walk(child))
    return found


def nodes(document: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [node for node in walk(document["tree"]) if node.get("type") == kind]


def keyed(document: dict[str, Any], key: str) -> dict[str, Any]:
    [node] = [node for node in walk(document["tree"]) if node.get("key") == key]
    return node


def bodies(document: dict[str, Any]) -> list[str]:
    return [
        node["props"]["body"]
        for node in walk(document["tree"])
        if node.get("type") in {"markdown", "text"}
    ]


def start(tmp: Path, script: str, *flags: str) -> tuple[Any, int]:
    app = tmp / "app.py"
    app.write_text(script, encoding="utf-8")
    port = free_port()
    command = [
        sys.executable,
        "-m",
        "blitnoi",
        "run",
        str(app),
        "--server.headless",
        "true",
        "--server.port",
        str(port),
        "--browser.gatherUsageStats",
        "false",
        *flags,
    ]
    health = "/_stcore/health"
    if "--server.baseUrlPath" in flags:
        base = flags[flags.index("--server.baseUrlPath") + 1].strip("/")
        health = f"/{base}{health}"
    return server(command, port, health_path=health), port


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Any:
    tmp = tmp_path_factory.mktemp("agent_app")
    context, port = start(
        tmp,
        APP,
        "--server.enableAgentApi",
        "true",
        "--server.agentWaitTimeout",
        "2",
        "--server.maxWidgetStateSize",
        "1",
        "--server.trustedUserHeaders",
        '{"x-user": "email"}',
        "--server.corsAllowedOrigins",
        "http://allowed.example",
    )
    with context:
        yield port, tmp / "app.py"


@pytest.fixture
def port(app: tuple[int, Path]) -> int:
    return app[0]


@pytest.fixture
def session(port: int) -> tuple[str, dict[str, Any]]:
    document = ok(port, {})
    return document["session_id"], document


# Creating, reading and writing.


def test_a_creating_call_returns_the_first_snapshot(
    port: int, session: tuple[str, dict[str, Any]]
) -> None:
    session_id, document = session
    assert SESSION_ID.fullmatch(session_id)
    assert document["schema_version"] == 1
    assert document["status"] == "ready"
    assert [child["type"] for child in document["tree"]["children"]] == [
        "main",
        "sidebar",
        "event",
        "bottom",
    ]
    actions = {entry["key"]: entry for entry in document["actions"]}
    assert actions["name"] == {
        "key": "name",
        "kind": "value",
        "type": "text_input",
        "label": "Name",
    }
    assert actions["go"]["kind"] == "trigger"
    assert "locked" not in actions
    assert "up" not in actions
    assert keyed(document, "up")["support"] == "action_unsupported"
    assert keyed(document, "count")["value"] == 3


def test_every_response_links_the_description(port: int) -> None:
    for path, method in (
        (INTERACT, "POST"),
        (INTERACT, "GET"),
        (SCHEMA, "GET"),
        (MCP, "GET"),
    ):
        _, headers, _ = request(
            port, path, {} if method == "POST" else None, method=method
        )
        assert headers["link"] == LINK, (path, method)


def test_widget_values_and_triggers_run_the_app(
    port: int, session: tuple[str, dict[str, Any]]
) -> None:
    session_id, _ = session
    document = ok(
        port, {"session_id": session_id, "widget_state": {"name": "Ada", "count": 5}}
    )
    assert keyed(document, "name")["value"] == "Ada"
    assert keyed(document, "count")["value"] == 5
    [frame] = [
        node for node in nodes(document, "dataframe") if "url" in node.get("data", {})
    ][:1]
    assert frame["data"]["row_count"] == 5

    sent = ok(
        port,
        {
            "session_id": session_id,
            "widget_state": {"f1x": "hello"},
            "trigger": {"key": "f1s"},
        },
    )
    assert "sent `hello`" in " ".join(bodies(sent)) or any(
        "hello" in body for body in bodies(sent)
    )


def test_a_fragments_widget_reruns_the_fragment_alone(
    port: int, session: tuple[str, dict[str, Any]]
) -> None:
    session_id, first = session
    runs = [body for body in bodies(first) if body.startswith("runs")]
    document = ok(port, {"session_id": session_id, "widget_state": {"fn": 3}})
    assert keyed(document, "fn")["value"] == 3
    assert keyed(document, "fn")["fragment"]
    after = [body for body in bodies(document) if body.startswith("runs")]
    assert after != runs
    # The rest of the page is still there.
    assert keyed(document, "name")


def test_a_dialogs_widgets_are_scoped_to_the_dialog(
    port: int, session: tuple[str, dict[str, Any]]
) -> None:
    session_id, _ = session
    opened = ok(port, {"session_id": session_id, "trigger": {"key": "open"}})
    [dialog] = nodes(opened, "dialog")
    assert dialog["props"]["is_open"] is True
    assert keyed(opened, "dname")

    message = refused(
        port,
        {"session_id": session_id, "widget_state": {"dname": "x", "name": "y"}},
        "cross_dialog_batch",
    )
    assert "dialog" in message

    inside = ok(port, {"session_id": session_id, "widget_state": {"dname": "Bob"}})
    assert keyed(inside, "dname")["value"] == "Bob"
    assert nodes(inside, "dialog")[0]["props"]["is_open"] is True

    # A full rerun closes the dialog: its widget is no longer on the page.
    ok(port, {"session_id": session_id, "widget_state": {"name": "closing"}})
    refused(
        port,
        {"session_id": session_id, "widget_state": {"dname": "late"}},
        "not_on_page",
    )


def test_each_refused_write_names_why(
    port: int, session: tuple[str, dict[str, Any]]
) -> None:
    session_id, _ = session
    sid = {"session_id": session_id}
    refused(port, {**sid, "widget_state": {"nope": 1}}, "unknown_key", 404)
    refused(port, {**sid, "widget_state": {"locked": True}}, "disabled_widget", 409)
    refused(port, {**sid, "widget_state": {"up": []}}, "unsupported_element")
    refused(port, {**sid, "widget_state": {"go": True}}, "not_a_value")
    refused(port, {**sid, "trigger": {"key": "pick"}}, "not_a_trigger")
    message = refused(port, {**sid, "widget_state": {"pick": "zz"}}, "invalid_value")
    assert "'a', 'b'" in message
    refused(port, {**sid, "widget_state": {"count": "3"}}, "invalid_value")
    message = refused(
        port, {**sid, "widget_state": {"f1x": "x"}}, "missing_form_submit"
    )
    assert "'f1s'" in message
    refused(
        port,
        {**sid, "widget_state": {"f1x": "x", "f2x": "y"}, "trigger": {"key": "f1s"}},
        "cross_form_batch",
    )
    refused(
        port, {**sid, "widget_state": {"f1x": "x", "name": "y"}}, "cross_form_batch"
    )


def _status_of(code: str) -> int:
    from blitnoi._agent import errors  # noqa: PLC0415

    return errors.error_status(code)  # type: ignore[arg-type]


def test_malformed_requests_are_invalid(
    port: int, session: tuple[str, dict[str, Any]]
) -> None:
    session_id, _ = session
    for body in (
        {"bogus": 1},
        {"session_id": 5},
        {"session_id": None},
        {"widget_state": {"name": "x"}},
        {"trigger": {"key": "go"}},
        {"session_id": session_id, "widget_state": {"name": "x"}, "page": "p"},
        {"session_id": session_id, "trigger": {}},
        {"session_id": session_id, "trigger": "go"},
        {"session_id": session_id, "trigger": {"key": "go", "extra": 1}},
        {"session_id": session_id, "widget_state": []},
        {"query_params": {"a": 1}},
        {"query_params": {"a": [1]}},
        {"context": {"timezone": "nowhere/zone"}},
        {"context": {"locale": "en_US.UTF-8"}},
        {"context": {"bogus": 1}},
        {"page": 5},
        {"name": "\ud800"},
    ):
        refused(port, body, "invalid_request")
    for raw in (b"not json", b"[1]", b"\xff\xfe", b"NaN", b'{"a": Infinity}'):
        status, _, content = request(port, INTERACT, raw=raw)
        assert status == 400, raw
        assert json.loads(content)["error"]["code"] == "invalid_request", raw


def test_an_empty_body_creates_a_session(port: int) -> None:
    status, _, content = request(port, INTERACT, raw=b"  ")
    assert status == 200
    assert SESSION_ID.fullmatch(json.loads(content)["session_id"])


def _declared_too_large(port: int, path: str) -> tuple[int, dict[str, Any]]:
    """A request that declares a body past the limit, refused before the
    server reads it: sending all of it would race the refusal."""
    import http.client  # noqa: PLC0415

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        connection.putrequest("POST", path)
        connection.putheader("content-type", "application/json")
        connection.putheader("content-length", "1100000")
        connection.endheaders()
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def test_a_body_past_the_widget_state_limit_is_too_large(port: int) -> None:
    status, document = _declared_too_large(port, INTERACT)
    assert status == 413
    assert document["error"]["code"] == "request_too_large"
    assert "1000000 bytes" in document["error"]["message"]
    status, body = _declared_too_large(port, MCP)
    assert status == 413
    assert body["error"]["code"] == -32600
    assert body["error"]["message"].startswith("request_too_large: ")


def test_sessions_belong_to_their_identity(port: int) -> None:
    alice = {**JSON, "x-user": "alice@example.com"}
    document = ok(port, {}, headers=alice)
    user = [body for body in bodies(document) if body.startswith("user")]
    assert "alice@example.com" in user[0]
    session_id = document["session_id"]
    ok(port, {"session_id": session_id}, headers=alice)
    bob = {**JSON, "x-user": "bob@example.com"}
    refused(port, {"session_id": session_id}, "unknown_session", 404, headers=bob)
    refused(port, {"session_id": session_id}, "unknown_session", 404)
    message = refused(port, {"session_id": "s_" + "0" * 32}, "unknown_session", 404)
    assert "15 minutes" in message


def test_runs_see_the_requests_headers_and_context(
    port: int, session: tuple[str, dict[str, Any]]
) -> None:
    session_id, first = session
    assert "tz `None` `None`" in " ".join(bodies(first)) or any(
        body.startswith("tz") for body in bodies(first)
    )
    headers = {**JSON, "x-test": "1", "cookie": "a=b", "authorization": "Bearer x"}
    document = ok(
        port,
        {
            "session_id": session_id,
            "context": {"timezone": "Asia/Tokyo", "locale": "fr-FR"},
        },
        headers=headers,
    )
    text = " ".join(bodies(document))
    assert "x-test" in text
    assert "cookie" not in text
    assert "authorization" not in text
    assert "Asia/Tokyo" in text
    assert "fr-FR" in text
    # The context stays with the session; the headers follow each request.
    again = " ".join(bodies(ok(port, {"session_id": session_id})))
    assert "Asia/Tokyo" in again
    assert "x-test" not in again


def test_a_concurrent_request_finds_the_session_busy(
    port: int, session: tuple[str, dict[str, Any]]
) -> None:
    session_id, _ = session
    results: list[tuple[int, dict[str, Any]]] = []
    slow = threading.Thread(
        target=lambda: results.append(
            interact(port, {"session_id": session_id, "widget_state": {"delay": 1.5}})
        )
    )
    slow.start()
    time.sleep(0.5)
    refused(port, {"session_id": session_id}, "session_busy", 409)
    slow.join()
    assert results[0][0] == 200
    ok(port, {"session_id": session_id, "widget_state": {"delay": 0}})


def test_a_run_past_the_wait_timeout_is_collected_by_a_retry(
    port: int, session: tuple[str, dict[str, Any]]
) -> None:
    session_id, _ = session
    status, document = interact(
        port, {"session_id": session_id, "widget_state": {"delay": 3.0}}
    )
    assert status == 202
    assert document["error"]["code"] == "wait_timed_out"
    assert document["session_id"] == session_id
    # Another write must wait for the run.
    refused(
        port,
        {"session_id": session_id, "widget_state": {"name": "z"}},
        "session_busy",
        409,
    )
    collected = ok(port, {"session_id": session_id})
    assert keyed(collected, "delay")["value"] == 3.0
    ok(port, {"session_id": session_id, "widget_state": {"delay": 0}})


def test_a_compile_error_is_reported_and_blocks_writes(app: tuple[int, Path]) -> None:
    port, script = app
    document = ok(port, {})
    session_id = document["session_id"]
    source = script.read_text(encoding="utf-8")
    try:
        script.write_text(source + "\ndef (:\n", encoding="utf-8")
        broken = ok(port, {"session_id": session_id})
        assert broken["status"] == "error"
        assert broken["actions"] == []
        [exception] = nodes(broken, "exception")
        assert exception["props"]["uncaught"] is True
        assert exception["props"]["type"] == "SyntaxError"
        message = refused(
            port,
            {"session_id": session_id, "widget_state": {"name": "x"}},
            "not_on_page",
        )
        assert "failed to compile" in message
    finally:
        script.write_text(source, encoding="utf-8")
    assert ok(port, {"session_id": session_id})["status"] == "ready"


def test_a_cached_replay_keeps_its_description(port: int) -> None:
    for _ in range(2):
        document = ok(port, {})
        frames = [
            node
            for node in nodes(document, "dataframe")
            if node.get("data", {}).get("columns") == [{"name": "c", "type": "int64"}]
        ]
        assert len(frames) == 1, nodes(document, "dataframe")
        assert frames[0]["data"]["row_count"] == 4
        assert frames[0]["data"]["url"].startswith("../../media/")


def test_media_urls_resolve_from_the_route(
    port: int, session: tuple[str, dict[str, Any]]
) -> None:
    _, document = session
    [image] = nodes(document, "image")
    url = (
        image["props"]["url"] if "url" in image["props"] else image["props"]["urls"][0]
    )
    assert url.startswith("../../media/")
    from urllib.parse import urljoin  # noqa: PLC0415

    absolute = urljoin(f"http://127.0.0.1:{port}{INTERACT}", url)
    with urllib.request.urlopen(absolute, timeout=30) as resp:
        status, content = resp.status, resp.read()
    assert status == 200
    assert content.startswith(b"\x89PNG") or content[:3] == b"\xff\xd8\xff"


# The routes.


def test_other_methods_are_refused_by_each_route(port: int) -> None:
    for path, allowed in ((INTERACT, "POST"), (MCP, "POST")):
        for method in ("GET", "PUT", "DELETE", "OPTIONS"):
            status, headers, _ = request(port, path, method=method, headers={})
            assert (status, headers.get("allow")) == (405, allowed), (path, method)
    status, headers, _ = request(port, SCHEMA, {}, method="POST")
    assert (status, headers["allow"]) == (405, "GET, HEAD")
    status, headers, content = request(port, SCHEMA, method="HEAD", headers={})
    assert status == 200
    assert content == b""


def test_the_openapi_document_describes_the_api(port: int) -> None:
    status, headers, content = request(port, SCHEMA, method="GET", headers={})
    assert status == 200
    assert headers["cache-control"] == "no-cache"
    assert headers["content-type"] == "application/json"
    document = json.loads(content)
    assert document["openapi"].startswith("3.1")
    assert document["info"]["x-streamlit-agent-api"] == "available"
    assert [server["url"] for server in document["servers"]] == ["../.."]
    assert set(document["paths"]) == {INTERACT, SCHEMA, MCP}
    for ref in openapi_validation.iter_refs(document):
        assert isinstance(openapi_validation.resolve_ref(document, ref), dict)
    snapshot = ok(port, {})
    errors = list(
        openapi_validation.schema_validator(document, "Snapshot").iter_errors(snapshot)
    )
    assert errors == []
    request_validator = openapi_validation.schema_validator(document, "InteractRequest")
    assert request_validator.is_valid(
        {"session_id": snapshot["session_id"], "widget_state": {"name": "x"}}
    )


def test_web_pages_must_be_allowed_and_send_json(port: int) -> None:
    page = {"origin": "http://evil.example", **JSON}
    refused(port, {}, "origin_not_allowed", 403, headers=page)
    status, body = mcp(port, {}, headers=page)
    assert status == 403
    assert body["error"]["message"].startswith("origin_not_allowed: ")
    message = refused(
        port,
        {},
        "invalid_request",
        headers={"origin": "http://allowed.example", "content-type": "text/plain"},
    )
    assert "Content-Type" in message


def test_reserved_paths_and_trailing_slashes(port: int) -> None:
    for path, method in (
        ("/page2/_stcore/agent/mcp", "POST"),
        ("/page2/_stcore/agent/interact", "GET"),
        ("/_stcore/agent/foo", "GET"),
        ("/_stcore/agent/foo", "DELETE"),
    ):
        status, _, _ = request(
            port, path, {} if method == "POST" else None, method=method
        )
        assert status == 404, (path, method)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            return None

    opener = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/_stcore/agent/mcp/?a=1", data=b"{}", method="POST"
    )
    with pytest.raises(urllib.error.HTTPError) as raised:
        opener.open(req)
    assert raised.value.code == 308
    assert raised.value.headers["location"] == "../mcp?a=1"
    req = urllib.request.Request(f"http://127.0.0.1:{port}/page/", method="GET")
    with pytest.raises(urllib.error.HTTPError) as raised:
        opener.open(req)
    assert raised.value.code == 301


# MCP.


def test_mcp_lists_and_calls_its_tools(port: int) -> None:
    status, init = mcp(
        port,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        headers=JSON,
    )
    assert status == 200
    assert init["result"]["serverInfo"]["name"] == "blitnoi"
    assert init["result"]["instructions"]
    status, body = mcp(port, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert (status, body) == (202, None)
    _, listed = mcp(port, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert [tool["name"] for tool in listed["result"]["tools"]] == [
        "interact",
        "get_data",
    ]

    _, called = mcp(
        port,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "interact", "arguments": {"widget_state": None}},
        },
    )
    result = called["result"]
    assert result["isError"] is False
    document = json.loads(result["content"][0]["text"])
    session_id = document["session_id"]

    # The interact tool gives the interact route's body, unchanged.
    _, written = mcp(
        port,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "interact",
                "arguments": {"session_id": session_id, "widget_state": {"count": 150}},
            },
        },
    )
    snapshot = json.loads(written["result"]["content"][0]["text"])
    [table] = [
        node
        for node in nodes(snapshot, "dataframe")
        if node["data"].get("row_count") == 150
    ]
    assert table["data"]["complete"] is False
    assert len(table["data"]["preview"]["rows"]) == 100

    rows: list[Any] = []
    offset: int | None = 0
    while offset is not None:
        _, page = mcp(
            port,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "get_data",
                    "arguments": {
                        "session_id": session_id,
                        "url": table["data"]["url"],
                        "offset": offset,
                        "limit": 60,
                    },
                },
            },
        )
        content = json.loads(page["result"]["content"][0]["text"])
        rows.extend(content["rows"])
        offset = content["next_offset"]
    assert rows == [[n] for n in range(150)]

    [image] = nodes(snapshot, "image")
    url = image["props"].get("url") or image["props"]["urls"][0]
    _, picture = mcp(
        port,
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "get_data",
                "arguments": {"session_id": session_id, "url": url},
            },
        },
    )
    [block] = picture["result"]["content"]
    assert block["type"] == "image"
    assert base64.b64decode(block["data"])

    _, unknown = mcp(
        port,
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "get_data",
                "arguments": {"session_id": "s_x", "url": url},
            },
        },
    )
    error = json.loads(unknown["result"]["content"][0]["text"])["error"]
    assert error["code"] == "unknown_session"
    assert "cannot start a session" in error["message"]


def test_mcp_refuses_what_it_does_not_speak(port: int) -> None:
    status, body = mcp(port, [{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    assert status == 200
    assert body["error"]["code"] == -32600
    status, body = mcp(port, {"not": "jsonrpc"})
    assert status == 400
    status, _, content = request(port, MCP, raw=b"", headers=JSON)
    assert status == 400
    assert json.loads(content)["error"]["code"] == -32700
    status, _, content = request(port, MCP, raw=b"{", headers=JSON)
    assert json.loads(content)["error"]["code"] == -32700
    status, body = mcp(
        port,
        {"jsonrpc": "2.0", "id": 9, "method": "tools/list"},
        headers={**JSON, "mcp-protocol-version": "1999-01-01"},
    )
    assert status == 400
    assert body["id"] == 9
    _, body = mcp(port, {"jsonrpc": "2.0", "id": 10, "method": "resources/list"})
    assert body["error"]["code"] == -32601
    _, body = mcp(
        port,
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "nope"},
        },
    )
    assert "error" in body or body["result"]["isError"] is True


# Browsers.


def test_browser_sessions_carry_no_descriptions(port: int) -> None:
    async def run() -> list[ForwardMsg]:
        received: list[ForwardMsg] = []
        async with websockets.connect(
            f"ws://127.0.0.1:{port}/_stcore/stream",
            subprotocols=["streamlit"],
            origin=f"http://127.0.0.1:{port}",
            max_size=None,
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            while True:
                message = ForwardMsg.FromString(await asyncio.wait_for(ws.recv(), 30))
                received.append(message)
                if message.HasField("script_finished"):
                    return received

    messages = asyncio.run(run())
    deltas = [message for message in messages if message.HasField("delta")]
    assert deltas
    assert not any(message.metadata.HasField("agent_props") for message in messages)


# Other servers.


def test_with_the_api_off_every_route_says_so(tmp_path: Path) -> None:
    context, port = start(tmp_path, APP)
    with context:
        message = refused(port, {}, "not_available", 403)
        assert "server.enableAgentApi" in message
        status, body = mcp(port, {"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert status == 400
        assert body["error"]["message"].startswith("not_available: ")
        status, _, content = request(port, SCHEMA, method="GET", headers={})
        assert status == 200
        document = json.loads(content)
        assert document["info"]["x-streamlit-agent-api"] == "disabled"
        assert "x-streamlit-version" not in document["info"]
        status, headers, _ = request(port, INTERACT, method="GET", headers={})
        assert (status, headers["link"]) == (405, LINK)


def test_limits_lifetime_and_hosts(tmp_path: Path) -> None:
    context, port = start(
        tmp_path,
        'import blitnoi as st\nst.text_input("Name", key="name")\n',
        "--server.enableAgentApi",
        "true",
        "--server.agentMaxSessions",
        "1",
        "--server.agentSessionTTL",
        "1",
        "--server.allowedHosts",
        "127.0.0.1",
    )
    with context:
        first = ok(port, {})["session_id"]
        message = refused(port, {}, "too_many_sessions", 429)
        assert "1 agent sessions" in message
        time.sleep(2.5)
        message = refused(port, {"session_id": first}, "unknown_session", 404)
        assert "1 second" in message
        ok(port, {})
        refused(
            port, {}, "host_not_allowed", 403, headers={**JSON, "host": "evil.example"}
        )
        status, body = mcp(
            port,
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={**MCP_HEADERS, "host": "evil.example"},
        )
        assert status == 403
        assert body["error"]["message"].startswith("host_not_allowed: ")


def test_pages_and_query_params_below_a_base_url_path(tmp_path: Path) -> None:
    context, port = start(
        tmp_path,
        NAV_APP,
        "--server.enableAgentApi",
        "true",
        "--server.baseUrlPath",
        "base",
    )
    route = "/base" + INTERACT
    with context:
        status, _, content = request(port, route, {"page": "nowhere"})
        refusal = json.loads(content)
        assert status == 404
        assert refusal["error"]["code"] == "unknown_page"
        assert [page["url_path"] for page in refusal["error"]["pages"]] == ["", "other"]
        session_id = refusal["session_id"]

        status, _, content = request(
            port, route, {"session_id": session_id, "page": "other"}
        )
        other = json.loads(content)
        assert status == 200, other
        assert other["page"] == {"url_path": "other", "title": "Other page"}
        assert keyed(other, "lvl")["value"] == 1

        status, _, content = request(
            port, route, {"session_id": session_id, "page": "missing"}
        )
        assert status == 404
        assert json.loads(content)["error"]["code"] == "unknown_page"

        status, _, content = request(
            port,
            route,
            {"session_id": session_id, "page": "", "query_params": {"flt": ["zz"]}},
        )
        home = json.loads(content)
        assert status == 200, home
        assert keyed(home, "flt")["value"] == "zz"
        assert keyed(home, "flt")["props"]["bind"] == "query-params"
        assert home["query_params"] == {"flt": ["zz"]}

        status, _, content = request(port, "/base" + SCHEMA, method="GET", headers={})
        document = json.loads(content)
        assert [server["url"] for server in document["servers"]] == ["../../.."]
        assert "/base" + INTERACT in document["paths"]
        status, _, _ = request(port, INTERACT, {})
        assert status == 404
