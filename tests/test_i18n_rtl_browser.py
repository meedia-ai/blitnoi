# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A right-to-left page in a browser (docs/specs/speci_issue_552.md, AC 4):
with `blitnoi.i18n.setHtmlLang` and `setHtmlDir`, a viewer in Arabic gets the
sidebar on the right of the viewport, and the text aligned right."""

import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

APP = """\
import blitnoi as bn

bn.sidebar.write("side")
bn.write("main")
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


@pytest.fixture(scope="module")
def port(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rtl")
    (folder / "app.py").write_text(APP, encoding="utf-8")
    messages = folder / "locales" / "ar" / "LC_MESSAGES"
    messages.mkdir(parents=True)
    (messages / "messages.po").write_text(
        'msgid "main"\nmsgstr "x"\n', encoding="utf-8"
    )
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
            "--blitnoi.i18n.setHtmlLang",
            "true",
            "--blitnoi.i18n.setHtmlDir",
            "true",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 30
    while True:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
            break
        except OSError:
            if time.monotonic() > deadline:
                process.terminate()
                raise
            time.sleep(0.1)
    yield port
    process.terminate()
    process.wait(timeout=10)


def layout(browser, port, locale):
    context = browser.new_context(
        locale=locale, viewport={"width": 1280, "height": 800}
    )
    page = context.new_page()
    try:
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_text("side").wait_for()
        return page.evaluate(
            """() => {
                const sidebar = document.querySelector('[data-testid="stSidebar"]');
                return {
                    dir: document.documentElement.getAttribute("dir"),
                    lang: document.documentElement.getAttribute("lang"),
                    sidebarLeft: sidebar.getBoundingClientRect().left,
                    width: window.innerWidth,
                };
            }"""
        )
    finally:
        context.close()


def test_an_arabic_viewer_gets_the_sidebar_on_the_right(browser, port):
    measured = layout(browser, port, "ar")

    assert measured["dir"] == "rtl"
    assert measured["lang"] == "ar"
    assert measured["sidebarLeft"] > measured["width"] / 2


def test_a_french_viewer_keeps_the_sidebar_on_the_left(browser, port):
    measured = layout(browser, port, "fr")

    assert measured["dir"] is None
    assert measured["sidebarLeft"] == 0
