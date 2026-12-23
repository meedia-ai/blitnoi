# Functional specification: the life of a session and of the server

| | |
|---|---|
| Source request | [streamlit/streamlit#7688](https://github.com/streamlit/streamlit/issues/7688), "On session start/shutdown hooks" |
| Related requests | [#6611](https://github.com/streamlit/streamlit/issues/6611) (graceful shutdown of the server), [#8545](https://github.com/streamlit/streamlit/issues/8545) (shut the session down when the tab closes), [#2838](https://github.com/streamlit/streamlit/issues/2838) (rerun from another thread, answered by 10067), [6602](speci_issue_6602.md) (durable sessions: `disconnectedTtl`, `on_resume`), [1370](speci_issue_1370.md) (the bundle, which stops its server once the app is closed) |
| Status | Delivered on 2026-09-26: `on_start`, `on_end`, `ending`, `blitnoi.server.exitWhenIdle` ([Extensions](../extensions/session-hooks.md), [guide](../sessions.md)); part of the round of small gains of 2026-09-26 ([evaluation](new_features.md#10-fourth-round-the-round-of-small-gains-of-2026-09-26)) |
| Date | 2026-09-26 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `1408996` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | 6602: `bn.ext.sessions`, `on_resume`, the session's end in `_runner.end_session`; the server's orderly shutdown on `SIGTERM` and `Ctrl-C` |

---

## 1. Summary

An app that opens a connection, starts a subscription or writes an audit
line when a viewer arrives has nowhere to do it once, and nowhere to undo
it when the viewer leaves: the script runs at every interaction, and the
session's end is silent. #7688 asks for the two hooks. Blitnoï adds them to
`bn.ext.sessions`: **`on_start`**, which runs in the session's first run,
and **`on_end`**, which runs when the session leaves the process, with
`st.session_state` still readable. Beside them, one option answers the
case of a server that should not outlive its viewers:
**`blitnoi.server.exitWhenIdle`**, which stops the server once it has had
no session for that long. The orderly shutdown of #6611 exists already;
#8545 is answered by 6602's `disconnectedTtl`, and both get documented
here. Tier 0.

## 2. Understanding the need

- **#7688**, opened 2023-11-08, 30 👍. The request: "a hook that runs when
  a session starts and one when it ends", for connections, per-user
  resources and logging; the workaround is a key in `st.session_state`
  for the start, and nothing for the end. No design from the maintainers.
- **#6611**, 18 👍: the server should finish what it runs before exiting
  on `SIGTERM`. Blitnoï's `serve` already selects on `SIGTERM` and
  `Ctrl-C`, asks the app to shut down, and waits for the sessions to
  finish (`AppShutdown`, `session.rs`).
- **#8545**, 15 👍: end the session when the tab closes. 6602's
  `blitnoi.sessions.disconnectedTtl` sets how long a session waits for its
  browser; at `0` it ends at once.
- 6602 delivered `on_resume`, registered at the top of the script and run
  in the first run after a resume; the same shape serves `on_start`. The
  session's end goes through `_runner.end_session`, which retires the
  session's state, and through `ScriptRunner::end_session` on the Rust
  side, called off the runtime's threads.
- 1370 needs a server that exits when its viewer has gone (its FR-11).

## 3. Goals and non-goals

- **G1.** A function runs once when a session starts, before the rest of
  the script's first run, and one when it ends, with the session's state.
- **G2.** A server can be told to exit once it has no session.
- **G3.** What exists is documented where the requests point: orderly
  shutdown, and sessions that end when the tab closes.
- **Non-goals.** Server start and stop hooks for the app's own code
  (`st.App` has its lifespan for that); a hook on every rerun (the script
  is that); a reason argument on `on_end` beyond what FR-4 gives.

## 4. Functional requirements

- **FR-1. `bn.ext.sessions.on_start(fn)`.** A decorator or a call, at the
  top of the script. `fn` takes no argument and runs, once per session,
  in the session's first run, when the script reaches the call: after a
  resume from the store too, before `on_resume`'s function. It runs in the
  run's context: `st.session_state`, `st.context`, `st.query_params` and
  output commands work as in the script. An exception shows as an error
  of the script.
- **FR-2.** Registration outside a run raises `StreamlitAPIException`
  with `error_id="session-on-start-context"`; a non-callable raises the
  same.
- **FR-3. `bn.ext.sessions.on_end(fn)`.** Registered the same way, per
  app (the main script's path), by the first run that reaches it. `fn`
  takes no argument and runs when the session leaves the process: its
  browser gone past `disconnectedTtl`, an eviction to the store (6602), an
  ended sign-in (8518), or the server's shutdown. It runs in a thread of
  the script runner, with `st.session_state` readable and writable (what
  it writes is discarded, except before an eviction, where it travels),
  `st.context` and `st.user` readable, and every output command a no-op.
  An exception is logged with the session's ID and does not stop the end.
- **FR-4.** `bn.ext.sessions.ending` is `"closed"`, `"evicted"` or
  `"shutdown"` inside `on_end`'s function, and `None` elsewhere.
- **FR-5.** `on_end` runs at most once per session, before the session's
  files and caches are released, and the end waits for it up to 10
  seconds; past that, the end proceeds and a warning is logged. Under
  `AppTest`, `on_end` runs when the test ends the session, with
  `ending == "closed"`.
- **FR-6. `blitnoi.server.exitWhenIdle`** (float, seconds, default `0`:
  never), in `[blitnoi.server]`, by `STREAMLIT_BLITNOI_SERVER_EXIT_WHEN_IDLE`.
  With a positive value, the server counts the time since it last had a
  session, from its start or from the moment its last session ended,
  parked sessions included, and once that time reaches the value, shuts
  down as on `SIGTERM`: orderly, `on_end` included. A new session resets
  the count. The exit status is 0, and a line says why the server stopped.
- **FR-7.** A negative value stops the server at startup with a message.
  The option is not scriptable.
- **FR-8.** The documentation of `bn.ext.sessions` states what already
  holds: `SIGTERM` and `Ctrl-C` end the sessions in order, waiting for
  the running scripts (#6611); `disconnectedTtl = 0` ends a session when
  its tab closes (#8545).
- **FR-9. `bn.ext.sessions.end(url=None)`** (added 2026-10-14, after
  a production app's report of a sign-out by `st.session_state.clear()`). Ends
  the session of the run now, for an app that signs its viewers in and out
  itself: its connection closes, `on_end` runs with `ending == "closed"`,
  and the session is dropped, so that no reload takes it back, whatever
  `resumeOnReload` says (an option removed on 2026-11-24, 6602 FR-7);
  nothing is written to a store. The browser loads
  `url`, the app's home page (`server.baseUrlPath` included) by default,
  under either protocol: the session protocol sends the redirect as an
  effect before the connection closes. Outside a run, or with a `url` that
  is not a string, it raises `session-end-context`; without a connected
  browser, as under `AppTest`, it does nothing.

## 5. Compatibility requirements

- **C-1.** Without the hooks and the option, nothing changes.
- **C-2.** `on_resume` keeps its behavior, and runs after `on_start` in a
  resumed session's first run.
- **C-3.** On Streamlit, `bn.ext` is absent (A-7).

## 6. Documentation requirements

- **D-1.** The "Durable sessions" section of `docs/extensions.md`, or a
  new "Session hooks" section before it, with the two hooks, `ending`,
  the option, and the two statements of FR-8; `docs/sessions.md` gains the
  same.
- **D-2.** The README's extension table gains a row.

## 7. Delivery (non-normative)

- `_state.py`: `session_started: bool` on the run context, true in a
  session's first run (`_runner` knows it from the session's creation);
  `session_ending: str | None`.
- `ext/sessions.py`: `on_start`, `on_end`, `ending`; `_sessions.py`: the
  registry of `on_end` functions per script path, and `run_end_callbacks`.
- `_runner.end_session`: builds a minimal context for the session,
  runs the callbacks with a deadline, then retires as today. The Rust
  side already calls it off the runtime's threads.
- `crates/blitnoi-server`: an idle timer on `AppShutdown`'s session count;
  `blitnoi-py/src/server.rs`: the option passed to `run`, and the reason
  printed. `_config_extensions.py`: the option.
- `tests/test_sessions.py` and `test_sessions_server.py`: the hooks under
  `AppTest` and against a server; `exitWhenIdle` with a short value and a
  WebSocket that opens and closes.

## 8. Acceptance criteria

1. `on_start` runs once in a session's first run, and not in the second;
   two sessions run it twice, each with its own `st.session_state`.
2. `on_end` runs when a WebSocket closes and `disconnectedTtl` is 0, with
   the session's state readable and `ending == "closed"`; when the server
   gets `SIGTERM`, with `"shutdown"`; when `bn.ext.sessions.evict()` runs,
   with `"evicted"`, and a value it writes travels to the store.
3. An exception in `on_end` is logged and the session still ends.
4. With `exitWhenIdle = 1`, a server started without a viewer exits after
   about a second with status 0; one whose viewer opens and closes exits
   about a second after the session's end.
5. Without the option, the server runs until interrupted.
6. `on_start` outside a run raises `session-on-start-context`.
