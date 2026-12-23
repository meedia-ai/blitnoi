# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Object-cache buffer lifetimes and byte compatibility without a server."""

import gc
import sys
import uuid

import pytest

from blitnoi import _blitnoi


@pytest.fixture
def store():
    cache = _blitnoi.ObjectCacheStore(
        f"memory://object-cache-buffers-{uuid.uuid4().hex}", "cache/", 5.0
    )
    yield cache
    # The memory fixture has no ETags for repeated conditional generation
    # increments; remove all generations directly during cleanup.
    raw = _blitnoi.StorageClient(cache.location)
    for path in raw.list("cache/"):
        raw.delete(path)
    gc.collect()


def test_writes_share_immutable_payload_and_release_replaced_entries(store):
    payload = bytes(range(256)) * 4096
    references = sys.getrefcount(payload)
    store.store("function", "one", payload, 0)
    store.store("function", "two", payload, 0)
    assert sys.getrefcount(payload) == references + 2
    value, _, generations = store.fetch("function", "one", 0)
    assert type(value) is bytes
    assert value == payload
    assert generations == ("0", "0")
    store.store("function", "one", b"replacement", 0)
    assert sys.getrefcount(payload) == references + 1
    store.delete("function", "two")
    assert sys.getrefcount(payload) == references
    del payload
    gc.collect()
    assert value == bytes(range(256)) * 4096


@pytest.mark.parametrize("namespace", [False, True])
def test_clear_releases_buffers_and_old_generation_writes_stay_invisible(
    store, namespace
):
    payload = b"cached" * 4096
    references = sys.getrefcount(payload)
    _, _, old = store.fetch("function", "key", 0)
    store.store("function", "key", payload, 0, old)
    assert sys.getrefcount(payload) == references + 1
    assert (store.clear_all() if namespace else store.clear("function")) == 1
    assert sys.getrefcount(payload) == references
    _, _, current = store.fetch("function", "key", 0)
    assert current == (("1", "0") if namespace else ("0", "1"))
    # An in-flight computation may finish after a clear. It retains its
    # input safely, but cannot replace the entry of the new generation.
    store.store("function", "key", payload, 0, old)
    assert store.fetch("function", "key", 0)[0] is None
    store.store("function", "key", b"current", 0, current)
    assert store.fetch("function", "key", 0)[0] == b"current"
    # Clear normally leaves late writes to lifecycle rules. Remove this
    # old-generation test object explicitly before checking its ownership.
    raw = _blitnoi.StorageClient(store.location)
    raw.delete("cache/0/function/0/key")
    assert sys.getrefcount(payload) == references


def test_empty_values_differ_from_misses_and_temporary_payloads_survive(store):
    assert store.fetch("function", "missing", 0) == (None, None, ("0", "0"))
    store.store("function", "empty", b"", 0)
    assert store.fetch("function", "empty", 0)[0] == b""
    store.store("function", "temporary", bytes(range(256)) * 4096, 0)
    gc.collect()
    assert store.fetch("function", "temporary", 0)[0] == bytes(range(256)) * 4096


def test_reads_preserve_order_of_fragmented_storage_buffers(store):
    raw = _blitnoi.StorageClient(store.location)
    writer = raw.writer("cache/0/function/0/key", chunk=1024)
    first = bytes(range(256)) * 32
    second = b"tail" * 1000
    writer.write(first)
    writer.write(second)
    writer.close()
    value, _, _ = store.fetch("function", "key", 0)
    store.delete("function", "key")
    assert value == first + second


@pytest.mark.parametrize("value", [bytearray(b"x"), memoryview(b"x"), [120]])
def test_store_preserves_bytes_only_contract(store, value):
    with pytest.raises(TypeError):
        store.store("function", "key", value, 0)


def test_store_preserves_bytes_subclass_content(store):
    class Payload(bytes):
        def __bytes__(self):
            raise AssertionError("The native store reads the original bytes")

    store.store("function", "key", Payload(b"subclass"), 0)
    assert store.fetch("function", "key", 0)[0] == b"subclass"


def test_failed_store_releases_payload(tmp_path):
    cache = _blitnoi.ObjectCacheStore(tmp_path.as_uri(), "cache/", 5.0)
    # A file where the backend needs a directory makes the write fail.
    (tmp_path / "cache").write_bytes(b"blocked")
    payload = b"payload" * 4096
    references = sys.getrefcount(payload)
    with pytest.raises(ConnectionError, match="Writing"):
        cache.store("function", "key", payload, 0, ("0", "0"))
    gc.collect()
    assert sys.getrefcount(payload) == references
