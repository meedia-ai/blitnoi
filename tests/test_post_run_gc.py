# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""What a finished run leaves is collected, off its thread, over a frozen
heap (`runner.postScriptGC`)."""

import gc
import threading
import time
import weakref

import pytest

from blitnoi import _config, _post_run_gc
from blitnoi.testing.v1 import AppTest

# A script as apps are: it loads data and defines a function, which holds
# its globals, which hold it. Only a collection frees such a module.
SCRIPT = """
import weakref

import blitnoi as st


class Loaded:
    pass


data = Loaded()


def show():
    return data


st.session_state["probe"] = weakref.ref(data)
st.text("shown")
"""


def _gone(probe, patience=5.0):
    deadline = time.monotonic() + patience
    while probe() is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    return probe() is None


@pytest.fixture
def automatic_collection_off():
    """The interpreter's own collections would free the run's module too,
    whenever they come: the tests tell the runner's apart."""
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


@pytest.fixture
def rested_collector(monkeypatch):
    """The runner's thread rests twenty times what its last collection took:
    after a slow one, for an earlier test on a busy machine, longer than a
    test waits, and it then collects in the middle of the next. Here it has
    done what was asked of it, and rests no more than it must."""
    collect = _post_run_gc.collect
    collected = threading.Event()

    def told(**options):
        try:
            return collect(**options)
        finally:
            collected.set()

    monkeypatch.setattr(_post_run_gc, "_SHARE", 0)
    monkeypatch.setattr(_post_run_gc, "collect", told)
    _post_run_gc.run_ended()
    assert collected.wait(60)


def _probe_of_the_run_before_last(app):
    """The module of the last run to start stays, as `__main__` for the
    threads that run no script; the one before it is what a run leaves."""
    app.run()
    app.run()
    probe = app.session_state["probe"]
    app.run()
    assert app.session_state["probe"] is not probe
    return probe


def test_a_run_s_module_is_collected_once_it_ended(
    monkeypatch, automatic_collection_off, rested_collector
):
    # No freeze of a heap found slow on a busy machine, which would keep
    # the module under test until the next whole collection.
    monkeypatch.setattr(_post_run_gc, "_SLOW", 60.0)
    # Nor the whole collection, due every five minutes, which freezes what
    # is alive when it comes: between two of these runs, the module under
    # test. It comes now, before them.
    _post_run_gc.collect(whole=True)
    probe = _probe_of_the_run_before_last(AppTest.from_string(SCRIPT))
    assert _gone(probe)
    # And the heap the libraries fill is out of the collector's way.
    assert _gone(lambda: None if gc.get_freeze_count() else "not yet")


def test_the_option_turns_the_collection_off(
    automatic_collection_off, rested_collector
):
    _config._set_option("runner.postScriptGC", False, "test")
    try:
        probe = _probe_of_the_run_before_last(AppTest.from_string(SCRIPT))
        assert not _gone(probe, patience=0.2)
    finally:
        _config._set_option("runner.postScriptGC", True, "test")
    gc.collect()
    assert probe() is None


def test_what_died_frozen_goes_with_a_whole_collection(automatic_collection_off):
    class Node:
        pass

    node = Node()
    node.itself = node
    probe = weakref.ref(node)
    _post_run_gc.collect(whole=True)  # Freezes the node, alive.
    del node
    _post_run_gc.collect()
    assert probe() is not None  # A cycle that died frozen stays...
    _post_run_gc.ask_whole()
    _post_run_gc.collect()
    assert probe() is None  # ...until the heap is thawed.

    again = Node()
    again.itself = again
    probe = weakref.ref(again)
    _post_run_gc.collect(whole=True)
    del again
    # A caller that frees memory, a session's eviction, thaws it too.
    _post_run_gc.collect_whole_if_frozen()
    assert probe() is None


def test_a_heap_that_grew_is_frozen_again(monkeypatch, automatic_collection_off):
    _post_run_gc.collect(whole=True)
    frozen = gc.get_freeze_count()
    # A library imported since: many objects, alive, that each collection
    # would visit again.
    grown = [[index] for index in range(200_000)]
    # Slow whatever the clock reads: Windows's counts in ticks of 1/64 s,
    # and a collection shorter than one reads as none.
    monkeypatch.setattr(_post_run_gc, "_SLOW", -1.0)
    monkeypatch.setattr(_post_run_gc, "_floor", -1.0)
    _post_run_gc.collect()
    # But for the few frozen objects that died meanwhile.
    assert gc.get_freeze_count() >= frozen + len(grown) - 10_000
