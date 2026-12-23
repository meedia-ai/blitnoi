# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The storage layer of st.cache_data (docs/specs/speci_issue_5849.md, H1):
Blitnoï's local storage, in the form of Streamlit's, and the manager cached
functions get their storage from."""

import pytest

import blitnoi as bn
from blitnoi import _caching
from blitnoi._cache_storage import (
    CacheStorage,
    CacheStorageContext,
    CacheStorageError,
    CacheStorageKeyNotFoundError,
    CacheStorageManager,
)


@pytest.fixture(autouse=True)
def fresh():
    bn.cache_data.clear()
    yield
    bn.cache_data.clear()


def local(persist=None, **kwargs):
    return _caching._LocalCacheStorageManager().create(
        CacheStorageContext("fk", "mod.f", persist=persist, **kwargs)
    )


def test_the_local_storage_keeps_bytes():
    storage = local()
    storage.set("k", b"v")

    assert storage.get("k") == b"v"
    assert storage.has("k")
    storage.delete("k")
    assert not storage.has("k")
    with pytest.raises(CacheStorageKeyNotFoundError):
        storage.get("k")


def test_max_entries_drops_the_least_recently_used():
    storage = local(max_entries=2)
    storage.set("a", b"1")
    storage.set("b", b"2")
    storage.get("a")

    storage.set("c", b"3")

    assert storage.has("a")
    assert not storage.has("b")


def test_disk_entries_outlive_memory(tmp_path, monkeypatch):
    monkeypatch.setattr(_caching, "_disk_cache_dir", lambda: str(tmp_path))
    local("disk").set("k", b"v")

    assert local("disk").get("k") == b"v"
    assert (tmp_path / "fk-k.memo").read_bytes() == b"v"


def test_unreadable_files_are_storage_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(_caching, "_disk_cache_dir", lambda: str(tmp_path))
    (tmp_path / "fk-k.memo").mkdir()

    with pytest.raises(CacheStorageError, match="Unable to read from cache"):
        local("disk").get("k")


class DictStorage(CacheStorage):
    def __init__(self):
        self.values = {}
        self.closed = False

    def get(self, key):
        try:
            return self.values[key]
        except KeyError:
            raise CacheStorageKeyNotFoundError(key) from None

    def set(self, key, value):
        self.values[key] = value

    def delete(self, key):
        self.values.pop(key, None)

    def clear(self):
        self.values.clear()

    def close(self):
        self.closed = True


class RecordingManager(CacheStorageManager):
    def __init__(self):
        self.contexts = []
        self.storages = []
        self.checked = []
        self.cleared = False

    def create(self, context):
        self.contexts.append(context)
        self.storages.append(DictStorage())
        return self.storages[-1]

    def clear_all(self):
        self.cleared = True

    def check_context(self, context):
        self.checked.append(context)


def test_cached_functions_get_their_storage_from_the_manager(monkeypatch):
    manager = RecordingManager()
    monkeypatch.setattr(_caching, "_storage_manager", manager)
    calls = []

    @bn.cache_data(ttl=60, max_entries=5)
    def double(x):
        calls.append(x)
        return 2 * x

    assert double(3) == 6
    assert double(3) == 6
    assert calls == [3]
    # The lists pylint sees empty are filled by the calls.
    # pylint: disable-next=unbalanced-tuple-unpacking
    [context] = manager.contexts
    assert (context.ttl_seconds, context.max_entries, context.persist) == (60, 5, None)
    assert context.function_display_name.endswith("double")
    # pylint: disable-next=unbalanced-tuple-unpacking
    [checked] = manager.checked
    assert (checked.function_key, checked.function_display_name) == (
        "DUMMY_KEY",
        "double",
    )
    # pylint: disable-next=unbalanced-tuple-unpacking
    [storage] = manager.storages
    assert len(storage.values) == 1
    assert all(isinstance(value, bytes) for value in storage.values.values())

    bn.cache_data.clear()

    assert manager.cleared
    assert storage.closed
    assert not storage.values


def test_the_persist_warning_comes_from_the_local_storage(caplog):
    @bn.cache_data(ttl=60, persist="disk")
    def load():
        return 1

    assert "The cached function 'load' has a TTL that will be ignored." in caplog.text
