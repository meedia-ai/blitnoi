# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The sign-in pages in a browser (docs/specs/speci_issue_8518.md, AC-5,
AC-16): they render and submit with JavaScript disabled, carry no script and
load nothing but the font of the app's theme, and the gate brings the viewer back to the page and the query
parameters they asked for, where `st.user` is who signed in."""

import os
import re
import subprocess
import sys

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
pytest.importorskip("itsdangerous")

from server_utils import free_port, server  # noqa: E402

PASSWORD = "a passphrase typed in a browser"
APP = """\
import blitnoi as st

st.text(f"hello {st.user.name} {st.user.roles} tab={st.query_params.get('tab')}")
if st.button("Sign out"):
    st.logout()
"""
FLAGS = [
    "--blitnoi.auth.providers", "password",
    "--blitnoi.auth.required", "true",
    "--blitnoi.auth.title", "Sales dashboards",
    "--blitnoi.users.hashMemory", "8192",
    "--blitnoi.users.hashTime", "1",
]  # fmt: skip


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")
        yield browser
        browser.close()


@pytest.fixture
def app(tmp_path):
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    env = {**os.environ, "STREAMLIT_SERVER_COOKIE_SECRET": "b" * 40}
    added = subprocess.run(
        [sys.executable, "-m", "blitnoi", "auth", "--script", str(script), "user", "add",
         "alice", "--name", "Alice Martin", "--role", "analyst", *FLAGS[:2], *FLAGS[6:]],
        input=f"{PASSWORD}\n{PASSWORD}\n", capture_output=True, text=True, env=env,
        timeout=120, check=False,
    )  # fmt: skip
    assert added.returncode == 0, added.stderr
    port = free_port()
    command = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true",
               str(script), "--server.port", str(port), *FLAGS]  # fmt: skip
    with server(command, port, env=env):
        yield f"http://localhost:{port}"


def test_the_sign_in_page_works_without_javascript(browser, app):
    context = browser.new_context(java_script_enabled=False, color_scheme="dark")
    page = context.new_page()
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    page.goto(f"{app}/?tab=margins")
    # The gate sent the browser to the sign-in page.
    assert page.url.startswith(f"{app}/_blitnoi/auth/login?next=")
    assert page.title() == "Sign in · Sales dashboards"
    assert page.locator("script").count() == 0
    # The keyboard focus is on the first field, and the page follows the
    # browser's dark theme.
    assert page.locator("#username:focus").count() == 1
    field = page.locator("#password")
    assert (
        field.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(45, 43, 39)"
    )
    assert page.get_by_label("Username").get_attribute("autocomplete") == "username"
    assert (
        page.get_by_label("Password").get_attribute("autocomplete")
        == "current-password"
    )

    page.get_by_label("Username").fill("alice")
    page.get_by_label("Password").fill("not the passphrase")
    page.get_by_role("button", name="Sign in").click()
    alert = page.get_by_role("alert")
    assert alert.inner_text() == "Incorrect username or password."
    assert page.get_by_label("Username").input_value() == "alice"
    assert page.get_by_label("Password").input_value() == ""
    assert page.get_by_label("Username").get_attribute("aria-describedby") == "error"

    # The sign-in pages loaded nothing but themselves and the theme's font,
    # which the gate lets through and the pages show their texts in. What
    # the app's page loads once signed in is its own.
    assert all(
        "/_blitnoi/auth/" in url or url.startswith(f"{app}/?") for url in requests
    ), requests
    assert f"{app}/_blitnoi/auth/font/sans-serif" in requests

    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    # Back on the page and the query parameters it asked for.
    assert page.url == f"{app}/?tab=margins"
    context.close()


def test_after_the_sign_in_the_app_knows_the_viewer_and_signs_them_out(browser, app):
    context = browser.new_context()
    page = context.new_page()
    page.goto(f"{app}/?tab=margins")
    page.get_by_label("Username").fill("alice")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("hello Alice Martin ['analyst'] tab=margins").wait_for(
        timeout=30_000
    )
    cookie = next(c for c in context.cookies() if c["name"] == "_streamlit_user")
    assert cookie["httpOnly"]
    assert cookie["sameSite"] == "Lax"
    assert PASSWORD not in page.content()

    page.get_by_role("button", name="Sign out").click()
    # Signed out, the gate sends the browser to the sign-in page again.
    page.wait_for_url(re.compile(r"/_blitnoi/auth/login\?next="), timeout=30_000)
    assert not [c for c in context.cookies() if c["name"] == "_streamlit_user"]
    context.close()
