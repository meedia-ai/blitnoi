# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An app that signs its viewers out itself (a production app's reports of
2026-10-14).

Under the session protocol, the server keeps the widget values the browser
sent, and a reloaded page takes them back before any run. The values of the
widgets a finished run no longer showed stayed there: after a sign-out that
emptied `st.session_state` and showed the sign-in page, a reload, and a
sign-in, the browser sent the old selection of a table again, and its
`on_select` callback ran in the emptied state. The server now forgets them
at the run's finish, as the browser does.

`bn.ext.sessions.end()` ends the session, which no reload takes back, and
sends the browser to a URL; from a guard, before any callback runs (a request of
2026-10-21, docs/specs/session_guard.md)."""

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

SIGN_IN = """
import blitnoi as bn
import pandas as pd

if "signed_in" not in bn.session_state:
    bn.session_state.signed_in = False


def picked() -> None:
    # Fails when it runs after clear(): the key is gone.
    bn.session_state.chosen = bn.session_state["table"].selection.rows


if not bn.session_state.signed_in:
    if bn.button("Sign in"):
        bn.session_state.signed_in = True
        bn.rerun()
    bn.text("sign-in page")
else:
    bn.dataframe(
        pd.DataFrame({"name": ["a", "b", "c"]}),
        key="table",
        on_select=picked,
        selection_mode="single-row",
    )
    rows = bn.session_state["table"].selection.rows
    bn.text(f"chosen={bn.session_state.get('chosen')} rows={rows}")
    if bn.button("Sign out"):
        bn.session_state.clear()
        bn.rerun()
"""

TABS = """
import blitnoi as bn

if "signed_in" not in bn.session_state:
    bn.session_state.signed_in = False

if not bn.session_state.signed_in:
    if bn.button("Sign in"):
        bn.session_state.signed_in = True
        bn.rerun()
    bn.text("sign-in page")
else:
    first, second = bn.tabs(["First", "Second"], key="tabs", on_change="rerun")
    bn.text(f"tab={bn.session_state.tabs}")
    if bn.button("Sign out"):
        bn.session_state.clear()
        bn.rerun()
"""

END = """
import pathlib

import blitnoi as bn

ENDED = pathlib.Path(__file__).with_name("ended.txt")


@bn.ext.sessions.on_end
def leave() -> None:
    ENDED.write_text(str(bn.ext.sessions.ending))


bn.session_state.runs = bn.session_state.get("runs", 0) + 1
bn.text_input("Name", key="name")
bn.text(f"runs={bn.session_state.runs} page={bn.query_params.get('page', 'none')}")
if bn.button("Sign out"):
    bn.ext.sessions.end("/?page=bye")
"""

GUARDED = """
import pathlib

import blitnoi as bn

HERE = pathlib.Path(__file__).parent


@bn.ext.sessions.guard
def still_allowed() -> None:
    # An administrator disabled the account in another session.
    if (HERE / "disabled.txt").exists():
        bn.ext.sessions.end("/?page=bye")


def act() -> None:
    (HERE / "acted.txt").write_text("acted")


bn.session_state.runs = bn.session_state.get("runs", 0) + 1
bn.button("Act", on_click=act)
bn.text(f"runs={bn.session_state.runs} page={bn.query_params.get('page', 'none')}")
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def open_app(tmp_path):
    """Opens a page of an app, once `ready` shows."""
    processes = []

    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")

        def open_app(script, ready):
            app = tmp_path / "app.py"
            app.write_text(script, encoding="utf-8")
            port = free_port()
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "blitnoi",
                        "run",
                        str(app),
                        "--server.headless",
                        "true",
                        "--server.port",
                        str(port),
                        "--blitnoi.sessions.disconnectedTtl",
                        "900",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=dict(os.environ),
                )
            )
            deadline = time.monotonic() + 30
            while True:
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.1)
            page = browser.new_page(viewport={"width": 1200, "height": 900})
            url = f"http://127.0.0.1:{port}/"
            page.goto(url)
            page.get_by_text(ready, exact=True).wait_for()
            return page, url

        try:
            yield open_app
        finally:
            browser.close()
            for process in processes:
                process.terminate()
                process.wait(timeout=10)


def click_row(page, row: int) -> None:
    canvas = page.get_by_test_id("data-grid-canvas")
    canvas.wait_for()
    page.wait_for_timeout(300)
    box = canvas.bounding_box()
    # Hovered first: the grid takes a click as its own once it saw the pointer.
    page.mouse.move(box["x"] + 15, box["y"] + 53 + 35 * row)
    page.wait_for_timeout(100)
    page.mouse.click(box["x"] + 15, box["y"] + 53 + 35 * row)


def test_a_reload_does_not_bring_back_the_values_of_widgets_gone_from_the_page(
    open_app,
):
    page, url = open_app(SIGN_IN, "sign-in page")
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("chosen=None rows=[]").wait_for()
    click_row(page, 2)
    page.get_by_text("chosen=[2] rows=[2]").wait_for()
    page.get_by_role("button", name="Sign out").click()
    page.get_by_text("sign-in page", exact=True).wait_for()
    # The reloaded page takes the session back, without the table's value.
    page.goto(url)
    page.get_by_text("sign-in page", exact=True).wait_for()
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("chosen=None rows=[]").wait_for()
    assert page.get_by_test_id("stException").count() == 0
    # The row is picked at the first click.
    click_row(page, 2)
    page.get_by_text("chosen=[2] rows=[2]").wait_for()


def test_the_next_sign_in_opens_the_first_tab(open_app):
    page, url = open_app(TABS, "sign-in page")
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("tab=First").wait_for()
    page.get_by_role("tab", name="Second").click()
    page.get_by_text("tab=Second").wait_for()
    page.get_by_role("button", name="Sign out").click()
    page.get_by_text("sign-in page", exact=True).wait_for()
    page.goto(url)
    page.get_by_text("sign-in page", exact=True).wait_for()
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("tab=First").wait_for()
    assert page.get_by_role("tab", name="First").get_attribute("aria-selected") == (
        "true"
    )


def test_end_sends_the_browser_to_a_new_session(open_app, tmp_path):
    page, url = open_app(END, "runs=1 page=none")
    field = page.get_by_label("Name")
    field.fill("Ada")
    field.press("Enter")
    page.get_by_text("runs=2 page=none").wait_for()
    page.get_by_role("button", name="Sign out").click()
    page.get_by_text("runs=1 page=bye").wait_for()
    assert page.url == f"{url}?page=bye"
    assert page.get_by_label("Name").input_value() == ""
    deadline = time.monotonic() + 10
    while not (tmp_path / "ended.txt").exists():
        assert time.monotonic() < deadline, "on_end did not run"
        time.sleep(0.1)
    assert (tmp_path / "ended.txt").read_text(encoding="utf-8") == "closed"
    # A reload takes the new session back, not the ended one: its saved page
    # shows before any run.
    page.reload()
    page.get_by_text("runs=1 page=bye").wait_for()
    assert page.get_by_label("Name").input_value() == ""


def test_a_guard_ends_the_session_before_the_callback(open_app, tmp_path):
    page, url = open_app(GUARDED, "runs=1 page=none")
    page.get_by_role("button", name="Act").click()
    page.get_by_text("runs=2 page=none").wait_for()
    assert (tmp_path / "acted.txt").read_text(encoding="utf-8") == "acted"
    (tmp_path / "acted.txt").unlink()
    (tmp_path / "disabled.txt").write_text("", encoding="utf-8")
    page.get_by_role("button", name="Act").click()
    page.get_by_text("runs=1 page=bye").wait_for()
    assert page.url == f"{url}?page=bye"
    assert not (tmp_path / "acted.txt").exists()
