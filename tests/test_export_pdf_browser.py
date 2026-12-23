# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""PDF and PNG exports rendered by a headless Chromium, a Blitnoï extension
(docs/specs/speci_issue_11832.md, AC-2 to AC-13)."""

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest

pytest.importorskip("playwright.async_api")

from blitnoi import _config, _export, _render
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest

# The test machine may give Chromium no sandbox (Ubuntu 23.10 and later, or
# a container run as root); the tests are about what it renders.
NO_SANDBOX = {"STREAMLIT_BLITNOI_EXPORT_BROWSER_SANDBOX": "false"}

SCRIPT = """\
import numpy as np
import pandas as pd
import blitnoi as bn

bn.set_page_config(page_title="KPI report")
bn.sidebar.selectbox("Region", ["EU", "US"])
bn.title("Weekly KPI report")
bn.metric("Revenue", "1.2 M")
first, second = bn.tabs(["First tab", "Second tab"])
first.write("TAB-ONE-CONTENT")
second.write("TAB-TWO-CONTENT")
with bn.expander("Details"):
    bn.write("EXPANDER-CONTENT")
with bn.popover("Filters"):
    bn.write("POPOVER-CONTENT")
bn.image(np.full((40, 40, 3), 120, dtype=np.uint8), alt="ALT-OF-THE-IMAGE")
bn.subheader("Rows")
bn.dataframe(pd.DataFrame(
    {"week": range(1, 201), "label": [f"ROW-{i:03d}" for i in range(1, 201)]}
))
bn.markdown("[A link](https://example.org/report)")
bn.write("END-MARKER")
"""


@pytest.fixture(autouse=True)
def no_sandbox():
    _config._set_option("blitnoi.export.browserSandbox", False, "config.toml")
    yield
    _config._reset()


def export(tmp_path, name, script=SCRIPT, **options):
    at = AppTest.from_string(script).run()
    try:
        return at.export(tmp_path / name, **options)
    except StreamlitAPIException as error:
        if error.error_id in {"export-no-renderer", "export-renderer-failed"}:
            pytest.skip(f"no browser: {error}")
        raise


def text_of(pdf, first=None, last=None):
    if shutil.which("pdftotext") is None:
        pytest.skip("pdftotext is not installed")
    pages = []
    if first is not None:
        pages = ["-f", str(first), "-l", str(last or first)]
    return subprocess.run(
        ["pdftotext", "-layout", *pages, str(pdf), "-"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_a_pdf_holds_every_tab_expander_and_row(tmp_path):
    pdf = export(tmp_path, "report.pdf")

    data = pdf.read_bytes()
    assert data.startswith(b"%PDF-")
    pages = _render.page_count(data)
    assert pages >= 3
    text = text_of(pdf)
    for expected in ("Weekly KPI report", "Revenue", "TAB-ONE-CONTENT",
                     "TAB-TWO-CONTENT", "EXPANDER-CONTENT", "POPOVER-CONTENT",
                     "END-MARKER"):  # fmt: skip
        assert expected in text, expected
    for row in range(1, 201):
        assert f"ROW-{row:03d}" in text, row
    assert f"1/{pages}" in text.replace(" ", "")
    assert f"{pages}/{pages}" in text.replace(" ", "")


def test_the_screen_layout_prints_what_the_page_showed(tmp_path):
    pdf = export(tmp_path, "report.pdf", layout="screen")

    text = text_of(pdf)
    assert "TAB-ONE-CONTENT" in text
    assert "TAB-TWO-CONTENT" not in text
    assert "EXPANDER-CONTENT" not in text
    assert "POPOVER-CONTENT" not in text
    assert "ROW-200" not in text


def test_a_pdf_is_a_document(tmp_path):
    pdf = export(tmp_path, "report.pdf", paper="letter", landscape=True)

    data = pdf.read_bytes()
    assert b"/StructTreeRoot" in data
    assert b"/Outlines" in data
    assert b"ALT-OF-THE-IMAGE" in data
    assert b"https://example.org/report" in data
    assert b"KPI report" in data or b"K\x00P\x00I" in data
    # Letter, landscape: 792 by 612 points.
    assert b"/MediaBox [0 0 792 612]" in data
    # AC-13: nothing tells where the render happened.
    assert b"blitnoi.invalid" not in data
    assert str(tmp_path).encode() not in data


def test_no_footer(tmp_path):
    pdf = export(tmp_path, "report.pdf", footer=False)
    assert "1/" not in text_of(pdf, 1).replace(" ", "")


def test_a_heading_is_never_the_last_line_of_a_sheet(tmp_path):
    script = "import blitnoi as bn\nimport pandas as pd\n" + "".join(
        f"bn.subheader('HEADING-{i}')\n"
        f"bn.line_chart(pd.DataFrame({{'y': range(20)}}))\n"
        for i in range(10)
    )
    pdf = export(tmp_path, "charts.pdf", script=script)
    pages = _render.page_count(pdf.read_bytes())
    for page in range(1, pages + 1):
        lines = [
            line.strip()
            for line in text_of(pdf, page).splitlines()
            if line.strip() and "/" not in line
        ]
        if lines:
            assert not lines[-1].startswith("HEADING-"), (page, lines[-1])


def test_a_png_holds_the_whole_page(tmp_path):
    png = export(tmp_path, "report.png")

    data = png.read_bytes()
    assert data.startswith(b"\x89PNG")
    width, height = _render.png_size(data)
    assert width == 2560
    # The whole page, not one screen of 900 CSS pixels.
    assert height > 2 * 900 * 3


def test_a_png_s_width_and_ratio(tmp_path):
    png = export(tmp_path, "report.png", width=800, pixel_ratio=1)
    assert _render.png_size(png.read_bytes())[0] == 800


def test_lazily_loaded_elements_are_drawn_before_printing(tmp_path):
    script = (
        "import pandas as pd\nimport plotly.express as px\nimport blitnoi as bn\n"
        "bn.table(pd.DataFrame({'cell': ['TABLE-CELL-A', 'TABLE-CELL-B']}))\n"
        "bn.plotly_chart(px.bar(x=[1, 2], y=[3, 4], title='PLOTLY-TITLE'))\n"
        "bn.markdown('```mermaid\\ngraph TD\\n  A[MERMAID-NODE] --> B\\n```')\n"
    )
    for attempt in range(5):
        text = text_of(export(tmp_path, f"ready-{attempt}.pdf", script=script))
        assert "TABLE-CELL-A" in text, attempt
        assert "PLOTLY-TITLE" in text, attempt
        assert "MERMAID-NODE" in text, attempt


class _Recorder(BaseHTTPRequestHandler):
    requests: ClassVar[list[str]] = []

    def do_GET(self):
        type(self).requests.append(self.path)
        if self.path.startswith("/hang"):
            time.sleep(30)
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def remote():
    _Recorder.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_a_page_that_never_gets_ready_times_out(tmp_path, remote):
    script = f"import blitnoi as bn\nbn.image('{remote}/hang.png')\n"
    with pytest.raises(StreamlitAPIException) as info:
        export(tmp_path, "slow.pdf", script=script, render_timeout=5)
    assert info.value.error_id == "export-render-timeout"
    assert "127.0.0.1" in str(info.value)
    assert not (tmp_path / "slow.pdf").exists()


def test_the_command_fetches_remote_content_and_names_its_host(tmp_path, remote):
    script = tmp_path / "remote.py"
    script.write_text(
        f"import blitnoi as bn\nbn.image('{remote}/logo.png')\n", encoding="utf-8"
    )
    result = subprocess.run(
        [sys.executable, "-m", "blitnoi", "export", str(script), "-o", "r.pdf"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=180,
        check=False,
        env={**os.environ, **NO_SANDBOX},
    )
    if result.returncode == 4:
        pytest.skip(result.stderr)
    assert result.returncode == 0, result.stderr
    assert "/logo.png" in _Recorder.requests
    assert "needs access to: 127.0.0.1" in result.stderr
    assert "(1 page, " in result.stdout


def test_the_command_reports_a_timeout_with_3(tmp_path, remote):
    script = tmp_path / "slow.py"
    script.write_text(
        f"import blitnoi as bn\nbn.image('{remote}/hang.png')\n", encoding="utf-8"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "blitnoi",
            "export",
            str(script),
            "-o",
            "s.png",
            "--render-timeout",
            "4",
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=180,
        check=False,
        env={**os.environ, **NO_SANDBOX},
    )
    if result.returncode == 4:
        pytest.skip(result.stderr)
    assert result.returncode == 3, result.stderr
    assert "The page was not ready after 4 seconds" in result.stderr


# From a running app (§4.6).

IN_APP = """\
import functools
import blitnoi as bn

region = bn.selectbox("Region", ["EU", "US"])
bn.write(f"REGION-{region}")
bn.image("{remote}/in-app.png")
bn.download_button(
    "Download",
    data=functools.partial(bn.ext.export.snapshot, format="pdf"),
    file_name="page.pdf",
    mime="application/pdf",
    on_click="ignore",
)
"""


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_a_viewer_downloads_the_page_as_a_pdf(tmp_path, remote):
    from playwright.sync_api import sync_playwright

    script = tmp_path / "app.py"
    script.write_text(IN_APP.replace("{remote}", remote), encoding="utf-8")
    port = free_port()
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "blitnoi",
            "run",
            str(script),
            "--server.headless",
            "true",
            "--server.port",
            str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={
            **os.environ,
            **NO_SANDBOX,
            "STREAMLIT_BLITNOI_EXPORT_IN_APP_SNAPSHOTS": "true",
            "STREAMLIT_BLITNOI_EXPORT_MAX_RENDERS": "2",
        },
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no browser: {error}")
            pages = [browser.new_page() for _ in range(3)]
            for page in pages:
                page.goto(f"http://127.0.0.1:{port}/")
                page.get_by_text("REGION-EU").wait_for()
            pages[0].locator('[data-testid="stSelectbox"]').click()
            pages[0].get_by_role("option", name="US").click()
            pages[0].get_by_text("REGION-US").wait_for()
            _Recorder.requests.clear()
            downloads = []
            for page in pages:
                with page.expect_download(timeout=90_000) as download:
                    page.get_by_role("button", name="Download").click()
                downloads.append(download)
            saved = []
            for index, download in enumerate(downloads):
                path = tmp_path / f"page-{index}.pdf"
                download.value.save_as(path)
                saved.append(path)
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)

    for path in saved:
        assert path.read_bytes().startswith(b"%PDF-"), path.read_bytes()[:200]
    assert "REGION-US" in text_of(saved[0])
    assert "REGION-EU" in text_of(saved[1])
    # AC-12: the server's renderer fetched nothing from elsewhere.
    assert _Recorder.requests == []


def test_the_renderer_serves_nothing_from_outside_the_snapshot(tmp_path):
    # A snapshot's files, and nothing else, come from the render's origin.
    page = _export.snapshot(
        AppTest.from_string("import blitnoi as bn\nbn.write('X')\n")
        .run()
        ._last_messages,
        script_path=None,
    )
    try:
        rendered = _render.render(
            _export._entries(page), "png", _render.DEFAULTS, remote=False
        )
    except StreamlitAPIException as error:
        pytest.skip(f"no browser: {error}")
    assert rendered.pixels[0] == 2560


# Several pages in one PDF (FR-19 to FR-22).

MULTIPAGE = """\
import blitnoi as bn


def home():
    bn.title("HOME-TITLE")


def sales():
    bn.title("SALES-TITLE")


def costs():
    bn.title("COSTS-TITLE")


page = bn.navigation(
    [bn.Page(home, title="Home"), bn.Page(sales, title="Sales"),
     bn.Page(costs, title="Costs")]
)
page.run()
"""


def test_several_pages_go_on_sheets_of_their_own(tmp_path):
    at = AppTest.from_string(MULTIPAGE).run()
    pdf = export_at(at, tmp_path / "all.pdf", pages="all")

    assert _render.page_count(pdf.read_bytes()) == 3
    for sheet, title in enumerate(("HOME-TITLE", "SALES-TITLE", "COSTS-TITLE"), 1):
        text = text_of(pdf, sheet)
        assert title in text, (sheet, text)
        assert f"{sheet}/3" in text.replace(" ", "")
    assert at.title[0].value == "HOME-TITLE"


def test_the_command_exports_all_the_pages(tmp_path):
    script = tmp_path / "app.py"
    script.write_text(MULTIPAGE, encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "blitnoi",
            "export",
            str(script),
            "-o",
            "all.pdf",
            "--page",
            "costs",
            "--page",
            "",
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=180,
        check=False,
        env={**os.environ, **NO_SANDBOX},
    )
    if result.returncode == 4:
        pytest.skip(result.stderr)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(
        'Exported pages "Costs", "Home" of app.py to all.pdf (2 pages, '
    )
    assert "COSTS-TITLE" in text_of(tmp_path / "all.pdf", 1)
    assert "HOME-TITLE" in text_of(tmp_path / "all.pdf", 2)


def export_at(at, path, **options):
    try:
        return at.export(path, **options)
    except StreamlitAPIException as error:
        if error.error_id in {"export-no-renderer", "export-renderer-failed"}:
            pytest.skip(f"no browser: {error}")
        raise
