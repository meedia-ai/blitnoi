# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An in-app snapshot in a browser: the viewer picks a value, downloads the
page, and gets it as they saw it, a lazy dataframe with all its rows
(docs/specs/speci_issue_611.md, AC-8 and AC-13)."""

import io
import os
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
pa = pytest.importorskip("pyarrow")

from blitnoi.proto import Session_pb2  # noqa: E402
from blitnoi.proto.Element_pb2 import Element  # noqa: E402

SCRIPT = """\
import pandas as pd
import blitnoi as bn

region = bn.selectbox("Region", ["EU", "US"])
bn.write(f"Region: {region}")
bn.dataframe(pd.DataFrame({"n": range(2000)}), lazy=True)
bn.download_button(
    "Download", data=bn.ext.export.snapshot, file_name="page.zip",
    mime="application/zip", on_click="ignore",
)
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_a_viewer_downloads_the_page_they_see(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(SCRIPT, encoding="utf-8")
    port = free_port()
    server = subprocess.Popen(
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
        env={**os.environ, "STREAMLIT_BLITNOI_EXPORT_IN_APP_SNAPSHOTS": "true"},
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
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no browser: {error}")
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{port}/")
            page.get_by_text("Region: EU").wait_for()
            page.locator('[data-testid="stSelectbox"]').click()
            page.get_by_role("option", name="US").click()
            page.get_by_text("Region: US").wait_for()
            with page.expect_download() as download:
                page.get_by_role("button", name="Download").click()
            saved = tmp_path / "page.zip"
            download.value.save_as(saved)
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)

    # The page as a Snapshot, whose elements an export keeps inline.
    with zipfile.ZipFile(saved) as archive:
        snapshot = Session_pb2.Snapshot.FromString(archive.read("data/protos.pb"))
    elements = [
        Element.FromString(node.content.data)
        for node in snapshot.nodes
        if node.content.kind == Session_pb2.Content.ELEMENT
    ]
    assert "Region: US" in [e.markdown.body for e in elements if e.HasField("markdown")]
    [dataframe] = [e.dataframe for e in elements if e.HasField("dataframe")]
    assert not dataframe.HasField("lazy_data")
    table = pa.ipc.open_stream(io.BytesIO(dataframe.arrow_data.data)).read_all()
    assert table.num_rows == 2000
