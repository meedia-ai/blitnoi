# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""File widgets, run in-process, against Streamlit's own helpers."""

import io

import pytest

import blitnoi as bn
from blitnoi import _blitnoi, _files, _media

streamlit_utils = pytest.importorskip("streamlit.elements.lib.file_uploader_utils")
streamlit_download = pytest.importorskip("streamlit.runtime.download_data_util")
streamlit_uploads = pytest.importorskip("streamlit.runtime.uploaded_file_manager")
streamlit_common = pytest.importorskip("streamlit.proto.Common_pb2")


@pytest.mark.parametrize(
    "types",
    [
        ["png", "JPG", "image", "text/csv", ".tif"],
        "txt",
        [" mp4 ", "", "Audio"],
        [".htm"],
    ],
)
def test_upload_types_are_normalized_as_in_streamlit(types):
    assert _files.normalize_upload_file_type(types) == list(
        streamlit_utils.normalize_upload_file_type(types)
    )


@pytest.mark.parametrize(
    ("name", "allowed"),
    [
        ("a.txt", [".txt"]),
        ("a.TXT", [".txt"]),
        ("a.png", [".txt"]),
        ("a.png", ["image/*", ".txt"]),
        ("a\0.txt", [".txt"]),
        ("archive.tar.gz", [".gz"]),
    ],
)
def test_extensions_are_enforced_as_in_streamlit(name, allowed):
    def outcome(check):
        try:
            check(name, allowed)
        except Exception as error:  # noqa: BLE001
            return str(error)
        return None

    assert outcome(_files.enforce_filename_restriction) == outcome(
        streamlit_utils.enforce_filename_restriction
    )


@pytest.mark.parametrize(
    "make",
    [
        lambda: "text",
        lambda: b"bytes",
        lambda: io.BytesIO(b"io"),
        lambda: io.StringIO("sio"),
    ],
)
def test_download_data_is_converted_as_in_streamlit(make):
    assert _media.convert_data_to_bytes_and_infer_mime(
        make(), ValueError()
    ) == streamlit_download.convert_data_to_bytes_and_infer_mime(make(), ValueError())


def test_uploaded_files_show_as_in_streamlit():
    urls = ("id-1", "/_stcore/upload_file/s/id-1", "/_stcore/upload_file/s/id-1")
    ours = _files.UploadedFile(
        _files._UploadedFileRecord("id-1", "é a.txt", "text/plain", b"hello"),
        _files.FileURLs(*urls),
    )
    theirs = streamlit_uploads.UploadedFile(
        streamlit_uploads.UploadedFileRec("id-1", "é a.txt", "text/plain", b"hello"),
        streamlit_common.FileURLs(
            file_id=urls[0], upload_url=urls[1], delete_url=urls[2]
        ),
    )

    assert repr(ours) == repr(theirs)
    assert ours.read() == theirs.read()
    assert repr(_files.FileURLs("ü\"'\n")) == repr(
        streamlit_common.FileURLs(file_id="ü\"'\n")
    )


def test_download_buttons_have_no_file_outside_a_run(monkeypatch):
    built = []
    build = _blitnoi.download_button
    monkeypatch.setattr(
        _blitnoi,
        "download_button",
        lambda *args, **fields: (built.append(fields), build(*args, **fields))[1],
    )

    assert bn.download_button("Get", "data") is False
    assert bn.download_button("Later", lambda: "data") is False

    assert [(fields["url"], fields["deferred_file_id"]) for fields in built] == [
        ("", None),
        ("", None),
    ]
