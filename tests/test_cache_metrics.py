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
# `lib/tests/streamlit/runtime/caching/cache_metrics_test.py` for Blitnoï.
"""The metrics of the cached functions that `/_stcore/metrics` serves under
Streamlit 1.68's names: lookups, compute and wait durations, evictions and
background refreshes, after Streamlit's `cache_metrics_test.py`."""

from __future__ import annotations

import asyncio
import contextvars
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

import blitnoi as st
from blitnoi import _cache_metrics, _caching, _global_cache_budget, _observability
from blitnoi._cache_metrics import (
    COMPUTE_DURATION_BUCKETS,
    CacheMetrics,
    FunctionCacheMetrics,
)
from blitnoi._global_cache_budget import GlobalCacheBudget

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

CACHE_DECORATORS: list[tuple[str, Any]] = [
    ("cache_data", st.cache_data),
    ("cache_resource", st.cache_resource),
]


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[CacheMetrics]:
    """A fresh metrics registry for each test."""
    fresh_registry = CacheMetrics()
    monkeypatch.setattr(_cache_metrics, "_cache_metrics", fresh_registry)
    st.cache_data.clear()
    st.cache_resource.clear()
    yield fresh_registry
    st.cache_data.clear()
    st.cache_resource.clear()


@pytest.fixture
def timer(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The caches' clock, which a test moves."""
    now = [0.0]
    monkeypatch.setattr(_caching, "_TIMER", lambda: now[0])
    return now


def _snapshot(registry: CacheMetrics, display_name: str) -> Any:
    for snapshot in registry.snapshot():
        if snapshot[1] == display_name:
            return snapshot
    raise AssertionError(f"No metrics for {display_name}")


def _cache_label(func: Any) -> str:
    return func._metrics.labels["cache"]


def _lookups(registry: CacheMetrics, func: Any) -> dict[str, int]:
    _, _, hits, misses, *_ = _snapshot(registry, _cache_label(func))
    return {"hit": hits, "miss": misses}


def _evictions(registry: CacheMetrics, display_name: str) -> dict[str, int]:
    return dict(_snapshot(registry, display_name)[6])


def _histogram(registry: CacheMetrics, func: Any, trigger: str = "miss") -> Any:
    for name, buckets, total, count in _snapshot(registry, _cache_label(func))[4]:
        if name == trigger:
            return buckets, total, count
    raise AssertionError(f"No {trigger} histogram for {_cache_label(func)}")


def _wait_histogram(registry: CacheMetrics, func: Any) -> Any:
    """The wait histogram's cumulative buckets, sum and count."""
    return _snapshot(registry, _cache_label(func))[5]


def _histogram_triggers(registry: CacheMetrics, func: Any) -> set[str]:
    return {name for name, *_ in _snapshot(registry, _cache_label(func))[4]}


def _refreshes(registry: CacheMetrics, func: Any) -> dict[str, int]:
    return dict(_snapshot(registry, _cache_label(func))[7])


def _run_refreshes_inline() -> Any:
    """Background refreshes run as they are submitted."""

    def submit(task: Callable[[], None]) -> bool:
        # In a context of its own, as the worker thread it stands for: what
        # the refresh sets for its run must not outlive it in the test's.
        contextvars.copy_context().run(task)
        return True

    return patch.object(_caching._background_refreshes, "submit", side_effect=submit)


def _wait_for(condition: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("Timed out waiting for condition")
        time.sleep(0.01)


def _patch_yield_point(yield_point: Callable[[], None]) -> Any:
    """What a caller blocked on a compute lock calls while it waits, as
    Streamlit's tests patch `get_run_yield_check`."""
    return patch.object(_caching._blitnoi, "yield_point", yield_point)


@pytest.mark.usefixtures("registry")
@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_labels_match_cache_memory_bytes(name: str, decorator: Callable) -> None:
    """The ``cache_type`` and ``cache`` labels join with ``cache_memory_bytes``."""

    @decorator
    def load() -> int:
        return 1

    assert load._metrics.labels == {
        "cache_type": f"st_{name}",
        "cache": load._display_name,
    }


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_sync_hit_and_miss_counted_once_per_call(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """The first call is a miss; repeat calls with the same arguments are hits."""

    @decorator
    def load(x: int) -> int:
        return x

    load(1)
    load(1)
    load(1)
    load(2)

    assert _lookups(registry, load) == {"hit": 2, "miss": 2}


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_async_hit_and_miss_counted_once_per_call(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """Coroutine functions count one lookup per awaited call."""

    @decorator
    async def load(x: int) -> int:
        await asyncio.sleep(0)
        return x

    async def run() -> None:
        await load(1)
        await load(1)
        await load(2)

    asyncio.run(run())

    assert _lookups(registry, load) == {"hit": 1, "miss": 2}
    assert _histogram(registry, load)[2] == 2


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_concurrent_sync_waiters_count_as_hits(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """Callers that wait on another caller's computation are hits with a wait."""
    callers = 4
    waiting_threads: set[int] = set()

    def yield_point() -> None:
        waiting_threads.add(threading.get_ident())

    @decorator(show_spinner=False)
    def load(x: int) -> int:
        # Hold the computation until every other caller is blocked on the
        # compute lock, which polls yield_point while it waits.
        _wait_for(lambda: len(waiting_threads) == callers - 1)
        return x

    with (
        _patch_yield_point(yield_point),
        ThreadPoolExecutor(max_workers=callers) as executor,
    ):
        results = list(executor.map(lambda _: load(1), range(callers)))

    assert results == [1] * callers
    assert _lookups(registry, load) == {"hit": callers - 1, "miss": 1}
    assert _histogram(registry, load)[2] == 1
    _, wait_sum, wait_count = _wait_histogram(registry, load)
    assert wait_count == callers - 1
    assert wait_sum > 0


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_concurrent_async_waiters_count_as_hits(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """Async callers that await another caller's computation are hits with a wait."""
    callers = 4

    @decorator(show_spinner=False)
    async def load(x: int) -> int:
        # Yield so every other gathered call starts waiting before this result
        # is stored.
        await asyncio.sleep(0.01)
        return x

    async def run() -> list[int]:
        return list(await asyncio.gather(*(load(1) for _ in range(callers))))

    assert asyncio.run(run()) == [1] * callers
    assert _lookups(registry, load) == {"hit": callers - 1, "miss": 1}
    assert _histogram(registry, load)[2] == 1
    _, wait_sum, wait_count = _wait_histogram(registry, load)
    assert wait_count == callers - 1
    assert wait_sum > 0


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_sync_waiter_that_retries_after_owner_fails_is_a_miss(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """A waiter that runs the function after the owner raised is a miss with a wait."""
    waiting_threads: set[int] = set()
    attempts: list[int] = []

    def yield_point() -> None:
        waiting_threads.add(threading.get_ident())

    @decorator(show_spinner=False)
    def load(x: int) -> int:
        attempts.append(x)
        if len(attempts) == 1:
            _wait_for(lambda: len(waiting_threads) == 1)
            raise ValueError("owner failed")
        return x

    def call() -> int | None:
        try:
            return load(1)
        except ValueError:
            return None

    with (
        _patch_yield_point(yield_point),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        results = sorted(executor.map(lambda _: call(), range(2)), key=str)

    assert results == [1, None]
    assert _lookups(registry, load) == {"hit": 0, "miss": 2}
    assert _histogram(registry, load)[2] == 2
    assert _wait_histogram(registry, load)[2] == 1


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_async_waiter_that_retries_after_owner_fails_is_a_miss(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """An async waiter that retries after the owner raised is a miss with one wait."""
    attempts: list[int] = []

    @decorator(show_spinner=False)
    async def load(x: int) -> int:
        attempts.append(x)
        # Yield so the other gathered call starts waiting on this computation.
        await asyncio.sleep(0.01)
        if len(attempts) == 1:
            raise ValueError("owner failed")
        return x

    async def run() -> list[int | BaseException]:
        return list(await asyncio.gather(load(1), load(1), return_exceptions=True))

    results = asyncio.run(run())

    assert sum(isinstance(r, ValueError) for r in results) == 1
    assert 1 in results
    assert _lookups(registry, load) == {"hit": 0, "miss": 2}
    assert _histogram(registry, load)[2] == 2
    _, wait_sum, wait_count = _wait_histogram(registry, load)
    assert wait_count == 1
    assert wait_sum > 0


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_waiter_stopped_by_rerun_records_wait_but_no_lookup(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """A wait ended by a stop or rerun counts its wait, but not a hit or miss."""

    class StopWaitingError(Exception):
        pass

    computing = threading.Event()
    waiter_stopped = threading.Event()

    def yield_point() -> None:
        waiter_stopped.set()
        raise StopWaitingError

    @decorator(show_spinner=False)
    def load() -> int:
        computing.set()
        assert waiter_stopped.wait(timeout=5)
        return 1

    with (
        _patch_yield_point(yield_point),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        owner = executor.submit(load)
        assert computing.wait(timeout=5)
        waiter = executor.submit(load)
        with pytest.raises(StopWaitingError):
            waiter.result(timeout=5)
        assert owner.result(timeout=5) == 1

    assert _lookups(registry, load) == {"hit": 0, "miss": 1}
    assert _wait_histogram(registry, load)[2] == 1


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_concurrent_hits_are_all_counted(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """Increments from many threads are not lost."""

    @decorator(show_spinner=False)
    def load() -> int:
        return 1

    load()
    threads = 8
    calls_per_thread = 500

    def call_many() -> None:
        for _ in range(calls_per_thread):
            load()

    with ThreadPoolExecutor(max_workers=threads) as executor:
        for future in [executor.submit(call_many) for _ in range(threads)]:
            future.result()

    assert _lookups(registry, load) == {
        "hit": threads * calls_per_thread,
        "miss": 1,
    }


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_stale_value_served_in_background_mode_is_a_hit(
    registry: CacheMetrics, timer: list[float], name: str, decorator: Callable
) -> None:
    """A stale value returned while a background refresh is pending is a hit."""

    @decorator(ttl=10, refresh_mode="background")
    def load() -> int:
        return 1

    load()
    # Past the freshness TTL but within the hard-expiration TTL.
    timer[0] = 15
    with patch.object(
        _caching._background_refreshes, "submit", return_value=False
    ) as submit:
        load()

    submit.assert_called_once()
    assert _lookups(registry, load) == {"hit": 1, "miss": 1}
    assert _histogram(registry, load)[2] == 1
    # The patched pool declined the refresh, as it does when every worker is busy.
    assert _refreshes(registry, load) == {"success": 0, "error": 0, "skipped": 1}
    assert _histogram(registry, load, "refresh")[2] == 0


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_background_refresh_records_duration_and_success(
    registry: CacheMetrics, timer: list[float], name: str, decorator: Callable
) -> None:
    """A refresh records its compute time under trigger="refresh", not as a miss."""
    sleep_seconds = 0.03

    @decorator(ttl=10, refresh_mode="background", show_spinner=False)
    def load() -> int:
        time.sleep(sleep_seconds)
        return 1

    load()
    timer[0] = 15
    with _run_refreshes_inline():
        load()

    assert _lookups(registry, load) == {"hit": 1, "miss": 1}
    assert _histogram(registry, load, "miss")[2] == 1
    _, total, count = _histogram(registry, load, "refresh")
    assert count == 1
    assert total >= sleep_seconds
    assert _refreshes(registry, load) == {"success": 1, "error": 0, "skipped": 0}


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_failed_background_refresh_counts_error_and_duration(
    registry: CacheMetrics, timer: list[float], name: str, decorator: Callable
) -> None:
    """A refresh that raises is counted as an error and still records its time."""
    calls = [0]

    @decorator(ttl=10, refresh_mode="background", show_spinner=False)
    def load() -> int:
        calls[0] += 1
        if calls[0] > 1:
            raise RuntimeError("refresh failed")
        return 1

    load()
    timer[0] = 15
    with _run_refreshes_inline():
        assert load() == 1

    assert _refreshes(registry, load) == {"success": 0, "error": 1, "skipped": 0}
    assert _histogram(registry, load, "refresh")[2] == 1


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_refresh_series_emitted_only_for_background_functions(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """Background functions emit zero-valued refresh series; foreground ones none."""

    @decorator
    def foreground() -> int:
        return 1

    @decorator(ttl=10, refresh_mode="background")
    def background() -> int:
        return 1

    foreground()
    background()

    assert _histogram_triggers(registry, foreground) == {"miss"}
    assert _refreshes(registry, foreground) == {}
    assert _histogram_triggers(registry, background) == {"miss", "refresh"}
    assert _histogram(registry, background, "refresh")[2] == 0
    assert _refreshes(registry, background) == {
        "success": 0,
        "error": 0,
        "skipped": 0,
    }


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_compute_duration_recorded_on_miss_only(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """A miss records how long the function ran; a hit records nothing."""
    sleep_seconds = 0.03

    @decorator
    def load() -> int:
        time.sleep(sleep_seconds)
        return 1

    load()
    load()

    buckets, total, count = _histogram(registry, load)
    assert count == 1
    assert total >= sleep_seconds
    by_bound = dict(buckets)
    # time.sleep never returns early, so the observation is above 25 ms.
    assert by_bound[0.025] == 0
    assert by_bound[math.inf] == 1


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_compute_duration_recorded_when_function_raises(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """Time spent in a failing computation still counts toward compute time."""

    @decorator
    def load() -> int:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        load()

    assert _lookups(registry, load) == {"hit": 0, "miss": 1}
    assert _histogram(registry, load)[2] == 1


@pytest.mark.parametrize(
    ("seconds", "first_bucket"),
    [
        pytest.param(0.0, 0.005, id="zero"),
        pytest.param(0.3, 0.5, id="between_bounds"),
        pytest.param(1.0, 1.0, id="exactly_on_bound"),
        pytest.param(45.0, 60.0, id="slow"),
        pytest.param(1000.0, math.inf, id="above_last_bound"),
    ],
)
def test_compute_duration_lands_in_expected_bucket(
    seconds: float, first_bucket: float
) -> None:
    """Buckets are cumulative and inclusive of their upper bound."""
    metrics = FunctionCacheMetrics("cache_data", "module.load")
    metrics.record_compute_duration(seconds)

    (trigger, buckets, total, count) = metrics.snapshot()[4][0]
    assert trigger == "miss"
    assert [bound for bound, _ in buckets] == [*COMPUTE_DURATION_BUCKETS, math.inf]
    assert buckets == [
        (bound, 1 if bound >= first_bucket else 0) for bound, _ in buckets
    ]
    assert total == seconds
    assert count == 1


def test_wait_duration_uses_compute_duration_buckets() -> None:
    """Each wait is one observation in the shared buckets, without a trigger."""
    metrics = FunctionCacheMetrics("cache_data", "module.load")
    metrics.record_wait_duration(0.3)
    metrics.record_wait_duration(45.0)

    buckets, total, count = metrics.snapshot()[5]
    assert buckets == [
        (bound, (bound >= 0.5) + (bound >= 60.0))
        for bound in (*COMPUTE_DURATION_BUCKETS, math.inf)
    ]
    assert total == 45.3
    assert count == 2


def test_histogram_buckets_are_cumulative() -> None:
    """Each bucket counts every observation at or below its bound."""
    metrics = FunctionCacheMetrics("cache_resource", "module.load")
    for seconds in (0.001, 0.2, 0.2, 3.0, 400.0):
        metrics.record_compute_duration(seconds)

    _, buckets, total, count = metrics.snapshot()[4][0]
    by_bound = dict(buckets)
    assert by_bound[0.005] == 1
    assert by_bound[0.25] == 3
    assert by_bound[5.0] == 4
    assert by_bound[300.0] == 4
    assert by_bound[math.inf] == 5
    counts = [bucket_count for _, bucket_count in buckets]
    assert counts == sorted(counts)
    assert count == 5
    assert total == pytest.approx(403.401)


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_ttl_expiry_counts_as_ttl_eviction(
    registry: CacheMetrics, timer: list[float], name: str, decorator: Callable
) -> None:
    """An entry that expires is counted when the cache reaps it."""

    @decorator(ttl=10)
    def load() -> int:
        return 1

    load()
    timer[0] = 11
    load()

    assert _lookups(registry, load) == {"hit": 0, "miss": 2}
    evictions = _evictions(registry, _cache_label(load))
    assert evictions["ttl"] == 1
    assert evictions["max_entries"] == 0


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_max_entries_counts_as_max_entries_eviction(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """Writing past max_entries evicts the least-recently-used entry."""

    @decorator(max_entries=1)
    def load(x: int) -> int:
        return x

    load(1)
    load(2)
    load(1)

    assert _lookups(registry, load) == {"hit": 0, "miss": 3}
    evictions = _evictions(registry, _cache_label(load))
    assert evictions["max_entries"] == 2
    assert evictions["ttl"] == 0


def test_max_size_counts_as_max_size_eviction(registry: CacheMetrics) -> None:
    """Writing past a cache_data max_size evicts by size, not by entry count."""

    @st.cache_data(max_size=1)
    def load(x: int) -> int:
        return x

    load(1)
    load(2)

    evictions = _evictions(registry, _cache_label(load))
    assert evictions["max_size"] == 1
    assert evictions["max_entries"] == 0


def test_validate_failure_counts_as_validate_eviction(registry: CacheMetrics) -> None:
    """A cache_resource entry rejected by validate is evicted and recomputed."""

    @st.cache_resource(validate=lambda _: False)
    def load() -> int:
        return 1

    load()
    load()

    assert _lookups(registry, load) == {"hit": 0, "miss": 2}
    assert _evictions(registry, _cache_label(load))["validate"] == 1


def _memory_storage(
    budget: GlobalCacheBudget,
    display_name: str,
    *,
    ttl_seconds: float | None = None,
    max_entries: int | None = None,
    persist: str | None = None,
) -> Any:
    with patch.object(
        _global_cache_budget, "get_global_cache_budget", return_value=budget
    ):
        return _caching._MemoryCacheStorage(
            ttl_seconds,
            max_entries,
            display_name=display_name,
            persist=persist,
            budgeted=True,
        )


def test_global_budget_eviction_is_attributed_to_function(
    registry: CacheMetrics,
) -> None:
    """Entries dropped by server.maxCacheDataSize count against their function."""
    storage = _memory_storage(GlobalCacheBudget(max_bytes=6), "module.load")

    storage.set("a", b"aaaa")
    storage.set("b", b"bbbb")

    assert _evictions(registry, "module.load")["global_budget"] == 1


def test_expired_global_budget_victim_counts_as_ttl_eviction(
    registry: CacheMetrics, timer: list[float]
) -> None:
    """An expired entry removed by the global budget before reaping is a TTL eviction."""
    budget = GlobalCacheBudget(max_bytes=6)
    expiring = _memory_storage(budget, "module.expiring", ttl_seconds=10)
    other = _memory_storage(budget, "module.other")

    expiring.set("a", b"aaaa")
    timer[0] = 11
    other.set("b", b"bbbb")

    evictions = _evictions(registry, "module.expiring")
    assert evictions["ttl"] == 1
    assert evictions["global_budget"] == 0


def test_persisted_cache_evictions_are_not_counted(registry: CacheMetrics) -> None:
    """Dropping a disk-persisted entry from memory does not remove it from the cache."""
    storage = _memory_storage(
        GlobalCacheBudget(max_bytes=None),
        "module.persisted",
        max_entries=1,
        persist="disk",
    )

    storage.set("a", b"a")
    storage.set("b", b"b")

    assert "module.persisted" not in {snapshot[1] for snapshot in registry.snapshot()}


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_counts_survive_clears_and_clears_are_not_evictions(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """Clearing caches never resets counters or counts as an eviction."""

    @decorator
    def load(x: int) -> int:
        return x

    load(1)
    load(1)
    load.clear(1)
    load(1)
    load.clear()
    load(1)
    st.cache_data.clear()
    st.cache_resource.clear()
    load(1)

    assert _lookups(registry, load) == {"hit": 1, "miss": 4}
    assert _histogram(registry, load)[2] == 4
    assert set(_evictions(registry, _cache_label(load)).values()) == {0}


@pytest.mark.parametrize(("name", "decorator"), CACHE_DECORATORS)
def test_counts_survive_cache_replacement(
    registry: CacheMetrics, name: str, decorator: Callable
) -> None:
    """Replacing a function's cache by changing its parameters keeps its counts."""

    def make(ttl: int) -> Any:
        @decorator(ttl=ttl)
        def load() -> int:
            return 1

        return load

    first = make(ttl=10)
    first()
    first()
    second = make(ttl=20)
    second()

    assert _cache_label(first) == _cache_label(second)
    assert _lookups(registry, second) == {"hit": 1, "miss": 2}


@pytest.mark.parametrize(
    ("name", "decorator", "reasons"),
    [
        (
            "cache_data",
            st.cache_data,
            {"ttl", "max_entries", "max_size", "global_budget"},
        ),
        ("cache_resource", st.cache_resource, {"ttl", "max_entries", "validate"}),
    ],
)
def test_zero_valued_series_emitted_for_called_function(
    registry: CacheMetrics, name: str, decorator: Callable, reasons: set[str]
) -> None:
    """Every hit, miss, eviction-reason, and wait series exists even at zero."""

    @decorator
    def load() -> int:
        return 1

    load()

    assert _lookups(registry, load) == {"hit": 0, "miss": 1}
    assert _evictions(registry, _cache_label(load)) == dict.fromkeys(reasons, 0)
    assert len(_histogram(registry, load)[0]) == len(COMPUTE_DURATION_BUCKETS) + 1
    assert _wait_histogram(registry, load)[2] == 0


def test_empty_registry_returns_no_families() -> None:
    """With no cached functions, no families (and no empty headers) are emitted."""
    assert CacheMetrics().snapshot() == []


def test_registry_returns_same_metrics_for_same_labels() -> None:
    """Every cache object for one function shares a single set of counters."""
    registry = CacheMetrics()
    data_metrics = registry.get_function_metrics("cache_data", "module.load")

    assert registry.get_function_metrics("cache_data", "module.load") is data_metrics
    assert (
        registry.get_function_metrics("cache_resource", "module.load")
        is not data_metrics
    )


# Blitnoï: what the server reads, and the shared store's hits.


def test_the_server_reads_each_function_with_its_entries(
    registry: CacheMetrics,
) -> None:
    """`_observability.cache_metrics()` gives Streamlit's series of each
    function, then its shared-store hits and its entries in memory."""

    @st.cache_data
    def load(x: int) -> int:
        return x

    load(1)
    load(2)
    load(2)

    (row,) = [
        row for row in _observability.cache_metrics() if row[1] == _cache_label(load)
    ]
    (
        cache_type,
        cache,
        hits,
        misses,
        durations,
        waits,
        evictions,
        refreshes,
        shared,
        entries,
    ) = row
    assert (cache_type, cache) == ("st_cache_data", _cache_label(load))
    assert (hits, misses, shared, entries) == (1, 2, 0, 2)
    assert [trigger for trigger, *_ in durations] == ["miss"]
    assert waits[1:] == (0.0, 0)
    assert dict(evictions) == dict.fromkeys(
        ("global_budget", "max_entries", "max_size", "ttl"), 0
    )
    assert refreshes == []


def test_a_hit_the_shared_store_answered_is_a_shared_hit(
    registry: CacheMetrics, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lookup the shared store answers is a hit, and a shared hit too, with
    the run metrics on."""
    monkeypatch.setattr(_observability, "METRICS", True)

    @st.cache_data
    def load() -> int:
        return 1

    load()
    original_read = _caching._DataCache.read_result

    def shared_read(self: Any, key: str) -> Any:
        result = original_read(self, key)
        _observability.note_shared_hit()
        return result

    monkeypatch.setattr(_caching._DataCache, "read_result", shared_read)
    load()
    load()

    assert _lookups(registry, load) == {"hit": 2, "miss": 1}
    assert _snapshot(registry, _cache_label(load))[8] == 2
    assert not _observability.take_shared_hit()
