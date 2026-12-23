# Following a service without polling

An app often shows something that changes elsewhere: the status of an order,
a build, a payment, a job in a queue. The first idea is a fragment that asks
every second:

```python
@st.fragment(run_every=1)
def status():
    st.metric("Status", api.order_status(order_id))
```

It works, and it costs a run and a call to the service every second, in
every tab, whether anything moved or not. The forum's question "how do I
make `run_every` slower once the status settles?" is the same cost seen
from the service's side. Blitnoï has two tools that change the shape of the
cost instead: [background tasks](background-tasks.md), which rerun a session
when their work lands, and [shared state](shared-state.md), which reruns the
sessions that show a value when it changes.

[`examples/bn-ext/tasks_order_status.py`](../examples/bn-ext/tasks_order_status.py)
follows one order the three ways, and counts the calls and the runs.

## What each costs

Measured with that example on one server, three tabs per method, for one
minute in which the status did not change:

| Method | Calls to the service | Runs of each tab |
|---|---|---|
| A fragment with `run_every=1` | about 200: 60 per tab | about 67 |
| A background task that waits for a change | about 10: fewer and fewer per tab | 0 |
| One poller for every viewer, in `server_state` | 3, for all the tabs | 0 |

A run that shows the same status is not free: it takes a turn on the
server, runs the fragment's code, and sends its elements to the browser,
which redraws them. With a thousand tabs open on a wallboard, polling is a
thousand runs a second; the shared poller is a few calls a minute, and a
thousand runs only when the status does change.

## A background task that waits for a change

The task asks the service, less and less often while nothing moves, and
returns once the status differs from the one the page shows. The session
reruns when it returns, and not before; the run shows the new status, and
starts the next wait.

```python
import time

import blitnoi as bn


def backoff(first=1.0, longest=30.0):
    delay = first
    while True:
        yield delay
        delay = min(delay * 2, longest)


def wait_for_change(order_id, known):
    for delay in backoff():
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            if bn.ext.task_cancelled():  # the session went away
                return None
            time.sleep(0.1)
        status = api.order_status(order_id)
        if status != known:
            return status


if "known" not in bn.session_state:
    bn.session_state.known = api.order_status(order_id)
    bn.session_state.changes = 0
known, changes = bn.session_state.known, bn.session_state.changes
task = bn.ext.background_task(
    wait_for_change, args=(order_id, known), key=f"watch:{changes}"
)
if task.done and task.result is not None:
    bn.session_state.known = known = task.result
    bn.session_state.changes = changes = changes + 1
    bn.ext.background_task(
        wait_for_change, args=(order_id, known), key=f"watch:{changes}"
    )
bn.metric("Status", known)
```

- **The key names the wait**: one task per change seen, so that a status that
  comes back is waited on anew. The task that saw
  the change keeps its result for the run that reads it; the next one waits
  for the next change.
- **The delays** are the trade: 1, 2, 4... seconds up to 30 here, so a
  change right after the last one shows within a second, and a status that
  sits for an hour costs two calls a minute. Choose the longest delay from
  how stale the page may be.
- **Stopping**: a session that ends cancels its tasks, and the loop asks
  `task_cancelled()` between its sleeps. The server caps the tasks of a
  session and of the process
  ([bounds](background-tasks.md#bounds-and-what-an-operator-sees)).

Use it when each viewer follows something of their own: their order, their
export, their build.

## One poller for every viewer

When the viewers follow the same thing, the same incident, the same queue,
the same prices, one loop in the process asks the service, and writes the
answer to `bn.ext.server_state`. A run that reads the key follows it; a new
value reruns the sessions that follow it, and an equal one reruns nobody.

```python
import logging
import threading

import blitnoi as bn


def stop(poller):
    poller[1].set()


@bn.cache_resource(on_release=stop)  # one thread for the process
def poller():
    stopped = threading.Event()

    def poll():
        state = bn.ext.server_state
        delays = backoff()
        delay = 0.0
        while not stopped.wait(delay):
            try:
                status = api.queue_status()
                if status != state.get("queue"):
                    state["queue"] = status  # reruns the sessions that show it
                    delays = backoff()  # quick again after a change
            except Exception:
                logging.warning("The poller failed, and tries again.", exc_info=True)
            delay = next(delays)

    thread = threading.Thread(target=poll, daemon=True)
    thread.start()
    return thread, stopped


poller()
bn.metric("Queue", bn.ext.server_state.get("queue", "…"))
```

- **The calls** do not grow with the viewers: three tabs or three thousand,
  the service sees one client.
- **Several replicas** each run their poller; with
  `blitnoi.serverstate.backend = "redis"` they share the value, and a change
  one writes reruns the sessions of all ([shared state](shared-state.md)).
- **A failure must not end the loop.** A service that times out, or a
  shared store that is briefly down, raises in the thread; uncaught, it
  ends the thread, and `cache_resource` keeps returning the dead one, so
  the pages show the last value for good.
- **A thread you start yourself** belongs to the process. `on_release`
  stops it when `bn.cache_resource.clear()` drops it, rather than leave it
  running beside the next one; to stop it with the server too, start it in
  a `lifespan` of `st.App`, as the
  [background feed](shared-state.md#a-background-feed) does.
- **When the service can call you**, a webhook is better still: an `st.App`
  route writes the value, and nothing polls at all
  ([an alert from outside](shared-state.md#an-alert-from-outside)).

## When `run_every` is right

A fragment that polls is still the simplest tool, and the right one when
each run is cheap and a fresh value each second matters: a clock, a
progress bar of work the same process does, a few viewers on a local
dashboard. To ask the service less often without another tool, keep
`run_every` and skip the call until it is due:

```python
@st.fragment(run_every=1)
def status():
    due = st.session_state.get("due", 0)
    if time.monotonic() >= due:
        st.session_state.status = api.order_status(order_id)
        st.session_state.due = time.monotonic() + 10
    st.metric("Status", st.session_state.status)
```

The service sees a call every ten seconds; the server still runs the
fragment every second. These run on Streamlit too; the two methods above
need Blitnoï.
