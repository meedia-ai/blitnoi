# Architecture

## Why a new runtime

Streamlit made it very easy to build data apps in Python. Its programming model
is simple: a script that reruns from top to bottom on every interaction. That
simplicity won it a large community.

The runtime behind that model has limits once an app has to serve real traffic:

- **Memory per session.** Each connected user gets a script runner thread,
  session state, and a copy of the rendered element tree, all held as Python
  objects. Memory grows linearly with users, and the constant factor is large.
- **Python everywhere.** The HTTP server, WebSocket handling, protobuf
  serialization, delta computation, static file serving and caching all run in
  Python, under the GIL, competing with user code for the same CPU.
- **Concurrency ceiling.** A single process saturates at a modest number of
  active sessions. Scaling out means running more full Python processes behind
  sticky load balancing.
- **Behavior under load.** When the event loop is busy, every session slows
  down together, including the ones that are just idle on an open WebSocket.

Blitnoï keeps the part people love, which is the API and the look, and rebuilds
the part that limits them, which is the runtime.

## Design principles

1. **Source-level compatibility first.** Replacing `streamlit` with `blitnoi` in
   the import must be enough. If an app works on Streamlit and not on Blitnoï,
   that is a bug.
2. **Same rendering technology.** Blitnoï serves Streamlit's React-based
   frontend, built from its sources, with its element and widget components
   untouched; the elements are Streamlit's protobuf messages. Charts,
   tables, themes and custom components render exactly as they do on
   Streamlit, pixel for pixel. What carries them between the browser and
   the server is Blitnoï's [session protocol](session-protocol.md).
3. **Python runs only user code.** Networking, sessions, serialization, diffing,
   caching and static assets live in Rust. The Python interpreter spends its
   time on the user's script and nothing else.
4. **Pay for activity, not for connections.** An idle session should cost a few
   kilobytes and no CPU. Resources are spent when a script actually reruns.
5. **Degrade gracefully.** Under overload, Blitnoï queues, sheds and applies
   backpressure per session instead of slowing every user down.

## Overview

```
Browser: Streamlit's frontend built from its sources (React, protobuf)
   │  HTTP: page, assets, payloads   WebSocket: commands ▲ updates
   ▼                                                     │
blitnoi-server (Rust: tokio, axum)
   ├─ static assets ── frontend served from memory, ETags, cache headers
   ├─ /_blitnoi/session ── origin checks, the session protocol, one session
   │                       per tab
   └─ sessions ── run loop per session: coalesces reruns, streams deltas as
      │           they are produced, makes a script wait for a slow browser
      │  ScriptRunner, in-process
      ▼
blitnoi-py (Rust + Python, PyO3)
   └─ runs the script with the embedded interpreter; each st.* call checks its
      arguments in Python and builds its protobuf element in Rust
```

## Components

- **HTTP and WebSocket layer** (`blitnoi-server`). Built on `tokio` and `axum`.
  It serves the frontend from memory, with precomputed content types, ETags and
  Streamlit's cache headers, and compressed with Brotli or gzip for the
  browsers that accept it: each text file is compressed once, in the
  background, as the server starts (the page's own files first, then the chunks
  loaded on demand; about 2 s of one core for the whole bundle, 10 MiB of
  memory), which divides the scripts a first visit downloads by four, from its
  very first visitor. Once compressed, a file named after its content is kept
  compressed only, and the encoders' memory goes back to the system: the 26 MiB
  of the bundle as it is would wait for requests without `Accept-Encoding`, the
  first of which, if one comes, has its file decompressed and kept. It answers
  the `/_stcore` endpoints the frontend queries, the health checks and metrics,
  the endpoints of `st.login`, and the files of custom components. The
  `/_blitnoi/session` WebSocket checks the origin, speaks the [session
  protocol](session-protocol.md), and reserves only 4 KiB per idle connection;
  a handshake without the `blitnoi.session.v1` subprotocol is refused with 400.
  Streamlit's protocol is not served: `/_stcore/stream` answers 404, rather
  than the app's page. Blitnoï frames these connections itself
  (`ws_deflate.rs`): tungstenite, which axum's WebSocket runs on, copies each
  message into a buffer it never gives back, so that a connection kept the size
  of the largest message it ever sent, and it has no extension. A large message
  is written from the bytes the session holds, without a copy, and a connection
  that sent nothing between two pings lets go of its buffers. A browser that
  offers permessage-deflate gets it (`server.enableWebsocketCompression`, on by
  default, though by that default not for a browser on the server's own
  machine). The server keeps its compression context across messages, which
  divides a dashboard's WebSocket traffic by three, for 311 KiB more per
  connection while it is active; the browser's messages start afresh. The
  writer of a connection gathers a run's output into few writes, and is woken
  for what cannot wait only, the end of the run first, not for each element.
- **Metrics** (`blitnoi-server`). Filtered scrapes query only the providers
  needed by the requested families. Scalar session metrics do not copy
  past viewers' labels. Memory measurements are shared for five seconds;
  their blocking worker owns the refresh lock and publishes its result even
  when the initiating request is cancelled, so another scrape does not
  start a duplicate measurement. Collection and grouping run off Tokio's
  async workers. A runner provider panic leaves uploads and media statistics
  available, and the next measurement can refresh after the cache expires.
- **Sessions** (`blitnoi-server`). Each connection gets a session with its own
  run loop. A rerun requested while the script runs stops it at its next
  command, reruns requested meanwhile collapse into one, and the messages of a
  run go through a bounded queue, already encoded, so that a slow browser holds
  back its own script and nobody else's. The server keeps each session's page:
  a rerun sends what changed, and a reference for each element it kept.
  `AppTest` drives a session that no browser sees, whose runs are those of
  `blitnoi run`, and so does Streamlit's agent API (`agent.rs`): the server
  registers its routes and reads their bodies, the Python side
  (`blitnoi._agent`, ported from Streamlit) checks each request, reruns the
  session as a browser would, waits on the server until its run chain is over,
  and builds the snapshot from the messages the session buffered, whose deltas
  carry each command's description (`ForwardMsgMetadata.agent_props`) in the
  sessions of the API only. Each disconnected session owns its expiration task.
  Reconnecting or evicting it cancels that task, so reconnect churn does not
  accumulate timers until the retention period ends. The deadline starts when
  the session disconnects and is checked on reconnect even if cleanup has not
  run yet. A failed takeover rechecks the viewer before retrieving a session
  that was parked meanwhile. With a store, a parked session is written to it
  after a while and dropped from memory, and a browser that comes back, here,
  on another replica or after a restart, resumes it with the same ID ([durable
  sessions](sessions.md)).
- **Scheduler** (`blitnoi-server`). While the interpreter has its lock, one
  script runs at a time and the others wait their turn, in the order they
  were asked for: runs that execute together would only take turns with the
  lock, each turn costing a thread switch. A run that waits on something
  else, such as the network, a sleep or a slow browser, uses no CPU, and
  lets the next run go; once it works again, it counts again, and the next
  runs wait until fewer than the limit count. A run that waits on another
  thread, as for a lock another run holds, keeps its turn: another run
  would only wait as well. A free-threaded interpreter runs as many at once
  as the process has cores. `BLITNOI_MAX_CONCURRENT_RUNS` sets the number, 0
  for any. Under overload, the server turns new browsers away rather than
  slow every session down: with `blitnoi.overload.maxWait` or
  `maxSessions` set, a browser asking for a new session gets HTTP 503 while
  a run waits for its turn too long, or while the server holds as many
  sessions as it may, and the frontend comes back on its own; the
  sessions under way keep their turn (`docs/specs/overload.md`).
  A cancelled run leaves the queue immediately, including when replaced by
  a newer rerun or abandoned on disconnect. It no longer contributes to
  overload or delays the next live run. An ordered map keeps arrival order
  while allowing cancellation anywhere in the queue without a linear scan.
  Script threads are reused for up to five minutes of inactivity. They wait
  for work without periodic polling; dropping the pool wakes every idle
  thread, and workers finish accepted jobs before exiting. If the OS cannot
  create a thread, the rejected job is removed immediately. A thread creation
  failure or runner panic ends the run with an error dialog, so the browser
  can request another run and no incomplete snapshot is published.
- **Script runner** (`blitnoi-py`). Runs the script with the embedded Python
  interpreter, on a thread of its own, the way Streamlit does: as `__main__`,
  with its directory on `sys.path`. What a run leaves, its module's cycles
  first, is collected after it, as `runner.postScriptGC` asks, off the
  run's thread and over a heap frozen with `gc.freeze()`, in tens of
  microseconds rather than the 17 to 30 ms a collection of the loaded
  libraries takes (`_post_run_gc.py`). Runs of several sessions go on at once:
  `sys.modules["__main__"]` gives each thread the module of its own run, and
  the directory leaves `sys.path` when the last run that needs it ends. The
  runner works with the free-threaded interpreter too (Python 3.15t), where
  runs of several sessions execute in parallel. The server does not depend
  on Python: it talks to the runner through the `ScriptRunner` trait.
- **Python API** (`python/blitnoi`). A thin layer with the same signatures and
  argument checks as `streamlit`. Each command hands its arguments to a native
  function that builds the protobuf element in Rust, then a `DeltaGenerator`
  sends it to its place on the page, which Streamlit's cursor rules give. No
  protobuf exists in Python, but for `AppTest`, the exports and the agent API,
  which read the messages of a run with modules generated from the same
  `.proto` files.
- **Delta engine** (`blitnoi-delta`). It keeps a versioned copy of each
  session's page, and sends the browser what a run changed, or a snapshot
  of the page to a browser that lags behind.
- **Storage** (`blitnoi-storage`, `blitnoi-cache`). Object storage and shared
  backends use a dedicated Tokio runtime. A synchronous call from another
  runtime first polls there with the storage runtime entered; immediately
  ready operations need no temporary thread. Pending operations keep their
  pinned future and wait on a scoped helper thread, also from a current-thread
  runtime or a `LocalSet`. Async server code should use async store methods
  or `spawn_blocking`, since the synchronous API still blocks its caller.
  Shared-state subscription timeouts include waiting for another reader's
  lock; timing out leaves the next message available.
- **Protocol** (`blitnoi-proto`). Rust types generated from Streamlit's
  `.proto` files, vendored unmodified from the release whose frontend Blitnoï
  serves.

## Planned

- **In-process cache**: the entries of `st.cache_data` and
  `st.cache_resource` in a concurrent Rust store, with TTL and size limits;
  the shared backends already are in Rust.
- **Execution backends**: a process pool for isolation. Sub-interpreters
  were dropped on 2026-09-17: parallel runs come from the free-threaded
  build instead, for the reasons the [roadmap](roadmap.md) gives.
- **Transport**: HTTP/2.

## Life of a script run

1. The browser asks for a run: when the page loads, when a widget changes, or
   from the Rerun menu. It sends a command of the
   [session protocol](session-protocol.md) over the WebSocket, with the
   values of the widgets that changed.
2. Rust decodes it and queues a rerun on the session. If the script is
   running, it stops at its next `st.*` command or use of `st.session_state`,
   and reruns that arrived meanwhile are merged into one, without losing a
   pending click.
3. The session sends `new_session`, then runs the script on a thread with the
   Python interpreter. The session state applies the widget values and runs
   the callbacks of the widgets that changed, then the script itself.
4. Each `st.*` call builds its element in Rust, encodes it and sends it right
   away, so the page fills in while the script runs, as in Streamlit.
5. When the script ends, the session sends `script_finished` and goes back to
   an idle state until the next run. After `st.rerun()`, the next run starts
   right away, with the same widget values.
