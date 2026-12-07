# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Ported from Streamlit 1.67's
# `streamlit.web.server.starlette.starlette_agent_routes` for Blitnoï: the
# server (crates/blitnoi-server/src/agent.rs) registers the routes, reads the
# body up to `server.maxWidgetStateSize`, links every response to the
# description, and hands each request here, on a thread of its own.
"""The agent API routes.

``POST /_stcore/agent/interact`` drives the app for a client without a
browser, and ``GET /_stcore/agent/openapi.json`` describes how, so a caller
that found the app can learn the protocol without being handed documentation.
``POST /_stcore/agent/mcp`` serves the same protocol as a remote MCP server,
for AI applications that connect to tools through MCP. All three are always
registered, so a request with the API off, or with any other method, is
answered here instead of falling through to the app's HTML. With the API off,
the document only reports that.

When ``server.enableAgentApi`` is on, the interact and MCP routes are served
wherever the app is, to any caller the app would serve: the WebSocket's Host
allow-list applies, and the same trusted identity headers are mapped into
``st.user``. The MCP route's ``interact`` tool runs the interact route's code
path, so both answer the same request with the same bytes.
"""

from __future__ import annotations

import functools
import json
import logging
import threading
from typing import Any, Final

from blitnoi import _config as config
from blitnoi._agent import (
    errors,
    interaction,
    json_encoding,
    mcp,
    protocol,
    snapshot,
    usage,
)
from blitnoi._agent.media import MEDIA

_LOGGER: Final = logging.getLogger(__name__)

_ROUTE_AGENT_INTERACT: Final = "_stcore/agent/interact"
_ROUTE_AGENT_SCHEMA: Final = "_stcore/agent/openapi.json"
_ROUTE_AGENT_MCP: Final = "_stcore/agent/mcp"

# Where media URLs start, relative to the app's root: media storage, and the
# app's own static files, which a media element may name directly.
_MEDIA_PATHS: Final = ("/media", "/app/static")

# Every URL a response carries is relative to the request that returned it,
# because a proxy that strips a path prefix before forwarding leaves the app no
# way to see where it is. This climbs from the route back to the app's root.
_APP_ROOT_FROM_ROUTE: Final = "/".join([".."] * _ROUTE_AGENT_INTERACT.count("/"))

_DISABLED_MESSAGE: Final = (
    "This app does not serve the agent API. Its operator can turn it on with "
    "`server.enableAgentApi`."
)
_HOST_MESSAGE: Final = (
    "This request's Host is not in `server.allowedHosts`, which the app enforces "
    "for its WebSocket too."
)
_ORIGIN_MESSAGE: Final = (
    "This request came from a web page (it has an `Origin` header) whose origin "
    "is not in `server.corsAllowedOrigins`. Call the API from a program, which "
    "sends no `Origin` header."
)
_PAGE_CONTENT_TYPE_MESSAGE: Final = (
    "A request from a web page (it has an `Origin` header) must send "
    "`Content-Type: application/json`."
)
# Blitnoï: behind `blitnoi.auth.required`, a request must say who sends it
# the way a WebSocket must, through the trusted headers or the gateway's
# assertion. The sign-in cookie never counts here, as in Streamlit.
_SIGN_IN_MESSAGE: Final = (
    "This app requires its viewers to sign in, and this request names no "
    "viewer: the agent API takes the identity of `server.trustedUserHeaders` "
    "or of the app's gateway, never a sign-in cookie."
)

_JSON: Final = [("content-type", "application/json")]

Response = tuple[int, list[tuple[str, str]], bytes]


def _too_large_message(max_request_bytes: int) -> str:
    return (
        f"The request body exceeds {max_request_bytes} bytes, the limit "
        "`server.maxWidgetStateSize` sets."
    )


def _max_request_bytes() -> int:
    return int(config.get_option("server.maxWidgetStateSize") * int(1e6))


def _encode_snapshot(document: dict[str, Any]) -> bytes:
    """The response body for a snapshot, with media URLs relative to the request."""
    snapshot.rebase_media_urls(
        document, paths=_MEDIA_PATHS, prefix=_APP_ROOT_FROM_ROUTE
    )
    return json_encoding.response_body(document)


def _relative_server_url(schema_path: str) -> str:
    """The OpenAPI document's server, relative to the document's own URL: one
    ``..`` per directory of ``schema_path``, the document's served path."""
    return "/".join([".."] * (schema_path.count("/") - 1))


def _header(headers: list[tuple[str, str]], name: str) -> str | None:
    for key, value in headers:
        if key.lower() == name:
            return value
    return None


def _refused_origin(headers: list[tuple[str, str]]) -> bool:
    """Whether the request came from a web page the operator did not allow.

    Browsers send `Origin` on every cross-origin request and every POST, and
    agents and other programmatic clients send none, so any `Origin` not
    listed in `server.corsAllowedOrigins` is refused, same-origin included.
    """
    origin = _header(headers, "origin")
    if origin is None:
        return False
    allowed = {
        str(entry).strip() for entry in config.get_option("server.corsAllowedOrigins")
    }
    if origin in allowed:
        return False
    _LOGGER.debug("Refusing agent API request from Origin %r", origin)
    return True


def _page_request_without_json(headers: list[tuple[str, str]]) -> bool:
    """Whether a web page sent the request without a JSON media type."""
    if _header(headers, "origin") is None:
        return False
    content_type = _header(headers, "content-type") or ""
    return content_type.split(";", 1)[0].strip().lower() != "application/json"


def _refusal_before_body(
    headers: list[tuple[str, str]], *, host_allowed: bool
) -> tuple[errors.AgentErrorCode, str] | None:
    """The code and message to refuse a request with before reading its body:
    the Host, Origin, and content-type checks, in that order."""
    if not host_allowed:
        # Debug, not warning: the value is the caller's.
        _LOGGER.debug(
            "Refusing agent API request with disallowed Host: %r",
            _header(headers, "host"),
        )
        return "host_not_allowed", _HOST_MESSAGE
    if _refused_origin(headers):
        return "origin_not_allowed", _ORIGIN_MESSAGE
    if _page_request_without_json(headers):
        return "invalid_request", _PAGE_CONTENT_TYPE_MESSAGE
    return None


def _jsonrpc_response(status: int, message: dict[str, Any]) -> Response:
    return status, _JSON, json_encoding.response_body(message)


def _jsonrpc_error_response(
    status: int, code: int, message: str, *, request_id: str | int | None = None
) -> Response:
    return _jsonrpc_response(status, mcp.jsonrpc_error(request_id, code, message))


def _jsonrpc_pre_parse_refusal(
    code: errors.AgentErrorCode, message: str, *, status: int | None = None
) -> Response:
    """The MCP route's JSON-RPC error for a request refused before its body
    is parsed: `id: null`, code -32600, the agent API's code first."""
    return _jsonrpc_error_response(
        errors.error_status(code) if status is None else status,
        mcp.INVALID_REQUEST,
        f"{code}: {message}",
    )


def _reject_constant(constant: str) -> None:
    """Refuse NaN and Infinity, which Python's json module accepts but JSON does not."""
    raise json.JSONDecodeError(f"{constant} is not valid JSON", constant, 0)


def _parse_body(body: bytes) -> Any:
    """Parse a request body as strict JSON, which has no NaN or Infinity.

    An empty or whitespace-only body is an empty request, ``{}``.

    Raises
    ------
    ValueError
        With a short reason, for every body that is not strict JSON.
    """
    if not body.strip():
        return {}
    try:
        return json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
    except UnicodeDecodeError as exc:
        raise ValueError("it is not UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(exc.msg) from exc
    except RecursionError as exc:
        raise ValueError("it is nested too deeply") from exc
    except ValueError as exc:
        raise ValueError("it holds an integer too long to read") from exc


def _interact_tool_body(
    request_id: str | int | None, body: bytes, *, is_error: bool
) -> bytes:
    """The JSON-RPC response for an ``interact`` tool call: the interact
    route's body, unchanged, as the tool result's text."""
    result = mcp.tool_result(body.decode("utf-8"), is_error=is_error)
    return json_encoding.response_body(mcp.jsonrpc_result(request_id, result))


def _user_info(
    headers: list[tuple[str, str]], signed_user_info: str | None
) -> dict[str, Any]:
    """The ``st.user`` identity the request carries: the gateway's, behind a
    gateway that asserts identities, else the trusted headers', mapped as the
    WebSocket maps them for a browser. Never the auth cookie: it is only
    honored on the WebSocket behind an XSRF token, which a cross-site request
    here could otherwise ride."""
    from blitnoi import _auth  # noqa: PLC0415

    text = (
        signed_user_info
        if signed_user_info is not None
        else _auth.user_info_for_connection(headers, False)
    )
    try:
        decoded = json.loads(text) if text else {}
    except ValueError:
        decoded = {}
    return decoded if isinstance(decoded, dict) else {}


def _anonymous_behind_gate(user_info: dict[str, Any]) -> bool:
    r"""Whether \`blitnoi.auth.required\` turns this identity away, as it turns
    away a WebSocket whose viewer is no one: an empty identity."""
    return bool(config.get_option("blitnoi.auth.required")) and not user_info


def _protobuf_installed() -> bool:
    import importlib.util  # noqa: PLC0415

    return importlib.util.find_spec("google.protobuf") is not None


class _Routes:
    """The three routes, with what they share: whether the API is on, read
    once, its sessions, and the documents built on first use."""

    def __init__(self) -> None:
        self.enabled = bool(config.get_option("server.enableAgentApi"))
        if self.enabled and not _protobuf_installed():
            # The snapshot reads its session's messages with protobuf, which
            # Blitnoï installs only with an extra.
            _LOGGER.error(
                "The agent API (server.enableAgentApi) needs protobuf, which is "
                "not installed: pip install 'blitnoi[agent]'. It stays off."
            )
            self.enabled = False
        self.registry = interaction.AgentSessionRegistry() if self.enabled else None
        base = (config.get_option("server.baseUrlPath") or "").strip("/")
        prefix = f"/{base}" if base else ""
        self.interact_path = f"{prefix}/{_ROUTE_AGENT_INTERACT}"
        self.schema_path = f"{prefix}/{_ROUTE_AGENT_SCHEMA}"
        self.mcp_path = f"{prefix}/{_ROUTE_AGENT_MCP}"

    @functools.cached_property
    def schema_body(self) -> bytes:
        # Built on the first request, so an app that never serves it pays
        # nothing, then kept: it depends only on `enabled` and the release.
        return json_encoding.response_body(
            protocol.build_openapi_document(
                interact_path=self.interact_path,
                schema_path=self.schema_path,
                mcp_path=self.mcp_path,
                server_url=_relative_server_url(self.schema_path),
                enabled=self.enabled,
            )
        )

    @functools.cached_property
    def mcp_tools(self) -> list[dict[str, Any]]:
        # MCP requires that the list not change during a connection, so the
        # session TTL it states is read once.
        session_ttl = float(config.get_option("server.agentSessionTTL"))
        return protocol.build_mcp_tools(session_ttl=session_ttl)

    def error_response(self, code: errors.AgentErrorCode, message: str) -> Response:
        status, body = self.http_refusal(code, message)
        return status, _JSON, body

    @staticmethod
    def http_refusal(
        code: errors.AgentErrorCode,
        message: str,
        *,
        session_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> tuple[int, bytes]:
        body = errors.error_body(code, message, session_id=session_id, details=details)
        return errors.error_status(code), json_encoding.response_body(body)

    def run_interaction(
        self,
        headers: list[tuple[str, str]],
        signed_user_info: str | None,
        payload: dict[str, Any],
        cancel: Any,
        *,
        transport: usage.Transport,
    ) -> tuple[int, bytes]:
        """Run one interaction for either route: the interact route's status
        and response body, which the MCP route's `interact` tool returns as
        its text."""
        assert self.registry is not None  # noqa: S101 - the API is on
        user_info = _user_info(headers, signed_user_info)
        if _anonymous_behind_gate(user_info):
            usage.record_interaction(transport)
            return self.http_refusal("not_available", _SIGN_IN_MESSAGE)
        try:
            body = interaction.interact(
                self.registry,
                payload,
                transport=transport,
                user_info=user_info,
                headers=headers,
                encode=_encode_snapshot,
                cancel=cancel,
            )
        except interaction.ClientGoneError:
            # Nobody reads this. A retry collects the run of a session the
            # client already held; a creating call's session is closed instead.
            return self.http_refusal(
                "wait_timed_out", "The client disconnected before the run settled."
            )
        except errors.AgentRequestError as exc:
            return self.http_refusal(
                exc.code,
                exc.message,
                session_id=exc.session_id,
                details=exc.details,
            )
        except Exception:
            _LOGGER.exception("Agent API interaction failed.")
            # The cause is in the server log; the response does not name it.
            return self.http_refusal(
                "internal_error", "The interaction could not be completed."
            )
        return 200, body

    def call_tool(
        self,
        headers: list[tuple[str, str]],
        signed_user_info: str | None,
        message: mcp.Message,
        cancel: Any,
    ) -> Response:
        """Answer a `tools/call` request: `interact` through the interact
        route's code path, and `get_data` after the session's identity check."""
        assert self.registry is not None  # noqa: S101 - the API is on
        call = mcp.tool_call(message)
        if call is None:
            return _jsonrpc_response(200, mcp.tool_call_refusal(message))

        if call.name == "interact":
            status, body = self.run_interaction(
                headers, signed_user_info, call.arguments, cancel, transport="mcp"
            )
            # A 202 `wait_timed_out` is not an error; its text says how to
            # collect the run.
            rendered = _interact_tool_body(message.id, body, is_error=status >= 400)
            return 200, _JSON, rendered

        try:
            arguments = mcp.parse_get_data_arguments(call.arguments)
            # The identity check `interact` applies, which also restarts the
            # session's idle timer, and a check that the server still has its
            # session. Not the in-flight claim: a read runs no app code.
            session = self.registry.get(
                arguments.session_id, _user_info(headers, signed_user_info)
            )
            self.registry.app_session(session)
        except errors.AgentRequestError as exc:
            reason = exc.message
            if exc.code == "unknown_session":
                reason = mcp.unknown_session_message()
            result = mcp.tool_error(exc.code, reason)
            return _jsonrpc_response(200, mcp.jsonrpc_result(message.id, result))
        return 200, _JSON, mcp.render_get_data(message.id, MEDIA, arguments)

    def answer_schema(self, method: str) -> Response:
        """Serve the OpenAPI document, whether or not the API is on: it is
        documentation rather than access, so none of the interact route's
        checks apply."""
        if method not in {"GET", "HEAD"}:
            return 405, [("allow", "GET, HEAD")], b""
        # Revalidated, since the document changes when the API is turned on
        # and with each release.
        body = self.schema_body
        return (
            200,
            [*_JSON, ("cache-control", "no-cache")],
            (b"" if method == "HEAD" else body),
        )

    def answer_interact(
        self,
        method: str,
        headers: list[tuple[str, str]],
        host_allowed: bool,
        body: bytes | None,
        body_too_large: bool,
        signed_user_info: str | None,
        cancel: Any,
    ) -> Response:
        if method != "POST":
            return 405, [("allow", "POST")], b""
        refusal = _refusal_before_body(headers, host_allowed=host_allowed)
        if self.registry is None:
            # Count only a request that passes the checks: a web page or a
            # refused Host is not an agent.
            if refusal is None:
                usage.record_interaction("http")
            return self.error_response("not_available", _DISABLED_MESSAGE)
        if refusal is not None:
            return self.error_response(*refusal)
        if body_too_large or body is None:
            return self.error_response(
                "request_too_large", _too_large_message(_max_request_bytes())
            )
        try:
            payload = _parse_body(body)
        except ValueError as exc:
            return self.error_response(
                "invalid_request", f"The body is not valid JSON: {exc}."
            )
        if not isinstance(payload, dict):
            return self.error_response(
                "invalid_request", "The body must be a JSON object."
            )
        status, content = self.run_interaction(
            headers, signed_user_info, payload, cancel, transport="http"
        )
        return status, _JSON, content

    def answer_mcp(
        self,
        method: str,
        headers: list[tuple[str, str]],
        host_allowed: bool,
        body: bytes | None,
        body_too_large: bool,
        signed_user_info: str | None,
        cancel: Any,
    ) -> Response:
        """Answer one JSON-RPC message, as MCP's Streamable HTTP transport."""
        if method != "POST":
            # A GET would open a stream for messages the server sends on its
            # own, and this server sends none.
            return 405, [("allow", "POST")], b""
        refusal = _refusal_before_body(headers, host_allowed=host_allowed)
        if self.registry is None:
            if refusal is None:
                usage.record_interaction("mcp")
            # 400 rather than the interact route's 403: MCP clients read a 403
            # as an authorization failure.
            return _jsonrpc_pre_parse_refusal(
                "not_available", _DISABLED_MESSAGE, status=400
            )
        if refusal is not None:
            return _jsonrpc_pre_parse_refusal(*refusal)
        if body_too_large or body is None:
            return _jsonrpc_pre_parse_refusal(
                "request_too_large", _too_large_message(_max_request_bytes())
            )
        # Unlike the interact route, which reads an empty body as `{}`,
        # JSON-RPC has no empty message.
        if not body.strip():
            return _jsonrpc_error_response(
                400, mcp.PARSE_ERROR, "Parse error: the body is empty."
            )
        try:
            payload = _parse_body(body)
        except ValueError as exc:
            return _jsonrpc_error_response(
                400,
                mcp.PARSE_ERROR,
                f"Parse error: the body is not valid JSON: {exc}.",
            )

        message = mcp.classify(payload)
        if message.kind == "batch":
            return _jsonrpc_error_response(
                200,
                mcp.INVALID_REQUEST,
                "Batches are not supported: send one message per request.",
            )
        if message.kind == "invalid":
            return _jsonrpc_error_response(
                400,
                mcp.INVALID_REQUEST,
                "The body is not a JSON-RPC 2.0 request, notification, or response.",
            )
        if message.kind != "request":
            # A notification, such as `notifications/initialized`, or a
            # response gets no answer.
            return 202, [], b""
        refused_request = mcp.request_refusal(
            message, _header(headers, mcp.PROTOCOL_VERSION_HEADER.lower())
        )
        if refused_request is not None:
            return _jsonrpc_response(*refused_request)

        try:
            if message.method == "tools/call":
                return self.call_tool(headers, signed_user_info, message, cancel)
            return _jsonrpc_response(
                200,
                mcp.answer(
                    message,
                    instructions=protocol.MCP_INSTRUCTIONS,
                    tools=self.mcp_tools,
                ),
            )
        except Exception:
            _LOGGER.exception("Agent API MCP request failed.")
            return _jsonrpc_error_response(
                200, mcp.INTERNAL_ERROR, "Internal error.", request_id=message.id
            )


_routes: _Routes | None = None
_routes_lock = threading.Lock()


def _get_routes() -> _Routes:
    global _routes  # noqa: PLW0603
    with _routes_lock:
        if _routes is None:
            _routes = _Routes()
        return _routes


def handle(
    route: str,
    method: str,
    headers: list[tuple[str, str]],
    host_allowed: bool,
    body: bytes | None,
    body_too_large: bool,
    signed_user_info: str | None,
    cancel: Any,
) -> Response:
    """Answer a request to one of the routes: "interact", "openapi.json" or
    "mcp". The server reads the body only for a POST with the API on."""
    routes = _get_routes()
    if route == "openapi.json":
        return routes.answer_schema(method)
    if route == "interact":
        return routes.answer_interact(
            method,
            headers,
            host_allowed,
            body,
            body_too_large,
            signed_user_info,
            cancel,
        )
    if route == "mcp":
        return routes.answer_mcp(
            method,
            headers,
            host_allowed,
            body,
            body_too_large,
            signed_user_info,
            cancel,
        )
    return 404, [], b""


def close_sessions() -> None:
    """End every agent session, as the server stops."""
    routes = _routes
    if routes is not None and routes.registry is not None:
        routes.registry.close_all()
