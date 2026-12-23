# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Native asyncio, a Blitnoï extension (docs/specs/speci_issue_8488.md):
what a Streamlit API does with an async callable it is given.

Detection is by result, never by `inspect.iscoroutinefunction`, so that a
`functools.partial`, a lambda that returns a coroutine and an object with an
`async def __call__` all work (FR-11). Awaitables that are not coroutines,
such as a Task already bound to a loop of the script's, are left alone: on
Streamlit they are, and awaiting them here could block the run or raise
"attached to a different loop" in a script that is valid there (P-1).
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import threading
from collections.abc import Callable, Coroutine, Generator
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar, cast

from blitnoi.errors import StreamlitAPIException

if TYPE_CHECKING:
    from blitnoi._state import RunContext


def enabled() -> bool:
    """Whether the extension is on (FR-18)."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    return bool(_config.get_option("blitnoi.runner.nativeAsyncio"))


def is_coroutine(value: Any) -> bool:
    """Whether what a call returned is a coroutine Blitnoï should run."""
    return inspect.iscoroutine(value) and enabled()


def loop_of_run(api: str) -> asyncio.AbstractEventLoop:
    """The event loop of the session whose run is on this thread. A thread
    with no run of its own -- a parallel fragment's worker, a thread the
    script started -- has no session loop to run anything on (FR-17)."""
    from blitnoi._runner import session_event_loop  # noqa: PLC0415 (import cycle)
    from blitnoi._state import current  # noqa: PLC0415 (import cycle)

    context = current()
    if context is None or context.session_id is None or context.is_parallel_worker:
        raise StreamlitAPIException(
            f"{api} received an async function, which can only run on the "
            "script's thread. Call it from the script, or pass a regular "
            "function.",
            error_id="async-callable-outside-script-thread",
        )
    loop = session_event_loop(context.session_id)
    if context.async_run is None:
        context.async_run = Run(context, loop)
    return loop


def running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def run_now(coroutine: Any, api: str) -> Any:
    """Runs a coroutine to completion on the session loop, for a call made
    where that loop is not running: a callback phase, or a plain script
    (FR-12). What it raises reaches the caller as a sync call's would, so
    `st.rerun()` and `st.stop()` inside it behave as they always have."""
    try:
        loop = loop_of_run(api)
    except BaseException:
        coroutine.close()
        raise
    from blitnoi._state import current

    # loop_of_run found the run.
    cast("RunContext", current()).async_run.activate()
    return drive(coroutine, loop)


def refuse_parallel_fragment() -> StreamlitAPIException:
    """`@st.fragment(parallel=True)` on an async function (FR-15, FR-17)."""
    return StreamlitAPIException(
        "Async fragments cannot use `parallel=True`. They already run "
        "concurrently on the session's event loop: call them from an async "
        "script and await them together.",
        error_id="fragment-async-parallel-unsupported",
    )


class SessionTask(asyncio.Task[Any]):
    """A Task with an actionable error when a script crosses session loops."""

    awaited = False
    page_title: str | None = None
    page_key: tuple[str, str] | None = None

    def __await__(self) -> Generator[Any, None, Any]:
        if asyncio.get_running_loop() is not self.get_loop():
            raise StreamlitAPIException(
                "This awaitable belongs to the session's event loop and cannot "
                "be awaited from another event loop.",
                error_id="async-awaitable-foreign-loop",
            )
        self.awaited = True
        return (yield from super().__await__())

    __iter__ = __await__

    def result(self) -> Any:
        self.awaited = True
        return super().result()

    def exception(self) -> BaseException | None:
        self.awaited = True
        return super().exception()


def in_place(coroutine: Any, context: Any, on_error: Callable[..., Any] | None) -> Any:
    from blitnoi._state import TaskContext, _task_context

    placement = TaskContext(context)

    # Cursors themselves remain shared. Reserving a container has already
    # advanced the parent's cursor; copying it would let later writes collide.
    async def placed() -> Any:
        token = _task_context.set(placement)
        try:
            return await coroutine
        except Exception as error:
            if on_error is None:
                raise
            on_error(error)
            return None
        finally:
            _task_context.reset(token)

    return placed()


def start(
    coroutine: Any,
    context: Any,
    api: str,
    on_error: Callable[..., Any] | None = None,
    *,
    portable: bool = False,
    page_title: str | None = None,
) -> Any:
    """Reserve placement now and track work until this run ends (FR-8/12)."""
    try:
        loop = loop_of_run(api)
    except BaseException:
        coroutine.close()
        raise
    placed = in_place(coroutine, context, on_error)
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None
    if running_loop is not None:
        if running_loop is loop:
            context.async_run.activate()
        task = (
            loop.create_task(placed)
            if running_loop is loop
            else SessionTask(placed, loop=running_loop)
        )
        context.async_run.deferred[task] = (coroutine, placed)
        # A plain Task takes the attributes a SessionTask declares.
        task.page_title = page_title  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
        task.page_key = (  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
            context.main_script_path,
            context.script_hash,
        )
        context.tracked_awaitables.append(task)
        return task

    # A plain script may explicitly run a fragment on a loop of its own.
    # Preserve Streamlit's placement in that case; only automatic settlement
    # restores the reserved fragment container.
    async def deferred() -> Any:
        if portable and asyncio.get_running_loop() is not loop:
            placed.close()
            return await coroutine
        context.async_run.activate()
        return await placed

    pending = deferred()
    context.tracked_awaitables.append(pending)
    context.async_run.deferred[pending] = (coroutine, placed)
    return pending


_warned_pages: set[tuple[str, str]] = set()
_warned_pages_lock = threading.Lock()


def settle(context: Any, loop: asyncio.AbstractEventLoop) -> None:
    """Drain tracked work concurrently, including work it starts in turn."""

    # An explicitly consumed portable fragment adds no native work. Even one
    # empty run_until_complete would advance unrelated plain-script tasks.
    if not any(
        inspect.getcoroutinestate(value) == inspect.CORO_CREATED
        if inspect.iscoroutine(value)
        else not (value.done() and (value.awaited or value.get_loop() is not loop))
        for value in context.tracked_awaitables
    ):
        context.tracked_awaitables.clear()
        return

    async def drain() -> None:
        while context.tracked_awaitables:
            pending = context.tracked_awaitables[:]
            context.tracked_awaitables.clear()
            ready = []
            for value in pending:
                if inspect.iscoroutine(value):
                    if inspect.getcoroutinestate(value) == inspect.CORO_CREATED:
                        ready.append(value)
                else:
                    if value.done() and (value.awaited or value.get_loop() is not loop):
                        continue
                    if value.page_title is not None and not value.awaited:
                        with _warned_pages_lock:
                            warn = value.page_key not in _warned_pages
                            _warned_pages.add(value.page_key)
                        if warn:
                            logging.getLogger(__name__).warning(
                                '`pg.run()` of the async page "%s" was not awaited; '
                                "its elements may appear after those written later in the script.",
                                value.page_title,
                            )
                    ready.append(value)
            if ready:
                # Retrieve every exception; a failed fragment must not prevent
                # another fragment from completing or leave noisy task errors.
                results = await asyncio.gather(*ready, return_exceptions=True)
                for result in results:
                    if isinstance(result, BaseException):
                        raise result

    if context.tracked_awaitables:
        drive(drain(), loop)


class Run:
    """Owns native tasks and the interrupt callback for exactly one run."""

    def __init__(self, context: Any, loop: asyncio.AbstractEventLoop):
        self.context = context
        self.loop = loop
        self.native = False
        self.error: BaseException | None = None
        self.active = True
        self.cleaning = False
        self.driver: asyncio.Future[Any] | None = None
        self.deferred: dict[Any, Any] = {}
        self.previous_factory = loop.get_task_factory()
        loop.set_task_factory(self.task_factory)  # ty: ignore[invalid-argument-type]
        from blitnoi import _blitnoi

        _blitnoi.set_async_interrupt(self.wake)

    def activate(self) -> None:
        # Explicit asyncio.run(fragment()) remains a plain-script pattern.
        # Only work executed natively needs cancellation and a persistent
        # AppTest loop across later runs.
        self.native = True
        self.loop._blitnoi_native_asyncio = True  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]

    def task_factory(
        self,
        loop: asyncio.AbstractEventLoop,
        coroutine: Coroutine[Any, Any, Any],
        **kwargs: Any,
    ) -> SessionTask:
        import contextvars

        from blitnoi._state import TaskContext, _task_context, current

        execution = kwargs.pop("context", None)
        execution = (
            execution.copy() if execution is not None else contextvars.copy_context()
        )
        parent = execution.get(_task_context) or current()
        if parent is not None:
            execution.run(_task_context.set, TaskContext(parent))
        # Constructed inside the Context, the task runs in it.
        task = execution.run(SessionTask, coroutine, loop=loop, **kwargs)
        task.add_done_callback(self.completed)
        return task

    def completed(self, task: asyncio.Task[Any]) -> None:
        from blitnoi import _blitnoi
        from blitnoi._state import RerunScript

        # Inspect only run-control exceptions. Leave ordinary user task
        # failures to asyncio's normal once-only diagnostic.
        error = getattr(task, "_exception", None)
        if isinstance(error, (_blitnoi.StopScript, RerunScript)):
            task.exception()
            if not self.cleaning and task is not self.driver:
                self.abort(error)

    def wake(self) -> None:
        # Called off-thread; the callback itself only touches state on the loop.
        # A completed run may have closed the loop in the meantime.
        with contextlib.suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self.interrupted)

    def interrupted(self) -> None:
        from blitnoi import _blitnoi

        if self.active and not self.cleaning:
            self.abort(_blitnoi.StopScript("Run interrupted"))

    def abort(self, error: BaseException) -> None:
        if self.error is None:
            self.error = error
            for task in asyncio.all_tasks(self.loop):
                task.cancel()

    def finish(self) -> None:
        from blitnoi import _blitnoi

        self.active = False
        self.cleaning = True
        _blitnoi.set_async_interrupt(None)
        try:
            if self.native:
                cancel_pending(self.loop)
            for wrapper, coroutines in self.deferred.items():
                for coroutine in (wrapper, *coroutines):
                    if (
                        inspect.iscoroutine(coroutine)
                        and inspect.getcoroutinestate(coroutine) == inspect.CORO_CREATED
                    ):
                        coroutine.close()
            self.deferred.clear()
            self.context.tracked_awaitables.clear()
        finally:
            self.loop.set_task_factory(self.previous_factory)
            self.context.async_run = None


def drive(awaitable: Any, loop: asyncio.AbstractEventLoop) -> Any:
    from blitnoi._state import current

    context = current()
    run = context.async_run if context is not None else None
    if run is not None and run.error is not None:
        if inspect.iscoroutine(awaitable):
            awaitable.close()
        raise run.error
    task = asyncio.ensure_future(awaitable, loop=loop)
    if run is not None:
        run.driver = task
    try:
        result = loop.run_until_complete(task)
    except asyncio.CancelledError:
        if run is not None and run.error is not None:
            raise run.error from None
        raise
    else:
        if run is not None and run.error is not None:
            raise run.error
        return result
    finally:
        if run is not None:
            run.driver = None


def cancel_pending(loop: asyncio.AbstractEventLoop) -> None:
    if loop.is_closed() or loop.is_running():
        return
    tasks = asyncio.all_tasks(loop)
    if not tasks:
        return
    for task in tasks:
        task.cancel()
    _, pending = loop.run_until_complete(asyncio.wait(tasks, timeout=1))
    if pending:
        # A coroutine can refuse cancellation. It cannot be allowed to resume
        # in a later run: retire this loop after its bounded grace period.
        logging.getLogger(__name__).warning(
            "Closing session event loop: %d task(s) refused cancellation", len(pending)
        )
        for task in pending:
            task.cancel()
        loop.close()


def close_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Bounded session teardown, also used when AppTest's session is released."""
    cancel_pending(loop)
    if loop.is_closed():
        return
    try:
        shutdown = loop.create_task(loop.shutdown_asyncgens())
        _, pending = loop.run_until_complete(asyncio.wait([shutdown], timeout=1))
        for task in pending:
            task.cancel()
        if not pending:
            shutdown.result()
    finally:
        loop.close()


# asyncio insists on a ThreadPoolExecutor as its default executor. Each loop
# gets a lease: closing it must not shut down the process's bounded pool.
_executor: ThreadPoolExecutor | None = None
_P = ParamSpec("_P")
_T = TypeVar("_T")
_executor_lock = threading.Lock()


class ExecutorLease(ThreadPoolExecutor):
    """An executor that borrows the process-wide pool, made on first use.

    It is a ThreadPoolExecutor so that asyncio takes it as one, and it holds
    no threads of its own: nothing to initialize, and nothing to shut down.
    """

    # pylint: disable-next=super-init-not-called
    def __init__(self) -> None:
        pass

    def submit(
        self, fn: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs
    ) -> Future[_T]:
        global _executor
        with _executor_lock:
            if _executor is None:
                _executor = ThreadPoolExecutor(thread_name_prefix="BlitnoiAsync")
            executor = _executor
        return executor.submit(fn, *args, **kwargs)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        # CPython's executor exit hook owns the shared pool's final shutdown.
        pass
