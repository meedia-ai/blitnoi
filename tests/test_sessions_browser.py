# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A reloaded page in a browser (docs/specs/speci_issue_6602.md, AC-6 and
AC-7): it keeps its session, a second tab gets its own, and a session whose
page stays connected outlives `disconnectedTtl`.

The session protocol resumes a reloaded page by itself: the page keeps what
names its session in the tab's `sessionStorage`, which another tab does not
share. A reload after a restart, from the store, is in
tests/test_session_protocol_browser.py."""

import sys
import time
from pathlib import Path

import pytest
from server_utils import free_port, server

from blitnoi import cli

sync_api = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.skipif(
    not (cli._SESSION_FRONTEND_DIR / "index.html").is_file(),
    reason="build the session frontend first",
)

BLITNOI = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true"]

APP = """\
import blitnoi as st

st.session_state.setdefault("clicks", 0)
if st.button("click"):
    st.session_state.clicks += 1
name = st.text_input("name", key="name")
st.text(f"clicks={st.session_state.clicks} name={name}")
st.text("end")
"""


@pytest.fixture(scope="module")
def chromium():
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")
        yield browser
        browser.close()


@pytest.fixture
def app(tmp_path: Path) -> Path:
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    return script


def command(app: Path, port: int, *options: str) -> list[str]:
    return [*BLITNOI, str(app), "--server.port", str(port), *options]


def shows(page, text: str) -> None:
    page.get_by_text(text, exact=True).wait_for(timeout=15_000)


def open_app(context, url: str):
    page = context.new_page()
    page.goto(url)
    shows(page, "end")
    return page


def use(page, clicks: int, name: str) -> None:
    for _ in range(clicks):
        page.get_by_role("button", name="click").click()
    field = page.get_by_label("name")
    field.fill(name)
    field.press("Enter")
    shows(page, f"clicks={clicks} name={name}")


def test_a_reloaded_page_keeps_its_session(chromium, app):
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    with server(command(app, port), port):
        context = chromium.new_context()
        page = open_app(context, url)
        use(page, 2, "Ada")
        # The server sets no cookie of its own to resume the session.
        assert "blitnoi_session" not in {cookie["name"] for cookie in context.cookies()}

        page.reload()
        shows(page, "clicks=2 name=Ada")
        # The widget shows its value again, on a page that started empty.
        assert page.get_by_label("name").input_value() == "Ada"

        # A second tab gets a session of its own, and neither disturbs the
        # other (AC-7).
        second = open_app(context, url)
        shows(second, "clicks=0 name=")
        page.get_by_role("button", name="click").click()
        shows(page, "clicks=3 name=Ada")
        shows(second, "clicks=0 name=")
        context.close()


@pytest.mark.parametrize("proxied", [False, True])
def test_an_active_session_outlives_the_disconnection_ttl(chromium, app, proxied):
    config_dir = app.parent / ".streamlit"
    config_dir.mkdir()
    # For the server uvicorn starts too, which reads no flag.
    (config_dir / "config.toml").write_text(
        "[blitnoi.sessions]\ndisconnectedTtl = 2\n", encoding="utf-8"
    )
    port = free_port()
    if proxied:
        pytest.importorskip("starlette")
        pytest.importorskip("uvicorn")
        (app.parent / "launcher.py").write_text(
            "from starlette.responses import JSONResponse\n"
            "from starlette.routing import Route\n"
            "import blitnoi as st\n"
            "async def ping(request):\n"
            '    return JSONResponse({"ok": True})\n'
            f'app = st.App({str(app)!r}, routes=[Route("/api/ping", ping)])\n',
            encoding="utf-8",
        )
        args = [
            sys.executable, "-m", "uvicorn", "launcher:app",
            "--app-dir", str(app.parent), "--port", str(port),
        ]  # fmt: skip
    else:
        args = command(app, port)
    with server(args, port):
        context = chromium.new_context()
        try:
            url = f"http://127.0.0.1:{port}"
            page = open_app(context, url)
            use(page, 1, "Ada")
            # Connected for longer than `disconnectedTtl`: the session waits
            # for its browser only once the browser went away.
            page.wait_for_timeout(3_000)
            page.reload()
            shows(page, "clicks=1 name=Ada")
            assert page.get_by_label("name").input_value() == "Ada"
            # A session whose browser stayed away longer ends.
            page.close()
            time.sleep(3)
            page = open_app(context, url)
            shows(page, "clicks=0 name=")
        finally:
            context.close()
