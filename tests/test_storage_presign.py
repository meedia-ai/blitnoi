# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Presigned downloads and the storage options
(docs/specs/speci_issue_10827.md, FR-12 and FR-15); the signed URLs
themselves are tested against an S3 server, in test_storage_s3.py."""

import logging

import pytest

from blitnoi import _config, _media
from blitnoi.errors import StreamlitAPIException
from blitnoi.ext import storage
from blitnoi.testing.v1 import AppTest


@pytest.fixture(autouse=True)
def fresh():
    yield
    _config._reset()


def presigned_mode(**options):
    _config._set_option("blitnoi.storage.presignDownloads", True, "test")
    # The session protocol, the default, signs only with a cache policy whose
    # promise a bearer URL keeps (docs/specs/session_protocol.md, S-27).
    _config._set_option("blitnoi.protocol.cachePolicy", "private-fresh", "test")
    for name, value in options.items():
        _config._set_option(f"blitnoi.storage.{name}", value, "test")


def download(url):
    return AppTest.from_string(
        "import blitnoi as bn\n"
        "from blitnoi.ext import storage\n"
        f"bn.download_button('Get', storage.file({url!r}))\n"
    ).run()


def test_stores_that_cannot_sign_are_served_by_blitnoi(caplog):
    presigned_mode()
    storage.write("memory://presign-fallback/r.csv", "a\n1\n")
    caplog.set_level(logging.DEBUG, logger="blitnoi._media")

    first = download("memory://presign-fallback/r.csv")
    download("memory://presign-fallback/r.csv")

    assert not first.exception
    assert first.get("download_button")[0].proto.url.startswith("/media/")
    logged = [r for r in caplog.records if "presign-fallback" in r.getMessage()]
    assert len(logged) == 1


def test_the_expiry_is_checked():
    presigned_mode(presignExpiry=0)
    storage.write("memory://presign-expiry/r.csv", "a")

    at = download("memory://presign-expiry/r.csv")

    assert "presignExpiry" in at.exception[0].value


def test_the_timeout_is_checked():
    _config._set_option("blitnoi.storage.timeout", 0, "test")

    with pytest.raises(StreamlitAPIException) as info:
        storage.read("memory://presign-timeout/x")

    assert info.value.error_id == "storage-option-invalid"


@pytest.mark.parametrize(
    ("name", "header"),
    [
        ("report.csv", 'attachment; filename="report.csv"'),
        ('say "hi".txt', "attachment; filename*=utf-8''say%20%22hi%22.txt"),
        ("résumé.csv", "attachment; filename*=utf-8''r%C3%A9sum%C3%A9.csv"),
    ],
)
def test_signed_downloads_keep_their_names(name, header):
    assert _media._attachment(name) == header


@pytest.mark.parametrize(
    ("policy", "signed"),
    [
        ("private", False),
        ("sensitive", False),
        ("private-fresh", True),
        ("public", True),
    ],
)
def test_presigning_follows_the_cache_policy(policy, signed):
    """A presigned URL is a bearer capability the store honors without the
    session's authorization: only the public and freshness-window policies
    allow it (docs/specs/session_protocol.md, S-27)."""
    presigned_mode()
    _config._set_option("blitnoi.protocol.cachePolicy", policy, "test")

    class Client:
        url = "memory://signing"

        def presign(self, path, expiry, disposition, mimetype):
            return f"https://store.example/{path}?signed&{expiry}"

    class Source:
        _client = Client()
        path = "report.csv"

    url = _media._presigned(Source(), "text/csv", None)
    assert (url is not None) == signed
