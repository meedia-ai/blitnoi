# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Collects what a finished run leaves behind, as `runner.postScriptGC` asks.

A script that defines a function leaves a cycle when its run ends: its
globals hold the function, which holds its globals. Reference counting
frees none of it, so the frames the run loaded, the copies its cache hits
returned and everything else its module named stay allocated until the
cyclic collector reaches them, which, once the run promoted them to the
oldest generation, is rare. Streamlit collects all generations after each
run, on the run's thread: with pandas and a chart library loaded that walks
some 150,000 objects, 17 to 30 ms a run.

Here the collection runs on a thread of its own, after the run has answered,
and over a frozen heap: `gc.freeze()` takes what is alive after a first
complete collection, the libraries mostly, out of the collector's reach, and
a collection then visits what runs allocated since, in tens of microseconds.
The automatic collections of the interpreter gain as much. What grows the
heap again, a library a later page imports, is frozen in turn once
collections get slower; and since a cycle that dies frozen is never freed,
the heap is thawed, collected whole and frozen again now and then, and when
modules or sessions leave. What is alive when the heap is frozen and dies
later waits for that: the module of the last run to start, which
`sys.modules["__main__"]` shows the threads that run no script, is one.

On the free-threaded build a collection stops every thread and still walks
the heap to skip what is frozen, a few milliseconds: collections are spaced
so that they take a small share of the time, whatever the load.
"""

from __future__ import annotations

import gc
import os
import sys
import threading
import time

from blitnoi import _config

# What a collection waits after a run asked for it: the run's thread leaves
# its frames, which hold the module, and the runs that end meanwhile share
# the collection.
_SETTLE = 0.002
# Collections take at most one part in this many of the time.
_SHARE = 20
# The heap is thawed, collected whole and frozen again this often, in
# seconds, while runs go on: the cycles that died frozen go then.
_WHOLE_EVERY = 300.0
# A collection that walks the heap for longer than this, in seconds, and
# than twice what one took just after the last freeze, found a heap that
# has grown: it is frozen.
_SLOW = 0.001

_wake = threading.Event()
# One collection at a time: a thaw must not meet another thread's freeze.
_collecting = threading.Lock()
_thread: threading.Thread | None = None
_starting = threading.Lock()
# The next collection is of the whole heap.
_whole_asked = True
_last_whole = 0.0
# What a collection takes over the heap as it was last frozen.
_floor = 0.0
# A collection's time is its thread's: waiting for the interpreter's lock
# while runs go on is not the heap growing. Windows counts it in ticks of
# 1/64 s: a collection is slow there from its first tick.
_clock = getattr(time, "thread_time", time.perf_counter)
# Whether this module froze the heap, which it then keeps frozen.
_frozen = False


def run_ended() -> None:
    """A run ended: what it leaves is collected soon, off its thread."""
    if not _config.get_option("runner.postScriptGC"):
        return
    if sys.platform == "emscripten":
        # No threads there: on the run's, which costs it the collection.
        collect()
        return
    _wake.set()
    thread = _thread
    if thread is None or not thread.is_alive():
        _start()


def ask_whole() -> None:
    """What left may have died frozen, as modules a reload evicts: the next
    collection thaws the heap first."""
    global _whole_asked  # noqa: PLW0603
    _whole_asked = True


def collect(*, whole: bool = False) -> float:
    """Collects now; returns the seconds it took. The whole heap, thawed
    and frozen again, when `whole`, when asked for, or when it is time."""
    global _whole_asked, _last_whole, _floor, _frozen  # noqa: PLW0603
    with _collecting:
        started = _clock()
        now = time.monotonic()
        if whole or _whole_asked or now - _last_whole >= _WHOLE_EVERY:
            _whole_asked = False
            _last_whole = now
            gc.unfreeze()
            gc.collect()
            gc.freeze()
            _frozen = True
            took = _clock() - started
            _floor = _timed_collection()
            return took
        gc.collect()
        took = _clock() - started
        # Slow for what it freed, megabytes of a run's data, or for what it
        # walked: a second collection, which frees nothing, tells. Only a
        # heap that grew is frozen: a freeze keeps the cycles that die
        # after it until the next whole collection.
        if took > _SLOW and _timed_collection() > max(_SLOW, 2 * _floor):
            gc.freeze()
            _floor = _timed_collection()
        return took


def _timed_collection() -> float:
    started = _clock()
    gc.collect()
    return _clock() - started


def collect_whole_if_frozen() -> None:
    """Collects for a caller that frees memory, a session's eviction: the
    whole heap when it is frozen, since what left may be frozen too."""
    if _frozen:
        collect(whole=True)
    else:
        gc.collect()


def _start() -> None:
    global _thread  # noqa: PLW0603
    with _starting:
        if _thread is not None and _thread.is_alive():
            return
        _thread = threading.Thread(target=_work, name="blitnoi-gc", daemon=True)
        _thread.start()


def _work() -> None:
    pause = _SETTLE
    while True:
        _wake.wait()
        time.sleep(pause)
        _wake.clear()
        pause = max(_SETTLE, collect() * _SHARE)


def _after_fork_in_child() -> None:
    # The thread is the parent's: a child that runs scripts starts its own.
    global _thread, _collecting, _starting  # noqa: PLW0603
    _thread = None
    _collecting = threading.Lock()
    _starting = threading.Lock()
    _wake.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)
