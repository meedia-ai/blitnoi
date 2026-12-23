# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A click on the checkbox of a dataframe's only checked row unchecks it, also
when it comes right after the pointer enters the grid
(docs/specs/dataframe_stale_focus.md)."""

import os
import sys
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
    not (SESSION / "index.html").is_file(),
    reason="build the session frontend first",
)

APP = """import pandas as pd
import blitnoi as bn

def changed():
    bn.session_state.calls = bn.session_state.get("calls", 0) + 1

days = pd.DataFrame({"day": ["Monday", "Tuesday", "Wednesday"]})
bn.dataframe(days, key="days", on_select=changed, selection_mode="multi-row")
rows = bn.session_state.days.selection.rows
bn.text(f"ROWS={rows} CALLS={bn.session_state.get('calls', 0)}")
"""


def test_a_click_back_on_the_grid_unchecks_its_last_row(tmp_path):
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
        page = browser.new_page(viewport={"width": 1200, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("ROWS=[] CALLS=0", exact=True)).to_be_visible(
            timeout=20000
        )
        canvas = page.get_by_test_id("data-grid-canvas")
        canvas.wait_for()
        page.wait_for_timeout(300)
        box = canvas.bounding_box()
        # The checkbox of the second row: the header, then rows of 35 px.
        checkbox = (box["x"] + 15, box["y"] + 53 + 35)
        page.mouse.click(*checkbox)
        expect(page.get_by_text("ROWS=[1] CALLS=1", exact=True)).to_be_visible()
        # The pointer leaves the grid, then clicks the checkbox as soon as
        # it is back: Playwright moves and presses at once.
        page.get_by_text("ROWS=[1] CALLS=1", exact=True).click()
        page.wait_for_timeout(300)
        page.mouse.click(*checkbox)
        expect(page.get_by_text("ROWS=[] CALLS=2", exact=True)).to_be_visible()
        browser.close()
    assert errors == []
