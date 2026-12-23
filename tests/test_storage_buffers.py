# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Storage owns immutable buffers; mutable inputs remain snapshots."""

import gc
import sys

import pytest

from blitnoi import _blitnoi


@pytest.fixture
def client():
    store = _blitnoi.StorageClient("memory://storage-buffer-tests")
    yield store
    for path in store.list():
        store.delete(path)
    gc.collect()


def test_whole_writes_share_and_release_immutable_bytes(client):
    payload = bytes(range(256)) * 4096
    references = sys.getrefcount(payload)
    client.write("one", payload)
    client.write("two", payload)
    assert sys.getrefcount(payload) == references + 2
    assert client.read("one") == payload
    client.write("one", b"replacement")
    assert sys.getrefcount(payload) == references + 1
    client.delete("two")
    assert sys.getrefcount(payload) == references


@pytest.mark.parametrize("finish", ["close", "abort", "drop"])
def test_buffered_writer_owns_bytes_until_committed_or_discarded(client, finish):
    payload = bytes(range(256)) * 4096
    references = sys.getrefcount(payload)
    writer = client.writer("parts", chunk=8 << 20)
    writer.write(payload)
    assert sys.getrefcount(payload) > references
    if finish == "drop":
        del writer
        gc.collect()
    else:
        getattr(writer, finish)()
    if finish == "close":
        assert client.read("parts") == payload
        client.delete("parts")
    else:
        assert not client.exists("parts")
    assert sys.getrefcount(payload) == references


@pytest.mark.parametrize("parts", [False, True])
@pytest.mark.parametrize("kind", [bytearray, list, memoryview])
def test_mutable_native_inputs_are_snapshotted(client, parts, kind):
    original = bytearray(range(256)) * 16
    data = kind(original)
    expected = bytes(data)
    writer = client.writer("snapshot") if parts else None
    if writer is None:
        client.write("snapshot", data)
    else:
        writer.write(data)
    data[0] = 99
    if writer is not None:
        writer.close()
    assert client.read("snapshot") == expected


@pytest.mark.parametrize("parts", [False, True])
def test_storage_keeps_temporary_bytes_and_empty_writes(client, parts):
    if parts:
        writer = client.writer("temporary")
        writer.write(b"")
        writer.write(bytes(range(256)) * 4096)
        gc.collect()
        writer.write(b"tail")
        writer.close()
        assert client.read("temporary") == bytes(range(256)) * 4096 + b"tail"
    else:
        client.write("temporary", bytes(range(256)) * 4096)
        gc.collect()
        assert client.read("temporary") == bytes(range(256)) * 4096
    client.write("empty", b"")
    assert client.read("empty") == b""


def test_failed_writes_release_input(client):
    payload = b"payload" * 4096
    references = sys.getrefcount(payload)
    client.write("exists", b"original")
    with pytest.raises(FileExistsError):
        client.write("exists", payload, if_not_exists=True)
    writer = client.writer("closed")
    writer.close()
    with pytest.raises(OSError, match="closed"):
        writer.write(payload)
    gc.collect()
    assert sys.getrefcount(payload) == references
    assert client.read("exists") == b"original"


@pytest.mark.parametrize("parts", [False, True])
def test_disk_writes_preserve_content_and_release_buffers(tmp_path, parts):
    client = _blitnoi.StorageClient(tmp_path.as_uri())
    payload = bytes(range(256)) * (4 * 1024 * 1024 // 256)
    references = sys.getrefcount(payload)
    if parts:
        writer = client.writer("disk", chunk=1 << 20)
        writer.write(payload)
        writer.write(b"tail")
        writer.close()
    else:
        client.write("disk", payload)
    gc.collect()
    assert (tmp_path / "disk").read_bytes() == payload + (b"tail" if parts else b"")
    assert sys.getrefcount(payload) == references
