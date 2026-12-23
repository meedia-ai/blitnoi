# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Page margins, left and right, measured in a browser, on the pinned bundle
(docs/specs/speci_issue_6336.md, section 8). They also check that every
selector of the margins' CSS still matches Streamlit's frontend. Top and
bottom are Streamlit's theme paddings (test_theme_padding_browser.py)."""

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from blitnoi import _margins  # noqa: E402

MINIMAL = ["--client.toolbarMode", "minimal"]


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
    """Serves a script, and opens it in a page of the given width."""
    processes, pages = [], []

    def open_app(script, *, flags=(), env=None, width=1280):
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
        page = browser.new_page(viewport={"width": width, "height": 800})
        pages.append(page)
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_text("first").wait_for()
        # The style of a run comes with its elements; let them settle.
        page.wait_for_timeout(300)
        return page

    yield open_app
    for page in pages:
        page.close()
    for process in processes:
        process.terminate()
        process.wait(timeout=10)


def container(page):
    """The main content area's padding and width, and where the first
    element is from the top and left of the main area."""
    return page.evaluate(
        """() => {
            const main = document.querySelector('[data-testid="stMain"]');
            const block = document.querySelector('[data-testid="stMainBlockContainer"]');
            const first = block.querySelector('[data-testid="stElementContainer"]');
            const style = getComputedStyle(block);
            const px = (value) => parseFloat(value);
            return {
                top: px(style.paddingTop),
                bottom: px(style.paddingBottom),
                left: px(style.paddingLeft),
                right: px(style.paddingRight),
                content: block.clientWidth - px(style.paddingLeft) - px(style.paddingRight),
                firstTop: first.getBoundingClientRect().top - main.getBoundingClientRect().top,
                firstLeft: first.getBoundingClientRect().left - main.getBoundingClientRect().left,
            };
        }"""
    )


def matches(page, selector):
    return page.evaluate("(s) => document.querySelectorAll(s).length", selector)


def script(calls="", layout=None):
    config = f'bn.set_page_config(layout="{layout}")\n' if layout else ""
    return (
        f"import blitnoi as bn\n{config}{calls}\nbn.text('first')\nbn.text('second')\n"
    )


def test_defaults_are_streamlit_s(open_app):
    page = open_app(script(), flags=MINIMAL)

    assert container(page)["top"] == 96
    assert container(page)["bottom"] == 160
    assert container(page)["left"] == 16


def test_rem_scales_with_the_font_size(open_app):
    page = open_app(
        script("bn.set_page_config(margin_left='2rem')"),
        flags=[*MINIMAL, "--theme.baseFontSize", "12"],
    )

    assert container(page)["left"] == 24


@pytest.mark.parametrize("width", [1280, 600])
def test_side_margins_in_the_wide_layout(open_app, width):
    page = open_app(
        script("bn.set_page_config(margin_left=16, margin_right=16)", layout="wide"),
        flags=MINIMAL,
        width=width,
    )

    measured = container(page)
    assert (measured["left"], measured["right"]) == (16, 16)
    assert measured["firstLeft"] == pytest.approx(16, abs=1)


def test_the_centered_column_keeps_its_width(open_app):
    default = container(open_app(script(), flags=MINIMAL))
    page = open_app(
        script("bn.set_page_config(margin_left=40, margin_right=40)"), flags=MINIMAL
    )

    selector = '.stApp .stAppViewContainer[data-layout="narrow"] .stMainBlockContainer'
    assert matches(page, selector) == 1
    assert container(page)["content"] == default["content"]
    assert container(page)["left"] == 40


def test_options_style_the_page_from_the_first_frame(open_app):
    page = open_app(
        script(), flags=MINIMAL, env={"STREAMLIT_BLITNOI_LAYOUT_MARGIN_LEFT": "20"}
    )

    assert matches(page, "style[data-blitnoi-layout]") == 1
    selector = f"{_margins.PAGE_SCOPE} .stMainBlockContainer"
    assert matches(page, selector) == 1
    assert container(page)["left"] == 20


def test_a_run_s_margins_win_over_the_options(open_app):
    page = open_app(
        script("bn.set_page_config(margin_left=40)"),
        flags=MINIMAL,
        env={"STREAMLIT_BLITNOI_LAYOUT_MARGIN_LEFT": "20"},
    )

    assert container(page)["left"] == 40


def test_margins_last_one_run(open_app):
    calls = (
        "bn.session_state.runs = bn.session_state.get('runs', 0) + 1\n"
        "if bn.session_state.runs == 1:\n"
        "    bn.set_page_config(margin_left=0)\n"
        "bn.button('again')"
    )
    page = open_app(script(calls), flags=MINIMAL)
    assert container(page)["left"] == 0

    page.get_by_role("button", name="again").click()
    page.wait_for_function(
        """() => getComputedStyle(document.querySelector(
            '[data-testid="stMainBlockContainer"]')).paddingLeft === '16px'"""
    )
    assert container(page)["left"] == 16


def test_printing_keeps_streamlit_s_padding(open_app):
    default = open_app(script(), flags=MINIMAL)
    default.emulate_media(media="print")
    page = open_app(
        script("bn.set_page_config(margin_left=0, margin_right=0)"), flags=MINIMAL
    )

    page.emulate_media(media="print")
    assert container(page)["left"] == container(default)["left"]
    assert container(page)["right"] == container(default)["right"]
