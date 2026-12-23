# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""bn.ext.storage against S3, with a server started for these tests in a
container of its own (tests/s3_server.py, docs/specs/speci_issue_10827.md)."""

import hashlib
import io
import os
import urllib.request
import uuid
import zipfile

import pytest
import s3_server
from s3_server import BUCKET, PASSWORD, USER

import blitnoi as bn
from blitnoi import _config
from blitnoi.ext import storage
from blitnoi.ext.storage import StorageConnection, StorageError
from blitnoi.testing.v1 import AppTest

pytestmark = pytest.mark.skipif(not s3_server.available(), reason=s3_server.SKIP)


@pytest.fixture(scope="module")
def endpoint():
    with s3_server.running() as url:
        yield url


@pytest.fixture
def conn(endpoint):
    return bn.connection(
        f"s3-{uuid.uuid4().hex[:6]}",
        type=StorageConnection,
        url=f"s3://{BUCKET}/tests",
        endpoint=endpoint,
        access_key_id=USER,
        secret_access_key=PASSWORD,
    )


def test_round_trip_list_and_delete(conn):
    conn.write("a/one.txt", "1")
    conn.write("a/two.txt", "22")
    assert conn.read("a/two.txt") == b"22"
    info = conn.stat("a/two.txt")
    assert info.size == 2
    assert info.etag
    assert info.last_modified is not None
    assert [o.path for o in conn.list("a")] == ["a/one.txt", "a/two.txt"]
    conn.delete("a/one.txt")
    assert not conn.exists("a/one.txt")


def test_paginated_lists_keep_nested_paths_sorted_and_relative(conn):
    paths = [f"paged/{index % 7}/{index:04}.txt" for index in range(1_105)]
    for path in reversed(paths):
        conn.write(path, b"x")
    conn.write("paged-outside/untouched.txt", b"x")
    assert [item.path for item in conn.list("paged")] == sorted(paths)


def test_urls_name_the_endpoint_and_no_secret(conn, endpoint):
    stored = conn.file("x.bin")
    assert stored.url == f"s3://{BUCKET}/tests/x.bin?endpoint={endpoint}"
    assert PASSWORD not in repr(conn) + repr(stored) + stored.url


def test_large_objects_go_by_parts_and_come_back_by_ranges(conn):
    data = os.urandom(3 << 20) * 4  # 12 MB: two parts of 8 MB at most
    with conn.open("big.bin", "wb") as f:
        for start in range(0, len(data), 1 << 20):
            f.write(data[start : start + (1 << 20)])
    assert conn.stat("big.bin").size == len(data)
    with conn.open("big.bin") as f:
        f.seek(5_000_000)
        assert f.read(100) == data[5_000_000:5_000_100]
        f.seek(0)
        assert hashlib.sha256(f.read()).digest() == hashlib.sha256(data).digest()


def test_presigned_urls_let_the_bearer_read(conn):
    conn.write("signed.txt", "for your eyes")
    signed = conn.url("signed.txt", expires=60)
    assert "X-Amz-Signature=" in signed
    assert urllib.request.urlopen(signed, timeout=10).read() == b"for your eyes"


def test_credentials_from_the_environment(endpoint, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", USER)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", PASSWORD)
    url = f"s3://{BUCKET}/env/a.txt?endpoint={endpoint}"
    storage.write(url, b"ambient")
    assert storage.read(url) == b"ambient"


def test_wrong_credentials_fail_without_telling_them(endpoint):
    conn = bn.connection(
        "s3-wrong",
        type=StorageConnection,
        url=f"s3://{BUCKET}/tests",
        endpoint=endpoint,
        access_key_id=USER,
        secret_access_key="not-the-password",
    )
    with pytest.raises(StorageError) as info:
        conn.read("anything.txt")
    assert "not-the-password" not in str(info.value)


def test_uploads_go_to_s3(endpoint):
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "from blitnoi.ext.storage import StorageConnection\n"
        f"conn = bn.connection('s3-uploads', type=StorageConnection,"
        f" url='s3://{BUCKET}/uploads', endpoint={endpoint!r},"
        f" access_key_id={USER!r}, secret_access_key={PASSWORD!r})\n"
        "f = bn.file_uploader('F', destination=conn)\n"
        "if f:\n"
        "    bn.text(f.url)\n"
        "    bn.text(f.key)\n"
    ).run()
    data = os.urandom(1024)
    at.file_uploader[0].set_value(("scan.bin", data, "application/octet-stream"))
    at.run()

    url, key = (element.value for element in at.text)
    assert url.startswith(f"s3://{BUCKET}/uploads/")
    assert url.endswith(f"/scan.bin?endpoint={endpoint}")
    assert key.startswith("uploads/")
    conn = bn.connection(
        "s3-uploads-check",
        type=StorageConnection,
        url=f"s3://{BUCKET}",
        endpoint=endpoint,
        access_key_id=USER,
        secret_access_key=PASSWORD,
    )
    assert conn.read(key) == data


def test_exports_go_to_s3(endpoint, tmp_path, monkeypatch):
    from test_export import SCRIPT, blitnoi_export

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", USER)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", PASSWORD)
    script = tmp_path / "report.py"
    script.write_text(SCRIPT, encoding="utf-8")
    url = f"s3://{BUCKET}/exports/r.zip?endpoint={endpoint}"

    result = blitnoi_export(script, "-o", url, cwd=tmp_path)
    again = blitnoi_export(script, "-o", url, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert again.returncode == 2
    assert "already exists: pass --force to replace it." in again.stderr
    assert PASSWORD not in result.stdout + result.stderr + again.stderr
    conn = bn.connection(
        "s3-exports",
        type=StorageConnection,
        url=f"s3://{BUCKET}",
        endpoint=endpoint,
        access_key_id=USER,
        secret_access_key=PASSWORD,
    )
    assert zipfile.is_zipfile(io.BytesIO(conn.read("exports/r.zip")))


def test_presigned_downloads_and_media(endpoint, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", USER)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", PASSWORD)
    url = f"s3://{BUCKET}/presign/report.csv?endpoint={endpoint}"
    storage.write(url, "a\n1\n")
    _config._set_option("blitnoi.storage.presignDownloads", True, "test")
    _config._set_option("blitnoi.storage.presignExpiry", 120, "test")
    # The session protocol, the default, signs with this policy (S-27).
    _config._set_option("blitnoi.protocol.cachePolicy", "private-fresh", "test")
    try:
        at = AppTest.from_string(
            "import blitnoi as bn\n"
            "from blitnoi.ext import storage\n"
            f"bn.download_button('Get', storage.file({url!r}), file_name='résumé.csv')\n"
            f"bn.video(storage.file({url!r}), format='video/mp4')\n"
        ).run()
    finally:
        _config._reset()

    assert not at.exception
    signed = at.get("download_button")[0].proto.url
    assert "X-Amz-Signature=" in signed
    assert "X-Amz-Expires=120" in signed
    assert PASSWORD not in signed
    with urllib.request.urlopen(signed, timeout=10) as response:
        assert response.read() == b"a\n1\n"
        assert response.headers["Content-Type"] == "text/csv"
        assert response.headers["Content-Disposition"] == (
            "attachment; filename*=utf-8''r%C3%A9sum%C3%A9.csv"
        )
    assert "X-Amz-Signature=" in at.get("video")[0].proto.url
