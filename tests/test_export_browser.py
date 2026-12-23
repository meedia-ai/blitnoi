# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A static snapshot in a browser, served by a static web server: it shows
the page, with frozen widgets, and asks nothing of any other server
(docs/specs/speci_issue_611.md, AC-2 to AC-5)."""

import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from blitnoi.testing.v1 import AppTest  # noqa: E402

SCRIPT = """\
import blitnoi as bn

bn.title("Quarterly report")
first, second = bn.tabs(["Summary", "Details"])
first.write("Revenue grew")
second.write("Hidden until clicked")
bn.button("Refresh")
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    folder = tmp_path_factory.mktemp("export")
    script = folder / "report.py"
    script.write_text(SCRIPT, encoding="utf-8")
    AppTest.from_file(str(script)).run().export(folder / "site")
    port = free_port()
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "http.server",
            str(port),
            "--bind",
            "127.0.0.1",
            "--directory",
            str(folder),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/site/index.html")
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/site/"
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_the_snapshot_shows_the_page_from_its_own_server(served):
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")
        page = browser.new_page()
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        page.goto(served)

        page.get_by_text("Quarterly report").wait_for()
        assert page.get_by_text("Revenue grew").is_visible()
        page.get_by_role("tab", name="Details").click()
        page.get_by_text("Hidden until clicked").wait_for()
        assert page.get_by_role("button", name="Refresh").is_disabled()
        assert "staticAppId=site%2Fdata" in page.url
        browser.close()

    assert requests
    assert all(url.startswith(served.rsplit("/site/", 1)[0]) for url in requests)
    assert not any("/_stcore/" in url or "data.streamlit.io" in url for url in requests)
