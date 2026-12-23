# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Executes app scripts the way Streamlit does. Called by the native runner."""

import ast
import asyncio
import contextlib
import functools
import hashlib
import importlib.util
import inspect
import logging
import sys
import threading
import time
import types
import uuid
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blitnoi import (
    _app,
    _async,
    _audit,
    _background_tasks,
    _blitnoi,
    _caching,
    _client_storage,
    _commands,
    _container_end,
    _form_rules,
    _fragment,
    _i18n,
    _json,
    _lazy_dataframe,
    _magic,
    _media,
    _navigation,
    _observability,
    _post_run_gc,
    _server_state,
    _skeleton_slot,
    _watcher,
)
from blitnoi import _sessions as _durable
from blitnoi._state import RerunScript, RunContext, SessionState, current, set_current
from blitnoi.errors import FragmentHandledException, StreamlitAPIException

# The state of each browser session, kept between its runs, and its fragments.
_sessions: dict[str, SessionState] = {}
_fragments: dict[str, _fragment.FragmentStorage] = {}
_pages: dict[str, _navigation.PagesState] = {}
# The globals AppTest gives the scripts of its sessions, as `__args`.
_script_globals: dict[str, dict[str, Any]] = {}
# What the on_end functions of a session see once it has no run: its script,
# its viewer and its browser, as its last run had them (Blitnoï extension,
# docs/specs/speci_issue_7688.md, FR-3). A session is in it from its first
# run, which is what tells the first run of one (FR-1).
_session_contexts: dict[str, "SessionContext"] = {}
# Guards the three dictionaries above. Beware: the runtime ends a session
# from a finalizer, which takes this lock, and a finalizer runs at any
# allocation. Allocating while this lock is held can therefore deadlock the
# thread that holds it against the one that ends a session: a script run
# then never finishes, and its AppTest times out after some forty runs in
# one process (docs/specs/speci_issue_7165.md, which met it).
# It happened, on 2026-09-17: `run_script` built a session's state under the
# lock, a finalizer fired inside `SessionState.__init__`, and the run wedged
# with every `end_session` queued behind it. A session's own objects are now
# built with the lock released, but that narrows the window rather than
# closing it, since any allocation can run a finalizer. Closing it means the
# runtime no longer ending a session from a finalizer that takes this lock.
_sessions_lock = threading.Lock()


# The script's directory is on sys.path while a run of it goes on, as in
# Streamlit. Runs of several sessions go on at once: it goes when the last
# of them ends, rather than when the first does, under the others' feet.
_script_dirs: dict[str, int] = {}
_script_dirs_lock = threading.Lock()


# As of Streamlit 1.66, each session owns a non-running event loop, which its
# runs install on the thread they run on: many libraries call
# `asyncio.get_event_loop()` while they are imported or built, which raises
# off the main thread without one. The loop never runs, so `asyncio.run()`
# and `run_until_complete()` still work. A lock of its own, held over nothing
# that allocates, for the reason `_sessions_lock` gives.
_event_loops: dict[str, asyncio.AbstractEventLoop] = {}
_event_loops_lock = threading.Lock()


def session_event_loop(session_id: str) -> asyncio.AbstractEventLoop:
    """The session's event loop, made on its first run."""
    # The browser has one loop, Pyodide's, which bridges JavaScript and
    # Python (docs/specs/wasm_spike.md): every session runs on it.
    if sys.platform == "emscripten":
        return asyncio.get_event_loop()
    with _event_loops_lock:
        loop = _event_loops.get(session_id)
        if loop is not None and not loop.is_closed():
            return loop
    if loop is not None:
        logging.getLogger(__name__).warning(
            "The session-owned script event loop is closed. AppSession is creating "
            "a replacement; objects bound to the previous loop may no longer work. "
            "Code using the session-owned loop must not close it."
        )
    # Made outside the lock: a loop allocates a great deal, and a finalizer
    # that ends a session runs at any allocation.
    made = asyncio.new_event_loop()
    made.set_default_executor(_async.ExecutorLease())
    with _event_loops_lock:
        loop = _event_loops.get(session_id)
        if loop is None or loop.is_closed():
            _event_loops[session_id] = made
            return made
    made.close()
    return loop


@contextlib.contextmanager
def script_dir_on_path(script_dir: str) -> Generator[None]:
    """Puts `script_dir` first on sys.path for the block, unless it is on
    it already, as Streamlit's `modified_sys_path` does."""
    with _script_dirs_lock:
        runs = _script_dirs.get(script_dir)
        if runs is not None:
            _script_dirs[script_dir] = runs + 1
        elif script_dir not in sys.path:
            sys.path.insert(0, script_dir)
            _script_dirs[script_dir] = 1
    try:
        yield
    finally:
        with _script_dirs_lock:
            runs = _script_dirs.get(script_dir)
            if runs is not None and runs > 1:
                _script_dirs[script_dir] = runs - 1
            elif runs is not None:
                del _script_dirs[script_dir]
                with contextlib.suppress(ValueError):
                    sys.path.remove(script_dir)


# Each script's source and directory, with the file they were read from: its
# modification time, size and inode.
_script_sources: dict[str, tuple[tuple[int, int, int], bytes, str]] = {}
_script_sources_lock = threading.Lock()
# A file written this recently is read again: a file system with coarse
# timestamps could show the same ones for a newer version.
_RECENT_WRITE_SECONDS = 2.0


def imports_streamlit_only(source: bytes) -> bool:
    """Whether a script imports Streamlit and never Blitnoï.

    Such a script was written for Streamlit and is being run by Blitnoï: the
    commands of the Streamlit it imports write to a runtime that is not the
    one serving the page, so the page stays empty. A script that imports
    both knows what it is doing, and one that imports neither has nothing
    to say about it.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        # Compiling the script reports this, with the line.
        return False
    packages: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            packages.update(alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            packages.add(node.module.partition(".")[0])
    return "streamlit" in packages and "blitnoi" not in packages


@functools.cache
def _streamlit_is_another_package() -> bool:
    """Whether `import streamlit` gives a package other than Blitnoï.

    It gives Blitnoï under `compat/as_streamlit.py`, whose finder answers for
    Streamlit's names; there a script that imports Streamlit runs on Blitnoï
    as it should.
    """
    try:
        spec = importlib.util.find_spec("streamlit")
    except (ImportError, ValueError):
        return False
    if spec is None or not spec.origin:
        return False
    return not Path(spec.origin).is_relative_to(Path(__file__).resolve().parent)


# What each script imports, with the source it was read from: a rerun must
# not parse the script again, as `_magic.compile_script` does not compile it
# again.
_checked_imports: dict[str, tuple[bytes, bool]] = {}
_checked_imports_lock = threading.Lock()


def check_script_imports(path: str, source: bytes) -> None:
    """Refuses a script written for Streamlit, rather than serve a page its
    commands never reach."""
    if not _streamlit_is_another_package():
        return
    with _checked_imports_lock:
        cached = _checked_imports.get(path)
    if cached is not None and cached[0] == source:
        streamlit_only = cached[1]
    else:
        streamlit_only = imports_streamlit_only(source)
        with _checked_imports_lock:
            _checked_imports[path] = (source, streamlit_only)
    if not streamlit_only:
        return
    name = Path(path).name
    raise StreamlitAPIException(
        f"`{name}` imports the `streamlit` package itself, not Blitnoï. Its "
        "`st.` commands write to that package's runtime, which is not the one "
        "serving this page, so the page would stay empty. Change "
        "`import streamlit as st` "
        "to `import blitnoi as st`, or leave `blitnoi.runner.streamlitAlias` on, "
        "which makes `import streamlit` give Blitnoï.",
        error_id="streamlit-imported-under-blitnoi",
    )


def script_source(path: str) -> tuple[bytes, str]:
    """The source of the script at `path`, and its directory."""
    stat = Path(path).stat()
    signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    with _script_sources_lock:
        cached = _script_sources.get(path)
    if (
        cached is not None
        and cached[0] == signature
        and time.time() - stat.st_mtime > _RECENT_WRITE_SECONDS
    ):
        return cached[1], cached[2]
    code = Path(path).read_bytes()
    directory = str(Path(path).parent)
    with _script_sources_lock:
        _script_sources[path] = (signature, code, directory)
    return code, directory


class _MainModule(types.ModuleType):
    """`sys.modules["__main__"]` once scripts run: the module of the script
    that runs on the calling thread.

    As in Streamlit, each run executes its script as `__main__`, but runs of
    several sessions go on at once, and `sys.modules` has one `__main__`:
    what looks a class of the script up there, such as pickle does for
    `st.cache_data`, must find the class of its own run.
    """

    def __getattribute__(self, name: str) -> Any:
        return getattr(_main_module(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(_main_module(), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(_main_module(), name)

    def __dir__(self) -> list[str]:
        return dir(_main_module())

    def __repr__(self) -> str:
        return repr(_main_module())


_main_proxy = _MainModule("__main__")
# The module of the last run to start, which threads that run no script
# see, as they did before; the interpreter's own before any run.
_last_main_module: types.ModuleType = sys.modules["__main__"]


def _main_module() -> types.ModuleType:
    context = current()
    module = context.main_module if context is not None else None
    return module if module is not None else _last_main_module


def set_main_module(context: RunContext, module: types.ModuleType) -> None:
    """Runs the script of `context` as `module`, `__main__` on this thread."""
    global _last_main_module  # noqa: PLW0603
    context.main_module = module
    _last_main_module = module
    if sys.modules.get("__main__") is not _main_proxy:
        sys.modules["__main__"] = _main_proxy


# The `st.user` and `st.context` that `AppTest.user` and `AppTest.context`
# seed for a session's runs, as Streamlit 1.67's AppTest does.
_viewers: dict[str, dict[str, Any]] = {}
_seeded_contexts: dict[str, tuple[Any, ...]] = {}


def _viewer(session_id: str, user_info: str | None) -> dict[str, Any]:
    chosen = _viewers.get(session_id)
    if chosen is not None:
        # Not a copy: `st.logout()` clears it in place, for the rest of the
        # run, an internal `st.rerun()` included, and for the test to read.
        return chosen
    return _json.loads(user_info) if user_info else {}


def run_script(
    path: str,
    session_id: str,
    script_hash: str,
    widget_states: list[tuple[Any, ...]] | None,
    fragment_ids: list[str] | None = None,
    query_string: str | None = None,
    page_script_hash: str = "",
    page_name: str = "",
    client_headers: list[tuple[str, str]] | None = None,
    remote_ip: str | None = None,
    context_info: tuple[Any, ...] | None = None,
    user_info: str | None = None,
    *,
    replay_trigger_states: list[tuple[Any, ...]] | None = None,
    is_history_navigation: bool = False,
    trace: tuple[str, int, int | None, int] | None = None,
) -> bool:
    """Runs the script, or the fragments a fragment run asks for; returns
    whether it ran without an uncaught exception.

    With tracing on, `trace` is why the server ran it, and when it was asked
    for, waited and got its turn (Blitnoï extension,
    docs/specs/speci_issue_9159.md, FR-15)."""
    thread = threading.current_thread()
    if thread is not threading.main_thread():
        # Streamlit runs scripts on a thread of this name, which some errors
        # show, as asyncio's when the thread has no event loop.
        thread.name = "ScriptRunner.scriptThread"
    ran_without_errors = True
    # Whether the script itself ran, after the callbacks, and whether a
    # newer run stopped it.
    body_started = False
    stopped = False
    # Whether st.rerun() ended the run, which the next run completes.
    rerun_asked = False
    # Whether the script did not compile.
    compile_failed = False
    session_state = _session_part(_sessions, session_id, SessionState)
    storage = _session_part(_fragments, session_id, _fragment.FragmentStorage)
    # The function an `st.App` runs instead of a script (Streamlit 1.69,
    # #18381).
    entrypoint = _app.entrypoint_of(path)
    pages = _session_part(
        _pages,
        session_id,
        lambda: _navigation.PagesState(
            path, script_hash, disable_pages_directory=entrypoint is not None
        ),
    )
    asyncio.set_event_loop(session_event_loop(session_id))
    # The page the browser asked for, which st.navigation looks for; the run
    # starts on it, or on the main page.
    pages.set_script_intent(page_script_hash, page_name)
    run_page_script_hash = page_script_hash or script_hash
    # The first run of a session resumed from a store (Blitnoï extension,
    # docs/specs/speci_issue_6602.md, FR-6): its values stay, whatever page
    # the browser names, and a browser that sends no query string gets the
    # session's back.
    resumed = _durable.begin_run(session_id)
    # The first run of a session that replaces one its browser named, gone
    # since (Blitnoï extension, docs/specs/speci_issue_1628.md, FR-1).
    expired = not fragment_ids and _durable.take_expired(session_id)
    restore_query = False
    if resumed is not None:
        pages.set_current_page_script_hash(run_page_script_hash)
        if not query_string and resumed.query_string:
            query_string = resumed.query_string
            restore_query = True
    # A fragment run runs its fragments alone, not the script.
    fragment_ids = fragment_ids or None
    previous_fragment_ids = session_state.fragment_ids_last_run
    session_state.fragment_ids_last_run = fragment_ids
    viewer = _viewer(session_id, user_info)
    context_info = _seeded_contexts.get(session_id, context_info)
    # The run's spans, current while it runs (Blitnoï extension,
    # docs/specs/speci_issue_9159.md, FR-15).
    traced = (
        _observability.start_run(trace, session_id, bool(fragment_ids), viewer)
        if trace is not None
        else None
    )
    # The session's first run is the one that records it (Blitnoï extension,
    # docs/specs/speci_issue_7688.md, FR-1); every run refreshes what its
    # on_end functions will see (FR-3).
    recorded = SessionContext(
        path, script_hash, client_headers or [], remote_ip, context_info, viewer
    )
    with _sessions_lock:
        first_run = session_id not in _session_contexts
        _session_contexts[session_id] = recorded
    context = RunContext(
        session_state,
        script_hash,
        session_id=session_id,
        fragment_storage=storage,
        fragment_ids_this_run=fragment_ids,
        main_script_hash=script_hash,
        main_script_path=path,
        pages=pages,
        client_headers=client_headers or [],
        remote_ip=remote_ip,
        context_info=context_info,
        user_info=viewer,
        session_resumed=resumed is not None and resumed.from_store,
        session_expired=expired,
        session_started=first_run and fragment_ids is None,
        is_history_navigation=is_history_navigation,
    )
    set_current(context)
    # The lazy dataframes the run redraws register again; the others stay.
    _lazy_dataframe.source_manager.clear_session_refs(
        session_id, fragment_ids=fragment_ids
    )
    # Modules that changed on disk are imported again.
    _watcher.sources_watcher.flush_pending_evictions()

    # As in Streamlit, the script runs as __main__ and its directory is
    # importable while it runs. A callable entrypoint runs in the module that
    # holds it, already imported: its directory put first could import the
    # modules of its package twice.
    module = types.ModuleType("__main__")
    source: bytes | OSError = b""
    on_path: contextlib.AbstractContextManager[None] = contextlib.nullcontext()
    if entrypoint is None:
        module.__file__ = path
        with _sessions_lock:
            script_globals = _script_globals.get(session_id)
        # Copied with the lock released: see the warning where it is declared.
        if script_globals:
            module.__dict__.update(script_globals)
        set_main_module(context, module)
        try:
            source, script_dir = script_source(path)
        except OSError as error:
            source, script_dir = error, str(Path(path).parent)
        on_path = script_dir_on_path(script_dir)
    on_path.__enter__()
    try:
        # As in Streamlit, a script that does not compile stops the run
        # before callbacks run, and the browser shows the error in a dialog.
        try:
            if isinstance(source, OSError):
                raise source  # noqa: TRY301 (reported as a compile error is)
            code = _magic.compile_script(source, path) if entrypoint is None else None
        except Exception as exception:  # noqa: BLE001
            ran_without_errors = False
            compile_failed = True
            _note_check_failure(session_id, exception)
            _observability.note_exception(traced, exception)
            _blitnoi.script_compile_error(_commands.compile_error(exception))
            return ran_without_errors
        try:
            # Callbacks run before the script; an error in one stops the run
            # like an error in the script does. A run the script asked for
            # with st.rerun() brings no widget values and runs no callbacks.
            # On another page, the widgets of the previous one go, but for
            # those the browser still shows, as in Streamlit.
            params = session_state.query_params
            if pages.current_page_script_hash != run_page_script_hash:
                # On another page, the parameters of widgets bound on other
                # pages go, and so do the widgets of the previous page, but
                # for those the browser still shows, as in Streamlit. As
                # there, those outside the fragments the last run ran stay,
                # as when a fragment's callback switches pages.
                if query_string is not None:
                    params.populate_from_query_string(
                        query_string, {script_hash, run_page_script_hash}
                    )
                params.set_initial_query_params_from_current()
                active_widget_ids = {widget_id for widget_id, *_ in widget_states or []}
                if widget_states is None:
                    # st.switch_page brings no widget values: the bindings of
                    # the main script stay active, so that their parameters
                    # stay, and those of the page left go, as in Streamlit
                    # 1.68 (#17982).
                    active_widget_ids |= params.widget_ids_bound_in(script_hash)
                session_state.on_script_finished(
                    active_widget_ids, previous_fragment_ids, forget_gone_widgets=False
                )
            elif query_string is not None:
                # The browser's query string, which seeds bound widgets.
                params.set_initial_query_params(query_string)
                params.populate_from_query_string(query_string)
                if restore_query:
                    # The browser's address shows them again.
                    params._send_query_param_msg()
            else:
                # A run the script asked for keeps the parameters.
                params.set_initial_query_params_from_current()
            pages.set_current_page_script_hash(run_page_script_hash)
            if widget_states is not None or replay_trigger_states:
                # A newer run that waits does not stop this one among its
                # callbacks: it brings its own events, not these, and a
                # click cut short here would be lost. The run stops below.
                _blitnoi.callbacks_running(True)
                try:
                    session_state.on_script_will_rerun(
                        widget_states,
                        replay_trigger_states=replay_trigger_states,
                        is_history_navigation=is_history_navigation,
                    )
                finally:
                    _blitnoi.callbacks_running(False)
            # The built-in texts of the patched frontend, in the language the
            # callbacks may just have chosen (Blitnoï extension).
            _i18n.send_builtin_texts(session_state)
            # A run whose browser went away while it waited for its turn
            # runs without one: it keeps the widget values and callbacks it
            # brought, and stops here rather than at its first command, so
            # that the imports and computations before that command do not
            # run beside the runs that took their turn.
            _blitnoi.yield_point()
            body_started = True
            if fragment_ids:
                _fragment.run_fragments(context, fragment_ids)
                # The async fragments the run started and nobody awaited
                # (docs/specs/speci_issue_8488.md, FR-8).
                if context.tracked_awaitables:
                    _async.settle(context, session_event_loop(session_id))
            else:
                # The script makes its containers again: the wrappers of
                # fragments' writes into them go, as in Streamlit.
                storage.clear_outside_wrappers()
                if expired:
                    _durable.show_expired_notice()
                try:
                    if entrypoint is None and pages.is_pages_directory_enabled:
                        _navigation.mpa_v1(path)
                    else:
                        if entrypoint is None:
                            check_script_imports(path, source)
                        if "altair.utils.schemapi" in sys.modules:
                            from blitnoi import _vega_charts  # noqa: PLC0415

                            _vega_charts.ensure_altair_fast_validation()
                        if entrypoint is None:
                            run_body(code, module, session_id)
                        else:
                            run_entrypoint(entrypoint)
                    # As in Streamlit, the run ends with its parallel fragments.
                    if context.parallel is not None:
                        context.parallel.join(_blitnoi.yield_point)
                    # And, before its elements are settled, with the async
                    # fragments, dialogs and pages it started and nobody
                    # awaited (docs/specs/speci_issue_8488.md, FR-8).
                    if context.tracked_awaitables:
                        _async.settle(context, session_event_loop(session_id))
                except BaseException:
                    if context.parallel is not None:
                        context.parallel.drain()
                    raise
                # The fragments the run did not show are gone.
                storage.clear(context.new_fragment_ids)
                # As in Streamlit, full runs only.
                session_state.maybe_check_serializable()
        except RerunScript:
            rerun_asked = True
            # Unlike the other ways to stop, st.rerun() completes the run.
            # As of Streamlit 1.66, a run stopped for a rerun keeps every
            # widget: it can stop before the later ones register, which
            # would make them look stale. The next run that reaches its end
            # drops those it did not show again.
            session_state.on_script_finished(
                context.widget_ids, fragment_ids, remove_stale_widgets=False
            )
        except FragmentHandledException:
            # A fragment showed its exception, which stops the run.
            ran_without_errors = False
        except Exception as exception:  # noqa: BLE001
            ran_without_errors = False
            _note_check_failure(session_id, exception)
            _observability.note_exception(traced, exception)
            _commands.handle_user_script_exception(exception)
        else:
            # Only a run that reached the end resets clicks and forgets the
            # widgets it did not show.
            session_state.on_script_finished(context.widget_ids, fragment_ids)
    except (_blitnoi.StopScript, asyncio.CancelledError):
        stopped = True
    finally:
        try:
            try:
                # Cancel while the run context still exists, so finally
                # blocks can release resources using the same context that
                # created them.
                if context.async_run is not None:
                    _finish_step(context.async_run.finish)
                # The skeletons still held go before the run ends (see
                # _skeleton_slot).
                if context.held_skeletons and not stopped:
                    _finish_step(_skeleton_slot.flush, context)
                # The session follows the keys of bn.ext.server_state the run
                # read (Blitnoï extension, docs/specs/speci_issue_10067.md).
                _finish_step(
                    _server_state.finish_run,
                    context,
                    fragment_ids,
                    complete=body_started and not stopped,
                )
                # The operations on browser storage the run issued go in one
                # batch (Blitnoï extension, docs/specs/speci_issue_5105.md,
                # FR-5).
                _finish_step(_client_storage.finish_run, context)
                # The places the run took in each container, which
                # bn.ext.end() clears after (Blitnoï extension,
                # docs/specs/speci_issue_10126.md, FR-3): the browser settles
                # the page after a full run that reached its end.
                _finish_step(
                    _container_end.finish_run,
                    context,
                    complete=body_started
                    and ran_without_errors
                    and not (stopped or rerun_asked or fragment_ids),
                )
                # The forms whose submission the run accepted are cleared,
                # once it has seen their values (Blitnoï extension,
                # docs/specs/speci_issue_7165.md, FR-17).
                if body_started and not stopped:
                    _finish_step(
                        _form_rules.finish_run, context, keep_pending=rerun_asked
                    )
            finally:
                session_state.mark_script_ran(ran_without_errors)
                set_current(None)
            # Downloads made on click and lazy dataframes that no session
            # shows any more: as in Streamlit, only once the script ran,
            # which shows again those still in use.
            if body_started:
                _media.prune_deferred(session_id)
                _lazy_dataframe.source_manager.remove_orphaned_sources(session_id)
            # The modules the script imported, and its pages, are watched.
            # Each session's pages are watched after its own runs, as
            # Streamlit's watcher of each session does: not the pages of
            # every session.
            _watcher.sources_watcher.update([pages])
        finally:
            # Whatever failed above, the thread leaves the script's
            # directory, and runs other sessions' scripts next, each with
            # its own loop.
            on_path.__exit__(None, None, None)
            if sys.platform != "emscripten":
                asyncio.set_event_loop(None)
            # The session's start, or the page it went to, in the audit
            # log (Blitnoï extension, docs/specs/gateway_contract.md, FR-19).
            if _audit.ENABLED and not fragment_ids:
                _finish_step(
                    _audit.run_ended,
                    session_id,
                    _observability.page_path(pages),
                    viewer,
                    remote_ip,
                    resumed=resumed is not None and resumed.from_store,
                )
            # How the run ended, for the run metrics and its trace (Blitnoï
            # extension, docs/specs/speci_issue_9159.md, FR-3, FR-15).
            if _observability.METRICS or traced is not None:
                _observe_end(
                    traced,
                    pages,
                    "compile_error"
                    if compile_failed
                    else "error"
                    if not ran_without_errors
                    else "rerun"
                    if rerun_asked
                    else "stopped"
                    if stopped
                    else "success",
                )
    # What the run leaves, its module's cycles first, is collected off this
    # thread, once it has answered (`runner.postScriptGC`).
    _post_run_gc.run_ended()
    return ran_without_errors


def _observe_end(traced: Any, pages: _navigation.PagesState, status: str) -> None:
    """Tells the server how the run ended and the page it ran, and ends the
    run's spans. A newer run that stopped this one makes it a `rerun`."""
    try:
        page = _observability.page_path(pages)
        stopped_by = _blitnoi.set_run_outcome(
            "error" if status == "compile_error" else status, page
        )
        if status == "stopped" and stopped_by == "rerun":
            status = "rerun"
        if traced is not None:
            _observability.end_run(traced, status, page)
    except Exception:
        logging.getLogger(__name__).exception("The end of a run was not measured.")


def _finish_step(step: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    """Runs a step that ends a run. A newer run that stops this one as it
    ends, as the step sends to the browser, leaves the other steps to run,
    and the run to end as it would have."""
    with contextlib.suppress(_blitnoi.StopScript):
        step(*args, **kwargs)


def check_script(path: str) -> bool:
    """Runs the script in a session of its own, which no browser sees, as
    Streamlit's script health check does; returns whether it ran without an
    uncaught exception."""
    session_id = f"script-health-check-{uuid.uuid4()}"
    # Streamlit's `calc_hash` of the path, as the server computes it.
    script_hash = hashlib.blake2b(path.encode(), digest_size=16).hexdigest()
    try:
        # As in Streamlit, the check runs as a made-up viewer.
        return run_script(
            path,
            session_id,
            script_hash,
            None,
            user_info=_json.dumps({"email": "test@example.com"}),
        )
    finally:
        end_session(session_id)


# Why the run of a session under the control endpoint's check failed, by
# session; a session is there only while it is checked.
_check_failures: dict[str, str] = {}
_CHECK_ERROR_LENGTH = 500


def _note_check_failure(session_id: str, exception: BaseException) -> None:
    if session_id in _check_failures:
        text = f"{type(exception).__name__}: {exception}".strip()
        first = text.splitlines()[0] if text else type(exception).__name__
        _check_failures[session_id] = first[:_CHECK_ERROR_LENGTH]


def check_script_as(
    path: str, user_info: str, remote_ip: str | None = None
) -> str | None:
    """Runs the script in a session of its own, which no browser sees, as
    the viewer a supervisor names (Blitnoï extension,
    docs/specs/gateway_contract.md, FR-24); returns what went wrong, or
    `None` for a run that ended without an uncaught exception."""
    session_id = f"control-check-{uuid.uuid4()}"
    script_hash = hashlib.blake2b(path.encode(), digest_size=16).hexdigest()
    _check_failures[session_id] = ""
    try:
        if run_script(
            path,
            session_id,
            script_hash,
            None,
            remote_ip=remote_ip,
            user_info=user_info or None,
        ):
            return None
        return _check_failures[session_id] or "the script raised an exception"
    finally:
        _check_failures.pop(session_id, None)
        end_session(session_id)


def cache_stats(
    active_session_ids: list[str],
) -> tuple[list[tuple[str, str, int]], ...]:
    """The memory of the caches and of the session states of the connected
    sessions, for `/_stcore/metrics`, as Streamlit measures them."""
    from blitnoi import _config  # noqa: PLC0415

    data, resource = _caching.memory_stats()
    expensive = bool(_config.get_option("server.enableExpensiveMemoryStats"))
    with _sessions_lock:
        states = [_sessions.get(session_id) for session_id in active_session_ids]
    session_state = [
        (
            "st_session_state",
            "",
            (_caching.safe_sizeof(state) if expensive else len(state.keys_for_stats()))
            if state is not None
            else 0,
        )
        for state in states
    ]
    return data, resource, session_state


def task_stats() -> tuple[list[tuple[str, int]], int, int, float] | None:
    """The background tasks that ended, by status, how many functions run
    now, how many of those were asked to stop, and the seconds they have
    run in all; None until an app starts one
    (docs/specs/speci_issue_6687.md, FR-12)."""
    stats = _background_tasks.task_stats()
    if stats is None:
        return None
    ended, running, cancelled, seconds = stats
    return sorted(ended.items()), running, cancelled, seconds


def storage_stats() -> tuple[list[tuple[str, str, int]], bool] | None:
    """The requests of the shared cache to its store, and whether it
    bypasses the store, for `/_stcore/metrics`; None without a shared cache
    (docs/specs/speci_issue_5849.md, FR-25)."""
    manager = _caching._shared_manager
    return None if manager is None else manager.shared.stats()


# The note FR-7 adds to Python's own error, which says what to do.
_NESTED_LOOP_NOTE = (
    "This script uses top-level await, so it already runs in an event loop. "
    "Use `await main()` instead of `asyncio.run(main())`."
)
_NESTED_LOOP_ERROR = "cannot be called from a running event loop"


def run_entrypoint(entrypoint: Callable[[], Any]) -> None:
    """Runs the callable of an `st.App`, and refuses one that returns what
    remains to be run, as Streamlit's `_invoke_script_entrypoint`."""
    result = entrypoint()
    if not (
        inspect.isawaitable(result)
        or inspect.isgenerator(result)
        or inspect.isasyncgen(result)
    ):
        return
    # Closed as far as it can be, so that nothing warns of a coroutine nobody
    # awaited.
    try:
        if callable(close := getattr(result, "close", None)):
            close()
        elif callable(cancel := getattr(result, "cancel", None)):
            cancel()
    except Exception:
        logging.getLogger(__name__).debug(
            "Failed to close rejected entrypoint result.", exc_info=True
        )
    raise StreamlitAPIException(
        "st.App callable entrypoints must not return an awaitable or generator. "
        "Run that work synchronously and return a normal value instead.",
        error_id="app-callable-returns-awaitable-or-generator",
    )


def run_body(code: Any, module: types.ModuleType, session_id: str) -> None:
    """The script's body (docs/specs/speci_issue_8488.md, FR-5 and FR-8).

    A script that awaits at top level compiles to a coroutine: it runs on
    the session's loop, and what it left there is settled before the run
    ends. Any other script runs as it always has.
    """
    if not code.co_flags & inspect.CO_COROUTINE:
        exec(code, module.__dict__)  # noqa: S102
        return
    try:
        _async.run_now(eval(code, module.__dict__), "script")  # noqa: S307
    except RuntimeError as error:
        # `asyncio.run()` inside an async script. Python's message says what
        # went wrong; the note says what to write instead.
        if _NESTED_LOOP_ERROR in str(error) or "event loop is already running" in str(
            error
        ):
            # The note reaches the log through `add_note`, and the page
            # through the attribute `_stack_trace` looks for: only an
            # exception Blitnoï marked gains a row, so what a valid
            # Streamlit script shows is untouched (P-1).
            if hasattr(error, "add_note"):
                error.add_note(_NESTED_LOOP_NOTE)
            error._blitnoi_note = _NESTED_LOOP_NOTE  # type: ignore[attr-defined]  # noqa: SLF001  # ty: ignore[missing-attribute]
        raise


@dataclass(frozen=True, slots=True)
class SessionContext:
    """What a session's on_end functions see (docs/specs/speci_issue_7688.md,
    FR-3): as its last run had it."""

    path: str
    script_hash: str
    client_headers: list[tuple[str, str]]
    remote_ip: str | None
    context_info: tuple[Any, ...] | None
    user_info: dict[str, Any]


def session_context(session_id: str) -> SessionContext | None:
    with _sessions_lock:
        return _session_contexts.get(session_id)


def _session_part(
    store: dict[str, Any], session_id: str, build: Callable[[], Any]
) -> Any:
    """The session's entry of `store`, built when it has none. `build` is
    called with `_sessions_lock` released, never under it: see the warning
    where the lock is declared. Two runs of one new session may both build,
    and the first to insert wins, which costs one object and no correctness."""
    with _sessions_lock:
        value = store.get(session_id)
    if value is not None:
        return value
    made = build()
    with _sessions_lock:
        return store.setdefault(session_id, made)


def plan_fragment_run(
    session_id: str, fragment_ids: list[str], from_browser: bool
) -> list[str] | None:
    """The fragments to run, outer ones first; None when the browser asked
    for a fragment the session no longer has, as Streamlit drops those."""
    with _sessions_lock:
        storage = _fragments.get(session_id)
    if storage is None:
        return None if from_browser else fragment_ids
    if from_browser and not storage.contains(fragment_ids[0]):
        return None
    return storage.order_fragment_ids(fragment_ids)


def end_plain_test_run(session_id: str) -> None:
    """Streamlit 1.66 gives each plain AppTest run a temporary loop (C-5)."""
    with _event_loops_lock:
        loop = _event_loops.get(session_id)
        if loop is None or getattr(loop, "_blitnoi_native_asyncio", False):
            return
        _event_loops.pop(session_id)
    _async.close_loop(loop)


def end_session(session_id: str, reason: str | None = None) -> None:
    """Retires a session that leaves the process; first, its on_end
    functions run (docs/specs/speci_issue_7688.md, FR-3), for `reason`, or
    "closed": the runtime does not say why yet, and an eviction ran them
    before its snapshot."""
    _durable.run_end_callbacks(session_id, reason or "closed")
    with _sessions_lock:
        _session_contexts.pop(session_id, None)
        retired = (
            _sessions.pop(session_id, None),
            _fragments.pop(session_id, None),
            _pages.pop(session_id, None),
            _script_globals.pop(session_id, None),
            _viewers.pop(session_id, None),
            _seeded_contexts.pop(session_id, None),
        )
    with _event_loops_lock:
        event_loop = _event_loops.pop(session_id, None)
    if event_loop is not None and not event_loop.is_closed():
        _async.close_loop(event_loop)
    # Release user objects outside the lock and after async generators close.
    del retired
    _caching.clear_session(session_id)
    _lazy_dataframe.source_manager.clear_all_for_session(session_id)
    _media.forget_deferred(session_id)
    _server_state.forget_session(session_id)
    _background_tasks.forget_session(session_id)
    _client_storage.forget(session_id)
    _container_end.forget_session(session_id)
    _durable.forget_session(session_id)
    _durable.forget_ended(session_id)
