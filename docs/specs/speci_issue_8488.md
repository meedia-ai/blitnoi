# Functional specification: native asyncio in app scripts

| | |
|---|---|
| Source request | [streamlit/streamlit#8488](https://github.com/streamlit/streamlit/issues/8488), "Native asyncio support" |
| Related requests | [#744](https://github.com/streamlit/streamlit/issues/744) (no current event loop in the script thread), [#8308](https://github.com/streamlit/streamlit/issues/8308) (async functions in `st.cache_data` / `st.cache_resource`, fixed since), [#12076](https://github.com/streamlit/streamlit/issues/12076) ("Event loop is closed" with `st.write_stream` and a cached client); Streamlit work, all in the next release: PR [#16167](https://github.com/streamlit/streamlit/pull/16167) (a non-running loop per session on the script thread, merged), PR [#16168](https://github.com/streamlit/streamlit/pull/16168) (async-aware caching, merged), PR [#16860](https://github.com/streamlit/streamlit/pull/16860) (async lifecycle callbacks of `st.cache_resource` refused, merged); still open: PR [#15807](https://github.com/streamlit/streamlit/pull/15807) (spec: persistent event loop on the script thread); issues [#16800](https://github.com/streamlit/streamlit/issues/16800) to [#16803](https://github.com/streamlit/streamlit/issues/16803) (its known limits) |
| Status | Implemented on 2026-09-17, on the Streamlit release after this document's: native scripts, prompt cancellation, concurrent callables with task-local placement, streams, configuration and AppTest lifecycle. C-5 supersedes the original current-loop requirements. [Guide](../async-apps.md), technical design |
| Date | 2026-09-12, updated 2026-09-14 (Streamlit's progress, C-5) |
| Baseline | Streamlit 1.69.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | The Streamlit release of that date, where the behavior this document reports and the evidence in it were checked, called *the baseline* below; *the next release* is the one after it, which brought PRs #16167 and #16168 |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |

---

## 1. Summary

Developers increasingly depend on async libraries: LLM SDKs, async database
drivers, HTTP clients, agent frameworks. Streamlit runs each script on a
thread that has no event loop. So a script can use these libraries only by
starting a throw-away loop with `asyncio.run()` on every rerun, and that
breaks every object bound to a loop ("Event loop is closed", "is bound to a
different event loop"). An `await` at the top of a script is a syntax error.
Async callbacks, fragments and page functions are silently never run.

Blitnoï gives each browser session **one event loop**, which lives as long
as the session and runs on the script's own thread. On top of that loop:

- a script may use `await`, `async for` and `async with` at top level;
- async callbacks, fragments, dialogs, page functions and cached functions are
  awaited;
- `st.write_stream` accepts async iterables inside async code;
- a rerun or `st.stop()` interrupts a script that is waiting in an `await`
  right away, instead of at its next `st.*` command.

All of this touches only code that fails on the baseline, or whose async
code never runs there. A valid Streamlit script, including one that calls
`asyncio.run()` itself, behaves as before.

Making the session loop the **current** loop of plain scripts, so that
`asyncio.get_event_loop()` finds it, would change the environment of every
script without the script asking for it. That is an ambient extension
(policy P-3), and some of its differences can change what a valid Streamlit
script does (C-8). So it is off by default, and a deployment turns it on with
`blitnoi.runner.currentEventLoop` (FR-3, FR-18).

The next release makes a current loop the default of every script (PR
#16167). At that baseline upgrade, this part becomes parity, with
Streamlit's semantics, and the option keeps only what the next release does not
do (C-5).

---

## 2. Understanding the need

### 2.1 Demand signals

- As of 2026-09-12, the request has 153 reactions on the opening post (all
  👍). The bot's "vote with 👍" comment has 40 more. It is open, labelled
  `type:enhancement`, `area:server`, `area:backend` and
  `area:threading/processing`.
- The opening post (thorin-schiffer, 2024-04-12) comes from someone using
  MongoDB through Motor and Beanie. It asks for three things:
  - `asyncio.run()` should not fail;
  - concurrent sessions should not break each other;
  - "async support for on_change and on_click callbacks and caching
    functions".

  It also suggests exposing the server's event loop to scripts. Its own
  workaround stores one cached loop in `st.session_state`, and the author
  reports that it fails with "Event loop is closed" when several sessions
  use the app.
- vikyw89 (2024-05-02, 22 👍): "2024 and no async support... yet".
- mescanne (2024-05-31, 6 👍) and dhdaines (2025-03-14) describe the model.
  Each rerun starts a new thread. A loop started with `asyncio.run()` blocks
  the run, and its tasks cannot reliably use `st.*` once a newer run has
  started. Leaked loops keep threads alive. dhdaines shows the only way to
  reach Streamlit's own server loop, the private
  `st.runtime.get_instance()._get_async_objs().eventloop`, and warns that it
  is unsafe.
- jokester (contributor, 2025-05-01, author of the `streamlit-concurrency`
  library):
  - recommends `asyncio.run(main())` at the end of the script as the pattern
    that works today;
  - argues against sharing the server's loop, because blocking code would
    stall the network and the run context could leak between interleaved
    coroutines. "An event loop should not be shared at a scope larger than
    Streamlit session";
  - asks that the end of a run or session cancel what the user started.
- janantos (2025-08-09) uses `nest_asyncio.apply()` with AutoGen.
- In the related issues:
  - **#744** (2019, 11 reactions, 33 comments, closed) reports
    `RuntimeError: There is no current event loop in thread
    'ScriptRunner.scriptThread'` from a library (pyppeteer) that calls
    `asyncio.get_event_loop()`.
  - **#8308** (101 reactions) asks for async cached functions. Streamlit
    closed it on 2026-09-07: async-aware `st.cache_data` and
    `st.cache_resource` ship in the next release (PR #16168).
  - **#12076** (bug, confirmed, P4) gets "Event loop is closed" after the
    first chat turn when a LangGraph `astream` goes through `st.write_stream`
    and the model client is in `st.cache_resource`.
- Streamlit's maintainers are working on it:
  - PR #15807 (open, 2026-07-03) is a tech spec for "Async-Enabled
    Streamlit", deliverable 1: one persistent, non-running event loop per
    session, installed on the script thread. It has had no activity since.
  - PR #16167 (merged 2026-09-02) ships that deliverable without the
    spec: each session creates a non-running loop when it starts, and
    each run installs it as the script thread's current loop. So
    `asyncio.get_event_loop()` and `run_until_complete()` work in plain
    scripts (#744). PR #16804 documents it. C-5 says what it changes
    here.
  - PR #16168 (merged 2026-09-07) adds the async cache. Its known limits
    are filed as #16800 (background refresh), #16801 (clients bound to a
    loop, cached across reruns), #16802 (stable placement of elements
    written by concurrent tasks) and #16803 (the decorated function is not
    detected as a coroutine function). PR #16860 (merged 2026-09-09)
    then refuses async lifecycle callbacks of `st.cache_resource`.
  - In this issue, sfc-gh-lwilby-1 (2026-05-11) points to "parallel
    fragments", which ship in the baseline as `@st.fragment(parallel=True)`, as
    their answer for dashboards that load a lot of data.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **LLM and agent app developer** (OpenAI or Anthropic async clients, LangChain/LangGraph `astream`, AutoGen) | Stream tokens with `async for`, run tool calls concurrently, keep one HTTP client across chat turns. |
| **Data app developer with async drivers** (Motor/Beanie, asyncpg, async Snowflake or HTTP APIs) | Create a client once per session, or per process, and use it on every rerun without "Event loop is closed". |
| **Dashboard author** | Fetch several sources concurrently, so the page waits for the slowest source rather than for their sum, and still place each result deterministically. |
| **Library author** (stlite, Transformers.js.py, streamlit-concurrency) | A loop present when libraries call `asyncio.get_event_loop()`. Async callables accepted wherever Streamlit takes a callable. |
| **End user of the app** | Pages that load faster, and an interaction that takes effect right away even while the script waits on the network. |
| **Operator** | No leaked threads or loops, bounded cost per session, clean shutdown. |

### 2.3 Needs derived from the discussion

- **N1. Write async code directly in the script.** `await`, `async for` and
  `async with` at top level, with no `asyncio.run()` wrapper. This is what
  people migrating from notebooks expect: Jupyter and IPython already allow
  it.
- **N2. A loop that outlives a run.** Objects bound to a loop (client
  connection pools, queues, locks) must survive reruns. This is the root
  cause in the opening post and in #12076, and today's pattern of one loop
  per `asyncio.run()` cannot meet it.
- **N3. Isolation between sessions.** One session's loop, tasks and blocking
  code must not affect another session. jokester's argument, and the
  multi-session failure of the opening post's workaround, point the same
  way: the loop's scope is the session.
- **N4. A current loop for libraries.** Code that calls
  `asyncio.get_event_loop()` at import time or in a constructor must find a
  loop (#744).
- **N5. Async callables accepted where Streamlit takes callables.** Widget
  callbacks, fragments, dialogs, page functions and cached functions. Today
  they are silently not run.
- **N6. Concurrent I/O with deterministic layout.** Several awaits in
  flight at once, while where each result appears on the page does not
  depend on which finishes first (#16802).
- **N7. Streaming from async sources.** `st.write_stream` of an async
  generator works inside async code, and repeatedly with the same client.
- **N8. Clean cancellation.** A rerun, `st.stop()`, a closed tab or a server
  shutdown cancels what the run started. Nothing keeps running forever
  (mescanne, dhdaines, jokester).
- **N9. No change for existing scripts.** Scripts that manage their own
  loops (`asyncio.run`, `new_event_loop` with `run_until_complete`,
  `nest_asyncio`) keep working.

Interpretations that are **rejected**:

- **Expose the server's event loop to scripts** (opening post). Blitnoï's
  server is Rust (tokio) and has no Python loop to expose. Even under
  Streamlit, one loop shared by all sessions and the network layer lets one
  blocking coroutine stall every user, and it mixes the run contexts of
  different sessions (jokester). One loop per session meets the same need
  (N2, N3) without these risks.
- **Awaitable `st.*` commands** ("handling st.* calls async", which the
  opening post itself calls "unimaginable"). `st.*` commands do not wait on
  I/O: they build an element and queue it. Making them awaitable would
  change the API of every command and gain nothing. The exceptions are the
  few calls that run user code (see FR-12).
- **Background tasks that outlive the run** (mescanne's tasks that "may run
  forever"). They conflict with Streamlit's model, in which a run ends and
  the next one starts from scratch (N8). See §9, Q4.
- **Making `asyncio.run()` reuse the session loop** by patching `asyncio`.
  It would change what valid scripts do (N9). Top-level `await` is the
  supported way to use the session loop.

### 2.4 What Streamlit does today

This table was checked by running each construct with
`streamlit.testing.v1.AppTest` (the baseline) and with
`blitnoi.testing.v1.AppTest` (Blitnoï at commit 425c0e2, CPython 3.13.5), and
by reading the installed sources:

**The next release changed two of these rows**, after the table was checked.
Each session owns a non-running event loop, installed on the thread its runs
use, so `asyncio.get_event_loop()` returns it instead of raising; and
`st.cache_data` and `st.cache_resource` cache what awaiting an `async def`
function returns. Blitnoï follows both since its upgrade. What this
specification asks for is untouched: `await` at top level is still a syntax
error, and an async callback, fragment, dialog or page function is still
never run, that release detecting coroutines in its caching modules alone.

| Construct in the script | The baseline | Blitnoï today |
|---|---|---|
| `await …` at top level | Compile error shown in a dialog: `SyntaxError: 'await' outside function`. The script is compiled with `flags=0` (`script_cache.py`). | Same (`_magic.compile_script`). |
| `asyncio.get_running_loop()` | `RuntimeError: no running event loop` | Same |
| `asyncio.get_event_loop()` | `RuntimeError: There is no current event loop in thread 'ScriptRunner.scriptThread'.` Each run gets a new `threading.Thread` with that name. | Same error, but the thread is named `'Dummy-1'` (see C-7). |
| `asyncio.run(main())` with `st.*` calls in coroutines, including tasks under `asyncio.gather` | Works. Coroutines run on the script thread, where the run context lives (`get_script_run_ctx` reads an attribute of the current thread). | Works: the context is thread-local (`_state._local`, and `CURRENT_RUN` in `runner.rs`). |
| `st.stop()` inside a coroutine run by `asyncio.run` | The run stops. `StopException` derives from `BaseException` and goes through the tasks. | Same (`StopScript` derives from `BaseException`). |
| `st.button(on_click=async_fn)`, then a click | The callback returns a coroutine that is never awaited (`RuntimeWarning`). Its body never runs. | Same |
| `@st.cache_data` on `async def` | `UnserializableReturnValueError`: the coroutine cannot be pickled | Same |
| `@st.cache_resource` on `async def` | The first run works. From the second run on: `RuntimeError: cannot reuse already awaited coroutine`. | Same |
| A loop-bound object from `st.cache_resource` (an `asyncio.Queue`), awaited under `asyncio.run` in two runs | Second run: `RuntimeError: <Queue …> is bound to a different event loop`. This is the class of failure behind #12076. | Same |
| `st.write_stream(async_gen)` in a plain script | Works: `type_util.async_generator_to_sync` makes a new loop and closes it after the stream. | Same (`_commands._async_generator_to_sync`). |
| `st.write_stream(async_gen)` inside `asyncio.run(...)` | `RuntimeError: Cannot run the event loop while another loop is running` | Same |
| `@st.fragment` on `async def`, called | The call returns a coroutine. The body never runs, and nothing is rendered. | Same |
| `asyncio.run(f())`, where `f` is an `@st.fragment` on `async def` (or a `def` fragment that returns a coroutine) | Works. The call adds the fragment's empty container and returns the coroutine. `asyncio.run` runs the body, whose elements go after that container, outside the fragment, and returns its value. | Same |
| "Get or create" a loop (`try: get_event_loop()`, `except RuntimeError: new_event_loop()` and `set_event_loop()`), then `run_until_complete` and `loop.close()` | Works on every run. The `except` branch runs each time. | Same |
| A task left pending by `run_until_complete` on a loop that the script then closes | Never resumed. When it is garbage-collected, asyncio logs "Task was destroyed but it is pending!", and only its `finally` blocks run. | Same |
| `st.Page(async_fn)` with `pg.run()` | Never awaited (`RuntimeWarning`), and the page is empty. | Same |
| A rerun requested while the script waits (`time.sleep`, blocking I/O) | The script stops only at its next `st.*` command (`_maybe_handle_execution_control_request`). | Same, at the next command or use of `st.session_state` (`yield_point`). |
| `asyncio.set_event_loop(loop)` in one run, then `get_event_loop()` in the next | Not visible: new thread. | Not visible either: checked over four runs. |
| Where an event loop exists at all | Only in Streamlit's server, on the main thread. It can be reached only through the private `Runtime._get_async_objs()`. | None on the Rust server. Under `st.App`, only the ASGI server's own loop (`_app.py`). |
| Magic on `await x` as a statement | n/a (syntax error) | Already ignored by magic, like `yield` (`_magic.py`). |

The baseline has no coroutine detection anywhere in its script runner,
callbacks, fragments, navigation or caching: a grep for `iscoroutine` finds
nothing. The only async-aware spot is `st.write_stream`.

---

## 3. Goals and non-goals

### Goals

- **G1.** One event loop per session, kept across reruns (N2, N3). It is
  current on the script thread during runs when the deployment turns on
  `blitnoi.runner.currentEventLoop` (N4, FR-3).
- **G2.** Top-level `await`, `async for` and `async with` in app and page
  scripts (N1).
- **G3.** Async callables accepted by every Streamlit API that takes a
  callable (N5), with semantics that match the next release where Streamlit
  has defined them (caching).
- **G4.** Concurrent I/O with deterministic placement, and async streaming
  (N6, N7).
- **G5.** Prompt, clean cancellation at the end of a run, on rerun, on
  `st.stop()`, at session end and at shutdown (N8).
- **G6.** Every valid Streamlit script behaves and renders exactly as on
  Streamlit (N9).

### Non-goals

- Awaitable versions of `st.*` display commands and widgets.
- Access to the server's event loop, or any loop shared between sessions.
- Tasks that keep running after their run has ended (§9, Q4).
- Using `st.*` from threads the script starts, including
  `asyncio.to_thread` and `loop.run_in_executor` workers. This is the same
  as Streamlit, and it is a possible follow-up (§9, Q7).
- Alternative loop implementations such as uvloop, or trio (§9, Q6).
- Faster CPU-bound code. An event loop gives concurrency of waiting, not
  parallel computation. Parallel computation is roadmap step 6.

---

## 4. Functional requirements

### 4.1 The session event loop

**FR-1. One loop per session.**
- Each session has at most one asyncio event loop, its **session loop**.
  Blitnoï creates it the first time a run of the session needs one (FR-3 to
  FR-15).
- The same loop serves every later run of the session, full runs and
  fragment runs alike, until the session ends.
- A session whose runs never use asyncio never has a loop, and holds no
  file descriptor or thread for one (principle 4 of the README).
- Two sessions never share a loop, even when they run the same script.

**FR-2. Where the loop runs.**
- The session loop runs only on the thread that executes the session's run,
  and only while that run executes.
- Between runs, it is idle: it holds its resources (sockets, pools), but
  none of its tasks makes progress (FR-8 cancels them anyway).
- A run never executes on two threads at once. The loop can move to another
  thread from one run to the next, which asyncio allows.

**FR-3. Current loop during a run (opt-in).**
- This requirement applies only when `blitnoi.runner.currentEventLoop` is
  `true` (FR-18). It is the ambient part of this specification (policy
  P-3), and C-8 lists what it changes.
- With the default, `false`, the session loop is never the thread's current
  loop. Code sees it only while it is running, through
  `asyncio.get_running_loop()` or `asyncio.get_event_loop()` called from a
  coroutine, a callback or a stream that Blitnoï runs on it. In a plain
  script, `asyncio.get_event_loop()` raises Streamlit's `RuntimeError`,
  even after an async callback has created the session loop.
- When the option is on, while a run executes on the script thread,
  `asyncio.get_event_loop()` returns the session loop, unless user code has
  set another loop with
  `asyncio.set_event_loop()` during that run.
- After a call to `asyncio.run()` returns, `asyncio.get_event_loop()`
  returns the session loop again. `asyncio.run()` itself clears the current
  loop when it ends, which was checked on CPython 3.13.
- At the start of each run, the thread has the session loop as current
  loop, or no loop if the session has none yet. What a previous run set
  never carries over.
- `asyncio.get_running_loop()` still raises `RuntimeError` in a plain script,
  where the loop is not running, as today.
- If user code closed the session loop (C-8, D2), Blitnoï replaces it with a
  new session loop at the start of the next run. It does not reopen or
  resurrect the closed one.

**FR-4. End of the session.** When a session ends (the browser left and did
not come back in time, or `AppTest` finished), Blitnoï:

1. cancels the loop's remaining tasks;
2. runs `loop.shutdown_asyncgens()`;
3. releases the loop's default executor (§7);
4. closes the loop.

At server shutdown, Blitnoï does the same for every session, within a
bounded time (5 s in total). It then stops without an "Event loop is closed"
traceback.

### 4.2 Async scripts

**FR-5. Top-level await.**
- An app script, or a page script (`st.Page("page.py")`, the `pages/`
  directory), may contain `await`, `async for`, `async with` and async
  comprehensions at module level. Such a script is an **async script**.
- Blitnoï compiles every script with `ast.PyCF_ALLOW_TOP_LEVEL_AWAIT`. A script
  without top-level `await` compiles to the same bytecode as today: this
  was checked on CPython 3.13. It is not an async script.
- An async script runs as one coroutine, the **run coroutine**, on the
  session loop, driven by Blitnoï. Its module globals, `__main__`,
  `__file__`, `sys.path` handling and exception display are the same as for
  a plain script.
- Defining `async def` functions, without top-level `await`, does not make
  a script async.

```python
import blitnoi as bn
import httpx


@bn.cache_resource(scope="session")
def client() -> httpx.AsyncClient:  # bound to this session's loop
    return httpx.AsyncClient(base_url="https://api.example.com")


city = bn.selectbox("City", ["Paris", "Lyon", "Nantes"])
weather = (await client().get(f"/weather/{city}")).json()
bn.metric("Temperature", f"{weather['temp']} °C")
```

**FR-6. Magic.** Magic behaves the same in async scripts: an `await …`
expression statement is never displayed, as today, and
`data = await load(); data` displays `data`.

**FR-7. Nested loops in async scripts.**
- In an async script, the session loop is running. So `asyncio.run()` and
  `loop.run_until_complete()` raise Python's usual `RuntimeError`, as they
  do in any running loop. So does code that calls them, such as a cached
  sync function that wraps `asyncio.run`.
- Blitnoï adds this note to the exception, shown under the traceback in the
  app:

  ```
  This script uses top-level await, so it already runs in an event loop. Use `await main()` instead of `asyncio.run(main())`.
  ```

- The note is added only when the running loop is the session loop.
- `nest_asyncio.apply()` keeps working where it works today. Blitnoï does not
  patch asyncio.

### 4.3 End of a run, stop and rerun

**FR-8. End of a run.** A run ends when its run coroutine finishes, or,
for a plain script, when `exec` returns. Then:

1. Blitnoï awaits every **tracked awaitable** of the run: async fragments,
   dialogs, page functions and streams started by FR-11 to FR-13 and not
   yet awaited. This includes the coroutine returned by an async fragment
   called in a plain script (FR-12) that the script never started. It does
   not include one that the script already ran itself, for example with
   `asyncio.run`. This mirrors how a run already waits for its parallel
   fragments.
2. It cancels every other task created on the session loop during the run
   that is still pending, and waits for the cancellations to finish, up to
   1 s. This is what `asyncio.run()` does with pending tasks.
3. Only then does the run end in the browser (`script_finished`).

Tasks are never left pending on an idle loop between runs.

**FR-9. Stop and rerun while waiting.**
- A newer run preempts the current one (a widget change, "Rerun", a source
  change with `runner.fastReruns`), or the session stops (`st.stop()` in
  another task, a closed tab, shutdown). If the current run is waiting in
  an `await` on the session loop at that moment, Blitnoï cancels the run's
  tasks at once, without waiting for the next `st.*` command. Target: the
  run stops within 100 ms, whatever the pending await.
- The cancellation ends the run in the same way that Blitnoï's stop does
  today: no error is shown, and the elements already sent stay until the
  next run replaces them.
- If user code catches `asyncio.CancelledError` and goes on, the run still
  stops at its next `st.*` command or use of `st.session_state`, as today.
- This applies only to the session loop. A loop the script starts itself
  (`asyncio.run`), and blocking calls (`time.sleep`, sync I/O), keep
  today's behavior: they stop at the next command.

**FR-10. Exceptions in tasks.**
- `st.stop()`, `st.rerun()` and Blitnoï's internal stop raised in any task of
  the run end the whole run, as if they had been raised by the script
  itself. The run's other tasks are cancelled. No "Task exception was never
  retrieved" message is logged for them.
- An uncaught exception in the run coroutine is displayed like one raised
  by a plain script (`handle_user_script_exception`).
- An exception in an async fragment is displayed in the fragment, as for a
  sync fragment.
- An exception in a task the user created and never awaited is logged in
  the server log once, when the task is collected or cancelled. This is
  asyncio's default. It is not shown in the app.

### 4.4 Async callables accepted by Streamlit APIs

**FR-11. Detection by result.**
- Wherever a Streamlit API accepts a callable, Blitnoï inspects what
  the call returns. If it is a coroutine object (`inspect.iscoroutine`),
  Blitnoï runs it on the session loop, as FR-12 describes.
- Detection is by result, not by `inspect.iscoroutinefunction`. So
  `functools.partial` objects, lambdas that return a coroutine, and objects
  with an `async def __call__` all work. This avoids the #16803 trap.
- Other awaitables that a sync callable returns, such as an `asyncio.Task`
  or `Future` already bound to a loop of the script's, are left alone, as
  on Streamlit. Awaiting them on the session loop could block the run, or
  raise "attached to a different loop", in a valid script (policy P-1).
- What happens next depends on whether a loop is running on the script
  thread at the call (FR-12).

**FR-12. Behavior by call site.** "Not running" means a plain script, or a
callback phase. "Running" means inside an async script or any coroutine.

| Callable | Loop not running | Loop running |
|---|---|---|
| Widget callbacks: every `on_change`, `on_click`, `on_submit`, callable `on_select`, the callable `on_dismiss` of `st.dialog`, and the callbacks of `components.v2` | Run to completion on the session loop before the next callback, in Streamlit's callback order. | Same: callbacks run before the script body, so the loop is never running there. |
| `@st.fragment` on `async def`, called (including `run_every`) | As on Streamlit, the call adds the fragment's container and returns the coroutine. If the script runs it itself (`asyncio.run(f())`), it runs there with Streamlit's result and placement (§2.4). If the script never starts it, it is a tracked awaitable: FR-8 runs it on the session loop, inside the fragment's container, at the end of the run. Several such fragments then run concurrently. A fragment rerun, whose return value nobody receives, works the same way. Returning the fragment's result instead, as a sync fragment does, would break `asyncio.run(f())`, which works on the baseline. | The call reserves the fragment's container at once, schedules the fragment, and returns an `asyncio.Task`. The script may `await` it. If it does not, FR-8 awaits it before the run ends. Several such calls run concurrently (N6). |
| `@st.dialog` on `async def`, called | As a fragment: runs to completion. | As a fragment: returns a Task. The dialog's content is placed in the dialog whatever the order of completion. |
| `st.Page(async_fn)`, then `pg.run()` | The page function runs to completion, and `pg.run()` returns `None`. | `pg.run()` returns a Task. The documentation says `await pg.run()`. If it is not awaited, FR-8 awaits it, and elements written after `pg.run()` may appear above the page's. Blitnoï then logs `` `pg.run()` of the async page "<title>" was not awaited; its elements may appear after those written later in the script.`` once per page per server process. |
| `st.write_stream(async_iterable)` | By default, the stream is consumed as on Streamlit: on a new loop that is closed afterwards. This is valid Streamlit code, and consuming it on the session loop would be ambient (C-8, D10). With `blitnoi.runner.currentEventLoop = true`, it is consumed on the **session loop** instead, which fixes #12076 within a session. Either way, it returns the same value as today. | Reserves the placeholder at once, returns an `asyncio.Task` whose result is today's return value (`str`, or `list`). `text = await st.write_stream(stream)`. If not awaited, FR-8 completes it. |
| `st.cache_data` / `st.cache_resource` on `async def` | FR-14 | FR-14 |

**FR-13. Placement is decided at the call.**
- An element, container, fragment, dialog or stream placeholder takes its
  place on the page when its `st.*` call executes, as today.
- Tasks that write into containers made before them (`slot = st.empty()`,
  `col = st.columns(2)[0]`, the container an async fragment reserves) put
  their output there, whatever order they finish in.
- Calls made directly on `st.*` from concurrent tasks go where the cursor
  is when each call executes. Their order then follows completion order.
  The documentation recommends placeholders or async fragments when the
  order matters (N6, #16802).

```python
import asyncio
import blitnoi as bn


@bn.fragment
async def panel(source: str) -> None:
    data = await fetch(source)  # the three fetches overlap
    bn.subheader(source)
    bn.line_chart(data)


left, middle, right = bn.columns(3)
with left:
    panel("sales")  # each panel keeps its column,
with middle:
    panel("stock")  # whatever finishes first
with right:
    panel("returns")
await asyncio.sleep(0)  # optional: the run awaits the panels anyway
```

**FR-14. Async cached functions.**
- Blitnoï adopts the behavior of the next release's async-aware caching (PR
  #16168). The decorated `async def` returns an awaitable that works with
  `await`, `asyncio.run()` and `asyncio.gather()`. The cache stores the
  **awaited** value. A hit skips the body. Same-key misses that are awaited
  concurrently share one computation, also across the loops of different
  sessions. Elements that the cached function writes are replayed on a hit.
- The limits of the next release apply too, with its messages and `error_id`s
  copied verbatim when Blitnoï takes its sources as reference (§9, Q2):
  - `refresh_mode="background"` is rejected for async functions;
  - async generators are rejected;
  - `validate` and `on_release` callbacks stay synchronous;
  - a `def` function that returns an awaitable is not supported.
- The session loop adds one thing to the next release: a loop-bound resource
  stays valid in a cache with `scope="session"`. That cache's lifetime is the
  session loop's, so an `httpx.AsyncClient` or a Motor client created there
  works on every rerun. A loop-bound resource in the default global scope is
  bound to the session that created it. The documentation says to use
  `scope="session"` for those (§9, Q3, #16801).

**FR-15. Parallel fragments.**
- `@st.fragment(parallel=True)` on an `async def` raises the error of FR-17:
  async fragments already run concurrently on the session loop (FR-12).
- Sync parallel fragments are unchanged. Their worker threads have no current
  loop, as in the baseline, so code inside them that calls `asyncio.run()`
  keeps working.

### 4.5 Concurrency and state

**FR-16. One thread per session run.**
- All the tasks of a run execute on the script thread, one at a time,
  switching only at `await` points.
- `st.session_state`, widgets and the page cursor need no locking. A widget
  created in a task follows the usual ID and duplicate-key rules. Its ID
  does not depend on the order in which tasks run.
- Using `st.session_state` in a task is an interruption point, as in a plain
  script (FR-9).

### 4.6 Validation and errors

**FR-17.** Blitnoï raises `StreamlitAPIException` for the new invalid cases.
It is displayed like Streamlit's own API errors, with a stable `error_id`:

| Condition | Message | `error_id` |
|---|---|---|
| `@st.fragment(parallel=True)` on an `async def` or on a callable whose call returns an awaitable | ```Async fragments cannot use `parallel=True`. They already run concurrently on the session's event loop: call them from an async script and await them together.``` | `fragment-async-parallel-unsupported` |
| An `asyncio.Task` returned by FR-12 in a running session loop, awaited from another loop, for example passed out of the run to `asyncio.run`. The coroutine that an async fragment returns in a plain script is not concerned: it may run on any loop, as on Streamlit. | ```This awaitable belongs to the session's event loop and cannot be awaited from another event loop.``` | `async-awaitable-foreign-loop` |
| An async callable given to a `blitnoi` API on a thread with no session run (a parallel-fragment worker, a thread the user started) | ```<API> received an async function, which can only run on the script's thread. Call it from the script, or pass a regular function.``` | `async-callable-outside-script-thread` |

Python's own errors (for example `asyncio.run() cannot be called from a
running event loop`) are not replaced. FR-7 only adds a note to them.

### 4.7 Configuration

**FR-18.** Two new configuration options, in the `[blitnoi.runner]` table
(policy K-1, K-2). Like Streamlit's options, each is set in `config.toml`,
by an environment variable, or by a command-line flag (K-3). Each is
readable with `st.get_option`. Neither can be changed with `st.set_option`:
like Streamlit's `runner.*` options, they are not scriptable, and Streamlit's
`config-option-not-scriptable` error applies (K-4).

| Option | Type, default | Environment variable | Flag |
|---|---|---|---|
| `blitnoi.runner.nativeAsyncio` | bool, `true` | `STREAMLIT_BLITNOI_RUNNER_NATIVE_ASYNCIO` | `--blitnoi.runner.nativeAsyncio` |
| `blitnoi.runner.currentEventLoop` | bool, `false` | `STREAMLIT_BLITNOI_RUNNER_CURRENT_EVENT_LOOP` | `--blitnoi.runner.currentEventLoop` |

- **`blitnoi.runner.nativeAsyncio`** switches off everything in this section
  when it is `false`.
  - With `false`, Blitnoï behaves exactly as in the §2.4 table. Top-level
    `await` is a syntax error again.
  - Its default, `true`, still reproduces Streamlit's behavior for every
    valid Streamlit script (K-4). What it turns on is reachable only from
    code that fails on the baseline, or whose async code never runs there
    (C-1). So a script "uses" the extension, in the sense of policy P-2,
    when it contains top-level `await` or passes an async callable.
  - The option is the switch that policy P-3 requires. It helps to bisect
    a problem.
- **`blitnoi.runner.currentEventLoop`** turns on the ambient part: FR-3's
  current loop, and consuming async streams of plain scripts on the session
  loop (FR-12).
  - Setting it is how an operator accepts the differences listed in C-8.
  - It has no effect when `blitnoi.runner.nativeAsyncio` is `false`.
- Streamlit reports a `[blitnoi.runner]` table in `config.toml` as "not a
  valid config option" and ignores it (K-5).

### 4.8 Testing

**FR-19.** `blitnoi.testing.v1.AppTest`:
- runs async scripts as the server does, including stop, rerun and end of
  run (FR-8, FR-9);
- accepts an `async def` in `AppTest.from_function`, whose generated script
  awaits it;
- closes the session loop when the test's session ends (FR-4). A test that
  leaves no session behind also leaves no open loop and no `ResourceWarning`.

### 4.9 Interaction with existing behavior

| Feature | Behavior |
|---|---|
| Reruns, `runner.fastReruns`, the rerun on source change | FR-9: waiting async code is cancelled at once. The session loop survives code changes. |
| `st.stop()`, `st.rerun()`, `st.switch_page()` | FR-10. `st.switch_page` in an async task ends the run like in the script. |
| Fragment runs, `run_every` | Use the same session loop. Only the fragment's coroutine runs (FR-12). |
| Forms | A form's `on_click` / `on_submit` callbacks may be async. Nothing else changes. |
| `st.session_state`, `runner.enforceSerializableSessionState` | A loop-bound client stored in session state survives reruns (N2). The serializable check treats it like any other object. |
| `st.cache_data`, `st.cache_resource` | FR-14. Sync cached functions are unchanged. |
| `st.write_stream` | FR-12. Sync generators and other sources are unchanged. |
| `st.spinner`, `st.status`, `st.progress` | Usable around `await` and inside tasks. With concurrent tasks, each shows where its call placed it. |
| `st.navigation`, `pages/` | Page scripts may be async (FR-5). Page functions may be async (FR-12). |
| `st.App` (ASGI) | Unchanged. Its lifespan and routes run on the ASGI server's loop, never on a session loop, and vice versa. |
| `st.connection` | Unchanged. A connection class that creates an async client is subject to FR-14's advice on scope. |
| Scheduler (`BLITNOI_MAX_CONCURRENT_RUNS`) | A run waiting in the loop's selector uses no CPU and gives way to the next run, as a run in `time.sleep` does now. |
| Free-threaded CPython 3.15t | Supported. Session loops of different sessions run in parallel on their own threads. |

---

## 5. Compatibility requirements

- **C-1. Streamlit scripts are unaffected.**
  - Every behavior this specification changes is listed in the §2.4 table,
    and in each changed case the baseline either fails (syntax error,
    `RuntimeError`, `UnserializableReturnValueError`) or never runs the
    async code (a coroutine never awaited).
  - With the default configuration, scripts that do not use top-level
    `await`, and pass no async callable, get the same protobufs, the same
    thread behavior, the same errors and the same log lines and warnings as
    today (policy P-1, P-2). No session loop is created for them, so they
    hold no new descriptor.
  - A valid script that runs an async fragment with `asyncio.run(f())`
    gets Streamlit's page (FR-12). So does a callback that returns an
    `asyncio.Task` or `Future` (FR-11).
  - The only differences a valid Streamlit script can observe come from
    `blitnoi.runner.currentEventLoop`, which is off by default (C-8).
  - Every scenario of `tests/test_streamlit_parity.py` and every page of
    `compat/run_e2e.py` gives the same result as before.
- **C-2. Scripts that manage their own loops.** In a plain script, the
  following keep their current behavior:
  - `asyncio.run(main())`;
  - `asyncio.new_event_loop()` with `run_until_complete`;
  - the opening post's cached-loop workaround;
  - `nest_asyncio.apply()`;
  - a thread with its own loop and `add_script_run_ctx`;
  - the "get or create" pattern that closes its loop (§2.4).

  A parity test covers each, with the default configuration. C-8 says which
  of them behave differently with `blitnoi.runner.currentEventLoop = true`.
- **C-3. No new commands.**
  - The only extensions are top-level `await` in scripts, async callables
    where callables are accepted, the Tasks returned in a running loop
    (FR-12), two config options (FR-18), and three new `error_id`s.
  - No name is added to `st` or `bn.ext` (policy A-2), and no parameter
    (A-1).
  - Signatures are unchanged. `tests/test_api_signatures.py` needs no
    allowlist entry for this specification (A-6).
- **C-4. Portability back to Streamlit.**
  - Top-level `await` is a syntax error on Streamlit.
  - The documentation shows the portable form, which runs on both: an
    `async def main()` with `asyncio.run(main())` at the end of the script.
    It gets FR-8 cancellation on neither, and the session loop only on
    Blitnoï.
- **C-5. Convergence with Streamlit.**
  - Async caching follows the next release exactly (FR-14).
  - If Streamlit ships its persistent script-thread loop (PR #15807) or other
    async features with different semantics, Blitnoï adopts Streamlit's
    behavior for anything a valid Streamlit script can observe. It keeps
    its own additions only where Streamlit has none, with a deprecation
    period of one minor release when they conflict (policy A-5).
  - **Status on 2026-09-14.** PR #16167 (merged 2026-09-02, in the
    nightly of 2026-09-13, planned for the next release) brings what PR #15807
    drafted, with no option: a current loop is Streamlit's behavior from
    the next release. At that baseline upgrade:
    - FR-3 becomes the default, with the next release's semantics where they
      differ from this specification (the table below);
    - `blitnoi.runner.currentEventLoop` keeps only what the next release does
      not do: the streams of plain scripts on the session loop (D10, the #12076
      fix);
    - the parity scenarios of C-8 (AC-17) take the next release's results as
      their reference.

  | Point | The next release (PR #16167) | This specification | At its upgrade |
  |---|---|---|---|
  | Creation of the loop | When the session starts, for every session (`AppSession.__init__`). | When a run first needs it (FR-1); never for a session that does not use asyncio. | Follow Streamlit: D8 then holds for every session. This settles §9, Q5. |
  | `asyncio.get_event_loop()` after `asyncio.run()` | No current loop until the next run: a limit that the PR states. | Returns the session loop again (FR-3). | Follow Streamlit: `RuntimeError` until the next run. |
  | The script closes the loop (D2) | Replaced when the next script runner is created, with the log line "The session-owned script event loop is closed. AppSession is creating a replacement; objects bound to the previous loop may no longer work. Code using the session-owned loop must not close it." | Replaced at the start of the next run, silently (FR-3). | Follow Streamlit, with its log line verbatim. |
  | Tasks left pending on the loop (D4) | Stay pending between runs, and are cancelled when the session ends. | Cancelled at the end of each run (FR-8, step 2). | Follow Streamlit for plain scripts. FR-8, step 2, stays for async scripts and the async callables of FR-11 to FR-13, which Streamlit never runs. |
  | End of the session (FR-4) | Cancels the tasks, runs `shutdown_asyncgens()` and `shutdown_default_executor()`, closes the loop; deferred while a runner still drives it. | The same four steps, within 5 s at server shutdown. | Keep FR-4. |
  | `st.write_stream(async_gen)` in a plain script (D10) | Still a new loop for each stream, closed afterwards (`type_util.async_generator_to_sync`). | The session loop, when the option is on. | Unchanged: D10 stays behind the option. |
  | `AppTest` | A loop of its own for each run, closed afterwards (`LocalScriptRunner`). | The session loop across runs (FR-1). | Follow Streamlit for plain scripts. |
  | A superseded run that still drives the loop | Can overlap with the new run on the shared loop: a limit that the PR states, left to a rerun-coordinator follow-up. | A run never executes on two threads at once (FR-2). | Keep FR-2: no valid script can rely on the overlap. |

  - PR #15807 (open, no activity since 2026-07-03) still covers what
    #16167 leaves out: a running loop, async scripts, loops for parallel
    fragments. Those stay Blitnoï additions (FR-5 to FR-17) until Streamlit
    ships them.
- **C-6. Error texts.** Messages that come from Python's asyncio are
  passed through unchanged, so that answers found on the web keep matching.
- **C-7. Thread name (an existing gap, found while writing this
  specification).**
  - Streamlit runs each script on a thread named `ScriptRunner.scriptThread`.
    Blitnoï's runs appear to Python as `Dummy-N` threads.
  - Error messages that include the thread name, such as the #744 message,
    therefore differ.
  - Blitnoï should give the run thread Streamlit's name for the duration of
    a run. This is independent of this feature, and should be fixed first.
- **C-8. The current loop is ambient, and off by default** (policy P-3).
  - The table lists every difference that a valid Streamlit script
    could observe with `blitnoi.runner.currentEventLoop = true`. A valid
    script here is one with no top-level `await`, and no async callable
    that Streamlit would leave unawaited.
  - D2, D3, D4 and D10 can change such a script's outcome. So the option
    is off by default, as P-3 requires. Setting it is how an operator
    accepts these differences.
  - With the default, `false`, none of them occurs: the session loop is
    never current, and is never used by code that is valid on Streamlit.
  - Each row has a parity scenario in `tests/test_streamlit_parity.py` (AC-17):
    - with the default, it must give Streamlit's result;
    - with the option on, it must give the result in the table.
  - The rows were checked on CPython 3.13.5 against the baseline's
    `AppTest`, or with plain threads that mimic the script thread.

  | # | What the script does | The baseline | With the option on | Outcome of a valid script |
  |---|---|---|---|---|
  | D1 | `asyncio.get_event_loop()` in a plain script, directly or in a library (`nest_asyncio.apply()`, tornado's `IOLoop.current(instance=False)`, "run sync" helpers) | `RuntimeError: There is no current event loop in thread 'ScriptRunner.scriptThread'.` A `try`/`except` takes its fallback branch. | Returns the session loop. The same code takes the other branch. | Changes only through D2 to D4. On its own, the loop it gets is idle, like the one the fallback would create. |
  | D2 | "Get or create" the loop, `run_until_complete`, then `loop.close()` (§2.4) | Works on every run: each run creates a new loop and closes it. | The script closes the session loop. The next run would get "Event loop is closed" (checked), so FR-3 replaces a closed session loop at the start of each run. Loop-bound objects that other code kept from the closed loop still fail. | **Can change.** |
  | D3 | A library or a global cache keeps the loop that it found at import or at construction, process-wide (a module global, `st.cache_resource` in the global scope) | It keeps its own loop, which is never closed. | It keeps one session's loop. When that session ends, FR-4 closes the loop, and other sessions get "Event loop is closed". Two sessions that run it at once get "This event loop is already running". | **Can change.** |
  | D4 | Tasks left pending by `run_until_complete` on the loop that `get_event_loop()` returned | Never resumed. They are destroyed with the loop: at garbage collection, "Task was destroyed but it is pending!" is logged and only their `finally` blocks run (checked). | FR-8 cancels them at the end of the run. Their `except CancelledError` blocks and their `finally` blocks run during the run, and may call `st.*` (checked). The log line disappears. | **Can change**: code runs that Streamlit never runs, or runs later. |
  | D5 | Loop-bound objects (a queue, an `httpx.AsyncClient` pool) created through the returned loop, reused in later runs | "attached to a different loop" or "Event loop is closed" | Work across the runs of the session (N2). | Changes only scripts that fail on Streamlit. |
  | D6 | `asyncio.get_event_loop_policy()`, `asyncio.set_event_loop_policy()`, `uvloop.install()`, `nest_asyncio.apply()` (which patches the policy's class) | Streamlit's default policy | If FR-3 uses a policy (§9, Q5), its type differs, and a script that replaces or patches the policy turns FR-3 off in every session. The policy functions are deprecated in 3.14. Blitnoï's own call to them must not emit a warning (P-2). | None on its own. With FR-3 turned off, a script gets Streamlit's behavior. |
  | D7 | `nest_asyncio.apply()` | Patches a new loop in each run. | Patches the session loop, which stays patched across reruns. `asyncio.run`, as patched by nest_asyncio, then reuses it. | Changes only through D2 to D5. |
  | D8 | Resources: file descriptors, threads, signal handlers | None | 3 descriptors per session that uses asyncio (FR-1, §7.1). No thread: the executor is shared. No signal handler: the script thread is never the main thread, and asyncio installs signal handlers only there. | None, within the operator's `ulimit`. |
  | D9 | A rerun that arrives while a plain script waits in `run_until_complete` on the returned loop | The run stops at its next `st.*` command, after the await completes. | FR-9 cancels the await at once, so the code after it in the preempted run does not run. | None visible on the page: the preempted run is replaced anyway. Side effects outside Streamlit, such as a file written after the await, may not happen. |
  | D10 | `st.write_stream(async_gen)` in a plain script | A new loop for each stream, closed afterwards. Pending tasks created in the generator are destroyed (D4). | The session loop (FR-12). Loop-bound objects survive (D5). Pending tasks are cancelled at the end of the run (D4). | **Can change**, as in D4. |
  | — | `asyncio.get_running_loop()`, `asyncio.run()`, `new_event_loop()` with `set_event_loop()`, libraries that detect a *running* loop (anyio and sniffio, httpx, the sync and async clients of LLM SDKs) | — | Unchanged: the session loop is never running in a plain script, and a loop that the script sets stays current for the rest of that run. | None |
  | — | Libraries that look up the current loop at construction and need it (grpc's `aio` channels, Motor 2) | Construction fails: no current loop. | Construction binds to the session loop. | Changes only scripts that fail on Streamlit. |
  | — | Error messages | "There is no current event loop in thread …" | No longer raised in a plain script. Every other asyncio message is unchanged (C-6). | Covered by D1. |

---

## 6. Documentation requirements

- **D-1. An "Async apps" guide** covering:
  - top-level await;
  - the session loop and its lifetime;
  - concurrency with async fragments and placeholders;
  - `await st.write_stream(...)`;
  - cancellation on rerun;
  - `asyncio.run` in async scripts (FR-7);
  - the portable form (C-4);
  - `blitnoi.runner.currentEventLoop`: what it gives (a loop for libraries
    that call `asyncio.get_event_loop()`, #744), and the differences of
    C-8 that the operator accepts by setting it, in particular D2 and D3.
- **D-2. Loop-bound resources.**
  - Use `st.cache_resource(scope="session")` for clients bound to a loop.
  - What breaks with the global scope and why (FR-14).
  - Worked examples with `httpx.AsyncClient`, Motor and an async LLM SDK.
- **D-3. Blocking code.**
  - A blocking call inside a coroutine stalls the session's other tasks,
    but no other session.
  - Use `asyncio.to_thread` for CPU-bound or sync I/O, and do not call
    `st.*` from there.
- **D-4. Docstrings.** The docstrings of `st.fragment`, `st.dialog`,
  `st.Page`, `st.write_stream`, `st.cache_data`, `st.cache_resource` and of
  the widgets' callback parameters mention async callables and the return
  value in a running loop. Each of these passages is marked "Blitnoï
  extension" (policy A-6).
- **D-5. README.** The README's "Extensions" section (policy D-1) lists:
  - native asyncio, with its tier (Tier 0, §7.4) and its status;
  - the options `blitnoi.runner.nativeAsyncio` and
    `blitnoi.runner.currentEventLoop`;
  - C-4;
  - that Streamlit ignores the `[blitnoi.runner]` table, and reports it as
    not a valid config option (K-5).

---

## 7. How it can be delivered (non-normative)

This section records the constraints that shape the implementation, and the
main options. The design belongs in a separate technical design document.

### 7.1 Hard constraints

- **One thread per run, and the GIL.**
  - Blitnoï runs each script run on a tokio blocking-pool thread
    (`session.rs`, `spawn_blocking`). The run context is thread-local:
    `_state._local` in Python, `CURRENT_RUN` and `ATTACHED_RUN` in Rust.
  - Tasks of the session loop run on that same thread, so `st.*` works in
    them without change. This was checked: `st.write` from tasks under
    `asyncio.gather` already works.
  - Code on other threads (`to_thread`, executors) has no context. The loop
    gives concurrency of waiting, not of computation. On the GIL build, the
    scheduler already lets another session run while this one waits in the
    selector.
- **Placement belongs to the task.** The initial implementation serialized
  async fragments because `RunContext.cursors` and `dg_stack` were shared.
  Completed on 2026-09-17: task contexts now isolate container stacks,
  fragment identity and page identity while sharing the run's registries and
  cursor objects. Containers reserve their position before scheduling; the
  root cursor remains shared for direct writes. This meets FR-12 and FR-13
  without copying session state. See the technical design.
- **Stop by exception at yield points.** Blitnoï stops a run by raising
  `StopScript` at the next command (`yield_point`, `enqueue`). A coroutine
  suspended in `await` executes no command. To meet FR-9, the Rust side's
  `control.interrupt()` must also wake the loop: take the GIL on the
  session task and call `loop.call_soon_threadsafe(cancel_run)` through a
  callback that the run registers. The wakeup must be idempotent, and
  harmless once the run has ended.
- **Loops are cheap but not free.** One `asyncio` loop costs 3 file
  descriptors (an epoll instance and a self-pipe) and about 12 µs to create.
  This was measured on the bench machine. With 5,000 sessions that all use
  asyncio, that makes 15,000 descriptors, which the operator's `ulimit`
  must allow. Hence FR-1's lazy creation.
- **Current loop without eager creation.**
  - This concerns only `blitnoi.runner.currentEventLoop = true`. With the
    default, Blitnoï creates the session loop when it first needs to run
    something on it, and needs no policy.
  - FR-3 wants `asyncio.get_event_loop()` to find a loop in a session that
    has none yet.
  - Only three mechanisms exist: an event loop policy whose
    `get_event_loop` creates the session loop on demand, creating the loop
    at the first run of every session, or a heuristic.
  - Policies are deprecated in Python 3.14 and slated for removal in 3.16.
    Eager creation breaks principle 4 for sync apps. See §9, Q5.
- **Default executors.** Each asyncio loop creates its own thread pool on
  its first `run_in_executor` or `to_thread` call. One pool per session
  would multiply threads. The session loops should share one bounded
  executor that Blitnoï owns, and FR-4 must not shut it down with a session.
- **Sub-interpreters.** Dropped on 2026-09-17 (roadmap step 6), so the
  constraint they placed on this specification is gone. It was that a loop
  and its tasks cannot move between interpreters, so a session with a loop
  would have had to stay on one, and the backend would have had to pin
  sessions or refuse async ones. Nothing here waits on that backend now.
- **Free-threaded builds.** With no GIL, runs of several sessions execute in
  parallel, each with its own loop on its own thread. asyncio supports this
  on 3.15t. Nothing is shared between session loops except the executor
  and the caches, which are already thread-safe.

### 7.2 Options

- **A. Session loop driven on the script thread (recommended).**
  - `run_script` compiles with the top-level-await flag. For an async
    script, it runs the run coroutine with the session loop's
    `run_until_complete`, then applies FR-8.
  - Callbacks, fragments, pages and streams use the same loop.
  - This is the shape of Streamlit's own spec (PR #15807), which makes
    convergence (C-5) likely. The context stays thread-local, and the
    changes stay in the Python layer, apart from the interrupt wakeup.
- **B. One process-wide loop on a dedicated thread.**
  - Scripts would submit coroutines to it and block until they finish.
  - `st.*` would run away from the run's thread, so the whole run context
    would have to move to `contextvars`. Blocking code in any coroutine
    would stall every session. Loop-bound resources would be shared across
    sessions, which answers #16801 but breaks N3.
  - Rejected as the default. It could return as an explicit, separate
    "app loop" for resources only (§9, Q3).
- **C. A loop implemented on tokio.**
  - An `asyncio.AbstractEventLoop` whose I/O and timers are driven by the
    server's tokio reactor. One loop object per session, but no descriptor
    per loop.
  - This removes the fd cost and fits principle 3. But it must be
    compatible with what libraries expect of asyncio loops: transports,
    `sock_*`, subprocesses, `add_reader`. That is a large effort.
  - This is a later optimization of A. It does not change the functional
    behavior.
- **D. One loop per run, like `asyncio.run`.**
  - Trivial, but it fails N2: this is what users have today.
  - Rejected.

### 7.3 Suggested delivery order

1. **C-7**: the thread name. It is a small, independent fix to parity.
2. **Session loop and async scripts**: FR-1, FR-2, FR-4 to FR-8, FR-10,
   FR-16, FR-18 and FR-19. This already meets N1, N2, N3 and N8 for scripts
   that use top-level await.
3. **Prompt cancellation** (FR-9): the Rust wakeup.
4. **Async callables**: FR-11, FR-12 and FR-13 for callbacks, fragments,
   dialogs and pages, plus FR-15 and FR-17.
5. **Streams**: FR-12 for `st.write_stream` in async code.
6. **Async caching** (FR-14), in step with the next release as reference.
7. **The ambient part**, at the upgrade to the next release (C-5): FR-3's
   current loop for plain scripts, as parity with PR #16167's semantics, and
   the C-8 parity scenarios on the next release's results. Built earlier,
   behind `blitnoi.runner.currentEventLoop`, it would change at that upgrade.
8. **Plain-script streams on the session loop**, which fix #12076 within
   a session: the only part left behind `blitnoi.runner.currentEventLoop`
   (D10).

### 7.4 Frontend tier

Tier 0 (policy §5): the behavior lives entirely on the server.
- Elements, containers, fragments and dialogs use the protobufs that
  Streamlit already defines.
- There is no Blitnoï `.proto` field, no addition to `index.html`, and no
  patch to the bundle.
- The page that an async script renders is made of the messages that a
  sync script writing the same elements would send.

---

## 8. Acceptance criteria

The original ambient-loop expectations in AC-14 and AC-17 are
superseded by C-5 on the next release: plain scripts have a current loop,
`asyncio.run()` clears it, and pending plain-script tasks survive until
session teardown. `currentEventLoop` now opts streams into that loop.

- **AC-1. Parity.**
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before.
  - With `blitnoi.runner.nativeAsyncio = false`, every row of the §2.4 table
    gives Streamlit's result.
  - With the default configuration, every row of the §2.4 table that a
    valid Streamlit script can reach gives Streamlit's result, including
    `asyncio.run(f())` on an async fragment, and the "get or create" pattern.
    No new log line or warning appears (policy P-2).
- **AC-2. Own loops.** Each pattern of C-2 gives the same page on Blitnoï as
  on the baseline: `asyncio.run(main())` with `gather` and `st.write` in
  tasks, `new_event_loop` with `run_until_complete`, `nest_asyncio`, and a
  thread with `add_script_run_ctx`.
- **AC-3. Top-level await.**
  - A script with `x = await asyncio.sleep(0, result=3)` followed by
    `st.write(x)` shows `3`.
  - `await asyncio.sleep(0)` alone displays nothing (magic).
- **AC-4. Loop survives reruns.**
  - An `asyncio.Queue` from `st.cache_resource(scope="session")`, awaited in
    two runs of the same session, raises nothing. The same with the global
    scope still raises on Streamlit.
  - An `httpx.AsyncClient` against a local test server serves requests on
    ten consecutive reruns, with no "Event loop is closed".
- **AC-5. Isolation.**
  - Two sessions of the same async script get different session loops.
  - A `time.sleep(2)` inside one session's coroutine does not delay the
    other session's run.
- **AC-6. Prompt stop.**
  - A script at `await asyncio.sleep(30)`, given a rerun request, starts its
    next run within 0.5 s. With `time.sleep(30)`, it still waits for its
    next command (unchanged).
  - `st.stop()` in one of three gathered tasks ends the run, and the other
    two tasks are cancelled with no log noise.
- **AC-7. End of run.**
  - A task created with `asyncio.create_task` and not awaited is cancelled
    when the run ends. It never runs during the next run.
  - After the session ends, its loop is closed. No `ResourceWarning` is
    raised under `python -X dev`.
- **AC-8. Callbacks.** `st.button("b", on_click=async_increment)`, where
  `async_increment` awaits and then increments a key, shows `n=1` after one
  click. The baseline shows `n=0`.
- **AC-9. Async fragments.**
  - In an async script, three async fragments that each await 1 s finish in
    about 1 s in total.
  - Each renders in its own column, whatever the completion order.
  - In a plain script, the same fragments, called without `asyncio.run`,
    run at the end of the run (FR-8), each in its own column.
  - In a plain script, `st.write(asyncio.run(f()))` on an async fragment
    gives the same page as on the baseline.
- **AC-10. Pages.** `st.Page(async_home)` renders its content with
  `await pg.run()`. In a plain script, it renders with `pg.run()`.
- **AC-11. Streams.**
  - In an async script, `text = await st.write_stream(agen())` shows the
    stream and returns the full text.
  - With `blitnoi.runner.currentEventLoop = true`, in a plain script, two
    consecutive `st.write_stream` calls over a client kept in session state
    both work. On Streamlit, and with the default configuration, the second
    fails when the client keeps connections.
- **AC-12. Caching.** The script of #8308 (`@st.cache_data` and
  `@st.cache_resource` on `async def` with `asyncio.run`) works on every
  run. It gives the same results as on the next release.
- **AC-13. Errors.**
  - `@st.fragment(parallel=True)` on `async def` raises
    `fragment-async-parallel-unsupported`.
  - `asyncio.run(main())` in an async script shows Python's error with
    FR-7's note.
- **AC-14. Current loop.**
  - With the default configuration, `asyncio.get_event_loop()` in a plain
    script raises Streamlit's `RuntimeError`, also in a session whose async
    callback has created the session loop.
  - With `blitnoi.runner.currentEventLoop = true`:
    - in a plain script, `asyncio.get_event_loop()` returns the session
      loop, also right after an `asyncio.run()` call;
    - after the script closes it, the next run gets a new, open session
      loop.
  - A session whose script never uses asyncio holds no loop: its process fd
    count is the same as today.
- **AC-15. AppTest.** `AppTest.from_function(async_app)` runs, and the tests
  of AC-3 to AC-13 pass under `AppTest` as well as through the server.
- **AC-16. Free-threaded.** AC-3 to AC-9 pass on CPython 3.15t with 20
  concurrent sessions.
- **AC-17. Ambient differences** (policy P-3, D-3).
  - `tests/test_streamlit_parity.py` has one scenario for each row of C-8.
  - Each scenario gives Streamlit's result with the default configuration,
    and the result stated in C-8 with `blitnoi.runner.currentEventLoop = true`.
- **AC-18. Options.**
  - `st.get_option("blitnoi.runner.nativeAsyncio")` is `True` by default.
  - `st.get_option("blitnoi.runner.currentEventLoop")` is `False` by default.
  - Both options are set by the `STREAMLIT_BLITNOI_RUNNER_*` environment
    variables and the `--blitnoi.runner.*` flags of FR-18.
  - `st.set_option` on either raises `config-option-not-scriptable`.

---

## 9. Open questions

- **Q1. Is FR-3 within the project rule?** Resolved by the extensions
  policy (§2, P-3): the current loop for plain scripts is ambient, and C-8
  shows differences that can change a valid script's outcome (D2, D3, D4,
  D10). So FR-3 is off by default, behind `blitnoi.runner.currentEventLoop`.
  What only code that is invalid on Streamlit can reach (top-level `await`,
  async callbacks, fragments, dialogs and pages that Streamlit would leave
  unawaited) stays on by default, behind `blitnoi.runner.nativeAsyncio`. The
  original discussion follows.
  - Installing a current loop changes the outcome of `get_event_loop()`
    from an error to a loop in plain scripts. Awaiting async callbacks,
    fragments and pages makes code run that the baseline silently skips.
  - In every case, the baseline either fails or never runs the code, and
    Streamlit is heading the same way (PR #15807, PR #16168).
  - Recommendation: accept these changes by default, with
    `runner.nativeAsyncio = false` as the strict mode, and state this
    reading of the rule in the README.
- **Q2. Adopt the next release's async cache before Blitnoï moves to it?**
  - The behavior is merged, and documented in the PR's product-decisions
    document. But Blitnoï's reference sources are the baseline's.
  - Recommendation: implement it now against the Streamlit nightly as the
    reference, copy its messages and `error_id`s verbatim, and add it to
    the parity suite when the baseline moves to the next release.
  - PR #16860 (merged 2026-09-09), which refuses async lifecycle
    callbacks of `st.cache_resource`, belongs to the same port.
- **Q3. Loop-bound resources in the global cache** (#16801).
  - With one loop per session, a client in the global `st.cache_resource`
    is bound to the session that created it.
  - Options: document `scope="session"` (FR-14), or add an opt-in
    process-wide "resource loop" on its own thread, with a helper to submit
    to it (option B, restricted to resources).
  - Recommendation: document it now, and revisit if Streamlit decides on
    #16801.
- **Q4. Tasks that outlive a run.**
  - Some users want long-running consumers, such as websockets or queues,
    that keep going between interactions.
  - Recommendation: out of scope. FR-8 cancels them. Fragments with
    `run_every`, or a thread the app manages, cover the polling cases. A
    separate specification can define session-lifetime tasks, with
    explicit cancellation and no `st.*` access, if the demand is confirmed.
- **Q5. How FR-3 installs the current loop lazily.**
  - Since FR-3 became opt-in (Q1), this question concerns only
    `blitnoi.runner.currentEventLoop = true`. PR #15807, as drafted, uses
    eager creation and `asyncio.set_event_loop()` at each run, with no
    policy.
  - Options: an event loop policy (works on 3.13 to 3.15; deprecated), eager
    creation at the first run of every session (3 fds per session),
    creation only when `asyncio` is already imported at run start (a
    heuristic), or deferring FR-3.
  - Recommendation: use the policy on 3.13 to 3.15, fall back to the
    import heuristic on 3.16, and follow Streamlit's #15807 if it settles
    this first.
  - Settled by the next release (PR #16167, 2026-09-14): eager creation
    when the session starts, and `asyncio.set_event_loop()` at each run
    boundary, with no policy. Blitnoï follows it at its upgrade
    (C-5).
- **Q6. uvloop or a custom loop factory.** Streamlit's server uses uvloop
  when it is installed. Recommendation: defer. If there is demand, add
  `blitnoi.runner.eventLoopFactory` (policy K-1), and consider option C as
  the long-term answer.
- **Q7. `st.*` from `asyncio.to_thread` and executor workers.** Workers would
  need the run context through `contextvars`, which the next release already
  uses for cache message capture. Recommendation: not in this
  specification. It matches Streamlit, and it can come with option B's
  groundwork.
- **Q8. Naming and namespace.** Resolved by the extensions policy (§4, K-1
  and K-2, and §6, D-2): the option becomes `blitnoi.runner.nativeAsyncio`,
  and the ambient part gets `blitnoi.runner.currentEventLoop` (FR-18). Both
  are outside Streamlit's sections. No API name is added (A-1, A-2). The
  README's "optional and namespaced" wording is reworded by the policy
  (D-2). The original discussion follows.
  - `runner.nativeAsyncio` lives in Streamlit's `runner` section and could
    collide with a future Streamlit option.
  - The README says extensions are "optional and namespaced".
  - Recommendation: keep the name and track Streamlit's options at each
    upgrade (C-5). Update the README's wording to allow extensions to
    behavior that are opt-out and satisfy C-1, as also proposed in the
    alt-text specification.
- **Q9. `parallel=True` on async fragments.** Streamlit's spec (PR #15807)
  mentions loops per worker thread for parallel fragments.
  Recommendation: raise the FR-17 error for now. It is safe to relax later,
  to "run on the worker with a loop of its own", if Streamlit does so.

---

## Appendix A. Evidence

- Issue #8488, opening post (thorin-schiffer, 2024-04-12), and comments by
  vikyw89 (2024-05-02), mescanne (2024-05-31), dhdaines (three comments,
  2025-03-14, with a gist of a loop per session on a separate thread),
  jokester (two comments, 2025-05-01), janantos (2025-08-09) and
  sfc-gh-lwilby-1 (2026-05-11, parallel fragments, prototype PR #14443).
- Issue #744 (jroakes, 2019-11-25): pyppeteer and `nest_asyncio`, "There is
  no current event loop in thread 'ScriptRunner.scriptThread'".
- Issue #8308 (whitphx, 2024-03-15):
  - coroutines cannot be pickled, and awaited coroutines cannot be reused;
  - kajarenc's workarounds (2025-03-14);
  - closed 2026-09-07 by sfc-gh-lwilby-1: "this will be included in the [next]
    release".
- PR #16168, "Async-aware st.cache_data and st.cache_resource": merged
  2026-09-07. It lists the limits filed as #16800 to #16803.
- PR #16167, "Support asyncio.get_event_loop() in scripts": merged
  2026-09-02. Its known limits: no running loop, no current loop after
  `asyncio.run()` until the next run, and superseded runners that can
  drive the shared loop at once. PR #16804, "Document script-thread event
  loop ownership": merged 2026-09-04. PR #16860, "Reject async
  cache_resource lifecycle callbacks": merged 2026-09-09.
- `streamlit-nightly` of 2026-09-13:
  - `runtime/app_session.py`: `_script_event_loop`, created in
    `__init__`; `_close_script_event_loop`; the replacement of a closed
    loop, and its warning, in `_create_scriptrunner`;
  - `runtime/scriptrunner/script_runner.py`: `_install_event_loop` at
    each run boundary, and the loop detached at shutdown;
  - `type_util.py`: `async_generator_to_sync`, a new loop for each
    stream.
- PR #15807, "[spec] Persistent asyncio event loop on the script thread": open
  since 2026-07-03, with no activity since (checked 2026-09-14). It covers
  one non-running loop per session, reuse across
  reruns, reinstallation after `asyncio.run()`, and loops per worker for
  parallel fragments.
- Issue #12076: "Event loop is closed" with `st.write_stream`, LangGraph
  `astream` and `st.cache_resource`.
- The baseline's sources (`.venv/lib/python3.13/site-packages/streamlit`):
  - `runtime/scriptrunner/script_cache.py`: `compile(..., flags=0,
    dont_inherit=1)`;
  - `runtime/scriptrunner/script_runner.py`: `ScriptRunner.scriptThread`,
    and `_maybe_handle_execution_control_request` as the only interruption
    point;
  - `runtime/scriptrunner_utils/script_run_context.py`: the context is a
    thread attribute;
  - `runtime/scriptrunner_utils/exceptions.py`: `StopException` and
    `RerunException` derive from `BaseException`;
  - `runtime/state/session_state.py`: `callback(*args, **kwargs)`, never
    awaited;
  - `type_util.async_generator_to_sync`: a new loop per stream;
  - `runtime/caching/cache_resource_api.py`: `scope: CacheScope = "global"`.
- Blitnoï (commit 425c0e2):
  - `python/blitnoi/_runner.py`: `exec(code, module.__dict__)`;
  - `python/blitnoi/_magic.py`: `compile(..., dont_inherit=True)`, and
    `Await` never displayed;
  - `python/blitnoi/_commands.py`: `_async_generator_to_sync`;
  - `python/blitnoi/_state.py`: the thread-local `current()`, and
    `RerunScript(BaseException)`;
  - `crates/blitnoi-py/src/runner.rs`: `StopScript`, `yield_point`, and the
    thread-local `CURRENT_RUN`;
  - `crates/blitnoi-server/src/session.rs`: `spawn_blocking`, and
    `control.interrupt()` on a newer request.
- Experiments in this session: the §2.4 constructs under both `AppTest`s;
  `PyCF_ALLOW_TOP_LEVEL_AWAIT` leaves plain scripts' bytecode unchanged;
  `asyncio.run()` clears a previously set current loop; a loop costs
  3 fds and about 12 µs (CPython 3.13.5).
- Experiments for C-8 (2026-09-12, the baseline and Blitnoï `AppTest`):
  - `asyncio.run(f())` on an async fragment, and on a `def` fragment that
    returns a coroutine, renders and returns the value on both;
  - the "get or create" pattern with `loop.close()` works on every run;
  - a current loop that was closed makes the next run fail with "Event loop
    is closed";
  - a stray task: when its loop is closed and collected, only `finally`
    runs; when it is cancelled at the end of the run, `except
    CancelledError` and `finally` both run;
  - `httpx.AsyncClient()` constructs without a loop, and anyio reports no
    running loop when a loop is current but idle;
  - PR #15807's draft sets the loop current at each run with
    `set_event_loop`, and proposes no option and no policy.

## Appendix B. Glossary

- **Session loop:** the asyncio event loop that Blitnoï keeps for one browser
  session, across its runs (FR-1).
- **Async script:** a script with `await`, `async for` or `async with` at
  module level (FR-5).
- **Run coroutine:** the coroutine an async script compiles to, which Blitnoï
  runs on the session loop.
- **Tracked awaitable:** a Task that Blitnoï returns for an async fragment,
  dialog, page or stream called in a running loop, or the coroutine of an
  async fragment called in a plain script and never started by it. Blitnoï
  completes it before the run ends (FR-8).
- **Loop-bound object:** an object, such as a connection pool, queue or
  lock, that works only on the event loop where it was created or first
  used.
