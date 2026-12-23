# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Session caches must never use a process-wide disk key."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import blitnoi as bn
from blitnoi import _caching
from blitnoi.errors import StreamlitIncompatibleParametersError
from blitnoi.testing.v1 import AppTest


@pytest.mark.parametrize("persist", [True, "disk"])
def test_session_persistence_rejected_at_decoration(persist):
    async def load():
        return 1

    for func in (load, lambda: 1):
        with pytest.raises(StreamlitIncompatibleParametersError, match="session"):
            bn.cache_data(func, scope="session", persist=persist)


@pytest.mark.parametrize("persist", [None, False])
def test_session_values_never_reach_disk(tmp_path, monkeypatch, persist):
    monkeypatch.setattr(_caching, "_disk_cache_dir", lambda: str(tmp_path))
    script = f"""
import blitnoi as bn

@bn.cache_data(scope="session", persist={persist})
def label():
    return bn.session_state.label

bn.text(label())
"""
    for label in ("Alice", "Bob"):
        app = AppTest.from_string(script)
        app.session_state.label = label
        app.run()
        assert not app.exception
        assert app.text[0].value == label
        app.session_state.label = "changed"
        assert app.run().text[0].value == label
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("asynchronous", [False, True])
def test_simultaneous_sessions_and_disconnect(monkeypatch, asynchronous):
    session = threading.local()
    monkeypatch.setattr(_caching, "_session_id", lambda: session.name)
    barrier = threading.Barrier(2, timeout=10)

    def label():
        if session.connected:
            barrier.wait()
        return session.value

    async def awaited():
        return label()

    cached = bn.cache_data(
        awaited if asynchronous else label, scope="session", show_spinner=False
    )

    def run(name):
        session.name = session.value = name
        session.connected = True

        def read():
            return asyncio.run(cached()) if asynchronous else cached()

        try:
            assert read() == name
            session.connected = False
            session.value = "new"
            assert read() == name
            _caching.clear_session(name)
            assert read() == "new"
        finally:
            _caching.clear_session(name)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, ("Alice", "Bob")))


def test_simultaneous_first_translations_are_both_localized(tmp_path, monkeypatch):
    from blitnoi import _i18n

    monkeypatch.setattr(_caching, "_disk_cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(_caching, "_LOCALE_DEPENDENT", set())
    barrier = threading.Barrier(2, timeout=10)

    @bn.cache_data(persist=True, show_spinner=False)
    def title(n):
        barrier.wait()
        return bn.ext.i18n.locale, n

    def run(locale, n):
        token = _i18n.pinned.set(_i18n.Resolution(locale, (locale,)))
        try:
            return title(n)
        finally:
            _i18n.pinned.reset(token)

    try:
        with ThreadPoolExecutor(2) as pool:
            assert list(pool.map(run, ("fr", "de"), (1, 2))) == [("fr", 1), ("de", 2)]
        assert sorted(path.stem.split("-")[-1] for path in tmp_path.glob("*.memo")) == [
            "de",
            "fr",
        ]
    finally:
        title.clear()


def test_disconnect_during_computation_drops_the_write(monkeypatch):
    monkeypatch.setattr(_caching, "_session_id", lambda: "closing")
    started, finish = threading.Event(), threading.Event()

    @bn.cache_data(scope="session", show_spinner=False)
    def load():
        started.set()
        assert finish.wait(10)
        return "old"

    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(load)
        try:
            assert started.wait(10)
            cache = load._info.get_cache(load._function_key, load._display_name)
            _caching.clear_session("closing")
        finally:
            finish.set()
        assert pending.result() == "old"
        assert cache.entry_count() == 0


def test_clear_during_serialization_cannot_recreate_disk_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(_caching, "_disk_cache_dir", lambda: str(tmp_path))
    started, finish = threading.Event(), threading.Event()

    class Result:
        def __reduce__(self):
            started.set()
            assert finish.wait(10)
            return str, ("old",)

    @bn.cache_data(persist=True, show_spinner=False)
    def load(n):
        return Result()

    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(load, 1)
        try:
            assert started.wait(10)
            load.clear(1)
        finally:
            finish.set()
        assert isinstance(pending.result(), Result)
    assert not list(tmp_path.iterdir())


def test_clear_during_localized_background_refresh(monkeypatch):
    started, finish = threading.Event(), threading.Event()
    calls = []

    @bn.cache_data(ttl=60, refresh_mode="background", show_spinner=False)
    def title(n):
        calls.append(n)
        if len(calls) == 2:
            started.set()
            assert finish.wait(10)
        return bn.ext.i18n.locale, len(calls)

    locale, count = title(1)
    assert count == 1
    cache = title._info.get_cache(title._function_key, title._display_name)
    with ThreadPoolExecutor(1) as pool:

        def schedule(job):
            pool.submit(job)
            return True

        with monkeypatch.context() as changes:
            changes.setattr(_caching._background_refreshes, "submit", schedule)
            changes.setattr(cache, "is_stale", lambda result: True)
            try:
                assert title(1) == (locale, 1)
                assert started.wait(10)
                title.clear(1)
            finally:
                finish.set()
    assert title(1) == (locale, 3)
    title.clear()
