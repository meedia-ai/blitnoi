# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Browser storage on the patched bundle, in a browser
(docs/specs/speci_issue_5105.md, §8): values written in one session read in
the next, before its first run once the app used local storage; cookies with
`HttpOnly` set by the server; failures the page survives."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

SCRIPT = """\
from datetime import timedelta

import blitnoi as bn

ls = bn.ext.local_storage
bn.text(f"ready={ls.ready} available={ls.available}")
bn.text(f"theme={ls.get('theme')}")
if bn.button("dark"):
    ls["theme"] = "dark"
    bn.text(f"same-run={ls['theme']}")
if bn.button("short"):
    ls.set("short", 1, expires_in=timedelta(seconds=1))
if bn.button("clear"):
    ls.clear()
if bn.button("cookies"):
    bn.ext.cookies.set("token", "s3cret", httponly=True, secure=False, samesite="strict")
    bn.ext.cookies.set("visible", "yes", secure=False)
if bn.button("forget"):
    bn.ext.cookies.delete("token")
bn.text(f"short={ls.get('short')}")
bn.text(f"stored={ls.get('theme')}")
bn.text(f"token={bn.ext.cookies.get('token')}")
bn.text(f"request={bn.context.cookies.get('token')}")
bn.text("end")
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    folder = tmp_path_factory.mktemp("storage")
    (folder / "app.py").write_text(SCRIPT, encoding="utf-8")
    port = free_port()
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "blitnoi",
            "run",
            str(folder / "app.py"),
            "--server.headless",
            "true",
            "--server.port",
            str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ),
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                urllib.request.urlopen(f"{url}/_stcore/health")
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        yield url
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture(scope="module")
def chromium(server):
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")
        yield browser
        browser.close()


def host_config(server: str) -> dict:
    with urllib.request.urlopen(f"{server}/_stcore/host-config") as response:
        return json.load(response)


def open_app(context, server: str):
    page = context.new_page()
    page.goto(server)
    page.get_by_text("end").wait_for()
    return page


def shows(page, text: str) -> None:
    page.get_by_text(text, exact=True).wait_for(timeout=10_000)


def app_keys(page) -> dict:
    return page.evaluate(
        "Object.fromEntries(Object.entries(localStorage)"
        ".filter(([k]) => k.startsWith('blitnoi_ls_')))"
    )


def test_nothing_is_announced_before_a_script_uses_it(server, chromium):
    # AC-1: a fresh server asks browsers for nothing.
    assert "blitnoiClientStorage" not in host_config(server)


def test_a_value_survives_a_reload_and_reads_in_the_same_run(server, chromium):
    context = chromium.new_context()
    page = open_app(context, server)
    # AC-3: the first session reads nothing, asks for the browser's keys,
    # and the run they bring shows them.
    shows(page, "ready=True available=True")
    shows(page, "theme=None")
    assert "prefix" in host_config(server)["blitnoiClientStorage"]

    page.get_by_role("button", name="dark").click()
    # AC-4: written at the top of the run, read at its bottom.
    shows(page, "same-run=dark")
    # The browser applies the run's writes once it ends.
    page.wait_for_function("Object.keys(localStorage).some(k => k.endsWith('_theme'))")
    (key,) = app_keys(page)
    assert key.startswith("blitnoi_ls_")
    assert key.endswith("_theme")
    assert json.loads(app_keys(page)[key]) == {"v": "dark"}

    # AC-2: a new session in the same browser reads it in its first run.
    again = context.new_page()
    texts = []
    again.on(
        "websocket",
        lambda ws: ws.on("framereceived", lambda _: texts.append(again.content())),
    )
    again.goto(server)
    again.get_by_text("end").wait_for()
    assert again.get_by_text("theme=dark", exact=True).is_visible()
    assert not any("theme=None" in text for text in texts)
    context.close()


def test_clear_leaves_other_apps_alone(server, chromium):
    # AC-5.
    context = chromium.new_context()
    page = open_app(context, server)
    page.evaluate("localStorage.setItem('blitnoi_ls_other_key', '{\"v\":1}')")
    page.get_by_role("button", name="dark").click()
    shows(page, "same-run=dark")
    page.get_by_role("button", name="clear").click()
    shows(page, "theme=None")
    page.wait_for_function("!Object.keys(localStorage).some(k => k.endsWith('_theme'))")
    assert app_keys(page) == {"blitnoi_ls_other_key": '{"v":1}'}
    context.close()


def test_an_expired_value_reads_as_absent_and_leaves_the_browser(server, chromium):
    # AC-6.
    context = chromium.new_context()
    page = open_app(context, server)
    page.get_by_role("button", name="short").click()
    shows(page, "short=1")
    time.sleep(2)
    # A new session reads it: under the session protocol, a reload resumes
    # this one, without a first run.
    page = open_app(context, server)
    shows(page, "short=None")
    assert not any(key.endswith("_short") for key in app_keys(page))
    context.close()


def test_an_http_only_cookie_is_set_by_the_server(server, chromium):
    # AC-7.
    context = chromium.new_context()
    page = open_app(context, server)
    page.get_by_role("button", name="cookies").click()
    shows(page, "token=s3cret")
    page.wait_for_function("document.cookie.includes('visible=yes')")
    deadline = time.monotonic() + 10
    while not any(c["name"] == "token" for c in context.cookies()):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    (token,) = [c for c in context.cookies() if c["name"] == "token"]
    assert token["value"] == "s3cret"
    assert token["httpOnly"] is True
    assert token["sameSite"] == "Strict"
    assert "token" not in page.evaluate("document.cookie")

    # The next session's request carries it.
    page = open_app(context, server)
    shows(page, "request=s3cret")

    page.get_by_role("button", name="forget").click()
    shows(page, "token=None")
    deadline = time.monotonic() + 10
    while any(c["name"] == "token" for c in context.cookies()):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    context.close()


def test_a_full_quota_leaves_the_page_working(server, chromium):
    # AC-9: the write fails, the page reruns, and no longer claims it.
    context = chromium.new_context()
    context.add_init_script(
        """
        const setItem = Storage.prototype.setItem;
        Storage.prototype.setItem = function (key, value) {
          if (key.startsWith('blitnoi_ls_')) {
            throw new DOMException('full', 'QuotaExceededError');
          }
          return setItem.call(this, key, value);
        };
        """
    )
    page = context.new_page()
    reports = []
    page.on(
        "websocket",
        lambda ws: ws.on(
            "framesent",
            lambda frame: (
                isinstance(frame, bytes)
                and b'"failed":[{' in frame
                and reports.append(frame)
            ),
        ),
    )
    page.goto(server)
    page.get_by_text("end").wait_for()
    page.get_by_role("button", name="dark").click()
    deadline = time.monotonic() + 10
    while not reports:
        assert time.monotonic() < deadline
        page.wait_for_timeout(50)
    assert b'"reason":"quota"' in reports[0]
    # The rerun the failure brings shows the value gone.
    shows(page, "stored=None")
    shows(page, "ready=True available=True")
    context.close()


def test_blocked_storage_still_renders(server, chromium):
    # AC-10: a context where storage throws.
    context = chromium.new_context()
    context.add_init_script(
        """
        Object.defineProperty(window, 'localStorage', {
          get() { throw new DOMException('denied', 'SecurityError'); },
        });
        """
    )
    page = open_app(context, server)
    shows(page, "theme=None")
    page.get_by_role("button", name="dark").click()
    shows(page, "ready=True available=False")
    shows(page, "theme=None")
    context.close()


def post_cookie(server: str, body: bytes, headers: dict[str, str]) -> int:
    request = urllib.request.Request(
        f"{server}/_blitnoi/cookies", data=body, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def test_the_endpoint_refuses_what_a_page_did_not_ask_for(server, chromium):
    # AC-11: without the XSRF token, from another origin, for a token no run
    # granted.
    origin = server
    token = "2|00000000|" + "00" * 16 + "|1"
    xsrf = {"Cookie": f"_streamlit_xsrf={token}", "X-Xsrftoken": token}
    assert post_cookie(server, b"s t", {"Origin": origin}) == 403
    assert (
        post_cookie(server, b"s t", {**xsrf, "Origin": "https://evil.example"}) == 403
    )
    assert post_cookie(server, b"s t", {**xsrf, "Origin": origin}) == 403
