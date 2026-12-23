# Overload: turning new sessions away

| | |
|---|---|
| Scope | What a Blitnoï server does when it cannot keep up |
| Status | Delivered on 2026-09-16 ([Extensions](../extensions/overload.md)) |
| Date | 2026-09-16 |
| Baseline | Streamlit 1.69.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | The Streamlit release of that date, where the behavior this document reports and the evidence in it were checked |

---

## 1. The problem

Runs wait for their turn in one queue (`docs/architecture.md`, Scheduler).
Nothing bounds that queue: as users arrive, every session's interactions
wait longer, and the app becomes unusable for everyone at once. In the
ramp-up benchmark of 2026-09-14, on the `showcase` app, Blitnoï keeps its
1,000 sessions without a failure but answers in about 10 seconds at the top,
where it served 220 users well.

Streamlit does the same, only sooner: it turns nobody away either.

## 2. What the server does

**O-1. The app turns new sessions away while it is behind.** A browser that
asks for a session it does not have gets `503 Service Unavailable` with
`Retry-After: 1`, before the WebSocket is accepted.

**O-2. The sessions under way are untouched.** They keep their turn in the
queue, and a browser that comes back with the session it had, which it names
in the `streamlit` subprotocol, is let in: it is not a new user.
*2026-11-24:* it names it in the `blitnoi.session.v1`
subprotocol, Streamlit's being no longer served.

**O-3. `/_stcore/health` still answers `200`.** Deployments watch it to know
that the process lives; a server that is merely busy has not failed, and a
liveness probe must not restart it.

**O-4. The app is behind when a run has waited for its turn longer than
`blitnoi.overload.maxWait`,** or when it holds `blitnoi.overload.maxSessions`
sessions, browser connected or not. The wait of the run waiting first tells
a queue that stands from a burst that drains: it keeps growing while the
runs under way do not keep up, including while a long script holds the only
turn.

*Amended by [durable sessions](speci_issue_6602.md), FR-2:* with
`blitnoi.sessions.backend = "store"`, a session written to the store no
longer counts against `maxSessions`: it holds no memory, no run and no turn
in the queue, the three things the limit protects. A parked session, whose
state is still in the process, still counts. With the default backend, O-4
is unchanged. A browser that comes back to a session is let in as O-2
says, the session being in memory or in the store: by its ID, or by a resume
token of `blitnoi.sessions.resumeOnReload` that this process issued.
*2026-11-24:* by its ID, the option and its token being removed (6602,
FR-7).

**O-5. Nothing is turned away by default.** Both options are 0, which is
Streamlit's behavior (extensions policy, P-1 and P-2).

**O-6. `blitnoi.overload.maxWait` needs a limit on the runs.** Runs wait only
where `BLITNOI_MAX_CONCURRENT_RUNS` is not 0, which is the default: one run
at a time with the interpreter's lock, as many as the machine has cores on a
free-threaded interpreter. With no limit, no run waits, and only
`maxSessions` turns sessions away.

## 3. What the browser does

Streamlit's frontend, unchanged, handles the refusal: the WebSocket fails,
the page goes back to `PINGING_SERVER`, and it tries again after 0.5, 1, 2
then 4 seconds, at most every 4 seconds. The user sees the app connecting,
and gets in as soon as the server has room. A refused connection costs the
server a health check and a refused upgrade, both before any session exists.

## 4. What the metrics tell

With a limit set, `/_stcore/metrics` adds:

- `blitnoi_overloaded`, whether the app turns sessions away right now;
- `blitnoi_refused_sessions`, how many it has turned away.

An autoscaler can watch either to add replicas.

## 5. What this does not do

- It does not shed work of the sessions under way: every interaction of a
  user already there is served, in turn.
- It does not queue the browsers it turns away: they come back on their own,
  and the order they get in is not the order they arrived.
- It does not measure the machine, only the wait of the runs: a server whose
  memory or disk is the limit needs `maxSessions` as well.
