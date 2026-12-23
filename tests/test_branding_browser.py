# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The app's frame names Blitnoï, on the patched bundle
(docs/specs/extensions_policy.md, P-4): the main menu gives Blitnoï's
version, and no Deploy button offers Streamlit Community Cloud."""

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from blitnoi import _blitnoi  # noqa: E402


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """The app in developer mode, opened from `localhost`, where Streamlit
    shows its Deploy button and its version."""
    app = tmp_path_factory.mktemp("branding") / "app.py"
    app.write_text("import blitnoi as bn\nbn.text('end')\n", encoding="utf-8")
    port = free_port()
    server = subprocess.Popen(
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
            "--client.toolbarMode",
            "developer",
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
            page = chromium.new_page()
            page.goto(f"http://localhost:{port}/")
            page.get_by_text("end").wait_for()
            yield page
            chromium.close()
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_main_menu_gives_blitnoi_s_version(page):
    page.locator('[data-testid="stMainMenuButton"]').click()
    menu = page.locator('[data-testid="stMainMenuPopover"]')
    menu.get_by_text("Made with").wait_for()

    assert f"Made with Blitnoï v{_blitnoi.__version__}" in menu.inner_text()
    assert "Streamlit" not in menu.inner_text()
    page.keyboard.press("Escape")


def test_no_deploy_button_offers_streamlit_s_cloud(page):
    # The toolbar is there, with the main menu, but not the Deploy button.
    assert page.locator('[data-testid="stMainMenuButton"]').is_visible()
    assert page.locator('[data-testid="stAppDeployButton"]').count() == 0
