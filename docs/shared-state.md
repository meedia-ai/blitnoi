# Shared state

A guide to `bn.ext.server_state`, the values every session of an app
shares, which rerun the sessions that show them when they change: a board
several people edit, a feed that updates every viewer, an alert sent from
outside. The API and its options are in
[Extensions](extensions/shared-state.md), and the design is in the
[specification](specs/speci_issue_10067.md).

In short: a run that reads a key follows it; assigning the key a new value,
or deleting it, reruns the sessions that follow it but the writer's,
keeping their widget values, and only the fragments that read it when no
other part of the page did. A value equal to the current one reruns nobody,
and a burst of changes reruns each session at most once per
`blitnoi.serverstate.minRerunInterval`.

## Patterns

### A collaborative board

Sessions show one board; a change by one reruns the others at once, with no
polling.

```python
import blitnoi as bn

state = bn.ext.server_state
if "board" not in state:
    state["board"] = load_board()  # a pandas DataFrame

bn.dataframe(state.board)  # this session follows "board"

if bn.button("Take shift 42"):
    with state.lock("board"):  # read, change, write: no update lost
        board = state.board.copy()  # a new object, not the shared one
        board.loc[42, "nurse"] = bn.user.email
        state.board = board  # the other sessions showing it rerun
```

### A background feed

A thread the app starts updates a key; the sessions that show it rerun when
the data changes, and not otherwise, as an equal value reruns nobody.
A DataFrame never compares equal: compare it yourself, with `equals`, before
assigning it.

```python
# launcher.py
import contextlib
import logging
import threading

import blitnoi as bn


@contextlib.asynccontextmanager
async def lifespan(app):
    stop = threading.Event()

    def feed():
        while not stop.wait(5):
            try:
                bn.ext.server_state["prices"] = fetch_prices()
            except Exception:  # the next round tries again
                logging.warning("No prices this round.", exc_info=True)

    thread = threading.Thread(target=feed, daemon=True)
    thread.start()
    yield
    stop.set()
    thread.join()


app = bn.App("app.py", lifespan=lifespan)
```

```python
# app.py
import blitnoi as bn

prices = bn.ext.server_state.get("prices")  # follows "prices"
if prices is not None:
    bn.line_chart(prices)
```

`blitnoi run launcher.py` serves the app. The same thread could call
`bn.ext.request_rerun()` instead, to rerun every session after a change
outside the state, such as a new file.

### An alert from outside

An `st.App` route changes a value, with its own authentication; the
sessions that show the value rerun.

```python
# launcher.py
import os

import blitnoi as bn
from starlette.responses import JSONResponse
from starlette.routing import Route

TOKEN = os.environ["ALERT_TOKEN"]


async def alert(request):
    if request.headers.get("authorization") != f"Bearer {TOKEN}":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    bn.ext.server_state["alert"] = (await request.json())["message"]
    return JSONResponse({"ok": True})


app = bn.App("app.py", routes=[Route("/api/alert", alert, methods=["POST"])])
```

```bash
curl -X POST -H "Authorization: Bearer $ALERT_TOKEN" \
  -d '{"message": "Server room: 31 °C"}' https://app.example.com/api/alert
```

Blitnoï adds no endpoint of its own: only the app's code changes shared
values.

## Free-threaded Python

On [free-threaded Python](getting-started.md#on-free-threaded-python), the
scripts of several sessions run at the same time, and the objects in
`server_state` are really shared by them. Reading a key and assigning it
are atomic; changing a shared object in place is not.

- **Assign new objects** rather than change a shared one: two sessions that
  append to one list at once can lose an item. `state.notify(key)` reruns
  the followers of a value that was changed in place anyway.
- **Lock read-modify-write:**

  ```python
  with state.lock("count"):
      state["count"] = state.get("count", 0) + 1
  ```

  `state.lock("count", timeout=5)` gives up after 5 seconds, with
  `server-state-lock-timeout`.

## Moving from streamlit-server-state

`bn.ext.server_state` is the object of
[streamlit-server-state](https://github.com/whitphx/streamlit-server-state),
with Blitnoï's names:

| streamlit-server-state | Blitnoï |
|---|---|
| `from streamlit_server_state import server_state` | `bn.ext.server_state` |
| `with server_state_lock["count"]:` | `with bn.ext.server_state.lock("count"):` |
| `force_rerun_bound_sessions("count")` | `bn.ext.server_state.notify("count")` |
| `with no_rerun:` | `with bn.ext.server_state.no_rerun():` |

What differs:

- A session follows what its latest run read, from its page or from its
  fragments: a fragment that shows a value reruns alone.
- Reruns keep widget values, as `st.rerun()` does, coalesce within
  `minRerunInterval`, and skip the session whose run made the change.
- It uses no private API of Streamlit, and reaches other replicas through
  Redis.
- `bn.ext.request_rerun()` reruns every session, or one viewer's, from any
  thread or route.

A script that must also run on Streamlit keeps the package there:

```python
import streamlit as st

if hasattr(st, "ext"):
    state = st.ext.server_state
else:
    from streamlit_server_state import server_state as state
```

## Deploying

- **One host:** one `blitnoi run` process on free-threaded Python serves as
  many sessions at once as there are cores, and they all share the state,
  the caches and the media. Prefer it to several workers: the workers of
  `st.App` under an ASGI server each have their own sessions, and, without
  Redis, their own state.
- **Several hosts:** each session lives in one process, with its WebSocket,
  its media and its uploads, so the load balancer must keep sessions
  sticky, as the [shared cache guide](shared-cache.md#several-replicas)
  shows for ingress-nginx and AWS. With a store for
  [durable sessions](sessions.md#deploying), a session's own state resumes
  on any replica, and affinity is only needed for the media and the
  uploads. Redis then holds the state, and the
  shared cache `st.cache_data`, with the same namespace and signing key on
  every replica:

  ```toml
  # .streamlit/config.toml
  [blitnoi.cache]
  backend = "redis"
  redisUrl = "env:REDIS_URL"
  namespace = "planning"
  signingKey = "env:BLITNOI_CACHE_SIGNING_KEY"

  [blitnoi.serverstate]
  backend = "redis"        # the cache's Redis, namespace and key
  ```

## Redis

- **Keys and channel:** each key's value is at
  `blitnoi:<namespace>:state:<key>`, each change is published on the channel
  `blitnoi:<namespace>:state`, and locks are at
  `blitnoi:<namespace>:state-lock:<key>`. A Redis user for the app needs the
  namespace's keys and that channel, for instance
  `~blitnoi:planning:* resetchannels &blitnoi:planning:state`, with the
  commands of the shared cache's user plus `del`, `publish`, `subscribe`,
  `scan`, `multi` and `exec`; check with `ACL LOG`.
- **Values** must be picklable (else `server-state-unserializable`), and
  are signed with the signing key, as the cache's entries are: a value
  whose signature does not match is never unpickled, reads as absent, and
  is logged once. Whoever can read Redis can read the values.
- **Namespaces** keep apart the apps that share a Redis; a new namespace
  starts from an empty state.
- **Outages:** while Redis is unreachable, a replica reads the last values
  it knew, and keys it never read are absent; writes raise
  `server-state-unavailable`, so that replicas never silently disagree. A
  page that writes during an outage shows that error, unless the script
  catches it. Once the channel is back, each replica reads the values
  again, and the sessions that follow a key rerun once.
- **Locks are leases:** `lock(key)` holds a lease in Redis for
  `blitnoi.serverstate.lockTimeout` seconds (30), renewed while held. A
  holder that freezes for longer, in a long pause or a suspended VM, loses
  it, and another can enter: the lock excludes others within its timeout
  only. The holder's log says so (`The lock 'key' was lost`) when its next
  renewal finds the lease gone. Raise the timeout for longer critical
  sections.
- **Expiring keys:** Redis deletes a key set with `ttl` on time. Every
  replica that read the value learns from Redis how long it is kept, drops
  it at that moment and reruns its own followers, whether or not the
  replica that set it is still running; that one also tells the others,
  for the pages that only list the keys.
