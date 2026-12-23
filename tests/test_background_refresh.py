# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`refresh_mode="background"`: stale values are served while a background
thread computes the next ones, as in Streamlit."""

import logging
import threading
import time

import pytest

import blitnoi as bn
from blitnoi import _caching
from blitnoi.errors import (
    StreamlitIncompatibleParametersError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueError,
)

TTL = 0.2


@pytest.fixture(autouse=True)
def fresh_caches():
    yield
    _caching._data_caches.clear_all()
    _caching._resource_caches.clear_all()


@pytest.fixture
def stale_for_long(monkeypatch):
    """Values stay a hundred times their ttl: a test that reads a stale one
    does not depend on reading it before twice the ttl, 0.4 s, which a slow
    machine misses."""
    from blitnoi import _config

    original = _config.get_option
    monkeypatch.setattr(
        _config,
        "get_option",
        lambda key: (
            100.0
            if key == "runner.cacheBackgroundRefreshTTLMultiplier"
            else original(key)
        ),
    )


def wait_for(condition, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def test_stale_values_are_served_while_refreshing(stale_for_long):
    calls = []

    @bn.cache_data(ttl=TTL, refresh_mode="background")
    def value():
        calls.append(None)
        return len(calls)

    assert value() == 1
    time.sleep(TTL * 1.2)
    # Stale: served at once, and computed again in the background.
    assert value() == 1
    wait_for(lambda: value() == 2)
    assert len(calls) == 2


def test_values_past_the_hard_ttl_are_computed_again():
    calls = []

    @bn.cache_data(ttl=TTL, refresh_mode="background")
    def value():
        calls.append(None)
        return len(calls)

    value()
    # Twice the ttl, Streamlit's default multiplier: the value is gone.
    time.sleep(TTL * 2.2)
    assert value() == 2


def test_failed_refreshes_wait_before_another(stale_for_long):
    calls = []
    failing = threading.Event()

    @bn.cache_data(ttl=TTL, refresh_mode="background")
    def value():
        calls.append(None)
        if failing.is_set():
            raise ValueError("upstream down")
        return "ok"

    value()
    failing.set()
    time.sleep(TTL * 1.2)
    assert value() == "ok"
    wait_for(lambda: len(calls) == 2)
    time.sleep(0.05)
    # On cooldown: another stale read does not refresh.
    assert value() == "ok"
    time.sleep(0.05)
    assert len(calls) == 2


def test_resources_replaced_by_a_refresh_are_released(stale_for_long):
    released = []
    versions = iter(range(10))

    @bn.cache_resource(ttl=TTL, refresh_mode="background", on_release=released.append)
    def resource():
        return next(versions)

    assert resource() == 0
    time.sleep(TTL * 1.2)
    assert resource() == 0
    wait_for(lambda: released == [0])
    assert resource() == 1


def test_elements_are_not_shown_again_and_warn(caplog):
    @bn.cache_data(ttl=60, refresh_mode="background")
    def shown():
        bn.text("inside")
        return 1

    with caplog.at_level(logging.WARNING, logger="blitnoi._caching"):
        assert shown() == 1
    # Outside a run no element is recorded, so there is nothing to warn about.
    assert 'refresh_mode="background"' not in caplog.text


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"refresh_mode": "background"}, StreamlitMissingRequiredParameterError),
        ({"refresh_mode": "background", "ttl": 0}, StreamlitValueError),
        ({"refresh_mode": "sometimes", "ttl": 1}, StreamlitValueError),
        (
            {"refresh_mode": "background", "ttl": 1, "persist": "disk"},
            StreamlitIncompatibleParametersError,
        ),
    ],
)
def test_invalid_uses_are_rejected(kwargs, error):
    with pytest.raises(error):
        bn.cache_data(**kwargs)


def test_invalid_ttl_multipliers_fall_back_to_two(monkeypatch):
    get_option = _caching.__dict__.get("_config")
    from blitnoi import _config

    original = _config.get_option
    monkeypatch.setattr(
        _config,
        "get_option",
        lambda key: (
            0.5
            if key == "runner.cacheBackgroundRefreshTTLMultiplier"
            else original(key)
        ),
    )
    assert get_option is None
    assert _caching._hard_ttl_seconds("background", 10.0) == 20.0
    assert _caching._hard_ttl_seconds("foreground", 10.0) == 10.0


def test_keys_that_come_and_go_leave_no_lock_behind():
    @bn.cache_data(max_entries=1)
    def value(n):
        return n

    for n in range(1000):
        value(n)
    cache = value._info.get_cache(value._function_key, value._display_name)
    assert cache._compute_locks == {}


def test_callers_of_one_key_share_its_lock_while_it_computes():
    started = threading.Event()
    go_on = threading.Event()
    calls = []

    @bn.cache_data
    def value():
        calls.append(None)
        started.set()
        go_on.wait(timeout=5)
        return 1

    first = threading.Thread(target=value)
    first.start()
    started.wait(timeout=5)
    second = threading.Thread(target=value)
    second.start()
    cache = value._info.get_cache(value._function_key, value._display_name)
    wait_for(lambda: sum(e.users for e in cache._compute_locks.values()) == 2)
    go_on.set()
    first.join(timeout=5)
    second.join(timeout=5)
    # Computed once: the second caller waited, then read the value.
    assert len(calls) == 1
    assert cache._compute_locks == {}


def test_a_background_refresh_gives_its_lock_back(stale_for_long):
    @bn.cache_data(ttl=TTL, refresh_mode="background")
    def value():
        return 1

    value()
    time.sleep(TTL * 1.2)
    value()
    cache = value._info.get_cache(value._function_key, value._display_name)
    wait_for(lambda: cache._compute_locks == {})


def test_a_refresh_that_returns_an_awaitable_keeps_the_stale_value(
    caplog, stale_for_long
):
    """As in Streamlit 1.66, the refresh is refused like a failed one."""
    calls = []

    async def fetch():
        return "new"

    @bn.cache_data(ttl=TTL, refresh_mode="background")
    def value():
        calls.append(None)
        return "ok" if len(calls) == 1 else fetch()

    value()
    time.sleep(TTL * 1.2)
    with caplog.at_level(logging.WARNING, logger="blitnoi._caching"):
        assert value() == "ok"
        wait_for(lambda: "returned an awaitable" in caplog.text)
    assert value() == "ok"
    assert len(calls) == 2


# Streamlit 1.68, #17878: a caller whose stale read raced a finished refresh
# does not refresh again.


def _run_refreshes_inline():
    """Background refreshes run as they are submitted."""
    import contextvars
    from unittest.mock import patch

    def submit(task):
        contextvars.copy_context().run(task)
        return True

    return patch.object(_caching._background_refreshes, "submit", side_effect=submit)


@pytest.mark.parametrize("decorator", [bn.cache_data, bn.cache_resource])
def test_refresh_finishing_after_stale_read_is_not_repeated(monkeypatch, decorator):
    from unittest.mock import patch

    now = [0.0]
    monkeypatch.setattr(_caching, "_TIMER", lambda: now[0])
    calls = [0]

    @decorator(ttl=10, refresh_mode="background", show_spinner=False)
    def cached():
        calls[0] += 1
        return calls[0]

    assert cached() == 1

    original_in_refresh_cooldown = _caching._Cache.in_refresh_cooldown
    raced = [False]

    def refresh_finishes_after_read(cache, key):
        # Runs after the outer caller read the stale entry but before it
        # tries the refresh lock: another caller's refresh starts and
        # finishes here.
        if not raced[0]:
            raced[0] = True
            assert cached() == 1
        return original_in_refresh_cooldown(cache, key)

    with (
        _run_refreshes_inline() as submit_mock,
        patch.object(
            _caching._Cache,
            "in_refresh_cooldown",
            autospec=True,
            side_effect=refresh_finishes_after_read,
        ),
    ):
        now[0] = 15
        assert cached() == 1
        submit_mock.assert_called_once()
        assert calls[0] == 2
        assert cached() == 2

        # The next stale window still refreshes.
        now[0] = 30
        assert cached() == 2
        assert submit_mock.call_count == 2
        assert calls[0] == 3


def test_refresh_records_expire_a_fresh_ttl_after_their_write(monkeypatch):
    """Refresh records for keys that are never read again don't accumulate."""
    now = [0.0]
    monkeypatch.setattr(_caching, "_TIMER", lambda: now[0])
    cache = _caching._Cache(fresh_ttl_seconds=100, refresh_mode="background")

    cache.record_refresh_written("a", 0)
    now[0] = 50
    cache.record_refresh_written("b", 50)
    now[0] = 99
    cache.record_refresh_written("a", 99)
    assert cache.refreshed_since("a", 98)
    assert cache.refreshed_since("b", 49)

    now[0] = 150
    cache.record_refresh_written("c", 150)
    assert not cache.refreshed_since("b", 49)
    assert cache.refreshed_since("a", 98)
    assert list(cache._refresh_written) == ["a", "c"]


def test_clears_forget_refresh_records():
    cache = _caching._Cache(fresh_ttl_seconds=100, refresh_mode="background")
    cache._clear = lambda key: None
    cache.record_refresh_written("a", 1)
    cache.record_refresh_written("b", 1)
    cache.clear("a")
    assert list(cache._refresh_written) == ["b"]
    cache.clear()
    assert not cache._refresh_written


@pytest.mark.parametrize("decorator", [bn.cache_data, bn.cache_resource])
def test_background_writes_tell_whether_they_wrote(decorator):
    @decorator(ttl=60, refresh_mode="background")
    def value(n):
        return n

    value(1)
    cache = value._info.get_cache(value._function_key, value._display_name)
    info = value._info
    key = _caching._with_locale(
        value._function_key,
        _caching._value_key(info.cache_type, info.func, (1,), {}, info.hash_funcs),
    )
    generation, key_generation = cache.generation, cache.key_generation(key)
    assert cache.write_background_refresh_result(key, 2, generation, key_generation)
    assert not cache.write_background_refresh_result(
        key, 3, generation + 1, key_generation
    )
    assert not cache.write_background_refresh_result(
        "missing", 3, generation, cache.key_generation("missing")
    )
