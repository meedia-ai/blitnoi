# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The theme's page paddings, `theme.paddingTop` and `theme.paddingBottom`
(Streamlit 1.66, #17350), measured in a browser on Blitnoï and on Streamlit
with the same app and the same options: with and without a header, with top
navigation, with `st.bottom`, and in the sidebar
(docs/specs/speci_issue_6336.md, §10)."""

import importlib.util
import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
needs_streamlit = pytest.mark.skipif(
    importlib.util.find_spec("streamlit") is None, reason="Streamlit is not installed"
)

PLAIN = """\
import {module} as st
st.set_page_config(initial_sidebar_state="expanded")
st.sidebar.text("side")
st.text("first")
st.text("second")
"""
TOP_NAVIGATION = """\
import {module} as st


def one():
    st.text("first")
    st.text("second")


def two():
    st.text("other")


st.navigation(
    [st.Page(one, title="One"), st.Page(two, title="Two")], position="top"
).run()
"""
BOTTOM = """\
import {module} as st
st.text("first")
st.text("second")
st.bottom.text("at the bottom")
"""
PADDINGS = {
    "STREAMLIT_THEME_PADDING_TOP": "1rem",
    "STREAMLIT_THEME_PADDING_BOTTOM": "0",
}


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
def measure(browser, tmp_path):
    """Serves a script with a module, and measures its paddings."""
    processes, pages = [], []

    def measure(module, script, *, flags=(), env=None):
        app = tmp_path / f"{module}_app.py"
        app.write_text(script.format(module=module), encoding="utf-8")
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
                    *flags,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={**os.environ, **(env or {})},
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
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        pages.append(page)
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_text("second").wait_for()
        page.wait_for_timeout(300)
        return page.evaluate(
            """() => {
                const q = (s) => document.querySelector(s);
                const px = (value) => parseFloat(value);
                const main = q('[data-testid="stMain"]');
                const block = q('[data-testid="stMainBlockContainer"]');
                const first = block.querySelector('[data-testid="stElementContainer"]');
                const header = q('[data-testid="stSidebarHeader"]');
                const content = q('[data-testid="stSidebarUserContent"]');
                return {
                    top: px(getComputedStyle(block).paddingTop),
                    bottom: px(getComputedStyle(block).paddingBottom),
                    firstTop: first.getBoundingClientRect().top - main.getBoundingClientRect().top,
                    sidebarHeader: header && px(getComputedStyle(header).marginBottom),
                    sidebarTop: content && px(getComputedStyle(content).paddingTop),
                    sidebarBottom: content && px(getComputedStyle(content).paddingBottom),
                };
            }"""
        )

    yield measure
    for page in pages:
        page.close()
    for process in processes:
        process.terminate()
        process.wait(timeout=10)


SCENARIOS = {
    "header": (PLAIN, [], PADDINGS),
    "no header": (PLAIN, ["--client.toolbarMode", "minimal"], PADDINGS),
    "top navigation": (TOP_NAVIGATION, [], PADDINGS),
    "st.bottom": (BOTTOM, [], PADDINGS),
    "sidebar": (
        PLAIN,
        [],
        {
            **PADDINGS,
            "STREAMLIT_THEME_SIDEBAR_PADDING_TOP": "2rem",
            "STREAMLIT_THEME_SIDEBAR_PADDING_BOTTOM": "24",
        },
    ),
    "unset": (PLAIN, [], {}),
}


@needs_streamlit
@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_the_same_paddings_as_streamlit(measure, scenario):
    script, flags, env = SCENARIOS[scenario]

    expected = measure("streamlit", script, flags=flags, env=env)
    actual = measure("blitnoi", script, flags=flags, env=env)

    assert actual == expected


def test_the_padding_sits_below_the_header(measure):
    # Streamlit adds the header's 3.75rem to the configured top when one
    # shows (#17350); the minimal toolbar shows none here.
    shown = measure("blitnoi", PLAIN, env=PADDINGS)
    hidden = measure(
        "blitnoi", PLAIN, flags=["--client.toolbarMode", "minimal"], env=PADDINGS
    )

    assert (shown["top"], shown["bottom"]) == (60 + 16, 0)
    assert (hidden["top"], hidden["firstTop"]) == (16, 16)
    # The sidebar takes the theme's padding too: below its header, as its
    # header's margin, when it has no page navigation.
    assert (hidden["sidebarHeader"], hidden["sidebarTop"]) == (16, 0)
    assert hidden["sidebarBottom"] == 0
