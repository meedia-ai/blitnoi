# Shared state

`bn.ext.server_state` is a mapping shared by every session of the app, as
`st.session_state` is for one, and a change to it reruns the sessions that
show it ([specification](../specs/speci_issue_10067.md)): a planning board, an
alert, a refresh that every viewer should see at once, with no polling. The
[shared state guide](../shared-state.md) has complete patterns, and covers
free-threaded Python, moving from `streamlit-server-state`, deployments and
Redis.

```python
import blitnoi as bn

state = bn.ext.server_state
if "board" not in state:
    state["board"] = load_board()

bn.dataframe(state.board)  # this session follows "board"
if bn.button("Refresh"):
    state.board = load_board()  # the other sessions showing it rerun
```

- **Who reruns.** A run that reads a key (`state["k"]`, `state.k`, `in`,
  `get`) follows it, as the session's latest run read it. Assigning the key
  a new value, or deleting it, reruns the sessions that follow it, but the
  one whose run made the change, keeping their widget values as
  `st.rerun()` does; a session that read the key only inside fragments
  reruns those fragments alone. A value equal to the current one reruns
  nobody.
- **Values** are the objects themselves, shared by the sessions: assign a
  new object rather than change a shared one in place, or call
  `state.notify("k")` after changing it.
- **Control:** `with state.no_rerun():` makes changes that rerun nobody;
  `with state.lock("k"):` holds the key's lock for a read-modify-write
  change, which free-threaded Python needs, and `lock("k", timeout=5)`
  gives up after 5 seconds; `state.set("k", value, ttl=60)` deletes the key
  after 60 seconds.
- **From outside a run:** `bn.ext.request_rerun()` reruns every session,
  `request_rerun(user="ada@example.com")` those of one viewer, with
  `st.login` or trusted user headers, and `request_rerun(key="k")` those
  that follow a key; from any thread, route or lifespan, keeping widget
  values. Called in a run, it leaves the calling session to `st.rerun()`.
- **From an `st.App` route**, with the route's own authentication:

  ```python
  async def alert(request):
      if request.headers.get("authorization") != f"Bearer {TOKEN}":
          return JSONResponse({"error": "forbidden"}, status_code=403)
      bn.ext.server_state["alert"] = (await request.json())["message"]
      return JSONResponse({"ok": True})


  app = bn.App("app.py", routes=[Route("/api/alert", alert, methods=["POST"])])
  ```
- **Bursts** of changes rerun each session at most once per
  `blitnoi.serverstate.minRerunInterval` seconds, with the latest values.
- **Between replicas**, with `blitnoi.serverstate.backend = "redis"`: each
  key is a signed pickle in Redis, under the namespace, and each change is
  published on the namespace's channel, which every replica follows to
  rerun its own sessions; `request_rerun()` reaches them too. The URL,
  namespace and signing key are the shared cache's (`blitnoi.cache.*`)
  unless `blitnoi.serverstate.*` gives others. Values must then be
  picklable, and each replica keeps those it read until a message says they
  changed. While Redis is unreachable, reads give the last values the
  replica knew and writes raise `server-state-unavailable`, so that
  replicas never silently disagree; once the channel is back, the sessions
  that follow a key rerun, once. `lock(key)` is then a lease in Redis,
  renewed while held, which excludes the other replicas for at most
  `blitnoi.serverstate.lockTimeout` seconds should its holder freeze.
- Without Redis, the state is the process's: `blitnoi run` and each worker
  of `st.App` have their own. In `AppTest`, a test sets values before
  `run()`, and there is no other session to rerun.

| Option | Default | Meaning |
|---|---|---|
| `blitnoi.serverstate.backend` | `"memory"` | `"memory"`, the process, or `"redis"`, shared by the replicas |
| `blitnoi.serverstate.redisUrl` | `""` | Sensitive; the cache's `redisUrl` when empty |
| `blitnoi.serverstate.namespace` | `""` | The cache's `namespace` when empty |
| `blitnoi.serverstate.signingKey` | `""` | Sensitive; the cache's `signingKey` when empty |
| `blitnoi.serverstate.minRerunInterval` | `0.1` | Seconds between two reruns a session gets from shared state |
| `blitnoi.serverstate.lockTimeout` | `30.0` | Seconds a lock's lease in Redis lasts without renewal |
