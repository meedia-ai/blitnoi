# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""bn.ext.background_task (docs/specs/speci_issue_6687.md, step 1): work
that outlives the run that started it, the same task at the next run, what
it refuses to let its function do, and the rerun it asks for when it lands.
"""

import math
import threading
import time

import pytest
import session_socket

import blitnoi as bn
from blitnoi import _background_tasks, _blitnoi, _config
from blitnoi._state import RunContext, SessionState, set_current
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """The reruns a task asks for, as targets, without a server to run."""
    calls = []
    monkeypatch.setattr(
        _blitnoi, "rerun_sessions", lambda targets, interval: calls.append(targets)
    )
    _background_tasks._reset()
    yield calls
    _background_tasks._reset()
    set_current(None)
    _config._reset()


def run_of(session_id, body, fragment_id=None):
    """A run of a session, which calls `body` as the script would."""
    context = RunContext(SessionState(), "hash", session_id=session_id)
    context.fragment_id = fragment_id
    set_current(context)
    try:
        return body()
    finally:
        set_current(None)


def wait_for(task, timeout=5):
    deadline = time.monotonic() + timeout
    while task.running and time.monotonic() < deadline:
        time.sleep(0.005)
    assert not task.running, f"the task is still running after {timeout} s"
    return task


def test_a_task_runs_beside_the_run_that_started_it(fresh):
    started = threading.Event()
    release = threading.Event()

    def work():
        started.set()
        release.wait(5)
        return "value"

    task = run_of("A", lambda: bn.ext.background_task(work, key="w"))

    # The run returned while the function is still in its first line.
    assert started.wait(5)
    assert task.running
    assert task.status == "running"
    with pytest.raises(StreamlitAPIException) as info:
        task.result  # noqa: B018
    assert info.value.error_id == "task-not-done"
    assert task.result_or("waiting") == "waiting"

    release.set()
    wait_for(task)

    assert (task.done, task.result, task.status) == (True, "value", "done")
    assert task.exception is None
    assert task.elapsed > 0


def test_the_same_key_is_the_same_task(fresh):
    calls = []

    def work():
        calls.append(1)
        return len(calls)

    tasks = [
        run_of("A", lambda: bn.ext.background_task(work, key="w")) for _ in range(10)
    ]

    wait_for(tasks[0])
    assert len({id(task) for task in tasks}) == 1
    assert calls == [1]
    # A rerun after it landed still returns the same task, with its result.
    again = run_of("A", lambda: bn.ext.background_task(work, key="w"))
    assert again is tasks[0]
    assert again.result == 1


def test_another_session_gets_a_task_of_its_own(fresh):
    counter = iter(range(10))
    work = lambda: next(counter)  # noqa: E731

    first = run_of("A", lambda: bn.ext.background_task(work, key="w"))
    second = run_of("B", lambda: bn.ext.background_task(work, key="w"))

    wait_for(first)
    wait_for(second)
    assert first is not second
    assert sorted([first.result, second.result]) == [0, 1]


def test_a_call_without_a_key_is_named_by_its_call_site(fresh):
    calls = []

    def work(name):
        calls.append(name)
        return name

    def script():
        return [bn.ext.background_task(work, args=(name,)) for name in ("a", "b")]

    first = run_of("A", script)
    for task in first:
        wait_for(task)
    second = run_of("A", script)

    # Two calls of one line are two tasks; the next run finds both again.
    assert [task.key for task in first] != [first[0].key, first[0].key]
    assert [task.key for task in second] == [task.key for task in first]
    # Each once; in the order their threads took them.
    assert sorted(calls) == ["a", "b"]


def test_a_task_that_raises_keeps_what_it_raised(fresh):
    def work():
        raise ValueError("boom")

    task = wait_for(run_of("A", lambda: bn.ext.background_task(work, key="w")))

    assert (task.failed, task.status) == (True, "failed")
    assert isinstance(task.exception, ValueError)
    assert task.exception.__traceback__ is not None
    assert task.result_or("none") == "none"
    with pytest.raises(ValueError, match="boom"):
        task.result  # noqa: B018


def test_a_coroutine_function_runs_on_a_loop_of_its_own(fresh):
    import asyncio

    async def work():
        await asyncio.sleep(0.01)
        return asyncio.get_running_loop() is not None

    task = wait_for(run_of("A", lambda: bn.ext.background_task(work, key="w")))

    assert task.result is True


def test_the_session_reruns_when_the_task_lands(fresh):
    task = wait_for(run_of("A", lambda: bn.ext.background_task(int, key="w")))

    assert fresh == [[("A", None)]]
    assert task.done


def test_a_task_started_in_a_fragment_reruns_that_fragment_alone(fresh):
    wait_for(
        run_of("A", lambda: bn.ext.background_task(int, key="w"), fragment_id="f1")
    )

    assert fresh == [[("A", ["f1"])]]


def test_a_failed_task_reruns_its_session_too(fresh):
    def work():
        raise ValueError("boom")

    wait_for(run_of("A", lambda: bn.ext.background_task(work, key="w")))

    assert fresh == [[("A", None)]]


def test_the_intervals_of_two_sources_do_not_add_up(monkeypatch):
    """A session that also follows shared state is held to the larger of the
    two intervals, and one that does not is not slowed by it (FR-7)."""
    from blitnoi import _server_state

    intervals = []
    monkeypatch.setattr(
        _blitnoi, "rerun_sessions", lambda targets, interval: intervals.append(interval)
    )
    _config._set_option("blitnoi.tasks.minRerunInterval", 0.1, "config.toml")
    _config._set_option("blitnoi.serverstate.minRerunInterval", 5.0, "config.toml")
    _server_state.server_state["k"] = 1

    wait_for(run_of("A", lambda: bn.ext.background_task(int, key="w")))

    # A run of B that reads the key, so that B follows it.
    following = RunContext(SessionState(), "hash", session_id="B")
    set_current(following)
    try:
        _server_state.server_state["k"]
    finally:
        set_current(None)
    _server_state.finish_run(following, None, complete=True)

    wait_for(run_of("B", lambda: bn.ext.background_task(int, key="w")))

    assert intervals == [0.1, 5.0]
    _server_state.server_state._reset()


def test_the_commands_that_draw_refuse_to_serve_a_task(fresh):
    slot = run_of("A", bn.empty)
    refused = []

    def work():
        for call in (
            lambda: bn.write("hello"),
            lambda: bn.text("hello"),
            lambda: slot.markdown("through a placeholder it captured"),
            bn.container,
            lambda: bn.button("Click"),
            lambda: bn.session_state.__setitem__("k", 1),
            lambda: bn.session_state.get("k"),
        ):
            try:
                call()
            except StreamlitAPIException as error:
                refused.append(error.error_id)
            else:
                refused.append("allowed")
        return refused

    task = wait_for(run_of("A", lambda: bn.ext.background_task(work, key="w")))

    assert task.result == ["task-no-script-context"] * 7


def test_a_task_may_still_read_the_secrets_and_the_shared_state(fresh):
    def work():
        bn.ext.server_state["from-a-task"] = 7
        return bn.ext.server_state["from-a-task"]

    task = wait_for(run_of("A", lambda: bn.ext.background_task(work, key="w")))

    assert task.result == 7
    bn.ext.server_state._reset()


def test_starting_a_task_outside_a_run_is_refused(fresh):
    with pytest.raises(StreamlitAPIException) as info:
        bn.ext.background_task(int, key="w")

    assert info.value.error_id == "task-outside-run"


def test_one_key_belongs_to_one_function(fresh):
    run_of("A", lambda: bn.ext.background_task(int, key="w"))

    with pytest.raises(StreamlitAPIException) as info:
        run_of("A", lambda: bn.ext.background_task(str, key="w"))

    assert info.value.error_id == "task-key-conflict"


def test_a_session_that_ends_takes_its_tasks_with_it(fresh):
    release = threading.Event()
    task = run_of("A", lambda: bn.ext.background_task(lambda: release.wait(5), key="w"))

    from blitnoi import _runner

    _runner.end_session("A")
    release.set()
    wait_for(task)

    assert fresh == []  # a session that is gone reruns for nobody
    assert _background_tasks._tasks == {}


def test_an_app_that_starts_no_task_starts_no_thread(fresh):
    at = AppTest.from_string("import blitnoi as bn\nbn.text('plain')\n").run()

    assert not at.exception
    assert not [
        thread for thread in threading.enumerate() if "blitnoi-task" in thread.name
    ]


def test_an_apptest_script_reads_its_task_at_the_next_run(fresh):
    script = """
import time
import blitnoi as bn


def work():
    time.sleep(0.2)  # long enough that the first run shows it running
    return "landed"


task = bn.ext.background_task(work, key="w")
if task.done:
    bn.text(task.result)
else:
    bn.text("waiting")
"""
    at = AppTest.from_string(script).run()
    assert at.text[0].value == "waiting"

    deadline = time.monotonic() + 5
    while at.text[0].value == "waiting" and time.monotonic() < deadline:
        time.sleep(0.01)
        at.run()

    assert at.text[0].value == "landed"
    assert not at.exception


# Step 2: cancelling (FR-5), progress (FR-6) and the caps (FR-8).


def test_a_cooperative_function_stops_when_it_is_asked(fresh):
    started, stopped = threading.Event(), threading.Event()

    def work():
        started.set()
        for _ in range(1000):
            if bn.ext.task_cancelled():
                stopped.set()
                return "stopped early"
            time.sleep(0.005)
        return "ran to the end"

    task = run_of("A", lambda: bn.ext.background_task(work, key="w"))
    # Running: a task cancelled while it waits for a thread never runs,
    # which a loaded machine shows.
    assert started.wait(5)
    task.cancel()

    assert stopped.wait(5)
    assert (task.cancelled, task.status) == (True, "cancelled")
    assert task.result_or("dropped") == "dropped"  # what it returned is dropped
    assert not task.running


def test_cancelling_says_so_at_once_whatever_the_function_does(fresh):
    release = threading.Event()
    task = run_of("A", lambda: bn.ext.background_task(release.wait, key="w"))

    task.cancel()

    # The page does not wait for a function that has not noticed yet.
    assert task.status == "cancelled"
    release.set()


def test_a_function_that_never_asks_is_named_in_one_warning(fresh, caplog):
    release = threading.Event()

    def work():
        release.wait(5)
        return "ran to the end"

    task = run_of("A", lambda: bn.ext.background_task(work, key="deaf"))
    task.cancel()
    release.set()
    deadline = time.monotonic() + 5
    while not task._function_ended and time.monotonic() < deadline:
        time.sleep(0.005)

    # Only this task's: a deaf task of another test may end during this one.
    warnings = [
        record
        for record in caplog.records
        if record.levelname == "WARNING" and '"deaf"' in record.getMessage()
    ]
    assert len(warnings) == 1
    assert task.result_or("dropped") == "dropped"


def test_a_function_that_stops_when_asked_is_not_warned_about(fresh, caplog):
    def work():
        while not bn.ext.task_cancelled():
            time.sleep(0.005)

    task = run_of("A", lambda: bn.ext.background_task(work, key="polite"))
    task.cancel()
    deadline = time.monotonic() + 5
    while not task._function_ended and time.monotonic() < deadline:
        time.sleep(0.005)

    assert [
        record for record in caplog.records if '"polite"' in record.getMessage()
    ] == []


def test_a_coroutine_is_cancelled_at_its_next_await(fresh):
    import asyncio

    started = threading.Event()
    cleaned = threading.Event()

    async def work():
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cleaned.set()
            raise
        return "never"

    task = run_of("A", lambda: bn.ext.background_task(work, key="w"))
    assert started.wait(5)

    task.cancel()

    assert cleaned.wait(5)
    deadline = time.monotonic() + 5
    while not task._function_ended and time.monotonic() < deadline:
        time.sleep(0.005)
    assert task.status == "cancelled"
    assert task.exception is None  # a cancellation is not a failure


def test_a_task_that_never_started_is_cancelled_without_running(fresh, monkeypatch):
    """FR-5: a task cancelled before its thread runs it never calls the
    function. The thread is held back here, to have the window for sure."""
    called = []
    started = []
    monkeypatch.setattr(_background_tasks, "_start_thread", started.append)

    task = run_of(
        "A", lambda: bn.ext.background_task(called.append, args=(1,), key="w")
    )
    task.cancel()
    started[0]._run()  # the thread gets to it after the cancellation

    assert called == []
    assert task.status == "cancelled"


def test_cancelling_twice_or_after_the_end_changes_nothing(fresh):
    task = wait_for(run_of("A", lambda: bn.ext.background_task(int, key="w")))

    task.cancel()
    task.cancel()

    assert task.status == "done"
    assert task.result == 0


def test_a_session_that_ends_asks_its_tasks_to_stop(fresh):
    asked = threading.Event()

    def work():
        while not bn.ext.task_cancelled():
            time.sleep(0.005)
        asked.set()

    task = run_of("A", lambda: bn.ext.background_task(work, key="w"))

    from blitnoi import _runner

    _runner.end_session("A")

    assert asked.wait(5)
    assert task.status == "cancelled"
    assert fresh == []  # a session that is gone reruns for nobody


def test_progress_is_read_by_the_page_and_reruns_the_session(fresh):
    step = threading.Event()
    go = threading.Event()

    def work():
        bn.ext.task_progress(0.25, "a quarter")
        step.set()
        go.wait(5)
        bn.ext.task_progress(0.25)  # the same value, with no text
        bn.ext.task_progress(0.5)
        return "done"

    task = run_of("A", lambda: bn.ext.background_task(work, key="w"))
    assert step.wait(5)
    assert (task.progress, task.progress_text) == (0.25, "a quarter")
    assert fresh == [[("A", None)]]

    go.set()
    wait_for(task)

    # The text dropping and the value changing are two changes; the same
    # value with the same text is none. The last run carries the last value.
    assert task.progress == 0.5
    assert len(fresh) == 4  # the first report, the two changes, and the end


def test_a_progress_outside_its_range_is_refused(fresh):
    def work():
        raised = []
        for value in (-0.1, 1.5, "half", True):
            try:
                bn.ext.task_progress(value)
            except StreamlitAPIException as error:
                raised.append(error.error_id)
            else:
                raised.append("allowed")
        return raised

    task = wait_for(run_of("A", lambda: bn.ext.background_task(work, key="w")))

    assert task.result == ["task-progress-range"] * 4


def test_progress_and_cancelled_are_for_a_task_only(fresh):
    for call in (lambda: bn.ext.task_progress(0.5), bn.ext.task_cancelled):
        with pytest.raises(StreamlitAPIException) as info:
            call()
        assert info.value.error_id == "task-no-context"

    # Inside a run of the script, they are still not in a task.
    with pytest.raises(StreamlitAPIException) as info:
        run_of("A", lambda: bn.ext.task_progress(0.5))
    assert info.value.error_id == "task-no-context"


def test_a_session_holds_no_more_tasks_than_the_cap(fresh):
    _config._set_option("blitnoi.tasks.maxPerSession", 2, "config.toml")
    release = threading.Event()
    started = [
        run_of("A", lambda n=n: bn.ext.background_task(release.wait, key=f"w{n}"))
        for n in range(2)
    ]

    with pytest.raises(StreamlitAPIException) as info:
        run_of("A", lambda: bn.ext.background_task(release.wait, key="w2"))
    assert info.value.error_id == "task-limit"
    assert "maxPerSession" in str(info.value)

    # Cancelling one frees its place, as the message says.
    started[0].cancel()
    release.set()
    wait_for(started[1])
    third = run_of("A", lambda: bn.ext.background_task(int, key="w2"))

    assert wait_for(third).result == 0


def test_a_task_that_landed_holds_no_place(fresh):
    _config._set_option("blitnoi.tasks.maxPerSession", 1, "config.toml")

    for n in range(3):
        wait_for(run_of("A", lambda n=n: bn.ext.background_task(int, key=f"w{n}")))

    assert len(run_of("A", bn.ext.background_tasks)) == 3


def test_the_server_holds_no_more_tasks_than_its_cap(fresh):
    _config._set_option("blitnoi.tasks.maxTotal", 2, "config.toml")
    release = threading.Event()
    run_of("A", lambda: bn.ext.background_task(release.wait, key="w"))
    run_of("B", lambda: bn.ext.background_task(release.wait, key="w"))

    with pytest.raises(StreamlitAPIException) as info:
        run_of("C", lambda: bn.ext.background_task(release.wait, key="w"))

    assert info.value.error_id == "task-limit"
    assert "maxTotal" in str(info.value)
    release.set()


def test_a_cancelled_task_gives_its_place_up_after_the_grace(fresh):
    _config._set_option("blitnoi.tasks.maxPerSession", 1, "config.toml")
    _config._set_option("blitnoi.tasks.cancelGrace", 0.0, "config.toml")
    release = threading.Event()
    deaf = run_of("A", lambda: bn.ext.background_task(release.wait, key="deaf"))

    deaf.cancel()  # its function will not stop, but its place is not held

    other = run_of("A", lambda: bn.ext.background_task(int, key="other"))
    assert wait_for(other).result == 0
    # Detached from its session, it is no longer one of its tasks.
    assert list(run_of("A", bn.ext.background_tasks)) == ["other"]
    release.set()


def test_an_app_reaches_its_own_tasks_to_cancel_them(fresh):
    release = threading.Event()
    for n in range(3):
        run_of("A", lambda n=n: bn.ext.background_task(release.wait, key=f"w{n}"))

    tasks = run_of("A", bn.ext.background_tasks)
    for task in tasks.values():
        task.cancel()

    assert sorted(tasks) == ["w0", "w1", "w2"]
    assert all(task.status == "cancelled" for task in tasks.values())
    release.set()


def test_the_tasks_of_a_session_are_its_own(fresh):
    run_of("A", lambda: bn.ext.background_task(int, key="w"))
    run_of("B", lambda: bn.ext.background_task(int, key="w"))

    assert list(run_of("A", bn.ext.background_tasks)) == ["w"]
    with pytest.raises(StreamlitAPIException) as info:
        bn.ext.background_tasks()
    assert info.value.error_id == "task-outside-run"


# Step 3: superseding (FR-1), the result kept meanwhile (FR-4), timeouts
# (FR-1), the decorator (FR-2) and AppTest.wait_for_tasks (FR-12).


def test_the_same_arguments_do_not_start_the_task_again(fresh):
    calls = []

    def work(value):
        calls.append(value)
        return value * 2

    first = run_of(
        "A", lambda: bn.ext.background_task(work, args=(3,), key="w", supersede=True)
    )
    wait_for(first)
    again = run_of(
        "A", lambda: bn.ext.background_task(work, args=(3,), key="w", supersede=True)
    )

    assert again is first
    assert calls == [3]


def test_changed_arguments_supersede_the_task_and_keep_the_last_result(fresh):
    """AC-8: the previous run is cancelled, and `latest` still holds the
    last result while the new one is computed."""
    release = threading.Event()

    def work(value):
        if value == 1:
            return "first"
        release.wait(5)
        return f"run {value}"

    def start(value):
        return run_of(
            "A",
            lambda: bn.ext.background_task(
                work, args=(value,), key="w", supersede=True
            ),
        )

    first = wait_for(start(1))
    assert first.result == "first"

    # A task that has landed is not cancelled: it is replaced, and what it
    # found stays on the page as `latest`.
    second = start(2)
    assert second is not first
    assert second.running
    assert (second.latest, first.status) == ("first", "done")

    # Superseding one that is still running does cancel it.
    third = start(3)

    assert third is not second
    assert second.status == "cancelled"
    assert third.latest == "first"  # still the last success, across both
    release.set()
    wait_for(third)
    assert (third.result, third.latest) == ("run 3", "run 3")


def test_a_superseded_run_still_holds_its_place_while_it_runs(fresh):
    """Superseding hands the old run's place to the new one, but a run that
    will not stop keeps a place of its own until the grace is over: a page
    that supersedes at every keystroke cannot outgrow the caps."""
    _config._set_option("blitnoi.tasks.maxPerSession", 1, "config.toml")
    _config._set_option("blitnoi.tasks.maxTotal", 1, "config.toml")
    release = threading.Event()

    def deaf(value):
        release.wait(5)
        return value

    def start(value):
        return run_of(
            "A",
            lambda: bn.ext.background_task(
                deaf, args=(value,), key="w", supersede=True
            ),
        )

    first = start(1)
    second = start(2)  # takes the place of the first, which is asked to stop
    assert first.status == "cancelled"
    assert second.running

    with pytest.raises(StreamlitAPIException) as info:
        start(3)  # the first still runs: no third thread
    assert info.value.error_id == "task-limit"
    assert run_of("A", bn.ext.background_tasks)["w"] is second
    with pytest.raises(StreamlitAPIException):
        run_of("B", lambda: bn.ext.background_task(int, key="w"))

    # Once the first function ends, its place is free again.
    release.set()
    wait_for(second)
    deadline = time.monotonic() + 5
    while not first._function_ended and time.monotonic() < deadline:
        time.sleep(0.005)
    release.clear()
    third = start(3)
    assert third.running
    release.set()
    wait_for(third)


def test_a_superseded_run_gives_its_place_up_after_the_grace(fresh):
    _config._set_option("blitnoi.tasks.maxPerSession", 1, "config.toml")
    _config._set_option("blitnoi.tasks.cancelGrace", 0.0, "config.toml")
    release = threading.Event()

    def start(value):
        return run_of(
            "A",
            lambda: bn.ext.background_task(
                release.wait, args=(value,), key="w", supersede=True
            ),
        )

    start(5)
    start(6)
    third = start(7)

    assert third.running
    release.set()
    # The superseded functions end before the next test counts its own.
    deadline = time.monotonic() + 5
    while _background_tasks.task_stats()[1] and time.monotonic() < deadline:
        time.sleep(0.005)


def test_the_metrics_count_every_function_that_still_runs(fresh):
    """A function asked to stop runs on until it returns: superseded,
    cancelled or left by its session, its thread still counts (§9 Q6)."""
    release = threading.Event()
    started = threading.Barrier(5)  # the four functions, and this test

    def deaf(value):
        started.wait(5)
        release.wait(5)
        return value

    def start(session_id, value, key="w"):
        return run_of(
            session_id,
            lambda: bn.ext.background_task(
                deaf, args=(value,), key=key, supersede=True
            ),
        )

    start("A", 1)
    start("A", 2)  # supersedes the first
    start("B", 3)
    start("C", 4)
    started.wait(5)
    _background_tasks.forget_session("C")

    _, running, cancelled, _ = _background_tasks.task_stats()
    assert (running, cancelled) == (4, 2)

    release.set()
    deadline = time.monotonic() + 5
    while _background_tasks.task_stats()[1] and time.monotonic() < deadline:
        time.sleep(0.005)
    ended, running, cancelled, seconds = _background_tasks.task_stats()
    assert (running, cancelled) == (0, 0)
    assert ended == {"cancelled": 2, "done": 2}
    # Each function ran until it returned, past its cancellation too.
    assert seconds > 0


def test_superseding_compares_arguments_as_the_cache_does(fresh):
    pandas = pytest.importorskip("pandas")
    calls = []

    def work(frame):
        calls.append(len(frame))
        return len(frame)

    def start(frame):
        return run_of(
            "A",
            lambda: bn.ext.background_task(
                work, args=(frame,), key="w", supersede=True
            ),
        )

    first = wait_for(start(pandas.DataFrame({"a": [1, 2]})))
    # An equal frame, built again: the same arguments, so the same task.
    same = start(pandas.DataFrame({"a": [1, 2]}))
    assert same is first

    other = wait_for(start(pandas.DataFrame({"a": [1, 2, 3]})))
    assert other is not first
    assert calls == [2, 3]


def test_an_argument_that_cannot_be_hashed_says_so(fresh):
    class Opaque:
        __slots__ = ("thing",)

        def __init__(self):
            self.thing = threading.Lock()

    with pytest.raises(StreamlitAPIException) as info:
        run_of(
            "A",
            lambda: bn.ext.background_task(
                len, args=(Opaque(),), key="w", supersede=True
            ),
        )

    assert info.value.error_id == "task-args-unhashable"
    # Without supersede, the arguments are never compared, so nothing is hashed.
    assert run_of(
        "A", lambda: bn.ext.background_task(len, args=([1, 2],), key="w")
    ).result_or(None) in {2, None}


def test_a_timeout_cancels_the_task_and_says_so(fresh):
    release = threading.Event()

    task = run_of(
        "A",
        lambda: bn.ext.background_task(release.wait, key="w", timeout=0.05),
    )
    deadline = time.monotonic() + 5
    while task.running and time.monotonic() < deadline:
        time.sleep(0.005)

    assert (task.status, task.timed_out) == ("cancelled", True)
    assert task.result_or("dropped") == "dropped"
    release.set()


@pytest.mark.parametrize(
    "seconds",
    [math.nan, math.inf, -math.inf, 1e100, 10**1000],
    ids=["nan", "infinity", "negative-infinity", "huge-float", "huge-integer"],
)
@pytest.mark.parametrize("configured", [False, True])
def test_invalid_timeouts_are_refused_before_starting_work(
    fresh, monkeypatch, seconds, configured
):
    started = []
    monkeypatch.setattr(_background_tasks, "_start_thread", started.append)
    if configured:
        _config._set_option("blitnoi.tasks.defaultTimeout", seconds, "test")
    with pytest.raises(StreamlitAPIException) as info:
        run_of(
            "A",
            lambda: bn.ext.background_task(
                int, key="w", timeout=None if configured else seconds
            ),
        )
    assert info.value.error_id == "task-option-invalid"
    assert started == []
    assert _background_tasks.tasks_of("A") == []


@pytest.mark.parametrize("end_session", [False, True])
def test_cancellation_releases_the_timeout_thread(fresh, monkeypatch, end_session):
    # Hold the worker back: cancellation must release the timer even when
    # the function cannot finish, or its thread has not begun yet.
    monkeypatch.setattr(_background_tasks, "_start_thread", lambda task: None)
    task = run_of("A", lambda: bn.ext.background_task(int, key="w", timeout=3600))
    timer = task._timer
    try:
        if end_session:
            _background_tasks.forget_session("A")
        else:
            task.cancel()
        timer.join(timeout=1)
        assert not timer.is_alive()
        assert task.cancelled
        assert not task.timed_out
    finally:
        timer.cancel()
        timer.join(timeout=1)


def test_a_timer_start_failure_does_not_start_unbounded_work(fresh, monkeypatch):
    started = []
    monkeypatch.setattr(_background_tasks, "_start_thread", started.append)

    def exhausted(timer):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Timer, "start", exhausted)
    task = run_of("A", lambda: bn.ext.background_task(int, key="w", timeout=60))

    assert task.failed
    assert isinstance(task.exception, RuntimeError)
    assert started == []
    assert task._timer is None
    assert _background_tasks.task_stats()[1] == 0


def test_a_worker_start_failure_releases_its_timer(fresh, monkeypatch):
    timers = []

    def exhausted(task):
        timers.append(task._timer)
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(_background_tasks, "_start_thread", exhausted)
    task = run_of("A", lambda: bn.ext.background_task(int, key="w", timeout=60))

    assert task.failed
    assert isinstance(task.exception, RuntimeError)
    assert task._timer is None
    assert len(timers) == 1
    timers[0].join(timeout=1)
    assert not timers[0].is_alive()


def test_a_task_that_lands_in_time_is_not_timed_out(fresh):
    task = wait_for(
        run_of("A", lambda: bn.ext.background_task(int, key="w", timeout=5))
    )

    assert (task.done, task.timed_out) == (True, False)
    assert task.result == 0


def test_the_option_gives_the_timeout_of_a_call_that_names_none(fresh):
    _config._set_option("blitnoi.tasks.defaultTimeout", 0.05, "config.toml")
    release = threading.Event()

    task = run_of("A", lambda: bn.ext.background_task(release.wait, key="w"))
    deadline = time.monotonic() + 5
    while task.running and time.monotonic() < deadline:
        time.sleep(0.005)

    assert task.timed_out
    release.set()


def test_the_decorator_starts_a_task_of_its_own(fresh):
    calls = []

    @bn.ext.background_task()
    def work(value):
        calls.append(value)
        return value * 2

    def script():  # one call site, as a script has, run twice
        return work(3)

    first = wait_for(run_of("A", script))
    again = run_of("A", script)

    # The call site is the key, so the second run finds the same task.
    assert again is first
    assert first.result == 6
    assert calls == [3]
    assert work.__name__ == "work"


def test_two_call_sites_of_a_decorated_function_are_two_tasks(fresh):
    @bn.ext.background_task()
    def work(value):
        return value

    def script():
        return (run_first(), run_second())

    def run_first():
        return work(1)

    def run_second():
        return work(2)

    first, second = run_of("A", script)

    assert first is not second
    assert {wait_for(first).result, wait_for(second).result} == {1, 2}


def test_the_decorator_takes_the_same_arguments_as_the_call(fresh):
    release = threading.Event()

    @bn.ext.background_task(key="search", supersede=True)
    def search(text):
        if text == "a":
            return "found a"
        release.wait(5)
        return f"found {text}"

    first = wait_for(run_of("A", lambda: search("a")))
    second = run_of("A", lambda: search("b"))

    assert first.status == "cancelled" or first.done
    assert second.latest == "found a"
    assert list(run_of("A", bn.ext.background_tasks)) == ["search"]
    release.set()
    wait_for(second)


def test_apptest_waits_for_the_tasks_a_test_needs(fresh):
    script = """
import time
import blitnoi as bn


def work():
    time.sleep(0.2)
    return "landed"


task = bn.ext.background_task(work, key="w")
bn.text(task.result_or("waiting"))
"""
    at = AppTest.from_string(script).run()
    assert at.text[0].value == "waiting"

    at.wait_for_tasks()

    assert at.text[0].value == "landed"
    assert not at.exception


def test_apptest_says_which_tasks_it_waited_for_in_vain(fresh):
    release = threading.Event()
    script = """
import blitnoi as bn
import tests_release  # a handle the test holds

bn.ext.background_task(tests_release.wait, key="slow")
bn.text("started")
"""
    import sys
    import types

    module = types.ModuleType("tests_release")
    module.wait = lambda: release.wait(5)
    sys.modules["tests_release"] = module
    try:
        at = AppTest.from_string(script).run()
        with pytest.raises(RuntimeError, match="slow"):
            at.wait_for_tasks(timeout=0.2)
    finally:
        release.set()
        del sys.modules["tests_release"]


# The rerun a task asks for only reaches a browser through the server: a
# test's session is not one the server may rerun, so these run for real.

websockets = session_socket.websockets_module(pytest.importorskip("websockets"))


async def _runs_until(ws, marker, limit=60, timeout=30):
    """Every run of the page until one shows `marker`, or `limit` runs."""
    import asyncio

    from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

    runs, fragments, texts = [], [], []
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=timeout))
        kind = message.WhichOneof("type")
        if kind == "new_session":
            fragments, texts = list(message.metadata.run.fragment_ids), []
        elif kind == "delta" and message.delta.HasField("new_element"):
            element = message.delta.new_element
            if element.HasField("text"):
                texts.append(element.text.body)
        elif kind == "script_finished" and message.script_finished != (
            ForwardMsg.FINISHED_EARLY_FOR_RERUN
        ):
            runs.append((fragments, texts))
            if len(runs) >= limit or any(marker in text for text in texts):
                return runs


async def _runs(ws, count, timeout=30):
    """The next `count` runs of the page: each as (fragment ids announced,
    the texts it showed)."""
    import asyncio

    from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

    runs, fragments, texts = [], [], []
    while len(runs) < count:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=timeout))
        kind = message.WhichOneof("type")
        if kind == "new_session":
            fragments = list(message.metadata.run.fragment_ids)
            texts = []
        elif kind == "delta" and message.delta.HasField("new_element"):
            element = message.delta.new_element
            if element.HasField("text"):
                texts.append(element.text.body)
        elif kind == "script_finished" and message.script_finished != (
            ForwardMsg.FINISHED_EARLY_FOR_RERUN
        ):
            runs.append((fragments, texts))
    return runs


def _serve(tmp_path, script, port):
    import sys

    from server_utils import server

    app = tmp_path / "app.py"
    app.write_text(script, encoding="utf-8")
    return server(
        [
            sys.executable,
            "-m",
            "blitnoi",
            "run",
            str(app),
            "--server.headless=true",
            "--server.port",
            str(port),
        ],
        port,
    )


def _flow(port, count):
    import asyncio

    from blitnoi.proto.BackMsg_pb2 import BackMsg

    async def connect():
        async with websockets.connect(
            f"ws://127.0.0.1:{port}/_stcore/stream",
            subprotocols=["streamlit"],
            origin=f"http://127.0.0.1:{port}",
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            return await _runs(ws, count)

    return asyncio.run(connect())


SCRIPT = """import time
import blitnoi as bn


def work():
    time.sleep(0.3)
    return "landed"


task = bn.ext.background_task(work, key="w")
bn.text(task.result_or("waiting"))
"""

FRAGMENT_SCRIPT = """import time
import blitnoi as bn


def work():
    time.sleep(0.3)
    return "landed"


@bn.fragment
def panel():
    task = bn.ext.background_task(work, key="w")
    bn.text(task.result_or("waiting"))


bn.text("the page")
panel()
"""


def test_the_page_shows_the_result_without_anyone_asking(tmp_path):
    from server_utils import free_port

    port = free_port()
    with _serve(tmp_path, SCRIPT, port):
        first, second = _flow(port, 2)

    # The first run renders at once; the second comes from the task alone.
    assert first[1] == ["waiting"]
    assert second[1] == ["landed"]


def test_a_task_of_a_fragment_reruns_that_fragment_alone(tmp_path):
    from server_utils import free_port

    port = free_port()
    with _serve(tmp_path, FRAGMENT_SCRIPT, port):
        first, second = _flow(port, 2)

    assert (first[0], first[1]) == ([], ["the page", "waiting"])
    # The second run is the fragment's: it announces it, and the page's own
    # text is not sent again.
    assert len(second[0]) == 1
    assert second[1] == ["landed"]


PROGRESS_SCRIPT = """import time
import blitnoi as bn

REPORTS = 200


def work():
    for done in range(REPORTS):
        bn.ext.task_progress((done + 1) / REPORTS)
        time.sleep(0.005)  # about a second of reports in all
    return "landed"


task = bn.ext.background_task(work, key="w")
bn.text(task.result_or(f"{task.progress}"))
"""


def test_a_burst_of_progress_reruns_the_session_no_faster_than_the_interval(tmp_path):
    """AC-6: 200 reports in about a second, with the default interval of
    0.1 s, and the last run carries the last value."""
    import asyncio

    from server_utils import free_port

    from blitnoi.proto.BackMsg_pb2 import BackMsg

    port = free_port()

    async def flow():
        async with websockets.connect(
            f"ws://127.0.0.1:{port}/_stcore/stream",
            subprotocols=["streamlit"],
            origin=f"http://127.0.0.1:{port}",
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            began = time.monotonic()
            await ws.send(rerun.SerializeToString())
            # No more runs than reports, and those of the task's two ends.
            runs = await _runs_until(ws, "landed", limit=203)
            return runs, time.monotonic() - began

    with _serve(tmp_path, PROGRESS_SCRIPT, port):
        runs, seconds = asyncio.run(flow())

    # One run per 0.1 s at most, plus the first run and the one the task's
    # end asks for: far fewer than the 200 reports. The burst takes about a
    # second, and several on a machine whose short sleeps are long.
    assert len(runs) <= seconds / 0.1 + 3
    # And the page did move while the task worked: that is the point of FR-6.
    assert len(runs) >= 3
    assert runs[-1][1] == ["landed"]
    # The runs in between show progress that only moves forward.
    shown = [float(texts[0]) for _, texts in runs[1:-1]]
    assert shown == sorted(shown)


METRICS_SCRIPT = """import time
import blitnoi as bn

bn.ext.background_task(lambda: "landed", key="quick")
bn.ext.background_task(time.sleep, args=(30,), key="slow")
bn.text("started")
"""

PLAIN_SCRIPT = """import blitnoi as bn

bn.text("no task here")
"""


def _metrics(port) -> str:
    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/metrics") as answer:
        return answer.read().decode()


def test_the_metrics_count_the_tasks_once_an_app_starts_one(tmp_path):
    """FR-12: running, ended by status, and the seconds they have run."""
    from server_utils import free_port

    port = free_port()
    with _serve(tmp_path, METRICS_SCRIPT, port):
        _flow(port, 1)  # one run, which starts both tasks
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            scraped = _metrics(port)
            if "blitnoi_background_tasks_ended" in scraped:
                break
            time.sleep(0.1)

    assert 'blitnoi_background_tasks_ended_total{status="done"} 1' in scraped
    assert "blitnoi_background_tasks_running 1" in scraped  # the slow one
    assert "blitnoi_background_tasks_cancelled_running 0" in scraped
    assert "blitnoi_background_task_duration_seconds_total" in scraped


def test_an_app_without_tasks_reports_none_of_their_metrics(tmp_path):
    """C-1: what is not used registers nothing."""
    from server_utils import free_port

    port = free_port()
    with _serve(tmp_path, PLAIN_SCRIPT, port):
        _flow(port, 1)
        scraped = _metrics(port)

    assert "blitnoi_background_task" not in scraped
    assert "session_events_total" in scraped  # the rest is served as ever
