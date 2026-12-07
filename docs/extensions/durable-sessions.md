# Durable sessions

A session outlives its browser ([specification](../specs/speci_issue_6602.md),
[guide](../sessions.md)): the laptop that sleeps, the page that is reloaded, the
server that restarts or the replica that goes away come back to their
widget values and `st.session_state` instead of an empty app, and a tab
nobody looks at costs a store entry rather than the process's memory.

```toml
[blitnoi.sessions]
disconnectedTtl = 86400     # a session waits a day for its browser
backend = "store"           # then it goes to the store...
evictAfter = 300            # ...after five minutes in memory
# storeUrl, namespace and signingKey: the cache's unless set
```

```python
import blitnoi as bn

bn.ext.sessions.exclude("conn", "model")  # never written to the store


@bn.ext.sessions.on_resume
def rebuild() -> None:  # once, in the first run
    bn.session_state.conn = connect()
```

- **How long a session waits.** `disconnectedTtl`, in seconds, from `0`,
  which ends a session as soon as its browser goes, to days. Unset, it is
  Streamlit's own `server.disconnectedSessionTTL`, 120 seconds. A parked
  session runs no script; the browser that comes back asks for its run.
- **Eviction.** With `backend = "store"`, a session parked for
  `evictAfter` seconds is written to the store and dropped from memory: the
  process's memory follows the sessions connected, not the tabs open. A run
  still going when the browser left is stopped at its next command, as
  today, and the session is written once it has.
- **Resume.** A browser that comes back with the session's ID and its
  ticket, which the frontend sends as it reconnects, gets the session back
  from memory, or from the store: in the same process, in another replica, or
  after a restart. The session keeps its ID; its widgets, its
  `st.session_state`, its page and its query parameters come back, the
  `on_resume` callbacks run, and the script runs as after `st.rerun()`,
  without widget callbacks. A server that stops writes its sessions to the
  store first, the connected ones too.
- **Reload.** The frontend keeps the session's ID, its tab's and the
  ticket, a random token, in the tab's `sessionStorage`, per app path. A
  reloaded page presents them and takes its session back, showing the saved
  page with its widgets' values before any run. A duplicated tab, which
  copies the entry, gets a session of its own: a tab holds a lock on its
  identity while it is open. No cookie is set; Blitnoï 0.25.0 removed
  `resumeOnReload` and its `blitnoi_session` cookie, and setting the option
  stops the server with an error.
- **What travels:** the widget values, the entries of `st.session_state`
  that pickle, the page, the query parameters, the viewer's identity, the
  forms' messages. **What does not:** `st.cache_resource` objects,
  `st.connection` objects, the keys `exclude` names, values that do not
  pickle (one warning each, or `session-state-unserializable` with
  `strict`), clicks and chat messages, which last one run, a run under way,
  and uploads, which a resume in another process reports missing.
- **The same person.** A resume is refused, and a new session starts, when
  the viewer (`st.login`, trusted user headers) is another one, when another
  version of the app (its script's path or source, or Blitnoï's version) or
  another build of the frontend saved the checkpoint, when the browser lacks
  the session's ticket, or when the entry's signature fails. The server
  answers the browser's handshake with 401, and the page starts a new
  session. `blitnoi_session_resumes_refused` counts each refusal by its
  reason ([Metrics](../sessions.md#metrics)), and the checkpoint stays in
  the store until it expires. Blitnoï 0.25.0 removed
  `resumeAcrossVersions`, which let another version of the app resume an
  entry: setting it stops the server with an error.
- **Overload.** A browser coming back to its session is let in while the server turns new ones away. With a store, a session no
  longer counts against `blitnoi.overload.maxSessions` once written to the
  store ([Overload](../specs/overload.md), O-4).
- **Streamlit's limit** of 128 parked sessions still applies: past it, the
  oldest ends, or, with a store, goes to it at once.
- **In `AppTest`**, `at.resume()` puts the session through what a store
  keeps, in memory, then runs the script as the first run after a resume.
  `evict()` writes nothing there.
- **Metrics**, with a store: `blitnoi_sessions_parked`,
  `blitnoi_sessions_evicted`, `blitnoi_session_evictions`,
  `blitnoi_session_resumes` by source, `blitnoi_session_store_bytes` written and
  read, `blitnoi_session_resumes_refused` by reason, and
  `blitnoi_sessions_too_large`.

| Member | Meaning |
|---|---|
| `bn.ext.sessions.exclude(*keys)` | Those keys of `st.session_state` never travel. Idempotent; call it at the top of the script |
| `bn.ext.sessions.include(*keys)` | Only those keys travel. Widgets without a key travel either way |
| `bn.ext.sessions.on_resume(fn)` | `fn` runs once when a session is resumed from the store, as the first run reaches the call, with `st.session_state` restored. A decorator, or a call |
| `bn.ext.sessions.resumed` | True during the first run after a resume from the store |
| `bn.ext.sessions.evict()` | Writes the session to the store once the run is over, and closes its connection |
| `bn.ext.sessions.end(url=None)` | Ends the session now: `on_end` runs (`ending` is `"closed"`), its state, widget values and page are dropped, and the browser loads `url`, the app's home page by default, in a new session. For an app that signs its viewers out itself |

| Option | Environment variable | Default | Meaning |
|---|---|---|---|
| `blitnoi.sessions.disconnectedTtl` | `STREAMLIT_BLITNOI_SESSIONS_DISCONNECTED_TTL` | `120.0` | How long a session waits for its browser, in seconds |
| `blitnoi.sessions.backend` | `STREAMLIT_BLITNOI_SESSIONS_BACKEND` | `"memory"` | `"memory"` or `"store"` |
| `blitnoi.sessions.evictAfter` | `STREAMLIT_BLITNOI_SESSIONS_EVICT_AFTER` | `0.0` | Seconds a parked session stays in memory before it goes to the store |
| `blitnoi.sessions.storeUrl` | `STREAMLIT_BLITNOI_SESSIONS_STORE_URL` | `""` | `redis://`, `rediss://`, `unix://`, `s3://`, `file://` or `memory://`; the cache's store when empty. Sensitive |
| `blitnoi.sessions.namespace` | `STREAMLIT_BLITNOI_SESSIONS_NAMESPACE` | `""` | `blitnoi.cache.namespace` when empty |
| `blitnoi.sessions.signingKey` | `STREAMLIT_BLITNOI_SESSIONS_SIGNING_KEY` | `""` | `blitnoi.cache.signingKey` when empty. Sensitive |
| `blitnoi.sessions.maxStateBytes` | `STREAMLIT_BLITNOI_SESSIONS_MAX_STATE_BYTES` | `33554432` | A larger state ends the session rather than going to the store |
| `blitnoi.sessions.strict` | `STREAMLIT_BLITNOI_SESSIONS_STRICT` | `false` | Raise, rather than warn, for a value that does not pickle |

| Error | When |
|---|---|
| `session-persist-policy` | `include` and `exclude` in one app, or either outside a run |
| `session-state-unserializable` | A value that does not pickle, with `strict` |
| `session-on-resume-context` | `on_resume` outside a run |
| `session-evict-context` | `evict` outside a run |
| `session-end-context` | `end` outside a run, or with a `url` that is not a string |
| `session-guard-context` | `guard` outside a run, or with something that is not a function |
| `session-guard-rerun` | `st.rerun()` in a guard |
| `session-backend-memory` | `evict` without a store |
| `session-ttl-invalid` | A negative `disconnectedTtl` |
| `session-backend-invalid`, `session-duration-invalid`, `session-max-state-bytes-invalid` | A wrong option, at startup |
| `cache-redis-url-missing`, `cache-namespace-missing`, `cache-signing-key-missing`, … | A store that cannot be used, as for the shared cache, naming the `blitnoi.sessions.*` options |

[`sessions_form.py`](../../examples/bn-ext/sessions_form.py) is a long form that
a reload brings back on its step, and
[`sessions_workspace.py`](../../examples/bn-ext/sessions_workspace.py) a
workspace that goes to a store and comes back after a restart.
