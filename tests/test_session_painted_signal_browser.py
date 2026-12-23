# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Under the session protocol, `<html data-blitnoi-pending>` counts the
contents fetched apart that the page has not shown yet: until such a content
arrives, its position keeps showing the previous run's element, after the
run has ended (docs/specs/session_painted_signal.md)."""

import os
import sys
import time
from pathlib import Path

import pytest
from server_utils import free_port, server

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
sync_playwright = sync_api.sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SESSION = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", ROOT / "frontend/build-session")
)
pytestmark = pytest.mark.skipif(
    not (SESSION / "index.html").is_file(), reason="build the session frontend first"
)

# The dataframe's Arrow buffer is larger than inlineBytes: it is fetched
# apart, at the position where the first page showed a text.
APP = """import pandas as pd
import blitnoi as bn

page = bn.radio("Page", ["A", "B"], horizontal=True)
if page == "A":
    bn.markdown("PREVIOUS")
else:
    bn.dataframe(pd.DataFrame({"n": range(5000), "s": [f"row {i}" for i in range(5000)]}))
bn.text(f"DONE {page}")
"""

# The run's end, which reaches the page a frame after its last element may.
ENDED = """() =>
  document.querySelector("[data-testid=stApp]").dataset.testScriptState
    === "notRunning"
"""

STATE = """() => [
  document.querySelector("[data-testid=stApp]").dataset.testScriptState,
  document.documentElement.dataset.blitnoiPending,
]"""


def test_the_page_says_when_a_content_fetched_apart_is_shown(tmp_path):
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    port = free_port()
    args = [
        "run",
        str(script),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
    ]
    command = [
        sys.executable,
        "-c",
        (
            f"from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(SESSION)!r}); cli.main({args!r})"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("DONE A", exact=True)).to_be_visible(timeout=20000)
        page.wait_for_function(ENDED)
        assert page.evaluate(STATE) == ["notRunning", "0"]

        def slow(route):
            time.sleep(2)
            route.continue_()

        page.route("**/_blitnoi/blob/**", slow)
        page.get_by_text("B", exact=True).click()
        expect(page.get_by_text("DONE B", exact=True)).to_be_visible()
        page.wait_for_function(ENDED)
        # The run has ended, and the previous run's text still shows.
        assert page.evaluate(STATE) == ["notRunning", "1"]
        expect(page.get_by_text("PREVIOUS", exact=True)).to_be_visible()
        page.wait_for_function(
            "document.documentElement.dataset.blitnoiPending === '0'", timeout=20000
        )
        expect(page.get_by_text("PREVIOUS", exact=True)).to_be_hidden()
        expect(page.get_by_test_id("stDataFrame")).to_be_visible()
        browser.close()
    assert errors == []
