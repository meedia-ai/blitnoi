# Functional specification: background tasks that outlive a rerun

| | |
|---|---|
| Source request | [streamlit/streamlit#6687](https://github.com/streamlit/streamlit/issues/6687), "Non-script blocking functions for long-running tasks (background execution)" |
| Related requests | [#8490](https://github.com/streamlit/streamlit/issues/8490) (multi-threading support, 109 👍, closed in favor of #6687 and others), [#7851](https://github.com/streamlit/streamlit/issues/7851) (be friendly to multi-threading), [#1326](https://github.com/streamlit/streamlit/issues/1326) (the "missing ScriptRunContext" error), [#4788](https://github.com/streamlit/streamlit/issues/4788) (multiprocessing), [#2838](https://github.com/streamlit/streamlit/issues/2838) (rerun from another thread), [#6756](https://github.com/streamlit/streamlit/issues/6756) (`st.protect` while a process runs), [#9405](https://github.com/streamlit/streamlit/issues/9405) (a dialog that does not close before blocking work), Streamlit PR [#14277](https://github.com/streamlit/streamlit/pull/14277) (parallel fragments), the [Solara `Task` API](https://solara.dev/documentation/components/lab/task) |
| Status | **Delivered on 2026-09-17** ([Background tasks](../background-tasks.md), [Extensions](../extensions/background-tasks.md)): the four steps of §7.3, with the metrics and the two examples of §6, which the suite runs since [blocking finalizers](blocking_finalizers.md) was fixed. C-6 supersedes FR-1's event loop for coroutine functions, and C-7 the bare decorator of FR-2 |
| Date | 2026-09-17 |
| Baseline | Streamlit 1.68.0 |
| Written against | Streamlit 1.64.0, and Blitnoï at `3ad3b3c` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | [10067](speci_issue_10067.md) (`bn.ext.request_rerun`, rerun coalescing, the rerun rate limit), delivered. [8488](speci_issue_8488.md), whose session event loop landed on 2026-09-17, for `async` task functions — not a hard dependency: FR-1 says what one does without it |

---

## 1. Summary

A Streamlit script runs from top to bottom and then stops. Work that takes a
minute has two homes: inside the run, where it blocks the page, or in a
thread the app starts itself, where it has no `ScriptRunContext`, cannot
write to `st.session_state`, and cannot ask for a rerun when it finishes.
#8490 collected 109 👍 on exactly that, and was closed in July 2026 by
pointing at #6687 for the part no other feature covers: work that outlives a
rerun and updates the app when it lands.

Solara solved it years ago with `@task`: a decorated function returns an
object with `.pending`, `.finished`, `.error`, `.cancelled`, `.value`,
`.progress`, `.latest` and `.cancel()`, and the page re-renders by itself
when any of those change. Streamlit has since published a design for the
same idea, `st.background_task`, with `.running`, `.done` and `.result`.

Blitnoï adds, as an extension, **`bn.ext.background_task`**, under
Streamlit's proposed name and shape (A-4), with what Solara's users found
they needed on top:

```python
import blitnoi as bn

task = bn.ext.background_task(slow_query, args=(params,), key="query")

if task.running:
    bn.progress(task.progress or 0.0, text="Querying…")
    if bn.button("Cancel"):
        task.cancel()
elif task.done:
    bn.dataframe(task.result)
elif task.failed:
    bn.error(str(task.exception))
```

- `key` identifies the task across reruns: the same key is the same task,
  not a new one.
- When the task finishes, fails, is cancelled, or reports progress, the
  session reruns by itself, through 10067's machinery. No polling, no
  `run_every`.
- `task.cancel()` asks the function to stop, cooperatively, and
  `task.latest` keeps the previous result on screen while a new one is
  computed.
- Tasks belong to their session and die with it.

A script that never calls it behaves exactly as on Streamlit.

---

## 2. Understanding the need

### 2.1 Demand signals

Counted on 2026-09-17.

- **#6687**, opened 2023-05-15 by mkleinbort-ic, 19 👍, labels
  `area:performance` and `area:threading/processing`: "it would be good to
  render the page and then 'fill-in' the missing parts when the function
  finishes running", with `@st.run_in_background` as the MVP. jrieke,
  2023-05-30: "background tasks is something we talked about in the past".
  CHerSun, 2023-06-02: "If there'd be a way to report progress (not just
  spinner) for such task too — would be awesome."
- **sfc-gh-lwilby, 2026-03-25, in #6687**, published a design:

  > `task = st.background_task(slow_query, args=(params,), key="my_query")`
  > … `if task.running:` … `elif task.done: st.dataframe(task.result)`

  with "The `key` deduplicates across reruns (same key = same task, not a
  new one)", "When the task finishes, the runtime automatically triggers a
  rerun so you can render the result — no polling needed", and "Tasks get
  cleaned up when the session ends". Its open questions are the API shape
  (decorator or call), the use cases, and "How important is cancellation
  when inputs change?"
- **#8490**, 109 👍, closed 2026-07-24 by sfc-gh-lwilby-1, who split it:
  parallel loading goes to `st.fragment(parallel=True)`, external events to
  `st.App` routes (#439, shipped in 1.53 and default in 1.57), CPU-bound
  work to #4788 and #7851, and "Long-running or non-blocking background
  work — e.g. kicking off a slow computation or database/API call, updating
  the app when it finishes, or cancelling in-flight work" to **#6687**. The
  same comment states that calling `st.*` from an app's own threads
  "remains unsupported and is not thread-safe".
- **#7851** (38 👍), **#1326** (36 👍) and **#4788** (28 👍) are the same
  wound seen from three sides: threads without a context, an unhelpful
  error, and processes.
- **#2838** (30 👍) asked for the missing half — a rerun requested from
  outside a script — and is delivered in Blitnoï as `bn.ext.request_rerun`
  (10067 FR-8).
- **Solara** documents `Task` as "Lets you run code in the background, with
  the UI available to the user", with the states `not_called`, `pending`,
  `finished`, `error` and `cancelled`, a `.progress` attribute that the UI
  displays reactively, `.latest` for "displaying outdated data while new
  computations run", `is_current()` so a superseded run can stop early, and
  threads by default even for `async` functions
  (`prefer_threaded=True`) "ensuring UI responsiveness even when coroutines
  call blocking code".

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **App developer** running a slow query or a model | The page renders now and fills in later; the user can keep working. |
| **Its user** | A progress bar rather than a frozen page, and a Cancel button that works. |
| **App developer** whose inputs change often | A new run supersedes the old one, which stops, and the previous result stays on screen meanwhile. |
| **Operator** | A bounded number of background threads, ended with their sessions, visible in the metrics. |
| **App developer** on free-threaded Python | Several tasks really run at once, on several cores. |

### 2.3 Needs derived from the discussion

- **N1. Work that outlives a rerun**, identified across reruns (#6687).
- **N2. A rerun when it lands**, not polling (#2838, lwilby's design).
- **N3. Progress**, not only a spinner (CHerSun).
- **N4. Cancellation**, including when the inputs change (lwilby's open
  question, Solara's `is_current()`).
- **N5. Errors** surfaced as values, not as a thread that died quietly.
- **N6. The previous result** while the next is computed (Solara's
  `.latest`).
- **N7. Safety**: the rule that `st.*` belongs to the script thread is not
  weakened (#8490's closing note).
- **N8. Bounds**: a task cannot outlive its session, and their number is
  capped.
- **N9. Nothing changes** for apps that do not use it.

### 2.4 What Streamlit 1.64 and Blitnoï do today

**Streamlit 1.64.0**:

- `st.fragment(parallel=True)` runs independent sections of one run at the
  same time. It ends with the run: it is concurrency *inside* a rerun, not
  work that outlives one.
- `st.cache_data` and `st.cache_resource` help only when the inputs repeat,
  which #6687 says is exactly when they do not.
- A thread the app starts has no `ScriptRunContext`: `st.session_state`
  raises or is empty, `st.*` writes nowhere useful, and nothing can request
  a rerun. `add_script_run_ctx` is the workaround every thread in those
  issues uses, and the maintainers call it unsupported.
- `st.status` and `st.spinner` describe blocking work; they do not survive
  a rerun.

**Blitnoï today**:

- 10067 delivered `bn.ext.request_rerun()`, callable from any thread, route
  or lifespan, with coalescing and `blitnoi.serverstate.minRerunInterval`
  (`crates/blitnoi-server/src/session.rs`). That is N2, already built.
- `crates/blitnoi-server/src/threads.rs` and the free-threaded backend run
  several scripts at once (roadmap §6), so a background thread is not a
  thief of the interpreter lock on `python3.15t`.
- 8488's session event loop, delivered on 2026-09-17, gives an `async` task
  function somewhere to run; a script may now `await` at top level
  ([Extensions](../extensions/native-asyncio.md)).
- Parallel fragments are implemented (roadmap §4).

The missing piece is an object with a lifetime — the task itself — and the
rule that binds it to a session.

---

## 3. Goals and non-goals

### Goals

- **G1.** `bn.ext.background_task`, under Streamlit's proposed name and
  members (A-4), for work that outlives a rerun (N1).
- **G2.** A rerun of the owning session when a task changes state or reports
  progress (N2, N3).
- **G3.** Cooperative cancellation, by hand and on superseded inputs (N4).
- **G4.** Errors and the previous result as ordinary values (N5, N6).
- **G5.** Tasks bounded by their session and by configuration (N8).
- **G6.** Every valid Streamlit 1.64 script behaves exactly as on Streamlit
  (P-1, P-2).

### Non-goals

- **Making `st.*` thread-safe.** A task function draws nothing; it returns
  data (FR-9). This keeps Streamlit's rule, which its maintainers restated
  when closing #8490.
- **Processes.** `multiprocessing` and `ProcessPoolExecutor` are #4788 and
  #7851; a task may start one itself, and Blitnoï neither helps nor hinders.
- **Tasks that outlive their session** (a job queue, a scheduler). A task
  dies with its session (FR-8); durable work belongs in Celery, in a queue,
  or in an `st.App` route.
- **Tasks shared by sessions.** Two sessions with the same key get two
  tasks. Sharing a result is `st.cache_data`; sharing a value is
  [10067](speci_issue_10067.md).
- **Replacing parallel fragments.** They solve a different problem, and the
  documentation says which to use when (D-2).

---

## 4. Functional requirements

### 4.1 Starting a task

**FR-1. `bn.ext.background_task(fn, *, args=(), kwargs=None, key=None,
supersede=False, timeout=None)`** returns a `BackgroundTask`.

- **`key`** identifies the task within its session. Called again with the
  same key, in the same session:
  - while the task runs, or after it finished, the same object is returned
    and `fn` is **not** called again;
  - the arguments are not compared: a new call with different arguments and
    the same key changes nothing, unless `supersede` is set.
- **`key=None`** derives the key from the call site (file, line, and the
  index of the call in the run), so that a task in a loop needs no naming
  and a task in a fragment is stable across that fragment's reruns.
- **`supersede=True`** starts a new run when the arguments differ from those
  of the current one: the running task is cancelled (FR-5), its result stays
  available as `.latest` (FR-4), and the new run begins. The arguments are
  compared by the hash `st.cache_data` computes of them, so that a dataframe
  equal to the one before is the same argument; one that cannot be hashed
  raises `task-args-unhashable`, rather than restarting the task at every
  run. A task that has already landed is replaced, not cancelled.
- **`timeout`**, in seconds, cancels the task when it is exceeded.
- `fn` may be a plain function or a coroutine function. A coroutine function
  runs in the thread the task gets, on a loop of its own, whether or not
  8488's session loop is turned on (**C-6**); the documentation says so
  (D-3).

**FR-2. The decorator form**, written with parentheses (**C-7**):

```python
@bn.ext.background_task()
def slow_query(params): ...


@bn.ext.background_task(supersede=True)
def search(text): ...


task = slow_query(params)  # same semantics as FR-1, key from the call site
```

The decorator takes the same keyword arguments as FR-1, except `args` and
`kwargs`. #6687's original proposal was a decorator and lwilby's design a
call; both are offered because they read better in different places (§9,
Q1).

### 4.2 Reading a task

**FR-3. State.** A `BackgroundTask` has one `status`, and the booleans that
lwilby's design names:

| Member | Type | Meaning |
|---|---|---|
| `status` | `str` | `"running"`, `"done"`, `"failed"`, `"cancelled"`. |
| `running` | `bool` | The function has not returned. |
| `done` | `bool` | It returned; `result` holds its value. |
| `failed` | `bool` | It raised; `exception` holds it. |
| `cancelled` | `bool` | It was cancelled and has stopped. |
| `result` | `Any` | The value. Reading it while `running` raises `task-not-done`; `result_or(default)` does not. |
| `exception` | `BaseException \| None` | What it raised, with its traceback. |
| `progress` | `float \| None` | What the function last reported, in `[0, 1]`. |
| `progress_text` | `str \| None` | The text of that report, which FR-6's `text` carries; added when step 2 was built, and listed here so that the page has a name for it (§9, Q2). |
| `timed_out` | `bool` | Whether the cancellation was the `timeout` running out rather than the app's doing; added when step 3 was built, since a page cannot otherwise tell the two apart (§9, Q2). |
| `latest` | `Any` | The most recent successful result of this key, including from a superseded run (N6). |
| `elapsed` | `float` | Seconds since it started, frozen when it ends. |

A task is never in the `not_called` state Solara has: calling
`background_task` starts it.

**FR-4. `latest`.** Every successful result is kept as `latest` until the
next one replaces it, across supersessions and across reruns, so a page can
show old data while new data is computed:

```python
data = task.result if task.done else task.latest
if data is not None:
    bn.line_chart(data, alt="…")
```

### 4.3 Cancelling

**FR-5. `task.cancel()`** asks the task to stop, and returns at once.

- The task's `status` is `cancelled` from the request, not from the moment
  its function stops: a page that showed a Cancel button must not go on
  saying "running" because a thread has not noticed yet. Settled when step 2
  was built; FR-3's `cancelled` reads "it was cancelled", and whether its
  function has stopped is the log's business, below.
- A task that has not started is cancelled without running.
- A running task is **asked**, not killed: Python cannot interrupt a thread.
  The function learns of it in one of two ways:
  - `bn.ext.task_cancelled()` returns `True` inside a task whose
    cancellation was requested;
  - an `async` function receives `asyncio.CancelledError` at its next
    `await`.
- A function that never checks runs to the end. Its result is dropped, its
  status is `cancelled`, and one warning names the task's key and how long
  it ran past the request. "Never checks" is read literally: the warning is
  for a function that did not call `bn.ext.task_cancelled()` after the
  request, so a function that stopped when it was told to is not warned
  about, however long its last step took. The documentation is explicit
  about this (D-4).
- `blitnoi.tasks.cancelGrace` bounds how long a cancelled task may keep a
  slot before it is only detached from its session.

**FR-6. Reporting progress.** Inside a task:

```python
def slow_query(params):
    for i, chunk in enumerate(chunks):
        if bn.ext.task_cancelled():
            return None
        bn.ext.task_progress((i + 1) / len(chunks))
        ...
```

- `bn.ext.task_progress(value, text=None)` sets `.progress` and, when the
  value changed, reruns the owning session, at most once per
  `blitnoi.tasks.minRerunInterval` (FR-7).
- Called outside a task, it raises `task-no-context`.

### 4.4 Reruns

**FR-7.** The owning session reruns when a task's status becomes `done`,
`failed` or `cancelled`, and when its progress changes.

- The rerun keeps widget values and calls no widget callbacks, exactly as
  10067 FR-5's reruns do.
- When the task was started inside a fragment, only that fragment reruns;
  when it was started in the page's run, the page reruns.
- Reruns coalesce: a burst of progress reports gives one rerun per
  `blitnoi.tasks.minRerunInterval`, with the latest values.
- A session that also follows shared state (10067) is subject to two rate
  limits on one rerun queue. They are not added: the session's reruns are
  limited by the **larger** of the two intervals in force, and a rerun owed
  to both sources is delivered once. Setting only one option therefore never
  makes the other source slower than it was.
- A disconnected session reruns when its browser comes back, once. With
  [6602](speci_issue_6602.md), a parked session's tasks keep running and an
  evicted session's tasks are cancelled (FR-8).

### 4.5 Lifetime and bounds

**FR-8.**

- A task belongs to the session that started it, and is cancelled when that
  session ends.
- Tasks of one session are capped by `blitnoi.tasks.maxPerSession`, and the
  server by `blitnoi.tasks.maxTotal`. Over the cap,
  `background_task` raises `task-limit` rather than queueing, so that the
  app decides.
- A task holds a reference to its session's state only through what it
  returns: it may neither read nor write `st.session_state` (FR-9).
- `bn.ext.background_tasks()` returns this session's tasks, by key, for an
  app that wants to cancel them all.

### 4.6 What a task may and may not do

**FR-9.** Inside a task function:

| Allowed | Refused |
|---|---|
| Any Python: queries, HTTP, NumPy, models, subprocesses | `st.*` display commands, which raise `task-no-script-context` |
| `bn.ext.task_progress`, `bn.ext.task_cancelled` | `st.session_state`, which raises the same |
| `st.cache_data` and `st.cache_resource` | Widgets, forms, fragments, `st.rerun`, `st.stop` |
| `bn.ext.server_state` and `bn.ext.request_rerun` (10067) | `st.query_params`, `st.context` |
| `st.secrets`, `st.connection` | |

The refusal is an exception with a message that names the task and points at
returning a value instead. This is FR-9's whole purpose: it makes #8490's
closing rule enforceable rather than advisory, so a library that spawns
threads inside a task cannot silently write to the wrong page.

### 4.7 Configuration

**FR-10.** In a `[blitnoi.tasks]` table (K-1), set like Streamlit's options
(K-3), not scriptable (K-4).

| Option | Environment variable | Type | Default | Meaning |
|---|---|---|---|---|
| `blitnoi.tasks.maxPerSession` | `STREAMLIT_BLITNOI_TASKS_MAX_PER_SESSION` | `int` | `8` | Tasks one session may hold (FR-8). |
| `blitnoi.tasks.maxTotal` | `STREAMLIT_BLITNOI_TASKS_MAX_TOTAL` | `int` | `0` | Tasks the server may hold; `0` means the number of cores times 16. |
| `blitnoi.tasks.minRerunInterval` | `STREAMLIT_BLITNOI_TASKS_MIN_RERUN_INTERVAL` | `float`, seconds | `0.1` | The shortest time between two reruns a session gets from its tasks (FR-7). |
| `blitnoi.tasks.defaultTimeout` | `STREAMLIT_BLITNOI_TASKS_DEFAULT_TIMEOUT` | `float`, seconds | `0.0` | `timeout` when the call gives none; `0` means none. |
| `blitnoi.tasks.cancelGrace` | `STREAMLIT_BLITNOI_TASKS_CANCEL_GRACE` | `float`, seconds | `30.0` | How long a cancelled task keeps its slot (FR-5). |

### 4.8 Validation and errors

**FR-11.** Invalid use raises `StreamlitAPIException` with a stable
`error_id` (A-9).

| Condition | Message | `error_id` |
|---|---|---|
| `.result` while running | ``The background task "<key>" is still running. Check task.done first, or use task.result_or(default).`` | `task-not-done` |
| Over the cap | ``This session already holds <n> background tasks (blitnoi.tasks.maxPerSession). Cancel one before starting another.`` | `task-limit` |
| `st.*` inside a task | ``Streamlit commands cannot be called from a background task. Return a value and render it from the script.`` | `task-no-script-context` |
| `task_progress` outside a task | ``bn.ext.task_progress() can only be called from a background task.`` | `task-no-context` |
| A progress outside `[0, 1]` | ``Progress must be between 0.0 and 1.0, not <value>.`` | `task-progress-range` |
| `background_task` outside a script run | ``bn.ext.background_task() must be called from the app script, a fragment or a callback.`` | `task-outside-run` |
| A duplicate explicit key with a different function | ``The key "<key>" is already used by another background task in this session.`` | `task-key-conflict` |
| An argument that cannot be hashed, with `supersede=True` | ``…one of them cannot be hashed: <why>. Pass something hashable, or leave supersede out and give the task a key of your own.`` | `task-args-unhashable` |

### 4.9 Interaction with existing behavior

**FR-12.**

- **Parallel fragments.** Unchanged. A fragment with `parallel=True` may
  start tasks; its own concurrency still ends with the run.
- **Shared state (10067).** A task may write `bn.ext.server_state`, which
  reruns every session that follows the key, and may call
  `bn.ext.request_rerun`.
- **Caching.** `st.cache_data` inside a task behaves as in a script; a cache
  miss computed by a task fills the cache for everyone.
- **Free-threaded Python.** Tasks of several sessions run at once on several
  cores. With the interpreter lock, a CPU-bound task slows the scripts; the
  documentation says to use a subprocess there (D-3).
- **`AppTest`.** `AppTest.run()` returns without waiting for tasks;
  `AppTest.wait_for_tasks(timeout=...)` waits and then runs again, so a test
  can assert on a result. Tasks are cancelled when the test's session ends.
- **Metrics.** `/_stcore/metrics` gains running, finished, failed and
  cancelled task counts and their durations, only once tasks are used.
- **Durable sessions (6602).** A parked session keeps its tasks running; an
  evicted session's tasks are cancelled before eviction, and `latest` is not
  persisted (§9, Q4).

---

## 5. Compatibility requirements

- **C-1. Inert until used** (P-2). No thread is started, no metric is
  registered and no protobuf changes until a script calls
  `bn.ext.background_task`.
- **C-2. Not ambient** (P-3). Nothing about existing threads changes: an app
  that starts its own threads gets today's behavior and today's errors.
- **C-3. Portability** (A-7). On Streamlit, `bn.ext` raises
  `AttributeError`. The documentation gives the `hasattr` pattern and the
  thread-plus-`st.session_state` fallback for scripts that must run on both.
- **C-4. Frontend: Tier 0.** A task's rerun is an ordinary rerun and its
  progress is drawn with `st.progress`. Nothing is added to the page.
- **C-5. Convergence** (A-5). The names come from Streamlit's own design
  (A-4). If `st.background_task` ships, Blitnoï adopts it and keeps
  `bn.ext.background_task` as an alias for at least one minor release; the
  members Streamlit does not have (`progress`, `latest`, `cancel`,
  `supersede`) stay under `bn.ext` until Streamlit names them (§9, Q2).
- **C-7. The decorator is written with parentheses.** FR-2 first showed
  `@bn.ext.background_task`, bare. The same name cannot both start a task,
  which FR-1 makes `background_task(fn)` do, and decorate a function, which
  would start a task where the function is defined. So the decorator is
  `@bn.ext.background_task()`, with its keyword arguments or without, and
  the bare form does not exist. Chosen on 2026-09-17, when step 3 was built,
  over a second name under `bn.ext`, which would be one more name to
  reconcile with Streamlit's design later (A-5).
- **C-6. A task's loop is its own.** 8488's session loop belongs to the
  script: it advances while a run does, and a run cancels what it did not
  await before it ends ([async apps](../async-apps.md)). A task that outlives
  its run cannot live there — it would stop between two runs and be cancelled
  by the next — so a coroutine task runs on a loop of its own in its thread,
  as Solara's `prefer_threaded=True` does. A client bound to the session loop
  therefore cannot be used by a task; a task that needs one builds it, or
  caches it for itself. Recorded on 2026-09-17, when step 1 was built.

---

## 6. Documentation requirements

- **D-1.** A "Background tasks" section of `docs/extensions.md`: starting,
  reading, cancelling, progress, and the four states.
- **D-2.** When to use what: `st.cache_data` for repeated inputs,
  `st.fragment(parallel=True)` for independent sections of one run,
  background tasks for work that outlives a run, an `st.App` route for work
  that outlives a session.
- **D-3.** Threads, `async` and the interpreter lock: what `prefer_threaded`
  means in practice, why a coroutine that blocks still blocks, and when to
  use a subprocess.
- **D-4.** Cancellation is cooperative. A function that never calls
  `bn.ext.task_cancelled()` cannot be stopped; the documentation shows the
  loop pattern and the `async` pattern.
- **D-5.** Moving from a hand-rolled thread: what `add_script_run_ctx` was
  standing in for, and why a task returns data instead of drawing.

---

## 7. Delivery (non-normative)

### 7.1 Python

- A `BackgroundTask` object and a per-session registry keyed by `key`, held
  beside the session's state, not in `st.session_state`.
- A daemon thread per task, bounded by `maxPerSession` and `maxTotal`, with
  the task's context in a `contextvar` that `task_progress` and
  `task_cancelled` read, and that the display commands check to raise
  `task-no-script-context`.
- Coroutine functions run with `asyncio.run` in the task's thread (C-6).

### 7.2 Server side

- State changes and progress go through 10067's rerun path with a target
  session and, when the task was started in a fragment, its fragment id.
- `minRerunInterval` reuses the rate limiting already built for shared
  state.

### 7.3 Suggested delivery order

1. **Tasks, states and reruns** (FR-1, FR-3, FR-7, FR-9): the smallest thing
   that renders a result when it lands. Done.
2. **Progress and cancellation** (FR-5, FR-6), with the caps of FR-8. Done.
3. **`supersede`, `latest`, `timeout`** (FR-1, FR-4), the decorator (FR-2),
   and `AppTest.wait_for_tasks`. Done.
4. **Metrics and documentation** (FR-12, §6). Done, examples included; running them uncovered [blocking finalizers](blocking_finalizers.md), fixed the same day.

Each task runs on a thread of its own, which the caps of FR-8 bound, rather
than on a pool: a pool's threads are not daemons, and a function that will
not stop then holds the server open at shutdown. Found by the metrics test
of step 4, which timed out waiting for a server to end.

---

## 8. Acceptance criteria

- **AC-1. Inert.** Without a task, the parity tests and
  `compat/run_e2e.py` give today's results, and no task thread exists.
- **AC-2. Non-blocking.** A task that sleeps 3 seconds does not delay the
  run that started it: the page renders in the time it takes without the
  task, and a widget can be used meanwhile.
- **AC-3. Identity.** Ten reruns with the same key call the function once;
  `task.running` is `True` throughout and `task.done` afterwards.
- **AC-4. Rerun on completion.** The page shows the result within
  `minRerunInterval` plus the run's duration of the function returning, with
  no `run_every` and no user interaction.
- **AC-5. Fragments.** A task started inside a fragment reruns that fragment
  alone.
- **AC-6. Progress.** 1,000 progress reports in one second give at most
  `1 / minRerunInterval + 1` reruns, and the last run shows the last value.
- **AC-7. Cancellation.** A cooperative function stops within one loop
  iteration of `cancel()`, its status is `cancelled`, and its result is
  dropped. A function that ignores the request logs the documented warning
  and its result is still dropped.
- **AC-8. Supersede.** With `supersede=True`, changing the arguments
  cancels the previous run and starts a new one, and `latest` still holds
  the previous result during it.
- **AC-9. Errors.** A function that raises leaves `failed` true, an
  `exception` with a traceback, and no unhandled exception in the log.
- **AC-10. Isolation.** `st.write` and `st.session_state` inside a task
  raise `task-no-script-context`, and nothing reaches any page.
- **AC-11. Lifetime.** Ending a session cancels its tasks; their threads end
  with the functions that check; `maxPerSession` raises `task-limit` rather than queueing.
- **AC-12. Parallelism.** On free-threaded Python, four tasks that each take
  one second of CPU in four sessions finish in about one second, not four.
- **AC-13. Errors table.** Each row of FR-11 gives its message and
  `error_id`.

---

## 9. Open questions

- **Q1. Decorator or call** (lwilby's own question). FR-1 and FR-2 offer
  both.
  - **Recommendation:** document the call as the default, because the key
    and the arguments are visible at the call site, and keep the decorator
    for functions used in one place.
- **Q2. Names Streamlit has not proposed.** `progress`, `latest`, `cancel`,
  `supersede`, `failed`, `task_progress`, `task_cancelled`. Solara's are
  `pending`, `finished`, `error`, `value`, `latest`, `progress`, `cancel`
  and `is_current`.
  - **Recommendation:** keep Streamlit's `running`/`done`/`result` and take
    Solara's `progress`, `latest` and `cancel`, which it has proven. Report
    them in #6687, where the design is being discussed: a name adopted
    upstream costs nothing at the next baseline (A-5).
- **Q3. Should `.result` raise or return `None` while running?**
  - **Recommendation:** raise, with `result_or(default)` beside it. A
    silent `None` reads as an empty result and hides the state machine that
    the page is supposed to render.
- **Q4. Tasks and durable sessions (6602).** Cancel on eviction, or refuse
  to evict a session that has running tasks?
  - **Recommendation:** refuse to evict while a task runs, then cancel at
    the TTL. Decide with 6602's prototype.
- **Q5. A `st.status`-like element bound to a task**, so that
  `bn.ext.background_task` could render its own spinner, progress and error
  (#6687's MVP asked for exactly that).
  - **Recommendation:** a later increment, once the object is in use; it is
    a few lines of Python over FR-3 and needs no new element.
- **Q6. Superseded work on free-threaded Python.** A cancelled task that
  ignores the request keeps a core busy.
  - **Recommendation:** count such tasks in the metrics, and let
    `cancelGrace` bound the slot, not the thread. Revisit if it hurts.
  - **Done on 2026-10-02:** `blitnoi_background_tasks_running` counts every
    function that has not returned, and
    `blitnoi_background_tasks_cancelled_running` those asked to stop; a
    superseded run keeps a place in the caps while its function runs,
    within `cancelGrace`.

---

## Appendix A. Evidence

- streamlit/streamlit, counted on 2026-09-17:
  - #6687, mkleinbort-ic, 2023-05-15, open, 19 👍, 7 comments, labels
    `feature:cache`, `area:performance`, `type:possible-component`,
    `area:threading/processing`; cmayoracurzio 2023-05-15 and 2023-05-31,
    jrieke 2023-05-30, CHerSun 2023-06-02, sfc-gh-lwilby 2026-03-25 (the
    `st.background_task` design quoted in §2.1);
  - #8490, harsh9898, 2024-04-12, **closed completed 2026-07-24**, 109 👍,
    11 comments; sfc-gh-jcarroll 2024-04-17; the closing comment of
    sfc-gh-lwilby-1 that routes each need to #6687, `st.fragment(parallel=
    True)`, #439, #4788 and #7851, and restates that `st.*` from an app's
    threads is unsupported;
  - #7851, mayagbarnes, 2023-12-18, open, 38 👍; #1326, open, 36 👍;
    #4788, open, 28 👍; #2838, tconkling, open, 30 👍; #6756, open, 28 👍;
    #9405, closed;
  - PR #14277, parallel fragments, referenced by lwilby's design.
- Solara: `documentation/components/lab/task` — "Lets you run code in the
  background, with the UI available to the user"; the states `not_called`,
  `pending`, `finished`, `error`, `cancelled`; `.progress`, `.latest`,
  `.cancel()`, `is_current()`, `prefer_threaded=True`.
- Blitnoï at `3ad3b3c`: `bn.ext.request_rerun` and the rerun path
  ([shared state](../shared-state.md), 10067 FR-8);
  `crates/blitnoi-server/src/session.rs` (`RerunRequest`, coalescing,
  `minRerunInterval`); `crates/blitnoi-server/src/threads.rs`; parallel
  fragments (roadmap §4); the free-threaded backend (roadmap §6).

## Appendix B. Glossary

- **Background task:** a call of `fn` that outlives the run that started it,
  owned by one session, identified by a key (FR-1).
- **Superseding:** cancelling the current run of a key because its arguments
  changed, and starting another (FR-1).
- **Cooperative cancellation:** stopping because the function asked
  `bn.ext.task_cancelled()`, the only way Python can stop a thread (FR-5).
- **Latest:** the most recent successful result of a key, kept across
  supersessions (FR-4).
