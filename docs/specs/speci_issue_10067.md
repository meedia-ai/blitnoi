# Functional specification: state shared by every session, with reruns when it changes

| | |
|---|---|
| Source request | [streamlit/streamlit#10067](https://github.com/streamlit/streamlit/issues/10067), "`st.server_state` with endpoint access" |
| Related requests | [#2838](https://github.com/streamlit/streamlit/issues/2838) (trigger a rerun from another thread), [#2180](https://github.com/streamlit/streamlit/issues/2180) (rerun when an external source changes), [#7312](https://github.com/streamlit/streamlit/issues/7312) (broadcast a message to all users), [#4391](https://github.com/streamlit/streamlit/issues/4391) (rerun a session from outside), [#13773](https://github.com/streamlit/streamlit/issues/13773) (state between replicas), [#8609](https://github.com/streamlit/streamlit/issues/8609) (`st.app_state`), [#5849](https://github.com/streamlit/streamlit/issues/5849) (Redis), the [streamlit-server-state](https://github.com/whitphx/streamlit-server-state) package |
| Status | Delivered on 2026-09-15 ([Shared state](../shared-state.md)) |
| Date | 2026-09-14 |
| Baseline | Streamlit 1.68.0 |
| Written against | Streamlit 1.63.0, where the behavior this document reports and the evidence in it were checked |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | [5849](speci_issue_5849.md) (Redis through the `redis` crate, signed pickles, namespaces) |

---

## 1. Summary

In Streamlit, `st.session_state` belongs to one session, and nothing belongs
to all of them but the objects of `st.cache_resource`, which never tell
anyone they changed. Apps where one user's action should update what others
see (a planning board, an alert, a data refresh, an admin broadcast) poll
with `run_every` or `streamlit-autorefresh`, or reach into Streamlit's
private `Runtime` to rerun sessions, as the `streamlit-server-state` package
does. And across replicas nothing is shared at all.

Blitnoï adds, as extensions:

- **`bn.ext.server_state`**, the object #10067 proposes: a mapping like
  `st.session_state`, shared by every session of the app. A run that reads
  a key subscribes its session, or its fragment, to that key. Assigning a
  new value reruns the subscribed sessions, keeping their widget values, as
  `st.rerun()` does; a fragment that read the key reruns alone.
- **`bn.ext.server_state.lock(key)`**, for read-modify-write updates, and
  `notify(key)` and `no_rerun()`, as the package that apps use today has
  them.
- **`bn.ext.request_rerun()`**, #2838's `st.request_rerun`: from any thread
  or route, rerun every session of the app, or those of one user.
- **Across replicas**, with `blitnoi.serverstate.backend = "redis"`: values
  live in Redis, signed as 5849 signs cache entries, and changes reach the
  other replicas through Redis's publish/subscribe.

The reruns take the path Blitnoï's server already has for "run on save"
(§2.4). A script that uses none of this behaves exactly as on Streamlit.

---

## 2. Understanding the need

### 2.1 Demand signals

Counted on 2026-09-14.

- **#10067**, opened on 2024-12-22 by sfc-gh-dmatthews (Streamlit's docs
  team), 17 👍: "What if there was an API similar to `st.session_state`
  that was shared between sessions? I suggest `st.server_state`", "global
  with all sessions having read/write access", with "an (authenticated)
  endpoint for remote sources to connect to and update values". Use cases:
  a remote source asks the app to refresh its data, IoT alerts, a broadcast
  to all sessions (#7312). It calls itself "narrower" than app state
  (#8609). It says nothing of reruns, lifetime or replicas.
- **#2838**, "Trigger a script re-run from another thread", opened in 2021
  by tconkling, then a maintainer, 30 👍: "`st.request_rerun(user_id: str)`
  that could be called _outside_ of a user script … 'please re-run the app
  for user X' (or: 'please re-run the app for all users')". The workarounds
  in the thread call `Runtime.instance()._session_mgr.list_sessions()` and
  `session._handle_rerun_script_request(...)`, private internals.
- **#2180**, rerun when an external source changes, 11 👍; **#4391**,
  rerun a session from outside, patched into Tornado by its author;
  **#7312**, broadcast to all users, 8 👍; **#9031**, restarted sessions,
  11 👍 ("there is no 'global' equivalent of st.session_state, but
  @st.cache_resource does have global state").
- **Replicas**: #13773, lukasmasuch, 2026-02-02: "We are thinking about
  providing better ways to configure a shared state between replicas. But
  at the moment, this isn't possible." #5849's opening post asks for session
  state in Redis too; sfc-gh-jcarroll (2023-04-22) ties it to "features
  around app state" on the roadmap. #4173 (42 👍) shows what replicas
  without affinity break.
- **`streamlit-server-state`** (whitphx): 157 ★, 0.20.2 of 2025-03-25,
  still maintained; its launch thread has about 11,800 views. Reading a key
  binds the session; assigning a value whose hash changed reruns every
  bound session through a private call it marks `# HACK`; `server_state_lock`
  gives a lock per key; `no_rerun` suppresses reruns. It works in one
  process only, and misses mutations inside objects.
- **`st.app_state`** appears on Streamlit's roadmap (a staff answer of
  2023-09-28 on the forum), about "users returning to an app": persistence
  across visits, with no design published. No pull request, specification
  or code on Streamlit's main branch uses `server_state` or `app_state`.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **App developer** of a collaborative tool (planning, dispatch, a shared board) | One user's change shows on the others' screens at once, without polling. |
| **App developer** fed by outside events (a database, a queue, IoT) | A background thread or an HTTP route updates a value, and the pages that show it rerun. |
| **Operator** of several replicas | The same shared values on every replica, and the same reruns. |
| **Security reviewer** | Only the app's code changes shared values; values from a shared store cannot run code. |

### 2.3 Needs derived from the discussion

- **N1. A shared mapping**, as easy as `st.session_state`.
- **N2. Reruns on change**, only for the sessions that show the value, and
  only for the fragment that shows it when that is enough.
- **N3. Safe updates**: read-modify-write without lost updates, on
  free-threaded Python too, where scripts really run at once.
- **N4. Reruns from outside a script**: a thread, an `st.App` route, a
  callback.
- **N5. The same across replicas**, when the deployment asks for it.
- **N6. No storms**: many writes in a burst give each session one rerun,
  not one per write.
- **N7. Nothing changes** for apps that do not use it.

### 2.4 What Streamlit 1.63 and Blitnoï do today

**Streamlit 1.63.0**:

- `st.session_state` is per session. `st.cache_resource` shares objects in
  the process, with no notification. `st.fragment(run_every=...)` polls.
- `st.fragment(key=...)` names a fragment, and `st.rerun(scope=...)` reruns
  the app (`"app"`), the current fragment (`"fragment"`) or fragments by
  key, only from a callback for the last case.
- The only rerun entry point outside a script is the private
  `AppSession.request_rerun(client_state)`.
- `st.App(lifespan=...)` runs code when the server starts and stops; there
  is no hook per session (#7688).

**Blitnoï today** (`crates/blitnoi-server/src/session.rs`):

- The file watcher calls `notify_source_changed`, which sends a
  `SourceChange` on a tokio broadcast channel, `SOURCE_CHANGES`.
- Each session runs a `watch_sources` task subscribed to it. For a change
  that concerns its page, it queues a `RerunRequest` with no widget values
  (widget values stay, as for `st.rerun()`), or, when "run on save" is off,
  tells the browser. A lagging receiver treats the change as concerning
  every page.
- A `RerunRequest` can name fragments (`fragment_ids`,
  `fragment_scoped`), and pending requests coalesce, keeping a pending
  click.
- Everything needed for N2, N4 and N6 exists in the server: this feature
  adds a second kind of change beside source changes.

---

## 3. Goals and non-goals

### Goals

- **G1.** `bn.ext.server_state`, a mapping shared by the sessions of an
  app, with the names #10067 and the `streamlit-server-state` package use.
- **G2.** Reruns of the sessions, or fragments, that read a key, when it
  gets a new value.
- **G3.** Locks per key, and reruns requested from outside a script.
- **G4.** A Redis backend, for replicas.
- **G5.** Every valid Streamlit 1.63 script behaves exactly as on
  Streamlit (P-1, P-2).

### Non-goals

- **Persisting a user's session state across visits** (`st.app_state`'s
  hint, #5849's opening post): another specification, keyed by an identity
  (§9, Q6).
- **Session start and end hooks** (#7688).
- **A built-in HTTP endpoint** that writes shared values: an `st.App`
  route does it in a few lines (FR-12); a built-in one is §9, Q3.
- **Detecting mutations inside values** (`server_state["items"].append(x)`):
  the app calls `notify` (FR-6), as with the package.
- **Replacing sticky sessions**: sessions, uploads and media stay on their
  replica.

---

## 4. Functional requirements

### 4.1 The mapping

**FR-1. `bn.ext.server_state`** is a `MutableMapping` with attribute
access, as `st.session_state` has: `server_state["count"]`,
`server_state.count`, `in`, `get`, `setdefault`, `del`, `keys`, iteration,
`len`.

```python
import blitnoi as bn

state = bn.ext.server_state

if "board" not in state:
    state["board"] = load_board()

bn.dataframe(state.board)  # this session now follows "board"

if bn.button("Take shift 42"):
    with state.lock("board"):
        board = state.board.copy()
        board.loc[42, "nurse"] = bn.user.email
        state.board = board  # the other sessions showing it rerun
```

- Keys are strings.
- It is available in scripts, callbacks, fragments, threads the script
  starts, and `st.App` routes and lifespans of the same app.
- Its values are shared by every session of the app in the process, or,
  with Redis, of the namespace (FR-10).

**FR-2. Values.**

- With the default backend, values are the objects themselves, as in
  `st.cache_resource`: sessions share one object. The documentation says
  to assign new objects rather than mutate shared ones (N3).
- With the Redis backend, values are pickled and signed (FR-11). An object
  that cannot be pickled raises `server-state-unserializable` at the
  assignment, and a read returns a fresh copy.

**FR-3. Lifetime.** A key lives until it is deleted, or until the server
stops (default backend) or its namespace is cleared (Redis). `set(key,
value, ttl=None)` gives a key a lifetime in seconds, after which it is
deleted, which notifies (FR-4).

### 4.2 Subscriptions and reruns

**FR-4. Who follows a key.** A run that reads a key, by any means of FR-1,
subscribes its session to it:

- A read inside a fragment's run subscribes that fragment; a read outside
  any fragment subscribes the whole page.
- Subscriptions are those of the session's latest run: a run that no
  longer reads a key stops following it, as widgets that are no longer
  shown are forgotten.
- Reads from threads, callbacks of other sessions, routes and lifespans
  subscribe nothing.

**FR-5. What an assignment does.** When a key gets a value, or is deleted,
every session that follows it reruns, except the session whose run made
the change, which sees the new value already:

- the rerun keeps the session's widget values, as `st.rerun()` does, and
  does not call widget callbacks;
- a session that follows the key only from fragments reruns those
  fragments alone; any subscription from the page reruns the page;
- a session that is running is stopped at its next command and reruns, as
  for any rerun request;
- a disconnected session reruns when its browser comes back, once;
- assigning a value equal (`==`) to the current one notifies nobody;
- the reruns of one burst of changes coalesce: each session gets one rerun
  per `blitnoi.serverstate.minRerunInterval`, with the latest values (N6).

**FR-6. Explicit control.**

| Member | Meaning |
|---|---|
| `server_state.notify(key)` | Reruns the sessions that follow `key`, as a change would. For values mutated in place. |
| `server_state.no_rerun()` | A context manager: changes made inside it notify nobody. |
| `server_state.lock(key)` | A context manager that holds the key's lock (FR-7). |
| `server_state.set(key, value, ttl=None)` | An assignment with a lifetime (FR-3). |

These are the operations of `streamlit-server-state`
(`force_rerun_bound_sessions`, `no_rerun`, `server_state_lock`), under the
names of FR-1's object (§9, Q1).

### 4.3 Locks

**FR-7. `server_state.lock(key)`.**

- With the default backend, it is a re-entrant lock of the process, one per
  key. On free-threaded Python, where scripts run at once, it is what makes
  a read-modify-write safe.
- With Redis, it is a lease in Redis (`SET NX PX` with a random token,
  released only by its owner), renewed while held, of at most
  `blitnoi.serverstate.lockTimeout` seconds. A lease that expires while held
  (a replica that froze) lets another holder in: the documentation says
  that such a lock excludes other holders only within its timeout.
  While it holds a lock, a thread reads values from Redis rather than from
  what its replica keeps, which the last holder's message may not have
  reached yet.
- `lock(key, timeout=...)` waits at most that long, then raises
  `server-state-lock-timeout`.
- Single assignments and reads are atomic without a lock.

### 4.4 Reruns from outside

**FR-8. `bn.ext.request_rerun()`**, #2838's function under `bn.ext`
(A-2): it may be called from any thread, route or lifespan of the app.

| Call | Reruns |
|---|---|
| `request_rerun()` | Every session of the app. |
| `request_rerun(user=email)` | The sessions whose `st.user` has that email. |
| `request_rerun(key=name)` | The sessions that follow a key, as `notify` does. |

- The reruns keep widget values and coalesce (FR-5).
- With Redis, they reach the sessions of every replica of the namespace.
- Called inside a script's run, it does not rerun the calling session;
  `st.rerun()` does that.

### 4.5 Configuration and replicas

**FR-9. Options.** In a `[blitnoi.serverstate]` table (K-1), set like
Streamlit's options (K-3), not scriptable (K-4).

| Option | Environment variable | Type | Default | Meaning |
|---|---|---|---|---|
| `blitnoi.serverstate.backend` | `STREAMLIT_BLITNOI_SERVERSTATE_BACKEND` | `str` | `"memory"` | `"memory"`: the process. `"redis"`: Redis, for replicas (FR-10). |
| `blitnoi.serverstate.redisUrl` | `STREAMLIT_BLITNOI_SERVERSTATE_REDIS_URL` | `str`, *sensitive* | `""` | As 5849's `blitnoi.cache.redisUrl`; empty means the cache's URL. |
| `blitnoi.serverstate.namespace` | `STREAMLIT_BLITNOI_SERVERSTATE_NAMESPACE` | `str` | `""` | The app's namespace; empty means `blitnoi.cache.namespace`. Required with Redis. |
| `blitnoi.serverstate.signingKey` | `STREAMLIT_BLITNOI_SERVERSTATE_SIGNING_KEY` | `str`, *sensitive* | `""` | As 5849 FR-19; empty means `blitnoi.cache.signingKey`. |
| `blitnoi.serverstate.minRerunInterval` | `STREAMLIT_BLITNOI_SERVERSTATE_MIN_RERUN_INTERVAL` | `float`, seconds | `0.1` | The shortest time between two reruns a session gets from shared state (FR-5). |
| `blitnoi.serverstate.lockTimeout` | `STREAMLIT_BLITNOI_SERVERSTATE_LOCK_TIMEOUT` | `float`, seconds | `30.0` | The longest a Redis lease lasts without renewal (FR-7). |

**FR-10. The Redis backend.**

- Each key is one Redis key, `blitnoi:<namespace>:state:<key>`, holding the
  signed pickle (FR-11).
- Each change publishes the key's name on `blitnoi:<namespace>:state`. Each
  replica subscribes once, and passes the change to its own sessions, as a
  local change (FR-5).
- Each replica keeps the values it read until a message says they changed.
  After a lost subscription (a Redis restart, a network cut), it forgets
  every value, reads them again, and reruns the sessions that follow any
  key, once, as the server does when a source-change receiver lags (§2.4).
- **Outage.** Reads return the last value the replica knew, and log one
  warning per outage; writes raise `server-state-unavailable`, so that
  replicas never silently disagree (§9, Q5).

### 4.6 Security

**FR-11.**

- Values from Redis are signed and checked before unpickling, with 5849
  FR-19's rules: a value whose signature does not match is never
  unpickled, and reads as absent, with one warning.
- Credentials and signing keys follow 5849 FR-20 and FR-21.
- Only the app's code changes shared values: Blitnoï adds no endpoint
  (FR-12).

### 4.7 Updates from outside the app

**FR-12. With `st.App`.** An `st.App` route updates a value, and the
sessions that show it rerun. The documentation gives this pattern for
#10067's endpoint, with the route's own authentication:

```python
# launcher.py
import blitnoi as bn
from starlette.responses import JSONResponse
from starlette.routing import Route


async def alert(request):
    if request.headers.get("authorization") != f"Bearer {TOKEN}":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    bn.ext.server_state["alert"] = (await request.json())["message"]
    return JSONResponse({"ok": True})


app = bn.App("app.py", routes=[Route("/api/alert", alert, methods=["POST"])])
```

### 4.8 Validation and errors

**FR-13.** Invalid use raises `StreamlitAPIException` with a stable
`error_id` (A-9).

| Condition | Message | `error_id` |
|---|---|---|
| A key that is not a string | ``server_state keys must be strings, not <type>.`` | `server-state-key-invalid` |
| An unpicklable value with Redis | ``server_state["<key>"] must be picklable when blitnoi.serverstate.backend is "redis": <error>.`` | `server-state-unserializable` |
| A lock not acquired in time | ``Could not lock server_state["<key>"] within <timeout> s.`` | `server-state-lock-timeout` |
| A write while Redis is unreachable | ``server_state["<key>"] could not be written: the shared store is unavailable.`` | `server-state-unavailable` |
| `request_rerun(user=...)` without authentication configured | ``request_rerun(user=...) needs st.login or trusted user headers.`` | `server-state-user-unknown` |
| Redis options missing or invalid | the messages of 5849 FR-23, naming the `blitnoi.serverstate.*` options | as 5849 |

### 4.9 Interaction with existing behavior

**FR-14.**

- **`st.session_state` and widgets**: unchanged. A widget's value is never
  a shared value; an app copies one into the other.
- **`st.cache_resource`**: unchanged, and still the place for connections
  and models.
- **Run on save**: a shared-state rerun happens whatever `server.runOnSave`
  says: the app asked for it, not a file.
- **Fragments with `run_every`**: unchanged; apps can drop the polling.
- **`AppTest`**: `bn.ext.server_state` is the process's; a test sets values
  before `run()`, and `at.run()` after a change shows it. There are no other
  sessions to rerun.
- **Metrics**: `/_stcore/metrics` gains the number of keys, of subscribed
  sessions, and of reruns caused, only once the feature is used.

---

## 5. Compatibility requirements

- **C-1. Inert until used** (P-2). A script that never touches
  `bn.ext.server_state` or `bn.ext.request_rerun` subscribes to nothing,
  and its runs, protobufs and logs are those of today. The broadcast
  channel of shared-state changes has no receiver until a session
  subscribes.
- **C-2. Portability** (A-7). On Streamlit, `bn.ext` raises
  `AttributeError`; `streamlit-server-state` remains the way there, and the
  documentation maps its names to Blitnoï's (D-3).
- **C-3. Convergence** (A-5). If Streamlit ships `st.server_state`, Blitnoï
  takes its name and meaning at the baseline upgrade, keeping
  `bn.ext.server_state` as an alias. If Streamlit ships `st.app_state` for
  persistence across visits, that is §9, Q6's specification.
- **C-4. Frontend: Tier 0.** A shared-state rerun is an ordinary rerun,
  started by the server; nothing is added to the page.
- **C-5. Several workers.** Each process has its own sessions. With the
  default backend, workers of one app do not share values; with Redis they
  do. Uploads and media still need each session's requests on its own
  worker, which workers that share one socket cannot guarantee (D-4).

---

## 6. Documentation requirements

- **D-1.** A "Shared state" section of `docs/extensions.md`: the mapping,
  subscriptions and reruns, locks, `notify`, `no_rerun`, `request_rerun`,
  and the patterns of a collaborative board, a background feed and an
  alert route (FR-12).
- **D-2.** Free-threaded Python: shared objects are really shared by
  scripts that run at once; assign new objects, and lock read-modify-write.
- **D-3.** Moving from `streamlit-server-state`: `server_state` →
  `bn.ext.server_state`, `server_state_lock[key]` → `lock(key)`,
  `force_rerun_bound_sessions` → `notify`, `no_rerun` → `no_rerun()`.
- **D-4.** Deploying: one free-threaded process per host rather than
  several workers; several hosts with sticky sessions, Redis for shared
  state, and 5849's cache.
- **D-5.** Redis: namespaces, signing keys, the outage behavior of FR-10,
  and the limits of a lease lock (FR-7).

---

## 7. Delivery (non-normative)

### 7.1 Server side

- A second broadcast channel beside `SOURCE_CHANGES`, carrying the key that
  changed; each session subscribes to it when its first run reads a key.
- Each session keeps, for its latest run, the keys it follows and whether
  from the page or from which fragments (FR-4); a change queues a
  `RerunRequest` with no widget values, and with `fragment_ids` when only
  fragments follow the key.
- Rerun rate per session (`minRerunInterval`), on top of the existing
  coalescing of pending requests.
- `request_rerun` goes through the same channel, with a target: all
  sessions, one user's, or a key's.

### 7.2 Python

- `bn.ext.server_state` records reads in the run's context, as widgets
  record themselves, and hands changes to the server.
- Values of the default backend live in Python, beside
  `st.cache_resource`'s store; locks are `threading.RLock`s.

### 7.3 Redis

- The `redis` crate of 5849, with its connection manager: signed values,
  one publish/subscribe connection per replica, leases with renewal.

### 7.4 Suggested delivery order

1. **The mapping and its reruns in one process** (FR-1 to FR-6), with
   fragment-scoped reruns and rate limiting.
2. **Locks and `request_rerun`** (FR-7, FR-8), and the `st.App` pattern
   (FR-12).
3. **The Redis backend** (FR-9 to FR-11), after 5849's Redis client.
4. **Documentation** (§6).

---

## 8. Acceptance criteria

- **AC-1. Inert.** Without the feature, the parity tests and
  `compat/run_e2e.py` give the same results, and no session subscribes to
  anything.
- **AC-2. Reruns.** Sessions A and B show `server_state["n"]`. A button in
  A increments it: B shows the new value within 200 ms, with its widget
  values unchanged, and A reruns once, not twice.
- **AC-3. Fragments.** B reads the key only inside a fragment: B's fragment
  reruns, and the rest of B's page does not.
- **AC-4. Not followed.** Session C, which never read the key, does not
  rerun.
- **AC-5. Equal values and `no_rerun`.** Assigning an equal value, or any
  value inside `no_rerun()`, reruns nobody; `notify("n")` reruns B.
- **AC-6. Bursts.** 1,000 assignments in one second rerun B at most
  `1 / minRerunInterval + 1` times, and B's last run shows the last value.
- **AC-7. Locks.** 50 threads increment a counter under `lock("n")` on
  free-threaded Python: the result is exact. Without the lock, the test
  documents that it may not be.
- **AC-8. Outside a script.** A thread started in a lifespan calls
  `request_rerun()`: every session reruns; `request_rerun(user=...)` reruns
  only that user's sessions.
- **AC-9. Replicas.** Replicas R1 and R2 share Redis and a namespace: a
  change on R1 reruns the following sessions of R2; `request_rerun()` on R1
  reruns R2's sessions.
- **AC-10. Tampering.** A value replaced in Redis by a pickle whose
  `__reduce__` creates a file is never unpickled, and reads as absent.
- **AC-11. Outage.** With Redis stopped, reads return the last known
  values, writes raise `server-state-unavailable`, and after Redis returns,
  following sessions rerun once.
- **AC-12. Errors.** Each row of FR-13 gives its message and `error_id`.

---

## 9. Open questions

- **Q1. Names.** `server_state` is #10067's proposal, `request_rerun`
  #2838's; the extra operations take the package's meaning under shorter
  names (FR-6).
  - **Recommendation:** keep them; offer `server_state_lock` as an alias of
    `lock` if migrations from the package ask for it.
- **Q2. What counts as a change.** `==` (FR-5), or identity, or the
  package's hash?
  - **Recommendation:** `==`, falling back to identity for objects whose
    comparison fails or is ambiguous (arrays, DataFrames).
- **Q3. A built-in endpoint** (#10067), with a token option?
  - **Recommendation:** not now; the `st.App` pattern (FR-12) keeps
    authentication in the app's hands.
- **Q4. Rerunning the writer.** A change made in a session's own run does
  not rerun it (FR-5); a change made by one of its callbacks runs before
  its run anyway. Is any case left where the writer shows a stale value?
  - **Recommendation:** none found; revisit with the prototype.
- **Q5. Redis outage.** Stale reads and failing writes (FR-10), or a local
  fallback that lets replicas diverge until Redis returns?
  - **Recommendation:** stale reads and failing writes: divergence is worse
    than an error for shared state, unlike for a cache.
- **Q6. Persisting a user's state across visits** (`st.app_state`,
  #5849): a separate specification, keyed by `st.user` or a trusted header,
  restoring picklable values when a session starts.

---

## Appendix A. Evidence

- streamlit/streamlit, counted on 2026-09-14:
  - #10067, sfc-gh-dmatthews, 2024-12-22, open, 17 👍, 3 comments, no
    maintainer reply; the body quoted in §2.1;
  - #2838, tconkling, 2021-02-22, open, 30 👍, 9 comments; the
    `Runtime.instance()._session_mgr` workarounds; sfc-gh-lwilby
    (2026-03-25) links #14523;
  - #2180 (11 👍), #4391 (1 👍, jrieke 2022-10-16), #7312 (8 👍), #9031
    (11 👍), #7688 (30 👍; lukasmasuch 2026-01-15 on `lifespan`), #13773
    (lukasmasuch 2026-02-02), #7546 and PR #14874 (multi-runtime spec),
    #8609 (12 👍);
  - #5849: vdonato (2022-12-15, 2023-04-16), sfc-gh-jcarroll (2023-04-22);
  - no pull request, specification or code on the main branch (at
    `a23e3afd`, 2026-09-14) for `server_state` or `app_state`.
- Forum: topic 14541, post 33 (mathcatsand, 2023-09-28, `st.app_state` on
  the roadmap); topic 14981 (`streamlit-server-state`, about 11,800 views);
  topic 54885 ("Global variable outside session state", 5,806 views).
- whitphx/streamlit-server-state 0.20.2 (2025-03-25), 157 ★: `server_state`,
  `server_state_lock`, `no_rerun`, `force_rerun_bound_sessions`, and its
  `session.request_rerun(...)  # HACK` call.
- Streamlit 1.63.0: `st.rerun(scope=...)`, `st.fragment(..., key=...)`,
  `commands/execution_control.py` (`_is_fragment_scoped`,
  `_new_fragment_id_queue`).
- Blitnoï: `crates/blitnoi-server/src/session.rs`: `SOURCE_CHANGES`,
  `notify_source_changed`, `watch_sources`, `RerunRequest` (`fragment_ids`,
  `fragment_scoped`, `coalesce`); `python/blitnoi/_watcher.py`.

## Appendix B. Glossary

- **Shared state:** the values of `bn.ext.server_state`, common to every
  session of an app.
- **Following a key:** a session's latest run read it, from the page or
  from fragments (FR-4).
- **Lease:** a lock held in Redis for a limited time, renewed by its
  holder (FR-7).
- **Namespace:** the part of every Redis key that keeps apart the apps
  sharing a Redis (5849).
