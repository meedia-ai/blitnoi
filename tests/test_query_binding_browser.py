# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Tabs and expanders bound to the URL, and the browser's back and forward
buttons restoring bound widgets (Streamlit 1.65, #16988, #15462, #16998), in
a browser, next to Streamlit on the same app."""

import importlib.util
import os
import socket
import subprocess
import sys
import time
import urllib.request
from urllib.parse import parse_qs, urlparse

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
# The reference, which Python 3.15 does not have.
needs_streamlit = pytest.mark.skipif(
    importlib.util.find_spec("streamlit") is None, reason="Streamlit is not installed"
)

APP = """
import {module} as st

tabs = st.tabs(["One", "Two", "Three"], key="tab", bind="query-params")
with tabs[1]:
    st.write("in two")
more = st.expander("More", key="more", bind="query-params")
more.write("inside")
st.checkbox("Agree", key="agree", bind="query-params")
# Widgets replace the URL's entry; a write to st.query_params pushes one,
# which the back and forward buttons then walk through.
if st.button("Push"):
    st.query_params["value"] = int(st.query_params.get("value", "0")) + 1
st.text(
    f"tab={{st.session_state.tab}} more={{st.session_state.more}} "
    f"agree={{st.session_state.agree}} value={{st.query_params.get('value')}}"
)
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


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
def open_app(browser, tmp_path):
    processes, pages = [], []

    def open_app(module, query=""):
        app = tmp_path / f"{module}_app.py"
        app.write_text(APP.format(module=module), encoding="utf-8")
        port = free_port()
        processes.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    module,
                    "run",
                    str(app),
                    "--server.headless",
                    "true",
                    "--server.port",
                    str(port),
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
        page = browser.new_page()
        pages.append(page)
        page.goto(f"http://127.0.0.1:{port}/{query}")
        return page

    yield open_app
    for page in pages:
        page.close()
    for process in processes:
        process.terminate()
        process.wait(timeout=10)


def state(page, text):
    """Waits for the app's line to read `text`; returns the URL's query."""
    page.get_by_text(text, exact=True).wait_for()
    query = parse_qs(urlparse(page.url).query)
    return {key: values[-1] for key, values in query.items()}


def journey(page):
    """What the viewer sees, as Streamlit's own test of #16998 walks it:
    entries pushed by the app, widgets changed in between, then back and
    forward."""
    seen = [state(page, "tab=Three more=True agree=False value=None")]
    # Entry B, then the widgets replace it.
    page.get_by_role("button", name="Push").click()
    seen.append(state(page, "tab=Three more=True agree=False value=1"))
    page.get_by_role("tab", name="Two").click()
    page.get_by_text("More", exact=True).click()
    page.get_by_text("Agree", exact=True).click()
    seen.append(state(page, "tab=Two more=False agree=True value=1"))
    # Entry C.
    page.get_by_role("button", name="Push").click()
    seen.append(state(page, "tab=Two more=False agree=True value=2"))
    length = page.evaluate("history.length")
    page.evaluate("history.back()")
    seen.append(state(page, "tab=Two more=False agree=True value=1"))
    page.evaluate("history.back()")
    # Entry A, as the URL gave it: what B's widgets changed goes back.
    seen.append(state(page, "tab=Three more=True agree=False value=None"))
    page.evaluate("history.forward()")
    seen.append(state(page, "tab=Two more=False agree=True value=1"))
    # The reruns of the history replace its entries, never push new ones.
    assert page.evaluate("history.length") == length
    return seen


@pytest.mark.parametrize(
    "module", [pytest.param("streamlit", marks=needs_streamlit), "blitnoi"]
)
def test_bound_widgets_follow_the_url_and_its_history(open_app, module):
    page = open_app(module, "?tab=Three&more=true")

    seen = journey(page)

    assert seen[0] == {"tab": "Three", "more": "true"}
    assert seen[-2] == {"tab": "Three", "more": "true"}
    assert seen[-1] == {"tab": "Two", "agree": "true", "value": "1"}
    assert page.get_by_role("tab", name="Two").get_attribute("aria-selected") == "true"


@needs_streamlit
def test_blitnoi_and_streamlit_give_the_same_urls(open_app):
    assert journey(open_app("blitnoi", "?tab=Three&more=true")) == journey(
        open_app("streamlit", "?tab=Three&more=true")
    )
