# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Exports to a store (docs/specs/speci_issue_10827.md, FR-14)."""

import io
import zipfile

import pytest
from test_export import SCRIPT, blitnoi_export

import blitnoi as bn
from blitnoi.errors import StreamlitAPIException
from blitnoi.ext import storage
from blitnoi.ext.storage import StorageConnection
from blitnoi.testing.v1 import AppTest


@pytest.fixture
def script(tmp_path):
    path = tmp_path / "report.py"
    path.write_text(SCRIPT, encoding="utf-8")
    return path


@pytest.fixture
def at(script):
    return AppTest.from_file(str(script)).run()


def test_a_zip_is_one_object(at):
    url = at.export("memory://exports-zip/kpi/r.zip")

    assert url == "memory://exports-zip/kpi/r.zip"
    assert storage.stat(url).content_type == "application/zip"
    archive = zipfile.ZipFile(io.BytesIO(storage.read(url)))
    assert "index.html" in archive.namelist()


def test_a_page_is_one_object(at):
    url = at.export("memory://exports-html/r.html")

    assert storage.stat(url).content_type.startswith("text/html")
    assert b"</html>" in storage.read(url)


def test_a_site_replaces_the_objects_under_its_prefix(at):
    storage.write("memory://exports-site/site/stale.txt", b"old")
    storage.write("memory://exports-site/other.txt", b"kept")

    url = at.export("memory://exports-site/site/")

    assert url == "memory://exports-site/site/"
    paths = {o.path for o in storage.list("memory://exports-site/site")}
    assert {"site/index.html", "site/data/protos.pb"} <= paths
    assert "site/stale.txt" not in paths
    assert storage.read("memory://exports-site/other.txt") == b"kept"
    index = storage.stat("memory://exports-site/site/index.html")
    assert index.content_type == "text/html"


def test_locations_take_sites(at):
    conn = bn.connection(
        "exports-conn", type=StorageConnection, url="memory://exports-conn/reports"
    )

    url = at.export(conn.location("weekly"))

    assert url.rstrip("/") == "memory://exports-conn/reports/weekly"
    assert conn.exists("weekly/index.html")


@pytest.mark.parametrize(
    ("output", "fmt", "message"),
    [
        ("memory://exports-bad", None, "under a prefix"),
        ("memory://exports-bad/", "site", "under a prefix"),
        ("memory://exports-bad/reports/", "zip", "one object"),
    ],
)
def test_outputs_that_would_replace_too_much(at, output, fmt, message):
    with pytest.raises(StreamlitAPIException, match=message) as info:
        at.export(output, format=fmt)

    assert info.value.error_id == "export-invalid-output"


def test_the_command_writes_to_a_store_once(script, tmp_path):
    url = f"{tmp_path.as_uri()}/out/r.zip"

    result = blitnoi_export(script, "-o", url, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert f"to {url} (" in result.stdout
    assert zipfile.is_zipfile(tmp_path / "out" / "r.zip")
    again = blitnoi_export(script, "-o", url, cwd=tmp_path)
    assert again.returncode == 2
    assert f"{url} already exists: pass --force to replace it." in again.stderr
    assert blitnoi_export(script, "-o", url, "--force", cwd=tmp_path).returncode == 0


def test_the_command_refuses_a_bucket_root(script, tmp_path):
    result = blitnoi_export(script, "-o", "memory://exports-root", cwd=tmp_path)

    assert result.returncode == 2
    assert "under a prefix" in result.stderr
