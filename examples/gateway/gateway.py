# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A gateway in front of one Blitnoï app: the example of
docs/specs/gateway_contract.md, not a product.

It signs who the viewer is on every request it forwards, as an Ed25519
JSON Web Token in the header `X-Blitnoi-Assertion`, and proxies HTTP and the
WebSocket to the app. Its own routes, below `/_gateway/`, drive the app's
control endpoint: drain it, give a viewer new roles, end their sessions.
Everyone is the same viewer here, `GATEWAY_USER`: a real gateway signs in
whoever comes, with SAML, OpenID Connect or Kerberos, and decides who may
open which app.

    python examples/gateway/gateway.py keygen keys/
    python examples/gateway/gateway.py serve --app http://127.0.0.1:8501 \\
        --key keys/private.pem --audience sales --port 8000

Its settings come from the command line; the tokens, from the environment:
`BLITNOI_CONTROL_TOKEN`, the app's `blitnoi.gateway.controlToken`, and
`GATEWAY_ADMIN_TOKEN`, which its own routes ask for. Needs Starlette,
uvicorn, httpx, websockets and PyJWT with `cryptography`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import jwt
import websockets
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

HEADER = "x-blitnoi-assertion"
ISSUER = "https://gateway.example"
# Headers of one hop, which a proxy does not pass on.
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length",
}  # fmt: skip
# How long an assertion lives, and how long before its end a new one is made.
LIFETIME = 120
RENEW_BEFORE = 30


class Signer:
    """Signs the viewer's identity, and reuses an assertion until shortly
    before it expires, as the runtime remembers it until then."""

    def __init__(self, key: Ed25519PrivateKey, audience: str) -> None:
        self.key = key
        self.audience = audience
        self.roles = os.environ.get("GATEWAY_ROLES", "analyst").split(",")
        self.user = os.environ.get("GATEWAY_USER", "alice")
        # The assertions made, by the viewer's address, and when they end.
        self._made: dict[str | None, tuple[str, int]] = {}

    def assertion(self, address: str | None = None) -> str:
        now = int(time.time())
        made = self._made.get(address)
        if made is not None and now < made[1] - RENEW_BEFORE:
            return made[0]
        claims = {
            "iss": ISSUER,
            "aud": self.audience,
            "iat": now,
            "exp": now + LIFETIME,
            "sub": self.user,
            "preferred_username": self.user,
            "roles": self.roles,
        }
        if address:
            claims["addr"] = address
        token = jwt.encode(claims, self.key, algorithm="EdDSA")
        self._made[address] = (token, now + LIFETIME)
        return token

    def set_roles(self, roles: list[str]) -> None:
        self.roles = roles
        self._made.clear()


def build(app_url: str, signer: Signer) -> Starlette:
    upstream = app_url.rstrip("/")
    control_token = os.environ.get("BLITNOI_CONTROL_TOKEN", "")
    admin_token = os.environ.get("GATEWAY_ADMIN_TOKEN", "")
    client = httpx.AsyncClient(base_url=upstream, timeout=None)

    def admin(request: Request) -> bool:
        return (
            bool(admin_token)
            and request.headers.get("authorization") == f"Bearer {admin_token}"
        )

    async def call(route: str, body: dict | None = None) -> JSONResponse:
        """A route of the app's control endpoint."""
        answer = await client.request(
            "GET" if route == "status" else "POST",
            f"/_blitnoi/control/{route}",
            json=body,
            headers={"Authorization": f"Bearer {control_token}"},
        )
        return JSONResponse(answer.json(), status_code=answer.status_code)

    async def control(request: Request) -> PlainTextResponse | JSONResponse:
        if not admin(request):
            return PlainTextResponse("Unauthorized", status_code=401)
        action = request.path_params["action"]
        if action in {"status", "drain", "undrain"}:
            return await call(action)
        if action == "roles":
            # The viewer's roles changed: their open sessions get them.
            roles = [
                role
                for role in request.query_params.get("roles", "").split(",")
                if role
            ]
            signer.set_roles(roles)
            return await call("sessions/identity", {"assertion": signer.assertion()})
        if action == "end":
            # The viewer may no longer open the app.
            return await call("sessions/end", {"sub": signer.user})
        return PlainTextResponse("Not Found", status_code=404)

    async def proxy_http(request: Request) -> StreamingResponse:
        # The header a browser sent is replaced: only the gateway signs.
        headers = [
            (name, value)
            for name, value in request.headers.items()
            if name not in HOP_BY_HOP and name != HEADER
        ]
        address = request.client.host if request.client else None
        headers.append((HEADER, signer.assertion(address)))
        upstream_request = client.build_request(
            request.method,
            request.url.path,
            params=request.url.query,
            headers=headers,
            content=request.stream(),
        )
        response = await client.send(upstream_request, stream=True)
        return StreamingResponse(
            response.aiter_raw(),
            status_code=response.status_code,
            headers={
                name: value
                for name, value in response.headers.items()
                if name.lower() not in HOP_BY_HOP
            },
            background=None,
        )

    async def proxy_websocket(socket: WebSocket) -> None:
        # Refusing a page of another site before anything else, as the app
        # would: the gateway speaks to the app with the app's origin.
        origin = socket.headers.get("origin", "")
        if urlsplit(origin).netloc != socket.headers.get("host", ""):
            await socket.close(code=1008)
            return
        protocols = [
            entry.strip()
            for entry in socket.headers.get("sec-websocket-protocol", "").split(",")
            if entry.strip()
        ]
        headers = [
            (name, value)
            for name, value in socket.headers.items()
            if name in {"cookie", "user-agent", "accept-language"}
        ]
        address = socket.client.host if socket.client else None
        headers.append((HEADER, signer.assertion(address)))
        target = urlsplit(upstream)
        scheme = "wss" if target.scheme == "https" else "ws"
        query = socket.url.query
        uri = f"{scheme}://{target.netloc}{socket.url.path}" + (
            f"?{query}" if query else ""
        )
        try:
            app_socket = await websockets.connect(
                uri,
                subprotocols=protocols or None,
                origin=f"{target.scheme}://{target.netloc}",
                additional_headers=headers,
                max_size=None,
                compression=None,
            )
        except websockets.InvalidStatus as refused:
            # Draining (503), or refused: the browser tries again.
            await socket.close(
                code=1013 if refused.response.status_code == 503 else 1008
            )
            return
        await socket.accept(subprotocol=app_socket.subprotocol)

        async def to_app() -> None:
            while True:
                message = await socket.receive()
                if message["type"] == "websocket.disconnect":
                    return
                data = message.get("bytes")
                await app_socket.send(data if data is not None else message.get("text"))

        async def to_browser() -> None:
            with contextlib.suppress(websockets.ConnectionClosed):
                async for data in app_socket:
                    if isinstance(data, bytes):
                        await socket.send_bytes(data)
                    else:
                        await socket.send_text(data)

        tasks = [asyncio.create_task(to_app()), asyncio.create_task(to_browser())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await app_socket.close()
            with contextlib.suppress(Exception):
                await socket.close(code=app_socket.close_code or 1000)

    return Starlette(
        routes=[
            Route("/_gateway/{action}", control, methods=["GET", "POST"]),
            WebSocketRoute("/{path:path}", proxy_websocket),
            Route(
                "/{path:path}",
                proxy_http,
                methods=["GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
            ),
        ],
    )


def keygen(folder: Path) -> None:
    """Writes a key pair: the private key, the gateway's, and the public
    key, which `blitnoi.gateway.publicKey` names."""
    folder.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    private = folder / "private.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    private.chmod(0o600)
    (folder / "public.pem").write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    print(f"Wrote {private} and {folder / 'public.pem'}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    keys = commands.add_parser("keygen", help="write a key pair")
    keys.add_argument("folder", type=Path)
    serve = commands.add_parser("serve", help="proxy one app")
    serve.add_argument("--app", default="http://127.0.0.1:8501", help="the app's URL")
    serve.add_argument("--key", type=Path, required=True, help="the private key")
    serve.add_argument("--audience", default="sales", help="the app's identifier")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.command == "keygen":
        keygen(args.folder)
        return
    import uvicorn  # noqa: PLC0415

    key = serialization.load_pem_private_key(args.key.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        sys.exit(f"{args.key} is not an Ed25519 private key")
    uvicorn.run(
        build(args.app, Signer(key, args.audience)), port=args.port, log_level="warning"
    )


if __name__ == "__main__":
    main()
