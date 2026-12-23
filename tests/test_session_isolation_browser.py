# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""With `blitnoi.protocol.crossOriginIsolation`, the page is cross-origin
isolated and the session frontend keeps its socket in a worker that shares
memory with the page (docs/specs/ui-latency.md): the reply to a click is
read before the frame that follows the click is rendered."""

import os
import sys
from pathlib import Path

import pytest
from server_utils import free_port, server

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
sync_playwright = sync_api.sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", ROOT / "frontend/build-session")
)
pytestmark = pytest.mark.skipif(
    not (FRONTEND / "index.html").is_file(), reason="build the session frontend first"
)

APP = """import blitnoi as st
if "count" not in st.session_state:
    st.session_state.count = 0
if st.button("Increment"):
    st.session_state.count += 1
st.text("RESULT=" + str(st.session_state.count))
"""

# What the page sees of its own sockets: the worker's is not one of them.
PROBE = """window.pageSockets = 0;
const OriginalWebSocket = window.WebSocket;
window.WebSocket = class extends OriginalWebSocket {
  constructor(...args) { super(...args); window.pageSockets += 1; }
};"""


def command(script: Path, port: int, isolated: bool) -> list[str]:
    return [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false', "
            f"'--blitnoi.protocol.crossOriginIsolation', '{str(isolated).lower()}'])"
        ),
    ]


@pytest.mark.parametrize("isolated", [True, False])
def test_an_isolated_page_keeps_its_socket_in_a_worker(tmp_path, isolated):
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    port = free_port()
    with (
        server(command(script, port, isolated), port),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        context = browser.new_context()
        context.add_init_script(PROBE)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        response = page.goto(f"http://127.0.0.1:{port}/")
        assert response is not None
        headers = response.headers
        if isolated:
            assert headers["cross-origin-opener-policy"] == "same-origin"
            assert headers["cross-origin-embedder-policy"] == "credentialless"
        else:
            assert "cross-origin-opener-policy" not in headers
            assert "cross-origin-embedder-policy" not in headers
        expect(page.get_by_text("RESULT=0", exact=True)).to_be_visible(timeout=15000)
        assert page.evaluate("window.crossOriginIsolated") is isolated
        # The page opens no socket of its own when the worker holds it.
        assert (page.evaluate("window.pageSockets") == 0) is isolated
        for count in range(1, 4):
            page.get_by_role("button", name="Increment", exact=True).click()
            expect(page.get_by_text(f"RESULT={count}", exact=True)).to_be_visible(
                timeout=10000
            )
        # A reload resumes the session over a new worker socket.
        page.reload()
        expect(page.get_by_text("RESULT=3", exact=True)).to_be_visible(timeout=15000)
        page.get_by_role("button", name="Increment", exact=True).click()
        expect(page.get_by_text("RESULT=4", exact=True)).to_be_visible(timeout=10000)
        assert errors == []
        browser.close()
