# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""bn.ext.storage on memory:// and file:// locations
(docs/specs/speci_issue_10827.md, first delivery step)."""

import hashlib
import io
import pickle

import pandas as pd
import pytest

import blitnoi as bn
from blitnoi.errors import StreamlitAPIException
from blitnoi.ext import storage
from blitnoi.ext.storage import (
    ObjectExistsError,
    ObjectNotFoundError,
    StorageConnection,
    StorageError,
    StoredObject,
)
from blitnoi.testing.v1 import AppTest


def test_bytes_round_trip():
    stored = storage.write("memory://round/a/b.bin", b"abc")
    assert stored.url == "memory://round/a/b.bin"
    assert storage.read("memory://round/a/b.bin") == b"abc"
    assert storage.exists("memory://round/a/b.bin")
    assert storage.stat("memory://round/a/b.bin").size == 3


def test_missing_objects_are_file_not_found():
    with pytest.raises(ObjectNotFoundError, match=r"memory://missing/nope") as info:
        storage.read("memory://missing/nope")
    assert isinstance(info.value, FileNotFoundError)
    assert isinstance(info.value, StorageError)
    assert isinstance(info.value, OSError)
    assert not storage.exists("memory://missing/nope")


def test_reads_by_ranges():
    data = bytes(range(256)) * 20_000  # 5 MB, several read-aheads
    storage.write("memory://ranges/d.bin", data)
    with storage.open("memory://ranges/d.bin") as f:
        f.seek(1_000_000)
        assert f.read(10) == data[1_000_000:1_000_010]
        f.seek(-5, io.SEEK_END)
        assert f.read() == data[-5:]
        f.seek(0)
        assert hashlib.sha256(f.read()).digest() == hashlib.sha256(data).digest()


def test_text_mode_reads_lines():
    storage.write("memory://text/lines.txt", "a\nb\nc\n")
    with storage.open("memory://text/lines.txt", "r") as f:
        assert list(f) == ["a\n", "b\n", "c\n"]


def test_writes_by_parts():
    with storage.open("memory://parts/big.bin", "wb") as f:
        for _ in range(10):
            f.write(b"x" * 1_000_000)
    assert storage.stat("memory://parts/big.bin").size == 10_000_000


@pytest.mark.parametrize(("mode", "half"), [("wb", b"half"), ("w", "half")])
def test_a_failed_with_block_leaves_no_object(mode, half):
    # The block fails while the object is open: what it writes is the test.
    with (  # noqa: PT012
        pytest.raises(RuntimeError, match="interrupted"),
        storage.open(f"memory://aborted/{mode}.bin", mode) as f,
    ):
        f.write(half)
        raise RuntimeError("interrupted")
    assert not storage.exists(f"memory://aborted/{mode}.bin")


@pytest.mark.parametrize(("mode", "half"), [("wb", b"half"), ("w", "half")])
def test_a_failed_with_block_keeps_the_object_it_replaces(mode, half):
    storage.write(f"memory://kept/{mode}.txt", b"original")
    with (  # noqa: PT012
        pytest.raises(RuntimeError, match="interrupted"),
        storage.open(f"memory://kept/{mode}.txt", mode) as f,
    ):
        f.write(half)
        raise RuntimeError("interrupted")
    assert storage.read(f"memory://kept/{mode}.txt") == b"original"


def test_text_mode_writes_on_a_normal_exit():
    with storage.open("memory://text/written.txt", "w") as f:
        f.write("héllo\n")
    assert storage.read("memory://text/written.txt") == "héllo\n".encode()


def test_writes_from_paths_and_file_objects(tmp_path):
    source = tmp_path / "sales.csv"
    source.write_text("region,total\nEU,3\nUS,5\n", encoding="utf-8")
    storage.write("memory://sources/from-path.csv", source)
    storage.write("memory://sources/from-file.csv", io.BytesIO(source.read_bytes()))
    for name in ("from-path.csv", "from-file.csv"):
        frame = storage.read(f"memory://sources/{name}", input_format="csv")
        assert frame.to_dict("list") == {"region": ["EU", "US"], "total": [3, 5]}


def test_input_formats():
    frame = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})
    buffer = io.BytesIO()
    frame.to_parquet(buffer)
    storage.write("memory://formats/f.parquet", buffer.getvalue())
    storage.write("memory://formats/f.json", frame.to_json())
    storage.write(
        "memory://formats/f.jsonl", frame.to_json(orient="records", lines=True)
    )
    storage.write("memory://formats/f.txt", "héllo")
    assert storage.read("memory://formats/f.parquet", input_format="parquet").equals(
        frame
    )
    assert storage.read("memory://formats/f.json", input_format="json").equals(frame)
    assert storage.read("memory://formats/f.jsonl", input_format="jsonl").equals(frame)
    assert storage.read("memory://formats/f.txt", input_format="text") == "héllo"
    with pytest.raises(StreamlitAPIException) as info:
        storage.read("memory://formats/f.txt", input_format="xml")
    assert info.value.error_id == "storage-input-format-invalid"


def test_lists_and_deletes():
    for path in ("in/a.csv", "in/sub/b.csv", "out/c.csv"):
        storage.write(f"memory://listing/{path}", b"x")
    assert [o.url for o in storage.list("memory://listing/in")] == [
        "memory://listing/in/a.csv",
        "memory://listing/in/sub/b.csv",
    ]
    storage.delete("memory://listing/in/a.csv")
    assert [o.path for o in storage.list("memory://listing/in")] == ["in/sub/b.csv"]


def test_local_directories(tmp_path):
    stored = storage.write(f"{tmp_path.as_uri()}/x/y.txt", b"on disk")
    assert (tmp_path / "x" / "y.txt").read_bytes() == b"on disk"
    assert stored.read() == b"on disk"


def test_a_windows_url_is_split_at_its_drive():
    split = storage._file_root
    assert split("file:///C:/data/x.txt", windows=True) == ("file:///C:/", "data/x.txt")
    assert split("file:///c:", windows=True) == ("file:///c:/", "")
    assert split("file:///srv/x.txt", windows=True) == ("file:///", "srv/x.txt")
    assert split("file:///C:/x.txt", windows=False) == ("file:///", "C:/x.txt")


def test_text_keeps_the_ends_of_line_it_is_given():
    with storage.open("memory://text/lines.txt", "w") as f:
        f.write("a\nb\r\n")
    assert storage.read("memory://text/lines.txt") == b"a\nb\r\n"


def test_invalid_locations():
    for url, message in (
        ("ftp://x/y", "expected s3://, file:// or memory://"),
        ("s3://b/p?color=red", 'Unsupported parameter "color"'),
        ("gs://b/p", "not supported yet"),
    ):
        with pytest.raises(StreamlitAPIException, match=message) as info:
            storage.read(url)
        assert info.value.error_id == "storage-location-invalid"


def test_stores_that_cannot_sign():
    storage.write("memory://unsigned/a", b"1")
    with pytest.raises(StorageError, match="Presigning memory://unsigned/a failed"):
        storage.url("memory://unsigned/a")


def test_connections_take_their_location_from_arguments():
    conn = bn.connection("files-args", type=StorageConnection, url="memory://conn")
    conn.write("a.txt", "hi")
    assert conn.read("a.txt", input_format="text") == "hi"
    location = conn.location("sub")
    assert location.location_url == "memory://conn/sub/"
    location.write("b.txt", b"x")
    assert conn.exists("sub/b.txt")
    assert [o.path for o in conn.list("sub")] == ["sub/b.txt"]
    assert repr(conn) == "StorageConnection(name='files-args', url='memory://conn/')"


def test_connections_need_a_url():
    with pytest.raises(StreamlitAPIException, match=r"needs a url") as info:
        bn.connection("files-no-url", type=StorageConnection)
    assert info.value.error_id == "storage-location-invalid"


def test_connections_refuse_unknown_settings():
    with pytest.raises(StreamlitAPIException, match="does not take colour"):
        bn.connection(
            "files-bad", type=StorageConnection, url="memory://x", colour="red"
        )


def test_local_directories_must_exist():
    with pytest.raises(StreamlitAPIException, match="does not exist") as info:
        bn.connection(
            "files-missing-dir", type=StorageConnection, url="file:///no/such/dir"
        )
    assert info.value.error_id == "storage-location-invalid"


def test_reads_are_cached_only_with_a_ttl():
    conn = bn.connection("files-ttl", type=StorageConnection, url="memory://ttl")
    conn.write("v.txt", "one")
    assert conn.read("v.txt", input_format="text", ttl=60) == "one"
    conn.write("v.txt", "two")
    assert conn.read("v.txt", input_format="text", ttl=60) == "one"
    assert conn.read("v.txt", input_format="text") == "two"


def test_cached_reads_are_keyed_by_location():
    storage.write("memory://ttl-a/v.txt", "a")
    storage.write("memory://ttl-b/v.txt", "b")
    first = bn.connection(
        "files-ttl-same", type=StorageConnection, url="memory://ttl-a"
    )
    second = bn.connection(
        "files-ttl-same", type=StorageConnection, url="memory://ttl-b"
    )
    assert first.read("v.txt", input_format="text", ttl=60) == "a"
    assert second.read("v.txt", input_format="text", ttl=60) == "b"


def test_objects_pickle_as_references():
    storage.write("memory://refs/p.bin", b"payload")
    stored = storage.file("memory://refs/p.bin")
    copy = pickle.loads(pickle.dumps(stored))
    assert isinstance(copy, StoredObject)
    assert copy == stored
    assert copy.read() == b"payload"
    assert repr(stored) == "StoredObject(url='memory://refs/p.bin')"


def test_existing_objects_can_be_protected():
    root = storage.StorageLocation(storage._client("memory://protected"))
    root._root().write("a", b"1", None, True)
    with pytest.raises(ObjectExistsError):
        storage._call(root._root().write, "a", b"2", None, True)


def test_scripts_read_stored_data():
    storage.write("memory://apptest/data.csv", "a,b\n1,2\n3,4\n")
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "from blitnoi.ext import storage\n"
        "bn.dataframe(storage.read('memory://apptest/data.csv', input_format='csv'))\n"
    ).run()
    assert not at.exception
    assert at.dataframe[0].value.shape == (2, 2)


def test_storage_is_an_extension():
    assert "storage" in bn.ext.__all__
    assert bn.ext.storage is storage
