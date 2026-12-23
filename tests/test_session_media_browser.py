# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Complete media identities through the live session protocol and cache replay."""

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from server_utils import free_port, server

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
sync_playwright = sync_api.sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", ROOT / "frontend/build-session")
)


@pytest.mark.parametrize("budget", [4096, 8192])
def test_configured_snapshot_quota_admits_files_and_objects(tmp_path, budget):
    if not (FRONTEND / "index.html").is_file():
        pytest.skip("build the session frontend first")
    source = tmp_path / "source.txt"
    source.write_bytes(b"disk bytes")
    script = tmp_path / "quota.py"
    script.write_text(
        f"""import blitnoi as st
from blitnoi.ext import storage
from blitnoi.ext.typing import DiskUploadedFile
disk = DiskUploadedFile("source", "disk.txt", "text/plain", 10, {str(source)!r}, "digest")
storage.write("memory://quota/object.txt", b"object bytes")
sources = [disk, storage.file("memory://quota/object.txt")]
for index, source in enumerate(sources):
    try:
        st.download_button(f"Download {{index}}", source, on_click="ignore")
        st.text(f"ADMITTED {{index}}")
    except OSError as error:
        st.text(f"DENIED {{index}}: {{error}}")
st.text("READY")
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
        "--blitnoi.protocol.mediaSnapshotMaxBytes",
        str(budget),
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
        expect(page.get_by_text("READY", exact=True)).to_be_visible(timeout=15000)
        admitted = budget // 4096
        for index, expected in enumerate([b"disk bytes", b"object bytes"]):
            if index < admitted:
                expect(
                    page.get_by_text(f"ADMITTED {index}", exact=True)
                ).to_be_visible()
                with page.expect_download() as pending:
                    page.get_by_role(
                        "button", name=f"Download {index}", exact=True
                    ).click()
                destination = tmp_path / f"download-{index}"
                pending.value.save_as(destination)
                assert destination.read_bytes() == expected
            else:
                expect(
                    page.get_by_text(
                        f"DENIED {index}: media_snapshot_budget_exhausted", exact=True
                    )
                ).to_be_visible()
        # Both stores share the process quota, across independent sessions too.
        other = browser.new_page()
        other.goto(f"http://127.0.0.1:{port}/")
        expect(other.get_by_text("READY", exact=True)).to_be_visible(timeout=15000)
        for index in range(2):
            expect(
                other.get_by_text(
                    f"DENIED {index}: media_snapshot_budget_exhausted", exact=True
                )
            ).to_be_visible()
        browser.close()


def test_scoped_media_requires_the_signed_in_viewer(tmp_path):
    if not (FRONTEND / "index.html").is_file():
        pytest.skip("build the session frontend first")
    from test_auth_browser import FLAGS, PASSWORD

    script = tmp_path / "private_media.py"
    script.write_text(
        'import blitnoi as st\nfrom PIL import Image\nst.image(Image.new("RGB", (8, 8), "red"))\n',
        encoding="utf-8",
    )
    env = {**os.environ, "STREAMLIT_SERVER_COOKIE_SECRET": "m" * 40}
    created = subprocess.run(
        [
            sys.executable,
            "-m",
            "blitnoi",
            "auth",
            "--script",
            str(script),
            "user",
            "add",
            "alice",
            *FLAGS[:2],
            *FLAGS[6:],
        ],
        input=f"{PASSWORD}\n{PASSWORD}\n",
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    assert created.returncode == 0, created.stderr
    port = free_port()
    args = [
        "run",
        str(script),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        *FLAGS,
    ]
    command = [
        sys.executable,
        "-c",
        f"from pathlib import Path; from blitnoi import cli; cli._SESSION_FRONTEND_DIR=Path({str(FRONTEND)!r}); cli.main({args!r})",
    ]
    with server(command, port, env=env), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_label("Username").fill("alice")
        page.get_by_label("Password").fill(PASSWORD)
        page.get_by_role("button", name="Sign in", exact=True).click()
        picture = page.get_by_test_id("stImage").locator("img")
        expect(picture).to_be_visible(timeout=15000)
        url = picture.get_attribute("src")
        response = context.request.get(url)
        assert response.status == 200
        conditional = {"If-None-Match": response.headers["etag"]}
        assert context.request.get(url, headers=conditional).status == 304
        outsider = browser.new_context()
        for method in ("GET", "HEAD"):
            denied = outsider.request.fetch(
                url, method=method, headers=conditional, max_redirects=0
            )
            assert denied.status == 404
            assert denied.headers["cache-control"] == "no-store"
        context.clear_cookies()
        assert (
            context.request.get(url, headers=conditional, max_redirects=0).status == 404
        )
        browser.close()


def test_media_hashes_cover_serving_metadata_and_cached_sessions(tmp_path):
    if not (FRONTEND / "index.html").is_file():
        pytest.skip("build the session frontend first")
    calls = tmp_path / "calls"
    script = tmp_path / "media.py"
    script.write_text(
        f"""import blitnoi as st
from PIL import Image
from pathlib import Path
from blitnoi.ext import storage
from blitnoi.ext.typing import DiskUploadedFile
@st.cache_data(show_spinner=False)
def picture():
    with open({str(calls)!r}, "a") as count:
        count.write("x")
    st.image(Image.new("RGB", (8, 8), "red"), caption="Cached image")
picture()
st.download_button("Report", b"same bytes", file_name="report.txt", mime="text/plain", on_click="ignore")
st.download_button("Other name", b"same bytes", file_name="other.txt", mime="text/plain", on_click="ignore")
st.download_button("Other type", b"same bytes", file_name="report.txt", mime="application/octet-stream", on_click="ignore")
st.download_button("Deferred", lambda: b"same bytes", file_name="report.txt", mime="text/plain", on_click="ignore")
path = Path({str(tmp_path / "source.txt")!r})
path.write_bytes(b"same bytes")
disk = DiskUploadedFile("source", "report.txt", "text/plain", 10, str(path), "source-digest")
storage.write("memory://captured/source.txt", b"same bytes")
stored = storage.file("memory://captured/source.txt")
st.download_button("Disk", disk, file_name="report.txt", mime="text/plain", on_click="ignore")
st.download_button("Object", stored, file_name="report.txt", mime="text/plain", on_click="ignore")
path.write_bytes(b"new bytes")
storage.write("memory://captured/source.txt", b"new bytes")
st.download_button("Changed disk", disk, file_name="report.txt", mime="text/plain", on_click="ignore")
st.download_button("Changed object", stored, file_name="report.txt", mime="text/plain", on_click="ignore")
st.download_button("Deferred object", lambda: stored, file_name="report.txt", mime="text/plain", on_click="ignore")
path.unlink()
st.text("READY")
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
        f"from pathlib import Path; from blitnoi import cli; cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); cli.main({args!r})",
    ]

    def media_id(url):
        value = Path(urlsplit(url).path).stem
        assert len(value) == 64
        assert all(c in "0123456789abcdef" for c in value)
        return value

    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        pages = [browser.new_context().new_page() for _ in range(2)]
        images = []
        image_urls = []
        for page in pages:
            page.goto(f"http://127.0.0.1:{port}/")
            expect(page.get_by_text("READY", exact=True)).to_be_visible(timeout=15000)
            picture = page.get_by_test_id("stImage").locator("img")
            expect(picture).to_be_visible()
            page.wait_for_function(
                "() => { const img = document.querySelector('[data-testid=stImage] img'); return img?.complete && img.naturalWidth > 0 }"
            )
            url = picture.get_attribute("src")
            images.append(media_id(url))
            image_urls.append(url)
        assert images[0] == images[1]
        assert image_urls[0] != image_urls[1], "anonymous sessions have separate grants"
        response = pages[0].request.get(image_urls[0])
        assert response.headers["cache-control"] == "private, no-cache"
        etag = response.headers["etag"]
        conditional = pages[0].request.get(
            image_urls[0], headers={"If-None-Match": etag}
        )
        assert conditional.status == 304
        head = pages[0].request.head(image_urls[0])
        assert head.status == 200
        assert head.body() == b""
        assert int(head.headers["content-length"]) == len(response.body())
        part = pages[0].request.get(image_urls[0], headers={"Range": "bytes=0-3"})
        assert part.status == 206
        assert part.body() == response.body()[:4]
        parsed = urlsplit(image_urls[0])
        for denied_url in (
            parsed._replace(query="").geturl(),
            parsed._replace(query="s=another-session&g=invalid").geturl(),
            parsed._replace(
                path="/media/" + parsed.path.rsplit("/", 1)[1], query=""
            ).geturl(),
        ):
            denied = pages[0].request.get(
                denied_url, headers={"If-None-Match": etag, "Range": "bytes=0-3"}
            )
            assert denied.status == 404
            assert denied.headers["cache-control"] == "no-store"
        assert calls.read_text(encoding="utf-8") == "x", (
            "second session replayed the cached media"
        )

        page = pages[1]
        downloads = {}
        for label, filename in (
            ("Report", "report.txt"),
            ("Other name", "other.txt"),
            ("Other type", "report.txt"),
            ("Deferred", "report.txt"),
            ("Disk", "report.txt"),
            ("Object", "report.txt"),
            ("Changed disk", "report.txt"),
            ("Changed object", "report.txt"),
            ("Deferred object", "report.txt"),
        ):
            with page.expect_download() as pending:
                page.get_by_role("button", name=label, exact=True).click()
            download = pending.value
            assert download.suggested_filename == filename
            saved = tmp_path / label
            download.save_as(saved)
            expected = (
                b"new bytes"
                if label in {"Changed disk", "Changed object", "Deferred object"}
                else b"same bytes"
            )
            assert saved.read_bytes() == expected
            downloads[label] = media_id(download.url)
        assert (
            len({downloads[label] for label in ("Report", "Other name", "Other type")})
            == 3
        )
        assert downloads["Deferred"] == downloads["Report"]
        assert downloads["Disk"] == downloads["Object"] == downloads["Report"]
        assert (
            downloads["Changed disk"]
            == downloads["Changed object"]
            == downloads["Deferred object"]
        )
        assert downloads["Changed disk"] != downloads["Disk"]
        browser.close()


@pytest.mark.parametrize("cache_type", ["data", "resource"])
def test_cached_source_snapshots_survive_cleanup_and_replay(tmp_path, cache_type):
    if not (FRONTEND / "index.html").is_file():
        pytest.skip("build the session frontend first")
    calls = tmp_path / "calls"
    spool = tmp_path / "spool"
    spool.mkdir()
    source = tmp_path / "source.wav"
    script = tmp_path / "cached_media.py"
    persist = ', persist="disk"' if cache_type == "data" else ""
    script.write_text(
        f"""import blitnoi as st
from pathlib import Path
from blitnoi.ext import storage
from blitnoi.ext.typing import DiskUploadedFile

@st.cache_{cache_type}(show_spinner=False{persist})
def captured():
    with open({str(calls)!r}, "a") as counter:
        counter.write("x")
    path = Path({str(source)!r})
    path.write_bytes(b"captured disk audio")
    disk = DiskUploadedFile("source", "source.wav", "audio/wav", 19, str(path), "digest")
    storage.write("memory://cached-media/video.mp4", b"captured object video")
    st.audio(disk)
    st.video(storage.file("memory://cached-media/video.mp4"))
    path.unlink()
    storage.delete("memory://cached-media/video.mp4")

@st.cache_{cache_type}(show_spinner=False{persist})
def outer():
    captured()

if st.button("Clear caches"):
    st.cache_data.clear()
    st.cache_resource.clear()
hidden = st.checkbox("Hide media")
if not hidden:
    # Populate the inner cache before the outer captures its replay.
    captured()
    outer()
st.text("READY")
""",
        encoding="utf-8",
    )

    def _spools(root):
        # One folder per server process, locked while it lives; a file per
        # captured source.
        return [
            path
            for path in root.glob("blitnoi-media*/*/*")
            if path.name != ".lock" and path.is_file()
        ]

    def wait_spools(expected):
        deadline = time.monotonic() + 5
        while len(_spools(spool)) != expected and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(_spools(spool)) == expected

    # Disk caches also survive a fresh server process with no remaining sources.
    for _ in range(2 if cache_type == "data" else 1):
        port = free_port()
        args = [
            "run",
            str(script),
            "--server.port",
            str(port),
            "--server.headless",
            "true",
            "--blitnoi.cache.persistDir",
            str(tmp_path / "cache"),
        ]
        command = [
            sys.executable,
            "-c",
            f"from pathlib import Path; from blitnoi import cli; cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); cli.main({args!r})",
        ]
        with (
            server(command, port, env={**os.environ, "TMPDIR": str(spool)}),
            sync_playwright() as playwright,
        ):
            browser = playwright.chromium.launch()
            for viewer in range(2):
                context = browser.new_context()
                page = context.new_page()
                page.goto(f"http://127.0.0.1:{port}/")
                expect(page.get_by_text("READY", exact=True)).to_be_visible(
                    timeout=15000
                )
                expect(page.locator("audio")).to_have_count(2)
                expect(page.locator("video")).to_have_count(2)
                for kind, content in (
                    ("audio", b"captured disk audio"),
                    ("video", b"captured object video"),
                ):
                    urls = page.locator(kind).evaluate_all(
                        "els => els.map(el => el.src || el.querySelector('source').src)"
                    )
                    assert urls[0] == urls[1]
                    response = page.request.get(urls[0])
                    assert response.status == 200
                    assert response.body() == content
                assert calls.read_text(encoding="utf-8") == "x"
                assert not source.exists()
                page.get_by_role("checkbox", name="Hide media", exact=True).press(
                    "Space"
                )
                expect(page.locator("audio")).to_have_count(0)
                expect(page.locator("video")).to_have_count(0)
                # Resource entries own both spool leases across page cleanup;
                # data entries own serialized bytes and no longer need spools.
                wait_spools(2 if cache_type == "resource" else 0)
                if viewer == 1 and cache_type == "resource":
                    page.get_by_role("button", name="Clear caches", exact=True).click()
                    wait_spools(0)
                context.close()
            browser.close()


def test_restored_pages_show_their_media_before_the_runtime_rebuilds(tmp_path):
    """A durable checkpoint carries the page's media bodies: after a restart in
    a fresh process, the restored page shows its image under the URLs it holds
    while `on_resume` still blocks the rebuild, and a source that disappeared
    in between is not needed for that. A body above the configured budget is
    left out and comes back with the rebuild run."""
    if not (FRONTEND / "index.html").is_file():
        pytest.skip("build the session frontend first")
    release, rebuilding = tmp_path / "release", tmp_path / "rebuilding"
    source = tmp_path / "source.png"
    script = tmp_path / "durable_media.py"
    script.write_text(
        f"""import io
import blitnoi as st
from PIL import Image
from pathlib import Path
import time
st.session_state.setdefault("resumes", 0)
@st.ext.sessions.on_resume
def recover():
    st.session_state.resumes += 1
    Path({str(rebuilding)!r}).touch()
    while not Path({str(release)!r}).exists():
        time.sleep(0.01)
def png(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
source = Path({str(source)!r})
if not source.exists():
    source.write_bytes(png(Image.new("RGB", (120, 60), (255, 75, 75))))
st.image(str(source), caption="small", output_format="PNG")
# Noise does not compress: well above the 64 KiB checkpoint media budget.
import random
large = png(Image.frombytes("RGB", (200, 200), random.Random(1).randbytes(120000)))
st.image(large, caption="large", output_format="PNG")
st.text(f"LARGE={{len(large)}}")
st.text(f"RESUMES={{st.session_state.resumes}}")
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
        "--blitnoi.protocol.checkpointMediaMaxBytes",
        "65536",
        "--blitnoi.sessions.backend",
        "store",
        "--blitnoi.sessions.evictAfter",
        "0.1",
        "--blitnoi.sessions.disconnectedTtl",
        "120",
        "--blitnoi.sessions.namespace",
        "media-recovery",
    ]
    command = [
        sys.executable,
        "-c",
        f"from pathlib import Path; from blitnoi import cli; cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); cli.main({args!r})",
    ]
    store = tmp_path / "store"
    store.mkdir()
    spool = tmp_path / "spool"
    spool.mkdir()
    env = {
        **os.environ,
        "TMPDIR": str(spool),
        "STREAMLIT_BLITNOI_SESSIONS_STORE_URL": store.as_uri(),
        "STREAMLIT_BLITNOI_SESSIONS_SIGNING_KEY": "k" * 40,
    }

    def loaded(page):
        return page.evaluate(
            """() => [...document.querySelectorAll("img[src*='/media/']")]
              .map(i => [i.src, i.complete && i.naturalWidth > 0])"""
        )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        with server(command, port, env=env):
            page.goto(f"http://127.0.0.1:{port}/")
            expect(page.get_by_text("RESUMES=0", exact=True)).to_be_visible(
                timeout=15000
            )
            page.wait_for_function(
                """() => { const i = [...document.querySelectorAll("img[src*='/media/']")];
                   return i.length === 2 && i.every(e => e.complete && e.naturalWidth > 0); }""",
                timeout=15000,
            )
            before = dict(loaded(page))
            assert len(before) == 2
            large_size = int(
                page.get_by_text(re.compile(r"^LARGE=\d+$")).inner_text().split("=")[1]
            )
            assert large_size > 65536, "the large image exceeds the checkpoint budget"
            page.goto("about:blank")
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                heads = list(store.rglob("session-v1-head/*"))
                if heads and any(b'"owner":""' in h.read_bytes() for h in heads):
                    break
                time.sleep(0.05)
            else:
                pytest.fail("checkpoint head was not published and released")
        # The captured source is gone with the process: only the checkpoint has it.
        source.unlink()
        assert _spools_in(spool) == [], "a dead process's spool is swept"
        with server(command, port, env=env):
            try:
                page.goto(f"http://127.0.0.1:{port}/")
                deadline = time.monotonic() + 15
                while not rebuilding.exists() and time.monotonic() < deadline:
                    page.wait_for_timeout(50)
                assert rebuilding.exists()
                # Rendered from the snapshot, before any run: the small image is
                # served from the checkpoint under its previous-epoch URL.
                page.wait_for_function(
                    """() => { const i = [...document.querySelectorAll("img[src*='/media/']")];
                       return i.length === 2 && i.every(e => e.complete); }""",
                    timeout=15000,
                )
                during = loaded(page)
                assert [src for src, _ in during] == list(before)
                states = dict(during)
                small = min(states, key=lambda s: 0 if states[s] else 1)
                assert states[small], f"restored image did not load: {during}"
                assert sum(states.values()) == 1, (
                    f"the oversized body is not in the checkpoint: {during}"
                )
                expect(page.get_by_text("RESUMES=0", exact=True)).to_be_visible()
                response = context.request.get(small)
                assert response.status == 200
                assert response.headers["cache-control"] == "private, no-cache"
            finally:
                release.touch()
            expect(page.get_by_text("RESUMES=1", exact=True)).to_be_visible(
                timeout=15000
            )
            # The rebuild run registers both images under the new epoch.
            page.wait_for_function(
                """() => { const i = [...document.querySelectorAll("img[src*='/media/']")];
                   return i.length === 2 && i.every(e => e.complete && e.naturalWidth > 0); }""",
                timeout=15000,
            )
            after = dict(loaded(page))
            assert all(after.values())
            assert set(after) != set(before)
            # The previous epoch's URL still answers for the retained grant.
            assert context.request.get(small).status == 200
        browser.close()


def _spools_in(root):
    return [
        path
        for path in root.glob("blitnoi-media*/*/*")
        if path.name != ".lock" and path.is_file()
    ]
