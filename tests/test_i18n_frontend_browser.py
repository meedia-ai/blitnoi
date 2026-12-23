# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Streamlit's own texts in the session's language, on the patched bundle
(docs/specs/speci_issue_1353.md, FR-21): with blitnoi.i18n.translateBuiltins,
the frontend shows the translations of the app's catalog, and Streamlit's
English without one."""

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

SCRIPT = """\
import blitnoi as bn

bn.file_uploader("Files", accept_multiple_files=True)
bn.text("end")
"""
FR_PO = r"""
msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\n"

msgctxt "blitnoi"
msgid "Upload"
msgstr "Téléverser"

msgctxt "blitnoi"
msgid "{size} per file"
msgstr "{size} par fichier"

msgctxt "blitnoi"
msgid "Rerun"
msgstr "Relancer"
"""
UPLOADER = '[data-testid="stFileUploader"]'
RERUN = '[data-testid="stMainMenuItem-rerun"]'


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def browser(tmp_path_factory):
    folder = tmp_path_factory.mktemp("texts")
    (folder / "app.py").write_text(SCRIPT, encoding="utf-8")
    messages = folder / "locales" / "fr" / "LC_MESSAGES"
    messages.mkdir(parents=True)
    (messages / "messages.po").write_text(FR_PO, encoding="utf-8")
    port = free_port()
    server = subprocess.Popen(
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
            "--blitnoi.i18n.translateBuiltins",
            "true",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ),
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        with sync_api.sync_playwright() as playwright:
            try:
                chromium = playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no browser: {error}")

            def page_in(locale: str):
                page = chromium.new_context(locale=locale).new_page()
                page.goto(f"http://127.0.0.1:{port}/")
                page.get_by_text("end").wait_for()
                return page

            yield page_in
            chromium.close()
    finally:
        server.terminate()
        server.wait(timeout=10)


def menu_item(page, selector: str) -> str:
    page.locator('[data-testid="stMainMenuButton"]').click()
    item = page.locator(selector)
    item.wait_for()
    return item.inner_text()


def test_the_uploader_speaks_the_session_s_language(browser):
    text = browser("fr-FR").locator(UPLOADER).inner_text()

    assert "Téléverser" in text
    assert text.endswith("200MB par fichier")


def test_the_main_menu_speaks_it_too(browser):
    # The menu's items are made once, when the page loads: before the
    # texts arrive. They translate their labels when they show.
    assert menu_item(browser("fr-FR"), RERUN).startswith("Relancer")


def test_english_stays_streamlit_s(browser):
    page = browser("en-US")
    text = page.locator(UPLOADER).inner_text()

    assert "Upload" in text
    assert text.endswith("200MB per file")
    assert menu_item(page, RERUN).startswith("Rerun")
