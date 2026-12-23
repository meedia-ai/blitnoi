# Functional specification: a guard before the callbacks

| | |
|---|---|
| Source request | A production app, 2026-10-21: "Run an app-level session guard before widget callbacks, or end another account's live sessions" |
| Related requests | [7688](speci_issue_7688.md) (`on_start`, `on_end`, and FR-9's `bn.ext.sessions.end()`, also asked by that app), [8518](speci_issue_8518.md) (local sign-in, and the recheck of connected sessions, its FR-20) |
| Status | Delivered on 2026-10-21: `bn.ext.sessions.guard` ([Extensions](../extensions/session-hooks.md), [guide](../sessions.md)) |
| Date | 2026-10-21 |
| Baseline | Streamlit 1.69.0 |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | 7688: `bn.ext.sessions`, the per-app registry of `on_end`, `end()` |

---

## 1. Summary

As in Streamlit, a widget's callback runs before the script, so a check
the script makes at its top (is the account still active, is the session
expired, may it still see this organisation) comes too late: an account
disabled by an administrator can still do one action per open session.
The only workaround is a decorator on every sensitive callback, and a
callback that lacks one is a hole no test shows. Blitnoï adds
**`bn.ext.sessions.guard(fn)`**: a function of the app that runs before
the callbacks of every run, and can end the session before any of them
runs. Tier 0.

## 2. Understanding the need

- The app keeps its own accounts, in a database of its own. Its
  `check_session_security()` runs at the top of the script: it ends the
  session (`logout()`, then `bn.ext.sessions.end()`) when the account is
  gone or inactive, the session expired, or the active organisation is no
  longer accessible. It has 67 `on_click`/`on_change` callbacks, which run
  before that check.
- The request asks whether `users.revoke_sign_ins` of `blitnoi.ext.auth`
  ends the WebSockets already open. It does: `revoke_sign_ins` and
  `disable` call `changed()`, which runs `recheck()` at once, and a
  session whose sign-in ended is closed (or run again as an anonymous
  viewer without the gate); other processes follow within
  `blitnoi.auth.recheckInterval`. An app with its own accounts does not
  benefit: Blitnoï does not know who its viewers are.
- A callback needs widgets that a previous run of its session registered
  in this process (`_call_callbacks` reads the metadata of the previous
  run). A guard registered at the top of the script, by any run of the
  app, is therefore in place before any callback can run.
- Streamlit has no hook between the widget values and the callbacks
  (checked on the release of that date).

## 3. Goals and non-goals

- **G1.** An app's check runs before the callbacks of every run, and a
  session it ends runs none.
- **Non-goals.** Ending the open sessions of an account from an
  administrator's session (asked as the second option): with the guard,
  such a session can no longer act, and only its page stays shown until
  its next interaction; the cost (sessions waiting for their browser,
  sessions in a store, other processes) is not worth it today. A guard per
  widget or per callback. A change to `blitnoi.ext.auth`.

## 4. Functional requirements

- **FR-1. `bn.ext.sessions.guard(fn)`.** A decorator or a call, at the top
  of the script, whatever the viewer. As for `on_end`, the first run that
  reaches it registers `fn` for the app (its main script's path), once by
  name; several guards run in the order they were registered.
- **FR-2.** `fn` takes no argument. It runs in every run that brings
  widget values from the browser, fragment runs included (the browser
  sends them at every interaction), after the values are applied and
  before the rules of a submitted form and every callback. A run asked by
  `st.rerun()`, and a session's first run, bring none. It runs as a
  callback does, outside any fragment; an async `fn` runs to completion.
- **FR-3.** When `fn` calls `bn.ext.sessions.end(url)`, the session ends
  as FR-9 of 7688 says, and the run stops there: no other guard, no form
  rule, no callback and no script runs. When `fn` calls `st.stop()`, no
  callback and no script runs, and the session goes on.
- **FR-4.** An exception in `fn` fails closed: no callback and no script
  runs, and the exception shows as an error of the script.
- **FR-5.** `st.rerun()` in `fn` raises `StreamlitAPIException` with
  `error_id="session-guard-rerun"`. Registration outside a run, or of a
  non-callable, raises `session-guard-context`.
- **FR-6.** Under `AppTest`, the guard runs as on a server; `end()` stops
  the run, without a browser to send away.

## 5. Compatibility requirements

- **C-1.** Without `guard`, nothing changes: the callbacks run as in
  Streamlit.
- **C-2.** On Streamlit, `bn.ext` is absent (A-7); a script meant for both
  tests `hasattr(st, "ext")` and keeps its decorators there.

## 6. Documentation requirements

- **D-1.** The "Session hooks" section of `docs/extensions.md` and
  `docs/sessions.md` gain `guard`, with the example of an app with its own
  accounts, and say that `users.disable` and `users.revoke_sign_ins` of
  `blitnoi.ext.auth` already end the open sessions of their account.
- **D-2.** The README's extension table names `guard` in the sessions row.

## 7. Delivery (non-normative)

- `_sessions.py`: the registry of guards per script path, beside
  `_on_end`.
- `_state.py`: `_run_session_guards()`, called in `on_script_will_rerun`
  before `_check_form_rules()`; `RunContext.in_session_guard`, under which
  `end()` raises `StopScript` once the close is asked.
- `ext/sessions.py`: `guard`.
- `tests/test_sessions.py`: under `AppTest`; `test_session_sign_out_browser.py`:
  a guard that ends the session against a server, under either protocol.

## 8. Acceptance criteria

1. A guard that records its calls runs before a button's `on_click`, and
   not in the first run; also before a callback in a fragment.
2. A guard that calls `end()`, or `st.stop()`: the callback and the script
   do not run, and no error shows.
3. Against a server, under either protocol: once the account is disabled,
   a click ends the session, the browser loads the guard's URL, and the
   callback does not run.
4. A guard that raises: the callback and the script do not run, and the
   error shows.
5. `st.rerun()` in a guard raises `session-guard-rerun`; `guard` outside a
   run, or with a non-callable, raises `session-guard-context`.
