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
# Parts adapted from Streamlit 1.66's `streamlit.runtime.fragment` for Blitnoï.
"""`st.fragment` and `st.dialog`, with the semantics of Streamlit 1.66.

A fragment runs in a container of its own, and its deltas carry its ID.
Widgets inside it rerun only the fragment: the browser names it, and the run
restores where the fragment wrote, then runs it alone. A dialog is a block of
the event root container whose content is a fragment.

Parallel fragments run one after the other, which gives the same page.
A fragment that writes into a container made outside of it writes into a
transparent block of its own there, which its runs clear and fill again, so
that what the rest of the page wrote there stays in place.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import dataclasses
import enum
import functools
import hashlib
import inspect
import logging
import sys
import threading
from collections.abc import Callable, Container, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, NoReturn, TypeVar, cast, overload

from blitnoi import _agent_spec, _async, _blitnoi, _commands, _docs, _observability
from blitnoi._caching import time_to_seconds
from blitnoi._state import (
    RerunScript,
    RunContext,
    active_script_hash,
    current,
    current_fragment_id,
    element_id,
    set_current,
    user_key,
)
from blitnoi.errors import (
    FragmentHandledException,
    FragmentStorageKeyError,
    StreamlitAPIException,
    StreamlitDuplicateElementKey,
    StreamlitInvalidLayoutContextError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueError,
)

_LOGGER = logging.getLogger(__name__)

# Names `st.rerun(scope=...)` reads as rerun levels, not fragment keys.
_RESERVED_FRAGMENT_KEYS = frozenset({"app", "fragment"})
# Block.Dialog.DialogWidth numbers.
_DIALOG_WIDTHS = {"large": 1, "medium": 2}
# Block.Dialog.DialogPosition numbers.
_DIALOG_POSITIONS = {"center": 0, "left": 1, "right": 2}
# The name Streamlit hashes into the ID of a dialog's content, which Blitnoï
# uses too, so that the IDs are Streamlit's.
_DIALOG_CONTENT_NAME = (
    "streamlit.elements.dialog_decorator."
    "_dialog_decorator.<locals>.wrap.<locals>.dialog_content"
)

Fragment = Callable[[], Any]


class _FragmentLifetime(enum.Enum):
    """Which rerun can forget a fragment, as in Streamlit 1.66."""

    # A run of the fragment it is in that does not show it again.
    PARENT_SCOPED = enum.auto()
    # A full run that does not show it again, only: a dialog's content, whose
    # dialog stays open when the fragment that opened it reruns.
    FULL_APP_SCOPED = enum.auto()


class FragmentStorage:
    """The fragments of a session: how to run each, by ID, with the
    fragment it is in and the key `st.rerun` names it by."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fragments: dict[str, Fragment] = {}
        self._parent_by_id: dict[str, str | None] = {}
        self._lifetime_by_id: dict[str, _FragmentLifetime] = {}
        self._registration_sequence_by_id: dict[str, int] = {}
        self._registration_sequence = 0
        self._ids_by_target_key: dict[str, dict[str, None]] = {}
        self._target_key_by_id: dict[str, str] = {}
        # The wrappers of fragments' writes into containers made outside
        # them (see _delta_generator), by fragment and container.
        self._outside_wrappers: dict[tuple[str, str], Any] = {}

    def _iter_ancestor_ids(self, fragment_id: str) -> Iterator[str]:
        seen_ids = {fragment_id}
        current_id = fragment_id
        while True:
            parent_id = self._parent_by_id.get(current_id)
            if parent_id is None or parent_id in seen_ids:
                return
            yield parent_id
            seen_ids.add(parent_id)
            current_id = parent_id

    def _index_target_key(self, fragment_id: str, target_key: str | None) -> None:
        if self._target_key_by_id.get(fragment_id) != target_key:
            self._unindex_target_key(fragment_id)
        if target_key is not None:
            self._target_key_by_id[fragment_id] = target_key
            self._ids_by_target_key.setdefault(target_key, {})[fragment_id] = None

    def _unindex_target_key(self, fragment_id: str) -> None:
        target_key = self._target_key_by_id.pop(fragment_id, None)
        if target_key is None:
            return
        ids = self._ids_by_target_key.get(target_key)
        if ids is not None and fragment_id in ids:
            del ids[fragment_id]
            if not ids:
                del self._ids_by_target_key[target_key]

    def _remove(self, fragment_id: str, *, evict_wrappers: bool = True) -> None:
        del self._fragments[fragment_id]
        self._parent_by_id.pop(fragment_id, None)
        self._lifetime_by_id.pop(fragment_id, None)
        self._registration_sequence_by_id.pop(fragment_id, None)
        self._unindex_target_key(fragment_id)
        if evict_wrappers:
            self._outside_wrappers = {
                key: wrapper
                for key, wrapper in self._outside_wrappers.items()
                if key[0] != fragment_id
            }

    def clear(self, new_fragment_ids: Container[str] = frozenset()) -> None:
        """Forgets the fragments not in `new_fragment_ids`."""
        with self._lock:
            for fragment_id in list(self._fragments):
                if fragment_id not in new_fragment_ids:
                    self._remove(fragment_id, evict_wrappers=False)

    def lookup(self, key: str) -> Fragment:
        try:
            return self._fragments[key]
        except KeyError as error:
            raise FragmentStorageKeyError(str(error)) from None

    def contains(self, key: str) -> bool:
        with self._lock:
            return key in self._fragments

    def register(
        self,
        key: str,
        fragment: Fragment,
        *,
        parent_fragment_id: str | None = None,
        target_key: str | None = None,
        lifetime: _FragmentLifetime = _FragmentLifetime.PARENT_SCOPED,
    ) -> None:
        with self._lock:
            self._registration_sequence += 1
            self._fragments[key] = fragment
            self._parent_by_id[key] = parent_fragment_id
            self._lifetime_by_id[key] = lifetime
            self._registration_sequence_by_id[key] = self._registration_sequence
            self._index_target_key(key, target_key)

    def resolve_target(self, target: str | Sequence[str]) -> list[str]:
        """The IDs of the fragments with these keys."""
        names = [target] if isinstance(target, str) else list(target)
        if not names:
            raise StreamlitAPIException(
                "st.rerun() was called with an empty scope. "
                "Pass a fragment key, a list of keys, 'app', or 'fragment'.",
                error_id="rerun-empty-scope",
            )
        with self._lock:
            resolved: dict[str, None] = {}
            for name in names:
                ids = self._ids_by_target_key.get(name)
                if not ids:
                    raise StreamlitAPIException(
                        f"No fragment found for target '{name}'. Pass the same "
                        f"`key` you set on `@st.fragment(key=...)`, and make sure "
                        f"that fragment has rendered at least once.",
                        error_id="rerun-unknown-fragment-key",
                    )
                for fragment_id in ids:
                    resolved[fragment_id] = None
            return list(resolved)

    def clear_stale_descendants(
        self, root_fragment_id: str, newly_registered_ids: frozenset[str]
    ) -> list[str]:
        """Forgets the fragments inside `root_fragment_id` that its run did
        not show again; returns their IDs.

        As in Streamlit 1.66, the tree is walked from the root down: through
        the children shown again, and those forgotten, whose own children go
        with them. A child that only a full run forgets, such as a dialog's
        content, stays, with what is inside it.
        """
        with self._lock:
            children: dict[str | None, list[str]] = {}
            for fragment_id, parent_id in self._parent_by_id.items():
                children.setdefault(parent_id, []).append(fragment_id)
            parents = [root_fragment_id]
            seen = {root_fragment_id}
            to_remove: list[str] = []
            # `parents` grows while it is walked.
            for parent_id in parents:
                for fragment_id in children.get(parent_id, ()):
                    if fragment_id in seen:
                        continue
                    seen.add(fragment_id)
                    if fragment_id in newly_registered_ids:
                        # pylint: disable-next=modified-iterating-list
                        parents.append(fragment_id)  # noqa: B909 (`parents` grows while it is walked)
                    elif (
                        self._lifetime_by_id.get(fragment_id)
                        is not _FragmentLifetime.FULL_APP_SCOPED
                    ):
                        to_remove.append(fragment_id)
                        # pylint: disable-next=modified-iterating-list
                        parents.append(fragment_id)  # noqa: B909
            for fragment_id in to_remove:
                self._remove(fragment_id)
            return to_remove

    def registration_sequence(self) -> int:
        with self._lock:
            return self._registration_sequence

    def ids_registered_after(self, registration_sequence: int) -> frozenset[str]:
        with self._lock:
            return frozenset(
                fragment_id
                for fragment_id, sequence in self._registration_sequence_by_id.items()
                if sequence > registration_sequence
            )

    def order_fragment_ids(self, fragment_ids: list[str]) -> list[str]:
        """The fragments, outer ones before those inside them."""
        with self._lock:
            remaining = list(fragment_ids)
            ordered = []
            while remaining:
                queued = set(remaining)
                for index, fragment_id in enumerate(remaining):
                    if not self._has_ancestor_in_unlocked(fragment_id, queued):
                        ordered.append(fragment_id)
                        del remaining[index]
                        break
                else:
                    ordered.extend(remaining)
                    break
            return ordered

    def has_ancestor_in(self, fragment_id: str, candidate_ids: Container[str]) -> bool:
        with self._lock:
            return self._has_ancestor_in_unlocked(fragment_id, candidate_ids)

    def _has_ancestor_in_unlocked(
        self, fragment_id: str, candidate_ids: Container[str]
    ) -> bool:
        return any(
            ancestor_id in candidate_ids
            for ancestor_id in self._iter_ancestor_ids(fragment_id)
        )

    def register_outside_wrapper(
        self, fragment_id: str, container_id: str, wrapper: Any
    ) -> None:
        with self._lock:
            self._outside_wrappers[fragment_id, container_id] = wrapper

    def get_outside_wrapper(self, fragment_id: str, container_id: str) -> Any:
        with self._lock:
            return self._outside_wrappers.get((fragment_id, container_id))

    def outside_wrappers_for(self, fragment_id: str) -> list[Any]:
        with self._lock:
            return [
                wrapper
                for (owner_id, _), wrapper in self._outside_wrappers.items()
                if owner_id == fragment_id
            ]

    def evict_outside_wrappers_created_by(self, fragment_id: str) -> None:
        """Forgets the wrappers of the containers `fragment_id` made, which
        its run makes again."""
        with self._lock:
            self._outside_wrappers = {
                key: wrapper
                for key, wrapper in self._outside_wrappers.items()
                if wrapper.creating_fragment_id != fragment_id
            }

    def clear_outside_wrappers(self) -> None:
        with self._lock:
            self._outside_wrappers.clear()


def _reset_outside_wrappers(storage: FragmentStorage, fragment_id: str) -> None:
    """Before a fragment runs alone, sends its wrappers again, so that the
    browser keeps them and forgets what the fragment no longer writes in
    them, and has the fragment write in them from their start."""
    from blitnoi._delta_generator import RunningCursor  # noqa: PLC0415 (import cycle)

    for wrapper in storage.outside_wrappers_for(fragment_id):
        _blitnoi.enqueue(
            wrapper.block.copy(),
            wrapper.creation_delta_path,
            fragment_id,
            None,
            wrapper.agent_props,
        )
        cursor = wrapper.delta_generator._cursor
        # The wrappers of st.empty() hold one element, at their start.
        if isinstance(cursor, RunningCursor):
            cursor.reset()


# What `@st.fragment` and `@st.dialog(...)` decorate: the same function
# comes back, wrapped.
_Decorated = TypeVar("_Decorated", bound=Callable[..., Any])


@overload
def fragment(
    func: _Decorated,
    *,
    run_every: Any = None,
    parallel: bool = False,
    key: str | int | None = None,
) -> _Decorated: ...


@overload
def fragment(
    func: None = None,
    *,
    run_every: Any = None,
    parallel: bool = False,
    key: str | int | None = None,
) -> Callable[[_Decorated], _Decorated]: ...


@_docs.extends(
    """
    func : callable
        May also be an async function, whose body runs concurrently in the
        container reserved at the call. In a script that awaits at top
        level, the call returns a Task: await it for the result. In a plain
        script, it returns a coroutine, which the run completes if the
        script leaves it unstarted. An async fragment cannot take
        parallel=True.
    """
)
def fragment(
    func: Callable[..., Any] | None = None,
    *,
    run_every: Any = None,
    parallel: bool = False,
    key: str | int | None = None,
) -> Any:
    """Render a fragment that can rerun independently."""
    return _fragment(func, run_every=run_every, parallel=parallel, key=key)


def _object_name(obj: Any) -> str:
    if hasattr(obj, "__qualname__") and isinstance(obj.__qualname__, str):
        return obj.__qualname__
    if hasattr(obj, "__name__") and isinstance(obj.__name__, str):
        return obj.__name__
    return type(obj).__qualname__


def _fragment(
    func: Callable[..., Any] | None = None,
    *,
    run_every: Any = None,
    parallel: bool = False,
    key: str | int | None = None,
    additional_hash_info: str = "",
    hashed_name: str | None = None,
    lifetime: _FragmentLifetime = _FragmentLifetime.PARENT_SCOPED,
) -> Any:
    if key is not None:
        key = user_key(key)
    if key in _RESERVED_FRAGMENT_KEYS:
        raise StreamlitAPIException(
            f"`{key}` is a reserved name and cannot be used as a fragment key, "
            "because `st.rerun(scope=...)` reads it as a rerun level. Choose a "
            "different key for `@st.fragment(key=...)`.",
            error_id="fragment-reserved-key",
        )
    if func is None:

        def decorator(f: Callable[..., Any]) -> Any:
            return fragment(f, run_every=run_every, parallel=parallel, key=key)

        return decorator
    # An async fragment already runs concurrently on the session's loop, and
    # a parallel one runs on a worker thread that has no loop of its own
    # (docs/specs/speci_issue_8488.md, FR-15).
    if parallel and inspect.iscoroutinefunction(func) and _async.enabled():
        raise _async.refuse_parallel_fragment()
    decorated: Callable[..., Any] = func
    name = hashed_name or f"{decorated.__module__}.{_object_name(decorated)}"

    @functools.wraps(decorated)
    def wrap(*args: Any, **kwargs: Any) -> Any:
        from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)

        context = current()
        if context is None:
            if inspect.iscoroutinefunction(decorated) and _async.enabled():
                _async.loop_of_run("`st.fragment`")
            return None
        parent_fragment_id = context.fragment_id
        # Where the fragment writes, to write there again when it runs alone.
        cursors_snapshot = {
            root: cur.copy() if hasattr(cur, "copy") else copy.deepcopy(cur)
            for root, cur in context.cursors.items()
        }
        dg_stack_snapshot = copy.deepcopy(context.dg_stack) if context.dg_stack else []
        where = dg_stack_snapshot[-1] if dg_stack_snapshot else main_dg
        fragment_id = hashlib.blake2b(
            f"{name}{where._get_delta_path_str()}{additional_hash_info}".encode(),
            digest_size=16,
        ).hexdigest()
        if key is not None:
            definition_id = f"{name}{additional_hash_info}"
            if (
                context.fragment_user_keys.setdefault(key, definition_id)
                != definition_id
            ):
                raise StreamlitDuplicateElementKey(key)

        # A fragment reruns as part of the page that showed it.
        page_script_hash = context.script_hash

        def wrapped_fragment() -> Any:
            context = current()
            if context is None:  # pragma: no cover
                raise RuntimeError("ctx is None. This should never happen.")
            if (
                context.fragment_ids_this_run
                and fragment_id in context.fragment_ids_this_run
                and context.fragment_id is None
            ):
                # Run alone: the fragment writes where it wrote in the run
                # that showed it.
                context.cursors = {
                    root: cur.copy() if hasattr(cur, "copy") else copy.deepcopy(cur)
                    for root, cur in cursors_snapshot.items()
                }
                context.dg_stack = (
                    list(copy.deepcopy(dg_stack_snapshot)) if dg_stack_snapshot else []
                )
            if context.fragment_ids_this_run:
                # The wrappers of the containers the fragment makes again go;
                # the others are sent again, to be filled from their start.
                context.fragment_storage.evict_outside_wrappers_created_by(fragment_id)
                _reset_outside_wrappers(context.fragment_storage, fragment_id)
            context.new_fragment_ids.add(fragment_id)
            outer_fragment_id = context.fragment_id
            outer_delta_path = context.fragment_delta_path
            context.fragment_id = fragment_id
            context.fragment_delta_path = None
            # A parallel fragment writes in the container the script made
            # for it before handing it over.
            skip_container = context.pre_allocated_fragment_id == fragment_id
            if skip_container:
                context.pre_allocated_fragment_id = None
            container = (
                contextlib.nullcontext() if skip_container else main_dg.container()
            )
            try:
                with active_script_hash(page_script_hash), container:
                    # The path of the fragment's container, which it just
                    # entered.
                    fragment_dg = context.dg_stack[-1] if context.dg_stack else None
                    cursor = fragment_dg._cursor if fragment_dg is not None else None
                    context.fragment_delta_path = (
                        tuple(cursor.delta_path[:-1]) if cursor is not None else ()
                    )

                    def failed(error: Exception) -> NoReturn:
                        # Shown in the fragment; the rest of the page stays.
                        _commands.handle_user_script_exception(error)
                        raise FragmentHandledException(error) from error

                    try:
                        returned = decorated(*args, **kwargs)
                    except Exception as error:  # noqa: BLE001 (shown, as Streamlit does)
                        failed(error)
                    if parallel and inspect.isawaitable(returned) and _async.enabled():
                        if inspect.iscoroutine(returned):
                            returned.close()
                        failed(_async.refuse_parallel_fragment())
                    if not _async.is_coroutine(returned):
                        return returned
                    # An async fragment reserves its container now and runs
                    # its body later, inside it: the script may await what
                    # comes back, and the run awaits it otherwise
                    # (docs/specs/speci_issue_8488.md, FR-12 and FR-13).
                    return _async.start(
                        returned, context, "`st.fragment`", failed, portable=True
                    )
            finally:
                context.fragment_id = outer_fragment_id
                context.fragment_delta_path = outer_delta_path

        context.fragment_storage.register(
            fragment_id,
            wrapped_fragment,
            parent_fragment_id=parent_fragment_id,
            target_key=key,
            lifetime=lifetime,
        )
        if run_every:
            _blitnoi.auto_rerun(time_to_seconds(run_every), fragment_id)
        # As in Streamlit, a parallel fragment runs on its own thread during
        # full runs, and gives nothing back.
        if parallel and not context.fragment_ids_this_run:
            _dispatch_parallel_fragment(context, fragment_id, wrapped_fragment)
            return None
        return wrapped_fragment()

    with contextlib.suppress(AttributeError, NameError):
        wrap.__dict__.update(decorated.__dict__)
        wrap.__signature__ = inspect.signature(decorated)  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    return wrap


def check_not_parallel_worker(api_name: str) -> None:
    """Streamlit's `_check_not_parallel_worker`: some commands cannot run in
    a parallel fragment during the initial page load."""
    context = current()
    if context is not None and context.is_parallel_worker:
        raise StreamlitInvalidLayoutContextError(
            f"`{api_name}` cannot be called from a parallel fragment during "
            f"the initial page load, because parallel fragments run "
            f"concurrently on separate threads where `{api_name}` is not "
            f"safe.\n\n"
            f"To fix this, gate the call behind a widget interaction "
            f"(e.g., `if st.button(...):`) so it runs during a sequential "
            f"fragment rerun instead.",
            error_id="parallel-fragment-unsafe-api-on-initial-load",
        )


class ParallelCoordinator:
    """The threads parallel fragments run on during one script run, as
    Streamlit's `ParallelFragmentCoordinator`: the script waits for them at
    its end, and an `st.rerun()` or `st.stop()` in one of them ends the run."""

    def __init__(self, max_workers: int | None) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="ParallelFragment"
        )
        self._outstanding = 0
        self._condition = threading.Condition(threading.Lock())
        self._exception_lock = threading.Lock()
        self._worker_exception: BaseException | None = None
        # Set once the run ends early: the workers stop at their next element.
        self._stop_event = threading.Event()

    def submit(self, fn: Callable[..., None], *args: Any) -> None:
        with self._condition:
            self._outstanding += 1
        # The run's trace, which the fragment's spans belong to (Blitnoï
        # extension, docs/specs/speci_issue_9159.md, FR-15).
        traced = _observability.capture()

        def tracked() -> None:
            try:
                with _observability.attached(traced):
                    fn(*args)
            finally:
                with self._condition:
                    self._outstanding -= 1
                    self._condition.notify_all()

        if sys.platform == "emscripten":
            # No threads in the browser (docs/specs/wasm_spike.md): the
            # fragment runs here, now, and the script's context comes back.
            outer = current()
            try:
                contextvars.Context().run(tracked)
            finally:
                set_current(outer)
            return
        try:
            # In a context of its own, as on a thread of its own: a thread the
            # free-threaded interpreter starts inherits the starter's.
            self._executor.submit(contextvars.Context().run, tracked)
        except RuntimeError:
            with self._condition:
                self._outstanding -= 1
                self._condition.notify_all()
            raise

    def request_exception(self, error: BaseException) -> None:
        """Records an `st.rerun()` or `st.stop()` of a worker; the first wins."""
        with self._exception_lock:
            if self._worker_exception is None:
                self._worker_exception = error
        self._stop_event.set()
        with self._condition:
            self._condition.notify_all()

    def should_stop(self) -> bool:
        """Whether the workers should stop at their next element."""
        return self._stop_event.is_set()

    def _raise_if_worker_exception(self) -> None:
        with self._exception_lock:
            error = self._worker_exception
        if error is not None:
            raise error

    def join(self, yield_check: Callable[[], None]) -> None:
        """Waits for the workers, stopping for a newer run meanwhile."""
        while True:
            with self._condition:
                if self._outstanding == 0:
                    break
            yield_check()
            self._raise_if_worker_exception()
            with self._condition:
                if self._outstanding > 0:
                    self._condition.wait(timeout=0.1)
        self._raise_if_worker_exception()
        self._executor.shutdown(wait=False)

    def drain(self) -> None:
        """Waits for the workers of a run that ended early, which stop at
        their next element."""
        self._stop_event.set()
        self._executor.shutdown(wait=True, cancel_futures=True)


def _max_workers() -> int | None:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    configured = _config.get_option("runner.parallelMaxWorkers")
    if configured is not None and int(configured) < 1:
        raise ValueError(
            f"runner.parallelMaxWorkers must be None or a positive "
            f"integer, got {configured!r}"
        )
    return None if configured is None else int(configured)


def _dispatch_parallel_fragment(
    context: RunContext, fragment_id: str, wrapped_fragment: Callable[[], Any]
) -> None:
    """Makes the fragment's container, which the browser gets at once, then
    runs the fragment in it on a worker thread."""
    from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)

    if context.parallel is None:
        context.parallel = ParallelCoordinator(_max_workers())
    with main_dg.container():
        # The worker writes from where the container starts, on cursors of
        # its own; everything else of the run is shared.
        worker_context = dataclasses.replace(
            context,
            cursors=copy.deepcopy(context.cursors),
            dg_stack=list(copy.deepcopy(context.dg_stack)),
            is_parallel_worker=True,
            pre_allocated_fragment_id=fragment_id,
        )
    context.parallel.submit(
        _run_parallel_fragment,
        worker_context,
        _blitnoi.current_run_handle(),
        context.parallel,
        wrapped_fragment,
    )


def _run_parallel_fragment(
    worker_context: RunContext,
    handle: Any,
    coordinator: ParallelCoordinator,
    wrapped_fragment: Callable[[], Any],
) -> None:
    """A worker: runs the fragment, attached to the script's run."""
    set_current(worker_context)
    _blitnoi.attach_run(handle)
    try:
        wrapped_fragment()
    except (RerunScript, _blitnoi.StopScript) as error:
        coordinator.request_exception(error)
    except FragmentHandledException:
        pass  # Shown in the fragment already.
    except Exception:
        _LOGGER.exception("Uncaught exception in parallel fragment worker")
    finally:
        _blitnoi.attach_run(None)
        set_current(None)


def run_fragments(context: RunContext, fragment_ids: list[str]) -> None:
    """Runs the fragments of a fragment run, as Streamlit does: each once,
    and not those inside a fragment that ran already."""
    storage = context.fragment_storage
    executed: set[str] = set()
    for fragment_id in fragment_ids:
        if storage.has_ancestor_in(fragment_id, executed):
            continue
        registration_sequence_before = storage.registration_sequence()
        try:
            wrapped_fragment = storage.lookup(fragment_id)
        except FragmentStorageKeyError:
            # Gone since, for example after a full run that did not show it.
            continue
        executed.add(fragment_id)
        try:
            wrapped_fragment()
        except Exception:  # noqa: BLE001, S110
            # Shown in the fragment already; the other fragments still run.
            pass
        finally:
            # What the run showed stays, even before the fragment ran: a
            # dialog a callback of the fragment's widgets opened is inside it.
            removed = storage.clear_stale_descendants(
                fragment_id,
                storage.ids_registered_after(registration_sequence_before)
                | context.new_fragment_ids,
            )
            if removed:
                _blitnoi.stop_auto_rerun(removed)


# Dialogs.


@_docs.extends(
    """
    decorated function : callable
        May also be an async function, whose body runs in the dialog's
        reserved container. In a script that
        awaits at top level, calling it returns a Task; in a plain script,
        it completes at once.
    """,
    _docs.callback("on_dismiss"),
)
def dialog(
    title: Any,
    *,
    width: str | int = "small",
    position: str = "center",
    dismissible: bool = True,
    icon: str | None = None,
    on_dismiss: str | Callable[..., Any] = "ignore",
) -> Callable[[_Decorated], _Decorated]:
    """Render a modal dialog."""
    if isinstance(title, str):
        dialog_title = title

        def decorator(f: _Decorated) -> _Decorated:
            return cast(
                "_Decorated",
                _dialog_decorator(
                    f,
                    dialog_title,
                    width=width,
                    position=position,
                    dismissible=dismissible,
                    icon=icon,
                    on_dismiss=on_dismiss,
                ),
            )

        return decorator
    # `@st.dialog` without a title, which _dialog_decorator refuses.
    return _dialog_decorator(
        title,
        "",
        width=width,
        position=position,
        dismissible=dismissible,
        icon=icon,
        on_dismiss=on_dismiss,
    )


# As Streamlit's st.dialog, which Python's errors name.
dialog.__qualname__ = "dialog_decorator"


def _dialog_decorator(
    func: Callable[..., Any],
    title: str,
    *,
    width: str | int,
    position: str,
    dismissible: bool,
    icon: str | None,
    on_dismiss: str | Callable[..., Any],
) -> Callable[..., Any]:
    if title is None or title == "":
        raise StreamlitMissingRequiredParameterError(
            "title", detail='For example: `@st.dialog("Example Title")`.'
        )

    @functools.wraps(func)
    def wrap(*args: Any, **kwargs: Any) -> Any:
        check_not_parallel_worker("@st.dialog")
        if current() is None:
            return None
        _assert_no_nested_dialogs()
        block = _create_dialog(title, dismissible, width, position, icon, on_dismiss)
        block.open()

        def dialog_content() -> Any:
            # What it returns reaches the fragment machinery, which runs a
            # coroutine inside the dialog (speci_issue_8488.md, FR-12).
            return func(*args, **kwargs)

        content = _fragment(
            dialog_content,
            additional_hash_info=_object_name(func),
            hashed_name=_DIALOG_CONTENT_NAME,
            # The dialog stays open when the fragment that opened it reruns:
            # its content stays until a full run (Streamlit 1.66).
            lifetime=_FragmentLifetime.FULL_APP_SCOPED,
        )
        with block:
            result = content()
        if inspect.iscoroutine(result) and _async.enabled():
            return _async.run_now(result, "`st.dialog`")
        return result

    return wrap


def _assert_no_nested_dialogs() -> None:
    context = current()
    innermost = (
        context.dg_stack[-1] if context is not None and context.dg_stack else None
    )
    while innermost is not None:
        if innermost._block_type == "dialog":
            raise StreamlitInvalidLayoutContextError(
                "Dialogs may not be nested inside other dialogs."
            )
        innermost = innermost._parent


# A dialog's width in pixels travels in a protobuf uint32.
_MAX_DIALOG_PIXEL_WIDTH = 2**32 - 1


def _dialog_width(width: Any) -> tuple[int, int | None]:
    """A dialog's `DialogWidth` number and its pixels, as Streamlit 1.67: a
    preset leaves the pixels unset; a positive int sets them, with the small
    preset for a frontend that ignores them; anything else is refused."""
    if isinstance(width, str) and width in _DIALOG_WIDTHS:
        return _DIALOG_WIDTHS[width], None
    if isinstance(width, str) and width == "small":
        return 0, None
    if (
        isinstance(width, int)
        and not isinstance(width, bool)
        and 0 < width <= _MAX_DIALOG_PIXEL_WIDTH
    ):
        return 0, width
    raise StreamlitValueError(
        "width",
        ["'small'", "'medium'", "'large'", "a positive integer"],
        detail=f"Got {width!r}.",
    )


def _create_dialog(
    title: str,
    dismissible: bool,
    width: str | int,
    position: str,
    icon: str | None,
    on_dismiss: str | Callable[..., Any],
) -> Any:
    from blitnoi._delta_generator import event_dg  # noqa: PLC0415 (import cycle)
    from blitnoi._widgets import _register  # noqa: PLC0415 (import cycle)

    if on_dismiss not in {"ignore", "rerun"} and not callable(on_dismiss):
        raise StreamlitValueError(
            "on_dismiss", ["'rerun'", "'ignore'", "a callback function"]
        )
    width_value, pixel_width = _dialog_width(width)
    if not (isinstance(position, str) and position in _DIALOG_POSITIONS):
        raise StreamlitValueError("position", ["'left'", "'center'", "'right'"])
    icon_value = _commands._icon(icon)
    widget_id = element_id(
        "dialog",
        user_key=None,
        key_as_main_identity=False,
        dg=event_dg,
        title=title,
        dismissible=dismissible,
        width=width,
        position=position,
        icon=icon,
        on_dismiss=str(on_dismiss) if not callable(on_dismiss) else "callback",
    )
    # A dialog that reruns when dismissed is a widget, whose ID it carries.
    dialog_id = ""
    if on_dismiss != "ignore":
        dialog_id = widget_id
        _register(
            widget_id,
            None,
            lambda value: value,
            "trigger_value",
            on_dismiss if callable(on_dismiss) else None,
            None,
            None,
            False,
            lambda value: value,
        )

    def make_block(is_open: bool | None) -> _blitnoi.Delta:
        return _blitnoi.dialog(
            title=title,
            dismissible=dismissible,
            width=width_value,
            pixel_width=pixel_width,
            position=_DIALOG_POSITIONS[position],
            icon=icon_value,
            is_open=is_open,
            id=widget_id,
            dialog_id=dialog_id,
        )

    def describe(is_open: bool) -> str | None:
        """Streamlit 1.67's description of the dialog, as each message that
        sends it states `is_open`: a key only with a dismiss widget, and an
        action only when a browser user can dismiss it too."""
        if not _agent_spec.ACTIVE:
            return None
        return _agent_spec.block(
            "dialog",
            key=dialog_id or None,
            action="trigger" if dialog_id and dismissible else None,
            title=title,
            icon=icon_value or None,
            position=position,
            dismissible=dismissible,
            on_dismiss="rerun" if dialog_id else "ignore",
            is_open=is_open,
        )

    cursor = event_dg._active_dg._cursor
    delta_path = cursor.delta_path if cursor is not None else []
    block = event_dg._block(make_block(None), "dialog", agent_props=describe(False))
    # A DialogContainer's, which _block makes for a dialog.
    block._delta_path = delta_path  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    block._make_block = make_block  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    block._describe = describe  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    return block


def fragment_id_for_deltas() -> str:
    """The fragment the deltas sent now belong to, or ""."""
    return current_fragment_id()
