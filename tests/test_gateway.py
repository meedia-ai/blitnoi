# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The runtime behind a gateway (docs/specs/gateway_contract.md), on a
running server: the identity the gateway signs, the control endpoint of a
supervisor, the audit log and the ready file."""

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import session_socket
import websockets as _websockets
from server_utils import free_port
from websockets.exceptions import InvalidStatus

from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

websockets = session_socket.websockets_module(_websockets)

jwt = pytest.importorskip("jwt")
serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")

BLITNOI = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true"]
ISSUER = "https://gateway.test"
TOKEN = "control-token-for-the-tests"
KEY = ed25519.Ed25519PrivateKey.generate()
PNG = (
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)

APP = f"""\
import json

import blitnoi as st

q = st.query_params
st.text(
    json.dumps(
        {{
            "user": {{key: st.user[key] for key in st.user}},
            "ip": st.context.ip_address,
            "assertion_seen": any(
                name.lower() == "x-blitnoi-assertion" for name in st.context.headers
            ),
        }},
        sort_keys=True,
    )
)
if q.get("login"):
    st.login()
if q.get("logout"):
    st.logout()
if q.get("record"):
    st.ext.audit.record("exported", rows=3, note="a b\\nc")
if q.get("image"):
    st.image(bytes.fromhex("{PNG}"))
if q.get("other"):
    st.text("other page")
"""


def pem(key=KEY) -> str:
    return (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        .decode()
    )


def sign(
    sub: str | None = "alice",
    roles: tuple[str, ...] = ("analyst",),
    *,
    audience: str = "sales",
    key=KEY,
    lifetime: int = 120,
    **more,
) -> str:
    now = int(time.time())
    # An expired assertion was issued before it expired.
    issued = now - 120 if lifetime < 0 else now
    claims = {"iss": ISSUER, "aud": audience, "iat": issued, "exp": now + lifetime}
    if sub is not None:
        claims |= {"sub": sub, "preferred_username": sub, "roles": list(roles)}
    claims |= {"addr": "10.0.4.17", **more}
    return jwt.encode(claims, key, algorithm="EdDSA")


@pytest.fixture
def app(tmp_path: Path) -> Path:
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    (tmp_path / "gateway.pem").write_text(pem(), encoding="utf-8")
    return script


def configure(app: Path, extra: str = "", **gateway: object) -> None:
    options = {
        "publicKey": str(app.parent / "gateway.pem"),
        "issuer": ISSUER,
        "audience": "sales",
        **gateway,
    }
    lines = ["[blitnoi.gateway]"]
    lines += [f"{name} = {json.dumps(value)}" for name, value in options.items()]
    folder = app.parent / ".streamlit"
    folder.mkdir(exist_ok=True)
    (folder / "config.toml").write_text(
        "\n".join(lines) + "\n" + extra, encoding="utf-8"
    )


@contextlib.contextmanager
def serving(app: Path, port: int, *options: str, env: dict[str, str] | None = None):
    """The server, its standard error in a file the test reads."""
    log = app.parent / "stderr.log"
    command = [*BLITNOI, str(app), "--server.port", str(port), *options]
    environment = {
        **os.environ,
        "STREAMLIT_BLITNOI_GATEWAY_CONTROL_TOKEN": TOKEN,
        **(env or {}),
    }
    with log.open("wb") as stderr:
        process = subprocess.Popen(
            command,
            cwd=app.parent,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            env=environment,
        )
        try:
            deadline = time.monotonic() + 60
            while status_of(port, "/_stcore/health") != 200:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(
                        f"the server did not start:\n{log.read_text(encoding='utf-8')}"
                    )
                time.sleep(0.2)
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=30)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()


def request(
    port: int,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: object = None,
) -> tuple[int, bytes]:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        method=method,
        headers=headers or {},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def status_of(port: int, path: str, **kwargs) -> int:
    try:
        return request(port, path, **kwargs)[0]
    except OSError:
        return 0


def signed(token: str) -> dict[str, str]:
    return {"X-Blitnoi-Assertion": token}


def control(
    port: int,
    route: str,
    body: object = None,
    token: str = TOKEN,
    method: str | None = None,
):
    method = method or ("GET" if route == "status" else "POST")
    status, data = request(
        port,
        f"/_blitnoi/control/{route}",
        method=method,
        headers={"Authorization": f"Bearer {token}"},
        body=body if method == "POST" else None,
    )
    return status, json.loads(data) if data.startswith(b"{") else data


def connect(port: int, token: str | None, session_id: str | None = None):
    protocols = ["streamlit"] if session_id is None else ["streamlit", "x", session_id]
    return websockets.connect(
        f"ws://127.0.0.1:{port}/_stcore/stream",
        subprotocols=protocols,
        origin=f"http://127.0.0.1:{port}",
        additional_headers=signed(token) if token else {},
    )


async def run(socket, query_string: str = "", *, ask: bool = True) -> dict:
    """A run, as the browser asks for it: the session's ID, its texts, the
    media it shows and where it sends the browser."""
    if ask:
        rerun = BackMsg()
        rerun.rerun_script.query_string = query_string
        rerun.rerun_script.widget_states.SetInParent()
        await socket.send(rerun.SerializeToString())
    seen = {"session_id": "", "texts": [], "media": [], "redirect": None}
    finished = False
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(socket.recv(), timeout=30))
        kind = message.WhichOneof("type")
        if kind == "new_session":
            seen["session_id"] = message.new_session.initialize.session_id
            seen["texts"], seen["media"] = [], []
        elif kind == "auth_redirect":
            seen["redirect"] = message.auth_redirect.url
        elif kind == "delta":
            element = message.delta.new_element
            if element.WhichOneof("type") == "text":
                seen["texts"].append(element.text.body)
            elif element.WhichOneof("type") == "imgs":
                seen["media"].append(element.imgs.imgs[0].url)
        elif kind == "script_finished":
            finished = True
        elif (
            kind == "session_status_changed"
            and finished
            and not message.session_status_changed.script_is_running
        ):
            return seen


async def session_of(socket, query: str = "") -> tuple[str, dict]:
    """The session's ID and what its run showed, read as the browser does."""
    seen = await run(socket, query)
    return seen["session_id"], seen


def shown(seen: dict) -> dict:
    return json.loads(seen["texts"][0])


def wait_for(condition, timeout: float = 15) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("the condition did not hold in time")
        time.sleep(0.1)


# The signed identity (§3).


def test_the_viewer_is_the_one_the_gateway_signed(app):
    configure(app)
    port = free_port()

    async def scenario():
        async with connect(port, sign(roles=("sales", "admin"))) as socket:
            _, seen = await session_of(socket)
        assert shown(seen) == {
            "assertion_seen": False,
            "ip": "10.0.4.17",
            "user": {
                "is_logged_in": True,
                "preferred_username": "alice",
                "provider": "gateway",
                "roles": ["admin", "sales"],
                "sub": "alice",
            },
        }
        # Without a sub, an anonymous viewer.
        async with connect(port, sign(sub=None)) as socket:
            _, seen = await session_of(socket)
        assert shown(seen)["user"] == {"is_logged_in": False}

    with serving(app, port):
        asyncio.run(scenario())


def test_required_refuses_what_went_around_the_gateway(app):
    configure(app)
    port = free_port()
    with serving(app, port):
        assert status_of(port, "/") == 401
        assert status_of(port, "/", headers=signed(sign())) == 200
        # The probes and the metrics need no assertion.
        assert status_of(port, "/_stcore/health") == 200
        assert status_of(port, "/healthz") == 200
        # Another app's assertion, an expired one, a forged one.
        assert status_of(port, "/", headers=signed(sign(audience="stock"))) == 401
        assert status_of(port, "/", headers=signed(sign(lifetime=-60))) == 401
        other = ed25519.Ed25519PrivateKey.generate()
        assert status_of(port, "/", headers=signed(sign(key=other))) == 401

        async def refused() -> int:
            # The session's socket, as Blitnoï's frontend opens it.
            with pytest.raises(InvalidStatus) as error:
                async with _websockets.connect(
                    f"ws://127.0.0.1:{port}/_blitnoi/session",
                    subprotocols=[session_socket.SUBPROTOCOL],
                    origin=f"http://127.0.0.1:{port}",
                ):
                    pass
            return error.value.response.status_code

        assert asyncio.run(refused()) == 401
        _, metrics = request(port, "/_stcore/metrics")
        text = metrics.decode()
        assert 'blitnoi_gateway_refusals_total{reason="missing"} 2' in text
        assert 'blitnoi_gateway_refusals_total{reason="audience"} 1' in text
        assert 'blitnoi_gateway_refusals_total{reason="expired"} 1' in text
        assert 'blitnoi_gateway_refusals_total{reason="signature"} 1' in text
    log = (app.parent / "stderr.log").read_text(encoding="utf-8")
    assert "Refused a request without a valid gateway assertion (missing): /" in log
    assert sign() not in log


def test_without_required_only_an_invalid_assertion_is_refused(app):
    configure(app, required=False)
    port = free_port()
    with serving(app, port):
        assert status_of(port, "/") == 200
        assert status_of(port, "/", headers=signed(sign(lifetime=-60))) == 401


def test_a_reconnection_takes_the_identity_the_gateway_signs_now(app):
    configure(app)
    port = free_port()

    async def scenario():
        async with connect(port, sign(roles=("analyst",))) as socket:
            session_id, seen = await session_of(socket, "image=1")
        image = seen["media"][0]
        # The same sub with other roles: the same session, the new roles.
        async with connect(port, sign(roles=("admin",)), session_id) as socket:
            again, seen = await session_of(socket, "image=1")
            assert again == session_id
            assert shown(seen)["user"]["roles"] == ["admin"]
            # The image shown to alice is still hers (FR-4).
            assert status_of(port, seen["media"][0], headers=signed(sign())) == 200
            assert (
                status_of(port, seen["media"][0], headers=signed(sign(sub="bob")))
                == 404
            )
        assert image
        # Another sub gets a session of its own.
        async with connect(port, sign(sub="bob"), session_id) as socket:
            other, seen = await session_of(socket)
        assert other != session_id
        assert shown(seen)["user"]["sub"] == "bob"

    with serving(app, port):
        asyncio.run(scenario())


def test_login_and_logout_go_to_the_gateway(app):
    configure(
        app,
        loginUrl="https://gateway.test/login",
        logoutUrl="https://gateway.test/logout",
    )
    port = free_port()

    async def scenario():
        async with connect(port, sign()) as socket:
            seen = await run(socket, "login=1")
        assert seen["redirect"].startswith("https://gateway.test/login?next=")
        assert "%2F" in seen["redirect"]
        async with connect(port, sign()) as socket:
            seen = await run(socket, "logout=1")
        assert seen["redirect"] == "https://gateway.test/logout"

    with serving(app, port):
        asyncio.run(scenario())


def test_the_gate_lets_a_signed_viewer_in_and_sends_others_to_the_gateway(app):
    configure(
        app,
        extra='[blitnoi.auth]\nrequired = true\nproviders = ["password"]\n',
        loginUrl="https://gateway.test/login",
    )
    port = free_port()
    with serving(app, port):
        assert status_of(port, "/", headers=signed(sign())) == 200
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/?a=1",
            headers={**signed(sign(sub=None)), "Accept": "text/html"},
        )

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        with pytest.raises(urllib.error.HTTPError) as answer:
            urllib.request.build_opener(NoRedirect).open(req, timeout=10)
        assert answer.value.code == 303
        assert answer.value.headers["Location"] == (
            "https://gateway.test/login?next=/%3Fa%3D1"
        )


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"publicKey": ""}, "blitnoi.gateway.issuer needs blitnoi.gateway.publicKey"),
        ({"issuer": ""}, "blitnoi.gateway.issuer is required with a public key"),
        ({"publicKey": "-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----"},
         "not an Ed25519 public key"),
        ({"publicKey": "/nowhere/gateway.pem"}, "cannot read"),
    ],
)  # fmt: skip
def test_a_wrong_configuration_stops_the_server(app, options, message):
    configure(app, **options)
    result = subprocess.run(
        [*BLITNOI, str(app), "--server.port", str(free_port())],
        cwd=app.parent,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode != 0
    assert message in result.stderr


def test_required_without_a_key_stops_the_server(app):
    folder = app.parent / ".streamlit"
    folder.mkdir()
    (folder / "config.toml").write_text(
        "[blitnoi.gateway]\nrequired = true\n", encoding="utf-8"
    )
    result = subprocess.run(
        [*BLITNOI, str(app), "--server.port", str(free_port())],
        cwd=app.parent,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode != 0
    assert "blitnoi.gateway.required needs blitnoi.gateway.publicKey" in result.stderr


# The control endpoint (§4).


def test_the_control_endpoint_exists_only_with_its_token(app):
    configure(app, extra='[server]\nallowedHosts = ["apps.example.org"]\n')
    port = free_port()
    with serving(app, port):
        assert control(port, "status", token="wrong")[0] == 401
        status, state = control(port, "status")
        assert status == 200
        assert state["contract"] == 1
        assert state["draining"] is False
        assert state["sessions"] == {"connected": 0, "parked": 0}
        assert state["runs"] == {"executing": 0, "waiting": 0}
        assert state["tasks"] == 0
        assert state["pid"] > 0
        assert state["started"].endswith("Z")
        assert state["idle_seconds"] >= 0
        assert control(port, "sessions/end", {"sub": 3})[0] == 400
        assert control(port, "sessions/end", {"all": True, "url": "//evil"})[0] == 400
        assert control(port, "sessions/identity", {"assertion": "x"})[0] == 400

    # An empty token stops the server, as an empty metricsToken does.
    result = subprocess.run(
        [*BLITNOI, str(app), "--server.port", str(free_port())],
        cwd=app.parent,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**os.environ, "STREAMLIT_BLITNOI_GATEWAY_CONTROL_TOKEN": ""},
    )
    assert result.returncode != 0
    assert "blitnoi.gateway.controlToken is empty" in result.stderr


def test_without_a_token_the_endpoint_is_not_there(app):
    configure(app)
    port = free_port()
    environment = dict(os.environ)
    environment.pop("STREAMLIT_BLITNOI_GATEWAY_CONTROL_TOKEN", None)
    log = app.parent / "stderr.log"
    with log.open("wb") as stderr:
        process = subprocess.Popen(
            [*BLITNOI, str(app), "--server.port", str(port)],
            cwd=app.parent,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            env=environment,
        )
        try:
            wait_for(lambda: status_of(port, "/_stcore/health") == 200, 60)
            assert control(port, "status")[0] == 404
        finally:
            process.terminate()
            process.wait(timeout=30)


CHECKED = """\
import json
import os

import blitnoi as st

folder = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(folder, "seen.jsonl"), "a") as seen:
    seen.write(
        json.dumps(
            {
                "user": {key: st.user[key] for key in st.user},
                "ip": st.context.ip_address,
            }
        )
        + "\\n"
    )
st.text("checked")
try:
    with open(os.path.join(folder, "how")) as file:
        how = file.read().strip()
except OSError:
    how = ""
if how == "raise":
    raise RuntimeError("no such table: sales\\nand a second line")
if how == "import":
    import a_package_nobody_installed
if how == "stop":
    st.stop()
if how == "slow":
    import time

    time.sleep(3)
"""


def test_a_supervisor_has_the_script_run_before_any_viewer(app):
    """`check` runs the script once, as the viewer an assertion names, and
    says whether the run ended without an exception, and which (FR-24)."""
    app.write_text(CHECKED, encoding="utf-8")
    configure(app)
    folder = app.parent
    port = free_port()

    def check(how: str = "", **body: object):
        (folder / "how").write_text(how, encoding="utf-8")
        (folder / "seen.jsonl").unlink(missing_ok=True)
        answer = control(port, "check", body)
        seen = folder / "seen.jsonl"
        runs = (
            [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines()]
            if seen.exists()
            else []
        )
        return answer, runs

    with serving(app, port):
        assert control(port, "check", {}, token="wrong")[0] == 401
        # As the viewer the gateway signs: an app of a gateway counts on one.
        answer, runs = check(assertion=sign(roles=("analyst", "admin")))
        assert answer == (200, {"ok": True})
        assert len(runs) == 1
        assert runs[0]["user"] == {
            "is_logged_in": True,
            "provider": "gateway",
            "sub": "alice",
            "preferred_username": "alice",
            "roles": ["admin", "analyst"],
        }
        assert runs[0]["ip"] == "10.0.4.17"
        # Without one: a viewer who is not signed in.
        answer, runs = check()
        assert answer == (200, {"ok": True})
        assert runs[0]["user"] == {"is_logged_in": False}
        # What went wrong, in a line.
        assert check("raise", assertion=sign())[0] == (
            200,
            {"ok": False, "error": "RuntimeError: no such table: sales"},
        )
        status, answer = check("import", assertion=sign())[0]
        assert status == 200
        assert answer["ok"] is False
        assert answer["error"].startswith("ModuleNotFoundError: No module named")
        # Stopping is no failure.
        assert check("stop", assertion=sign())[0] == (200, {"ok": True})
        # A run that does not end in the time given; the next one waits
        # for it, and runs.
        assert check("slow", assertion=sign(), timeout=1)[0] == (
            200,
            {"ok": False, "error": "the run did not end in 1 seconds"},
        )
        assert check(assertion=sign())[0] == (200, {"ok": True})
        # A script that does not compile.
        app.write_text("import blitnoi as st\nst.text(\n", encoding="utf-8")
        status, answer = control(port, "check", {"assertion": sign()})
        assert status == 200
        assert answer["ok"] is False
        assert answer["error"].startswith("SyntaxError")
        app.write_text(CHECKED, encoding="utf-8")
        # What is not a check: another app's assertion, an expired one, a
        # time that is none.
        for body in (
            {"assertion": sign(audience="stock")},
            {"assertion": sign(lifetime=-60)},
            {"assertion": 3},
            {"timeout": 0},
            {"timeout": 601},
            {"timeout": "long"},
        ):
            assert control(port, "check", body)[0] == 400, body
        # The session of a check is gone with it, and no browser saw it.
        sessions = control(port, "status")[1]["sessions"]
        assert sessions["connected"] == 0
        assert sessions["parked"] == 0


def test_a_control_token_needs_no_key(app):
    """A supervisor of an app that keeps its own sign-in sets the token
    alone: the control endpoint answers, and requests need no assertion."""
    port = free_port()
    with serving(app, port):
        assert status_of(port, "/") == 200
        status, state = control(port, "status")
        assert status == 200
        assert state["contract"] == 1
        assert control(port, "drain") == (200, {"draining": True})
        # No key: no assertion can be verified.
        assert control(port, "sessions/identity", {"assertion": sign()})[0] == 400
        assert control(port, "check", {"assertion": sign()})[0] == 400
        # A check that names no viewer needs none.
        assert control(port, "check", {}) == (200, {"ok": True})


def test_draining_turns_new_browsers_away_and_keeps_the_others(app):
    configure(app)
    port = free_port()

    async def scenario():
        async with connect(port, sign()) as socket:
            session_id, _ = await session_of(socket)
            assert control(port, "drain") == (200, {"draining": True})
            assert control(port, "status")[1]["draining"] is True
            with pytest.raises(websockets.exceptions.InvalidStatus) as refused:
                async with connect(port, sign(sub="bob")):
                    pass
            assert refused.value.response.status_code == 503
            assert refused.value.response.headers["Retry-After"] == "1"
        # The browser that comes back to its session is let in.
        async with connect(port, sign(), session_id) as socket:
            again, _ = await session_of(socket)
        assert again == session_id
        assert control(port, "undrain") == (200, {"draining": False})
        async with connect(port, sign(sub="bob")) as socket:
            await session_of(socket)
        assert status_of(port, "/_stcore/health") == 200

    with serving(app, port):
        asyncio.run(scenario())
        _, metrics = request(port, "/_stcore/metrics")
        assert "blitnoi_sessions_drained_total 1" in metrics.decode()


def test_a_process_says_whether_it_has_a_session(app):
    """Where a session's uploads and its reconnection go, for a supervisor
    of several processes of one app (FR-14)."""
    configure(app)
    port = free_port()

    async def scenario():
        async with connect(port, sign()) as socket:
            session_id, _ = await session_of(socket)
            assert control(port, f"sessions/{session_id}", method="GET") == (
                200,
                {"session": session_id, "state": "connected"},
            )
        wait_for(
            lambda: (
                control(port, f"sessions/{session_id}", method="GET")[1].get("state")
                == "parked"
            )
        )
        assert control(port, "sessions/no-such-session", method="GET")[0] == 404
        assert (
            control(port, f"sessions/{session_id}", method="GET", token="wrong")[0]
            == 401
        )

    with serving(app, port):
        asyncio.run(scenario())


def test_a_viewer_s_sessions_get_their_new_identity(app):
    configure(app)
    port = free_port()

    async def scenario():
        async with (
            connect(port, sign(roles=("analyst",))) as alice,
            connect(port, sign(sub="bob")) as bob,
        ):
            await session_of(alice)
            await session_of(bob)
            status, answer = control(
                port, "sessions/identity", {"assertion": sign(roles=("admin",))}
            )
            assert (status, answer) == (200, {"updated": 1})
            seen = await run(alice, ask=False)
            assert shown(seen)["user"]["roles"] == ["admin"]
            # Already so: nothing to do.
            assert control(
                port, "sessions/identity", {"assertion": sign(roles=("admin",))}
            ) == (200, {"updated": 0})
            # No sub, another app's, expired: refused.
            for token in (sign(sub=None), sign(audience="stock"), sign(lifetime=-60)):
                assert (
                    control(port, "sessions/identity", {"assertion": token})[0] == 400
                )

    with serving(app, port):
        asyncio.run(scenario())


def test_ending_a_viewer_s_sessions_sends_their_browser_to_the_gateway(app):
    configure(app)
    port = free_port()

    async def scenario():
        async with (
            connect(port, sign()) as alice,
            connect(port, sign(sub="bob")) as bob,
        ):
            await session_of(alice)
            await session_of(bob)
            status, answer = control(port, "sessions/end", {"sub": "alice"})
            assert (status, answer) == (200, {"ended": 1})
            closed = ForwardMsg()
            closed.ParseFromString(await asyncio.wait_for(alice.recv(), timeout=5))
            assert closed.auth_redirect.url == "/"
            with pytest.raises(websockets.exceptions.ConnectionClosed):
                await asyncio.wait_for(alice.recv(), timeout=5)
            # Bob's session goes on.
            await session_of(bob)
            assert control(port, "sessions/end", {"all": True, "url": "/bye"}) == (
                200,
                {"ended": 1},
            )
            closed.ParseFromString(await asyncio.wait_for(bob.recv(), timeout=5))
            assert closed.auth_redirect.url == "/bye"

    with serving(app, port):
        asyncio.run(scenario())


# The audit log (§5).


@pytest.mark.parametrize("log_format", ["text", "json"])
def test_the_audit_log_tells_who_opened_what(app, log_format):
    configure(
        app,
        extra=f'[blitnoi.audit]\nenabled = true\n[blitnoi.observability]\nlogFormat = "{log_format}"\n',
    )
    port = free_port()

    async def scenario():
        async with connect(port, sign()) as socket:
            await session_of(socket)
            await run(socket, "record=1")
        wait_for(lambda: control(port, "status")[1]["sessions"]["parked"] == 1)
        control(port, "sessions/end", {"all": True})

    with serving(app, port, "--blitnoi.sessions.disconnectedTtl", "60"):
        asyncio.run(scenario())
        wait_for(
            lambda: (
                "session-end" in (app.parent / "stderr.log").read_text(encoding="utf-8")
            )
        )
    lines = (app.parent / "stderr.log").read_text(encoding="utf-8").splitlines()
    if log_format == "json":
        records = [json.loads(line) for line in lines if line.startswith("{")]
        audit = [r for r in records if r["logger"] == "blitnoi.audit"]
        events = [r["audit"] for r in audit]
        assert [e["event"] for e in events] == [
            "session-start",
            "exported",
            "control",
            "session-end",
        ]
        start = events[0]
        assert start["user"] == "alice"
        assert start["address"] == "10.0.4.17"
        assert start["page"] == "/"
        assert start["resumed"] is False
        assert events[1] == {
            "event": "exported",
            "user": "alice",
            "username": "alice",
            "rows": 3,
            "note": "a b\nc",
        }
        assert events[2] == {"event": "control", "action": "sessions-end", "all": True}
        assert events[3]["reason"] == "closed"
        assert audit[0]["message"] == "session-start"
        assert audit[0]["session_id"]
    else:
        audit = [line for line in lines if "event=" in line]
        assert any(
            "event=session-start user=alice username=alice" in line for line in audit
        )
        exported = next(line for line in audit if "event=exported" in line)
        # A value with a space or a newline is a JSON string: it starts no
        # line of its own.
        assert 'note="a b\\nc"' in exported
        assert any(
            "event=session-end" in line and "reason=closed" in line for line in audit
        )


def test_the_app_s_events_are_checked(app):
    from blitnoi import _audit
    from blitnoi.errors import StreamlitAPIException

    for event in ("", "a b", "x" * 65, "session-start"):
        with pytest.raises(StreamlitAPIException):
            _audit.record(event, {})
    with pytest.raises(StreamlitAPIException):
        _audit.record("ok", {"rows": [1]})
    with pytest.raises(StreamlitAPIException):
        _audit.record("ok", {"user": "eve"})
    # Without the option, nothing is written.
    _audit.record("ok", {"rows": 1})


# The ready file (FR-12).


def test_the_ready_file_says_where_the_server_listens(app):
    ready = app.parent / "run" / "ready.json"
    ready.parent.mkdir()
    configure(app, readyFile=str(ready))
    port = free_port()
    with serving(app, port):
        written = json.loads(ready.read_text(encoding="utf-8"))
        assert written["contract"] == 1
        assert written["port"] == port
        assert written["pid"] > 0
        assert written["baseUrlPath"] == ""
        assert written["started"].endswith("Z")
        if os.name == "posix":
            assert oct(ready.stat().st_mode & 0o777) == "0o600"
    # Gone with an orderly stop, which Windows's end of a process is not.
    if os.name == "posix":
        assert not ready.exists()


# st.App (FR-10).


def test_the_routes_of_an_st_app_see_the_claims(app):
    pytest.importorskip("starlette")
    pytest.importorskip("uvicorn")
    configure(app)
    (app.parent / "launcher.py").write_text(
        "from starlette.responses import JSONResponse\n"
        "from starlette.routing import Route\n"
        "import blitnoi as st\n"
        "async def me(request):\n"
        '    return JSONResponse(request.scope.get("blitnoi.gateway"))\n'
        f"app = st.App({str(app)!r}, routes=[Route('/api/me', me)])\n",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable, "-m", "uvicorn", "launcher:app",
        "--app-dir", str(app.parent), "--port", str(port),
    ]  # fmt: skip
    log = app.parent / "stderr.log"
    with log.open("wb") as stderr:
        process = subprocess.Popen(
            command, cwd=app.parent, stdout=subprocess.DEVNULL, stderr=stderr
        )
        try:
            wait_for(lambda: status_of(port, "/_stcore/health") == 200, 60)
            assert status_of(port, "/api/me") == 401
            assert status_of(port, "/api/me", headers=signed(sign(lifetime=-60))) == 401
            status, body = request(port, "/api/me", headers=signed(sign()))
            assert status == 200
            claims = json.loads(body)
            assert claims["sub"] == "alice"
            assert claims["addr"] == "10.0.4.17"
            # What the front lets through, the server checks again.
            assert status_of(port, "/") == 401
            assert status_of(port, "/", headers=signed(sign())) == 200
        finally:
            process.terminate()
            process.wait(timeout=30)
