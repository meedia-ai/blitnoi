# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Uploaded files on disk, a Blitnoï extension (docs/specs/speci_issue_904.md):
names made safe, the DiskUploadedFile type, and what an on_disk uploader
returns."""

import io
import os
import pickle
import sys
from pathlib import Path

import pytest

import blitnoi as bn
from blitnoi import _blitnoi, _config, _disk_files, _files
from blitnoi._disk_files import DiskUploadedFile, sanitize
from blitnoi._files import FileURLs, UploadedFile
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest


@pytest.fixture(autouse=True)
def fresh():
    yield
    _config._reset()


@pytest.mark.parametrize(
    ("name", "components"),
    [
        ("Report 2025.PDF", ["Report 2025.PDF"]),
        ("photos/2024/a.jpg", ["photos", "2024", "a.jpg"]),
        ("../../etc/passwd", ["etc", "passwd"]),
        ("..\\..\\x", ["x"]),
        ("a\x00b.txt", ["ab.txt"]),
        ("CON.txt", ["_CON.txt"]),
        ("nul", ["_nul"]),
        ('what?<"is">|this*.csv', ["whatisthis.csv"]),
        ("trailing. . ", ["trailing"]),
        ("", ["upload"]),
        ("..", ["upload"]),
    ],
)
def test_names_become_safe_paths(name, components):
    assert sanitize(name) == components


def test_long_names_keep_their_extension():
    [component] = sanitize("é" * 200 + ".csv")

    assert component.endswith(".csv")
    assert len(component.encode()) <= 255


@pytest.fixture
def disk_file(tmp_path):
    path = tmp_path / "data.csv"
    path.write_bytes(b"a,b\n1,2\n")
    return DiskUploadedFile(
        "id1", "data.csv", "text/csv", 8, path, "d1", FileURLs("id1")
    )


def test_it_reads_like_a_file(disk_file):
    assert disk_file.tell() == 0
    assert disk_file.readline() == b"a,b\n"
    assert list(disk_file) == [b"1,2\n"]
    disk_file.seek(0)
    assert disk_file.read(3) == b"a,b"
    assert disk_file.getvalue() == b"a,b\n1,2\n"
    assert disk_file.readable()
    assert disk_file.seekable()
    assert not disk_file.writable()
    with pytest.raises(io.UnsupportedOperation):
        disk_file.write(b"x")
    disk_file.close()
    with pytest.raises(ValueError, match="closed"):
        disk_file.read()


def test_it_works_as_a_path(disk_file):
    import pandas as pd

    assert os.fspath(disk_file) == str(disk_file.path)
    assert pd.read_csv(disk_file).to_dict() == {"a": {0: 1}, "b": {0: 2}}
    with disk_file.open() as file:
        assert file.read() == b"a,b\n1,2\n"


def test_it_is_its_own_type(disk_file):
    assert isinstance(disk_file, io.BufferedIOBase)
    assert not isinstance(disk_file, (io.BytesIO, UploadedFile))
    assert bn.ext.typing.DiskUploadedFile is DiskUploadedFile
    assert not hasattr(bn.typing, "DiskUploadedFile")


def test_it_pickles_as_its_path(disk_file):
    disk_file.read()
    copy = pickle.loads(pickle.dumps(disk_file))

    assert copy == disk_file
    assert copy.path == disk_file.path
    assert copy.tell() == 0
    assert "path=" in repr(copy)


def test_caches_hash_it_without_reading_it(tmp_path):
    calls = []

    @bn.cache_data
    def size(file):
        calls.append(file.file_id)
        return file.size

    missing = tmp_path / "gone.csv"
    first = DiskUploadedFile("a", "x.csv", "text/csv", 3, missing, "same")
    second = DiskUploadedFile("b", "x.csv", "text/csv", 3, missing, "same")

    assert size(first) == size(second) == 3
    assert calls == ["a"]
    size.clear()


def test_caches_hash_files_in_memory_by_content(tmp_path, monkeypatch):
    calls = []

    @bn.cache_data
    def read(file):
        calls.append(file.file_id)
        return file.getvalue()

    def uploaded(file_id, data):
        record = _files._UploadedFileRecord(file_id, "x.csv", "text/csv", data)
        return UploadedFile(record, FileURLs(file_id))

    # The browser's name is no path: a file of that name here changes
    # nothing, and none there raises nothing.
    monkeypatch.chdir(tmp_path)
    assert read(uploaded("a", b"one")) == b"one"
    (tmp_path / "x.csv").write_bytes(b"")
    assert read(uploaded("b", b"two")) == b"two"
    assert read(uploaded("c", b"one")) == b"one"
    assert calls == ["a", "b"]
    read.clear()


def test_on_disk_takes_a_bool():
    with pytest.raises(StreamlitAPIException) as info:
        bn.file_uploader("File", on_disk="yes")

    assert str(info.value) == "Invalid `on_disk` value. Supported values: True, False."
    assert info.value.error_id == "file-uploader-invalid-on-disk"


SCRIPT = """\
import os
import blitnoi as bn

f = bn.file_uploader("File", on_disk=bn.session_state.get("on", True))
if f is not None:
    bn.text(type(f).__name__)
    bn.text(str(getattr(f, "path", "")))
    bn.text(f.name)
    bn.text(f.read().decode())
"""


def texts(at):
    return [text.value for text in at.text]


def test_an_uploader_returns_the_file_on_disk():
    at = AppTest.from_string(SCRIPT).run()
    at.file_uploader[0].set_value(
        ("Report 2025.PDF", b"hello", "application/pdf")
    ).run()

    kind, path, name, content = texts(at)
    assert (kind, name, content) == ("DiskUploadedFile", "Report 2025.PDF", "hello")
    assert Path(path).is_absolute()
    assert Path(path).name == "Report 2025.PDF"
    assert Path(path).read_bytes() == b"hello"
    directory = _blitnoi.upload_directory()
    assert path.startswith(directory)
    if os.name == "posix":
        assert Path(directory).stat().st_mode & 0o777 == 0o700
        assert Path(path).stat().st_mode & 0o777 == 0o600

    assert texts(at.run())[1] == path


def test_the_widget_id_and_files_stay_without_on_disk():
    at = AppTest.from_string(SCRIPT).run()
    at.file_uploader[0].set_value(("a.txt", b"one", "text/plain")).run()
    widget_id = at.file_uploader[0].id

    at.session_state["on"] = False
    at.run()

    assert at.file_uploader[0].id == widget_id
    assert texts(at)[0] == "UploadedFile"
    assert texts(at)[3] == "one"


def test_files_uploaded_together_sit_together():
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "files = bn.file_uploader('Files', accept_multiple_files=True, on_disk=True)\n"
        "for f in files:\n"
        "    bn.text(str(f.path))\n"
    ).run()
    at.file_uploader[0].set_value(
        [("data.csv", b"1", "text/csv"), ("data.csv", b"2", "text/csv")]
    ).run()

    first, second = texts(at)
    assert Path(first).parent == Path(second).parent
    assert sorted(Path(name).name for name in (first, second)) == [
        "data (2).csv",
        "data.csv",
    ]


def test_directories_keep_their_structure_and_stay_inside():
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "files = bn.file_uploader('Folder', accept_multiple_files='directory', on_disk=True)\n"
        "for f in files:\n"
        "    bn.text(str(f.path))\n"
    ).run()
    at.file_uploader[0].set_value(
        [
            ("shp/a.shp", b"1", "application/octet-stream"),
            ("shp/a.shx", b"2", "application/octet-stream"),
            ("../../etc/passwd", b"3", "text/plain"),
        ]
    ).run()

    shp, shx, passwd = texts(at)
    assert Path(shp).parent == Path(shx).parent
    assert shp.endswith(str(Path("shp", "a.shp")))
    root = Path(shp).parent.parent
    assert passwd == str(root / "etc" / "passwd")


def test_media_commands_take_the_file():
    import base64

    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAE"
        "gAF/QualIQAAAABJRU5ErkJggg=="
    )
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "f = bn.file_uploader('Image', on_disk=True)\n"
        "if f is not None:\n"
        "    bn.image(f)\n"
        "    bn.download_button('Get it', f)\n"
    ).run()
    at.file_uploader[0].set_value(("dot.png", png, "image/png")).run()

    assert not at.exception
    assert len(at.image) == 1


def test_pdfs_show_the_file():
    import json

    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "f = bn.file_uploader('PDF', on_disk=True)\n"
        "if f is not None:\n"
        "    bn.pdf(f)\n"
    ).run()
    at.file_uploader[0].set_value(("a.pdf", b"%PDF-1.4", "application/pdf")).run()

    assert not at.exception
    [viewer] = at.get("bidi_component")
    assert viewer.proto.component_name == "streamlit-pdf.pdf_viewer"
    url = json.loads(viewer.proto.json)["file"]
    assert url.startswith("/media/")
    assert url.endswith(".pdf")


def test_default_uploaders_write_nothing():
    _blitnoi.remove_upload_directory()
    at = AppTest.from_string(
        "import blitnoi as bn\nf = bn.file_uploader('File')\nbn.text(type(f).__name__)"
    ).run()
    at.file_uploader[0].set_value(("a.txt", b"one", "text/plain")).run()

    assert texts(at) == ["UploadedFile"]
    assert _blitnoi.upload_directory() is None


# Windows deletes no file that is open, and the session still holds its upload.
@pytest.mark.skipif(sys.platform == "win32", reason="an open file cannot be deleted")
def test_the_upload_directory_goes_with_the_server():
    at = AppTest.from_string(SCRIPT).run()
    at.file_uploader[0].set_value(("a.txt", b"one", "text/plain")).run()
    directory = _blitnoi.upload_directory()
    assert Path(directory).is_dir()

    _blitnoi.remove_upload_directory()

    assert not Path(directory).exists()


@pytest.mark.parametrize("value", [-2, "big", True])
def test_an_invalid_threshold_stops_the_server(value):
    _config._set_option("blitnoi.uploads.spoolThreshold", value, "config.toml")

    with pytest.raises(ValueError, match=r"blitnoi\.uploads\.spoolThreshold") as info:
        _disk_files.configure()

    assert str(info.value) == (
        "Invalid `blitnoi.uploads.spoolThreshold` value: expected -1, 0 or a "
        "positive number of megabytes."
    )


def test_a_directory_the_configuration_names_is_made_at_once(tmp_path):
    _blitnoi.remove_upload_directory()
    _config._set_option("blitnoi.uploads.directory", str(tmp_path), "config.toml")

    _disk_files.configure()

    directory = _blitnoi.upload_directory()
    assert directory.startswith(str(tmp_path))
    assert Path(directory).is_dir()
    _blitnoi.remove_upload_directory()
    _config._reset()
    _disk_files.configure()


def test_a_directory_that_cannot_be_made_leaves_uploads_in_memory(
    tmp_path, monkeypatch
):
    warnings = []
    monkeypatch.setattr(
        _disk_files._LOGGER,
        "warning",
        lambda message, *args: warnings.append(message % args),
    )
    _blitnoi.remove_upload_directory()
    missing = tmp_path / "missing"
    _config._set_option("blitnoi.uploads.directory", str(missing), "config.toml")

    _disk_files.configure()

    assert len(warnings) == 1
    assert str(missing) in warnings[0]
    assert _blitnoi.upload_directory() is None
    at = AppTest.from_string(SCRIPT).run()
    at.file_uploader[0].set_value(("a.txt", b"one", "text/plain")).run()
    assert at.exception[0].value == (
        "Uploaded files cannot be stored on disk on this server. See the server "
        "log for details."
    )
    assert str(missing) not in at.exception[0].value
    _config._reset()
    _disk_files.configure()


def test_the_options_are_read_but_not_set_by_scripts():
    assert bn.get_option("blitnoi.uploads.spoolThreshold") == 1
    assert bn.get_option("blitnoi.uploads.spoolAllSessions") is False
    with pytest.raises(StreamlitAPIException) as info:
        bn.set_option("blitnoi.uploads.spoolThreshold", 0)

    assert info.value.error_id == "config-option-not-scriptable"
