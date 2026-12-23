# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Runs of several sessions at once share sys.path and sys.modules."""

import pickle
import sys
import threading
import types

from blitnoi import _runner
from blitnoi._state import RunContext, SessionState, set_current


def test_the_script_directory_stays_while_a_run_uses_it():
    directory = "/tmp/blitnoi-tests/app"
    first = _runner.script_dir_on_path(directory)
    second = _runner.script_dir_on_path(directory)

    first.__enter__()
    second.__enter__()
    assert sys.path[0] == directory
    assert sys.path.count(directory) == 1
    first.__exit__(None, None, None)

    # The other run still imports from it.
    assert directory in sys.path
    second.__exit__(None, None, None)
    assert directory not in sys.path


def test_a_directory_on_the_path_already_stays():
    directory = "/tmp/blitnoi-tests/on-path"
    sys.path.append(directory)
    try:
        with _runner.script_dir_on_path(directory):
            assert sys.path.count(directory) == 1
        assert directory in sys.path
    finally:
        sys.path.remove(directory)


def _script_module(value: int) -> types.ModuleType:
    module = types.ModuleType("__main__")
    exec(f"class Point:\n    value = {value}\n", module.__dict__)
    return module


def test_each_run_finds_its_own_main_module():
    original = sys.modules["__main__"]
    modules = [_script_module(1), _script_module(2)]
    ready = threading.Barrier(2)
    seen: dict[int, tuple[int, bytes]] = {}

    def run(index: int) -> None:
        context = RunContext(SessionState(), "hash")
        set_current(context)
        _runner.set_main_module(context, modules[index])
        # Both runs are under way before either looks.
        ready.wait()
        try:
            main = sys.modules["__main__"]
            point = main.Point()
            # Pickle finds the class through sys.modules["__main__"].
            seen[index] = (main.Point.value, pickle.dumps(point))
        finally:
            set_current(None)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.modules["__main__"] = original

    assert seen[0][0] == 1
    assert seen[1][0] == 2


def test_threads_without_a_run_see_the_last_script():
    original = sys.modules["__main__"]
    module = _script_module(3)
    context = RunContext(SessionState(), "hash")
    try:
        _runner.set_main_module(context, module)

        assert sys.modules["__main__"].Point.value == 3
        assert sys.modules["__main__"].__dict__ is module.__dict__
    finally:
        sys.modules["__main__"] = original


# What a test session's close may not do (docs/specs/blocking_finalizers.md).


def test_an_apptest_hands_its_session_over_rather_than_closing_it():
    """A `weakref` finalizer runs on whatever thread the collector
    interrupted, holding whatever locks it holds, so it may not wait for
    another thread: the teardown it would wait for may want one of those
    locks, and neither would move again."""
    import weakref

    from blitnoi.testing.v1 import AppTest, app_test

    at = AppTest.from_string("import blitnoi as bn\nbn.text('hello')\n").run()

    # Each `.put` lookup makes its own method object, so what is compared
    # is the queue it is bound to.
    handed_over = [
        info.func
        for info in weakref.finalize._registry.values()
        if getattr(info.func, "__self__", None) is app_test._TO_CLOSE
    ]

    assert handed_over, "the session is closed by the collector itself"
    assert at.text[0].value == "hello"


def test_the_collector_does_not_wait_for_a_session_to_close():
    import gc
    import time
    import weakref

    from blitnoi.testing.v1 import app_test

    closed = []

    class SlowSession:
        def close(self):
            time.sleep(0.5)  # as a real close waits for its teardown
            closed.append("closed")

    app_test._start_closer()
    holder = SlowSession()  # stands in for what the collector reaches
    weakref.finalize(holder, app_test._TO_CLOSE.put, SlowSession())

    del holder
    started = time.monotonic()
    gc.collect()
    collecting = time.monotonic() - started

    assert collecting < 0.2, f"collecting waited {collecting:.2f} s for a close"
    deadline = time.monotonic() + 5
    while not closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert closed == ["closed"]


def test_exit_waits_for_the_close_the_closer_is_in():
    """A teardown still running when the interpreter finalizes calls back
    into Python, and Python 3.13 aborts the process (`blitnoi export`)."""
    import time

    from blitnoi.testing.v1 import app_test

    closing = threading.Event()
    closed = []

    class SlowSession:
        def close(self):
            closing.set()
            time.sleep(0.5)  # as a real close waits for its teardown
            closed.append("closed")

    app_test._start_closer()
    app_test._TO_CLOSE.put(SlowSession())
    assert closing.wait(5), "the closer did not take the session"

    app_test._close_pending_sessions()

    assert closed == ["closed"]
    # The next session made starts a closer again.
    app_test._start_closer()
    assert app_test._CLOSER is not None
    assert app_test._CLOSER.is_alive()


def test_a_run_stopped_as_it_ends_still_leaves_its_thread_clean(tmp_path, monkeypatch):
    from blitnoi import _blitnoi, _form_rules
    from blitnoi.testing.v1 import AppTest

    def stopped(*_args, **_kwargs):
        # A newer run stops this one as it sends the forms it clears.
        raise _blitnoi.StopScript("a newer run is waiting")

    monkeypatch.setattr(_form_rules, "finish_run", stopped)
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as bn\nbn.write('ran')\n", encoding="utf-8")
    at = AppTest.from_file(str(script)).run()

    assert not at.exception
    assert str(tmp_path) not in _runner._script_dirs
    assert str(tmp_path) not in sys.path
