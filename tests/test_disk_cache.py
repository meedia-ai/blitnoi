# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`st.cache_data(persist="disk")`: values in ~/.streamlit/cache, as in
Streamlit, which outlive the process."""

import logging
import sys

import pytest

import blitnoi as bn
from blitnoi import _caching


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows
    yield tmp_path
    _caching._data_caches.clear_all()


def cache_files(home):
    cache_dir = home / ".streamlit" / "cache"
    return (
        sorted(path.name for path in cache_dir.iterdir()) if cache_dir.is_dir() else []
    )


def test_values_outlive_the_memory_cache(home, monkeypatch):
    calls = []

    @bn.cache_data(persist="disk")
    def square(x):
        calls.append(x)
        return x * x

    assert square(3) == 9
    files = cache_files(home)
    assert len(files) == 1
    assert files[0].endswith(".memo")
    # As after a restart: the memory caches are gone, the file is read.
    monkeypatch.setattr(_caching._data_caches, "_caches", {})
    assert square(3) == 9
    assert calls == [3]


@pytest.mark.skipif(sys.platform == "win32", reason="chmod")
def test_a_file_that_cannot_be_written_fails_with_the_storage_error(home):
    cache_dir = home / ".streamlit" / "cache"
    cache_dir.mkdir(parents=True)
    cache_dir.chmod(0o500)

    @bn.cache_data(persist="disk")
    def value():
        return 1

    try:
        with pytest.raises(_caching.CacheStorageError, match="Unable to write"):
            value()
    finally:
        cache_dir.chmod(0o700)
    assert cache_files(home) == []


@pytest.mark.skipif(sys.platform == "win32", reason="chmod")
def test_a_folder_that_cannot_be_made_fails_as_it_is(home):
    # No cache folder, and none can be made: the value is not found, then
    # cannot be written.
    streamlit_dir = home / ".streamlit"
    streamlit_dir.mkdir()
    streamlit_dir.chmod(0o500)

    @bn.cache_data(persist="disk")
    def value():
        return 1

    try:
        with pytest.raises(PermissionError):
            value()
    finally:
        streamlit_dir.chmod(0o700)


def test_true_persists_like_disk(home):
    @bn.cache_data(persist=True)
    def value():
        return "kept"

    value()
    assert len(cache_files(home)) == 1


def test_values_in_memory_only_are_not_written(home):
    @bn.cache_data
    def value():
        return 1

    value()
    assert cache_files(home) == []


def test_clearing_a_function_removes_its_files_only(home):
    @bn.cache_data(persist="disk")
    def first(x):
        return x

    @bn.cache_data(persist="disk")
    def second(x):
        return x

    first(1)
    first(2)
    second(1)
    first.clear()
    assert len(cache_files(home)) == 1
    bn.cache_data.clear()
    assert cache_files(home) == []


def test_ttls_of_persisted_caches_are_ignored(home, caplog):
    with caplog.at_level(logging.WARNING, logger="blitnoi._caching"):

        @bn.cache_data(persist="disk", ttl=60)
        def value():
            return 1

    assert "The cached function 'value' has a TTL that will be ignored" in caplog.text


def test_invalid_persist_values_are_rejected():
    with pytest.raises(bn.errors.StreamlitAPIException):
        bn.cache_data(persist="memory")
