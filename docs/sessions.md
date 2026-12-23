# Durable sessions

A guide to sessions that outlive a disconnection, a reload of the page and a
restart of the server. The options and the API are in
[Extensions](extensions/durable-sessions.md), and the design is in the
[specification](specs/speci_issue_6602.md).

In short: a session whose browser went away waits for it for
`blitnoi.sessions.disconnectedTtl`. With `blitnoi.sessions.backend = "store"`,
it goes to a store after `evictAfter` and leaves the process's memory; the
browser that comes back gets it back, from memory or from the store, in this
process, in another replica, or after a restart. A reloaded page comes back
to it too, with no option set: the TTL is then Streamlit's
`server.disconnectedSessionTTL`, 120 seconds, and there is no store.

## The life of a session

| State | Where its state is | What ends it |
|---|---|---|
| **Connected** | The process | Its browser goes away: it is parked |
| **Parked** | The process, without a browser; no script runs | Its browser comes back, the TTL runs out, or, with a store, `evictAfter` passes |
| **Evicted** | The store, signed; the process keeps nothing but its ID | Its browser comes back and it resumes, or the TTL runs out |
| **Resumed** | The process again, with the same ID | As a connected session |

- **Coming back.** The frontend names its session when it reconnects:
  after a network loss, a sleeping laptop, or a restart of the server, it
  gets the same session, from memory or from the store. A reloaded page
  keeps that name in its tab, and comes back the same way (see
  [Reloads and tabs](#reloads-and-tabs)).
- **The first run after a resume from the store** is a rerun that keeps the
  widget values, as after `st.rerun()`: no widget callback runs.
  `bn.ext.sessions.resumed` is True in it, and the `on_resume` callbacks run as
  it reaches them. A session taken back from memory continues without a run.
- **Too late.** A browser that comes back after the TTL, or to a server
  that restarted without a store, gets a new session, as on Streamlit: the
  server answers its handshake with 401, and the page starts a new session
  without naming the old one. So does a browser whose resume the server
  refuses (see [Metrics](#metrics)). The new session's `Hello` names the
  one the page gave up, and `bn.ext.sessions.expired` and
  `blitnoi.sessions.expiredNotice` tell the viewer in its first run
  ([Expired sessions](extensions/expired-sessions.md)).
- **A run under way** when the browser left is stopped at its next command,
  as it always was; the session goes to the store once it has stopped. What
  resumes is the state as the last run left it, and the script runs again
  from the top: a script is never checkpointed.
- **Stopping the server** writes every session to the store before ending
  them, the connected ones as the parked ones: after a rolling restart,
  browsers reconnect to the new process and find their sessions.
- **The TTL** counts from the disconnection. An entry in Redis expires with it;
  one in a bucket or a directory carries its expiry, and a server deletes the
  expired ones when it starts, then every ten minutes or so. A script that is
  still stopping or a slow store does not postpone expiration.

Each process writes at most four disconnected sessions to the store at
once, limiting the memory used by simultaneous snapshots. A reconnect
waits for an ongoing write to finish before restoring the session. If the
connection times out during restoration, the restored session waits in
memory for another connection and follows the usual eviction policy.

## The start and the end

`bn.ext.sessions.on_start` runs a function once per session, in its first
run, and `bn.ext.sessions.on_end` runs one when the session leaves the
process ([Session hooks](extensions/session-hooks.md)). The first sees the
run as the script does; the second sees `st.session_state`, `st.context`
and `st.user`, and shows nothing. `bn.ext.sessions.ending` tells it why:
`"closed"`, `"evicted"` or `"shutdown"`. Before an eviction, what `on_end`
writes to `st.session_state` travels with the session, and the session
starts again when it resumes.

An app that signs its viewers in and out itself ends the session at the
sign-out with `bn.ext.sessions.end()`, rather than clearing it:

```python
if bn.button("Sign out"):
    bn.ext.sessions.end()  # the browser goes to the home page, in a new session
```

`st.session_state.clear()` empties the state, but, as in Streamlit, the
widgets the page shows keep their values and send them again: their
callbacks then run, in a state that no longer has their keys. And a
reload takes the session back, page included.
`end(url)` closes the connection, runs `on_end` with `ending` set to
`"closed"`, drops the session, which no reload can take back, and sends the
browser to `url`, the app's home page by default.

Such an app checks at the top of its script that the viewer may still act:
the account is active, the session has not expired. A widget's callback
runs before the script, though, so an account disabled meanwhile still
gets one action per open session. `bn.ext.sessions.guard` runs a function
before the callbacks of every interaction; `end()` there ends the session
before any callback runs:

```python
@bn.ext.sessions.guard
def still_allowed() -> None:
    if not account_active(bn.session_state.get("username")):
        bn.ext.sessions.end()
```

Two things need no hook. `SIGTERM` and `Ctrl-C` end the sessions in
order, waiting for the running scripts and writing them to the store when
there is one. `disconnectedTtl = 0` ends a session the moment its tab
closes. And `blitnoi.server.exitWhenIdle` stops a server that has had no
session for that many seconds, which is what a desktop bundle wants.

## What travels, and what does not

| Travels | Does not travel |
|---|---|
| Widget values, keyed or not | `st.cache_resource` objects: rebuild them, they are per process |
| Entries of `st.session_state` that pickle | Entries `exclude` names, and those that do not pickle |
| The page of a multipage app | A run under way, and what it drew |
| `st.query_params` | Clicks, chat messages and other events, which last one run |
| The viewer's identity, which the resume checks | `st.connection` objects, open files, sockets |
| The messages of a submitted form | Uploads, but in a resume in the process that has them on disk |

A value that does not pickle is left behind, with one warning naming its
key; with `blitnoi.sessions.strict`, the session stays in memory instead, and
`bn.ext.sessions.evict()` raises `session-state-unserializable`. A state
larger than `blitnoi.sessions.maxStateBytes` (32 MiB) ends the session, with
a warning naming its size: a truncated state would resume into an app that
cannot tell what is missing.
The same limit applies when reading stored state, including its size after
decompression. An entry exceeding the current limit is refused. Identity,
app version and frontend build are checked before decompressing or
unpickling the state.

Rebuild what did not travel once, in `on_resume`, or better, with
`st.cache_resource`, which every session shares:

```python
import blitnoi as bn


@bn.cache_resource
def connect():
    return make_connection()  # one per process, for every session


bn.ext.sessions.exclude("cursor", "model")


@bn.ext.sessions.on_resume
def rebuild() -> None:
    bn.session_state.cursor = connect().cursor()
    bn.session_state.model = load_model(bn.session_state.model_name)
```

`on_resume` runs when the first run after a resume reaches it, which, at the
top of the script, is before anything else of that run. An exception in it
shows in the app as an error of the script does. `include(*keys)` is the
opposite policy, for an app whose state is mostly scratch: only those keys
travel. Widgets without a key are named by no key, and travel either way.

## Patterns

### A long form

A form that takes twenty minutes to fill must not be lost to a reload or a
flaky connection:

```toml
[blitnoi.sessions]
disconnectedTtl = 7200
```

No store is needed: the session waits in memory for two hours, and a
reloaded page takes it back, with every field showing what was typed. See
[`sessions_form.py`](../examples/bn-ext/sessions_form.py).

### A laptop that sleeps

A dashboard left open overnight comes back in the morning to its filters:

```toml
[blitnoi.sessions]
disconnectedTtl = 86400
backend = "store"
evictAfter = 300
```

After five minutes, the sleeping tab costs the process nothing: its state is
in the store until the laptop wakes up.

### A rolling restart

Replicas behind a load balancer, which a deployment replaces one by one:

```toml
[blitnoi.sessions]
backend = "store"               # the cache's Redis, namespace and key
disconnectedTtl = 3600
evictAfter = 60
```

A replica that stops writes its sessions to the store; their browsers
reconnect to another replica, which resumes them. Sticky sessions stay
recommended, since uploads and media files live on the replica that served
them, but losing the affinity no longer empties the app.

## Reloads and tabs

The frontend keeps, in the tab's `sessionStorage`, the session's ID, the
tab's own ID and a ticket: a random token of 256 bits the server gave the
session, which authorizes taking it back. The entry is per tab and per
app path: two apps served from one host, each below its path, keep one
each. No cookie is set.

- **A reloaded page** presents the ticket and takes its session back, from
  memory or from the store, and shows the saved page, with every widget
  showing its value, before any run.
- **A duplicated tab** copies the `sessionStorage` entry, but not the
  session: a tab holds a lock on its identity while it is open, and a tab
  that cannot take it starts a session of its own. Only the tab that was
  reloaded, or that came back, resumes.
- **Another address**, another page or query string loaded in the tab, and
  the page a sign-in or sign-out returns to, start a new session that runs
  that address, as in Streamlit.
- **A browser without Web Locks** gives up resuming on reload: each load
  starts a new session.

## Deploying

- **The store** is Redis (`redis://`, `rediss://`, `unix://`), a bucket
  (`s3://`), a directory (`file://`, which must exist) or the process's
  memory (`memory://`, for tests). `blitnoi.sessions.storeUrl` names it; empty,
  the sessions use the cache's store, `blitnoi.cache.redisUrl` or
  `blitnoi.cache.objectStoreUrl`. A session's checkpoint is two kinds of
  entries: a small head, at `blitnoi:<namespace>:session-v1-head:<id>` in
  Redis and `blitnoi/<namespace>/session-v1-head/<id>` in a bucket, which
  names the session's owner and its latest data; and the data, at
  `session-v1-data:<uuid>` (`session-v1-data/<uuid>`), written once and
  never changed. Entries an earlier release wrote at `session:<id>` are no
  longer read: they expire, and a bucket's sweep deletes them.
- **The namespace and the signing key** are the cache's unless
  `blitnoi.sessions.namespace` and `blitnoi.sessions.signingKey` are set: every
  replica of an app needs the same ones. A key has at least 32 characters,
  and `"new,old"` rotates it, as for the [shared cache](shared-cache.md).
- **A store that fails.** One unreachable at startup is logged, not fatal, and
  a session that cannot be read starts anew. But a session needs its lease in
  the store, which proves that no other replica runs it. While the store does
  not answer, a new connection is closed with the code 1013, and the browser
  tries again, later each time; a connected session goes on, and renews its
  lease every 5 seconds until it ends, 30 to 40 seconds after the outage began.
  Past that, it stops with `ownership_lost`. The server logs an outage once,
  and its end.
- **Several replicas.** Session state resumes anywhere; uploads and media
  files do not, so keep session affinity for them, as a performance rather
  than a correctness requirement.
- **Redis ACLs:** a user limited to the namespace's keys needs `+ping
  +get +strlen +set +del +publish +eval +evalsha +script|load` on
  `~blitnoi:<namespace>:*`, and the channel `blitnoi:<namespace>`.

## Security

- **The store holds session state.** Whatever a session keeps in
  `st.session_state`, the store has, readable by whoever can read the store.
  Protect it as a database: Redis ACLs and TLS, a bucket's permissions and
  encryption.
- **Entries are signed** with HMAC-SHA256 over their format, key, times,
  header and bytes, and checked before anything is unpickled: an entry
  someone changed is never unpickled, the session starts anew, and
  `blitnoi_session_resumes_refused{reason="signature"}` counts it. Whoever can write to the store and has the signing key
  can run code in the app; keep the key secret.
- **The viewer is checked before the state is read**: with `st.login` or
  trusted user headers, another viewer gets a new session.
  Managed password and LDAP accounts match by `provider` and `sub`, so
  updated names and roles do not lose their state. The resumed connection
  uses the current identity and roles; other identities must match in full.
- **The ticket is a bearer token**: random, never logged, never in a URL,
  and compared in constant time. It sits in the tab's `sessionStorage`, which
  a script of the page can read: an app that runs scripts from other origins
  in its page exposes it to them. Neither the session's ID nor the tab's
  authorizes a resume without it.

## Testing

`AppTest.resume()` runs the script as the first run after a resume, with the
session's state put through what a store keeps, in memory:

```python
from blitnoi.testing.v1 import AppTest

at = AppTest.from_file("app.py").run()
at.text_input(key="name").input("Ada").run()
at.resume()
assert at.text_input(key="name").value == "Ada"
assert at.session_state.conn == "rebuilt"  # on_resume ran
```

## The checkpoint

A durable session's checkpoint is the replicated page itself: a reload or a
restart shows the saved page, its widget values and its media before any
run, and interactions wait for the rebuilt runtime. Ownership of a session
is a lease in the store with a fence; a replica that loses it stops writing.
[The session protocol](session-protocol.md) describes the budgets, the
metrics and the deployment.

## Metrics

With a store, `/_stcore/metrics` adds:

| Family | Type | What |
|---|---|---|
| `blitnoi_sessions_parked` | gauge | Sessions waiting in memory for their browser |
| `blitnoi_sessions_evicted` | gauge | Sessions this process wrote to the store and dropped |
| `blitnoi_session_evictions` | counter | Sessions written to the store |
| `blitnoi_session_resumes` | counter | Sessions resumed from the store, by `source`: `store` |
| `blitnoi_session_store_bytes` | counter | Bytes of checkpoints `written` and `read` |
| `blitnoi_session_resumes_refused` | counter | Resumes refused, by `reason` (below) |
| `blitnoi_sessions_too_large` | counter | Sessions ended rather than evicted, their checkpoint larger than `maxStateBytes` |

A resume refused answers the handshake with 401, and the browser starts a
new session. The reasons:

- `identity`: another viewer's session.
- `version`, `incompatible_checkpoint`: a checkpoint another version of the
  app, or another build of the frontend, saved.
- `possession_required`: the browser lacks the session's ticket or tab.
- `signature`, `invalid`, `invalid_checkpoint`, `invalid_session`: an
  entry whose signature does not match, or that cannot be read.
- `too_large`: an entry larger than `maxStateBytes`.
- `ownership_busy`, `ownership_conflict`, `ownership_expired`: another
  process holds the session, or took it meanwhile.
- `checkpoint_unavailable`, `store_unavailable`, `signing_key_required`,
  `unavailable`: the store, its key or the checkpoint's data could not be
  had.

A session the store no longer has, expired or never written, is not
counted. Evictions and resumes are not logged one by one; with the
counters above, `blitnoi_protocol_checkpoints_total` and
`blitnoi_protocol_restores_total` count them
([The session protocol](session-protocol.md#metrics)).
