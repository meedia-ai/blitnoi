# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A page whose script chunks a proxy refuses reloads itself (RELOAD_ON_CHUNK_ERROR
in crates/blitnoi-server/src/assets.rs): a first visit loads about ninety
chunks at once, and a router with a small request queue answers part of them
with 503. Without the reload, a single missing chunk leaves the page blank.
At any time: a reload resumes the session, so a chunk refused after the
viewer acted reloads the page too, which keeps what the viewer did."""

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

from blitnoi import cli

sync_api = pytest.importorskip("playwright.sync_api")

APP = """
import blitnoi as bn
bn.text_input("Identifiant")
if bn.button("Chart"):
    import plotly.graph_objects as go
    bn.plotly_chart(go.Figure(go.Bar(y=[1, 2])))
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")
        yield browser
        browser.close()


@pytest.fixture(scope="module")
def url(tmp_path_factory):
    app = tmp_path_factory.mktemp("app") / "app.py"
    app.write_text(APP, encoding="utf-8")
    port = free_port()
    process = subprocess.Popen(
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
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ),
    )
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/_stcore/health", timeout=1
                ):
                    break
            except OSError:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail("blitnoi did not start")
                time.sleep(0.2)
        yield f"http://127.0.0.1:{port}/"
    finally:
        process.terminate()
        process.wait(timeout=30)


def refuse(page, which):
    """Answers 503, as an overloaded router, to the chunks `which` picks."""
    refused, seen = [], {}

    def route(r):
        chunk = r.request.url
        seen[chunk] = seen.get(chunk, 0) + 1
        if which(chunk, len(seen), seen[chunk]):
            refused.append(chunk)
            r.fulfill(status=503, body="Service Unavailable")
        else:
            r.continue_()

    page.route("**/static/**/*.js", route)
    return refused


def test_the_page_reloads_itself_after_refused_chunks(browser, url):
    context = browser.new_context()
    page = context.new_page()
    loads = []
    page.on("load", lambda _: loads.append(time.monotonic()))
    # every third chunk refused on the first visit, as the router did
    refused = refuse(page, lambda _chunk, n, times: times == 1 and n % 3 == 0)

    page.goto(url)
    page.get_by_label("Identifiant").wait_for(timeout=60000)

    assert refused, "some chunks were refused"
    assert len(loads) >= 2, "the page reloaded itself"
    context.close()


def test_the_page_stops_reloading_when_a_chunk_never_loads(browser, url):
    context = browser.new_context()
    page = context.new_page()
    loads = []
    page.on("load", lambda _: loads.append(time.monotonic()))
    # the entry module's first import refused every time: the page cannot
    # start, and must not reload forever
    target = {}

    def which(chunk, _n, _times):
        if "index." not in chunk:
            target.setdefault("chunk", chunk)
        return chunk == target.get("chunk")

    refuse(page, which)
    page.goto(url)
    page.wait_for_timeout(15000)

    # the first load and at most three reloads a minute
    assert 2 <= len(loads) <= 4
    context.close()


def test_a_chunk_refused_after_the_viewer_acted_reloads_into_the_session(browser, url):
    pytest.importorskip("plotly")
    context = browser.new_context()
    page = context.new_page()
    loads = []
    page.on("load", lambda _: loads.append(time.monotonic()))
    # the chart's chunk, loaded when the viewer asks for the chart, refused
    # the first time
    (chart,) = (
        path.name
        for path in (cli._SESSION_FRONTEND_DIR / "static" / "js").glob("*.js")
        if "stPlotlyChart" in path.read_text(encoding="utf-8")
    )
    refused = refuse(
        page, lambda chunk, _n, times: chunk.endswith(chart) and times == 1
    )

    page.goto(url)
    field = page.get_by_label("Identifiant")
    field.wait_for(timeout=60000)
    field.fill("kept")
    field.press("Enter")
    page.get_by_role("button", name="Chart").click()
    page.get_by_test_id("stPlotlyChart").wait_for(timeout=30000)

    assert refused, "the chart's chunk was asked for, and refused"
    assert len(loads) >= 2, "the page reloaded after the viewer acted"
    assert page.get_by_label("Identifiant").input_value() == "kept", "same session"
    context.close()


@pytest.mark.parametrize("failure", ["access", "read", "write"])
def test_unavailable_reload_counter_does_not_reload(browser, url, failure):
    context = browser.new_context()
    try:
        # Fail before any page script can access storage, including when reads
        # work but persisting the attempt fails because the quota is exhausted.
        context.add_init_script(
            """(() => {
                const failure = FAILURE;
                if (failure === "access") {
                    Object.defineProperty(window, "sessionStorage", {
                        get() { throw new DOMException("blocked", "SecurityError"); }
                    });
                } else {
                    const method = failure === "read" ? "getItem" : "setItem";
                    Storage.prototype[method] = function() {
                        throw new DOMException("blocked", failure === "read"
                            ? "SecurityError" : "QuotaExceededError");
                    };
                }
            })();""".replace("FAILURE", repr(failure))
        )
        page = context.new_page()
        loads = []
        page.on("load", lambda _: loads.append(time.monotonic()))
        refused = refuse(page, lambda chunk, _n, _times: "index." in chunk)
        page.goto(url)
        page.wait_for_timeout(2000)

        assert refused, "the entry module was refused"
        assert len(loads) == 1, "no retry without a persistent attempt counter"
        assert page.evaluate(
            """() => window.dispatchEvent(
                new Event("vite:preloadError", {cancelable: true})
            )"""
        ), "the error goes its way when a bounded retry is impossible"
    finally:
        context.close()
