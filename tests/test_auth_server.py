# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Signing in on a running server (docs/specs/speci_issue_8518.md, §8): an
inert default, a local sign-in and what the script sees of it, the password
that stays out, the gate, revocation, roles, and the metrics."""

import asyncio
import http.client
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

import pytest
import session_socket
import websockets
from server_utils import free_port, multipart, server

from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

pytest.importorskip("itsdangerous")

BLITNOI = [sys.executable, "-m", "blitnoi"]
PASSWORD = "marker-passphrase-5f1c"
SECRET = "c" * 40

APP = """\
import os

import blitnoi as st

open(os.environ["RAN"], "a").write("ran\\n")
if "require" in st.query_params:
    st.ext.auth.require(*st.query_params.get_all("require"))
if "login" in st.query_params:
    st.login()
if "disable" in st.query_params:
    st.ext.auth.users.disable(st.query_params["disable"])
if "grant" in st.query_params:
    st.ext.auth.users.set_roles(st.query_params["grant"], ["analyst"])
user = st.user.to_dict()
st.text(f"user={sorted(user.items())}")
st.image(bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
))
"""

OPTIONS = [
    "--blitnoi.auth.providers", "password",
    "--blitnoi.users.hashMemory", "8192",
    "--blitnoi.users.hashTime", "1",
    "--blitnoi.auth.recheckInterval", "1",
]  # fmt: skip


@pytest.fixture
def app(tmp_path):
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    return script


def environment(app: Path) -> dict[str, str]:
    return {
        **os.environ,
        "STREAMLIT_SERVER_COOKIE_SECRET": SECRET,
        "RAN": str(app.parent / "ran.txt"),
    }


def command(app: Path, port: int, *options: str) -> list[str]:
    return [
        *BLITNOI, "run", "--server.headless", "true", str(app),
        "--server.port", str(port),
        "--logger.level", "debug",
        *OPTIONS, *options,
    ]  # fmt: skip


def manage(app: Path, *arguments: str, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(
        [*BLITNOI, "auth", "--script", str(app), *arguments, *OPTIONS[:6]],
        input=stdin,
        capture_output=True,
        text=True,
        env=environment(app),
        timeout=120,
        check=False,
    )


def add_user(app: Path, username: str, *roles: str) -> None:
    role_flags = [flag for role in roles for flag in ("--role", role)]
    done = manage(
        app, "user", "add", username, "--name", f"{username.title()} Martin",
        "--email", f"{username}@example.org", *role_flags,
        stdin=f"{PASSWORD}\n{PASSWORD}\n",
    )  # fmt: skip
    assert done.returncode == 0, done.stderr


class Browser:
    def __init__(self, port: int) -> None:
        self.port = port
        self.cookies: dict[str, str] = {}

    def request(self, method, path, form=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        sent = dict(headers or {})
        if self.cookies:
            sent["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        body = None
        if form is not None:
            body = urlencode(form)
            sent["Content-Type"] = "application/x-www-form-urlencoded"
            sent["Origin"] = f"http://127.0.0.1:{self.port}"
        connection.request(method, path, body=body, headers=sent)
        response = connection.getresponse()
        content = response.read()
        for name, value in response.getheaders():
            if name.lower() == "set-cookie":
                key, _, rest = value.partition("=")
                if "max-age=0" in value.lower():
                    self.cookies.pop(key, None)
                else:
                    self.cookies[key] = rest.split(";")[0].strip('"')
        connection.close()
        return response.status, dict(response.getheaders()), content

    def sign_in(self, username="alice", password=PASSWORD, next="/"):  # noqa: A002
        _, _, page = self.request("GET", "/_blitnoi/auth/login")
        token = re.search(rb'name="csrf" value="([0-9a-f]+)"', page)[1].decode()
        form = {"csrf": token, "next": next, "username": username, "password": password}
        return self.request("POST", "/_blitnoi/auth/login", form=form)

    def socket(self, *, xsrf=True, origin=None):
        self.request("GET", "/_stcore/health")
        token = self.cookies["_streamlit_xsrf"]
        # Blitnoï's session protocol, which `session_socket` speaks.
        return session_socket.connect(
            f"ws://127.0.0.1:{self.port}/_stcore/stream",
            subprotocols=["streamlit", token] if xsrf else ["streamlit"],
            origin=origin or f"http://127.0.0.1:{self.port}",
            additional_headers={
                "Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            },
        )


async def run(socket, query_string: str = "", *, ask: bool = True) -> dict:
    """A run, as the browser asks for it: its texts, where it sends the
    browser, and every message, encoded."""
    if ask:
        rerun = BackMsg()
        rerun.rerun_script.query_string = query_string
        rerun.rerun_script.widget_states.SetInParent()
        await socket.send(rerun.SerializeToString())
    seen = {"texts": [], "alerts": [], "redirect": None, "raw": b"", "media": []}
    finished = False
    while True:
        data = await asyncio.wait_for(socket.recv(), timeout=30)
        seen["raw"] += data
        message = ForwardMsg()
        message.ParseFromString(data)
        kind = message.WhichOneof("type")
        if kind == "new_session":
            seen["texts"], seen["alerts"] = [], []
        elif kind == "auth_redirect":
            seen["redirect"] = message.auth_redirect.url
        elif kind == "delta":
            element = message.delta.new_element
            if element.WhichOneof("type") == "text":
                seen["texts"].append(element.text.body)
            elif element.WhichOneof("type") == "alert":
                seen["alerts"].append(element.alert.body)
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


def ran(app: Path) -> int:
    marker = app.parent / "ran.txt"
    return (
        len(marker.read_text(encoding="utf-8").splitlines()) if marker.exists() else 0
    )


def test_with_the_defaults_there_is_no_page_and_no_file(app):
    port = free_port()
    with server([*BLITNOI, "run", "--server.headless", "true", str(app),
                 "--server.port", str(port)], port, env=environment(app)):  # fmt: skip
        browser = Browser(port)
        assert browser.request("GET", "/_blitnoi/auth/login")[0] == 404
        assert browser.request("POST", "/_blitnoi/auth/login", form={})[0] == 404
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/_stcore/metrics"
        ) as response:
            assert b"blitnoi_auth" not in response.read()

        async def anonymous():
            async with browser.socket() as socket:
                return await run(socket)

        assert asyncio.run(anonymous())["texts"] == ["user=[]"]
    assert not (app.parent / ".blitnoi").exists()


def test_a_local_sign_in_is_st_user_and_signing_out_ends_it_everywhere(app):
    add_user(app, "alice", "analyst")
    port = free_port()
    with server(command(app, port), port, env=environment(app)) as process:
        browser = Browser(port)

        async def viewer(who):
            async with who.socket() as socket:
                return await run(socket)

        assert asyncio.run(viewer(browser))["texts"] == [
            "user=[('is_logged_in', False)]"
        ]
        status, headers, _ = browser.sign_in(next="/?page=2")
        assert (status, headers["location"]) == (303, "/?page=2")
        seen = asyncio.run(viewer(browser))
        # The subject is random: read it.
        subject = re.search(r"'sub', '([0-9a-f-]+)'", seen["texts"][0])[1]
        assert seen["texts"] == [
            (
                "user=[('email', 'alice@example.org'), ('is_logged_in', True), "
                "('name', 'Alice Martin'), ('preferred_username', 'alice'), "
                "('provider', 'password'), ('roles', ['analyst']), "
                f"('sub', '{subject}')]"
            )
        ]
        # A copy of the cookie, taken before signing out.
        copy = Browser(port)
        copy.cookies = dict(browser.cookies)
        status, headers, _ = browser.request("GET", "/auth/logout")
        assert (status, headers["location"]) == (302, "/")
        assert "_streamlit_user" not in browser.cookies
        assert asyncio.run(viewer(copy))["texts"] == ["user=[('is_logged_in', False)]"]

        # The password stays out (AC-3): of every message on the WebSocket...
        assert PASSWORD.encode() not in seen["raw"]
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/_stcore/metrics"
        ) as response:
            metrics = response.read().decode()
        assert (
            'blitnoi_auth_sign_ins_total{provider="password",result="ok"} 1' in metrics
        )
        assert "blitnoi_auth_active_sign_ins 0" in metrics
        process.terminate()
        logs = process.stderr.read().decode()
    # ... of the logs, at debug level, and of the store.
    assert "event=sign-in provider=password username=alice" in logs
    assert "event=sign-out provider=password username=alice" in logs
    assert PASSWORD not in logs
    store = (app.parent / ".blitnoi" / "users.db").read_bytes()
    assert PASSWORD.encode() not in store
    assert b"$argon2id$" in store


def test_the_gate_refuses_everything_but_the_sign_in_pages(app):
    add_user(app, "alice")
    port = free_port()
    with server(command(app, port, "--blitnoi.auth.required", "true",
                        "--blitnoi.auth.publicPaths", "/public/"),
                port, env=environment(app)):  # fmt: skip
        browser = Browser(port)
        status, headers, _ = browser.request(
            "GET", "/reports?year=2026&q=a%20b", headers={"Accept": "text/html,*/*"}
        )
        assert status == 303
        assert headers["location"] == (
            "/_blitnoi/auth/login?next=/reports%3Fyear%3D2026%26q%3Da%2520b"
        )
        for path in ("/", "/_stcore/host-config", "/media/abc.png", "/static/js/index.js",
                     "/_blitnoi/cookies", "/component/x/index.html"):  # fmt: skip
            assert browser.request("GET", path)[0] == 401, path
        assert browser.request("PUT", "/_stcore/upload_file/s/f")[0] == 401
        # What lies beside the sign-in endpoints is the page's fallback: a page.
        for path in ("/auth/anything", "/auth/static/js/index.js"):
            assert (
                browser.request("GET", path, headers={"Accept": "text/html"})[0] == 303
            )
        assert browser.request("GET", "/_blitnoi/auth/anything")[0] == 401
        for path in (
            "/_stcore/health",
            "/healthz",
            "/_stcore/metrics",
            "/_blitnoi/auth/login",
        ):
            assert browser.request("GET", path)[0] == 200, path
        # A public path is served as without the gate: here, the page's fallback.
        assert browser.request("GET", "/public/logo.png")[0] != 401

        async def refused():
            with pytest.raises(websockets.exceptions.InvalidStatus) as raised:
                async with browser.socket():
                    pass
            return raised.value.response.status_code

        assert asyncio.run(refused()) == 401
        assert ran(app) == 0

        # After the sign-in, the browser is on the page it asked for.
        _, _, page = browser.request("GET", headers["location"])
        token = re.search(rb'name="csrf" value="([0-9a-f]+)"', page)[1].decode()
        next_url = re.search(rb'name="next" value="([^"]+)"', page)[1].decode()
        form = {"csrf": token, "next": next_url.replace("&amp;", "&"),
                "username": "alice", "password": PASSWORD}  # fmt: skip
        status, headers, _ = browser.request("POST", "/_blitnoi/auth/login", form=form)
        assert (status, headers["location"]) == (303, "/reports?year=2026&q=a%20b")
        assert browser.request("GET", "/", headers={"Accept": "text/html"})[0] == 200

        async def media():
            async with browser.socket() as socket:
                return (await run(socket))["media"][0]

        url = asyncio.run(media())
        assert ran(app) == 1

        # Signed in, a connection without the XSRF token would run as no
        # one, which no recheck closes: the gate refuses it, from the page's
        # origin as from a page of this host on another port.
        async def untrusted(origin):
            with pytest.raises(websockets.exceptions.InvalidStatus) as raised:
                async with browser.socket(xsrf=False, origin=origin):
                    pass
            return raised.value.response.status_code

        assert asyncio.run(untrusted(None)) == 401
        assert asyncio.run(untrusted("http://127.0.0.1:1")) == 401
        assert ran(app) == 1
        assert browser.request("GET", url)[0] == 200
        # A media URL copied from a signed-in page: the session's media
        # handler, past the gate, checks the viewer and the session itself,
        # and finds nothing.
        assert Browser(port).request("GET", url)[0] == 404
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/_stcore/metrics"
        ) as response:
            refusals = re.search(
                rb"blitnoi_auth_gate_refusals_total (\d+)", response.read()
            )
        assert int(refusals[1]) >= 9


def test_the_gate_needs_xsrf_protection(app):
    done = subprocess.run(
        command(app, free_port(), "--blitnoi.auth.required", "true",
                "--server.enableXsrfProtection", "false"),
        capture_output=True, text=True, env=environment(app), timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode != 0
    assert "blitnoi.auth.required needs server.enableXsrfProtection." in done.stderr


def test_disabling_an_account_closes_its_sessions_at_once_and_from_another_process(app):
    add_user(app, "root", "admin")
    add_user(app, "bob")
    add_user(app, "carol")
    port = free_port()
    with server(command(app, port, "--blitnoi.auth.required", "true"),
                port, env=environment(app)):  # fmt: skip
        admin, bob, carol = Browser(port), Browser(port), Browser(port)
        for browser, username in ((admin, "root"), (bob, "bob"), (carol, "carol")):
            assert browser.sign_in(username)[0] == 303

        async def scenario():
            async with (
                bob.socket() as bobs,
                carol.socket() as carols,
                admin.socket() as admins,
            ):
                assert "('preferred_username', 'bob')" in (await run(bobs))["texts"][0]
                await run(carols)
                # In the same process, at once.
                await run(admins, "disable=bob")
                closed = ForwardMsg()
                closed.ParseFromString(await asyncio.wait_for(bobs.recv(), timeout=5))
                assert closed.auth_redirect.url == "/_blitnoi/auth/login"
                with pytest.raises(websockets.exceptions.ConnectionClosed):
                    await asyncio.wait_for(bobs.recv(), timeout=5)
                # From another process, within recheckInterval.
                assert manage(app, "user", "disable", "carol").returncode == 0
                closed.ParseFromString(
                    await asyncio.wait_for(carols.recv(), timeout=10)
                )
                assert closed.auth_redirect.url == "/_blitnoi/auth/login"

        asyncio.run(scenario())
        assert bob.request("GET", "/")[0] == 401
        assert bob.sign_in("bob")[0] == 200


def test_require_stops_who_lacks_the_role_and_a_granted_role_reaches_the_session(app):
    add_user(app, "root", "admin")
    add_user(app, "alice")
    port = free_port()
    with server(command(app, port), port, env=environment(app)):
        anonymous, alice, admin = Browser(port), Browser(port), Browser(port)
        alice.sign_in("alice")
        admin.sign_in("root")

        async def scenario():
            async with anonymous.socket() as socket:
                seen = await run(socket, "require=analyst")
                assert (
                    seen["redirect"]
                    == "/_blitnoi/auth/login?next=%2F%3Frequire%3Danalyst"
                )
                assert seen["texts"] == []
                # st.login() with no argument, where Streamlit raises: the same.
                seen = await run(socket, "login=1&tab=2")
                assert (
                    seen["redirect"]
                    == "/_blitnoi/auth/login?next=%2F%3Flogin%3D1%26tab%3D2"
                )
            async with alice.socket() as alices, admin.socket() as admins:
                seen = await run(alices, "require=analyst&require=admin")
                assert seen["alerts"] == ["You do not have access to this page."]
                assert seen["texts"] == []
                assert seen["redirect"] is None
                # A role granted while the viewer is connected: one rerun.
                await run(admins, "grant=alice")
                seen = await run(alices, ask=False)
                assert "('roles', ['analyst'])" in seen["texts"][0]
                # A viewer without an administrator role manages no account.
                seen = await run(alices, "disable=root")
                assert seen["texts"] == []

        asyncio.run(scenario())


def test_without_the_gate_a_session_whose_sign_in_ended_runs_again_as_anonymous(app):
    add_user(app, "alice")
    port = free_port()
    with server(command(app, port), port, env=environment(app)):
        browser = Browser(port)
        browser.sign_in()

        async def scenario():
            async with browser.socket() as socket:
                assert "('is_logged_in', True)" in (await run(socket))["texts"][0]
                assert manage(app, "user", "revoke", "alice").returncode == 0
                seen = await run(socket, ask=False)
                assert seen["texts"] == ["user=[('is_logged_in', False)]"]

        asyncio.run(scenario())


LAUNCHER = """\
import blitnoi as st
from starlette.responses import PlainTextResponse
from starlette.routing import Route


async def ping(request):
    return PlainTextResponse("pong")


app = st.App("app.py", routes=[Route("/api/ping", ping), Route("/public/ping", ping)])
"""


def test_the_gate_applies_to_the_routes_of_an_app_too(app):
    pytest.importorskip("starlette")
    add_user(app, "alice")
    launcher = app.parent / "launcher.py"
    launcher.write_text(LAUNCHER, encoding="utf-8")
    port = free_port()
    options = [
        "--blitnoi.auth.required",
        "true",
        "--blitnoi.auth.publicPaths",
        "/public/",
    ]
    with server(command(launcher, port, *options), port, env=environment(app)):
        browser = Browser(port)
        assert browser.request("GET", "/api/ping")[0] == 401
        assert browser.request("GET", "/public/ping")[:3:2] == (200, b"pong")
        assert browser.request("GET", "/media/abc.png")[0] == 401
        status, headers, _ = browser.request(
            "GET", "/", headers={"Accept": "text/html"}
        )
        assert (status, headers["location"]) == (303, "/_blitnoi/auth/login?next=/")
        # The sign-in page is served through the app, to its browser's address.
        assert browser.sign_in()[0] == 303
        assert browser.request("GET", "/api/ping")[:3:2] == (200, b"pong")
        spoofed = {"X-Blitnoi-Client-Ip": "203.0.113.9"}
        for _ in range(2):
            Browser(port).request("GET", "/_blitnoi/auth/login", headers=spoofed)
        done = manage(app, "user", "show", "alice")
        assert "from 127.0.0.1" in done.stdout, done.stdout


def test_two_replicas_share_sign_ins_and_throttling(app):
    pytest.importorskip("sqlalchemy")
    shared = {
        **environment(app),
        "STREAMLIT_BLITNOI_USERS_URL": f"sqlite:///{app.parent / 'shared.db'}",
    }
    sql = ["--blitnoi.users.backend", "sql"]
    added = subprocess.run(
        [*BLITNOI, "auth", "--script", str(app), "user", "add", "alice", *OPTIONS[:6], *sql],
        input=f"{PASSWORD}\n{PASSWORD}\n", capture_output=True, text=True, env=shared,
        timeout=120, check=False,
    )  # fmt: skip
    assert added.returncode == 0, added.stderr
    first, second = free_port(), free_port()
    with server(command(app, first, *sql), first, env=shared), \
            server(command(app, second, *sql), second, env=shared):  # fmt: skip
        browser = Browser(first)
        assert browser.sign_in()[0] == 303
        # A sign-in on one replica is an identity on the other.
        other = Browser(second)
        other.cookies = {"_streamlit_user": browser.cookies["_streamlit_user"]}

        async def viewer():
            async with other.socket() as socket:
                return await run(socket)

        # The cookie was made for the first replica's origin: behind one
        # address, as replicas are, the second takes it.
        assert asyncio.run(viewer())["texts"] == ["user=[('is_logged_in', False)]"]
        status, _, _ = other.request("GET", "/_blitnoi/auth/login")
        assert status == 303

        # Failures on both add up to one count.
        for replica in (first, second, first, second, first):
            assert Browser(replica).sign_in(password="not the passphrase")[0] == 200
        assert Browser(second).sign_in()[0] == 429
        assert Browser(first).sign_in()[0] == 429
    assert not (app.parent / ".blitnoi").exists()


MEDIA_APP = """\
import blitnoi as st

who = st.user.get("preferred_username") or "nobody"
st.download_button("Report", f"the report of {who}".encode(), file_name="r.txt")
st.download_button("Shared", b"the same for all", file_name="s.txt")
"""


def downloads(browser) -> list[str]:
    """The URLs of the downloads a run of the browser's session shows."""

    async def flow() -> list[str]:
        async with browser.socket() as socket:
            rerun = BackMsg()
            rerun.rerun_script.widget_states.SetInParent()
            await socket.send(rerun.SerializeToString())
            urls = []
            while True:
                message = ForwardMsg()
                message.ParseFromString(await asyncio.wait_for(socket.recv(), 30))
                kind = message.WhichOneof("type")
                if kind == "delta":
                    element = message.delta.new_element
                    if element.WhichOneof("type") == "download_button":
                        urls.append(element.download_button.url)
                elif kind == "script_finished":
                    # The files last while the session refers to them.
                    return [browser.request("GET", url)[0] for url in urls], urls

    statuses, urls = asyncio.run(flow())
    assert statuses == [200, 200]
    return urls


@pytest.mark.parametrize("gate", [True, False])
def test_a_media_file_shown_to_a_viewer_is_theirs_alone(tmp_path, gate):
    app = tmp_path / "app.py"
    app.write_text(MEDIA_APP, encoding="utf-8")
    add_user(app, "alice")
    add_user(app, "bob")
    port = free_port()
    options = ["--blitnoi.auth.required", "true"] if gate else []
    with server(command(app, port, *options), port, env=environment(app)):
        alice, bob = Browser(port), Browser(port)
        alice.sign_in("alice")
        bob.sign_in("bob")
        report, shared = downloads(alice)

        # Bob, who signed in, knows the URL of Alice's report: he finds nothing.
        assert bob.request("GET", report)[0] == 404
        status, headers, _ = alice.request("GET", report)
        assert status == 200
        # Nor does a cache between give it to him, part by part either.
        assert headers["cache-control"] == "private, no-cache"
        status, headers, _ = alice.request(
            "GET", report, headers={"Range": "bytes=0-2"}
        )
        assert (status, headers["cache-control"]) == (206, "private, no-cache")
        # Behind a proxy that changes the host, her cookie still names her.
        assert alice.request("GET", report, headers={"Host": "app.internal"})[0] == 200
        # The session protocol names a file in the session that shows it
        # (S-28): the same file, shown to Bob, is his under a URL of his own,
        # and hers stays hers.
        assert bob.request("GET", shared)[0] == 404
        bobs_shared = downloads(bob)[1]
        assert bobs_shared != shared
        assert bob.request("GET", bobs_shared)[0] == 200
        assert bob.request("GET", shared)[0] == 404
        if not gate:
            # Without the gate, a viewer who did not sign in has nothing either.
            assert Browser(port).request("GET", report)[0] == 404
            # Nor does anyone have a file shown to someone who did not sign
            # in, unlike in Streamlit: its URL is that session's.
            nobody_report, _ = downloads(Browser(port))
            assert bob.request("GET", nobody_report)[0] == 404


DEFERRED_APP = """\
import blitnoi as st

who = st.user.get("preferred_username") or "nobody"
st.download_button("Report", lambda: f"the report of {who}", file_name="r.txt")
"""


def test_a_deferred_download_is_made_for_the_session_that_showed_it_alone(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(DEFERRED_APP, encoding="utf-8")
    add_user(app, "alice")
    add_user(app, "bob")
    port = free_port()
    with server(command(app, port), port, env=environment(app)):
        alice, bob = Browser(port), Browser(port)
        alice.sign_in("alice")
        bob.sign_in("bob")

        async def click(socket, session_id, file_id):
            request = BackMsg()
            operation = request.backend_operation_request
            operation.request_id = "click"
            operation.session_id = session_id
            operation.deferred_file.file_id = file_id
            await socket.send(request.SerializeToString())
            while True:
                message = ForwardMsg()
                message.ParseFromString(await asyncio.wait_for(socket.recv(), 30))
                if message.WhichOneof("type") == "backend_operation_response":
                    response = message.backend_operation_response
                    return response.error_msg or response.deferred_file.url

        async def shown(socket):
            """The session, and the ID of the download its run shows."""
            rerun = BackMsg()
            rerun.rerun_script.widget_states.SetInParent()
            await socket.send(rerun.SerializeToString())
            while True:
                message = ForwardMsg()
                message.ParseFromString(await asyncio.wait_for(socket.recv(), 30))
                kind = message.WhichOneof("type")
                if kind == "new_session":
                    session_id = message.new_session.initialize.session_id
                elif kind == "delta":
                    element = message.delta.new_element
                    if element.WhichOneof("type") == "download_button":
                        return session_id, element.download_button.deferred_file_id

        async def flow():
            async with alice.socket() as alices, bob.socket() as bobs:
                alices_session, alices_id = await shown(alices)
                bobs_session, _ = await shown(bobs)
                # Bob, who learned the ID of Alice's download, clicks it from
                # his own session: her function does not run for him.
                assert await click(bobs, bobs_session, alices_id) == (
                    "Failed to generate file for download"
                )
                url = await click(alices, alices_session, alices_id)
                assert alice.request("GET", url)[2] == b"the report of alice"
                assert bob.request("GET", url)[0] == 404

        asyncio.run(flow())


def test_a_session_of_a_viewer_takes_uploads_from_them_alone(tmp_path):

    app = tmp_path / "app.py"
    app.write_text(
        "import blitnoi as st\n\nst.file_uploader('File')\n", encoding="utf-8"
    )
    add_user(app, "alice")
    add_user(app, "bob")
    port = free_port()
    with server(command(app, port), port, env=environment(app)):
        alice, bob = Browser(port), Browser(port)
        alice.sign_in("alice")
        bob.sign_in("bob")
        bob.request("GET", "/_stcore/health")

        def put(browser, url: str) -> int:
            body, content_type = multipart([("file", "a.txt", b"hello")])
            token = browser.cookies["_streamlit_xsrf"]
            headers = {"Content-Type": content_type, "X-Xsrftoken": token}
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            cookies = "; ".join(f"{k}={v}" for k, v in browser.cookies.items())
            connection.request(
                "PUT", url, body=body, headers={**headers, "Cookie": cookies}
            )
            status = connection.getresponse().status
            connection.close()
            return status

        async def flow() -> list:
            async with alice.socket() as socket:
                rerun = BackMsg()
                rerun.rerun_script.widget_states.SetInParent()
                await socket.send(rerun.SerializeToString())
                session_id = ""
                while not session_id:
                    message = ForwardMsg()
                    message.ParseFromString(await asyncio.wait_for(socket.recv(), 30))
                    if message.WhichOneof("type") == "new_session":
                        session_id = message.new_session.initialize.session_id
                request = BackMsg()
                request.file_urls_request.request_id = "urls"
                request.file_urls_request.session_id = session_id
                request.file_urls_request.file_names.extend(["a.txt", "b.txt"])
                await socket.send(request.SerializeToString())
                while True:
                    message = ForwardMsg()
                    message.ParseFromString(await asyncio.wait_for(socket.recv(), 30))
                    if message.WhichOneof("type") == "file_urls_response":
                        first, second = message.file_urls_response.file_urls
                        break
                return await asyncio.to_thread(
                    lambda: [
                        # Bob has Alice's URLs, and an XSRF token of his own.
                        put(bob, first.upload_url),
                        put(alice, second.upload_url),
                        bob.request(
                            "DELETE",
                            second.delete_url,
                            headers={"X-Xsrftoken": bob.cookies["_streamlit_xsrf"]},
                        )[0],
                        put(alice, first.upload_url),
                    ]
                )

        assert asyncio.run(flow()) == [403, 204, 403, 204]
