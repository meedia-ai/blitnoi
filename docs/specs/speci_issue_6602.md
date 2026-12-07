# Functional specification: sessions that outlive a disconnection, a reload and a restart

| | |
|---|---|
| Source request | [streamlit/streamlit#6602](https://github.com/streamlit/streamlit/issues/6602), "Long-lived session support (memory reduction)" |
| Related requests | [#8901](https://github.com/streamlit/streamlit/issues/8901) (reconnect instead of creating a session, closed), [#11012](https://github.com/streamlit/streamlit/issues/11012) (preserve session state in a file, a database or local storage), [#10041](https://github.com/streamlit/streamlit/issues/10041) (browser session API), [#9031](https://github.com/streamlit/streamlit/issues/9031) (restarted sessions), [#8545](https://github.com/streamlit/streamlit/issues/8545) (end a session when the tab closes), [#4173](https://github.com/streamlit/streamlit/issues/4173) (uploads and session affinity), [#13773](https://github.com/streamlit/streamlit/issues/13773) (state between replicas), [#6510](https://github.com/streamlit/streamlit/issues/6510) (memory of a long-running app), the [Solara](https://solara.dev/documentation/advanced/understanding/solara-server) kernel cull timeout and its Redis state persistence |
| Status | Delivered on 2026-09-18, the four steps ([Extensions](../extensions/durable-sessions.md), [guide](../sessions.md)); §10 records how the delivery reads the open points. *Amended on 2026-11-24:* 0.25.0 removed `resumeOnReload` and the resume cookie (FR-7); a reload resumes through the session protocol's tab identity ([S-32](session_protocol.md)). *Amended later on 2026-11-24:* 0.25.0 also removed the entries of Streamlit's protocol and `resumeAcrossVersions`; a session goes to the store as the session protocol's checkpoint ([S-25](session_protocol.md)), and resumes through it only (FR-3, FR-9) |
| Date | 2026-09-17 |
| Baseline | Streamlit 1.68.0 |
| Written against | Streamlit 1.64.0, and Blitnoï at `3ad3b3c` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | [5849](speci_issue_5849.md) (the storage layer, signed values, namespaces), [10067](speci_issue_10067.md) (reruns driven by the server), [10827](speci_issue_10827.md) (uploads that do not live in a process) |

---

## 1. Summary

A Streamlit session is a Python object in one process. It dies when the
browser goes away for more than a couple of minutes, when the page is
reloaded, when the process restarts, and when the load balancer sends the
browser to another replica. Everything in `st.session_state` dies with it,
and until then it costs memory whether or not anyone is looking.

Solara took the other road: a virtual kernel outlives its WebSocket for a
configurable time (24 hours by default), a cookie lets the browser find it
again, and Redis holds the state so that a restarted worker can serve a
client that never noticed. That is the difference between an app a team
tolerates and an app people leave open.

Blitnoï adds, as an extension:

- **A configurable life for a disconnected session.** The server already
  parks a session for 120 seconds and reconnects it (§2.4);
  `blitnoi.sessions.disconnectedTtl` sets that time, from seconds to days.
- **Eviction to a store.** With `blitnoi.sessions.backend = "store"`, a
  parked session's state is written to Redis or to a bucket and dropped from
  memory, signed as 5849 signs cache entries. Memory then follows the number
  of *connected* sessions, not the number of open tabs (#6602).
- **Resume.** A browser that comes back with the same session identity gets
  its widget values, its `st.session_state`, its page and its query
  parameters, and the script runs again from there — in the same process,
  in another replica, or after a restart.
- **Resume across a reload**, with `blitnoi.sessions.resumeOnReload`: the
  browser keeps its session identity in a cookie, so that F5 no longer
  empties the app (#10041, #11012). *Amended on 2026-11-24:* without an
  option or a cookie since 0.25.0: the session protocol's frontend keeps
  the identity in the tab (FR-7).
- **`bn.ext.sessions`**: what travels, what does not, and a callback that
  rebuilds what could not travel.

A script that sets none of these options keeps today's behavior exactly.

---

## 2. Understanding the need

### 2.1 Demand signals

Counted on 2026-09-17.

- **#6602**, opened 2023-04-29 by jakubxy08, 40 👍, labelled
  `area:performance`: "Steadily increasing memory consumption for
  long-running applications", and, as the preferred solution, "reduce memory
  usage and add support for long-lived sessions". vdonato replied on
  2024-02-03 that a leak fixed in #8068 might help; Kogia-sima answered two
  days later that a nightly still grew. No design for long-lived sessions
  has been published since.
- **#8901**, "Reconnect to existing sessions instead of creating new upon
  unclean websocket close", opened 2024-06-14 by vjr, 21 👍, labelled
  `status:confirmed` and `priority:P3`, **closed on 2026-07-31**. Its
  analysis names the cause in `websocket_session_manager.py`: a session that
  the server still believes connected cannot be restored, so a new one is
  created and the state is lost.
- **#11012**, opened 2025-04-02 by jrieke, 16 👍: "Add a mechanism to
  preserve widget state or anything in `st.session_state` across sessions,
  e.g. by putting it into a local file, or a small database that we run
  alongside the Streamlit app, or an external database, or localstorage",
  with "close the tab, come back to it later, and pick up where you left
  off" as the common case, and a wish that it be "extensible, so that
  experienced devs can configure their own places".
- **#10041**, opened 2024-12-18 by link89, 21 👍: a browser session API, so
  that developers "can keep user state after refreshing or reopen
  browsers"; it observes that "the effort of providing a API to write
  cookies has been pending for years" (see [5105](speci_issue_5105.md)).
- **#9031**, 11 👍, from a deployment that restarts sessions at random, with
  "10-15 GB of data in the session state and hours-long computations"; the
  team saves state by hand and loses whatever came after the last save.
- **#8545**, 15 👍, wants the opposite end: a session that *ends* when the
  tab closes, because today it lingers and costs memory. Both requests are
  about the same missing control: how long a session lives without a
  browser.
- **#4173**, 42 👍, shows what session affinity costs when it is missing:
  an upload reaches a replica that does not hold the session, and fails
  with HTTP 400.
- **#13773**, lukasmasuch, 2026-02-02, on state between replicas: "at the
  moment, this isn't possible."
- **Solara** keeps a disconnected virtual kernel for
  `SOLARA_KERNEL_CULL_TIMEOUT`, 24 hours by default, identifies the browser
  with a `solara-session-id` cookie, and offers Redis-backed state
  persistence so that "a fresh worker can restore reactive variables and
  clients remount without a refresh dialog". Its documentation presents
  sticky sessions as a constraint its persistence removes.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **Analyst** who leaves a dashboard open on a laptop that sleeps | Coming back to the page finds the work, not an empty app. |
| **App developer** of a long form or a wizard | A reload, or a flaky connection, does not lose what was typed. |
| **Operator** paying for memory | A tab nobody looks at costs a store entry, not a process's heap (#6602). |
| **Operator** of several replicas | A rolling restart does not empty everyone's app; sticky sessions become an optimization, not a requirement. |
| **Security reviewer** | A resumed session belongs to the same person, and state from a store cannot run code. |

### 2.3 Needs derived from the discussion

- **N1. Choose how long a disconnected session lives**, from zero (#8545)
  to days (#6602).
- **N2. Memory proportional to connected sessions**, not to open tabs.
- **N3. Survive a reload** of the page (#10041, #11012).
- **N4. Survive a restart** of the process, and a move to another replica
  (#9031, #13773).
- **N5. Say what may travel**: a connection or a model cannot be pickled,
  and a 10 GB frame should not be (#9031).
- **N6. Rebuild what did not travel**, once, before the first run.
- **N7. The same person.** A resumed session is not a way into someone
  else's state.
- **N8. Nothing changes** for a deployment that does not ask for it.

### 2.4 What Streamlit 1.64 and Blitnoï do today

**Streamlit 1.64.0**:

- `WebsocketSessionManager` keeps a disconnected session in a
  `MemorySessionStorage` (`streamlit/runtime/memory_session_storage.py`),
  whose defaults are `ttl_seconds = 2 * 60` and `maxsize = 128`, and which
  its own comment calls "chosen arbitrarily for now". A
  browser that reconnects with the same id within two minutes gets its state
  back — unless the server still believes the session connected, which is
  #8901.
- The session id travels in the WebSocket subprotocol. The page holds it in
  memory: a reload starts a new session.
- Nothing is written outside the process. A restart, or another replica,
  loses everything.
- `st.App(lifespan=...)` runs code when the server starts and stops. There
  is no hook per session (#7688).

**Blitnoï today**:

- `crates/blitnoi-server/src/session.rs` parks a disconnected session for
  `DISCONNECTED_SESSION_TTL`, a constant of 120 seconds
  (`session.rs:44`), and its timer is cancelled on reconnect or eviction
  (`session.rs:182`). `reconnect()` takes a parked session back, or takes
  over a still-connected one (`session.rs:496`), which is #8901's bug, fixed
  by construction.
- `crates/blitnoi-server/src/ws.rs` reads the existing session id from
  subprotocol element 2 (`ws.rs:69`) and, when there is one, skips the
  overload refusal (`ws.rs:73`, [overload](overload.md)).
- Sessions are counted in `/_stcore/metrics`, with `reconnects` among the
  events (`session.rs:311`).
- The storage layer of 5849 (OpenDAL, the `redis` crate, signed values,
  namespaces) is built, and 10067 already reruns a session from the server.

Everything this specification needs, except the store format and the browser
identity, is therefore a change of two constants and one code path.

---

## 3. Goals and non-goals

### Goals

- **G1.** `blitnoi.sessions.disconnectedTtl`: how long a session waits for
  its browser (N1).
- **G2.** Eviction of a parked session's state to a store, and its resume
  from there (N2, N4).
- **G3.** Resume across a page reload, behind an option (N3).
- **G4.** `bn.ext.sessions`: control over what travels, and a callback to
  rebuild what does not (N5, N6).
- **G5.** A resumed session belongs to the same person (N7).
- **G6.** Every valid Streamlit 1.64 script behaves exactly as on Streamlit
  when no option is set (P-1, P-2).

### Non-goals

- **Resuming a running script.** A session evicted while a script runs is
  resumed at its widget values, and the script runs again from the top, as
  after `st.rerun()`. Checkpointing a script is not in scope.
- **Moving `st.cache_resource` objects.** They are per process by design; an
  app rebuilds them (FR-6).
- **Removing session affinity for uploads and media.** Those still need the
  browser's requests on the replica that holds the session, until
  [10827](speci_issue_10827.md) serves them from a store (C-5).
- **A consent banner** for the resume cookie (§9, Q4). *2026-11-24:* there
  is no resume cookie since 0.25.0 (FR-7).
- **Shared state between sessions**: that is [10067](speci_issue_10067.md).
- **Persisting to the browser** (`localStorage`): that is
  [5105](speci_issue_5105.md); this specification persists on the server and
  keeps only an identifier in the browser.

---

## 4. Functional requirements

### 4.1 How long a session lives

**FR-1. `blitnoi.sessions.disconnectedTtl`** replaces the 120-second
constant. A session whose browser is gone is *parked* for that long; when it
expires, it ends exactly as a session ends today.

- `0` ends a disconnected session at once (#8545).
- The value may be hours or days (Solara's default is 24 hours).
- A parked session runs no script and receives no rerun; reruns owed to it
  (10067 FR-5) are delivered once, when it resumes.

**FR-2. Parked sessions and overload.** [Overload](overload.md)'s rule O-4
counts against `blitnoi.overload.maxSessions` every session the app holds,
"browser connected or not". A TTL of hours would then turn visitors away on
behalf of tabs nobody has open.

This specification amends O-4: **an evicted session (FR-3) no longer counts**,
because it holds no memory, no run and no turn in the queue — the three
things `maxSessions` exists to protect. A parked session still counts, as
O-4 says, since its state is in the process. The amendment applies only when
`blitnoi.sessions.backend` is `"store"`; with the default backend, O-4 is
unchanged, and `overload.md` records the amendment beside O-4.

### 4.2 Eviction and resume

**FR-3. `blitnoi.sessions.backend`.**

| Value | Where a parked session's state lives |
|---|---|
| `"memory"` (default) | The process, as today. The session dies with the process. |
| `"store"` | Written to the store after `blitnoi.sessions.evictAfter`, then dropped from memory. |

With `"store"`, the entry is signed and, if it is worth it, compressed;
5849's rules on signing, namespaces and credentials apply unchanged
(FR-10). The key is `blitnoi:<namespace>:session:<session id>`.
*Amended on 2026-11-24:* 0.25.0 writes and reads the session protocol's
checkpoints only: a head at `session-v1-head:<session id>`, which names the
owner, its fence and the latest data, and data at
`session-v1-data:<uuid>`, written once ([S-25](session_protocol.md)).
Entries at `session:<session id>`, and resuming one by the session ID
alone, without the protocol's ticket, are removed; leftovers expire.

**FR-4. What travels.**

| Travels | Does not travel |
|---|---|
| Widget values, as `st.session_state` holds them | Objects of `st.cache_resource` |
| Picklable entries of `st.session_state` | Entries excluded by the app (FR-5), and unpicklable ones |
| The current page of a multipage app | A running script, and its output so far |
| `st.query_params` | Open files, sockets and handles |
| The identity `st.user` reports | Uploaded files, unless they are on disk (904) or in a store (10827) |
| Fragment state and form state | `st.connection` objects |

- An entry that cannot be pickled is left behind, with one warning naming
  the key, unless `blitnoi.sessions.strict` is set, which raises
  `session-state-unserializable` at eviction instead.
- The total is capped by `blitnoi.sessions.maxStateBytes`. Above it, the
  session is not evicted but ended, with one warning (§9, Q3).

**FR-5. `bn.ext.sessions`.**

```python
import blitnoi as bn

bn.ext.sessions.exclude("conn", "model")  # never written to the store


@bn.ext.sessions.on_resume
def rebuild() -> None:  # runs once, before the first run
    bn.session_state.conn = connect()
```

| Member | Meaning |
|---|---|
| `bn.ext.sessions.exclude(*keys)` | Those keys of `st.session_state` never travel. Idempotent; called at the top of a script. |
| `bn.ext.sessions.include(*keys)` | The opposite policy: only those keys travel. `include` and `exclude` in the same app raise `session-persist-policy`. |
| `bn.ext.sessions.on_resume(fn)` | Registers `fn`, run once when a session is resumed from a store, before the first run of that session, with `st.session_state` already restored. A decorator, or a call. |
| `bn.ext.sessions.resumed` | `True` during the first run after a resume from a store, `False` otherwise. |
| `bn.ext.sessions.evict()` | Writes the session to the store now and disconnects it, for an app that knows the user is leaving. |

**FR-6. What a resume does.** In order:

1. The server finds the entry, checks its signature, and refuses it if it
   fails (FR-10).
2. It checks the identity (FR-9).
3. It restores `st.session_state`, the widget values, the page and the query
   parameters.
4. It runs the `on_resume` callbacks, in the order they were registered;
   an exception there ends the session with the app's error handler, as a
   script error does.
5. It runs the script, as a rerun that keeps widget values does, without
   calling widget callbacks.

The browser is told nothing new: it receives the run it would receive after
any rerun.

### 4.3 Resume across a reload

**FR-7. `blitnoi.sessions.resumeOnReload`** (default `false`). When it is
set, Blitnoï gives the browser a cookie holding the session identity, and a
reloaded page resumes its session instead of starting one.

- The cookie is named `blitnoi_session`, and is `HttpOnly`, `SameSite=Lax`,
  `Path=/`, and `Secure` whenever the page is served over HTTPS.
  *Amended on 2026-10-06:* its path is the app's `server.baseUrlPath`,
  `/` without one, as the auth cookie's is. With `Path=/`, two apps
  served from one host, each below its path, overwrote each other's
  cookie, and a reload of one started a session anew.
- Its value is not the session id: it is a random *resume token* of at least
  128 bits, which the server maps to the session. The session id stays where
  Streamlit puts it, so nothing that reads a session id changes meaning.
- The token's lifetime is `disconnectedTtl`, refreshed while the session
  lives.
- A token that names no session, or a session whose identity no longer
  matches (FR-9), starts a new session silently.
- The cookie is set on the HTTP response that serves the page, so no
  frontend change is needed: this is Tier 0 on the server plus a
  `Set-Cookie` header (C-4).

*Amended on 2026-11-24:* 0.25.0 removed `resumeOnReload` and the
`blitnoi_session` cookie with Streamlit's protocol, which they served
([session protocol](session_protocol.md), R-4). Setting the option stops the
server with an error. A reload resumes without an option: the session
protocol's frontend keeps the session's ID, its tab's and a random ticket of
256 bits in the tab's `sessionStorage`, per app path, and presents them on
reload (S-21, S-32). The cookie's name stays reserved for browser storage
([5105](speci_issue_5105.md)), since browsers may still send one an earlier
release set.

**FR-8. Several tabs.** Two tabs of the same browser share the cookie but
not the session: the second tab that connects with a token already in use by
a live connection starts a new session, and gets its own token. Only a tab
that reloads, or comes back, resumes.
*Amended on 2026-11-24:* without the cookie, a duplicated tab copies the
`sessionStorage` entry but not the session: a tab holds a Web Lock on its
identity while it is open, and one that cannot take it starts its own
session (S-32).

### 4.4 Identity

**FR-9.** A resume is refused, and a new session is started, when:

- authentication is configured (`st.login`, or trusted user headers) and the
  identity now presented differs from the one recorded in the entry.
  Managed password and LDAP sign-ins compare `provider` and `sub`, as
  in-memory reconnection does; mutable names, roles and sign-in tokens do
  not identify another account. Other identities compare in full;
- the entry was written by an app whose script path or config fingerprint
  differs (a redeployment that changed the app), unless
  `blitnoi.sessions.resumeAcrossVersions` is set;
- the entry's signature fails, or it cannot be decoded.

Each refusal is logged once, at `info`, with the reason and no state.

*Amended on 2026-11-24:* 0.25.0 removed `resumeAcrossVersions`: setting it
stops the server with an error. A checkpoint resumes only in the app's
version and the frontend build that saved it, and only for the browser
that holds the session's ticket and tab. A refused resume answers the
handshake with 401, and the page starts a new session. Refusals are no
longer logged one by one: `blitnoi_session_resumes_refused` counts them by
reason ([guide](../sessions.md#metrics)).

### 4.5 Security

**FR-10.**

- Entries are signed and verified before unpickling, with 5849 FR-19's
  rules: a mismatch is never unpickled and reads as absent.
- The resume token is a bearer credential: it is random, `HttpOnly`,
  never logged, never put in a URL, and rotated at each resume.
  *2026-11-24:* the session protocol's ticket replaces it (FR-7): random,
  never logged, never in a URL, kept in the tab's `sessionStorage`.
- Credentials and signing keys follow 5849 FR-20 and FR-21.
- The documentation states plainly that with `backend = "store"` the app's
  session state leaves the process, and that the store must be trusted and
  access-controlled like a database (D-5).

### 4.6 Configuration

**FR-11.** In a `[blitnoi.sessions]` table (K-1), set like Streamlit's
options (K-3), not scriptable (K-4).

| Option | Environment variable | Type | Default | Meaning |
|---|---|---|---|---|
| `blitnoi.sessions.disconnectedTtl` | `STREAMLIT_BLITNOI_SESSIONS_DISCONNECTED_TTL` | `float`, seconds | `120.0` | How long a session waits for its browser (FR-1). |
| `blitnoi.sessions.backend` | `STREAMLIT_BLITNOI_SESSIONS_BACKEND` | `str` | `"memory"` | `"memory"` or `"store"` (FR-3). |
| `blitnoi.sessions.evictAfter` | `STREAMLIT_BLITNOI_SESSIONS_EVICT_AFTER` | `float`, seconds | `0.0` | How long a parked session stays in memory before it is written and dropped. |
| `blitnoi.sessions.storeUrl` | `STREAMLIT_BLITNOI_SESSIONS_STORE_URL` | `str`, *sensitive* | `""` | As 5849's `blitnoi.cache.redisUrl` and 10827's storage URLs; empty means the cache's store. |
| `blitnoi.sessions.namespace` | `STREAMLIT_BLITNOI_SESSIONS_NAMESPACE` | `str` | `""` | Empty means `blitnoi.cache.namespace`. |
| `blitnoi.sessions.signingKey` | `STREAMLIT_BLITNOI_SESSIONS_SIGNING_KEY` | `str`, *sensitive* | `""` | Empty means `blitnoi.cache.signingKey`. |
| `blitnoi.sessions.maxStateBytes` | `STREAMLIT_BLITNOI_SESSIONS_MAX_STATE_BYTES` | `int` | `33554432` | Above this, a session is ended rather than evicted (FR-4). |
| `blitnoi.sessions.strict` | `STREAMLIT_BLITNOI_SESSIONS_STRICT` | `bool` | `false` | Raise instead of warning on an unpicklable entry (FR-4). |
| `blitnoi.sessions.resumeOnReload` | `STREAMLIT_BLITNOI_SESSIONS_RESUME_ON_RELOAD` | `bool` | `false` | The resume cookie (FR-7). Removed on 2026-11-24: setting it stops the server. |
| `blitnoi.sessions.resumeAcrossVersions` | `STREAMLIT_BLITNOI_SESSIONS_RESUME_ACROSS_VERSIONS` | `bool` | `false` | Resume an entry written by another version of the app (FR-9). Removed on 2026-11-24: setting it stops the server. |

### 4.7 Validation and errors

**FR-12.** Invalid use raises `StreamlitAPIException` with a stable
`error_id` (A-9).

| Condition | Message | `error_id` |
|---|---|---|
| `include` and `exclude` in one app | ``Use either sessions.include() or sessions.exclude(), not both.`` | `session-persist-policy` |
| An unpicklable entry with `strict` | ``st.session_state["<key>"] cannot be persisted: <error>. Exclude it with bn.ext.sessions.exclude("<key>").`` | `session-state-unserializable` |
| `backend = "store"` without a store | the messages of 5849 FR-23, naming the `blitnoi.sessions.*` options | as 5849 |
| `on_resume` called outside a script run | ``bn.ext.sessions.on_resume() must be called from the app script.`` | `session-on-resume-context` |
| A negative TTL | ``blitnoi.sessions.disconnectedTtl must be zero or positive.`` | `session-ttl-invalid` |

### 4.8 Interaction with existing behavior

**FR-13.**

- **Overload.** A reconnecting browser is still admitted when the server is
  refusing new sessions (`ws.rs:73`); a resume from a store is a
  reconnection for that rule.
- **Shared state (10067).** A rerun owed to a parked session is kept and
  delivered once at resume, coalesced with the others.
- **Uploads (904, 10827).** Files written to disk are removed when the
  session ends, not when it is parked. Files in a store survive a resume
  anywhere; files on disk survive only a resume in the same process, and
  `st.file_uploader` reports them as missing otherwise (§9, Q5).
- **`AppTest`.** `bn.ext.sessions` records the policy and runs `on_resume`
  when the test asks for it with `AppTest.resume()`; nothing is written.
- **`st.cache_resource`.** Unchanged, and still the place for connections
  and models (FR-4).
- **Metrics.** `/_stcore/metrics` gains parked, evicted and resumed session
  counts, bytes written and read, and refused resumes by reason — only once
  the feature is used.
- **Logging.** One `info` line per eviction and per resume, with the session
  id and the size, at most once per session.
  *2026-11-24:* with checkpoints, the metrics count evictions and resumes,
  and a session ended for its size is logged at `warning`; there is no
  line per eviction or resume.

---

## 5. Compatibility requirements

- **C-1. Inert until used** (P-2). With the defaults, `disconnectedTtl` is
  today's 120 seconds, nothing is written anywhere, no cookie is set, and
  the protobufs, logs and `index.html` are those of today.
- **C-2. Ambient** (P-3). Setting `disconnectedTtl` or `backend` changes the
  environment without the script asking. The observable differences are
  listed in FR-4 and FR-13 and each has a parity scenario; every one is
  switched off by returning the options to their defaults.
- **C-3. Portability** (A-7). On Streamlit, `bn.ext.sessions` raises
  `AttributeError`; a script that only reads `bn.ext.sessions.resumed`
  guards it with `hasattr`.
- **C-4. Frontend: Tier 0.** The server sets a cookie on the response it
  already sends and resumes on the WebSocket subprotocol the frontend
  already sends. No style, component or patch is needed. What the browser
  holds across a reload is a cookie, not frontend state, which is why this
  stays Tier 0 (§9, Q1).
- **C-5. Several replicas.** With a store, session state resumes anywhere;
  uploads and media still need the requests of a live session on its own
  replica, so session affinity remains recommended and becomes recoverable
  rather than required (D-4).
- **C-6. Convergence** (A-5). If Streamlit ships session persistence
  (#11012), Blitnoï takes its names and semantics at the baseline upgrade and
  keeps `bn.ext.sessions` as an alias for one minor release.

---

## 6. Documentation requirements

- **D-1.** A "Durable sessions" section of `docs/extensions.md`: the life of
  a session, the four options that matter, and what travels.
- **D-2.** A page `docs/sessions.md`, as `docs/shared-state.md` does for
  10067: the parked/evicted/resumed states, `on_resume`, and the patterns
  for a long form, a laptop that sleeps and a rolling restart.
- **D-3.** What cannot travel, and how to rebuild it: `st.cache_resource`
  for connections and models, `exclude` for the rest.
- **D-4.** Deploying: stores, namespaces, signing keys, and why affinity
  stays recommended for uploads and media.
- **D-5.** Security: the store holds session state, the cookie is a bearer
  token, and both need the care a database and a session cookie need.
- **D-6.** [Overload](overload.md) records FR-2's amendment to O-4 beside the
  rule itself, so that the two documents cannot drift.

---

## 7. Delivery (non-normative)

### 7.1 Server side

- `DISCONNECTED_SESSION_TTL` becomes an option read into
  `SessionsBuilder::with_disconnected_session_ttl`, which already exists
  (`session.rs:380`).
- A parked entry gains a second timer, `evictAfter`, whose expiry serializes
  the session and replaces the parked entry with a store handle.
- `reconnect()` gains a third case beside "parked" and "connected": "in the
  store", which reads, verifies and rebuilds the session.
- The resume token: a map from token to session id, held with the sessions
  and written to the store beside the session. *2026-11-24:* removed with
  the cookie (FR-7).

### 7.2 Python

- Serializing a session's state reuses 5849's hasher and signer, entry by
  entry, so that one unpicklable value does not lose the others.
- `bn.ext.sessions` records the include/exclude policy and the `on_resume`
  callbacks per app, and the runner calls them before the first run of a
  resumed session.

### 7.3 Suggested delivery order

1. **`disconnectedTtl`** alone (FR-1, FR-2): one option, immediate value for
   #8545 and for laptops that sleep, no store.
2. **Eviction and resume in one process** (FR-3 to FR-6, FR-10): the store
   format, signing, and the policy API.
3. **The resume cookie** (FR-7 to FR-9); removed on 2026-11-24 (FR-7).
4. **Replicas and restarts** (FR-13, C-5), with metrics and documentation.

---

## 8. Acceptance criteria

- **AC-1. Inert.** With the defaults, the parity tests and
  `compat/run_e2e.py` give today's results, no cookie is set, and nothing is
  written to any store.
- **AC-2. TTL.** With `disconnectedTtl = 3600`, a browser that disconnects
  and returns 30 minutes later finds its widget values and
  `st.session_state`. With `disconnectedTtl = 0`, it finds a new session.
- **AC-3. Memory.** With `backend = "store"` and `evictAfter = 0`, 1,000
  sessions that disconnect release their state: the process's resident size
  returns to within 10 % of its value before they connected, and the store
  holds 1,000 entries.
- **AC-4. Resume.** A session evicted to the store resumes with its
  `st.session_state`, page and query parameters; `bn.ext.sessions.resumed`
  is `True` in exactly one run.
- **AC-5. Excluded and unpicklable.** An excluded key and an unpicklable
  value are absent after a resume, one warning each is logged, and
  `on_resume` rebuilt them.
- **AC-6. Reload.** With `resumeOnReload`, F5 keeps the app's state; the
  cookie is `HttpOnly` and `SameSite=Lax`, and its value is not the session
  id. Without the option, F5 gives a new session, as today.
  *2026-11-24:* F5 keeps the app's state with no option and no cookie
  (FR-7).
- **AC-7. Two tabs.** A second tab opened from the same browser gets its own
  session and its own token; neither tab disturbs the other.
- **AC-8. Restart and replicas.** The server is stopped and started: a
  browser resumes. Replicas R1 and R2 share a store: a session evicted on R1
  resumes on R2.
- **AC-9. Identity.** A resume token presented after a different `st.login`
  identity starts a new session, and the entry is not read.
  *2026-11-24:* the same holds for the session protocol's ticket (FR-7).
- **AC-10. Tampering.** An entry replaced in the store by a pickle whose
  `__reduce__` creates a file is never unpickled: the session starts fresh
  and one warning is logged.
- **AC-11. Overload.** With the server refusing new sessions, a resume is
  still admitted, and a parked session does not count against occupancy once
  evicted.
- **AC-12. Errors.** Each row of FR-12 gives its message and `error_id`.

---

## 9. Open questions

- **Q1. Where the browser keeps its identity.** A cookie (FR-7) needs no
  frontend change and can be `HttpOnly`; `sessionStorage` would scope the
  resume to one tab, which is what #10041's author expected, but it needs a
  Tier 3 patch.
  - **Recommendation:** the cookie, with FR-8's rule for several tabs.
    Revisit if apps ask for per-tab resume.
- **Q2. Eviction while a script runs.** Park and wait, or stop the script
  and evict?
  - **Recommendation:** wait for the run to end, then evict; a run rarely
    outlives `evictAfter` plus the TTL, and stopping a run to save memory
    loses work that the resume cannot replay.
- **Q3. A session too large to evict** (FR-4): end it, evict a truncated
  state, or keep it in memory?
  - **Recommendation:** end it, with a warning naming the size and the
    option. A truncated state resumes into an app that cannot tell what is
    missing.
- **Q4. Consent.** The resume cookie is strictly necessary to the function
  the app asked for, so most readings of the ePrivacy directive exempt it;
  #10041 proposed a `gdpr_consent` flag anyway.
  - **Recommendation:** document it as strictly necessary, name it clearly,
    and leave consent to the deployment. No banner (a non-goal).
  - *2026-11-24:* moot since 0.25.0, which sets no resume cookie (FR-7).
- **Q5. Uploads on disk across a resume** (FR-13): keep the files for the
  TTL, or report them missing?
  - **Recommendation:** keep them for the TTL in the same process, and
    report them missing after a resume elsewhere, until 10827's store is
    configured. Measure what that costs on disk before choosing a default.
- **Q6. A session that is never resumed.** The store entry expires with the
  TTL; who deletes it if the process that wrote it is gone?
  - **Recommendation:** write the TTL into the entry (Redis `EXPIRE`, a
    bucket's lifecycle rule), and sweep on startup for stores that have
    neither.

## 10. Delivery notes

What the delivery of 2026-09-18 settled where this specification left room.

- **The TTL** (FR-1). The 120 seconds of §2.4 were already Streamlit's
  `server.disconnectedSessionTTL`, which Blitnoï read. `disconnectedTtl`
  wins when it is set; unset, Streamlit's option applies, so an app
  configured for Streamlit keeps its TTL.
- **Where the cookie is set** (FR-7, C-4). On the response to the page's
  WebSocket handshake, rather than on the response that serves `index.html`:
  only the handshake knows which session the token names, and it is an HTTP
  response of the page like the other. Browsers store the cookies of that
  response; the browser tests check it with Chromium. The frontend is
  unchanged. A token is issued at each connection, which is FR-10's rotation,
  and it is a browser session cookie, without `Max-Age` or `Expires`:
  `disconnectedTtl` starts at disconnection, so it cannot be the browser's
  deadline for a cookie issued while the session is connected. The server
  expires the token with the session. The token is 256 random bits,
  hexadecimal. The ASGI proxy forwards the handshake's `Set-Cookie` headers.
- **Two tabs** (FR-8). A reloaded page and a second tab look the same to the
  server: both present the token of a connected session. The page a reload
  replaces closes its connection within milliseconds, so the server waits
  up to one second for the session to leave its connection; a second tab's
  session does not, and the tab starts one of its own. The cookie then names
  the latest tab's session: after a second tab opened, a reload of the first
  starts anew (Q1 keeps the cookie).
- **Tokens in the store** are kept under `session-token:<SHA-256 of the
  token>`, signed, with the TTL, and used up when read, so that a page
  reloaded after a restart or on another replica finds its session, and
  whoever reads the store cannot present a token.
- **The entry** (FR-3, FR-10). A header, then a JSON object that says whose
  it is (the viewer, the app's fingerprint, the page), then the pickled
  state, compressed with zlib when that saves a tenth of it. The signature,
  HMAC-SHA256 with 5849's keys, covers the format, the key, the times, the
  flags, the header and the bytes; nothing is unpickled before it is checked,
  and the viewer and the app are checked before the state is (AC-9). Each
  value is pickled on its own, as §7.2 says. A resume claims the entry: it
  is deleted, so that no other replica resumes it too, and written again
  when the session leaves.
  *2026-11-24:* removed in 0.25.0. The session protocol's checkpoint
  replaces it: a signed head with a lease and a fence, claimed by
  compare-and-swap, and immutable data (FR-3).
- **The app's version** (FR-9) is the SHA-256 of the main script's path, its
  source and Blitnoï's version.
- **`on_resume`** (FR-5, FR-6). A callback exists only once the script that
  defines it runs, which, after a restart, is the resumed session's first
  run: a callback runs when that run reaches `on_resume`, once, with
  `st.session_state` restored. Called at the top of the script, as FR-5
  says, it runs before anything else of that run.
- **What the browser is sent.** A reloaded page starts with no widget
  values: the first run after a resume, from the store or from memory,
  sends each widget its value (`set_value`), as a value set through
  `st.session_state` is sent.
- **The page and the query parameters** (FR-6). The browser's own win: a
  page that reconnects names both. When a resumed session's browser names
  neither, the session's page runs, and its query parameters come back into
  the address.
- **Stopping the server** (AC-8) writes every session to the store before
  ending them, the connected ones too, within ten seconds, so that a
  rolling restart loses none: the frontend reconnects with the session's
  ID and resumes on the next process.
- **Q2.** The session goes to the store once its run has stopped: the run is
  interrupted when the browser leaves, as before, and the eviction waits for
  it, looking again every 100 ms.
- **Q3.** A state larger than `maxStateBytes` ends the session, with one
  warning naming its size and the option, and `blitnoi_sessions_too_large`.
- **Q5.** A session evicted keeps its uploads on disk until it expires, for a
  resume in the same process; a resume elsewhere does not find them.
- **Q6.** Redis expires an entry with `PX`; an entry in a bucket or a
  directory carries its expiry, and a server that starts deletes the expired
  ones in the background.
- **Streamlit's limit of 128 parked sessions** stays; past it, with a store,
  the oldest goes to the store at once instead of ending.
- **`include`** leaves out every key it does not name, but widgets without a
  key, which no key names.
- **Errors** (FR-12). Added for cases the table did not list:
  `session-backend-invalid`, `session-duration-invalid` and
  `session-max-state-bytes-invalid` at startup; `session-evict-context` and
  `session-backend-memory` for `evict()` outside a run or without a store.
  The store's own errors are 5849's identifiers, with messages naming the
  `blitnoi.sessions.*` options.
- **Memory** (AC-3), measured by `bench/bench_durable_sessions.py` with
  1,000 sessions of 64 KiB: the process holds 67 MiB before they connect and
  220 MiB while they are; once they are in the store, 163 MiB, where ending
  them without a store leaves 151 MiB, and `PYTHONMALLOC=malloc` 118 MiB.
  AC-3's "within 10 %" is not met, and cannot be by the store: every
  session's objects are freed, and what stays is the allocators' own
  (pymalloc's arenas, glibc's heap). The delivery gives glibc's back with
  `malloc_trim` once a burst of evictions is over, which took the figure
  from 390 MiB to 163. [The benchmark's notes](../../bench/README.md) have
  the details.
- **Metrics** (FR-13): `blitnoi_sessions_parked`, `blitnoi_sessions_evicted`,
  `blitnoi_session_evictions`, `blitnoi_session_resumes` by `source`,
  `blitnoi_session_store_bytes` by `direction`,
  `blitnoi_session_resumes_refused` by `reason`, and
  `blitnoi_sessions_too_large`, with a store or the resume cookie.
  *2026-11-24:* with a store only, since the cookie is removed (FR-7);
  `blitnoi_session_resumes{source="memory"}`, which only the cookie fed,
  is no longer emitted.

---

## Appendix A. Evidence

- streamlit/streamlit, counted on 2026-09-17:
  - #6602, jakubxy08, 2023-04-29, open, 40 👍, 2 comments, labels
    `type:enhancement` and `area:performance`; vdonato 2024-02-03,
    Kogia-sima 2024-02-05;
  - #8901, vjr, 2024-06-14, closed 2026-07-31, 21 👍, 14 comments, labels
    `status:confirmed`, `priority:P3`, `area:server`; its analysis of
    `connect_session()` in `websocket_session_manager.py`;
  - #11012, jrieke, 2025-04-02, open, 16 👍, 5 comments; #10041, link89,
    2024-12-18, open, 21 👍; #9031, andrew-weisman, 2024-07-03, open,
    11 👍, 8 comments; #8545, Anna050689, 2024-04-19, open, 15 👍,
    7 comments; #4173, open, 42 👍; #13773, lukasmasuch, 2026-02-02;
    #6510 and #7989 (memory of long-running apps).
- Streamlit 1.64.0, as installed: `streamlit/runtime/memory_session_storage.py`
  (`maxsize: int = 128`, `ttl_seconds: int = 2 * 60`, and the comment "The
  defaults for maxsize and ttl are chosen arbitrarily for now");
  `streamlit/runtime/context.py` (`st.context` is read-only).
- Solara: `documentation/advanced/understanding/solara-server` — virtual
  kernels kept for `SOLARA_KERNEL_CULL_TIMEOUT`, 24 hours by default; the
  `solara-session-id` cookie; Redis state persistence and its effect on
  sticky sessions; `/readyz` and `/resourcez`.
- Blitnoï at `3ad3b3c`: `crates/blitnoi-server/src/session.rs`
  (`DISCONNECTED_SESSION_TTL` line 44, `Disconnected::expires_at` line 169,
  `with_disconnected_session_ttl` line 380, `reconnect` line 496,
  `record_connect`/`reconnects` lines 326–331);
  `crates/blitnoi-server/src/ws.rs` (`subprotocol(&headers, 2)` line 69, the
  overload exemption line 73, `TAKEOVER_TIMEOUT` line 162).

## Appendix B. Glossary

- **Parked session:** a session whose browser is gone, kept in memory until
  its TTL expires (FR-1).
- **Evicted session:** a parked session whose state was written to a store
  and dropped from memory (FR-3).
- **Resume:** rebuilding a session from a store or from a parked entry, for
  a browser that presents its identity (FR-6).
- **Resume token:** the random value the `blitnoi_session` cookie carries,
  which names a session without being its id (FR-7). Removed on
  2026-11-24; the session protocol's ticket has its role.
