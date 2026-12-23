# Background tasks

**Delivered, Tier 0.** `bn.ext.background_task` runs a function beside
the app and reruns the session when it lands
([specification](../specs/speci_issue_6687.md)): a slow query, a model, an API
call that takes a minute. The run that starts it returns at once, the page
renders, and the result fills in by itself — no `run_every`, no polling, and
no thread of your own without a script context. The
[background tasks guide](../background-tasks.md) has the patterns, the
interpreter lock, moving from a hand-rolled thread, and the bounds.

```python
import blitnoi as bn

task = bn.ext.background_task(slow_query, args=(params,), key="query")

if task.running:
    bn.info("Querying…")
elif task.done:
    bn.dataframe(task.result)
elif task.failed:
    bn.error(str(task.exception))
```

- **The key is the task.** Called again with the same `key` in the same
  session, whether the task runs or has landed, the call returns the same
  object and does not call the function again. Arguments are not compared.
  Without a `key`, the call site names it, which is stable across the reruns
  of a script and of a fragment.
- **Reading it:** `status` (`"running"`, `"done"`, `"failed"`,
  `"cancelled"`), the booleans `running`, `done`, `failed` and `cancelled`,
  `result`, `result_or(default)`, `exception`, `progress`, `progress_text`
  and `elapsed`. `result` raises `task-not-done` while the task runs, and
  raises what the function raised when it failed, as a `Future` does.
- **Progress.** `bn.ext.task_progress(value, text=None)`, called by the
  task's own function, sets `task.progress` in `[0, 1]` and `progress_text`,
  and reruns the owning session when the report changes — at most once per
  `blitnoi.tasks.minRerunInterval` seconds, so a thousand reports do not
  flood the page, and the last one is still the one it shows.
- **Cancelling is cooperative**, because Python cannot interrupt a thread.
  `task.cancel()` returns at once and the page sees the task cancelled
  immediately, whatever its function still does. A task that has not started
  never runs. A running one must ask:

  ```python
  def slow_query(chunks):
      for done, chunk in enumerate(chunks, start=1):
          if bn.ext.task_cancelled():  # the only way to stop a thread
              return None
          bn.ext.task_progress(done / len(chunks), f"{done} of {len(chunks)}")
          ...
  ```

  A coroutine need not ask: it gets `asyncio.CancelledError` at its next
  `await`, so `try/finally` and `async with` release what they hold. A
  function that never asks runs to the end; what it returns is dropped, and
  the log names it, once, with how long it ran past the request. Such a task
  keeps its place among the caps for `blitnoi.tasks.cancelGrace` seconds, and
  is then detached from its session.
- **The caps.** A session holds at most `blitnoi.tasks.maxPerSession` running
  tasks and the server at most `blitnoi.tasks.maxTotal`. Over a cap,
  `background_task` raises `task-limit` rather than queueing, so the app
  decides what to do: a task that has landed holds no place, and a cancelled
  one frees its own once its function stops, or after
  `blitnoi.tasks.cancelGrace` seconds. `bn.ext.background_tasks()` gives this
  session's tasks by key, to cancel them all.
- **Inputs that change.** With `supersede=True`, a call whose arguments
  differ from those of the task running under that key cancels it and starts
  the function again. The arguments are hashed as `st.cache_data` hashes
  them, so an equal dataframe built again is the same argument, and one that
  cannot be hashed says so. Meanwhile `task.latest` still holds the last
  successful result, across supersessions and reruns, so the page shows the
  data it has rather than an empty space:

  ```python
  task = bn.ext.background_task(search, args=(text,), key="search", supersede=True)
  data = task.result if task.done else task.latest
  if data is not None:
      bn.dataframe(data, alt="What the search found")
  ```
- **A timeout**, in seconds, cancels the task when it is exceeded, and
  `task.timed_out` tells that apart from a cancellation the app asked for.
  `blitnoi.tasks.defaultTimeout` gives one to the calls that name none.
- **The decorator**, for a function started from one place, with the same
  keyword arguments as the call:

  ```python
  @bn.ext.background_task(supersede=True)
  def slow_query(params): ...


  task = slow_query(params)  # the call site is the key
  ```

  It is written with parentheses, always: `bn.ext.background_task(fn)`
  without them is the call that starts a task.
- **In a test**, `AppTest.run()` returns without waiting, as the server does,
  and `AppTest.wait_for_tasks()` waits for this session's tasks and runs
  again, so the page it leaves shows their results.
- **The rerun.** When the function returns or raises, the owning session
  reruns, keeping its widget values and calling no widget callbacks. A task
  started inside a fragment reruns that fragment alone. A session that also
  follows shared state is held to the larger of the two intervals, so
  setting one never makes the other source faster than it was.
- **What a task may do:** anything Python — queries, HTTP, NumPy, models,
  subprocesses — plus `st.cache_data`, `st.cache_resource`, `st.secrets`,
  `st.connection`, `bn.ext.server_state` and `bn.ext.request_rerun`. What it
  may not do: draw. `st.*` display commands, the widgets and
  `st.session_state` raise `task-no-script-context` inside it, including
  through a placeholder the script captured and passed in. A task returns
  data, and the script renders it.
- **A coroutine function** runs on a loop of its own, in the thread the task
  gets, so that it advances between the reruns; the session's loop
  ([native asyncio](native-asyncio.md)) only advances while a run does.
- **Lifetime.** A task belongs to its session: when the session ends, its
  tasks are asked to stop and what they still compute reruns nobody. Nothing
  outlives the session — durable work belongs in a queue or an `st.App`
  route.
- **Which tool.** `st.cache_data` when the inputs repeat,
  `st.fragment(parallel=True)` for independent sections of one run, a
  background task for work that outlives a run, an `st.App` route for work
  that outlives a session.

| Option | Default | Meaning |
|---|---|---|
| `blitnoi.tasks.maxPerSession` | `8` | Tasks one session runs at once; `0` for no cap |
| `blitnoi.tasks.maxTotal` | `0` | Tasks the server runs at once; `0` means sixteen per core |
| `blitnoi.tasks.minRerunInterval` | `0.1` | Seconds between two reruns a session gets from its tasks |
| `blitnoi.tasks.cancelGrace` | `30.0` | Seconds a cancelled task whose function will not stop keeps its place |
| `blitnoi.tasks.defaultTimeout` | `0.0` | Seconds a task may run when the call names no `timeout`; `0` for none |

Once an app starts a task, `/_stcore/metrics` reports
`blitnoi_background_tasks_running`, the functions that have not returned,
whatever became of their task; `blitnoi_background_tasks_cancelled_running`,
those of them asked to stop, as a superseded run whose function never
checks; `blitnoi_background_tasks_ended` by status; and
`blitnoi_background_task_duration_seconds`, the time the functions ran.
An app that starts none reports none of them.
