# Functional specification: the runtime behind a gateway

| | |
|---|---|
| Scope | What `blitnoi run` offers to a program that runs it on behalf of an organization: a gateway that routes and authenticates viewers, and a supervisor that starts, drains and stops processes |
| Status | Delivered on 2026-10-06 ([guide](../gateway.md), [Extensions](../extensions/gateway.md)), but FR-23, which the measurement of §6 turned down (D-2) |
| Date | 2026-10-06 |
| Baseline | Streamlit 1.68.0 |
| Written against | Blitnoï at `2900006` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | [8518](speci_issue_8518.md) (sign-in, the gate, `st.user`, a session that gets a new `st.user` or is closed, the `blitnoi.auth` audit log), [overload](overload.md) (turning new sessions away), [7688](speci_issue_7688.md) (orderly stop, `exitWhenIdle`), [6602](speci_issue_6602.md) (durable sessions), [9159](speci_issue_9159.md) (metrics, the JSON log), [1370](speci_issue_1370.md) (`server.port = 0`) |

---

## 1. Summary

An organization that hosts dozens of apps puts one program in front of
them: a **gateway** that signs viewers in once, routes `/sales` to one
process and `/stock` to another, and decides who may open which app; and a
**supervisor** that starts each app's process, puts idle ones to sleep,
wakes them on the next request and replaces them on a new version. That
program is not part of Blitnoï. This specification defines what the
runtime offers it, and what it expects of it (§7), so that anyone can
write one:

- **A signed identity** (§3). The gateway signs, on every request, who the
  viewer is; the runtime checks the signature with a public key and makes
  that viewer `st.user`. Unlike `server.trustedUserHeaders`, a request that
  went around the gateway cannot claim an identity, and gets no answer.
- **A control endpoint** (§4). The supervisor learns where the process
  listens, reads its state (sessions, runs, activity), drains it before a
  replacement, gives the open sessions of a viewer their new roles, and
  ends those of a viewer who lost access.
- **An audit log** (§5). The runtime writes who opened which app and when,
  in a stable format the supervisor collects from standard error, and the
  app can add its own events.
- **A faster wake** (§6). A process can import the app's libraries while
  the browser loads the page, if a measurement shows the gain.

Everything is off until an option sets it (P-2). A script sees nothing new
but `st.user`, and `bn.ext.audit` if it calls it (P-1, A-2). Tier 0 and
Tier 4: the frontend is unchanged.

## 2. Understanding the need

### 2.1 What exists

| Need of a gateway | What the runtime has today | What is missing |
|---|---|---|
| Serve the app below a path | `server.baseUrlPath` | Nothing |
| Pick a free port | `server.port = 0`, the port the system chose in `st.get_option` (1370, FR-10) | A way for the supervisor to read it, other than parsing the welcome message |
| Tell the app who the viewer is | `server.trustedUserHeaders`: a header per `st.user` key, believed as it comes | A proof that the gateway sent it; roles as a list; the viewer's address; the gate |
| Know the process is alive | `/_stcore/health`, `ok` once the server listens; 200 under overload (O-3) | Nothing |
| Know whether it is idle | `exitWhenIdle` stops it after a delay without sessions | The state itself, to decide elsewhere |
| Replace it without cutting viewers | `SIGTERM` ends sessions in order, writing them to the store when there is one | Stopping new sessions while the old ones finish |
| Withdraw a viewer's access | For the sign-ins of 8518, the recheck of its FR-20: the session is closed, or gets its new `st.user` and one rerun. For an identity a proxy gave, nothing | The same, asked from outside |
| Count the use | `/_stcore/metrics`, with `metricsToken` | Nothing |
| Know who did what | `blitnoi.auth` logs sign-ins, for the providers of 8518 only | Who opened which app, and the app's own events |

### 2.2 Why a signature

`server.trustedUserHeaders` is safe only when nothing but the proxy can
reach the port. A supervisor that hosts fifty apps on one machine runs
fifty processes on local ports, and any of the apps' code can open a
connection to another app's port with any header. With a signature, and
`required` (FR-6), a process believes only what the gateway signed, and
answers nothing else.

The key is **asymmetric** (Ed25519). The runtime holds the gateway's
public key only: an app whose code is hostile, or whose secrets leak, can
read it and still cannot sign an identity for another app. A shared HMAC
secret would give every app the power to impersonate any viewer anywhere.

### 2.3 Prior art

- **JupyterHub** starts single-user servers and hands each a token and
  the hub's API URL; the server asks the hub who a cookie belongs to.
  Blitnoï avoids that round trip: the assertion travels with the request.
- **Posit Connect** runs Shiny and Streamlit apps behind its own proxy and
  passes the user and their groups in a header
  (`RStudio-Connect-Credentials`), which the app believes because only the
  proxy reaches it: the model of `server.trustedUserHeaders`.
- **Cloudflare Access** and **Google IAP** sign a JWT per request
  (`Cf-Access-Jwt-Assertion`, `X-Goog-IAP-JWT-Assertion`) that the
  application checks with a published public key. §3 follows that model,
  which already has libraries in every language for the gateway's side.

## 3. The signed identity

### Options

| Option | Default | Meaning |
|---|---|---|
| `blitnoi.gateway.publicKey` | unset | The gateway's Ed25519 public key: a PEM `PUBLIC KEY` block when the value starts with `-----BEGIN`, otherwise the path of a file that holds one. Several blocks are all accepted, for a rotation (D-4) |
| `blitnoi.gateway.issuer` | unset | The `iss` the assertions must carry. Required with `publicKey` |
| `blitnoi.gateway.audience` | unset | The `aud` the assertions must carry: the app's identifier in the gateway, which no other app shares. Required with `publicKey` |
| `blitnoi.gateway.header` | `"X-Blitnoi-Assertion"` | The request header that carries the assertion |
| `blitnoi.gateway.required` | `true` with `publicKey`, `false` without | Refuse every request without a valid assertion |
| `blitnoi.gateway.loginUrl` | unset | Where `st.login()` sends a viewer |
| `blitnoi.gateway.logoutUrl` | unset | Where `st.logout()` sends a viewer |

A key that does not parse, `publicKey` without `issuer` or `audience`, or
`required = true` without `publicKey`, stops the server at startup.

**FR-1. The assertion.** A JSON Web Token in compact form, signed with
`EdDSA` over Ed25519. Any other `alg`, `none` included, is refused. Its
claims:

| Claim | Required | Meaning |
|---|---|---|
| `iss` | yes | Equal to `blitnoi.gateway.issuer` |
| `aud` | yes | Equal to `blitnoi.gateway.audience`, or an array that contains it |
| `iat`, `exp` | yes | Numbers of seconds since the epoch. `exp` at most 300 seconds after `iat` |
| `sub` | no | The viewer's stable identifier, a string that is not empty. Absent: an anonymous viewer |
| `preferred_username`, `name`, `email` | no | Strings |
| `roles` | no | An array of role strings, with the syntax of 8518 (1 to 64 characters among letters, digits, `-`, `_`, `.`, `:`) |
| `addr` | no | The viewer's IP address, as the gateway saw it |

- A token is accepted when its signature verifies with one of the keys,
  `iss` and `aud` match, `exp` is not past and `iat` is not in the future,
  both with 30 seconds of leeway for clocks.
- A token longer than 8,192 bytes, a claim of another type than its row
  says, a role that is not one, or an `addr` that is not an address, is
  refused as malformed: nothing of such a token is believed.
- Unknown claims, and the JOSE header's `kid` and `typ`, are ignored: each
  key is tried in turn.
- **The audience keeps an assertion in its app.** An app's code can read
  its own traffic, whatever FR-2 hides from the script; with an audience
  of its own, an assertion it captured opens no other app.

**FR-2. Every request carries one.** The gateway signs the requests it
forwards: the page, the static files, the WebSocket's upgrade, media,
uploads, components. The runtime reads the assertion where it reads an
identity today: on the upgrade, for the session, and on media and upload
requests, for the per-viewer protections of the
[HTTP surface](../security.md#the-http-surface).

- The header is removed from what the script sees: `st.context.headers`
  does not have it.
- The XSRF protection of uploads is unchanged: an assertion says who the
  viewer is, not that their page sent the request.

**FR-3. What `st.user` becomes.** With a valid assertion that has a
`sub`: `is_logged_in` True, `provider` `"gateway"`, `sub`, and those of
`preferred_username`, `name`, `email` and `roles` the token has, `roles`
sorted. Without a `sub`: `is_logged_in` False, as an anonymous viewer of
8518. `st.user.tokens` is empty. `addr` is no part of the identity: it
becomes `st.context.ip_address`, and the address `blitnoi.auth`'s
throttling counts.

**FR-4. A viewer is a `provider` and a `sub`.** Wherever the server asks
whether two identities are the same viewer, a gateway identity answers by
`"gateway"` and its `sub`, as the accounts of 8518 do (its FR-29): its
name, e-mail address and roles may change between two requests. That
covers the session a browser comes back to, in memory or in the store,
the media files shown to one viewer alone, and uploads. Without it, a
viewer whose roles changed would lose the images of the session they have
open.

**FR-5. The assertion wins.** A valid assertion replaces the identities
of the auth cookie and of `server.trustedUserHeaders` for its request. A
request whose assertion is not valid gets `401`, whatever `required`: a
forged or expired token is not an anonymous viewer. Only with
`required = false`, set on purpose during a migration, does a request
without the header fall back to the cookie and the trusted headers.

**FR-6. `required`.** Every request without a valid assertion gets `401`
and one line of text. The exceptions are the probes (`/_stcore/health`,
`/_stcore/script-health-check`, `/healthz`), `/_stcore/metrics`, which
has its own token, and `/_blitnoi/control/` (§4). A WebSocket is refused
before it is accepted. `blitnoi.auth.publicPaths` does not apply: the
gateway decides what is public, and signs an assertion without a `sub`
for it.

**FR-7. The gate, and `bn.ext.auth`.**

- A valid assertion with a `sub` opens the gate of `blitnoi.auth.required`,
  which a trusted header does not (8518, FR-24): it is proven. An
  assertion without a `sub` does not, and the gate sends its browser to
  `loginUrl`. With the gateway deciding who gets in, the gate is rarely
  needed; setting both is allowed.
- `bn.ext.auth.has_role()` and `bn.ext.auth.require()` read `st.user`, and
  work as with the other providers; `require()` sends an anonymous viewer
  where `st.login()` does (FR-9).
- `bn.ext.auth.users`, `admin_panel()` and `change_password()` manage the
  accounts of 8518's providers, and have nothing to say of the gateway's.

**FR-8. The identity of a session is that of its last connection.** The
assertion expires in minutes; the WebSocket lasts hours. While it stays
open, a session keeps the identity of its upgrade, as with `st.login`'s
cookie. When the browser reconnects (a network loss, a resume from the
store, a draining process replaced), its new upgrade carries a fresh
assertion: the same `sub` gets its session back, with the name, e-mail
address and roles the gateway now signs; another `sub`, or none, gets a
new session (FR-4). For an open connection, the gateway does not wait:
it hands the viewer's sessions their new identity (FR-17), or ends them
(FR-16).

**FR-9. Signing in and out.** With `loginUrl`, `st.login()` and
`bn.ext.auth.login()` send the browser there, with `?next=` the page's
path below the host, `server.baseUrlPath` included, and its query string:
a path, never a full URL, which the gateway checks before it follows it.
A provider name given to `st.login()` is ignored. With `logoutUrl`,
`st.logout()` ends the session and sends the browser there: the gateway
holds the sign-in, and only it can end it. Without them, both behave as
today.

**FR-10. `st.App`.** An `st.App` with routes or middleware is a Starlette
application in front of Blitnoï's server (8518, FR-29). The check applies
in that front, to the app's own routes too: it refuses what FR-5 and FR-6
refuse, forwards the header to the server, and gives the app's routes the
verified claims in `request.scope["blitnoi.gateway"]`.

**FR-11. Failures are logged and counted, not explained.** A refused
assertion logs one `warning` on the logger `blitnoi.gateway`, with the
reason (`missing`, `malformed`, `signature`, `issuer`, `audience`,
`expired`, `not-yet-valid`) and the request's path, at most once a minute
per reason. `blitnoi_gateway_refusals_total`, with the label `reason`,
counts them on `/_stcore/metrics`. The response says nothing more than
`401`. The token itself is never logged.

## 4. The control endpoint

### Options

| Option | Default | Meaning |
|---|---|---|
| `blitnoi.gateway.controlToken` | unset | The bearer token of `/_blitnoi/control/`. Sensitive: `config.toml` or the environment only, never a flag (K-3). An empty one stops the server, as an empty `metricsToken` does |
| `blitnoi.gateway.readyFile` | unset | A path where the server writes its address once it listens |

**FR-12. The ready file.** Once the server listens, it writes
`readyFile`, atomically (a temporary file beside it, renamed), with mode
`0600` where the system has modes:

```json
{"contract": 1, "pid": 41237, "address": "127.0.0.1", "port": 40517,
 "baseUrlPath": "sales", "version": "0.17.0", "streamlit_version": "1.66.0",
 "started": "2026-10-06T08:12:03Z"}
```

- `port` is the one the system chose under `server.port = 0`.
- The file holds no secret.
- The server replaces a file that is there, and removes its own when it
  exits in order. A process that was killed leaves it: the supervisor
  removes the file before it starts a process, and reads `pid` and
  `started` as those of the process it started.
- A supervisor waits for the file, then for the health check.

**FR-13. The endpoint exists only with a token.**

- It lives below `server.baseUrlPath`, as every route does. Without
  `controlToken`, `/_blitnoi/control/` answers `404`, as any path Blitnoï
  does not serve.
- With it, a request without `Authorization: Bearer <token>`, or with
  another token, gets `401`. The comparison takes the same time whatever
  the token.
- The token is its only guard, and it suffices alone: the routes are
  answered whatever the `Host` (`server.allowedHosts` lets them through,
  as it does the probes, since a supervisor calls the process by its
  address), without an assertion (FR-6), and through the gate of 8518.
- `/_stcore/health` and `/_stcore/metrics` are unchanged.

**FR-14. The routes.** All answer JSON; a body that is not what its route
expects gets `400`.

| Route | Effect |
|---|---|
| `GET /_blitnoi/control/status` | The process's state, below |
| `POST /_blitnoi/control/drain` | Turn new sessions away; `{"draining": true}` |
| `POST /_blitnoi/control/undrain` | Take new sessions again; `{"draining": false}` |
| `GET /_blitnoi/control/sessions/{id}` | Whether this process has the session: `{"session": "…", "state": "connected"}`, `"parked"` or `"evicted"`; `404` for one it does not have |
| `POST /_blitnoi/control/sessions/end` | End the sessions of a viewer (FR-16) |
| `POST /_blitnoi/control/sessions/identity` | Give the sessions of a viewer their new identity (FR-17) |
| `POST /_blitnoi/control/check` | Run the script once, for no browser, and say whether it ran (FR-24) |

`status` answers:

```json
{"contract": 1, "pid": 41237, "version": "0.17.0",
 "started": "2026-10-06T08:12:03Z", "draining": false,
 "sessions": {"connected": 3, "parked": 1, "evicted": 12},
 "runs": {"executing": 1, "waiting": 0}, "tasks": 0,
 "last_activity": "2026-10-06T09:40:51Z", "idle_seconds": 0}
```

- `sessions` counts as the metrics do: `connected` have a browser,
  `parked` wait for theirs in the process, `evicted` are in the store, and
  are there only with one ([the life of a session](../sessions.md#the-life-of-a-session)).
- `tasks` counts the [background tasks](../background-tasks.md) still
  running.
- `last_activity` is the last message received from a browser, or run
  started; before any, the start. `idle_seconds` counts from it, and is 0
  while a run or a background task executes.
- `sessions/{id}`, added on 2026-10-06 (an addition, FR-18), tells a
  supervisor that runs several processes of one app, as during a
  replacement, where a session is: its uploads, whose path names it, and
  the WebSocket that comes back to it go to the process that answers
  `connected` or `parked`. A session `evicted` is in the store, and any
  process resumes it.
- A supervisor puts a process to sleep when `connected` is 0 and
  `idle_seconds` is past its delay; whether parked sessions hold it awake
  is its policy. `exitWhenIdle` stays for a process that decides alone.

**FR-15. Draining.** A draining process answers a browser that asks for a
session it does not have as an overloaded one does (O-1): `503` and
`Retry-After: 1`, before the WebSocket is accepted. Sessions under way,
and browsers that come back to theirs, are let in (O-2). The health check
answers `200` (O-3). The refusals are not counted as overload's.

A replacement is then:

1. Start the new process, and wait for its ready file and health check.
2. Route new browsers to it, and keep on the old one those that name a
   session it has, as a load balancer's sticky cookie does.
3. Drain the old one. A browser the gateway still sent there gets `503`,
   tries again a second later, and lands on the new one.
4. Send the old one `SIGTERM` once `connected` is 0, or a deadline
   passes. The sessions it still has end in order. With a session store
   they are written there first, and their browsers resume them in the
   new process; without one, they get new sessions there.

**FR-16. Ending a viewer's sessions.** `sessions/end` takes
`{"sub": "…"}`, or `{"all": true}`, and optionally `"url"`, a path. It
answers `{"ended": n}`.

- Every session in the process whose `st.user.sub` is the one given ends,
  as a session whose sign-in ended does (8518, FR-20): its `on_end` runs,
  with `ending` `"closed"`.
- A connected browser is sent to `url`, by default the app's root: it
  comes back through the gateway, which signs the viewer's identity as it
  now is, or shows its own refusal. It is not left to reconnect to a
  gateway that would refuse its WebSocket without a word.
- A session already written to the store is not searched for: it can come
  back only through a new upgrade, which FR-8 checks.
- With `{"all": true}`, every session in the process ends, the anonymous
  ones included.

**FR-17. Updating a viewer's sessions.** `sessions/identity` takes
`{"assertion": "…"}`, a token the gateway signed for this app with the
viewer's identity as it now is, and answers `{"updated": n}`.

- The token is verified as any other (FR-1), and must have a `sub`: one
  that is not valid, or has none, gets `400` and changes nothing. Its
  `addr` is ignored.
- Every connected session whose `st.user.sub` is the token's gets the new
  `st.user`, and one rerun that keeps its widget values, as a session
  whose roles changed does in 8518 (its FR-20). A run under way is
  replaced by that rerun, as by any other. A session whose identity is
  already that one is left alone, and not counted.
- Parked sessions are left as they are: they take the identity of the
  connection that comes back (FR-8).
- **The body is an assertion, not claims, on purpose.** Only the
  gateway's key makes an identity: a control token that leaked can end
  sessions, and cannot give one a role.
- The gateway calls it when a viewer's name or roles change, on each
  process that serves an app the viewer may have open; it calls
  `sessions/end` when the viewer may no longer open the app at all.

**FR-24. Checking the script.** Added on 2026-10-06 (an addition,
FR-18), for a supervisor that replaces a version by another and wants to
know, before any viewer does, that the new one runs. `check` takes
`{"assertion": "…", "timeout": 60}`, both optional, runs the script once
in a session of its own, which no browser sees and which ends with the
run, and answers `{"ok": true}`, or `{"ok": false, "error": "…"}`.

- **The viewer is the assertion's**, verified as any other (FR-1), its
  `addr` the session's address: an app behind a gateway counts on a
  viewer who is signed in, with roles. One that is not valid gets `400`,
  and nothing runs. Without an assertion, the viewer is not signed in.
- `ok` is whether the run ended without an uncaught exception, as
  Streamlit's script health check has it: a script that stops itself, or
  asks for a rerun, ran. `error` is the exception, its type and the first
  line of its message, 500 characters at most; the traceback is in the
  log, as for any run.
- `timeout` is how many seconds the supervisor waits, from 1 to 600, 60
  by default. Past it the answer is `ok: false`; the run goes on to its
  end, and the next check waits for it. One check runs at a time, the
  script health check's among them.
- **Why not `/_stcore/script-health-check`.** It needs no assertion,
  being a probe (FR-6): once turned on, any process of the machine has
  the script run. And it runs as a viewer who is not signed in, where
  the apps of a gateway are written for one who is. `check` is behind
  the token, and exists whether or not that option is set.

**FR-18. The contract's version.** `contract` is 1. Within a version,
changes are additions: a new route, a new key in `status` or in the ready
file, a new claim. A supervisor ignores keys it does not know. A change
that removes a field or changes its meaning raises the version, and the
runtime then documents which versions it serves.

## 5. The audit log

### Options

| Option | Default | Meaning |
|---|---|---|
| `blitnoi.audit.enabled` | `false` | Write the events below on the logger `blitnoi.audit` |

**FR-19. The runtime's events.** One `info` record on `blitnoi.audit` per
event:

| `event` | When | Fields |
|---|---|---|
| `session-start` | A session's first run in the process | `user`, `username`, `address`, `page`, and `resumed`, true for a session taken back from the store |
| `session-end` | `on_end`'s moment | `user`, `username`, `reason` (`ending`'s value), `seconds` |
| `page` | A navigation to another page | `user`, `page` |
| `identity` | A session got a new `st.user` (FR-17) | `user`, `username`, `roles` |
| `control` | A route of §4 that changes something | `action` (`drain`, `undrain`, `sessions-end`, `sessions-identity`), and `sub` or `all` |

`user` is `st.user.sub`, absent for an anonymous viewer; `username` is
`preferred_username`; `address` is `st.context.ip_address`; `page` is the
URL path, as the metrics label it. Each record of a session carries its
`session_id`, as the JSON log already does. A `session-end` with the
reason `evicted` is a session that went to the store, which a
`session-start` with `resumed` may follow, in this process or another.

**FR-20. The app's events.** `bn.ext.audit.record(event, **fields)`
writes a record with the session's `user`, `username` and `session_id`,
and the fields given, which must be strings, numbers, booleans or `None`.
`event` is 1 to 64 characters among letters, digits, `-`, `_` and `.`,
and may not be one of FR-19's. Outside a session, in a background task or
a route, the record names no viewer. Without `blitnoi.audit.enabled`, the
call checks its arguments and writes nothing. On Streamlit, `bn.ext` does
not exist (A-2): a script meant for both tests `hasattr(st, "ext")`.

**FR-21. The format.**

- In the JSON log (`logFormat = "json"`), the record is a line with
  `logger` `"blitnoi.audit"`, `message` the event's name, and the key
  `audit`, an object with `event` and the fields.
- In the text format, the line follows `blitnoi.auth`'s:
  `event=session-start user=… page=/`. A value with a space, a quote or a
  control character is written as a JSON string: no value, a field of the
  app's included, can start a line of its own.
- The supervisor collects standard error, where both formats go; the
  operator's own handlers receive the records as any other.

**FR-22. `blitnoi.auth` is part of it.** Its events are not repeated on
`blitnoi.audit`: an audit trail is both loggers.

## 6. Waking fast

A supervisor that puts idle processes to sleep makes the next viewer wait
for Python to start, for Blitnoï to load, for the browser to load the
page, and for the first run to import the app's libraries, often pandas
and a charting library. The first three cannot be skipped. The imports
can overlap with them: the frontend's files are served without the
interpreter, while a thread imports.

Importing before the server listens would not help that viewer: the same
work, in the same order, with the page arriving later. It helps only a
process started ahead of its first viewer, a spare or a replacement,
which the overlap serves as well.

**Measurement first.** Before FR-23 is built, a benchmark in `bench/`
measures, on an app that imports pandas and plotly, from `blitnoi run` to
the ready file, to the health check's `ok`, and to the first page's last
element in a browser, with the frontend in the browser's cache and
without:

1. as today;
2. with the libraries imported before the server listens;
3. with the libraries imported on a thread while it starts and serves.

With the interpreter's lock, the overlap is bounded by what the server
does without it. FR-23 is delivered if variant 3 saves more than half a
second, or a fifth of the wait, over variant 1 (D-2).

**Measured on 2026-10-06** with `bench/bench_wake.py`, on the `charts`
app of the benchmarks, which imports Altair, NumPy, pandas and Plotly:
15 samples per variant, cold and warm, on an i7-14700F, the libraries'
files in the page cache ([results](../../bench/README.md#waking-an-app)).

| Variant | Health check, median | App displayed, cold | App displayed, warm |
|---|---|---|---|
| 1, as today | 0.30 s | 0.86 s | 0.88 s |
| 2, imports before listening | 0.59 s | 0.83 s | 0.86 s |
| 3, imports on a thread | 0.31 s | 0.81 s | 0.80 s |

The imports take 0.3 s, and the page loads in 0.2 s over the loopback
interface: the overlap hides 50 to 80 ms of a wait under 0.9 s, 6 to 9 %,
below both thresholds. **FR-23 is not delivered**, and `status` has no
`preloading`. It is kept below as specified, for an app whose imports
take seconds, where the measurement would be made again.

### Options

| Option | Default | Meaning |
|---|---|---|
| `blitnoi.server.preload` | `[]` | Modules to import while the server starts |

**FR-23. Preloading** (not delivered, D-2). Once the configuration is read, one thread imports
each module of `preload`, in order, while the server goes on starting,
listens and serves.

- They are libraries' module names, such as `"pandas"` or
  `"plotly.express"`: the script and its pages are never run outside a
  session.
- A run that imports a module the thread is importing waits for it, as
  Python's import lock has any two threads do. Runs already import off
  the main thread: a library that must be imported on it works no better
  in a script, and is left out of `preload`.
- A module that does not import logs one `warning` with its traceback,
  and the thread goes on with the next: the script will say the same on
  the page.
- `status` says `preloading` until the thread ends; a supervisor that
  keeps a spare process warm waits for it.
- Without the option, nothing is imported (P-2).

## 7. What the runtime expects of the gateway

The contract has two sides. A gateway that keeps to these gets what §3 to
§6 promise:

- **It signs every request it forwards** (FR-2), with an audience per app
  (FR-1), and never one assertion for several apps.
- **It replaces the assertion header** a browser sent, or removes it. A
  browser cannot sign, but one that holds a captured assertion could
  replay it until it expires.
- **It keeps the browser's `Host`, and passes the WebSocket's upgrade**,
  as any proxy must ([Deploying](../deploy.md#what-every-deployment-needs)):
  the origin check compares `Host` with `Origin`.
- **It does not route `/_blitnoi/control/` from browsers**, nor
  `/_stcore/metrics`. The tokens hold if it does.
- **It keeps a browser on the process that has its session** while that
  process lives, and tries again on `503` (FR-15).
- **Its clock is set**: the leeway is 30 seconds (FR-1).
- **The supervisor keeps each app's files to their app**: the public key
  may be read by all, the control token, the store's signing key and the
  ready file by their app's process and the supervisor alone.

## 8. What the runtime does not do

- **SAML, Kerberos, LDAP for the gateway, or group lookup.** The gateway
  signs in; the runtime believes its signature.
- **Starting, sleeping and waking processes**, building their Python
  environments, or deploying from Git: the supervisor's job.
- **Quotas of memory or CPU**: cgroups or the container's limits. The
  metrics already report the process's memory and CPU.
- **Rights per app or per group**: the gateway refuses a viewer before the
  request reaches the process. Within an app, `st.user.roles` and
  `bn.ext.auth.has_role` decide, as with the other providers.
- **Unix sockets.** `server.address = "unix://…"` is refused, as on
  Streamlit 1.66 (D-3).
- **Fetching keys.** The keys come from the configuration, never from a
  URL (D-4).

## 9. Implementation notes

- **Where the check happens.** In Rust, in a new module
  `crates/blitnoi-server/src/gateway.rs`, as a middleware before the
  router, beside the gate's (`auth::gate`) and after the host check. With
  a valid assertion the server builds the identity itself, and the runner
  is not asked (`user_info`, `request_user_info`): a refused request, and
  an accepted one, cost no turn of the interpreter. Without the header and
  with `required = false`, the runner is asked as today.
- **Verifying.** `ring`, already in the lock file through `rustls`,
  verifies Ed25519 (`ring::signature::ED25519`); `blitnoi-server` takes
  it as a direct dependency, and no crate is added to the tree. The key
  of a PEM `PUBLIC KEY` block is the 32 bytes after a fixed prefix of 12,
  and the token is three base64url parts and two JSON objects, for
  `base64` and `serde_json`, which the crate has.
- **Verifying on every request** costs an Ed25519 verification, tens of
  microseconds. A gateway signs one assertion per viewer and app and
  reuses it until shortly before it expires, so the server remembers the
  claims of the tokens it verified, by a digest, until their `exp`, as
  the gate remembers identities (`IdentityCache`); a static file then
  costs a digest and a lookup.
- **The same viewer** (FR-4): `script::same_viewer` and
  `script::viewer_key`, and `_sessions._same_viewer` in Python, compare
  `provider` and `sub` for the identities that carry `_sign_in`. A
  gateway identity joins them, by that key or by its provider.
- **The header's removal** (FR-2) is one more name `ws::client_context`
  leaves out, as it does the forwarded address.
- **Draining** is one more reason for the refusal of `ws.rs`, where
  `app.admit()` fails, with a counter of its own.
- **`sessions/end`** uses what 8518's recheck uses: the sessions and
  their identities (`auth_viewer_sessions`), and `close_session`, which
  sends the browser to a URL with Streamlit's `AuthRedirect` message.
  Parked sessions end as after `disconnectedTtl`.
- **`sessions/identity`** verifies its token with the function of the
  requests, finds the sessions the same way, and calls `set_viewer`,
  which replaces the session's identity and asks for one rerun.
- **The control routes** join the probes of the host check
  (`HostCheck::probes`), by prefix, and the gate's open paths.
- **`st.App`** (FR-10): the front calls the same verification, exposed to
  Python by `blitnoi-py`, where it calls `_auth.has_identity` for the
  gate.
- **`last_activity`** is an atomic timestamp the WebSocket's reader and
  the scheduler update; `status` reads the counters the metrics already
  keep, and `task_stats()` for the tasks.
- **The options** live in two new sections, `gateway` and `audit` (K-1).
  The list of K-1 gets them.
- **A control token without a key.** The control endpoint does not need
  the identity: a supervisor of apps that keep their own sign-in sets
  `controlToken` alone, and requests are not checked for an assertion.
- **Draining's refusals** are counted apart from overload's, as
  `blitnoi_sessions_drained_total`.
- **The audit records of the control endpoint** go through the runner
  (`ScriptRunner::audit`), so that they reach the operator's Python
  handlers as the others do.
- **Order.** §3 first, with FR-12 to FR-14: an example gateway works with
  them. Then draining and the two `sessions` routes, the audit log, and §6 after its
  measurement.

## 10. Testing

- **Rust integration tests** (`crates/blitnoi-server/tests/`), with a key
  pair made in the test:
  - a valid assertion makes the identity, and each failure of FR-1
    (signature, `alg`, `iss`, `aud`, `exp`, `iat`, leeway, size, a claim's
    type) is refused, logged once and counted;
  - an assertion for another audience is refused;
  - `required` refuses a WebSocket, a media request, an upload and a
    static file, and lets the probes and the control endpoint through;
  - an invalid assertion is refused with `required = false`, and a
    request without one falls back;
  - the control routes answer `404` without a token, `401` with a wrong
    one, and `200` with `server.allowedHosts` set and another `Host`;
  - drain answers `503` to a new browser and lets a returning one in.
- **Python tests**:
  - `st.user` and `st.context.ip_address` from an assertion, and its
    header absent from `st.context.headers`;
  - a reconnection with the same `sub` and other roles keeps its session
    and has the new roles, one with another `sub` gets a new session;
  - a media file shown to a viewer is still served to them after their
    roles changed (FR-4);
  - the gate (FR-7), `st.login`, `st.logout` and `bn.ext.auth.require`
    with the URLs (FR-9);
  - `sessions/end` runs `on_end` and sends the browser to the URL;
  - `sessions/identity` gives a connected session its new roles in one
    rerun that keeps a widget's value, leaves another viewer's session
    alone, and refuses a token without a `sub`, for another audience, or
    expired;
  - `check` runs the script as the assertion's viewer, and as one who is
    not signed in without it; says which exception a run ended with, a
    package that is missing and a script that does not compile among
    them; counts a script that stops itself as run; gives up after its
    `timeout` and runs again after; leaves no session;
  - the audit records in both formats, a value with a newline in the
    text one, and `bn.ext.audit.record` silent without the option;
  - an `st.App` route refused without an assertion, and given the claims
    with one.
- **Preloading**: none, FR-23 not being delivered; `bench/bench_wake.py`
  is its measurement.
- **Parity**: with no option set, the parity suite passes unchanged (P-2).
- **An example gateway**, in `examples/gateway/`: a short Python program
  (Starlette and PyJWT) that signs a fixed identity, proxies one app,
  drains it, and changes a viewer's roles or ends their sessions on
  demand. It is the
  documentation's walkthrough and the end-to-end test's fixture; it is not
  a product.

## 11. Decisions

Taken on 2026-10-06, on the four questions the first draft left open.

- **D-1. An open session gets its viewer's new identity, in contract 1
  (FR-17).** First deferred, on the belief that it needed a rerun from
  outside the session to be built; 8518's recheck already has one
  (`set_viewer`), so the route costs its checks and its tests, and spares
  a viewer whose roles change the loss of their widget values.
  `sessions/end` (FR-16) stays for a viewer who lost access. What is
  still left out is a session that asks the gateway by itself, at an
  interval: the runtime makes no outgoing request (D-4), and the gateway
  knows when a role changes.
- **D-2. Waking fast is measured first, then answered by importing
  libraries, not the script (§6).** It is the one question a viewer
  feels, and the cold start, not the load, is what hosting many idle
  apps costs. FR-23 is delivered only if the measurement of §6 shows the
  gain. Running the script itself outside a session is rejected: it would
  run app code with no `st.user`, no session and no page to show errors
  on. *Measured the same day (§6): 50 to 80 ms of 0.9 s. FR-23 is not
  delivered.*
- **D-3. No Unix socket.** `server.port = 0` and the ready file (FR-12)
  answer the allocation of ports, and the signature (§3) answers who may
  reach a process, which was the socket's other merit. A socket would be
  code for Unix alone, and a difference from Streamlit, for nothing new.
- **D-4. No key fetched from a URL.** The runtime makes no outgoing
  request for its identity. A process woken by a request must not wait
  on the gateway, nor fail to start when the gateway is unwell. Rotation
  needs nothing more than FR-1: the supervisor, which writes each app's
  configuration, lists the old key and the new one, replaces the
  processes by draining them (FR-15), then removes the old key.
