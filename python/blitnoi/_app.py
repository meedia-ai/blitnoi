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
# Parts adapted from Streamlit 1.69's
# `streamlit.web.server.starlette.starlette_app` for Blitnoï.
"""`st.App`, as in Streamlit 1.69: an ASGI application that serves an app
script, or a function of the launcher itself, with routes, middleware, a
lifespan and secrets of its own.

The script runs on Blitnoï's server. Under `blitnoi run`, an App without
routes, middleware or exception handlers is served by that server directly.
Otherwise the App is a Starlette application: it starts the server on a port
of the loopback interface and hands it the requests its own routes do not
take, WebSockets included.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import copy
import functools
import inspect
import logging
import operator
import os
import sys
import threading
import traceback
from collections.abc import Callable, Mapping, Sequence
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from secrets import token_urlsafe
from typing import Any, cast

from blitnoi import _docs
from blitnoi.errors import StreamlitAPIException, StreamlitInvalidParameterTypeError

_LOGGER = logging.getLogger(__name__)

# Route prefixes that user routes cannot take, as in Streamlit.
_RESERVED_ROUTE_PREFIXES = ("/_stcore/", "/media/", "/component/", "/static/")
# Headers a proxy does not pass on.
_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)
# Headers the WebSocket client writes itself.
_WEBSOCKET_HEADERS = frozenset(
    {
        "host",
        "origin",
        "connection",
        "upgrade",
        "sec-websocket-key",
        "sec-websocket-version",
        "sec-websocket-extensions",
        "sec-websocket-protocol",
    }
)
# Where the proxy gives the server the browser's address and `Host`.
_FORWARDED_CLIENT_IP = "x-blitnoi-client-ip"
_FORWARDED_HOST = "x-blitnoi-host"
# The secret by which the server knows the two above come from this proxy,
# and not from a process of the machine that reached its loopback port.
_FORWARDED_TOKEN = "x-blitnoi-proxy"  # noqa: S105 (a header's name)
# How the server learns that the browser came over HTTPS, which the cookies
# it sets then require.
_FORWARDED_PROTO = "x-forwarded-proto"
_HTTP_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

# The launcher module `blitnoi run` runs, against whose folder relative
# script paths resolve, as Streamlit's `config._main_script_path`.
launcher_path: str | None = None
# Whether a server runs in this process already.
_running = False
# The callable entrypoint the process serves, and the path of its source file,
# which names it everywhere a script's path does.
_entrypoint: tuple[str, Callable[[], None]] | None = None


def entrypoint_of(script_path: str) -> Callable[[], None] | None:
    """The callable an `st.App` runs instead of the script at `script_path`,
    if it was given one."""
    if _entrypoint is None or _entrypoint[0] != script_path:
        return None
    return _entrypoint[1]


def serves_callable() -> bool:
    """Whether the app served is a callable, whose source is not watched."""
    return _entrypoint is not None


def _unwrap_partial(obj: Any) -> Any:
    """Return the callable under nested ``functools.partial`` wrappers.

    Subclasses are left as-is because they may override ``__call__``.
    """
    current = obj
    while type(current) is functools.partial:
        current = current.func
    return current


def _validate_callable_entrypoint(entrypoint: Callable[[], None]) -> None:
    """Validate that a callable entrypoint is synchronous and accepts zero arguments."""
    target = _unwrap_partial(entrypoint)
    candidates: list[Any] = [target]
    # Callable instances define async/generator behavior on __call__, not on
    # the instance itself.
    if (
        not inspect.isroutine(target)
        and not isinstance(target, type)
        and callable(target)
    ):
        candidates.append(target.__call__)

    for candidate in candidates:
        if inspect.iscoroutinefunction(candidate) or inspect.isasyncgenfunction(
            candidate
        ):
            raise StreamlitAPIException(
                "st.App does not support async callables as entrypoints. "
                "Pass a synchronous zero-argument callable instead.",
                error_id="app-async-callable-not-supported",
            )
        if inspect.isgeneratorfunction(candidate):
            raise StreamlitAPIException(
                "st.App does not support generator functions as entrypoints. "
                "Pass a regular synchronous zero-argument callable instead.",
                error_id="app-generator-callable-not-supported",
            )

    try:
        if sys.version_info >= (3, 14):
            from annotationlib import Format  # noqa: PLC0415

            # Read annotations as strings so names imported only under
            # TYPE_CHECKING don't raise NameError (PEP 649).
            # pylint: disable-next=unexpected-keyword-arg
            signature = inspect.signature(
                entrypoint, follow_wrapped=False, annotation_format=Format.STRING
            )
        else:
            signature = inspect.signature(entrypoint, follow_wrapped=False)
    except (ValueError, TypeError):
        # Some callables (e.g., C builtins) have no inspectable signature;
        # avoid falsely rejecting them here.
        return

    try:
        signature.bind()
    except TypeError as exc:
        raise StreamlitAPIException(
            "st.App callable entrypoints must be invokable with no arguments. "
            "Bind any required parameters with `functools.partial` or a wrapper "
            "function.",
            error_id="app-callable-requires-arguments",
        ) from exc


def _resolve_callable_source_path(entrypoint: Callable[[], None]) -> Path:
    """Resolve the filesystem source file for a callable entrypoint."""
    target = _unwrap_partial(entrypoint)
    try:
        unwrapped = _unwrap_partial(inspect.unwrap(target))
    except Exception:  # noqa: BLE001 (a `__wrapped__` may raise anything)
        # Fall back to target if a custom __wrapped__ descriptor raises or cycles.
        unwrapped = target

    base_candidates = [unwrapped] if unwrapped is target else [unwrapped, target]
    candidates: list[Any] = []
    for candidate in base_candidates:
        candidates.append(candidate)
        if not inspect.isroutine(candidate) and not isinstance(candidate, type):
            # Callable instances have no source file of their own; fall back to
            # their class's file.
            candidates.append(type(candidate))

    for candidate in candidates:
        try:
            source_file = inspect.getsourcefile(candidate)
        except (TypeError, OSError):
            continue

        # Skip synthetic filenames such as <string> or <stdin>.
        if not source_file or (
            source_file.startswith("<") and source_file.endswith(">")
        ):
            continue

        resolved_path = Path(source_file).resolve()
        if resolved_path.is_file():
            return resolved_path

    raise StreamlitAPIException(
        "Could not determine a source file for the st.App callable entrypoint. "
        "Define the callable in a Python source file on disk instead of an "
        "interactive session, `python -c`, or dynamically evaluated code.",
        error_id="app-callable-missing-source-file",
    )


@_docs.extends(
    """
    cache_storage_manager : CacheStorageManager or None
        A manager of `blitnoi.ext.cache_storage`, which shares the entries of
        `st.cache_data` through a store, such as Redis or a bucket, instead
        of the one the `blitnoi.cache.*` options choose.
    """
)
class App:
    """ASGI-compatible Streamlit application (docs/specs/speci_issue_5849.md,
    FR-2, for `cache_storage_manager`)."""

    def __init__(
        self,
        script_path: str | Path | Callable[[], None],
        *,
        secrets: Mapping[str, Any] | None = None,
        lifespan: Callable[[App], Any] | None = None,
        routes: Sequence[Any] | None = None,
        middleware: Sequence[Any] | None = None,
        on_script_error: Callable[[Exception], bool | None] | None = None,
        exception_handlers: Mapping[Any, Any] | None = None,
        debug: bool = False,
        cache_storage_manager: Any = None,
    ) -> None:
        from blitnoi._secrets import _validate_secrets_value  # noqa: PLC0415

        self._script_entrypoint: Callable[[], None] | None = None
        # A path first: what is both a path and a callable is a path.
        if isinstance(script_path, (str, os.PathLike)):
            raw_path = os.fspath(script_path)
            if not isinstance(raw_path, str):
                raise StreamlitInvalidParameterTypeError(
                    "script_path",
                    type(script_path).__name__,
                    ["str", "Path", "Callable"],
                )
            self._script_path = (
                script_path if isinstance(script_path, Path) else Path(raw_path)
            )
        elif callable(script_path):
            _validate_callable_entrypoint(script_path)
            self._script_path = _resolve_callable_source_path(script_path)
            self._script_entrypoint = script_path
        else:
            raise StreamlitInvalidParameterTypeError(
                "script_path",
                type(script_path).__name__,
                ["str", "Path", "Callable"],
            )
        self._user_lifespan = lifespan
        self._user_routes = list(routes) if routes else []
        self._user_middleware = list(middleware) if middleware else []
        self._on_script_error = on_script_error
        self._exception_handlers = (
            dict(exception_handlers) if exception_handlers else {}
        )
        self._debug = debug
        self._cache_storage_manager = cache_storage_manager
        if secrets is not None:
            if not isinstance(secrets, Mapping):
                raise TypeError(
                    f"secrets must be a mapping (dict), got {type(secrets).__name__!r}."
                )
            _validate_secrets_value(dict(secrets))
        self._programmatic_secrets = (
            copy.deepcopy(secrets) if secrets is not None else None
        )
        self._secrets_applied = False
        self._state: dict[str, Any] = {}
        self._external_lifespan = False
        self._starlette_app: Any = None
        self._server: Any = None
        self._client: Any = None
        # What the proxy proves itself with to its server (_FORWARDED_TOKEN).
        self._forwarded_token = token_urlsafe(32)
        self._startup_lock: asyncio.Lock | None = None
        self._resolved_script_path: Path | None = None
        self._resolved_script_path = self._resolve_script_path()
        self._validate_routes()

    def _validate_routes(self) -> None:
        for route in self._user_routes:
            path = getattr(route, "path", None)
            if path:
                for reserved in _RESERVED_ROUTE_PREFIXES:
                    if path.startswith(reserved) or path == reserved.rstrip("/"):
                        raise ValueError(
                            f"Route '{path}' conflicts with reserved Streamlit route "
                            f"prefix '{reserved}'. Use a different path like '/api/...'."
                        )

    @property
    def script_path(self) -> Path:
        """The configured script path, or the callable's resolved source path."""
        return self._script_path

    @property
    def state(self) -> dict[str, Any]:
        """Application state, populated by lifespan context manager."""
        return self._state

    def run(self, *, config: Mapping[str, Any] | None = None) -> None:
        """Start a local Streamlit server for this app and block until stopped."""
        from blitnoi import _config, cli  # noqa: PLC0415 (import cycle)

        config_overrides = _validate_run_config(config)
        # As `blitnoi run` does for an environment variable of a wrong value.
        try:
            _config.validate_env_vars(config_overrides)
        except ValueError as error:
            print(f"Error: {error}", file=sys.stderr)  # noqa: T201 (as the command)
            raise SystemExit(2) from None
        if _running:
            raise StreamlitAPIException(
                "A Streamlit server is already running in this process; call "
                "App.run() only once, and not when the app is also served via "
                "streamlit run, uvicorn, or mounted on another framework.",
                error_id="app-already-running",
            )
        argv0 = sys.argv[0] if sys.argv else ""
        has_launcher = bool(argv0 and argv0 not in {"-c", "-"})
        launcher = (
            Path(argv0).resolve() if has_launcher else self._resolve_script_path()
        )
        script_args = sys.argv[1:] if has_launcher else []
        cli.run_app(self, launcher, script_args, config_overrides)

    def lifespan(self) -> Callable[[Any], Any]:
        """A lifespan for mounting this app on another ASGI framework."""
        self._external_lifespan = True
        return self._combined_lifespan

    def _resolve_script_path(self) -> Path:
        """The script's absolute path: relative paths resolve against the
        launcher `blitnoi run` runs, or else the working directory."""
        cached = getattr(self, "_resolved_script_path", None)
        if cached is not None:
            return cast("Path", cached)
        if self._script_path.is_absolute():
            return self._script_path
        if launcher_path:
            return (Path(launcher_path).parent / self._script_path).resolve()
        return self._script_path.resolve()

    def _is_plain(self) -> bool:
        """Whether Blitnoï's server serves the app alone, with no routes,
        middleware or exception handlers of the app's."""
        return (
            not self._user_routes
            and not self._user_middleware
            and not self._exception_handlers
        )

    # The server the app hands requests to.

    def _prepare(self) -> Path:
        """Loads the config and secrets for the script, as Streamlit's
        `prepare_streamlit_environment`, then the app's own secrets and
        error handler."""
        global _entrypoint  # noqa: PLW0603
        from blitnoi import _commands, _config, cli  # noqa: PLC0415 (import cycle)
        from blitnoi._secrets import secrets_singleton  # noqa: PLC0415

        script = self._resolve_script_path()
        if not script.is_file():
            raise FileNotFoundError(
                f"Streamlit script not found: '{script}'. "
                f"Please verify that the path '{self._script_path}' is correct."
            )
        _entrypoint = (
            None
            if self._script_entrypoint is None
            else (str(script), self._script_entrypoint)
        )
        cli.prepare_environment(Path(launcher_path) if launcher_path else script)
        # Browsers get no "Auto rerun" for a callable (`_config.client_config`).
        _config.push_client_settings()
        if self._programmatic_secrets and not self._secrets_applied:
            secrets_singleton.merge_programmatic_secrets(self._programmatic_secrets)
            self._secrets_applied = True
        _commands.on_script_error = self._on_script_error
        return script

    def _start_server(self) -> None:
        import httpx  # noqa: PLC0415

        from blitnoi import cli  # noqa: PLC0415 (import cycle)

        global _running  # noqa: PLW0603
        from blitnoi import _caching  # noqa: PLC0415

        script = self._prepare()
        # A wrong configuration of the cache stops the lifespan's startup.
        _caching.configure_storage(self._cache_storage_manager, script_path=str(script))
        from blitnoi import _server_state  # noqa: PLC0415

        _server_state.configure()
        self._server = cli.start_background_server(script, self._forwarded_token)
        _running = True
        self._client = httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self._server.port}",
            # This client serves every visitor. Only cookies from the current
            # request may travel upstream; Set-Cookie goes back to its browser.
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
            timeout=None,  # noqa: S113 (the test's own server; a run takes what it takes)
        )

    async def _stop_server(self) -> None:
        global _running, _entrypoint  # noqa: PLW0603
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        if self._server is not None:
            server, self._server = self._server, None
            await asyncio.to_thread(server.stop)
            _running = False
            _entrypoint = None

    @contextlib.asynccontextmanager
    async def _combined_lifespan(self, _app: Any) -> Any:
        """Starts the server, then runs the app's lifespan."""
        self._start_server()
        try:
            if self._user_lifespan:
                async with self._user_lifespan(self) as state:
                    if state:
                        self._state.update(state)
                    yield
            else:
                yield
        finally:
            await self._stop_server()

    # ASGI.

    def _build_starlette_app(self) -> Any:
        from starlette.applications import Starlette  # noqa: PLC0415
        from starlette.routing import Route, WebSocketRoute  # noqa: PLC0415

        # Uvicorn builds the middleware stack before entering the lifespan.
        # Read the script's configuration before choosing the auth gate.
        self._prepare()
        # The app's routes first, then everything else goes to the server.
        routes = [
            *self._user_routes,
            WebSocketRoute("/{path:path}", self._proxy_websocket),
            Route("/{path:path}", self._proxy_http, methods=_HTTP_METHODS),
        ]
        from blitnoi import _config  # noqa: PLC0415

        middleware = list(self._user_middleware or [])
        from blitnoi import _gateway  # noqa: PLC0415

        _gateway.configure()
        if _config.get_option("blitnoi.auth.required"):
            from starlette.middleware import Middleware  # noqa: PLC0415

            # The gate applies in this front, to the app's own routes too
            # (docs/specs/speci_issue_8518.md, FR-29); the server applies it
            # to what goes to it.
            middleware.insert(0, Middleware(_Gate, routes=list(self._user_routes)))
        if _gateway.CHECKS_IDENTITY:
            from starlette.middleware import Middleware  # noqa: PLC0415

            # The gateway's assertion, before the gate it opens, for the
            # app's own routes too (docs/specs/gateway_contract.md, FR-10);
            # the server checks it again on what goes to it.
            middleware.insert(0, Middleware(_GatewayCheck))
        return Starlette(
            debug=self._debug,
            routes=routes,
            middleware=middleware,
            exception_handlers=self._exception_handlers,
            lifespan=None if self._external_lifespan else self._combined_lifespan,
        )

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """ASGI interface. Mounted on another framework without `lifespan()`,
        the app starts its server on its first request."""
        if self._starlette_app is None:
            try:
                self._starlette_app = self._build_starlette_app()
            except Exception:
                # A configuration that cannot be used stops the ASGI server,
                # which would take an error raised here for an app without a
                # lifespan, and serve on.
                if scope["type"] == "lifespan":
                    await receive()
                    await send(
                        {
                            "type": "lifespan.startup.failed",
                            "message": traceback.format_exc(),
                        }
                    )
                raise
        if scope["type"] in {"http", "websocket"} and self._server is None:
            if self._startup_lock is None:
                self._startup_lock = asyncio.Lock()
            async with self._startup_lock:
                if self._server is None:
                    if self._user_lifespan is not None:
                        _LOGGER.warning(
                            "Auto-starting runtime, but a user-provided lifespan was "
                            "configured. The lifespan hooks will be skipped. To use "
                            "your lifespan, mount the app using: "
                            "FastAPI(lifespan=streamlit_app.lifespan())"
                        )
                    self._start_server()
        await self._starlette_app(scope, receive, send)

    async def _proxy_http(self, request: Any) -> Any:
        """Hands a request to the server, and its response back."""
        import httpx  # noqa: PLC0415
        from starlette.background import BackgroundTask  # noqa: PLC0415
        from starlette.responses import (  # noqa: PLC0415
            PlainTextResponse,
            StreamingResponse,
        )

        query = request.scope.get("query_string", b"").decode("latin-1")
        url = _route_path(request.scope) + (f"?{query}" if query else "")
        https = _over_https(request.scope)
        dropped = {
            *_HOP_BY_HOP,
            _FORWARDED_CLIENT_IP,
            _FORWARDED_HOST,
            _FORWARDED_TOKEN,
        }
        if https:
            dropped.add(_FORWARDED_PROTO)
        headers = [
            (name, value)
            for name, value in request.headers.raw
            if name.decode("latin-1").lower() not in dropped
        ]
        if https:
            headers.append((_FORWARDED_PROTO.encode("latin-1"), b"https"))
        headers.append(
            (
                _FORWARDED_TOKEN.encode("latin-1"),
                self._forwarded_token.encode("latin-1"),
            )
        )
        # The `Host` the browser sent, which `server.allowedHosts` checks.
        if (host := request.headers.get("host")) is not None:
            headers.append((_FORWARDED_HOST.encode("latin-1"), host.encode("latin-1")))
        # The browser's address, which the sign-in pages throttle by
        # (docs/specs/speci_issue_8518.md, FR-29), never one a request names.
        if request.client is not None:
            headers.append(
                (
                    _FORWARDED_CLIENT_IP.encode("latin-1"),
                    request.client.host.encode("latin-1"),
                )
            )
        # The body goes on as it comes, never whole in memory: the server
        # holds it to its limits, upload size included, as it arrives.
        has_body = "content-length" in request.headers or (
            "transfer-encoding" in request.headers
        )
        body = _Body(request.stream()) if has_body else None
        upstream = self._client.build_request(
            request.method, url, headers=headers, content=body
        )
        try:
            response = await self._client.send(upstream, stream=True)
        except httpx.TransportError:
            # The server answers 413 to a body past its limit and closes the
            # connection before taking the rest, which loses the answer. A
            # server that cannot be reached took none of the body.
            if body is None or not body.started or body.finished:
                raise
            return PlainTextResponse("Request body too large", status_code=413)
        proxied = StreamingResponse(
            response.aiter_raw(),
            status_code=response.status_code,
            background=BackgroundTask(response.aclose),
        )
        proxied.raw_headers = [
            (name, value)
            for name, value in response.headers.raw
            if name.decode("latin-1").lower() not in _HOP_BY_HOP
        ]
        return proxied

    async def _proxy_websocket(self, websocket: Any) -> None:
        """Connects the browser's WebSocket to the server's."""
        import websockets  # noqa: PLC0415

        query = websocket.scope.get("query_string", b"").decode("latin-1")
        uri = f"ws://127.0.0.1:{self._server.port}{_route_path(websocket.scope)}"
        if query:
            uri += f"?{query}"
        raw_protocols = websocket.headers.get("sec-websocket-protocol")
        subprotocols = (
            [entry.strip() for entry in raw_protocols.split(",")]
            if raw_protocols
            else None
        )
        https = _over_https(websocket.scope)
        dropped = {
            *_WEBSOCKET_HEADERS,
            _FORWARDED_CLIENT_IP,
            _FORWARDED_HOST,
            _FORWARDED_TOKEN,
        }
        if https:
            dropped.add(_FORWARDED_PROTO)
        headers = [
            (name, value)
            for name, value in websocket.headers.items()
            if name not in dropped
        ]
        if https:
            headers.append((_FORWARDED_PROTO, "https"))
        headers.append((_FORWARDED_TOKEN, self._forwarded_token))
        if (host := websocket.headers.get("host")) is not None:
            headers.append((_FORWARDED_HOST, host))
        if (client := websocket.scope.get("client")) is not None:
            headers.append((_FORWARDED_CLIENT_IP, client[0]))
        try:
            upstream = await websockets.connect(
                uri,
                subprotocols=subprotocols,
                origin=websocket.headers.get("origin"),
                additional_headers=headers,
                max_size=None,
                ping_interval=None,
                compression=None,
            )
        except websockets.InvalidStatus:
            # Refused, for its origin: so is the browser.
            await websocket.close()
            return
        # Browsers keep the cookies of the upstream handshake: each
        # Set-Cookie is preserved separately.
        response = upstream.response
        cookies = (
            [
                (b"set-cookie", value.encode("latin-1"))
                for value in response.headers.get_all("Set-Cookie")
            ]
            if response is not None
            else []
        )
        await websocket.accept(subprotocol=upstream.subprotocol, headers=cookies)

        async def browser_to_server() -> None:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    return
                data = message.get("bytes")
                await upstream.send(data if data is not None else message.get("text"))

        async def server_to_browser() -> None:
            with contextlib.suppress(websockets.ConnectionClosed):
                async for data in upstream:
                    if isinstance(data, bytes):
                        await websocket.send_bytes(data)
                    else:
                        await websocket.send_text(data)

        tasks = [
            asyncio.ensure_future(browser_to_server()),
            asyncio.ensure_future(server_to_browser()),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await upstream.close()
            with contextlib.suppress(Exception):
                await websocket.close(code=upstream.close_code or 1000)


class _Gate:
    """`blitnoi.auth.required` for the routes of an `st.App`: a visitor who
    has not signed in gets none of them, but those below
    `blitnoi.auth.publicPaths`."""

    def __init__(self, app: Any, routes: list[Any]) -> None:
        self._app = app
        self._routes = routes

    def _is_ours(self, scope: Any) -> bool:
        from starlette.routing import Match  # noqa: PLC0415

        return any(route.matches(scope)[0] != Match.NONE for route in self._routes)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] not in {"http", "websocket"} or not self._is_ours(scope):
            await self._app(scope, receive, send)
            return
        from blitnoi import _auth, _config  # noqa: PLC0415

        path = _route_path(scope)
        # Prefixes of whole segments: "pub" opens /pub/..., not /public.
        public = [
            "/" + str(prefix).strip("/")
            for prefix in _config.get_option("blitnoi.auth.publicPaths") or []
        ]
        headers = [
            (name.decode("latin-1"), value.decode("latin-1"))
            for name, value in scope.get("headers", [])
        ]
        # A viewer the gateway signed in is proven; one it did not, the
        # cookie cannot make one (docs/specs/gateway_contract.md, FR-7).
        signed = scope.get("blitnoi.gateway")
        allowed = any(
            prefix != "/" and (path == prefix or path.startswith(prefix + "/"))
            for prefix in public
        ) or (
            bool(signed.get("is_logged_in"))
            if isinstance(signed, dict)
            else await asyncio.to_thread(_auth.has_identity, headers)
        )
        if allowed:
            await self._app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            # Before the handshake is accepted: the browser gets 403.
            await send({"type": "websocket.close", "code": 1008})
            return
        from starlette.responses import PlainTextResponse  # noqa: PLC0415

        response = PlainTextResponse(
            "Unauthorized", status_code=401, headers={"WWW-Authenticate": "Cookie"}
        )
        await response(scope, receive, send)


class _GatewayCheck:
    """The gateway's assertion in the front of an `st.App`
    (docs/specs/gateway_contract.md, FR-10): refused as the server refuses
    it, and, verified, its claims in `scope["blitnoi.gateway"]` for the
    app's routes."""

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self._app(scope, receive, send)
            return
        from blitnoi import _blitnoi, _gateway  # noqa: PLC0415

        path = _route_path(scope)
        if _gateway.is_exempt(path):
            await self._app(scope, receive, send)
            return
        name = _gateway.header_name().encode("latin-1")
        tokens = [
            value for key, value in scope.get("headers", []) if key.lower() == name
        ]
        if not tokens:
            if _gateway.REQUIRED:
                _blitnoi.gateway_refuse_missing(path)
                await _refuse(scope, receive, send)
                return
            await self._app(scope, receive, send)
            return
        try:
            if len(tokens) > 1:
                raise ValueError("malformed")  # noqa: TRY301 (the except below handles it with the others)
            user_info, addr = _blitnoi.gateway_verify(tokens[0].decode("latin-1"), path)
        except ValueError:
            await _refuse(scope, receive, send)
            return
        scope["blitnoi.gateway"] = _gateway.claims_of(user_info, addr)
        await self._app(scope, receive, send)


async def _refuse(scope: Any, receive: Any, send: Any) -> None:
    """401, with nothing of why; a WebSocket is closed before it is
    accepted."""
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    from starlette.responses import PlainTextResponse  # noqa: PLC0415

    await PlainTextResponse("Unauthorized", status_code=401)(scope, receive, send)


class _Body:
    """A request's body as it comes, which tells whether it began to go,
    and whether it all went."""

    def __init__(self, chunks: Any) -> None:
        self._chunks = chunks
        self.started = False
        self.finished = False

    async def __aiter__(self) -> Any:
        self.started = True
        async for chunk in self._chunks:
            yield chunk
        self.finished = True


def _over_https(scope: Any) -> bool:
    """Whether the ASGI server took the request over TLS, or was told so by
    a proxy it trusts: the server behind, reached over plain HTTP, would not
    know."""
    return scope.get("scheme") in {"https", "wss"}


def _route_path(scope: Any) -> str:
    """The request's path within the app, without the path it is mounted at."""
    path = scope["path"]
    root_path = scope.get("root_path", "")
    if root_path and path.startswith(root_path):
        path = path[len(root_path) :] or "/"
    return cast("str", path)


def _validate_run_config(run_config: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validates the config options given to `App.run()`, as Streamlit does."""
    from blitnoi._config import OPTIONS  # noqa: PLC0415

    if run_config is None:
        return {}
    if not isinstance(run_config, Mapping):
        raise StreamlitInvalidParameterTypeError(
            "config", type(run_config).__name__, ["Mapping", "None"]
        )
    validated = dict(run_config)
    for key in validated:
        option = OPTIONS.get(key)
        if option is None:
            raise StreamlitAPIException(
                f"Unrecognized config option: {key!r}",
                error_id="app-run-unrecognized-config-option",
            )
        _default, _type, _scriptable, sensitive, _multiple, env_var = option
        if sensitive:
            raise StreamlitAPIException(
                f"Setting {key!r} option using App.run(config=...) is not "
                "allowed. Set this option in the configuration file or environment "
                f"variable: {env_var!r}",
                error_id="app-run-sensitive-config-option",
            )
    return validated


class LifespanThread:
    """Runs an app's lifespan on an event loop of its own, while Blitnoï's
    server serves the app."""

    def __init__(self, app: App) -> None:
        self._app = app
        self._loop = asyncio.new_event_loop()
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run, name="AppLifespan", daemon=True
        )

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._main())

    async def _main(self) -> None:
        self._stop = asyncio.Event()
        lifespan = self._app._user_lifespan
        try:
            if lifespan is None:
                self._ready.set()
                await self._stop.wait()
                return
            async with lifespan(self._app) as state:
                if state:
                    self._app._state.update(state)
                self._ready.set()
                await self._stop.wait()
        except BaseException as error:  # noqa: BLE001
            self._error = error
            self._ready.set()

    def start(self) -> None:
        self._thread.start()
        self._ready.wait()
        if self._error is not None:
            raise self._error

    # How long the server waits for the lifespan's exit before leaving
    # without it: a pool whose close never returns must not hold Ctrl-C up.
    STOP_TIMEOUT = 10.0

    def stop(self) -> None:
        if self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(self.STOP_TIMEOUT)
        if self._thread.is_alive():
            _LOGGER.warning(
                "The app's lifespan did not finish in %g seconds: exiting without it.",
                self.STOP_TIMEOUT,
            )
            return
        self._loop.close()


# Finding the app of a launcher script, as Streamlit's `app_discovery`.

_PREFERRED_APP_NAMES = ("app", "streamlit_app")
_KNOWN_ASGI_APP_CLASSES: tuple[str, ...] = (
    "blitnoi.App",
    "blitnoi.starlette.App",
    "blitnoi._app.App",
    "fastapi.FastAPI",
    "fastapi.applications.FastAPI",
    "starlette.applications.Starlette",
)


def _call_name_parts(node: ast.Call) -> tuple[str, ...] | None:
    func = node.func
    parts: list[str] = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if isinstance(func, ast.Name):
        parts.append(func.id)
        return tuple(reversed(parts))
    return None


def _imports(tree: ast.AST) -> dict[str, str]:
    imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                imports[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return imports


def _is_asgi_app_call(node: ast.Call, imports: dict[str, str]) -> bool:
    parts = _call_name_parts(node)
    if not parts:
        return False
    first, rest = parts[0], parts[1:]
    base = imports.get(first, first)
    resolved = f"{base}.{'.'.join(rest)}" if rest else base
    return resolved in _KNOWN_ASGI_APP_CLASSES


def discover_asgi_app(path: Path) -> tuple[str, str] | None:
    """The module and name of the ASGI app a script assigns, if any, found
    without running the script: `app` or `streamlit_app` first, else the
    first one."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return None
    imports = _imports(tree)
    assignments: dict[str, int] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and _is_asgi_app_call(node.value, imports)
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments[target.id] = node.lineno
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.value, ast.Call)
            and _is_asgi_app_call(node.value, imports)
            and isinstance(node.target, ast.Name)
        ):
            assignments[node.target.id] = node.lineno
    if not assignments:
        return None
    module = path.resolve().stem
    if module == "__init__":
        module = path.resolve().parent.stem
    for name in _PREFERRED_APP_NAMES:
        if name in assignments:
            return module, name
    return module, min(assignments.items(), key=operator.itemgetter(1))[0]
