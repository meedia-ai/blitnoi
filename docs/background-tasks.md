# Background tasks

A Streamlit script runs from top to bottom and stops. Work that takes a
minute has had two homes: inside the run, where it holds the page, or in a
thread the app starts itself, where it has no script context — `st.*` writes
nowhere, `st.session_state` is another mapping, and nothing can ask for a
rerun.

`bn.ext.background_task` gives it a third: work that outlives the run that
started it, owned by the session, which reruns by itself when the work lands
([specification](specs/speci_issue_6687.md)).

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

The run returns at once. When `slow_query` returns, the session reruns,
`task.done` is true, and the page shows the result — with no `run_every`, no
polling and no sleep.

## The key is the task

Called again with the same `key` in the same session, `background_task`
returns the same object and does **not** call the function again, whether it
is still running or has landed. That is what makes it safe to write at the
top of a script that reruns at every keystroke.

Without a `key`, the call site names the task: the file and line, and which
call of that line this run makes. A task in a fragment is then the same task
at the fragment's next run, and a task in a loop needs no naming. Two calls
written on two lines are two tasks.

Arguments are not compared unless you ask for it — see superseding, below. A
call with new arguments and the same key returns the task that is already
running.

## Which tool for which work

| Work | Tool |
|---|---|
| The same inputs come back | `st.cache_data` |
| Independent sections of one run | `st.fragment(parallel=True)` |
| Work that outlives a run, for one session | `bn.ext.background_task` |
| Work that outlives a session | A queue, a scheduler, or an `st.App` route |
| Awaiting inside a run | [Native asyncio](async-apps.md) |

## A task returns data; it does not draw

Inside a task's function, the commands that draw, the widgets and
`st.session_state` raise `task-no-script-context` — including through a
placeholder the script made and passed in. This is not timidity: a thread
that draws writes into a page whose run has ended, which is why Streamlit's
maintainers call it unsupported. A task computes and returns; the script
renders.

What a task may use: any Python — queries, HTTP, NumPy, models, subprocesses
— plus `st.cache_data`, `st.cache_resource`, `st.secrets`, `st.connection`,
`bn.ext.server_state` and `bn.ext.request_rerun`.

```python
def slow_query(params):
    bn.write("half way")  # raises: a task draws nothing
    return fetch(params)  # this is what the page shows
```

## Progress, and stopping

Python cannot interrupt a thread. Everything about cancellation follows from
that single fact: a task stops because its own function asks whether it
should.

```python
def slow_query(chunks):
    rows = []
    for done, chunk in enumerate(chunks, start=1):
        if bn.ext.task_cancelled():  # the only way to stop a thread
            return None
        bn.ext.task_progress(done / len(chunks), f"{done} of {len(chunks)}")
        rows.append(fetch(chunk))
    return rows
```

`task.cancel()` returns at once, and the page sees the task cancelled
immediately, whatever its function still does: a Cancel button that leaves
the page saying "running" would be a bug. A task that has not started never
runs at all.

A function that never asks runs to the end. What it returns is dropped, and
the server logs one warning naming the task and how long it ran past the
request. Such a task keeps its place among the caps for
`blitnoi.tasks.cancelGrace` seconds, then is detached from its session. Its
thread is a daemon, so it cannot hold the server open at shutdown.

A coroutine need not ask: it gets `asyncio.CancelledError` at its next
`await`, so `try/finally` and `async with` release what they hold.

```python
async def slow_query(params):
    async with httpx.AsyncClient() as client:  # closed on cancellation
        response = await client.get(url, params=params)
        return response.json()
```

Progress reports rerun the session when the report changes, at most once per
`blitnoi.tasks.minRerunInterval` seconds. A thousand reports in a second give
about ten reruns, and the last one is the value the page ends on.

## Inputs that change: superseding, and what stays on the page

A search box starts a new query at every keystroke. `supersede=True` cancels
the query running with the old arguments and starts the new one, and
`task.latest` keeps the last successful result meanwhile, so the page shows
the rows it has instead of blanking:

```python
task = bn.ext.background_task(search, args=(text,), key="search", supersede=True)

rows = task.result if task.done else task.latest
if rows is not None:
    bn.dataframe(rows)
```

The arguments are compared through the hash `st.cache_data` computes of
them, so a dataframe equal to the one before is the same argument and
restarts nothing. An argument that cannot be hashed raises
`task-args-unhashable` rather than silently restarting the task at every
run; pass something hashable, or leave `supersede` out and manage the key
yourself.

The new run takes the place of the one it supersedes among the caps. A
superseded run whose function does not stop keeps a place of its own, as a
cancelled task does, until it ends or `blitnoi.tasks.cancelGrace` runs out.
So a session that supersedes faster than its functions stop meets
`task-limit` rather than piling up threads; a function that checks
`bn.ext.task_cancelled()` frees its place as soon as it returns.

`timeout=30` cancels a task that runs too long, and `task.timed_out` tells
that apart from a cancellation the app asked for.
`blitnoi.tasks.defaultTimeout` gives one to the calls that name none.

## Threads, coroutines and the interpreter lock

Each task gets a thread of its own, bounded by the caps. What that means in
practice:

- **A coroutine task runs on a loop of its own**, on its thread, not on the
  session loop of [native asyncio](async-apps.md). The session loop belongs
  to the script: it advances while a run does, and a run cancels what it did
  not await. A task that lived there would stop between two runs. The
  consequence is worth remembering: a client cached with
  `bn.cache_resource(scope="session")` for the session loop is not usable
  from a task, which should build its own or cache one for itself.
- **A coroutine that blocks still blocks.** `await` yields to its own loop,
  which has nothing else to run; blocking inside it holds that thread, not
  the page. That is tolerable — it is the task's own thread — but it means
  `async` buys a task nothing by itself.
- **CPU work is where the interpreter lock is felt.** On free-threaded
  Python (3.14t and later), several tasks and several scripts really run at
  once. On a build with the lock, a task that computes slows the scripts
  that share its interpreter; give that work to a subprocess
  (`subprocess.run`, `ProcessPoolExecutor`) and let the task wait for it.
- **Do not start your own threads inside a task** expecting them to draw
  either: they have no context, like any thread.

## Moving from a hand-rolled thread

The pattern the Streamlit issues are full of:

```python
# Before: a thread with a borrowed context
import threading
from streamlit.runtime.scriptrunner import add_script_run_ctx


def work():
    st.session_state.rows = fetch()  # another session's state, or none


thread = threading.Thread(target=work)
add_script_run_ctx(thread)  # unsupported, and not thread-safe
thread.start()
```

`add_script_run_ctx` was standing in for three things a task does properly:
identity across reruns (the key), a rerun when the work lands, and a place
to put the result. So the result stops being a side effect and becomes the
task's return value:

```python
# After
task = bn.ext.background_task(fetch, key="rows")
if task.done:
    bn.dataframe(task.result)
```

For a script that must also run on Streamlit, test for the extension:

```python
if hasattr(st, "ext"):
    task = st.ext.background_task(fetch, key="rows")
    rows = task.result if task.done else None
else:
    rows = fetch()  # Streamlit: in the run, as before
```

## Bounds, and what an operator sees

| Option | Default | Meaning |
|---|---|---|
| `blitnoi.tasks.maxPerSession` | `8` | Tasks one session runs at once; `0` for no cap |
| `blitnoi.tasks.maxTotal` | `0` | Tasks the server runs at once; `0` means sixteen per core |
| `blitnoi.tasks.minRerunInterval` | `0.1` | Seconds between two reruns a session gets from its tasks |
| `blitnoi.tasks.cancelGrace` | `30.0` | Seconds a cancelled task whose function will not stop keeps its place |
| `blitnoi.tasks.defaultTimeout` | `0.0` | Seconds a task may run when the call names none; `0` for none |

Over a cap, `background_task` raises `task-limit` rather than queueing, so
the app decides what to do — show a message, cancel something, or ask the
viewer to wait. A task that has landed holds no place.

`bn.ext.background_tasks()` gives this session's tasks by key, to call them
all off:

```python
for task in bn.ext.background_tasks().values():
    task.cancel()
```

A task belongs to its session: when the session ends, its tasks are asked to
stop and what they return reruns nobody. Nothing spans a restart.

Once an app starts a task, `/_stcore/metrics` reports
`blitnoi_background_tasks_running`, the functions that have not returned,
whatever became of their task; `blitnoi_background_tasks_cancelled_running`,
those of them asked to stop, as a superseded run whose function never
checks; `blitnoi_background_tasks_ended` by status; and
`blitnoi_background_task_duration_seconds`, the time the functions ran.
An app that starts none reports none of them.

## In a test

`AppTest.run()` returns without waiting for tasks, as the server does, and
`AppTest.wait_for_tasks()` waits for this session's tasks and runs again:

```python
at = AppTest.from_file("app.py").run()
assert at.info[0].value == "Querying…"

at.wait_for_tasks()

assert at.dataframe[0].value.shape == (20, 3)
```

Tasks are cancelled when the test's session ends. Two examples to run are
[`examples/bn-ext/tasks_search.py`](../examples/bn-ext/tasks_search.py), a
search that supersedes itself at every keystroke, and
[`examples/bn-ext/tasks_reports.py`](../examples/bn-ext/tasks_reports.py),
four reports built at once in their own fragments.
