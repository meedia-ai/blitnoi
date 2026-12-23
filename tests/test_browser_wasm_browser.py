# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An app packed for the browser (docs/specs/wasm_spike.md), served by a
static server and opened in Chromium: it renders from Pyodide with no app
server, its widgets and session state work, and its media files, downloads
and uploads go through the Service Worker. Needs the browser wheel
(scripts/build-wasm-wheel.sh) and, the first time, Pyodide from its CDN."""

import http.server
import json
import os
import re
import threading
from functools import partial
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
from blitnoi import _blitnoi, _pack, cli  # noqa: E402

FRONTEND = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", cli._SESSION_FRONTEND_DIR)
)


@pytest.fixture(scope="module")
def frontend():
    if not (FRONTEND / "index.html").is_file():
        pytest.skip("no frontend bundle in this checkout")
    if _pack.packaged_wheel() is None:
        pytest.skip("no browser wheel in this checkout")
    return FRONTEND


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


SCRIPT = """\
import io
import blitnoi as st
from PIL import Image
from pathlib import Path
from blitnoi.ext.typing import DiskUploadedFile

def capture_audio(label):
    path = Path(label + ".wav")
    path.write_bytes(b"cached audio bytes")
    st.audio(DiskUploadedFile(label, path.name, "audio/wav", 18, str(path), label))
    path.unlink()
    with open("audio-calls", "a") as calls:
        calls.write("x")

cached_data_audio = st.cache_data(show_spinner=False)(capture_audio)
cached_resource_audio = st.cache_resource(show_spinner=False)(capture_audio)

st.title("Hello browser")
st.caption("Media policy: " + st.get_option("blitnoi.protocol.cachePolicy"))
name = st.text_input("Your name", "world")
st.write(f"Hello, {name}!")
if "count" not in st.session_state:
    st.session_state.count = 0
def add():
    st.session_state.count += 10
st.button("+10", on_click=add)
st.metric("Count", st.session_state.count)
st.session_state.runs = st.session_state.get("runs", 0) + 1
st.caption(f"Run {st.session_state.runs}")
cached_data_audio("data")
cached_resource_audio("resource")
st.caption("Audio calls: " + Path("audio-calls").read_text())
image = Image.new("RGB", (120, 60), (255, 75, 75))
buffer = io.BytesIO()
image.save(buffer, format="PNG")
st.image(buffer.getvalue(), width=120)
st.download_button("Download the image", buffer.getvalue(), file_name="red.png", mime="image/png")
st.download_button("Immediate report", b"a,b\\n1,2\\n", file_name="report.csv", mime="text/csv")
st.download_button("Renamed report", b"a,b\\n1,2\\n", file_name="other.csv", mime="text/csv")
st.download_button("Binary report", b"a,b\\n1,2\\n", file_name="report.csv", mime="application/octet-stream")
path = Path("captured-report.csv")
path.write_bytes(b"a,b\\n1,2\\n")
source = DiskUploadedFile("captured", "report.csv", "text/csv", 8, str(path), "source")
st.download_button("Disk report", source, file_name="report.csv", mime="text/csv")
path.unlink()
st.download_button("Download a report", lambda: b"a,b\\n1,2\\n", file_name="report.csv", mime="text/csv")
uploaded = st.file_uploader("A file")
if uploaded is not None:
    st.write(f"Uploaded {uploaded.name}: {len(uploaded.getvalue())} bytes")
if st.button("Large page"):
    st.text("chunk." * 100000)
if st.toggle("Lazy table"):
    import pyarrow as pa
    from blitnoi import _lazy_dataframe as lazy
    lazy.DEFAULT_PAGE_SIZE = 2
    st.dataframe(pa.table({"label": [f"row-{i:04d}" for i in range(3000)]}), lazy=True, height=300)
"""


@pytest.fixture(scope="module")
def site(tmp_path_factory, frontend):
    folder = tmp_path_factory.mktemp("wasm")
    script = folder / "app.py"
    script.write_text(SCRIPT, encoding="utf-8")
    output = folder / "site"
    try:
        _pack.pack(
            script,
            output,
            frontend_dir=frontend,
            options=_pack.Options(wheels=[], vendor_pyodide=True),
        )
    except OSError as error:
        pytest.skip(f"Pyodide could not be fetched: {error}")
    return output


@pytest.fixture(scope="module")
def url(site):
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(_Quiet, directory=str(site))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


def metric(page):
    return page.locator("[data-testid=stMetricValue]").first.inner_text().strip()


def test_the_app_runs_in_chromium_with_no_server(url, tmp_path):
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no chromium: {error}")
        context = browser.new_context(accept_downloads=True)
        context.add_init_script("""(() => {
          window.originalWebSocket = WebSocket;
          window.localSockets = [];
          let factory;
          Object.defineProperty(window, '__blitnoiCreateSessionSocket', {
            get: () => factory,
            set: value => { factory = async (...args) => {
              const socket = await value(...args);
              window.localSockets.push(socket);
              return socket;
            }; }
          });
        })()""")
        page = context.new_page()
        websocket_requests = []
        page.on("websocket", lambda socket: websocket_requests.append(socket.url))
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        page.goto(url)
        page.get_by_text("Hello, world!").wait_for(timeout=120000)
        # No app server: the page asked nothing but the folder's files.
        assert all(request.startswith(url) for request in requests)
        # Widgets, callbacks and session state.
        page.get_by_role("button", name="+10").click()
        page.wait_for_function(
            "() => document.querySelector('[data-testid=stMetricValue]').textContent.trim() === '10'",
            timeout=30000,
        )
        page.get_by_label("Your name").fill("Pyodide")
        page.keyboard.press("Enter")
        page.get_by_text("Hello, Pyodide!").wait_for(timeout=30000)
        assert metric(page) == "10"
        page.get_by_text("Audio calls: xx", exact=True).wait_for()
        audio_urls = page.locator("audio").evaluate_all(
            "els => els.map(el => el.src || el.querySelector('source').src)"
        )
        assert len(audio_urls) == 2
        for media_url in audio_urls:
            data = page.evaluate(
                "async url => Array.from(new Uint8Array(await (await fetch(url)).arrayBuffer()))",
                media_url,
            )
            assert bytes(data) == b"cached audio bytes"
        assert page.evaluate("WebSocket === window.originalWebSocket")
        before = int(page.get_by_text(re.compile(r"^Run \d+$")).inner_text().split()[1])
        page.evaluate("window.localSockets.at(-1).close(1012, 'test reconnect')")
        page.wait_for_function(
            "window.localSockets.length === 2 && window.localSockets[1].readyState === 1"
        )
        page.get_by_role("button", name="+10").click()
        page.wait_for_function(
            "document.querySelector('[data-testid=stMetricValue]').textContent.trim() === '20'"
        )
        page.get_by_text(f"Run {before + 1}", exact=True).wait_for()
        assert not websocket_requests
        # The image, through the Service Worker.
        page.wait_for_function(
            "() => { const i = document.querySelector(\"img[src*='/media/']\"); "
            "return i && i.complete && i.naturalWidth === 120; }",
            timeout=30000,
        )
        # A download, and a deferred one.
        with page.expect_download(timeout=30000) as download:
            page.get_by_role("button", name="Download the image").click()
        assert download.value.suggested_filename == "red.png"
        with (
            page.expect_download(timeout=30000) as download,
            page.expect_response(lambda response: "/media/" in response.url) as fetched,
        ):
            page.get_by_role("button", name="Download a report").click()
        assert download.value.suggested_filename == "report.csv"
        # The shim fetches through the Service Worker, then downloads a blob URL.
        # Identity belongs to the original media request, not that temporary blob.
        deferred_url = fetched.value.url
        urls = []
        for label, filename, mime in (
            ("Immediate report", "report.csv", "text/csv"),
            ("Renamed report", "other.csv", "text/csv"),
            ("Binary report", "report.csv", "application/octet-stream"),
            ("Disk report", "report.csv", "text/csv"),
        ):
            with (
                page.expect_download(timeout=30000) as pending,
                page.expect_response(
                    lambda response: "/media/" in response.url
                ) as fetched,
            ):
                page.get_by_role("button", name=label, exact=True).click()
            received = pending.value
            assert received.suggested_filename == filename
            received.save_as(tmp_path / label)
            assert (tmp_path / label).read_bytes() == b"a,b\n1,2\n"
            media_url = fetched.value.url
            assert fetched.value.headers["content-type"].split(";")[0] == mime
            urls.append(media_url)
            expected = _blitnoi.media_content_id(b"a,b\n1,2\n", mime, filename)
            assert re.search(rf"/media/[a-f0-9]+/{expected}\.", media_url)
        assert len(set(urls[:3])) == 3
        assert urls[3] == urls[0]
        assert deferred_url == urls[0]
        assert Path(download.value.path()).read_bytes() == b"a,b\n1,2\n"
        # An upload.
        page.set_input_files(
            "input[type=file]",
            {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"hello upload"},
        )
        page.get_by_text("Uploaded notes.txt: 12 bytes").wait_for(timeout=30000)
        page.get_by_role("button", name="Large page", exact=True).click()
        page.wait_for_function(
            """() => [...document.querySelectorAll('[data-testid=stText]')]
            .some(node => node.textContent.length === 600000)""",
            timeout=30000,
        )
        browser.close()


def test_lazy_dataframe_chunks_come_from_the_local_runtime(url):
    """Rows beyond the first page, and a sort, are served by the runtime in
    the worker through the backend-operation channel, with no server."""
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no chromium: {error}")
        context = browser.new_context()
        page = context.new_page()
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        page.get_by_text("Hello, world!").wait_for(timeout=120000)
        page.get_by_text("Lazy table", exact=True).click()
        grid = page.get_by_test_id("stDataFrame")
        grid.wait_for(timeout=30000)
        # Focusing the grid renders its accessibility table of visible cells.
        # The first page holds two rows; the rows below come from chunks the
        # runtime served without any HTTP request.
        rows = grid.locator("table")
        grid.click(position={"x": 100, "y": 60})
        expect(rows).to_contain_text("row-0005", timeout=30000)
        # Clicking the header sorts, descending on the second click, without
        # rerunning the script: the sorted rows come from the runtime.
        runs = page.get_by_text(re.compile(r"^Run \d+$")).inner_text()
        grid.click(position={"x": 100, "y": 18})
        grid.click(position={"x": 100, "y": 60})
        expect(rows).to_contain_text("↑", timeout=30000)
        grid.click(position={"x": 100, "y": 18})
        grid.click(position={"x": 100, "y": 60})
        expect(rows).to_contain_text("row-299", timeout=30000)
        assert page.get_by_text(re.compile(r"^Run \d+$")).inner_text() == runs
        assert all(request.startswith(url) for request in requests)
        assert not any("/_blitnoi/blob/" in request for request in requests)
        assert errors == []
        browser.close()


def _configured_server(site, **settings):
    config = json.loads((site / "blitnoi-app.json").read_text(encoding="utf-8"))
    config.update(settings)

    class Configured(_Quiet):
        def do_GET(self):
            if self.path == "/blitnoi-app.json":
                body = json.dumps(config).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                super().do_GET()

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(Configured, directory=str(site))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    return server, url


def test_local_media_budget_keeps_accepted_bodies_readable(site):
    server, url = _configured_server(site, local_media_max_bytes=8192)
    try:
        with sync_api.sync_playwright() as playwright:
            browser = _chromium(playwright)
            page = browser.new_page()
            page.goto(url)
            page.get_by_test_id("stException").filter(
                has_text="local_media_budget_exhausted"
            ).wait_for(timeout=120000)
            page.wait_for_function(
                """() => {const i = document.querySelector("img[src*='/media/']");
                return i && i.complete && i.naturalWidth === 120;}""",
                timeout=30000,
            )
            media = page.locator("img[src*='/media/']").first.get_attribute("src")
            for count in (10, 20):
                page.get_by_role("button", name="+10", exact=True).click()
                page.wait_for_function(
                    "n => document.querySelector('[data-testid=stMetricValue]').textContent.trim() === String(n)",
                    arg=count,
                )
                page.get_by_test_id("stException").filter(
                    has_text="local_media_budget_exhausted"
                ).wait_for()
                assert (
                    page.evaluate("async url => (await fetch(url)).status", media)
                    == 200
                )
            assert (
                page.locator("img[src*='/media/']").first.get_attribute("src") == media
            )
            page.reload()
            page.get_by_test_id("stException").filter(
                has_text="local_media_budget_exhausted"
            ).wait_for(timeout=120000)
            assert page.evaluate("async url => (await fetch(url)).status", media) == 404
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.parametrize("policy", ["sensitive", "private-fresh", "public"])
def test_local_media_cache_policies(site, policy):
    server, url = _configured_server(
        site, payload_cache_policy=policy, payload_cache_max_age_secs=73
    )
    fetch = """async ({url, method = 'GET', headers = {}}) => {
      const r = await fetch(url, {method, headers});
      return {status: r.status, headers: Object.fromEntries(r.headers),
              body: Array.from(new Uint8Array(await r.arrayBuffer()))};
    }"""
    try:
        with sync_api.sync_playwright() as playwright:
            browser = _chromium(playwright)
            context = browser.new_context()
            first, second = context.new_page(), context.new_page()
            for page in (first, second):
                page.goto(url)
                page.get_by_text(f"Media policy: {policy}", exact=True).wait_for(
                    timeout=120000
                )
                page.wait_for_function(
                    """() => {const i = document.querySelector("img[src*='/media/']");
                    return i && i.complete && i.naturalWidth === 120;}""",
                    timeout=30000,
                )
            media = first.locator("img[src*='/media/']").first.get_attribute("src")
            assert ("/media/public-" in media) is (policy == "public")
            cache = (
                "no-store"
                if policy == "sensitive"
                else (
                    f"{'public' if policy == 'public' else 'private'}, max-age=73, immutable"
                )
            )
            own = first.evaluate(fetch, {"url": media})
            assert own["status"] == 200
            assert own["headers"]["cache-control"] == cache
            for method, headers, status in (
                ("GET", {}, 200),
                ("HEAD", {}, 200),
                ("GET", {"Range": "bytes=0-3"}, 206),
                ("GET", {"If-None-Match": own["headers"]["etag"]}, 304),
            ):
                request = {"url": media, "method": method, "headers": headers}
                response = first.evaluate(fetch, request)
                assert response["status"] == status
                assert response["headers"]["cache-control"] == cache
                other = second.evaluate(fetch, request)
                assert other["status"] == (status if policy == "public" else 404)
                if policy == "public":
                    assert other["body"] == response["body"]
                else:
                    assert other["headers"]["cache-control"] == "no-store"
            assert not first.evaluate(
                "async () => (await caches.keys()).includes('blitnoi-media')"
            )
            first.close()
            # Public publication belongs to its producer's lifetime; private
            # freshness also cannot cross to another browser client.
            gone = second.evaluate(
                fetch,
                {"url": media, "headers": {"If-None-Match": own["headers"]["etag"]}},
            )
            assert gone["status"] == 404
            assert gone["headers"]["cache-control"] == "no-store"
            browser.close()
    finally:
        server.shutdown()


def test_local_media_are_private_to_the_live_tab(site):
    # Exercise a hosted subdirectory as well as two tabs sharing an origin.
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(_Quiet, directory=str(site.parent))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/{site.name}/"
    fetch = """async ({url, method = 'GET', headers = {}}) => {
      const r = await fetch(url, {method, headers});
      return {status: r.status, headers: Object.fromEntries(r.headers),
              body: Array.from(new Uint8Array(await r.arrayBuffer()))};
    }"""
    try:
        with sync_api.sync_playwright() as playwright:
            browser = _chromium(playwright)
            context = browser.new_context()
            first, second = context.new_page(), context.new_page()
            urls = []
            for page in (first, second):
                page.goto(url)
                page.wait_for_function(
                    """() => {const i = document.querySelector("img[src*='/media/']");
                    return i && i.complete && i.naturalWidth === 120;}""",
                    timeout=120000,
                )
                urls.append(
                    page.locator("img[src*='/media/']").first.get_attribute("src")
                )
            assert urls[0] != urls[1]
            assert urls[0].rsplit("/", 1)[1] == urls[1].rsplit("/", 1)[1]
            assert not first.evaluate(
                "async () => (await caches.keys()).includes('blitnoi-media')"
            )
            own = first.evaluate(fetch, {"url": urls[0]})
            assert own["status"] == 200
            assert own["headers"]["cache-control"] == "private, no-cache"
            etag = own["headers"]["etag"]
            for method, headers, status, body in (
                ("HEAD", {"Range": "bytes=0-3"}, 200, []),
                ("GET", {"Range": "bytes=0-3"}, 206, own["body"][:4]),
                ("GET", {"Range": "bytes=-4"}, 206, own["body"][-4:]),
                ("GET", {"Range": "bytes=999999-"}, 416, []),
                ("GET", {"If-None-Match": etag}, 304, []),
                ("GET", {"If-None-Match": "W/" + etag}, 304, []),
                (
                    "GET",
                    {"Range": "bytes=0-3", "If-Range": '"stale"'},
                    200,
                    own["body"],
                ),
            ):
                request = {"url": urls[0], "method": method, "headers": headers}
                got = first.evaluate(fetch, request)
                assert (got["status"], got["body"]) == (status, body)
                denied = second.evaluate(fetch, request)
                assert denied["status"] == 404
                assert denied["headers"]["cache-control"] == "no-store"
            unscoped = url + "media/" + urls[0].rsplit("/", 1)[1]
            # Origin-wide cache entries an older pack left must not bypass
            # the runtime, whether the key is scoped or an unscoped alias.
            await_cache = """async urls => {
              const cache = await caches.open('blitnoi-media');
              for (const url of urls) await cache.put(url, new Response('stale'));
            }"""
            first.evaluate(await_cache, [unscoped, urls[0]])
            assert first.evaluate(fetch, {"url": unscoped})["status"] == 404
            assert (
                first.evaluate(fetch, {"url": urls[0] + "?unknown=1"})["status"] == 404
            )
            assert first.evaluate(fetch, {"url": urls[0]})["body"] == own["body"]
            first.reload()
            first.get_by_text("Hello, world!").wait_for(timeout=120000)
            assert (
                first.evaluate(
                    fetch, {"url": urls[0], "headers": {"If-None-Match": etag}}
                )["status"]
                == 404
            )
            # Reloading one tab does not discard the other's live media.
            assert second.evaluate(fetch, {"url": urls[1]})["body"] == own["body"]
            browser.close()
    finally:
        server.shutdown()


COUNTER = """\
from pathlib import Path
import blitnoi as st

path = Path("data/count.txt")
count = int(path.read_text() or 0)
st.title("A counter kept in the browser")
if st.button("Add one"):
    count += 1
    path.write_text(str(count))
st.write(f"Count: {count}")
"""


@pytest.fixture(scope="module")
def counter_url(tmp_path_factory, frontend):
    app = tmp_path_factory.mktemp("counter") / "app"
    (app / "data").mkdir(parents=True)
    (app / "data" / "count.txt").write_text("0", encoding="utf-8")
    (app / "app.py").write_text(COUNTER, encoding="utf-8")
    output = app.parent / "site"
    try:
        _pack.pack(
            app / "app.py",
            output,
            frontend_dir=frontend,
            options=_pack.Options(
                wheels=[],
                app_dir=app,
                persist=["data"],
                vendor_pyodide=True,
            ),
        )
    except OSError as error:
        pytest.skip(f"Pyodide could not be fetched: {error}")
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(_Quiet, directory=str(output))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


def test_a_persisted_folder_survives_a_reload_and_resets(counter_url):
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no chromium: {error}")
        context = browser.new_context()
        page = context.new_page()
        page.on(
            "console",
            lambda message: print("persist browser:", message.type, message.text),
        )
        page.on("pageerror", lambda error: print("persist page error:", error))
        page.goto(counter_url)
        page.get_by_text("Count: 0").wait_for(timeout=120000)
        assert page.locator("#blitnoi-persist").get_attribute("data-state") == "fresh"
        for _ in range(2):
            page.get_by_role("button", name="Add one").click()
            page.wait_for_timeout(1000)
        page.get_by_text("Count: 2").wait_for(timeout=30000)
        page.wait_for_timeout(1000)
        page.reload()
        page.get_by_text("Count: 2").wait_for(timeout=120000)
        assert (
            page.locator("#blitnoi-persist").get_attribute("data-state") == "restored"
        )
        # Another tab of the same browser sees the same data.
        other = context.new_page()
        other.goto(counter_url)
        other.get_by_text("Count: 2").wait_for(timeout=120000)
        other.close()
        # The reset takes two clicks, and puts the packed data back.
        reset = page.get_by_test_id("blitnoi-persist-reset")
        reset.click()
        assert "start over" in reset.inner_text()
        reset.click()
        page.get_by_text("Count: 0").wait_for(timeout=120000)
        browser.close()


PAGES_MAIN = """\
import blitnoi as st

def home():
    st.title("Home page")
    if st.button("Go to second"):
        st.switch_page(second_page)
    if st.button("Go to third"):
        st.switch_page("pages/third.py")

def second():
    st.title("Second page")

second_page = st.Page(second, title="Second", url_path="second")
page = st.navigation([st.Page(home, title="Home", default=True), second_page, st.Page("pages/third.py", title="Third")])
page.run()
"""
PAGES_THIRD = """\
import blitnoi as st
st.title("Third page")
"""

THREADS = """\
import time
import blitnoi as st

@st.fragment(parallel=True)
def side():
    st.write("Parallel fragment ran")

side()

def compute(n):
    return n * 2

task = st.ext.background_task(compute, args=(21,), key="compute")
if task.done:
    st.write(f"Task result: {task.result}")
else:
    st.write(f"Task status: {task.status}")

with st.skeleton():
    time.sleep(0.1)
st.write("Skeleton done")
with st.spinner("Working"):
    time.sleep(0.1)
st.write("Spinner done")
"""


def _served(tmp_path_factory, name, files, script, frontend, **options):
    app = tmp_path_factory.mktemp(name) / "app"
    for path, text in files.items():
        (app / path).parent.mkdir(parents=True, exist_ok=True)
        (app / path).write_text(text, encoding="utf-8")
    output = app.parent / "site"
    try:
        _pack.pack(
            app / script,
            output,
            frontend_dir=frontend,
            options=_pack.Options(
                wheels=[],
                app_dir=app,
                vendor_pyodide=True,
                **options,
            ),
        )
    except OSError as error:
        pytest.skip(f"Pyodide could not be fetched: {error}")
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(_Quiet, directory=str(output))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/"


@pytest.fixture(scope="module")
def pages_url(tmp_path_factory, frontend):
    server, url = _served(
        tmp_path_factory,
        "pages",
        {"app.py": PAGES_MAIN, "pages/third.py": PAGES_THIRD},
        "app.py",
        frontend,
    )
    yield url
    server.shutdown()


@pytest.fixture(scope="module")
def threads_url(tmp_path_factory, frontend):
    server, url = _served(
        tmp_path_factory, "threads", {"app.py": THREADS}, "app.py", frontend
    )
    yield url
    server.shutdown()


def _chromium(playwright):
    try:
        browser = playwright.chromium.launch()
    except Exception as error:  # noqa: BLE001
        pytest.skip(f"no chromium: {error}")
    return browser


def test_a_multipage_app_navigates_in_the_browser(pages_url):
    with sync_api.sync_playwright() as playwright:
        browser = _chromium(playwright)
        page = browser.new_context().new_page()
        page.goto(pages_url)
        page.get_by_text("Home page").wait_for(timeout=120000)
        # The sidebar's navigation.
        page.get_by_test_id("stSidebarNav").get_by_text("Second").click()
        page.get_by_text("Second page").wait_for(timeout=30000)
        assert page.url.rstrip("/").endswith("/second")
        page.get_by_test_id("stSidebarNav").get_by_text("Home").click()
        page.get_by_text("Home page").wait_for(timeout=30000)
        # st.switch_page, to a function page and to a file page.
        page.get_by_role("button", name="Go to second").click()
        page.get_by_text("Second page").wait_for(timeout=30000)
        page.get_by_test_id("stSidebarNav").get_by_text("Home").click()
        page.get_by_text("Home page").wait_for(timeout=30000)
        page.get_by_role("button", name="Go to third").click()
        page.get_by_text("Third page").wait_for(timeout=30000)
        # A page's URL, loaded on its own: the Service Worker answers.
        page.goto(pages_url + "second")
        page.get_by_text("Second page").wait_for(timeout=120000)
        browser.close()


def test_what_needs_threads_runs_in_the_script_turn(threads_url):
    with sync_api.sync_playwright() as playwright:
        browser = _chromium(playwright)
        page = browser.new_context().new_page()
        errors = []
        page.on(
            "console",
            lambda message: (
                errors.append(message.text) if message.type == "error" else None
            ),
        )
        page.goto(threads_url)
        for text in (
            "Parallel fragment ran",
            "Task result: 42",
            "Skeleton done",
            "Spinner done",
        ):
            page.get_by_text(text).wait_for(timeout=120000)
        assert page.locator("[data-testid=stException]").count() == 0
        assert not [error for error in errors if "PythonError" in error], errors
        browser.close()
