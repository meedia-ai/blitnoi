# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Real browser checks of the opt-in source-built session frontend."""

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
FRONTEND = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", ROOT / "frontend/build-session")
)
if not (FRONTEND / "index.html").is_file():
    FRONTEND = ROOT / "frontend/upstream/frontend/app/build"
pytestmark = pytest.mark.skipif(
    not (FRONTEND / "index.html").is_file(), reason="build the session frontend first"
)


def test_form_reconnect_and_reload_preserve_runtime(tmp_path):
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
st.session_state.runs = st.session_state.get("runs", 0) + 1
st.write(f"RUNS={st.session_state.runs}")
if st.button("Assign Bob"):
    st.session_state.name = "Bob"
# Larger than a frame: fetched over HTTP, not pushed on the socket.
st.markdown("PAYLOAD:" + "z" * 70000)
with st.form("person"):
    name = st.text_input("Name", key="name")
    if st.form_submit_button("Save"):
        st.session_state.saved = name
st.write("SAVED=" + st.session_state.get("saved", ""))
""",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false'])"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        context.add_init_script("""window.sessionSockets = [];
          const OriginalWebSocket = window.WebSocket;
          window.WebSocket = class extends OriginalWebSocket {
            constructor(...args) { super(...args); window.sessionSockets.push(this); }
          };""")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        payloads = []
        page.on(
            "response",
            lambda response: (
                payloads.append(response.status)
                if "/_blitnoi/blob/" in response.url
                else None
            ),
        )
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("RUNS=1", exact=True)).to_be_visible(timeout=15000)
        try:
            expect(page.get_by_text("PAYLOAD:", exact=False)).to_be_visible(
                timeout=5000
            )
        except AssertionError:
            pytest.fail(
                f"Payload responses: {payloads}; dialog: {page.get_by_test_id('stDialog').all_inner_texts()}; errors: {errors}"
            )
        page.get_by_role("textbox", name="Name").fill("Alice")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_text("SAVED=Alice", exact=True)).to_be_visible()
        expect(page.get_by_text("RUNS=2", exact=True)).to_be_visible()
        page.get_by_role("button", name="Assign Bob", exact=True).click()
        expect(page.get_by_role("textbox", name="Name")).to_have_value("Bob")
        expect(page.get_by_text("RUNS=3", exact=True)).to_be_visible()
        expect(page.get_by_text("PAYLOAD:", exact=False)).to_be_visible()
        assert payloads
        assert all(status == 200 for status in payloads)
        page.evaluate("window.sessionSockets.at(-1).close()")
        page.wait_for_function(
            "window.sessionSockets.length >= 2 && window.sessionSockets.at(-1).readyState === 1"
        )
        # No user action occurred; reconnect must not request another script run.
        page.wait_for_timeout(500)
        expect(page.get_by_text("RUNS=3", exact=True)).to_be_visible()
        page.reload()
        expect(page.get_by_text("SAVED=Alice", exact=True)).to_be_visible(timeout=15000)
        expect(page.get_by_text("RUNS=3", exact=True)).to_be_visible()
        expect(page.get_by_role("textbox", name="Name")).to_have_value("Bob")
        # Opening from the current tab copies sessionStorage; the Web Lock
        # prevents the new document from taking over the original session.
        with page.expect_popup() as opening:
            page.evaluate("window.open(window.location.href)")
        duplicate = opening.value
        expect(duplicate.get_by_text("RUNS=1", exact=True)).to_be_visible(timeout=15000)
        expect(duplicate.get_by_role("textbox", name="Name")).to_have_value("")
        expect(page.get_by_text("RUNS=3", exact=True)).to_be_visible()
        # Another address loaded in the tab is a new visit, not a reload: it
        # runs that address in a session of its own.
        page.goto(f"http://127.0.0.1:{port}/?visit=2")
        expect(page.get_by_text("RUNS=1", exact=True)).to_be_visible(timeout=15000)
        expect(page.get_by_role("textbox", name="Name")).to_have_value("")
        assert errors == []
        browser.close()


def test_evicted_page_restores_and_its_first_callback_runs_once(tmp_path):
    script = tmp_path / "durable.py"
    script.write_text(
        """import blitnoi as st
st.session_state.setdefault("count", 0)
st.session_state.setdefault("resumes", 0)
@st.ext.sessions.on_resume
def rebuilt():
    st.session_state.resumes += 1
def clicked():
    st.session_state.count += 1
st.text_input("Name", key="name")
st.button("Increment", on_click=clicked)
st.write(f"COUNT={st.session_state.count} RESUMES={st.session_state.resumes}")
""",
        encoding="utf-8",
    )
    port = free_port()
    args = [
        "run",
        str(script),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--blitnoi.sessions.backend",
        "store",
        "--blitnoi.sessions.evictAfter",
        "0.1",
        "--blitnoi.sessions.disconnectedTtl",
        "120",
        "--blitnoi.sessions.namespace",
        "protocol-browser",
    ]
    command = [
        sys.executable,
        "-c",
        f"from pathlib import Path; from blitnoi import cli; cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); cli.main({args!r})",
    ]
    store = tmp_path / "store"
    store.mkdir()
    env = {
        **os.environ,
        "STREAMLIT_BLITNOI_SESSIONS_STORE_URL": store.as_uri(),
        "STREAMLIT_BLITNOI_SESSIONS_SIGNING_KEY": "k" * 40,
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        with server(command, port, env=env) as process:
            page.goto(f"http://127.0.0.1:{port}/")
            expect(page.get_by_text("COUNT=0 RESUMES=0", exact=True)).to_be_visible(
                timeout=15000
            )
            page.get_by_role("textbox", name="Name").fill("Ada")
            page.get_by_role("textbox", name="Name").press("Enter")
            page.get_by_role("button", name="Increment", exact=True).click()
            expect(page.get_by_text("COUNT=1 RESUMES=0", exact=True)).to_be_visible()
            identity = page.evaluate("sessionStorage.getItem('blitnoi:session:v1:/')")
            # Navigate away, retaining tab-local proof but closing the socket.
            page.goto("about:blank")
            deadline = time.monotonic() + 10
            while (
                not list(store.rglob("session-v1-data/*"))
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            assert list(store.rglob("session-v1-data/*")), (
                "eviction published a complete checkpoint"
            )
            page.goto(f"http://127.0.0.1:{port}/")
            try:
                expect(page.get_by_text("COUNT=1 RESUMES=1", exact=True)).to_be_visible(
                    timeout=15000
                )
            except AssertionError:
                process.terminate()
                process.wait(timeout=5)
                pytest.fail(process.stderr.read().decode())
            expect(page.get_by_role("textbox", name="Name")).to_have_value("Ada")
            assert identity is not None
            page.get_by_role("button", name="Increment", exact=True).click()
            expect(page.get_by_text("COUNT=2 RESUMES=1", exact=True)).to_be_visible()
        # Graceful shutdown publishes the protocol checkpoint too. A new
        # process restores Python values AND rebuilds callback registration.
        with server(command, port, env=env):
            page.reload()
            expect(page.get_by_text("COUNT=2 RESUMES=2", exact=True)).to_be_visible(
                timeout=15000
            )
            page.get_by_role("button", name="Increment", exact=True).click()
            expect(page.get_by_text("COUNT=3 RESUMES=2", exact=True)).to_be_visible()
        browser.close()


def test_focus_and_form_effects_do_not_replay_on_reload(tmp_path):
    script = tmp_path / "effects.py"
    script.write_text(
        """import blitnoi as st
st.text_input("Initial focus", focus=True)
with st.form("validated", clear_on_submit=True):
    # A rule the server checks: the text area's `required` is Streamlit's,
    # checked in the browser, since 1.67.
    age = st.text_area(
        "Age", value="?", validator=lambda v: None if v.isdigit() else "Enter your age."
    )
    comment = st.text_input("Comment")
    sent = st.form_submit_button("Send")
st.text(f"sent={sent} age={age} comment={comment}")
""",
        encoding="utf-8",
    )
    port = free_port()
    args = [
        "run",
        str(script),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
    ]
    command = [
        sys.executable,
        "-c",
        f"from pathlib import Path; from blitnoi import cli; cli._SESSION_FRONTEND_DIR=Path({str(FRONTEND)!r}); cli.main({args!r})",
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{port}/")
        expect(
            page.get_by_role("textbox", name="Initial focus", exact=True)
        ).to_be_focused(timeout=15000)
        page.get_by_role("textbox", name="Comment", exact=True).fill("kept")
        page.get_by_role("button", name="Send", exact=True).click()
        age = page.get_by_role("textbox", name="Age", exact=False)
        expect(age).to_be_focused()
        expect(page.get_by_role("textbox", name="Comment", exact=True)).to_have_value(
            "kept"
        )
        age.fill("42")
        page.get_by_role("button", name="Send", exact=True).click()
        expect(
            page.get_by_text("sent=True age=42 comment=kept", exact=True)
        ).to_be_visible()
        expect(age).to_have_value("?")
        expect(page.get_by_role("textbox", name="Comment", exact=True)).to_have_value(
            ""
        )
        page.reload()
        expect(
            page.get_by_text("sent=True age=42 comment=kept", exact=True)
        ).to_be_visible()
        expect(
            page.get_by_role("textbox", name="Initial focus", exact=True)
        ).not_to_be_focused()
        expect(page.get_by_role("textbox", name="Age", exact=False)).to_have_value("?")
        expect(page.get_by_role("textbox", name="Comment", exact=True)).to_have_value(
            ""
        )
        assert errors == []
        browser.close()


def test_snapshot_html_keeps_charts_and_dataframe_interactive(tmp_path, monkeypatch):
    from test_export_html_browser import SCRIPT, test_the_single_file_opens_from_disk

    from blitnoi import cli
    from blitnoi.testing.v1 import AppTest

    monkeypatch.setattr(cli, "_SESSION_FRONTEND_DIR", FRONTEND)
    target = AppTest.from_string(SCRIPT).run().export(tmp_path / "charts.html")
    assert 'name="blitnoi-snapshot-format"' in target.read_text(encoding="utf-8")
    test_the_single_file_opens_from_disk(target, "chromium")


@pytest.mark.parametrize("format", ["pdf", "png"])
def test_snapshot_preserves_rendered_exports(tmp_path, monkeypatch, format):
    from test_export_pdf_browser import SCRIPT, text_of

    from blitnoi import _config, _render, cli
    from blitnoi.testing.v1 import AppTest

    monkeypatch.setattr(cli, "_SESSION_FRONTEND_DIR", FRONTEND)
    _config._set_option("blitnoi.export.browserSandbox", False, "test")
    try:
        target = AppTest.from_string(SCRIPT).run().export(tmp_path / f"report.{format}")
        data = target.read_bytes()
        if format == "pdf":
            assert data.startswith(b"%PDF-")
            text = text_of(target)
            for content in ("Weekly KPI report", "TAB-TWO-CONTENT", "ROW-200"):
                assert content in text
        else:
            assert data.startswith(b"\x89PNG")
            width, height = _render.png_size(data)
            assert width == 2560
            assert height > 5400
    finally:
        _config._reset()


@pytest.mark.parametrize("format", ["site", "zip", "html"])
def test_offline_export_uses_session_snapshot(tmp_path, monkeypatch, format):
    import zipfile

    from blitnoi import cli
    from blitnoi.testing.v1 import AppTest

    monkeypatch.setattr(cli, "_SESSION_FRONTEND_DIR", FRONTEND)
    app = AppTest.from_string("""import blitnoi as st
import numpy as np
st.title("Snapshot report")
st.text_input("Frozen", "saved")
st.button("Unavailable action")
st.image(np.zeros((8, 8, 3), dtype=np.uint8), caption="Packaged image")
st.markdown("INLINE-PAYLOAD:" + "z" * 40000)
first, second = st.tabs(["Summary", "Details"])
first.write("First tab")
second.write("Second tab")
""").run()
    target = tmp_path / ("site" if format == "site" else f"report.{format}")
    app.export(target, format=format)
    if format == "zip":
        with zipfile.ZipFile(target) as archive:
            archive.extractall(tmp_path / "site")
        target = tmp_path / "site"
    index = target if format == "html" else target / "index.html"
    assert 'name="blitnoi-snapshot-format"' in index.read_text(encoding="utf-8")
    if format != "html":
        assert (target / "data/protos.pb").read_bytes().startswith(b"\x08\x01")
    port = free_port()
    command = [
        sys.executable,
        "-m",
        "http.server",
        str(port),
        "--bind",
        "127.0.0.1",
        "--directory",
        str(tmp_path),
    ]
    with server(command, port, health_path="/"), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        sockets, requests, errors = [], [], []
        page.on("websocket", lambda socket: sockets.append(socket.url))
        page.on("request", lambda request: requests.append(request.url))
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(
            index.as_uri() if format == "html" else f"http://127.0.0.1:{port}/site/"
        )
        expect(page.get_by_role("heading", name="Snapshot report")).to_be_visible(
            timeout=15000
        )
        expect(page.get_by_role("textbox", name="Frozen")).to_have_value("saved")
        expect(page.get_by_role("textbox", name="Frozen")).to_be_disabled()
        expect(page.get_by_role("button", name="Unavailable action")).to_be_disabled()
        expect(page.get_by_text("INLINE-PAYLOAD:", exact=False)).to_be_visible()
        page.wait_for_function(
            """() => [...document.querySelectorAll('[data-testid="stImage"] img')]
                .some(image => image.complete && image.naturalWidth === 8)"""
        )
        page.get_by_role("tab", name="Details", exact=True).click()
        expect(page.get_by_text("Second tab", exact=True)).to_be_visible()
        expect(page.get_by_test_id("stApp")).to_have_attribute(
            "data-test-connection-state", "STATIC_CONNECTED"
        )
        expect(page.get_by_test_id("stApp")).to_have_attribute(
            "data-test-script-state", "notRunning"
        )
        assert not sockets
        assert not [url for url in requests if url.startswith("https://")]
        assert not [
            url for url in requests if "/_blitnoi/" in url or "/_stcore/" in url
        ]
        assert not errors
        browser.close()


def test_in_app_export_download_uses_the_same_snapshot_format(tmp_path):
    import zipfile

    script = tmp_path / "snapshot.py"
    script.write_text(
        """import blitnoi as st
import numpy as np
from functools import partial
name = st.text_input("Name")
st.sidebar.text_input("Omitted", key="omitted")
st.write("Captured: " + name)
st.image(np.zeros((8, 8, 3), dtype=np.uint8))
st.download_button("Download page", data=partial(st.ext.export.snapshot, sidebar=False), file_name="page.zip", mime="application/zip", on_click="ignore")
""",
        encoding="utf-8",
    )
    port = free_port()
    args = [
        "run",
        str(script),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--blitnoi.export.inAppSnapshots",
        "true",
    ]
    command = [
        sys.executable,
        "-c",
        f"from pathlib import Path; from blitnoi import cli; cli._SESSION_FRONTEND_DIR=Path({str(FRONTEND)!r}); cli.main({args!r})",
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_role("textbox", name="Omitted", exact=True).fill(
            "excluded-widget-value"
        )
        page.get_by_role("textbox", name="Omitted", exact=True).press("Enter")
        page.get_by_role("textbox", name="Name", exact=True).fill("Alice")
        page.get_by_role("textbox", name="Name", exact=True).press("Enter")
        expect(page.get_by_text("Captured: Alice", exact=True)).to_be_visible()
        live_media_url = (
            page.get_by_test_id("stImage").locator("img").get_attribute("src")
        )
        assert "&g=" in live_media_url
        with page.expect_download() as download:
            page.get_by_role("button", name="Download page", exact=True).click()
        saved = tmp_path / "page.zip"
        download.value.save_as(saved)
        browser.close()
    with zipfile.ZipFile(saved) as archive:
        assert archive.read("data/protos.pb").startswith(b"\x08\x01")
        assert b"Captured: Alice" in archive.read("data/protos.pb")
        assert b"excluded-widget-value" not in archive.read("data/protos.pb")
        assert b"&g=" not in archive.read("data/protos.pb")
        assert live_media_url.split("&g=", 1)[1].encode() not in archive.read(
            "data/protos.pb"
        )
        assert b"blitnoi-snapshot-format" in archive.read("index.html")
        archive.extractall(tmp_path / "offline")
    # The app process and its media store have gone away. The downloaded
    # archive must still show the captured widget value and packaged image.
    port = free_port()
    command = [
        sys.executable,
        "-m",
        "http.server",
        str(port),
        "--bind",
        "127.0.0.1",
        "--directory",
        str(tmp_path),
    ]
    with server(command, port, health_path="/"), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors, sockets = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("websocket", lambda socket: sockets.append(socket.url))
        page.goto(f"http://127.0.0.1:{port}/offline/")
        expect(page.get_by_text("Captured: Alice", exact=True)).to_be_visible()
        expect(page.get_by_role("textbox", name="Name", exact=True)).to_have_value(
            "Alice"
        )
        expect(page.get_by_role("textbox", name="Name", exact=True)).to_be_disabled()
        page.wait_for_function(
            """() => [...document.querySelectorAll('[data-testid="stImage"] img')]
                .some(image => image.complete && image.naturalWidth === 8)"""
        )
        assert not errors
        assert not sockets
        browser.close()


def test_a_page_that_is_not_a_secure_context_starts(tmp_path):
    """A page served over plain HTTP from another host is not a secure
    context, so the browser offers no crypto.randomUUID(); the transport
    still names its tab and the page runs instead of staying blank."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
st.session_state.runs = st.session_state.get("runs", 0) + 1
st.text(f"RUNS={st.session_state.runs}")
st.button("Again")
""",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false'])"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        # Loopback addresses are secure contexts, so the method is removed
        # as an insecure page would lack it.
        context.add_init_script("delete Crypto.prototype.randomUUID")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("RUNS=1", exact=True)).to_be_visible(timeout=15000)
        assert page.evaluate("typeof crypto.randomUUID") == "undefined"
        page.get_by_role("button", name="Again").click()
        expect(page.get_by_text("RUNS=2", exact=True)).to_be_visible()
        assert errors == []
        browser.close()


def test_a_page_from_another_build_is_told_so_and_reloads_once(tmp_path):
    """The page carries the served build's identity, which the browser echoes
    in Hello; a page from another build gets a typed refusal and reloads onto
    the served build instead of retrying a protocol it may not speak (S-21,
    R-4). A full command queue is reported, not silently dropped (S-18)."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
st.session_state.runs = st.session_state.get("runs", 0) + 1
st.text(f"RUNS={st.session_state.runs}")
""",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false'])"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        # The first document pretends to come from another build: its meta
        # names an identity the server does not serve. Rewriting the served
        # HTML through a route would make Chromium refuse the loopback
        # WebSocket, so the meta is changed in the page before its scripts run.
        context.add_init_script("""(() => {
          try {
            if (sessionStorage.getItem("test:stale-build")) return;
            sessionStorage.setItem("test:stale-build", "1");
          } catch (e) { return; }
          new MutationObserver((_, observer) => {
            const meta = document.querySelector('meta[name="blitnoi-session-build"]');
            if (meta) { meta.setAttribute("content", "0".repeat(16)); observer.disconnect(); }
          }).observe(document, { childList: true, subtree: true });
        })()""")
        documents = []
        page.on(
            "request",
            lambda request: (
                documents.append(request.url)
                if request.resource_type == "document"
                else None
            ),
        )
        frames = []
        page.on(
            "websocket",
            # Playwright marks its handlers, which a builtin method cannot be.
            # pylint: disable-next=unnecessary-lambda
            lambda socket: socket.on("framereceived", lambda data: frames.append(data)),  # noqa: PLW0108
        )
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("RUNS=1", exact=True)).to_be_visible(timeout=20000)
        assert len(documents) == 2, f"the refusal reloaded the page once: {documents}"
        # The first socket received one typed refusal and nothing else.
        payloads = [f for f in frames if isinstance(f, bytes)]
        assert any(b"incompatible_build" in f for f in payloads[:2])
        metrics = page.request.get(f"http://127.0.0.1:{port}/_stcore/metrics").text()
        assert 'blitnoi_protocol_connections_total{event="rejected"} 1' in metrics
        assert 'blitnoi_protocol_connections_total{event="welcomed"} 1' in metrics
        browser.close()


def test_large_arrow_buffers_travel_by_content_apart_from_their_element(tmp_path):
    """An element's large Arrow buffer leaves the element and is fetched by
    content (S-26): the rest of the page, and the element's own metadata,
    arrive on the WebSocket at once; a rerun with the same rows sends a Keep
    and fetches nothing; changed rows fetch one new buffer (S-8, S-29)."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
import numpy as np
import pandas as pd
st.session_state.seed = st.session_state.get("seed", 0)
if st.button("Change rows"):
    st.session_state.seed += 1
st.button("Rerun")
st.session_state.runs = st.session_state.get("runs", 0) + 1
rows = np.random.default_rng(st.session_state.seed).random((30000, 8))
st.dataframe(pd.DataFrame(rows, columns=list("abcdefgh")), hide_index=True,
    column_config={"a": st.column_config.NumberColumn(width=90)})
st.text(f"RUNS={st.session_state.runs}")
""",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false'])"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        blobs, frames = [], []
        page.on(
            "response",
            lambda response: (
                blobs.append(response) if "/_blitnoi/blob/" in response.url else None
            ),
        )
        page.on(
            "websocket",
            lambda socket: socket.on(
                "framereceived",
                lambda data: frames.append(len(data) if isinstance(data, bytes) else 0),
            ),
        )
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("RUNS=1", exact=True)).to_be_visible(timeout=15000)
        grid = page.get_by_test_id("stDataFrame")
        grid.click(position={"x": 60, "y": 60})
        expect(grid.locator("table")).to_contain_text("0.", timeout=15000)
        assert len(blobs) == 1, [b.url for b in blobs]
        assert blobs[0].status == 200, [b.url for b in blobs]
        buffer_bytes = int(blobs[0].headers.get("content-length", "0"))
        assert buffer_bytes > 1_000_000, "the Arrow buffer travels by content"
        # The WebSocket carried the page without the buffer.
        assert sum(frames) < 200_000, sum(frames)
        # Same rows at the next run: the node is kept, nothing is fetched.
        before = len(blobs)
        page.get_by_role("button", name="Rerun", exact=True).click()
        expect(page.get_by_text("RUNS=2", exact=True)).to_be_visible()
        page.wait_for_timeout(500)
        assert len(blobs) == before, "an equal buffer is recognized and kept"
        # Changed rows fetch one new buffer.
        page.get_by_role("button", name="Change rows", exact=True).click()
        expect(page.get_by_text("RUNS=3", exact=True)).to_be_visible()
        grid.click(position={"x": 60, "y": 60})
        deadline = time.monotonic() + 10
        while len(blobs) < before + 1 and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert len(blobs) == before + 1, "changed rows fetch one new buffer"
        assert blobs[-1].url != blobs[0].url
        browser.close()


def test_widget_values_travel_as_a_patch_and_python_sees_them_all(tmp_path):
    """With the negotiated capability, a rerun carries only the widgets whose
    values differ from the replicated widget state, and the server
    reconstructs the complete input: the script reads every slider (S-20,
    R-11). The command on the wire is a fraction of the full state."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
values = [st.slider(f"Slider {i}", 0, 100, i, key=f"s{i}") for i in range(40)]
st.text(f"SUM={sum(values)}")
""",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false'])"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        sent: list[int] = []
        page.on(
            "websocket",
            lambda socket: socket.on(
                "framesent",
                lambda frame: sent.append(
                    len(frame if isinstance(frame, (bytes, str)) else frame["payload"])
                ),
            ),
        )
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("SUM=780")).to_be_visible(timeout=30000)
        # Settle, then move one slider by keyboard. The first interaction
        # carries the full state: nothing has replicated the widget state yet
        # (a missing base requires full state). It replicates with that run.
        page.wait_for_timeout(500)
        slider = page.locator('input[type="range"][aria-label="Slider 3"]')
        slider.focus()
        page.keyboard.press("ArrowRight")
        expect(page.get_by_text("SUM=781")).to_be_visible(timeout=15000)
        page.wait_for_timeout(300)
        before = len(sent)
        # The second interaction: one changed value against the replicated
        # state, far below the full state of forty sliders (over 2 kB).
        slider.focus()
        page.keyboard.press("ArrowRight")
        expect(page.get_by_text("SUM=782")).to_be_visible(timeout=15000)
        page.wait_for_timeout(300)
        frames = sent[before:]
        assert frames, "no frame sent for the interaction"
        assert max(frames) < 400, frames
        metrics = page.request.get(f"http://127.0.0.1:{port}/_stcore/metrics").text()
        assert 'blitnoi_protocol_commands_total{event="widget_patch"} 1' in metrics
        assert 'event="widget_base_stale"} ' not in metrics or (
            'event="widget_base_stale"} 0' in metrics
        )
        browser.close()


def test_failed_content_comes_back_on_an_idle_page(tmp_path):
    """A payload that failed is fetched again once its cooldown ends, with no
    scroll, click or message to wake the page; a hash worker whose script
    did not load is replaced rather than failing every later payload."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
with st.sidebar:
    # Larger than a frame: fetched over HTTP, not pushed on the socket.
    st.markdown("LOGO:" + "z" * 70000)
st.write("READY")
""",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false'])"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        warnings = []
        page.on(
            "console",
            lambda message: (
                warnings.append(message.text) if message.type == "warning" else None
            ),
        )
        failed = []

        def fail_once(route):
            if failed:
                route.continue_()
            else:
                failed.append(route.request.url)
                route.fulfill(status=503, body="")

        page.route("**/SessionHash.worker-*.js", fail_once)
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("READY", exact=True)).to_be_visible(timeout=15000)
        sidebar = page.get_by_test_id("stSidebar")
        expect(sidebar.get_by_text("Content unavailable", exact=False)).to_be_visible(
            timeout=10000
        )
        assert failed, "the hash worker's script was requested"
        assert any("Session content unavailable" in text for text in warnings)
        # Nothing happens on the page: the retry comes from its own timer.
        expect(sidebar.get_by_text("LOGO:", exact=False)).to_be_visible(timeout=40000)
        expect(sidebar.get_by_text("Content unavailable", exact=False)).to_have_count(0)
        browser.close()


@pytest.mark.parametrize("isolated", [False, True])
def test_a_page_whose_server_restarted_starts_a_new_session(tmp_path, isolated):
    """After a restart without a checkpoint, the server refuses the session
    the page holds; the page starts a new one instead of trying it forever
    (a browser that cannot be resumed starts a new session)."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
st.session_state.runs = st.session_state.get("runs", 0) + 1
st.write(f"RUNS={st.session_state.runs}")
st.button("Rerun")
# The old page has a sidebar and many more nodes than the new one: a view
# that kept its positions would look for nodes of the old session.
if st.session_state.runs > 1:
    st.sidebar.write("SIDE")
    for index in range(300):
        st.write(f"LINE{index}")
""",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false', "
            "'--blitnoi.protocol.crossOriginIsolation', '"
            + str(isolated).lower()
            + "'])"
        ),
    ]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        refusals, failures = [], []
        page.on(
            "console",
            lambda message: (
                refusals.append(message.text)
                if "Session not resumable" in message.text
                else failures.append(message.text)
                if "Session protocol:" in message.text
                else None
            ),
        )
        with server(command, port):
            page.goto(f"http://127.0.0.1:{port}/")
            expect(page.get_by_text("RUNS=1", exact=True)).to_be_visible(timeout=15000)
            page.get_by_role("button", name="Rerun").click()
            expect(page.get_by_text("RUNS=2", exact=True)).to_be_visible()
        with server(command, port):
            # The page reconnects by itself: no reload.
            expect(page.get_by_text("RUNS=1", exact=True)).to_be_visible(timeout=60000)
            assert refusals, "the stored session was given up"
            assert failures == []
            page.get_by_role("button", name="Rerun").click()
            expect(page.get_by_text("RUNS=2", exact=True)).to_be_visible()
        browser.close()


def test_selectbox_and_multiselect_open_their_options(tmp_path):
    """The popovers of a selectbox and a multiselect open. Their chunks read
    react-aria's ButtonContext from the entry chunk at their top level; when
    patch 0021 merged chunks into a cycle with the entry, they ran before it
    and read `undefined`, and the widget showed its error boundary instead
    ("Cannot read properties of undefined (reading 'Provider')")."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
st.selectbox("Selectbox", ["alpha", "beta"])
st.multiselect("Multiselect", ["gamma", "delta"])
st.text("ready")
""",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false'])"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("ready", exact=True)).to_be_visible(timeout=30000)
        for label, option in (("Selectbox", "beta"), ("Multiselect", "delta")):
            page.get_by_label(label).first.click()
            expect(page.get_by_role("option", name=option)).to_be_visible(timeout=10000)
            page.keyboard.press("Escape")
        expect(page.get_by_text("Cannot read properties")).to_have_count(0)
        browser.close()


def _assigned_text_app(tmp_path, *options):
    """A text area whose value the script assigns through its key, as an
    app that loads a long transcript does: the assignment is an effect."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
size = int(st.query_params.get("size", "153600"))
if st.button("Load"):
    st.session_state.verbatim = (
        ("Segment de transcription. " * 45 + "\\n\\n") * (size // 1024 + 1)
    )[:size]
    st.rerun()
if st.button("Count"):
    st.session_state.counted = st.session_state.get("counted", 0) + 1
st.text_area("Verbatim", height=200, key="verbatim")
st.write(f"LENGTH={len(st.session_state.get('verbatim', ''))}")
st.write(f"COUNTED={st.session_state.get('counted', 0)}")
""",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false'"
            f"{''.join(', ' + repr(o) for o in options)}])"
        ),
    ]
    return command, port


def _protocol_errors(page):
    errors = []
    page.on(
        "console",
        lambda message: (
            errors.append(message.text) if "Session protocol:" in message.text else None
        ),
    )
    return errors


def test_a_value_assigned_larger_than_a_frame_reaches_the_widget(tmp_path):
    """A value assignment carries the whole element as an effect; a body
    larger than a frame travels by content instead of failing the session."""
    command, port = _assigned_text_app(tmp_path)
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors = _protocol_errors(page)
        blobs = []
        page.on(
            "response",
            lambda response: (
                blobs.append(response.status)
                if "/_blitnoi/blob/" in response.url
                else None
            ),
        )
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("LENGTH=0", exact=True)).to_be_visible(timeout=15000)
        page.get_by_role("button", name="Load", exact=True).click()
        expect(page.get_by_text("LENGTH=153600", exact=True)).to_be_visible(
            timeout=15000
        )
        area = page.get_by_role("textbox", name="Verbatim")
        expect(area).to_have_js_property("value.length", 153600)
        assert 200 in blobs
        # The widget is live: an edit reaches the script.
        area.press("End")
        area.type("!")
        area.press("Control+Enter")
        expect(page.get_by_text("LENGTH=153601", exact=True)).to_be_visible()
        # A reload finds the page whole, and nothing replays the assignment.
        page.reload()
        expect(page.get_by_text("LENGTH=153601", exact=True)).to_be_visible(
            timeout=15000
        )
        expect(page.get_by_role("textbox", name="Verbatim")).to_have_js_property(
            "value.length", 153601
        )
        assert errors == []
        browser.close()


def test_an_effect_too_large_for_a_frame_fails_its_run_not_the_session(tmp_path):
    """With content inline up to the frame's size, an assignment that cannot
    fit a frame is refused with its run; the session goes on."""
    command, port = _assigned_text_app(
        tmp_path,
        "--blitnoi.protocol.inlineBytes",
        "65536",
    )
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors = _protocol_errors(page)
        page.goto(f"http://127.0.0.1:{port}/?size=65300")
        expect(page.get_by_text("COUNTED=0", exact=True)).to_be_visible(timeout=15000)
        page.get_by_role("button", name="Load", exact=True).click()
        page.wait_for_timeout(2000)
        page.get_by_role("button", name="Count", exact=True).click()
        expect(page.get_by_text("COUNTED=1", exact=True)).to_be_visible(timeout=15000)
        assert errors == []
        browser.close()


def test_a_body_within_a_frame_comes_on_the_socket_without_a_request(tmp_path):
    """A browser that offers `pushed_content` gets a body larger than the
    inline limit and within a frame ahead of the update that references it,
    and shows it without a request: a round trip sooner."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
st.session_state.runs = st.session_state.get("runs", 0) + 1
st.write(f"RUNS={st.session_state.runs}")
st.button("Rerun")
st.markdown(f"BODY{st.session_state.runs}:" + "z" * 40000)
""",
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false'])"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors = _protocol_errors(page)
        blobs = []
        page.on(
            "request",
            lambda request: (
                blobs.append(request.url) if "/_blitnoi/blob/" in request.url else None
            ),
        )
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("BODY1:", exact=False)).to_be_visible(timeout=15000)
        # A new body at the next run comes the same way.
        page.get_by_role("button", name="Rerun", exact=True).click()
        expect(page.get_by_text("RUNS=2", exact=True)).to_be_visible()
        expect(page.get_by_text("BODY2:", exact=False)).to_be_visible()
        assert blobs == []
        assert errors == []
        browser.close()
