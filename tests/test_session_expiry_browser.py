# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A page whose session is gone tells its app (docs/specs/speci_issue_1628.md,
FR-1 and FR-3): the server restarts without a store under an open page, the
page cannot resume its session, starts a new one that names the one it gave
up, and that session's first run shows `bn.ext.sessions.expired` and the
notice of `blitnoi.sessions.expiredNotice`."""

import os
import sys
from pathlib import Path

import pytest
from server_utils import free_port, server

from blitnoi import cli

sync_api = pytest.importorskip("playwright.sync_api")

FRONTEND = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", cli._SESSION_FRONTEND_DIR)
)
pytestmark = pytest.mark.skipif(
    not (FRONTEND / "index.html").is_file(), reason="build the frontend first"
)

APP = """\
import blitnoi as st

st.text(f"expired={st.ext.sessions.expired}")
st.text_input("Name", key="name")
"""


def command(app: Path, port: int) -> list[str]:
    args = [
        "run", str(app), "--server.port", str(port), "--server.headless", "true",
        "--browser.gatherUsageStats", "false",
        "--blitnoi.sessions.expiredNotice", "Your session expired.",
    ]  # fmt: skip
    return [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); cli.main({args!r})"
        ),
    ]


def test_a_page_whose_session_is_gone_is_told(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(APP, encoding="utf-8")
    port = free_port()
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        with server(command(app, port), port):
            page.goto(f"http://127.0.0.1:{port}/")
            sync_api.expect(
                page.get_by_text("expired=False", exact=True)
            ).to_be_visible(timeout=30000)
            page.get_by_label("Name").fill("Ada")
            page.get_by_label("Name").press("Enter")
            page.wait_for_timeout(500)
        # The same port, a new process, no store: the session is gone.
        with server(command(app, port), port):
            sync_api.expect(page.get_by_text("expired=True", exact=True)).to_be_visible(
                timeout=60000
            )
            sync_api.expect(page.get_by_test_id("stToast")).to_contain_text(
                "Your session expired."
            )
            # As in Streamlit, the page sends the new session the values its
            # widgets hold.
            sync_api.expect(page.get_by_label("Name")).to_have_value("Ada")
        browser.close()
