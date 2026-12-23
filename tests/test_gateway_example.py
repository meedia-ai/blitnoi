# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The example gateway in front of an app (examples/gateway/), end to end:
the walkthrough of docs/gateway.md, as a test
(docs/specs/gateway_contract.md, §10)."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import session_socket
import websockets as _websockets
from server_utils import free_port
from test_gateway import APP, request, run, shown, status_of, wait_for

from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

websockets = session_socket.websockets_module(_websockets)

pytest.importorskip("jwt")
pytest.importorskip("starlette")
pytest.importorskip("uvicorn")
pytest.importorskip("httpx")

GATEWAY = Path(__file__).parent.parent / "examples" / "gateway" / "gateway.py"
CONTROL = "control-token-of-the-example"
ADMIN = "admin-token-of-the-example"


def admin(port: int, action: str, query: str = "") -> tuple[int, dict]:
    status, body = request(
        port,
        f"/_gateway/{action}{query}",
        method="POST",
        headers={"Authorization": f"Bearer {ADMIN}"},
    )
    return status, json.loads(body) if body.startswith(b"{") else {}


@pytest.fixture
def deployed(tmp_path: Path):
    """The app, then the gateway in front of it, as the guide starts them."""
    subprocess.run(
        [sys.executable, str(GATEWAY), "keygen", str(tmp_path / "keys")],
        check=True,
        capture_output=True,
    )
    (tmp_path / "app.py").write_text(APP, encoding="utf-8")
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        "[blitnoi.gateway]\n"
        f'publicKey = "{(tmp_path / "keys" / "public.pem").as_posix()}"\n'
        'issuer = "https://gateway.example"\n'
        'audience = "sales"\n'
        f'readyFile = "{(tmp_path / "ready.json").as_posix()}"\n',
        encoding="utf-8",
    )
    app_port, gateway_port = free_port(), free_port()
    environment = {
        **os.environ,
        "STREAMLIT_BLITNOI_GATEWAY_CONTROL_TOKEN": CONTROL,
        "BLITNOI_CONTROL_TOKEN": CONTROL,
        "GATEWAY_ADMIN_TOKEN": ADMIN,
    }
    processes = []
    log = (tmp_path / "stderr.log").open("wb")
    try:
        processes.append(
            subprocess.Popen(
                [sys.executable, "-m", "blitnoi", "run", "app.py",
                 "--server.headless", "true", "--server.port", str(app_port)],
                cwd=tmp_path, env=environment, stdout=subprocess.DEVNULL, stderr=log,
            )
        )  # fmt: skip
        # The supervisor waits for the ready file, then for the health check.
        wait_for((tmp_path / "ready.json").exists, 60)
        assert (
            json.loads((tmp_path / "ready.json").read_text(encoding="utf-8"))["port"]
            == app_port
        )
        wait_for(lambda: status_of(app_port, "/_stcore/health") == 200, 60)
        processes.append(
            subprocess.Popen(
                [sys.executable, str(GATEWAY), "serve",
                 "--app", f"http://127.0.0.1:{app_port}",
                 "--key", str(tmp_path / "keys" / "private.pem"),
                 "--port", str(gateway_port)],
                env=environment, stdout=subprocess.DEVNULL, stderr=log,
            )
        )  # fmt: skip
        wait_for(lambda: status_of(gateway_port, "/_stcore/health") == 200, 60)
        yield app_port, gateway_port
    finally:
        for process in processes:
            process.terminate()
            process.wait(timeout=30)
        log.close()


def through(port: int):
    return websockets.connect(
        f"ws://127.0.0.1:{port}/_stcore/stream",
        subprotocols=["streamlit"],
        origin=f"http://127.0.0.1:{port}",
    )


def test_an_app_behind_the_example_gateway(deployed):
    app_port, gateway_port = deployed
    # Around the gateway, nothing; through it, the app.
    assert status_of(app_port, "/") == 401
    assert status_of(gateway_port, "/") == 200
    assert status_of(gateway_port, "/_gateway/drain") == 401

    async def scenario():
        async with through(gateway_port) as socket:
            seen = await run(socket)
            assert shown(seen)["user"]["sub"] == "alice"
            assert shown(seen)["user"]["roles"] == ["analyst"]
            # The address the gateway signed: the loopback, which
            # st.context.ip_address hides, as Streamlit does.
            assert shown(seen)["ip"] is None
            # The viewer's roles change: their session gets them.
            assert admin(gateway_port, "roles", "?roles=admin,analyst") == (
                200,
                {"updated": 1},
            )
            seen = await run(socket, ask=False)
            assert shown(seen)["user"]["roles"] == ["admin", "analyst"]
            # Draining: a new browser waits; this one goes on.
            assert admin(gateway_port, "drain") == (200, {"draining": True})
            with pytest.raises(websockets.exceptions.InvalidStatus):
                async with through(gateway_port):
                    pass
            await run(socket)
            assert admin(gateway_port, "undrain") == (200, {"draining": False})
            # The viewer may no longer open the app.
            assert admin(gateway_port, "end") == (200, {"ended": 1})
            closed = ForwardMsg()
            closed.ParseFromString(await asyncio.wait_for(socket.recv(), timeout=5))
            assert closed.auth_redirect.url == "/"

    asyncio.run(scenario())
    status, state = admin(gateway_port, "status")
    assert status == 200
    assert state["contract"] == 1
