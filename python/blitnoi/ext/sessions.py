# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï extension: sessions that outlive a disconnection, a reload and a
restart (docs/specs/speci_issue_6602.md, FR-5).

With `blitnoi.sessions.backend = "store"`, a session whose browser went away
goes to a store, and comes back from it when the browser does: its widget
values, `st.session_state`, its page and its query parameters. This module
says what travels, and rebuilds what cannot:

    import blitnoi as bn

    bn.ext.sessions.exclude("conn", "model")   # never written to the store

    @bn.ext.sessions.on_resume
    def rebuild() -> None:                      # once, in the first run
        bn.session_state.conn = connect()

A session's start and its end have a hook each
(docs/specs/speci_issue_7688.md):

    @bn.ext.sessions.on_start
    def arrive() -> None:                       # once, in the first run
        bn.session_state.conn = connect()

    @bn.ext.sessions.on_end
    def leave() -> None:                        # once the session leaves
        bn.session_state.conn.close()

A guard runs before the callbacks of every run (docs/specs/session_guard.md):

    @bn.ext.sessions.guard
    def still_allowed() -> None:
        if not account_active(bn.session_state.get("username")):
            bn.ext.sessions.end()               # no callback runs

On Streamlit, `st.ext` does not exist: a script meant for both tests
`hasattr(st, "ext")` first.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from blitnoi import _blitnoi, _config, _sessions, _state
from blitnoi._user import make_url_path
from blitnoi.errors import StreamlitAPIException

# `resumed`, `expired` and `ending` are attributes of the module, which
# __getattr__ gives.
__all__ = [
    "end",
    "evict",
    "exclude",
    "guard",
    "include",
    "on_end",
    "on_resume",
    "on_start",
]

_F = TypeVar("_F", bound=Callable[[], Any])


def _context(what: str, error_id: str) -> Any:
    context = _state.current()
    if context is None or context.session_id is None:
        raise StreamlitAPIException(
            f"bn.ext.sessions.{what}() must be called from the app script.",
            error_id=error_id,
        )
    return context


def exclude(*keys: str) -> None:
    """Blitnoï extension: keeps these keys of `st.session_state` out of the
    store: they are never written, and are absent after a resume. Idempotent;
    call it at the top of the script.

    Parameters
    ----------
    *keys : str
        Keys of `st.session_state`. Widgets without a key travel whatever the
        policy says.
    """
    context = _context("exclude", "session-persist-policy")
    _sessions.set_policy(context.main_script_path, "exclude", keys)


def include(*keys: str) -> None:
    """Blitnoï extension: the opposite policy: only these keys of
    `st.session_state` travel. `include` and `exclude` in the same app raise
    `session-persist-policy`.

    Parameters
    ----------
    *keys : str
        Keys of `st.session_state`. Widgets without a key travel whatever the
        policy says.
    """
    context = _context("include", "session-persist-policy")
    _sessions.set_policy(context.main_script_path, "include", keys)


def on_resume(fn: _F | None = None) -> Any:
    """Blitnoï extension: registers `fn`, which runs once when a session is
    resumed from the store, with `st.session_state` already restored, as the
    first run of that session reaches this call: at the top of the script,
    before anything else it does. A decorator, or a call.

    An exception in `fn` shows in the app as an error of the script does.

    Parameters
    ----------
    fn : callable
        A function that takes no argument, which rebuilds what could not
        travel: a connection, a model, an open file.
    """
    context = _context("on_resume", "session-on-resume-context")
    if fn is None:
        return on_resume
    if not callable(fn):
        raise StreamlitAPIException(
            f"bn.ext.sessions.on_resume() takes a function, not {type(fn).__name__}.",
            error_id="session-on-resume-context",
        )
    if context.session_resumed:
        _sessions.run_callbacks(context, fn)
    return fn


def on_start(fn: _F | None = None) -> Any:
    """Blitnoï extension: registers `fn`, which runs once per session, in the
    session's first run, as that run reaches this call: at the top of the
    script, before anything else it does, and before an `on_resume` call
    that follows it. A session resumed from the store starts too. A
    decorator, or a call (docs/specs/speci_issue_7688.md, FR-1).

    `fn` runs in the run's context: `st.session_state`, `st.context`,
    `st.query_params` and the output commands work as in the script. An
    exception in `fn` shows in the app as an error of the script does.

    Parameters
    ----------
    fn : callable
        A function that takes no argument, which opens what the session
        needs: a connection, a subscription, an audit line.
    """
    context = _context("on_start", "session-on-start-context")
    if fn is None:
        return on_start
    if not callable(fn):
        raise StreamlitAPIException(
            f"bn.ext.sessions.on_start() takes a function, not {type(fn).__name__}.",
            error_id="session-on-start-context",
        )
    if context.session_started:
        _sessions.run_callbacks(context, fn, context.start_callbacks_ran)
    return fn


def on_end(fn: _F | None = None) -> Any:
    """Blitnoï extension: registers `fn`, which runs once when the session
    leaves the process: its browser gone past
    `blitnoi.sessions.disconnectedTtl`, an eviction to the store, an ended
    sign-in, or the server's shutdown. A decorator, or a call, at the top of
    the script; the first run that reaches it registers `fn` for the app
    (docs/specs/speci_issue_7688.md, FR-3).

    `fn` runs on a thread of its own, with `st.session_state` readable and
    writable (what it writes is discarded, except before an eviction, where
    it travels), `st.context` and `st.user` readable, and every output
    command a no-op. `bn.ext.sessions.ending` says why the session ends. An
    exception in `fn` is logged with the session's ID, and the session ends
    all the same; the end waits for `fn` up to ten seconds.

    Parameters
    ----------
    fn : callable
        A function that takes no argument, which closes what `on_start`
        opened.
    """
    context = _context("on_end", "session-on-end-context")
    if fn is None:
        return on_end
    if not callable(fn):
        raise StreamlitAPIException(
            f"bn.ext.sessions.on_end() takes a function, not {type(fn).__name__}.",
            error_id="session-on-end-context",
        )
    _sessions.register_on_end(context.main_script_path, fn)
    return fn


def guard(fn: _F | None = None) -> Any:
    """Blitnoï extension: registers `fn`, which runs before the callbacks of
    every run that brings widget values, for an app that checks its
    viewers itself: a callback runs before the script, and so before any
    check at its top. A decorator, or a call, at the top of the script,
    whatever the viewer; the first run that reaches it registers `fn` for
    the app (docs/specs/session_guard.md).

    `fn` runs as a callback does, before the rules of a submitted form.
    `bn.ext.sessions.end()` in `fn` ends the session, and no callback nor
    the script runs; `st.stop()` stops the run the same way, the session
    going on. An exception in `fn` shows as an error of the script, and no
    callback runs. `st.rerun()` raises `session-guard-rerun`.

    Parameters
    ----------
    fn : callable
        A function that takes no argument, which ends the session of a
        viewer who may no longer act.
    """
    context = _context("guard", "session-guard-context")
    if fn is None:
        return guard
    if not callable(fn):
        raise StreamlitAPIException(
            f"bn.ext.sessions.guard() takes a function, not {type(fn).__name__}.",
            error_id="session-guard-context",
        )
    _sessions.register_guard(context.main_script_path, fn)
    return fn


def evict() -> None:
    """Blitnoï extension: writes the session to the store now, and closes its
    connection once the run is over, for an app that knows the viewer is
    leaving. A browser that comes back resumes it from the store.

    Needs `blitnoi.sessions.backend = "store"`. With
    `blitnoi.sessions.strict`, a value that cannot be pickled raises
    `session-state-unserializable` here. Under `AppTest`, nothing is written.
    """
    context = _context("evict", "session-evict-context")
    settings = _sessions.settings()
    if settings.backend != "store":
        raise StreamlitAPIException(
            'bn.ext.sessions.evict() needs blitnoi.sessions.backend = "store".',
            error_id="session-backend-memory",
        )
    # What would be written, checked now, so that an error shows in the app.
    _sessions.snapshot(
        context.session_state, context.main_script_path, strict=settings.strict
    )
    _blitnoi.request_session_eviction(context.session_id)


def end(url: str | None = None) -> None:
    """Blitnoï extension: ends the session now, for an app that signs its
    viewers in and out itself. Its connection closes, its `on_end`
    functions run with `bn.ext.sessions.ending` set to `"closed"`, and its
    `st.session_state`, widget values and page are dropped: a reload cannot
    take them back. The browser then loads `url`, where a new session
    starts.

    `st.session_state.clear()` is not a sign-out: as in Streamlit, the
    widgets on the page keep their values, and send them again.

    Works with either backend; with `blitnoi.sessions.backend = "store"`,
    nothing is written to the store. Under `AppTest`, which has no browser,
    nothing happens.

    Parameters
    ----------
    url : str or None
        Where the browser goes: a path of the app, such as
        `"/?page=home"`, or an address. None, the default, is the app's
        home page, `server.baseUrlPath` included.
    """
    context = _context("end", "session-end-context")
    if url is None:
        url = make_url_path(_config.get_option("server.baseUrlPath") or "", "/")
    elif not isinstance(url, str):
        raise StreamlitAPIException(
            f"bn.ext.sessions.end() takes a URL string, not {type(url).__name__}.",
            error_id="session-end-context",
        )
    # False when no browser is connected to the session, as under AppTest.
    _blitnoi.auth_close_session(context.session_id, url)
    if context.in_session_guard:
        # No callback runs (docs/specs/session_guard.md, FR-3).
        raise _blitnoi.StopScript("bn.ext.sessions.end()")


def __getattr__(name: str) -> Any:
    if name == "resumed":
        # True during the first run after a resume from the store (FR-5).
        context = _state.current()
        return bool(context is not None and context.session_resumed)
    if name == "expired":
        # True during the first run of a session that replaces one its
        # browser named, gone since (docs/specs/speci_issue_1628.md, FR-2).
        context = _state.current()
        return bool(context is not None and context.session_expired)
    if name == "ending":
        # In an on_end function, why the session ends: "closed", "evicted"
        # or "shutdown"; None elsewhere (docs/specs/speci_issue_7688.md, FR-4).
        context = _state.current()
        return context.session_ending if context is not None else None
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
