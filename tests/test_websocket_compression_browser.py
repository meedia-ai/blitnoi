# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`server.enableWebsocketCompression` with a real browser: Chromium
negotiates permessage-deflate (crates/blitnoi-server/src/ws_deflate.rs),
the page shows the app, and the viewer's actions come and go compressed."""

import sys

import pytest
from server_utils import free_port, server

sync_api = pytest.importorskip("playwright.sync_api")

APP = """
import blitnoi as bn
name = bn.text_input("Identifiant")
bn.write(f"Bonjour {name}")
for i in range(100):
    bn.text(f"ligne {i} d'un rapport qui se répète " * 5)
"""

# A delta of 60 KB that compresses badly: more than the compressor's first
# buffer holds, which it once sent cut short.
LARGE_APP = """
import base64
import random
import blitnoi as bn
data = base64.b64encode(random.Random(0).randbytes(60000))[:60000].decode()
bn.markdown(f"<div style='display:none'>{data}</div>", unsafe_allow_html=True)
bn.write("Reçu en entier")
"""


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")
        yield browser
        browser.close()


def serve(tmp_path, *options: str, source: str = APP):
    app = tmp_path / "app.py"
    app.write_text(source, encoding="utf-8")
    port = free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(app),
        "--server.headless", "true",
        "--server.port", str(port),
        *options,
    ]  # fmt: skip
    return server(command, port), f"http://127.0.0.1:{port}/"


def open_page(browser, url):
    """The page, and the extensions its WebSocket's handshake agreed to."""
    context = browser.new_context()
    page = context.new_page()
    agreed = []
    cdp = context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.on(
        "Network.webSocketHandshakeResponseReceived",
        lambda event: agreed.append(
            {k.lower(): v for k, v in event["response"]["headers"].items()}.get(
                "sec-websocket-extensions"
            )
        ),
    )
    page.goto(url)
    return context, page, agreed


def test_the_browser_negotiates_compression_and_the_app_works(browser, tmp_path):
    running, url = serve(tmp_path, "--server.enableWebsocketCompression", "true")
    with running:
        context, page, agreed = open_page(browser, url)
        try:
            page.get_by_text("ligne 99").wait_for(timeout=60000)
            assert agreed == ["permessage-deflate; client_no_context_takeover"]
            field = page.get_by_label("Identifiant")
            field.fill("Ada")
            field.press("Enter")
            page.get_by_text("Bonjour Ada").wait_for(timeout=30000)
            page.get_by_text("ligne 99").wait_for(timeout=30000)
        finally:
            context.close()


def test_a_large_message_that_compresses_badly_comes_whole(browser, tmp_path):
    running, url = serve(
        tmp_path, "--server.enableWebsocketCompression", "true", source=LARGE_APP
    )
    with running:
        context, page, agreed = open_page(browser, url)
        try:
            page.get_by_text("Reçu en entier").wait_for(timeout=60000)
            assert agreed == ["permessage-deflate; client_no_context_takeover"]
        finally:
            context.close()


def test_without_the_option_the_browser_gets_no_compression(browser, tmp_path):
    running, url = serve(tmp_path)
    with running:
        context, page, agreed = open_page(browser, url)
        try:
            page.get_by_text("ligne 99").wait_for(timeout=60000)
            assert agreed == [None]
        finally:
            context.close()
