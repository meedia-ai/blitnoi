# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A tab clicked in a set that reruns keeps no focus state once the focus has
left it (docs/specs/tabs_stale_focus.md)."""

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

# The run lasts long enough for the tabs to be stale while the page waits.
APP = """import time
import blitnoi as bn
tabs = bn.tabs(["One", "Two", "Three", "Four"], key="tabs", on_change="rerun")
for number, tab in enumerate(tabs):
    with tab:
        bn.text_input(f"Field {number}", key=f"field{number}")
time.sleep(0.3)
bn.text(f"OPEN={bn.session_state.tabs}")
"""

FOCUS_STATES = """() => [...document.querySelectorAll("[role=tab]")].map(tab => [
  tab.innerText.trim(),
  tab.hasAttribute("data-focused"),
  tab.hasAttribute("data-focus-visible"),
])"""


def test_a_tab_left_for_another_element_shows_no_focus_ring(tmp_path):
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
        expect(page.get_by_text("OPEN=One", exact=True)).to_be_visible(timeout=20000)
        for name in ("Two", "Three", "Four"):
            page.get_by_role("tab", name=name, exact=True).click()
            expect(page.get_by_text(f"OPEN={name}", exact=True)).to_be_visible()
            expect(page.get_by_test_id("stStatusWidget")).to_be_hidden()
        # A key pressed elsewhere switches React Aria to the keyboard modality.
        page.get_by_label("Field 3").click()
        page.keyboard.type("abc")
        page.wait_for_timeout(250)
        assert page.evaluate(FOCUS_STATES) == [
            [name, False, False] for name in ("One", "Two", "Three", "Four")
        ]
        # The keyboard still moves between tabs, with the ring on the one it
        # reaches.
        page.get_by_role("tab", name="Two", exact=True).click()
        expect(page.get_by_text("OPEN=Two", exact=True)).to_be_visible()
        expect(page.get_by_test_id("stStatusWidget")).to_be_hidden()
        page.keyboard.press("ArrowRight")
        expect(page.get_by_text("OPEN=Three", exact=True)).to_be_visible()
        expect(page.get_by_role("tab", name="Three", exact=True)).to_be_focused()
        expect(page.get_by_test_id("stStatusWidget")).to_be_hidden()
        assert page.evaluate(FOCUS_STATES) == [
            ["One", False, False],
            ["Two", False, False],
            ["Three", True, True],
            ["Four", False, False],
        ]
        browser.close()
    assert errors == []
