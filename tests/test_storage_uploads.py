# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""st.file_uploader(..., destination=...): uploads that go to a store
(docs/specs/speci_issue_10827.md, FR-4 to FR-8)."""

import hashlib
import os
import pickle

import pytest

from blitnoi import _config
from blitnoi.ext import storage
from blitnoi.ext.typing import StoredUploadedFile
from blitnoi.testing.v1 import AppTest

SCRIPT = """
import blitnoi as bn
files = bn.file_uploader(
    "Files", accept_multiple_files={multiple}, destination={destination!r}
)
for f in files if isinstance(files, list) else [files] if files else []:
    bn.text(type(f).__name__)
    bn.text(f.url)
    bn.text(f.read().decode())
"""


@pytest.fixture(autouse=True)
def fresh():
    yield
    _config._reset()


def texts(at):
    return [element.value for element in at.text]


def uploader(destination, multiple="True"):
    return AppTest.from_string(
        SCRIPT.format(multiple=multiple, destination=destination)
    ).run()


def test_uploads_go_to_their_destination():
    at = uploader("memory://uploads-dest/in")
    at.file_uploader[0].set_value(
        [("data.csv", b"1", "text/csv"), ("data.csv", b"2", "text/csv")]
    ).run()

    kind, url, content, other_kind, other_url, other_content = texts(at)
    assert kind == other_kind == "StoredUploadedFile"
    assert (content, other_content) == ("1", "2")
    prefix, name = url.rsplit("/", 1)
    other_prefix, other_name = other_url.rsplit("/", 1)
    assert prefix == other_prefix
    assert prefix.startswith("memory://uploads-dest/in/")
    assert sorted([name, other_name]) == ["data (2).csv", "data.csv"]
    assert storage.read(url) == b"1"


def test_objects_are_written_once():
    at = uploader("memory://uploads-once/in")
    at.file_uploader[0].set_value([("a.txt", b"x", "text/plain")]).run()
    url = texts(at)[1]

    at.run()

    assert texts(at)[1] == url
    assert [o.url for o in storage.list("memory://uploads-once/in")] == [url]


@pytest.mark.parametrize("delete_on_remove", [False, True])
@pytest.mark.parametrize("replacement", [b"new", b"longer content"])
def test_replacing_an_upload_under_its_id_updates_the_stored_content(
    delete_on_remove, replacement
):
    _config._set_option("blitnoi.storage.deleteOnRemove", delete_on_remove, "test")
    at = uploader("memory://uploads-replaced/in", multiple="False")
    at.file_uploader[0].set_value(("data.txt", b"old", "text/plain")).run()
    previous_url = texts(at)[1]
    previous = at.file_uploader[0].value
    # Model a second PUT to the same upload URL, retaining the widget's ID.
    at.file_uploader[0]._files = [
        (previous.file_id, "data.txt", replacement, "text/plain")
    ]
    at.run()

    assert not at.exception
    current = at.file_uploader[0].value
    assert texts(at)[2] == replacement.decode()
    assert current.size == len(replacement)
    assert current._digest != previous._digest
    assert current.url != previous_url
    assert storage.exists(previous_url) is not delete_on_remove
    if not delete_on_remove:
        assert storage.read(previous_url) == b"old"
    at.run()
    assert texts(at)[1] == current.url


def test_directories_keep_their_structure():
    at = uploader("memory://uploads-dirs", multiple="'directory'")
    at.file_uploader[0].set_value([("photos/2024/a.jpg", b"a", "image/jpeg")]).run()

    assert texts(at)[1].endswith("/photos/2024/a.jpg")


def test_large_files_arrive_whole():
    data = os.urandom(3 << 20) * 4
    at = AppTest.from_string(
        "import hashlib\n"
        "import blitnoi as bn\n"
        "f = bn.file_uploader('Big', destination='memory://uploads-big')\n"
        "if f:\n"
        "    f.seek(5_000_000)\n"
        "    bn.text(f.read(8).hex())\n"
        "    f.seek(0)\n"
        "    bn.text(hashlib.sha256(f.read()).hexdigest())\n"
    ).run()
    at.file_uploader[0].set_value(("big.bin", data, "application/octet-stream")).run()

    assert texts(at) == [
        data[5_000_000:5_000_008].hex(),
        hashlib.sha256(data).hexdigest(),
    ]


def test_connections_and_locations_are_destinations():
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "from blitnoi.ext.storage import StorageConnection\n"
        "conn = bn.connection('uploads-conn', type=StorageConnection,"
        " url='memory://uploads-conn')\n"
        "f = bn.file_uploader('F', destination=conn.location('in'))\n"
        "g = bn.file_uploader('G', destination=conn)\n"
        "for x in (f, g):\n"
        "    if x:\n"
        "        bn.text(x.url)\n"
    ).run()
    at.file_uploader[0].set_value(("a.txt", b"a", "text/plain"))
    at.file_uploader[1].set_value(("b.txt", b"b", "text/plain")).run()

    first, second = texts(at)
    assert first.startswith("memory://uploads-conn/in/")
    assert first.endswith("/a.txt")
    assert second.startswith("memory://uploads-conn/")
    assert not second.startswith("memory://uploads-conn/in/")


def test_disk_and_memory_destinations():
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "for place in ('memory', 'disk'):\n"
        "    f = bn.file_uploader(place, destination=place)\n"
        "    if f:\n"
        "        bn.text(type(f).__name__)\n"
    ).run()
    at.file_uploader[0].set_value(("a.txt", b"a", "text/plain"))
    at.file_uploader[1].set_value(("b.txt", b"b", "text/plain")).run()

    assert texts(at) == ["UploadedFile", "DiskUploadedFile"]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ("on_disk=True, destination='memory://x'", "cannot be used together"),
        ("destination=42", 'destination must be "memory", "disk"'),
        ("destination='ftp://x'", "Unsupported storage location"),
    ],
)
def test_invalid_destinations(arguments, message):
    at = AppTest.from_string(
        f"import blitnoi as bn\nbn.file_uploader('F', {arguments})\n"
    ).run()

    assert message in at.exception[0].value


def test_the_part_size_is_checked():
    _config._set_option("blitnoi.storage.uploadChunkSize", 1, "test")
    at = uploader("memory://uploads-parts")
    at.file_uploader[0].set_value([("a.txt", b"x", "text/plain")]).run()

    assert "at least 5" in at.exception[0].value


def test_stored_files_serve_as_media_and_cache_without_reading():
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "@bn.cache_data\n"
        "def size(f):\n"
        "    return f.size\n"
        "f = bn.file_uploader('F', destination='memory://uploads-media')\n"
        "if f:\n"
        "    bn.download_button('Get', f)\n"
        "    bn.video(f, format='video/mp4')\n"
        "    bn.text(size(f))\n"
    ).run()
    at.file_uploader[0].set_value(("clip.mp4", b"frames", "video/mp4")).run()

    assert not at.exception
    assert texts(at) == ["6"]


def test_stored_pdfs_show_without_reading():
    import json

    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "f = bn.file_uploader('F', destination='memory://uploads-pdf')\n"
        "if f:\n"
        "    bn.pdf(f)\n"
    ).run()
    at.file_uploader[0].set_value(("a.pdf", b"%PDF-1.4", "application/pdf")).run()

    assert not at.exception
    [viewer] = at.get("bidi_component")
    url = json.loads(viewer.proto.json)["file"]
    assert url.startswith("/media/")
    assert url.endswith(".pdf")


def test_stored_images_are_read_from_their_start():
    import io

    from PIL import Image

    png = io.BytesIO()
    Image.new("RGB", (2, 2)).save(png, format="PNG")
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "f = bn.file_uploader('F', destination='memory://uploads-image')\n"
        "if f:\n"
        "    f.read(3)\n"
        "    bn.image(f)\n"
    ).run()
    at.file_uploader[0].set_value(("dot.png", png.getvalue(), "image/png")).run()

    assert not at.exception
    [image] = at.image
    assert image.proto.imgs[0].url.startswith("/media/")


def test_stored_files_pickle_as_references():
    storage.write("memory://uploads-pickled/p/n.bin", b"abc")
    client = storage._client("memory://uploads-pickled")
    stored = StoredUploadedFile("f", "n.bin", "text/plain", 3, client, "p/n.bin", "d")

    copy = pickle.loads(pickle.dumps(stored))

    assert copy == stored
    assert copy.url == "memory://uploads-pickled/p/n.bin"
    assert copy.key == "p/n.bin"
    assert copy.read() == b"abc"
    with pytest.raises(OSError, match="read-only"):
        stored.write(b"x")
