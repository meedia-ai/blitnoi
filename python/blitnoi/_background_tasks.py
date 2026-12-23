# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Background tasks, a Blitnoï extension (docs/specs/speci_issue_6687.md):
work that outlives the run that started it, owned by the session that did.

A script starts one with `bn.ext.background_task(fn, key="…")` and reads it
at the next run: the same key is the same task, not a new one (FR-1). When
the function returns or raises, the session reruns by itself and the page
shows the result (FR-7). The function returns data; it draws nothing, and
the commands that would draw raise inside it (FR-9).

Steps 1 to 3 of §7.3: starting a task, reading it, the rerun when it lands,
cooperative cancellation, progress, the caps, superseding a task whose
arguments changed, the result kept meanwhile, timeouts and the decorator.
The metrics and the full guide come next.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import itertools
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, cast

from blitnoi import _blitnoi, _observability
from blitnoi._state import background_task_context, current
from blitnoi.errors import StreamlitAPIException

if TYPE_CHECKING:
    from blitnoi._state import RunContext

_LOGGER = logging.getLogger(__name__)

RUNNING = "running"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"

# The tasks of each session, by key. A task gets a thread of its own, which
# the caps bound (FR-8), and which is a daemon: a function that will not stop
# must not keep the server from shutting down. An app that starts no task
# starts no thread (C-1).
_lock = threading.Lock()
_tasks: dict[str, dict[str, BackgroundTask]] = {}
# The runs a supersession replaced while their function still ran: no longer
# a task of their key, but a thread all the same, which keeps its place in
# the caps as a cancelled task does (FR-5, FR-8).
_superseded: dict[str, list[BackgroundTask]] = {}
# What `/_stcore/metrics` reports once an app uses tasks (FR-12): how many
# ended each way, and how long they ran in all. `None` until the first task,
# so that an app that starts none registers nothing (C-1).
_counts: dict[str, int] | None = None
_seconds_run = 0.0
# The tasks whose function runs now, whatever became of the task: cancelled,
# superseded, or of a session that ended. These are the threads the process
# spends, which `running` reports (FR-12, §9 Q6).
_calls: set[BackgroundTask] = set()


class BackgroundTask:
    """Blitnoï extension: a call of a function that outlives the run that
    started it (docs/specs/speci_issue_6687.md, FR-3).

    `bn.ext.background_task` returns one; a script reads its state rather
    than building it:

        task = bn.ext.background_task(slow_query, args=(params,), key="query")
        if task.running:
            bn.info("Querying…")
        elif task.done:
            bn.dataframe(task.result)
        elif task.failed:
            bn.error(str(task.exception))
    """

    def __init__(
        self,
        key: str,
        function: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        session_id: str,
        fragment_id: str,
    ) -> None:
        self.key = key
        self._function = function
        self._args = args
        self._kwargs = kwargs
        self._session_id = session_id
        # The fragment the call was in, which reruns alone when the task
        # lands; "" for a call in the page's run (FR-7).
        self._fragment_id = fragment_id
        self._lock = threading.Lock()
        self._status = RUNNING
        self._result: Any = None
        self._exception: BaseException | None = None
        self._started = time.monotonic()
        self._ended: float | None = None
        # A session that ended takes its tasks with it: what they return
        # reruns nobody (FR-8).
        self._detached = False
        # The span of the run that started the task, which the task's own
        # trace links to (Blitnoï extension, docs/specs/speci_issue_9159.md,
        # FR-17).
        self._trace_link = _observability.span_link()
        # Progress, as the function last reported it (FR-6).
        self._progress: float | None = None
        self._progress_text: str | None = None
        # Cancellation (FR-5): what was asked, when, whether the function
        # asked in return, and the handles that stop it — the pool's future
        # while it waits its turn, and the loop and task of a coroutine.
        self._cancel_asked = False
        self._cancelled_at: float | None = None
        self._function_checked = False
        self._warned = False
        self._call_started = False
        self._call_began: float | None = None
        self._function_ended = False
        self._async_loop: Any = None
        self._async_task: Any = None
        # The most recent successful result of this key, kept across
        # supersessions so that a page can show it while the next is
        # computed (FR-4).
        self._latest: Any = None
        # What the arguments hash to, which `supersede` compares (FR-1).
        self._fingerprint: str | None = None
        # The timeout, which cancels the task when it is exceeded (FR-1).
        self._timer: Any = None
        self._timed_out = False

    # Reading it (FR-3).

    @property
    def status(self) -> str:
        """`"running"`, `"done"`, `"failed"` or `"cancelled"`."""
        with self._lock:
            return self._status

    @property
    def running(self) -> bool:
        """Whether the function has yet to return."""
        return self.status == RUNNING

    @property
    def done(self) -> bool:
        """Whether it returned, so that `result` holds its value."""
        return self.status == DONE

    @property
    def failed(self) -> bool:
        """Whether it raised, so that `exception` holds what it raised."""
        return self.status == FAILED

    @property
    def cancelled(self) -> bool:
        """Whether it was cancelled and has stopped."""
        return self.status == CANCELLED

    @property
    def result(self) -> Any:
        """What the function returned.

        Raises while it runs, as `task-not-done`; raises what the function
        raised when it failed, as a `Future` does.
        """
        with self._lock:
            if self._status == DONE:
                return self._result
            if self._status == FAILED and self._exception is not None:
                raise self._exception
            raise _not_done(self.key, self._status)

    def result_or(self, default: Any = None) -> Any:
        """What the function returned, or `default` while it has not."""
        with self._lock:
            return self._result if self._status == DONE else default

    @property
    def exception(self) -> BaseException | None:
        """What the function raised, with its traceback; `None` otherwise."""
        with self._lock:
            return self._exception

    @property
    def latest(self) -> Any:
        """The most recent successful result of this key, kept across
        supersessions and reruns, so that a page can show the data it has
        while the next is computed (FR-4):

            data = task.result if task.done else task.latest
        """
        with self._lock:
            return self._latest

    @property
    def timed_out(self) -> bool:
        """Whether the task was cancelled because its `timeout` ran out,
        rather than by the app (FR-1)."""
        with self._lock:
            return self._timed_out

    @property
    def progress(self) -> float | None:
        """What the function last reported, in `[0, 1]`; `None` until it
        reports (FR-6)."""
        with self._lock:
            return self._progress

    @property
    def progress_text(self) -> str | None:
        """The text that came with the progress, for the page to show."""
        with self._lock:
            return self._progress_text

    @property
    def elapsed(self) -> float:
        """Seconds since the task started, frozen when it ended."""
        with self._lock:
            ended = self._ended if self._ended is not None else time.monotonic()
            return ended - self._started

    def __repr__(self) -> str:
        return f"<BackgroundTask {self.key!r} {self.status}>"

    # Cancelling it (FR-5).

    def cancel(self) -> None:
        """Blitnoï extension: asks the task to stop, and returns at once.

        A task still waiting for a thread never runs. A running one is
        asked, not killed: Python cannot interrupt a thread. Its function
        learns of it from `bn.ext.task_cancelled()`, and a coroutine gets
        `asyncio.CancelledError` at its next `await`. A function that never
        asks runs to the end, and what it returns is dropped.

        The page sees the task cancelled at once, whatever its function
        still does.
        """
        self._cancel(timed_out=False)

    def _cancel(self, *, timed_out: bool) -> None:
        with self._lock:
            if self._status != RUNNING:
                return
            self._timed_out = timed_out
            self._cancel_asked = True
            self._cancelled_at = time.monotonic()
            self._status = CANCELLED
            self._result = None
            self._ended = self._cancelled_at
            loop, task = self._async_loop, self._async_task
            timer, self._timer = self._timer, None
            detached = self._detached
        if timer is not None:
            timer.cancel()
        if loop is not None and task is not None:
            # The loop is the task's own, on its thread (C-6).
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(task.cancel)
        if not detached:
            _rerun(self._session_id, self._fragment_id, unless_running_here=True)

    def _start_timer(self, timeout: float) -> None:
        """Cancels the task when `timeout` seconds have passed (FR-1)."""
        if sys.platform == "emscripten":
            # No threads in the browser (docs/specs/wasm_spike.md): the task
            # runs synchronously, and no timer could interrupt it.
            return
        timer = threading.Timer(timeout, self._time_out)
        timer.daemon = True
        with self._lock:
            if self._status != RUNNING:
                return
            self._timer = timer
        timer.start()

    def _time_out(self) -> None:
        self._cancel(timed_out=True)

    def _was_asked_to_stop(self) -> bool:
        """Whether the task was asked to stop, as the metrics read it: unlike
        `_asked_to_stop`, the function is not taken to have asked."""
        with self._lock:
            return self._cancel_asked

    def _asked_to_stop(self) -> bool:
        """What `bn.ext.task_cancelled()` answers, and the fact that the
        function asked, which is how a function that never asks is told
        apart from one that stopped when it was told to (FR-5)."""
        with self._lock:
            if self._cancel_asked:
                self._function_checked = True
            return self._cancel_asked

    # Reporting progress (FR-6).

    def _report(self, value: float, text: str | None) -> None:
        with self._lock:
            if value == self._progress and text == self._progress_text:
                return
            self._progress = value
            self._progress_text = text
            quiet = self._detached or self._status != RUNNING
        if not quiet:
            _rerun(self._session_id, self._fragment_id)

    # Running it.

    def _run(self) -> None:
        """The thread's work: the function, then the rerun it owes."""
        with self._lock:
            asked = self._cancel_asked
            if asked:  # cancelled before it ran (FR-5)
                self._function_ended = True
            else:
                self._call_started = True
                self._call_began = time.monotonic()
        if asked:
            _count_ended(CANCELLED, 0.0, None)
            return
        with _lock:
            _calls.add(self)
        token = background_task_context.set(self)
        status, result, error = DONE, None, None
        with _observability.task_span(self._function, self._trace_link) as failed:
            try:
                result = self._call()
            except asyncio.CancelledError:
                # A coroutine that was asked to stop did (FR-5): that is not
                # a failure, and cancel() has already said so.
                status, result = CANCELLED, None
            except BaseException as raised:  # noqa: BLE001 (it becomes a value)
                status, error = FAILED, raised
                failed(raised)
            finally:
                background_task_context.reset(token)
        self._finish(status, result, error)

    def _call(self) -> Any:
        """The function itself. A coroutine function gets a loop of its own,
        on this thread: the session's loop only advances while a run does,
        and a task outlives its run (C-6)."""
        if not inspect.iscoroutinefunction(self._function):
            return self._function(*self._args, **self._kwargs)
        with asyncio.Runner() as runner:
            return runner.run(self._awaited(runner.get_loop()))

    async def _awaited(self, loop: Any) -> Any:
        """The coroutine, with its loop and its task kept where `cancel()`
        can reach them from the script's thread."""
        with self._lock:
            self._async_loop = loop
            self._async_task = asyncio.current_task()
            asked = self._cancel_asked
        if asked:  # cancelled between the submission and the first await
            raise asyncio.CancelledError
        try:
            return await self._function(*self._args, **self._kwargs)
        finally:
            with self._lock:
                self._async_loop = self._async_task = None

    def _finish(self, status: str, result: Any, error: BaseException | None) -> None:
        """Records what the function left, and reruns the owning session.

        A task that was asked to stop keeps what `cancel()` decided: what
        its function returned afterwards is dropped (FR-5).
        """
        ran_past = None
        with self._lock:
            self._function_ended = True
            if self._cancel_asked:
                if not self._warned and not self._function_checked:
                    if status != CANCELLED and self._cancelled_at is not None:
                        ran_past = time.monotonic() - self._cancelled_at
                    self._warned = True
                return_early = True
            elif self._status != RUNNING:
                return_early = True
            else:
                return_early = False
                self._status = status
                self._result = result
                self._exception = error
                self._ended = time.monotonic()
                if status == DONE:
                    self._latest = result  # kept until the next one (FR-4)
            timer, self._timer = self._timer, None
            detached = self._detached
            ended_as = CANCELLED if self._cancel_asked else status
            # The time the function ran, past a cancellation too: the
            # thread was spent all the same.
            began = self._call_began
        if timer is not None:
            timer.cancel()
        seconds = 0.0 if began is None else time.monotonic() - began
        _count_ended(ended_as, seconds, self)
        if ran_past is not None:
            _LOGGER.warning(
                'The background task "%s" was cancelled but ran on for %.1f s: '
                "its function never called bn.ext.task_cancelled(), so nothing "
                "could stop it. What it returned was dropped.",
                self.key,
                ran_past,
            )
        if not return_early and not detached:
            _rerun(self._session_id, self._fragment_id)

    def _holds_a_slot(self, grace: float) -> bool:
        """Whether the task still takes one of the places the caps count: a
        running one does, and a cancelled one does until its function stops
        or the grace runs out, after which it is only detached (FR-5, FR-8)."""
        with self._lock:
            if self._function_ended:  # its thread is free again
                return False
            if self._status == RUNNING:
                return True
            if self._cancelled_at is None:
                return False
            return (time.monotonic() - self._cancelled_at) < grace

    def _detach(self) -> None:
        with self._lock:
            self._detached = True


def background_task(
    function: Callable[..., Any] | None = None,
    *,
    args: tuple[Any, ...] = (),
    kwargs: dict[str, Any] | None = None,
    key: str | None = None,
    supersede: bool = False,
    timeout: float | None = None,
) -> Any:
    """Blitnoï extension: runs `function` beside the app, and reruns this
    session when it lands (docs/specs/speci_issue_6687.md, FR-1).

    The call returns at once, with a `BackgroundTask` whose state the page
    renders. Called again with the same `key` in the same session, it
    returns the same task and does not call `function` again, so a rerun
    shows what is already running rather than starting it over. Without a
    `key`, the call site is the key, which is stable across the reruns of a
    script and of a fragment.

        task = bn.ext.background_task(slow_query, args=(params,), key="query")
        if task.running:
            bn.info("Querying…")
        elif task.done:
            bn.dataframe(task.result)
        elif task.failed:
            bn.error(str(task.exception))

    `supersede=True` starts the function again when the arguments change:
    the task running with the old ones is cancelled, and `task.latest` still
    holds the last result while the new one is computed. The arguments are
    hashed as `st.cache_data` hashes them.

    `timeout`, in seconds, cancels the task when it is exceeded, and
    `task.timed_out` says that is what happened;
    `blitnoi.tasks.defaultTimeout` gives the timeout of the calls that name
    none.

    Written with parentheses, and no function, it decorates instead:

        @bn.ext.background_task(supersede=True)
        def slow_query(params): ...

        task = slow_query(params)      # the same, with the call site as key

    The function returns data. It may query, fetch and compute, but the
    commands that draw, `st.session_state` and the widgets raise inside it
    (FR-9): the script renders what it returns.

    A coroutine function runs on a loop of its own, in the thread the task
    gets, so that it advances between the reruns (C-6). Tasks belong to
    their session and end with it.
    """
    if function is None:  # the decorator form: @bn.ext.background_task(...)

        def decorate(decorated: Callable[..., Any]) -> Callable[..., BackgroundTask]:
            @functools.wraps(decorated)
            def start(*call_args: Any, **call_kwargs: Any) -> BackgroundTask:
                return cast(
                    "BackgroundTask",
                    background_task(
                        decorated,
                        args=call_args,
                        kwargs=call_kwargs,
                        key=key,
                        supersede=supersede,
                        timeout=timeout,
                    ),
                )

            return start

        return decorate

    context = current()
    session_id = context.session_id if context is not None else None
    if context is None or session_id is None:
        raise StreamlitAPIException(
            "bn.ext.background_task() must be called from the app script, a "
            "fragment or a callback.",
            error_id="task-outside-run",
        )
    if not callable(function):
        raise StreamlitAPIException(
            f"bn.ext.background_task() takes a function, not {type(function).__name__}.",
            error_id="task-not-callable",
        )
    explicit = key is not None
    task_key = key if key is not None else _call_site_key(context)
    arguments = (tuple(args), dict(kwargs or {}))
    fingerprint = _fingerprint(function, arguments) if supersede else None
    seconds = _timeout_seconds(timeout)
    with _lock:
        session_tasks = _tasks.setdefault(session_id, {})
        existing = session_tasks.get(task_key)
        if existing is not None:
            if explicit and _identity(existing._function) != _identity(function):
                raise StreamlitAPIException(
                    f'The key "{task_key}" is already used by another '
                    "background task in this session.",
                    error_id="task-key-conflict",
                )
            if not supersede or existing._fingerprint == fingerprint:
                return existing
            superseded, latest = existing, existing.latest
        else:
            superseded, latest = None, None
        _check_the_caps(session_id, session_tasks, replacing=superseded)
        task = BackgroundTask(
            task_key,
            function,
            arguments[0],
            arguments[1],
            session_id,
            context.fragment_id or "",
        )
        task._fingerprint = fingerprint
        task._latest = latest
        session_tasks[task_key] = task
        if superseded is not None and not superseded._function_ended:
            _superseded.setdefault(session_id, []).append(superseded)
        if _counts is None:
            globals()["_counts"] = {}
    if superseded is not None:
        # The arguments changed: what was computed for the old ones is of no
        # use, and its place goes to the new run (FR-1).
        superseded.cancel()
    try:
        # Reserve the timeout thread before starting work: if it cannot be
        # created, the function must not run without its requested deadline.
        if seconds:
            task._start_timer(seconds)
        _start_thread(task)
    except RuntimeError as error:
        # No thread to be had: the task never runs, and says so rather than
        # staying "running" for good.
        task._finish(FAILED, None, error)
        return task
    return task


# The key of a call that gave none: where it is written, and which call of
# that line this run makes, so that a task in a loop needs no naming and a
# task in a fragment is the same task at the fragment's next run (FR-1).


def _call_site_key(context: RunContext) -> str:
    frame = inspect.currentframe()
    site = "background_task"
    # Out of this module: past _call_site_key, background_task, and the
    # wrapper the decorator made, so that a decorated function is named by
    # where the app calls it and not by where the wrapper is written.
    while frame is not None and frame.f_globals.get("__name__") == __name__:
        frame = frame.f_back
    if frame is not None:
        site = f"{frame.f_code.co_filename}:{frame.f_lineno}"
    counters = _call_counters(context)
    index = counters.get(site, 0)
    counters[site] = index + 1
    return f"{site}#{index}"


def _call_counters(context: RunContext) -> dict[str, int]:
    counters = getattr(context, "_task_call_sites", None)
    if counters is None:
        counters = {}
        # The run owns it.
        context._task_call_sites = counters  # type: ignore[attr-defined]  # noqa: SLF001  # ty: ignore[missing-attribute]
    return counters


def task_progress(value: float, text: str | None = None) -> None:
    """Blitnoï extension: reports how far a background task has got, in
    `[0, 1]` (docs/specs/speci_issue_6687.md, FR-6).

    The page shows it as `task.progress`, and the owning session reruns when
    the report changes, at most once per
    `blitnoi.tasks.minRerunInterval` seconds:

        def slow_query(chunks):
            for done, chunk in enumerate(chunks, start=1):
                if bn.ext.task_cancelled():
                    return None
                bn.ext.task_progress(done / len(chunks), f"{done} of {len(chunks)}")

    Only a task's own function may call it.
    """
    task = _running_task("bn.ext.task_progress()")
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0.0 <= float(value) <= 1.0
    ):
        raise StreamlitAPIException(
            f"Progress must be between 0.0 and 1.0, not {value!r}.",
            error_id="task-progress-range",
        )
    task._report(float(value), text)


def task_cancelled() -> bool:
    """Blitnoï extension: whether this background task has been asked to stop
    (docs/specs/speci_issue_6687.md, FR-5).

    Python cannot interrupt a thread, so a task stops because its function
    asks and returns. A function that never asks runs to the end, and what
    it returns is dropped. A coroutine need not ask: it gets
    `asyncio.CancelledError` at its next `await`.
    """
    return _running_task("bn.ext.task_cancelled()")._asked_to_stop()


def background_tasks() -> dict[str, BackgroundTask]:
    """Blitnoï extension: this session's background tasks, by key
    (docs/specs/speci_issue_6687.md, FR-8), for an app that wants to cancel
    them all:

        for task in bn.ext.background_tasks().values():
            task.cancel()
    """
    context = current()
    session_id = context.session_id if context is not None else None
    if session_id is None:
        raise StreamlitAPIException(
            "bn.ext.background_tasks() must be called from the app script, a "
            "fragment or a callback.",
            error_id="task-outside-run",
        )
    with _lock:
        return dict(_tasks.get(session_id, {}))


def _running_task(name: str) -> BackgroundTask:
    task = background_task_context.get()
    if task is None:
        raise StreamlitAPIException(
            f"{name} can only be called from a background task.",
            error_id="task-no-context",
        )
    return cast("BackgroundTask", task)


def _check_the_caps(
    session_id: str,
    session_tasks: dict[str, BackgroundTask],
    replacing: BackgroundTask | None = None,
) -> None:
    """Refuses a task over the caps rather than queueing it, so that the app
    decides what to do (FR-8). Called under `_lock`.

    A run that supersedes `replacing` takes its place: the two are asked to
    stop and to start at the same instant. Runs superseded before it still
    count while their function runs, within the grace (FR-5)."""
    grace = _seconds("blitnoi.tasks.cancelGrace")
    # A cancelled task whose function will not stop keeps its place for the
    # grace, then is only detached from its session (FR-5).
    for key, task in list(session_tasks.items()):
        if (
            not task._holds_a_slot(grace)
            and task.status == CANCELLED
            and task._call_started
            and not task._function_ended
        ):
            del session_tasks[key]
            task._detach()
    for owner, replaced in list(_superseded.items()):
        kept = [task for task in replaced if task._holds_a_slot(grace)]
        if kept:
            _superseded[owner] = kept
        else:
            del _superseded[owner]

    def held_by(owner: str, tasks: Iterable[BackgroundTask]) -> int:
        return sum(
            1
            for task in itertools.chain(tasks, _superseded.get(owner, ()))
            if task is not replacing and task._holds_a_slot(grace)
        )

    held = held_by(session_id, session_tasks.values())
    per_session = _count("blitnoi.tasks.maxPerSession")
    if per_session and held >= per_session:
        raise StreamlitAPIException(
            f"This session already holds {held} background tasks "
            "(blitnoi.tasks.maxPerSession). Cancel one before starting another.",
            error_id="task-limit",
        )
    total = sum(
        held_by(owner, _tasks.get(owner, {}).values())
        for owner in _tasks.keys() | _superseded.keys()
    )
    if total >= _max_total():
        raise StreamlitAPIException(
            f"The server already runs {total} background tasks "
            "(blitnoi.tasks.maxTotal). It takes no more until one ends.",
            error_id="task-limit",
        )


def _fingerprint(
    function: Callable[..., Any], arguments: tuple[tuple[Any, ...], dict[str, Any]]
) -> str:
    """What `supersede` compares: the arguments, hashed as `st.cache_data`
    hashes its own, so that a dataframe or an array is compared by what it
    holds (FR-1)."""
    from blitnoi import _caching  # noqa: PLC0415 (import cycle)

    hasher = _caching._fast_hasher()
    args, kwargs = arguments
    try:
        for value in (*args, *sorted(kwargs.items())):
            _caching.update_hash(
                value, hasher=hasher, cache_type="cache_data", hash_source=function
            )
    except Exception as error:  # noqa: BLE001 (its type is the caching layer's)
        raise StreamlitAPIException(
            "bn.ext.background_task(supersede=True) compares the arguments, "
            f"and one of them cannot be hashed: {error}. Pass something "
            "hashable, or leave supersede out and give the task a key of "
            "your own.",
            error_id="task-args-unhashable",
        ) from None
    return hasher.hexdigest()


def _timeout_seconds(timeout: float | None) -> float:
    """The timeout of this call, or the one the options give (FR-1, FR-10)."""
    if timeout is None:
        return _seconds("blitnoi.tasks.defaultTimeout")
    return _positive(timeout, "background_task(timeout=…)")


def _identity(function: Callable[..., Any]) -> tuple[Any, ...]:
    """What makes two calls the same function (FR-11, `task-key-conflict`).

    Not the object: a script defines its functions again at every run, and
    the task started by the previous run must still be the same task. Where
    the function is written does not move, so that is the identity; two
    functions of one line, which a decorator or a factory can make, are told
    apart by their name.
    """
    while isinstance(function, functools.partial):
        function = function.func
    code = getattr(function, "__code__", None)
    if code is not None:
        return (code.co_filename, code.co_firstlineno, code.co_qualname)
    # A class is called to build one of its instances, and is its own
    # identity; anything else callable is identified by its class.
    kind = function if isinstance(function, type) else type(function)
    return (getattr(kind, "__module__", ""), getattr(kind, "__qualname__", ""))


def _not_done(key: str, status: str) -> StreamlitAPIException:
    if status == RUNNING:
        message = (
            f'The background task "{key}" is still running. Check task.done '
            "first, or use task.result_or(default)."
        )
    else:
        message = (
            f'The background task "{key}" is {status} and has no result. '
            "Check task.done first, or use task.result_or(default)."
        )
    return StreamlitAPIException(message, error_id="task-not-done")


def _rerun(
    session_id: str, fragment_id: str, *, unless_running_here: bool = False
) -> None:
    """Reruns the session the task belongs to: its fragment alone when the
    call was in one, at most once per interval (FR-7).

    `unless_running_here` leaves the run in progress alone: a script that
    cancels a task renders what it decided at the end of that same run, as
    `st.rerun()` is the script's own to call.
    """
    if unless_running_here:
        context = current()
        if context is not None and context.session_id == session_id:
            return
    fragments = [fragment_id] if fragment_id else None
    try:
        _blitnoi.rerun_sessions([(session_id, fragments)], _min_interval(session_id))
    except Exception:
        _LOGGER.warning("A background task could not rerun its session.", exc_info=True)


def _min_interval(session_id: str) -> float:
    """The shortest time between two of this session's reruns. A session
    that also follows shared state is held to the larger of the two
    intervals, so that setting one never makes the other source faster than
    it was (FR-7)."""
    from blitnoi import _config, _server_state  # noqa: PLC0415 (import cycle)

    interval = _positive(
        _config.get_option("blitnoi.tasks.minRerunInterval"),
        "blitnoi.tasks.minRerunInterval",
    )
    if _server_state.follows_any(session_id):
        interval = max(
            interval,
            _positive(
                _config.get_option("blitnoi.serverstate.minRerunInterval"),
                "blitnoi.serverstate.minRerunInterval",
            ),
        )
    return interval


def _seconds(option: str) -> float:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    return _positive(_config.get_option(option), option)


def _count(option: str) -> int:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    value = _config.get_option(option)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StreamlitAPIException(
            f"{option} must be 0 or a positive number of tasks, not {value!r}.",
            error_id="task-option-invalid",
        )
    return value


def _positive(value: Any, option: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= threading.TIMEOUT_MAX
    ):
        raise StreamlitAPIException(
            f"{option} must be a finite number of seconds between 0 and "
            f"{threading.TIMEOUT_MAX}, not {value!r}.",
            error_id="task-option-invalid",
        )
    return float(value)


def _start_thread(task: BackgroundTask) -> None:
    """The thread a task runs on: its own, and a daemon, so that a function
    that will not stop cannot hold the server open (FR-5, FR-8)."""
    if sys.platform == "emscripten":
        # No threads in the browser (docs/specs/wasm_spike.md): the task
        # runs here, now, and the call returns with its result in hand.
        task._run()
        return
    threading.Thread(
        target=task._run, name=f"blitnoi-task {task.key}", daemon=True
    ).start()


def _max_total() -> int:
    return _count("blitnoi.tasks.maxTotal") or 16 * (os.cpu_count() or 1)


def _count_ended(status: str, seconds: float, task: BackgroundTask | None) -> None:
    """Records a task that ended, and the function it ran, for the metrics
    (FR-12)."""
    global _seconds_run  # noqa: PLW0603 (the process's own count)
    with _lock:
        if task is not None:
            _calls.discard(task)
        if _counts is not None:
            _counts[status] = _counts.get(status, 0) + 1
            _seconds_run += seconds


def task_stats() -> tuple[dict[str, int], int, int, float] | None:
    """The tasks that ended, by status; how many functions run now, and how
    many of them were cancelled, superseded or left by their session, and
    run on all the same; and the seconds the functions have run in all.
    `None` until an app starts one (FR-12, C-1, §9 Q6)."""
    with _lock:
        if _counts is None:
            return None
        calls = list(_calls)
        seconds = _seconds_run
        counts = dict(_counts)
    cancelled = sum(1 for task in calls if task._was_asked_to_stop())
    return counts, len(calls), cancelled, seconds


def tasks_of(session_id: str) -> list[BackgroundTask]:
    """A session's tasks, for the test harness (FR-12)."""
    with _lock:
        return list(_tasks.get(session_id, {}).values())


def forget_session(session_id: str) -> None:
    """Drops a session's tasks when it ends: what they still compute reruns
    nobody, and nothing of theirs outlives the session (FR-8)."""
    with _lock:
        session_tasks = _tasks.pop(session_id, None)
        _superseded.pop(session_id, None)
    for task in (session_tasks or {}).values():
        task._detach()  # noqa: SLF001 (this module owns the task)
        task.cancel()


def _reset() -> None:
    """Forgets every task and asks them all to stop, for the tests."""
    global _counts, _seconds_run
    with _lock:
        sessions = list(_tasks.values())
        _tasks.clear()
        _superseded.clear()
        _calls.clear()
        _counts, _seconds_run = None, 0.0
    for session_tasks in sessions:
        for task in session_tasks.values():
            task._detach()  # noqa: SLF001 (this module owns the task)
            task.cancel()


__all__ = [
    "BackgroundTask",
    "background_task",
    "background_tasks",
    "task_cancelled",
    "task_progress",
]
