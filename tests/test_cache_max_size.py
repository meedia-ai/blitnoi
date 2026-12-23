# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Parts adapted from Streamlit's
# `lib/tests/streamlit/runtime/caching/ttl_cache_test.py` for Blitnoï.
"""Streamlit 1.67's caching changes: `st.cache_data(max_size=...)`, the
size-aware `TTLCache` and its eviction reports, `server.maxCacheDataSize`
checked when the config loads and applied when the server starts, and
`clear()` going on after a storage error. After Streamlit's
`cache_data_api_test.py`, `ttl_cache_test.py`, `ttl_cleanup_cache_test.py`,
`in_memory_cache_storage_wrapper_test.py` and `config_test.py`."""

# pylint: disable=disallowed-name  # Streamlit's tests name their function `foo`.

from __future__ import annotations

import inspect
import math
from unittest.mock import patch

import numpy as np
import pytest

import blitnoi as st
from blitnoi import _caching, _config, _global_cache_budget
from blitnoi._cache_storage import (
    CacheStorage,
    CacheStorageContext,
    CacheStorageKeyNotFoundError,
    CacheStorageManager,
)
from blitnoi._caching import TTLCache, TTLCleanupCache
from blitnoi._global_cache_budget import GlobalCacheBudget
from blitnoi.errors import StreamlitAPIException


@pytest.fixture(autouse=True)
def empty_caches():
    st.cache_data.clear()
    st.cache_resource.clear()
    yield
    st.cache_data.clear()
    st.cache_resource.clear()


# st.cache_data(max_size=...)


def test_max_size_follows_max_entries_in_the_signature():
    parameters = list(inspect.signature(st.cache_data.__call__).parameters)
    assert parameters[parameters.index("max_entries") + 1] == "max_size"
    assert (
        inspect.signature(st.cache_data.__call__).parameters["max_size"].default is None
    )


def test_max_size_evicts_by_serialized_bytes():
    """A per-function byte limit evicts entries by serialized size."""
    executions: dict[str, int] = {}

    @st.cache_data(max_size="1MiB")
    def foo(key: str) -> bytes:
        executions[key] = executions.get(key, 0) + 1
        return bytes(400_000)

    foo("a")
    foo("b")
    foo("a")
    foo("c")
    foo("a")
    foo("b")

    assert executions == {"a": 1, "b": 2, "c": 1}


def test_oversized_value_remains_cached():
    """A single value larger than max_size remains cached."""
    executions = 0

    @st.cache_data(max_size=1)
    def foo() -> bytes:
        nonlocal executions
        executions += 1
        return bytes(100)

    assert foo() == bytes(100)
    assert foo() == bytes(100)
    assert executions == 1


def test_numpy_integer_max_size():
    """A NumPy integer is accepted as a max_size byte count."""

    @st.cache_data(max_size=np.int64(1024))
    def foo() -> int:
        return 1

    assert foo() == 1


def test_cache_recreated_when_max_size_changes():
    """A changed max_size replaces the previous function cache."""

    def make(max_size):
        @st.cache_data(max_size=max_size)
        def foo() -> int:
            return 1

        return foo

    first = make(100)
    first()
    [cache] = _caching._data_caches.all()
    make(200)()
    [replacement] = _caching._data_caches.all()

    assert replacement is not cache
    assert cache._active is False
    assert (cache.max_size_bytes, replacement.max_size_bytes) == (100, 200)


class _RecordingStorage(CacheStorage):
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}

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


class _RecordingMaxSizeStorageManager(CacheStorageManager):
    def __init__(self) -> None:
        self.checked_contexts: list[CacheStorageContext] = []
        self.created_contexts: list[CacheStorageContext] = []

    def create(self, context):
        self.created_contexts.append(context)
        return _RecordingStorage()

    def clear_all(self):
        raise NotImplementedError

    def check_context(self, context):
        self.checked_contexts.append(context)


def test_max_size_is_propagated_to_custom_storage_manager(monkeypatch):
    """Custom storage managers receive the parsed limit during validation and use."""
    manager = _RecordingMaxSizeStorageManager()
    monkeypatch.setattr(_caching, "_storage_manager", manager)
    executions = 0

    @st.cache_data(max_entries=7, max_size="2KiB")
    def foo() -> int:
        nonlocal executions
        executions += 1
        return executions

    assert foo() == 1
    assert foo() == 1

    # pylint: disable-next=unbalanced-tuple-unpacking
    [checked_context] = manager.checked_contexts
    assert checked_context.function_key == "DUMMY_KEY"
    assert checked_context.function_display_name == "foo"
    assert checked_context.max_entries == 7
    assert checked_context.max_size_bytes == 2048

    # pylint: disable-next=unbalanced-tuple-unpacking
    [created_context] = manager.created_contexts
    assert created_context.function_key != "DUMMY_KEY"
    assert created_context.function_display_name.endswith(".foo")
    assert created_context.max_entries == 7
    assert created_context.max_size_bytes == 2048
    assert executions == 1


@pytest.mark.parametrize("max_size", [True, 0, -1, "10", "10XB", 1.5])
def test_invalid_max_size_fails_at_decoration(max_size):
    """Invalid max_size values fail when the decorator is created."""
    with pytest.raises(StreamlitAPIException):

        @st.cache_data(max_size=max_size)
        def foo() -> int:
            return 1


def test_max_size_is_per_session_with_session_scope():
    from blitnoi._state import RunContext, SessionState, set_current

    executions = []

    @st.cache_data(max_size=150, scope="session")
    def foo(key: str) -> bytes:
        executions.append(key)
        return bytes(100)

    for session in ("one", "two", "one", "two"):
        set_current(RunContext(SessionState(), "page", session_id=session))
        try:
            foo("a")
        finally:
            set_current(None)

    # Each session keeps its own entry within its own limit.
    assert executions == ["a", "a"]
    _caching.clear_session("one")
    _caching.clear_session("two")


def test_byte_eviction_keeps_the_entry_on_disk(tmp_path, monkeypatch):
    """With persist="disk", only the copy in memory goes: the next read finds
    the file again."""
    monkeypatch.setattr(_caching, "_disk_cache_dir", lambda: str(tmp_path))
    storage = _caching._LocalCacheStorage(
        CacheStorageContext("fk", "mod.f", persist="disk", max_size_bytes=3)
    )
    storage.set("a", b"aa")
    storage.set("b", b"bb")

    assert "a" not in storage._memory._mem_cache
    with patch.object(storage._disk, "get", wraps=storage._disk.get) as disk_get:
        assert storage.get("a") == b"aa"
        disk_get.assert_called_once_with("a")
    storage.close()


def test_oversized_entry_is_retained_and_warns_once():
    """A lone oversized entry is retained and warns only once."""
    storage = _caching._LocalCacheStorage(
        CacheStorageContext("func-key", "func-display-name", max_size_bytes=2)
    )

    with patch.object(_caching._LOGGER, "warning") as warning:
        storage.set("sensitive-cache-key", b"sensitive-cached-value")
        storage.set("second", b"larger")

    with pytest.raises(CacheStorageKeyNotFoundError):
        storage.get("sensitive-cache-key")
    assert storage.get("second") == b"larger"
    warning.assert_called_once_with(
        "A cached result is larger than the st.cache_data size limit and "
        "was stored anyway. Function %r produced %s serialized bytes, "
        "exceeding %s.",
        "func-display-name",
        len(b"sensitive-cached-value"),
        "max_size (2 bytes)",
    )
    warning_message = warning.call_args.args[0] % warning.call_args.args[1:]
    assert "sensitive-cache-key" not in warning_message
    storage.close()


def test_max_size_and_max_entries_are_both_enforced():
    storage = _caching._LocalCacheStorage(
        CacheStorageContext("fk", "mod.f", max_entries=2, max_size_bytes=3)
    )
    for key in "abc":
        storage.set(key, key.encode())
    assert not storage.has("a")
    storage.set("d", b"dd")
    # 4 bytes do not fit in 3: the least recently used goes.
    assert [storage.has(key) for key in "bcd"] == [False, True, True]
    storage.close()


# clear() and clear_all() go on after a storage error.


def _budgeted(monkeypatch, budget):
    monkeypatch.setattr(_global_cache_budget, "get_global_cache_budget", lambda: budget)


def _caches(*names, scope="global"):
    return [
        _caching._data_caches.get(
            name,
            scope,
            lambda _cache: True,
            lambda name=name: _caching._DataCache(
                None, None, None, name, display_name=name
            ),
        )
        for name in names
    ]


def test_cache_drop_paths_unregister_global_budget_storage(monkeypatch):
    """Replacement, session clear, and clear-all remove accounted bytes."""
    budget = GlobalCacheBudget(max_bytes=1_000_000)
    _budgeted(monkeypatch, budget)
    [original] = _caches("replace")
    original.write_result("value", 1, [])
    assert budget.total_bytes > 0

    replacement = _caching._data_caches.get(
        "replace",
        "global",
        lambda _cache: False,
        lambda: _caching._DataCache(None, None, None, "replace", max_size_bytes=1024),
    )
    assert budget.total_bytes == 0
    replacement.write_result("value", 2, [])
    assert budget.total_bytes > 0

    monkeypatch.setattr(_caching, "_session_id", lambda: "session")
    [session_cache] = _caches("session", scope="session")
    session_cache.write_result("value", 3, [])
    before_session_clear = budget.total_bytes
    _caching.clear_session("session")
    assert 0 < budget.total_bytes < before_session_clear

    st.cache_data.clear()
    assert budget.total_bytes == 0


def test_session_clear_continues_cleanup_after_cache_clear_error(monkeypatch):
    """A failed cache clear does not leak any session storage registrations."""
    budget = GlobalCacheBudget(max_bytes=1_000_000)
    _budgeted(monkeypatch, budget)
    monkeypatch.setattr(_caching, "_session_id", lambda: "session")
    first, second = _caches("first", "second", scope="session")
    first.write_result("value", 1, [])
    second.write_result("value", 2, [])

    with (
        patch.object(first, "clear", side_effect=RuntimeError("clear failed")),
        patch.object(
            first._storage, "close", wraps=first._storage.close
        ) as first_close,
        patch.object(
            second._storage, "close", wraps=second._storage.close
        ) as second_close,
        pytest.raises(RuntimeError, match="clear failed"),
    ):
        _caching.clear_session("session")

    first_close.assert_called_once()
    second_close.assert_called_once()
    assert budget.total_bytes == 0


def test_clear_all_continues_cleanup_after_manager_error(monkeypatch):
    """A failed manager clear still closes caches and detaches the registry."""
    budget = GlobalCacheBudget(max_bytes=1_000_000)
    _budgeted(monkeypatch, budget)
    first, second = _caches("first", "second")
    first.write_result("value", 1, [])
    second.write_result("value", 2, [])

    with (
        patch.object(
            _caching._storage_manager,
            "clear_all",
            side_effect=RuntimeError("manager failed"),
        ),
        patch.object(
            first._storage, "close", wraps=first._storage.close
        ) as first_close,
        patch.object(
            second._storage, "close", wraps=second._storage.close
        ) as second_close,
        pytest.raises(RuntimeError, match="manager failed"),
    ):
        st.cache_data.clear()

    [replacement] = _caches("first")

    first_close.assert_called_once()
    second_close.assert_called_once()
    assert replacement is not first
    assert budget.total_bytes == 0


def test_clear_all_continues_cleanup_after_storage_close_error(monkeypatch):
    """A failed storage close does not skip later storage cleanup."""
    budget = GlobalCacheBudget(max_bytes=1_000_000)
    _budgeted(monkeypatch, budget)
    first, second = _caches("first", "second")
    first.write_result("value", 1, [])
    second.write_result("value", 2, [])
    original_first_close = first._storage.close

    def fail_after_first_close() -> None:
        original_first_close()
        raise RuntimeError("close failed")

    with (
        patch.object(first._storage, "close", side_effect=fail_after_first_close),
        patch.object(
            second._storage, "close", wraps=second._storage.close
        ) as second_close,
        pytest.raises(RuntimeError, match="close failed"),
    ):
        st.cache_data.clear()

    second_close.assert_called_once()
    assert budget.total_bytes == 0
    assert _caching._data_caches.all() == []


# server.maxCacheDataSize


@pytest.fixture
def config_files(tmp_path, monkeypatch):
    """Writes `.streamlit/config.toml` next to a script, and loads it."""
    script = tmp_path / "app.py"
    script.write_text("", encoding="utf-8")

    def load(toml: str) -> None:
        (tmp_path / ".streamlit").mkdir(exist_ok=True)
        (tmp_path / ".streamlit" / "config.toml").write_text(toml, encoding="utf-8")
        _config.load(str(script), {})

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # Windows
    monkeypatch.chdir(tmp_path)
    yield load
    (tmp_path / ".streamlit" / "config.toml").unlink(missing_ok=True)
    _config.load(None, {})


def test_max_cache_data_size_is_off_by_default(config_files):
    config_files("")
    assert _config.get_option("server.maxCacheDataSize") is None


@pytest.mark.parametrize("value", ["0", '"0"', '"2gb"', '"500 MiB"'])
def test_max_cache_data_size_accepts_a_size_or_the_disable_sentinel(
    config_files, value
):
    config_files(f"[server]\nmaxCacheDataSize = {value}\n")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("500", r"`server\.maxCacheDataSize` requires"),
        ('"0gb"', "without a unit"),
        ('"lots"', "positive binary-unit"),
    ],
)
def test_a_wrong_max_cache_data_size_is_a_config_error(config_files, value, message):
    with pytest.raises(RuntimeError, match=message) as error:
        config_files(f"[server]\nmaxCacheDataSize = {value}\n")
    assert error.value.__cause__.error_id == "config-max-cache-data-size-invalid"


def test_the_budget_is_applied_when_the_server_starts(config_files, monkeypatch):
    budget = GlobalCacheBudget(max_bytes=None)
    monkeypatch.setattr(
        _global_cache_budget._GLOBAL_CACHE_BUDGET_HOLDER, "budget", budget
    )
    config_files('[server]\nmaxCacheDataSize = "1KiB"\n')

    # AppTest leaves it off, as Streamlit's does.
    _caching.configure_storage(budget=False)
    assert budget.max_bytes is None
    _caching.configure_storage()
    assert budget.max_bytes == 1024

    executions = []

    @st.cache_data
    def load(key: str) -> bytes:
        executions.append(key)
        return bytes(400)

    for key in "abcab":
        load(key)
    # 3 entries of ~400 pickled bytes do not fit in 1 KiB: "a" went first.
    assert executions == ["a", "b", "c", "a", "b"]
    budget.reconfigure(None)


# TTLCache and TTLCleanupCache, as Streamlit 1.67's.


class _FakeClock:
    """A controllable timer that returns whatever time we set."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def test_total_size_configuration_requires_limit_and_size_function() -> None:
    """Size tracking requires both its independent limit and measurement function."""
    with pytest.raises(ValueError, match="must be provided together"):
        TTLCache(maxsize=5, ttl=42, max_total_size=10)
    with pytest.raises(ValueError, match="must be provided together"):
        TTLCache(maxsize=5, ttl=42, getsizeof=len)


def test_currsize_reflects_non_expired_entries() -> None:
    """``currsize`` counts only live entries without reaping expired entries."""
    clock = _FakeClock()
    cache = TTLCache(maxsize=10, ttl=10, timer=clock)

    cache["a"] = 1
    clock.now = 5
    cache["b"] = 2
    assert cache.currsize == 2
    assert cache.curr_total_size is None
    assert cache._sizes is None

    clock.now = 12
    assert cache.currsize == 1
    assert set(cache._data) == {"a", "b"}


def test_curr_total_size_reflects_live_entries_without_reaping() -> None:
    """Size properties exclude expired entries without removing them."""
    clock = _FakeClock()
    cache = TTLCache(
        maxsize=10,
        max_total_size=100,
        ttl=10,
        timer=clock,
        getsizeof=len,
    )

    cache["a"] = b"aa"
    clock.now = 5
    cache["b"] = b"bbb"

    clock.now = 12
    assert cache.currsize == 1
    assert cache.curr_total_size == 3
    assert set(cache._data) == {"a", "b"}
    assert cache._curr_total_size == 5


def test_byte_sizing_evicts_lru_and_tracks_current_size() -> None:
    """Byte sizing evicts the LRU entry and maintains the current size."""
    cache = TTLCache(
        maxsize=math.inf,
        max_total_size=6,
        ttl=100,
        timer=_FakeClock(),
        getsizeof=len,
    )
    cache["a"] = b"aa"
    cache["b"] = b"bbb"
    assert cache.currsize == 2
    assert cache.curr_total_size == 5
    assert repr(cache) == (
        "TTLCache(maxsize=inf, ttl=100, currsize=2, "
        "max_total_size=6, curr_total_size=5)"
    )

    assert cache["a"] == b"aa"
    cache["c"] = b"cc"

    assert "b" not in cache
    assert set(cache) == {"a", "c"}
    assert cache.currsize == 2
    assert cache.curr_total_size == 4


def test_byte_sizing_and_count_limit_are_both_enforced() -> None:
    """Byte and entry-count limits are enforced together."""
    cache = TTLCache(
        maxsize=2,
        max_total_size=3,
        ttl=100,
        timer=_FakeClock(),
        getsizeof=len,
    )
    cache["a"] = b"a"
    cache["b"] = b"b"
    cache["c"] = b"c"

    assert set(cache) == {"b", "c"}
    assert cache.currsize == 2
    assert cache.curr_total_size == 2

    # Replacing an existing key doesn't exceed the entry limit, but its larger
    # value exceeds the byte limit and therefore evicts the other LRU entry.
    cache["c"] = b"ccc"

    assert set(cache) == {"c"}
    assert cache["c"] == b"ccc"
    assert cache.currsize == 1
    assert cache.curr_total_size == 3


def test_byte_sizing_retains_one_oversized_entry() -> None:
    """A lone value larger than the byte limit remains cached."""
    cache = TTLCache(
        maxsize=math.inf,
        max_total_size=3,
        ttl=100,
        timer=_FakeClock(),
        getsizeof=len,
    )
    cache["small"] = b"aa"
    cache["large"] = b"oversized"

    assert list(cache.items()) == [("large", b"oversized")]
    assert cache.currsize == 1
    assert cache.curr_total_size == len(b"oversized")


def test_byte_size_is_updated_by_all_removal_paths() -> None:
    """Every removal path updates byte size and invokes the callback."""
    clock = _FakeClock()
    removed: list[str] = []
    cache = TTLCache(
        maxsize=math.inf,
        max_total_size=100,
        ttl=10,
        timer=clock,
        getsizeof=len,
        on_remove=lambda key, _value: removed.append(key),
    )
    cache["a"] = b"aaaa"
    cache["b"] = b"bb"
    cache["a"] = b"a"
    assert cache.currsize == 2
    assert cache.curr_total_size == 3
    assert removed == ["a"]

    assert cache.pop("b") == b"bb"
    assert cache.currsize == 1
    assert cache.curr_total_size == 1
    clock.now = 10
    assert cache.currsize == 0
    assert cache.curr_total_size == 0
    assert removed == ["a", "b"]
    assert "a" in cache._data
    assert cache._curr_total_size == 1
    assert cache.expire() == [("a", b"a")]
    assert cache._curr_total_size == 0
    assert removed == ["a", "b", "a"]

    cache["c"] = b"ccc"
    del cache["c"]
    cache["d"] = b"dddd"
    cache.clear()
    assert cache.currsize == 0
    assert cache.curr_total_size == 0
    assert removed[-2:] == ["c", "d"]


def _recording_cache(
    *,
    clock: _FakeClock,
    maxsize: float = math.inf,
    ttl: float = math.inf,
    max_total_size: float | None = None,
) -> tuple[TTLCache, list[tuple[str, int]]]:
    evictions: list[tuple[str, int]] = []
    cache = TTLCache(
        maxsize=maxsize,
        ttl=ttl,
        timer=clock,
        max_total_size=max_total_size,
        getsizeof=None if max_total_size is None else len,
        on_evict=lambda reason, count: evictions.append((reason, count)),
    )
    return cache, evictions


def test_on_evict_reports_expired_entries_when_reaped() -> None:
    """Expired entries are reported once, as a batch, when they are reaped."""
    clock = _FakeClock()
    cache, evictions = _recording_cache(clock=clock, ttl=10)
    cache["a"] = b"a"
    cache["b"] = b"b"

    clock.now = 11
    assert "a" not in cache
    # Reads treat expired entries as absent without reaping them.
    assert evictions == []

    cache["c"] = b"c"
    assert evictions == [("ttl", 2)]


def test_on_evict_reports_max_entries_evictions() -> None:
    """Each least-recently-used entry dropped to honor maxsize is reported."""
    cache, evictions = _recording_cache(clock=_FakeClock(), maxsize=2)
    cache["a"] = b"a"
    cache["b"] = b"b"
    cache["a"] = b"A"
    assert evictions == []

    cache["c"] = b"c"
    assert evictions == [("max_entries", 1)]
    assert list(cache) == ["a", "c"]


def test_on_evict_reports_max_size_evictions() -> None:
    """Entries dropped to honor max_total_size are reported as max_size."""
    cache, evictions = _recording_cache(clock=_FakeClock(), max_total_size=4)
    cache["a"] = b"aa"
    cache["b"] = b"bb"
    cache["c"] = b"cccc"

    assert evictions == [("max_size", 1), ("max_size", 1)]
    assert list(cache) == ["c"]


def test_on_evict_ignores_explicit_removals() -> None:
    """del, pop, popitem, and clear are explicit and are not reported."""
    cache, evictions = _recording_cache(clock=_FakeClock())
    for key in "abcd":
        cache[key] = key.encode()

    del cache["a"]
    cache.pop("b")
    cache.popitem()
    cache.clear()

    assert evictions == []
    assert len(cache) == 0


def test_cleanup_cache_inspection_does_not_fire_release_hooks():
    """Properties stay side-effect free, while len() reaps expired entries."""
    released_items = []
    # ttl=0 means the entry is expired the moment it is written.
    cache = TTLCleanupCache(
        maxsize=500, ttl=0, timer=lambda: 0, on_release=released_items.append
    )
    cache[0] = 10

    assert repr(cache) == "TTLCleanupCache(maxsize=500, ttl=0, currsize=1)"
    assert cache.currsize == 0
    assert cache.curr_total_size is None
    assert released_items == []

    assert len(cache) == 0
    assert released_items == [10]


def test_cleanup_cache_forwards_on_evict():
    """Automatic evictions are reported; release-hook clears are not."""
    evictions: list[tuple[str, int]] = []
    cache = TTLCleanupCache(
        maxsize=1,
        ttl=math.inf,
        timer=lambda: 0,
        on_release=lambda _: None,
        on_evict=lambda reason, count: evictions.append((reason, count)),
    )

    cache[0] = 10
    cache[1] = 11
    cache.clear()

    assert evictions == [("max_entries", 1)]


def test_capacity_eviction_reported_when_release_raises():
    """The eviction is reported before the release hook, which runs once."""
    evictions: list[tuple[str, int]] = []
    released_items: list[int] = []

    def on_release(item: int) -> None:
        released_items.append(item)
        raise RuntimeError("cleanup failed")

    cache = TTLCleanupCache(
        maxsize=1,
        ttl=math.inf,
        timer=lambda: 0,
        on_release=on_release,
        on_evict=lambda reason, count: evictions.append((reason, count)),
    )

    cache[0] = 10
    with pytest.raises(RuntimeError, match="cleanup failed"):
        cache[1] = 11

    assert evictions == [("max_entries", 1)]
    assert released_items == [10]
    assert 0 not in cache
