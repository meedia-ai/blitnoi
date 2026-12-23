# Functional specification: observability — run metrics, traces and structured logs

| | |
|---|---|
| Source request | [streamlit/streamlit#9159](https://github.com/streamlit/streamlit/issues/9159), "Add support for instrumentation and observability" |
| Related requests | [#13992](https://github.com/streamlit/streamlit/issues/13992) (cache observability: latency, hit and miss ratios), [#14558](https://github.com/streamlit/streamlit/issues/14558) (the memory of the caches), [#16730](https://github.com/streamlit/streamlit/issues/16730) (a developer debug pane, profiling), [#16997](https://github.com/streamlit/streamlit/issues/16997) (OpenTelemetry's Starlette instrumentation fails on `st.App`), [#15723](https://github.com/streamlit/streamlit/issues/15723) (structured logging, closed as already served), the Prometheus extra of [streamlit-extras](https://github.com/arnaudmiribel/streamlit-extras) (app metrics on `/_stcore/metrics`) |
| Status | Delivered on 2026-09-27, whole: steps 1 to 7 of §7.3, with the open questions settled as proposed (§9). §10 records what was built and where it departs from the text ([guide](../observability.md), [Extensions](../extensions/observability.md)) |
| Date | 2026-09-27 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `9c2e368` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | Streamlit's `/_stcore/metrics` as Blitnoï serves it (`crates/blitnoi-server/src/metrics.rs`), the families Blitnoï's extensions added to it ([overload](overload.md), [5849](speci_issue_5849.md), [6602](speci_issue_6602.md), [6687](speci_issue_6687.md), [8518](speci_issue_8518.md), [5105](speci_issue_5105.md)), the scheduler of the runs (`scheduler.rs`) |

---

## 1. Summary

Blitnoï's promise is to serve a crowd, and its benchmarks show it. In
production, an operator sees none of it. `/_stcore/metrics` gives
Streamlit's families: the memory of the caches and the sessions' comings
and goings. Blitnoï's extensions each added the counters of their own
feature. Nothing yet answers the operator's first questions:

- How long do the runs take?
- How long do they wait for their turn?
- Which page is slow?
- How often does a cached function recompute?
- How much memory and CPU does the process use?

Nothing either follows one slow interaction from the queue to the SQL query
that made it slow.

This specification adds four things, each behind one option or one call,
and all Tier 0:

- **Run metrics** (`blitnoi.observability.metrics`). The runs and their
  duration by page and cause, their wait for a turn, the scheduler's queue,
  the caches' hits, misses and compute time, the WebSocket traffic, the
  HTTP requests by kind, and the process's CPU, memory and file
  descriptors. They are served on the existing `/_stcore/metrics`, in the
  same OpenMetrics text and protobuf formats, with histograms.
- **App metrics** (`bn.ext.metrics`). The app's own counters, gauges and
  histograms, written with `prometheus_client`, are served on the same
  endpoint, as the streamlit-extras Prometheus extra does on Streamlit.
- **Traces** (`blitnoi.observability.tracing`). With OpenTelemetry's SDK,
  one trace per run shows the wait for its turn, the script, the cache
  misses and the shared store's requests. The app's own instrumented calls
  (HTTP clients, SQL drivers) nest under the run that made them.
- **Structured logs** (`blitnoi.observability.logFormat = "json"`). One JSON
  object per line, from Python's loggers and from the Rust server alike,
  carrying the session's ID and, with tracing on, the trace's.

Nothing changes until an option or `bn.ext.metrics` is used: with the
defaults, `/_stcore/metrics` gives exactly what it gives today.

---

## 2. Understanding the need

### 2.1 The requests

- **#9159**, opened 2024-07-29, 18 👍, open. It asks for OpenTelemetry in
  Streamlit, for three things: "performance monitoring to track request
  latency", "traceability to trace requests across application
  components", and user interaction insights. The author offered to
  contribute. Two years on there is no design from the maintainers and no
  milestone.
- **#13992**, 2026-02-18, 4 👍. The cache is "a bit of a black box". The
  author wants the latency and last refresh of each cached function, its
  hit and miss ratio, and its memory. A community pull request (#14029)
  proposes `st.cache_data.get_stats()`.
- **#14558**, 2026-03-28. Apps on 512 MB containers are killed for memory
  "with no advance warning". The author asks for entries and bytes per
  cached function.
- **#16730**, 2026-08-30, 6 👍. A developer-only debug pane in the manner of
  Django Debug Toolbar, with state, cache, memory and profiling.
- **#16997**, 2026-09-16, closed. OpenTelemetry's Starlette instrumentation
  fails on `st.App`, which has no `add_middleware`. The answer is to pass
  OpenTelemetry's ASGI middleware to the constructor. That traces the HTTP
  requests of the app's routes, but not what a viewer does, which goes
  through the WebSocket.
- **#15723**, 2026-06-26. Structured logging was closed as already there:
  Streamlit has `logger.level` and `logger.messageFormat`. Neither gives
  JSON, and neither ties a line to a session.

The demand is modest in 👍: about 30 across the threads. Those who ask are
the ones who deploy, not the ones who write apps, and they rarely vote on a
tracker of app features. Blitnoï is built for them.

### 2.2 What exists today

**In Streamlit.** `/_stcore/metrics` serves `cache_memory_bytes`,
`session_events`, `session_duration_seconds`, `active_sessions` and
`user_session_events`. It serves them in OpenMetrics text, or as the
`MetricSet` protobuf to a client that accepts it, and filters them by
`?families=`. There are counters and gauges only: no histogram, no timing,
nothing about the runs. Prometheus scrapes it as it is.

**In Blitnoï.** The same five families, byte for byte (`metrics.rs`). Beside
them, each family is added once its feature is in use:

| Families | From |
|---|---|
| `blitnoi_overloaded`, `blitnoi_refused_sessions` | [Overload](overload.md) |
| `blitnoi_cache_storage_requests`, `blitnoi_cache_storage_degraded` | [5849](speci_issue_5849.md) |
| `blitnoi_background_tasks_*` | [6687](speci_issue_6687.md) |
| `blitnoi_auth_*` | [8518](speci_issue_8518.md) |
| `blitnoi_client_storage_*` | [5105](speci_issue_5105.md) |
| `blitnoi_session*` for durable sessions, with a store (since 2026-11-24, without the resume cookie) | [6602](speci_issue_6602.md) |

The scheduler knows when a run started waiting and when it got its turn
(`scheduler.rs`, `longest_wait`). The session knows when a run was asked
for and when its `script_finished` went out (`session.rs`). None of these
times is recorded. `Stat` has only integer counters and gauges.

**Logs.** Python's `logging`, formatted by `logger.messageFormat`. The
Rust server writes a few lines with `eprintln!` (`script.rs`, `uploads.rs`,
`blitnoi-py/src/server.rs`). Nothing carries a session's ID.

**App metrics.** The streamlit-extras extra registers a
`CacheStatsProvider` with `runtime.get_instance().stats_mgr`. That is
Streamlit's internal API, which Blitnoï does not reproduce
([Compatibility](../compatibility.md)), so the extra fails on Blitnoï.

### 2.3 Why Blitnoï, and why now

- **The data is in Rust.** The queue, the admission, the WebSocket and the
  HTTP requests go through Blitnoï's server, not through the interpreter.
  Counting them costs an atomic increment, with no interpreter lock. On
  Streamlit, the same numbers would take time in the Tornado loop that
  serves every session.
- **The scheduler is Blitnoï's.** Streamlit has no wait for a turn to
  measure. Its runs share the interpreter lock with no queue, which is why
  its throughput falls under load (the README's benchmarks). The wait is
  the number that says whether Blitnoï needs another core or another
  replica. [Overload](overload.md) acts on it but does not show it.
- **Operators who deploy at scale read Prometheus and OpenTelemetry.** A
  runtime that says "1,000 sessions" has to let them see it.

### 2.4 Personas

| Persona | What they need |
|---|---|
| **Operator** (runs Blitnoï on Kubernetes, behind Prometheus and Grafana) | Know when to scale: the runs' p95, the wait for a turn, memory and CPU per replica; alert before the overload limit turns viewers away. |
| **App developer** (the app is slow for some viewers) | Find which page and which cached function is slow, and see one slow run from end to end with the SQL query inside it. |
| **Platform team** (collects all logs in Loki, Elastic or Datadog) | Parse Blitnoï's logs without regular expressions, and find all the lines of one session or one trace. |
| **App author** (business counters) | Count orders placed, reports exported or model calls, on the endpoint Prometheus already scrapes, with no second server and no multiprocess setup. |

---

## 3. Goals and non-goals

- **G1.** The runs are measured: their number, duration, wait for a turn
  and outcome, by page and cause, as Prometheus histograms and counters.
- **G2.** The caches are measured by function: hits, misses and the time
  misses take.
- **G3.** The process is measured under the names every dashboard expects
  (`process_*`).
- **G4.** An app adds its own metrics to the same endpoint.
- **G5.** A run can be traced from its request to its end, with the app's
  own instrumented calls inside it, through any OpenTelemetry backend.
- **G6.** Logs can be JSON, tied to their session and trace.
- **G7.** None of it costs anything when off. When on, run metrics cost
  less than 2 % of the rerun throughput.

**Non-goals.**

- **A debug pane in the page (#16730).** It would need a component or a
  patch of the bundle, and it serves the developer rather than the
  operator. It is a candidate for its own specification, which could read
  the metrics this one adds.
- **A Python API for cache statistics** (`st.cache_data.get_stats()`,
  #13992). A community pull request proposes one. If Streamlit adopts it,
  Blitnoï converges (A-5). Until then the metrics answer the operator's
  question, and a second API would have to be renamed.
- **OTLP push of metrics.** Metrics are pulled, as Streamlit's are. An
  OpenTelemetry Collector's Prometheus receiver scrapes the endpoint and
  forwards the metrics wherever OTLP goes (Q2).
- **Spans for HTTP requests in the Rust server.** Static assets and media
  are not where time goes, and they are counted (FR-6). The requests of
  `st.App`'s own routes are traced by OpenTelemetry's ASGI middleware,
  passed to the constructor as #16997 settled. The ingress traces the rest.
- **A trace context from the browser.** The frontend is unchanged and
  speaks through one WebSocket, so a run's trace starts on the server.
- **Per-session labels on metrics.** Session IDs and viewers would make
  cardinality grow without bound. They belong to traces and logs.
- **Profiling of the script** (a flame graph of Python frames). Traces show
  where a run spends its time down to the instrumented call. Deeper than
  that is a profiler's job.

---

## 4. Functional requirements

### 4.1 Options

**FR-1. The `[blitnoi.observability]` section** (a new section, K-1):

| Option | Type, default | Effect |
|---|---|---|
| `blitnoi.observability.metrics` | bool, `false` | The run metrics of §4.2 on `/_stcore/metrics`. |
| `blitnoi.observability.tracing` | bool, `false` | The spans of §4.4, through OpenTelemetry. |
| `blitnoi.observability.logFormat` | `"text"` or `"json"`, `"text"` | The format of §4.5. |
| `blitnoi.observability.metricsToken` | string, unset | A bearer token `/_stcore/metrics` requires (FR-25). |

- They are set in `config.toml`, by `STREAMLIT_BLITNOI_OBSERVABILITY_*` and
  by flags (K-3), and read with `st.get_option`.
- None of them can be changed with `st.set_option`: they are read once, at
  startup.
- `metricsToken` is sensitive: it cannot be set by a flag (K-3), only in
  `config.toml` or by `STREAMLIT_BLITNOI_OBSERVABILITY_METRICS_TOKEN`.
- Any other value of `logFormat` stops the server at startup with a message
  that names the two values.

### 4.2 Run metrics

**FR-2. Nothing changes by default.** With `metrics` off, the endpoint
serves the families it serves today, in the same order and bytes (C-1).
With it on, the families of FR-3 to FR-7 follow Blitnoï's existing ones.
`?families=` selects them as it selects the others.

**FR-3. The runs.**

| Family | Type | Labels | What it counts |
|---|---|---|---|
| `blitnoi_runs` | counter | `page`, `kind`, `cause`, `status` | Runs that ended. |
| `blitnoi_run_duration_seconds` | histogram | `page`, `kind` | From the run's request to its `script_finished`, wait included. |
| `blitnoi_run_wait_seconds` | histogram | `kind` | From the run's request to its turn. Zero when no limit applies (overload, O-6). |
| `blitnoi_runs_executing` | gauge | none | Runs that hold a turn. |
| `blitnoi_runs_waiting` | gauge | none | Runs waiting for a turn. |
| `blitnoi_run_slots` | gauge | none | The limit on runs (`BLITNOI_MAX_CONCURRENT_RUNS`), 0 for none. |

The label values:

- `kind` is `script` or `fragment`.
- `status` is one of:
  - `success`, `error` (an uncaught exception shown on the page) and
    `compile_error`, from the `ScriptFinishedStatus` sent;
  - `rerun`, a run cut short by another one;
  - `stopped`, by the viewer's stop, `st.stop()` or the session's end.
- `cause` is one of:
  - `start`, a session's first run, and `resume`, the first run after a
    resume (6602);
  - `interaction`, a widget or a query-string change from the browser;
  - `rerun`, `st.rerun()`;
  - `external`: `server_state` (10067), a landed background task (6687), or
    a call to `rerun_sessions`;
  - `file_change`, a run on save;
  - `navigation`, a page change.
- `page` is the page's URL path, with `/` for the main page. It is the
  page the run ran, not the page asked for, when `st.navigation` redirects.

**FR-4. Bounded labels.** A process gives at most 100 distinct values of
`page`. Runs of later pages are counted under `page="other"`, and a warning
is logged once. The other labels take only the values FR-3 lists.

**FR-5. The caches.**

| Family | Type | Labels | What it counts |
|---|---|---|---|
| `blitnoi_cache_requests` | counter | `cache_type`, `cache`, `result` | Calls of a cached function. `result` is `hit` or `miss`, and `shared_hit` when the shared store (5849) answered. |
| `blitnoi_cache_compute_seconds` | histogram | `cache_type`, `cache` | Time a miss spent running the function. |
| `blitnoi_cache_entries` | gauge | `cache_type`, `cache` | Entries held in memory. |

- `cache_type` and `cache` take the values `cache_memory_bytes` already
  gives them: `st_cache_data` or `st_cache_resource`, and the function's
  display name. They count toward no limit: they are bounded by the code.
- A background refresh (5849) counts as a miss whose time is measured, and
  does not block a run.

**FR-6. Traffic.**

| Family | Type | Labels | What it counts |
|---|---|---|---|
| `blitnoi_websocket_messages` | counter | `direction` (`in`, `out`) | `BackMsg` received and `ForwardMsg` sent. |
| `blitnoi_websocket_bytes` | counter | `direction` | Their bytes on the wire. |
| `blitnoi_http_requests` | counter | `route`, `code` | HTTP requests answered. |
| `blitnoi_http_request_duration_seconds` | histogram | `route` | From the request to the response's headers. |

- `route` is one of `static`, `media`, `upload`, `component`, `stcore`,
  `auth`, `blitnoi`, `app` (the routes of an `st.App`, as proxied) and
  `other`.
- `code` is the class of the status: `2xx`, `3xx`, `4xx` or `5xx`.
- The WebSocket upgrade counts as a `stcore` request. The life of the
  WebSocket is not measured.

**FR-7. The process.**

- The standard families of Prometheus's process collector:
  - `process_cpu_seconds_total` and `process_start_time_seconds`;
  - `process_resident_memory_bytes` and `process_virtual_memory_bytes`;
  - `process_open_fds` and `process_max_fds`;
  - `process_threads`.

  They take these names, not a `blitnoi_` prefix, because every existing
  dashboard and alert expects them.
- `blitnoi_info`, a gauge at 1, with the labels `version`,
  `streamlit_version` (the baseline), `python` (`3.13.2` for instance) and
  `free_threaded` (`true` or `false`).
- On Linux all of them are given. On macOS the file descriptor families
  are left out. On other systems, only what the platform gives.

**FR-8. Histograms.**

- Histograms follow OpenMetrics: `_bucket{le=…}`, `_sum` and `_count`
  lines in the text format, and `HistogramValue` in the protobuf format.
- The buckets, in seconds, are 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5,
  1, 2.5, 5, 10, 30, 60 and `+Inf`, for every histogram (Q3).

**FR-9. What measuring costs.**

- Counting happens in the Rust server with atomics, outside the
  interpreter lock. The exceptions are the cache families, counted in
  Python where the cache is.
- A scrape takes no lock a run waits on for more than copying counters.
- With `metrics` on, the rerun benchmark of
  [Performance](../performance.md) loses less than 2 % of its throughput.
- With `metrics` off, no time is measured and nothing is counted beyond
  what is counted today.

### 4.3 App metrics

**FR-10. `bn.ext.metrics.registry()`.**

- It returns a `prometheus_client.CollectorRegistry` that the endpoint
  serves. The registry is created at the first call, and the same one is
  returned to every later call, from any session.
- Metrics created with `registry=bn.ext.metrics.registry()` appear on
  `/_stcore/metrics` after Blitnoï's families, whatever the value of
  `blitnoi.observability.metrics`: calling the function is what uses the
  extension (P-2).
- Without `prometheus_client`, it raises `StreamlitAPIException` with
  `error_id="metrics-prometheus-missing"`. The message names the
  `blitnoi[metrics]` extra.

**FR-11. `bn.ext.metrics.register(registry)`.**

- It serves an existing registry too, such as `prometheus_client.REGISTRY`.
- It is idempotent: a registry registered twice is served once.
- A registry's family whose name Blitnoï already serves is left out, and a
  warning names it once. This covers `process_*` from the default
  registry's process collector, for instance. Blitnoï's family wins, so the
  exposition never carries a family twice.

**FR-12. Rendering.**

- The registries are collected when a scrape asks for their families, on a
  thread of the runner, never on the server's runtime. Their families are
  rendered by the same code as Blitnoï's, in both formats.
- A collector that raises is left out of that scrape, its error logged. The
  endpoint still answers 200 with the other families.

**FR-13.** Metrics are created once per process, not once per run. The
documentation shows the two safe patterns: a module the script imports, or
a `st.cache_resource` function, as the streamlit-extras extra
recommends. A metric that is re-created with the same name raises
`prometheus_client`'s own error, which Blitnoï leaves alone.

### 4.4 Traces

**FR-14. Setup.**

- With `tracing` on, Blitnoï uses OpenTelemetry's global tracer provider.
- If the app, or `opentelemetry-instrument`, has set one, Blitnoï uses it as
  it is.
- Otherwise Blitnoï sets one at startup from the standard environment
  variables: `OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT`,
  `OTEL_TRACES_SAMPLER` and the others. The exporter is OTLP over HTTP, and
  the service name defaults to `blitnoi`.
- Without `opentelemetry-sdk`, the server stops at startup with a message
  that names the `blitnoi[otel]` extra.
- The instrumentation scope is `blitnoi`, with Blitnoï's version.

**FR-15. The spans of a run.**

| Span | Kind | From, to | Attributes |
|---|---|---|---|
| `run <page>` | `SERVER` | The run's request to its `script_finished` | `blitnoi.session.id`, `blitnoi.run.kind`, `blitnoi.run.cause`, `blitnoi.page`, `blitnoi.run.status`, `blitnoi.run.cache_hits` (int) |
| `wait` | `INTERNAL` | The request to the turn, when the run waited | `blitnoi.run.slots` |
| `script` | `INTERNAL` | The turn to the end of the script's body | none |

- Each run is the root of its own trace. The status is `ERROR` for `error`
  and `compile_error`, with the exception recorded as OpenTelemetry's
  `exception` event, stack included.
- The `script` span is the current span while the script runs. Spans the
  app or an instrumentation library creates are its children: `requests`,
  `httpx`, SQLAlchemy, a model's client. This holds in callbacks, in
  fragments, and across `await` under native asyncio (8488), since the
  context travels with Python's context variables.
- The `wait` span exists only for a run that waited. Its start and end are
  the server's own times, passed to the span.

**FR-16. The spans inside a run.**

| Span | When | Attributes |
|---|---|---|
| `cache compute <function>` | A miss of `st.cache_data` or `st.cache_resource` | `blitnoi.cache.type`, `blitnoi.cache.function` |
| `cache store <operation>` | A request of the shared cache to its store (5849) | `blitnoi.cache.operation`, `blitnoi.cache.result` |

Hits make no span. They are counted on the run's span (FR-15).

**FR-17. Outside a run.**

- A background task (6687) has its own trace. Its root span,
  `task <function>`, links to the `run` span that started it, since it
  outlives it.
- `on_end` (7688) makes a span `session end` with `blitnoi.session.ending`.
- Sessions themselves make no span: they last hours.

**FR-18. What spans never carry.**

- Widget values, `st.session_state`, query parameter values, uploaded
  files' names, and the arguments or return values of cached functions.
- The viewer's identity, unless `server.unsafeMetricsUserAttributes` names
  attributes of `st.user`. Those are added to the run's span as
  `blitnoi.user.<attribute>`, the choice Streamlit's option already gives the
  operator for metrics.

**FR-19. Sampling** follows `OTEL_TRACES_SAMPLER`. A run that is not sampled
creates no Python object beyond the check.

### 4.5 Logs

**FR-20. `logFormat = "json"`.**

- Every record goes to standard error as one JSON object per line: the
  records of Python's `logging` that Blitnoï's handler writes, and the Rust
  server's messages.
- The keys:
  - `time`: RFC 3339, in UTC, with milliseconds;
  - `level`: `DEBUG` to `CRITICAL`;
  - `logger`, `message`;
  - `exception`, the formatted traceback, when there is one;
  - `session_id`, when the record is written during a session's run or
    hook;
  - `trace_id` and `span_id`, as 32 and 16 hex digits, when a span is
    current (FR-15).
- `logger.messageFormat` is ignored in this format. `logger.level` still
  filters.
- The Rust server's lines take the logger `blitnoi.server`. They are written
  by Rust with the same keys, without the interpreter lock.

**FR-21. `logFormat = "text"`** changes nothing. With tracing on, the
records of Blitnoï's handler also carry the attributes `session_id`,
`trace_id` and `span_id` (empty outside a run), so a `logger.messageFormat`
may name them.

**FR-22.** A handler the operator set on the root logger or on `blitnoi`'s is
theirs: Blitnoï does not change its format, as for `blitnoi.auth`'s audit
lines (8518). The attributes of FR-21 are added to the records, which that
handler may use.

### 4.6 Tests and the command line

**FR-23. `AppTest`.**

- `AppTest` serves no endpoint.
- `bn.ext.metrics.registry()` works under it, so app code runs unchanged.
- With `tracing` on, `AppTest` makes the spans of FR-15 and FR-16 through
  the global provider. A test can install OpenTelemetry's
  `InMemorySpanExporter` and check the app's own spans.

**FR-24.** `blitnoi run` prints nothing more. With `metrics` or `tracing` on,
one `info` line at startup says where the metrics are served and to which
endpoint traces go.

### 4.7 Protecting the endpoint

**FR-25. `blitnoi.observability.metricsToken`.**

- Unset, the endpoint is public, as on Streamlit (C-5).
- Set, `/_stcore/metrics` requires the header
  `Authorization: Bearer <token>`. A request without it, or with another
  token, gets `401 Unauthorized` with `WWW-Authenticate: Bearer`, and no
  family. The comparison takes constant time.
- The token protects every family, Streamlit's included, and the app
  metrics of §4.3.
- The `OPTIONS` preflight, `/_stcore/health` and `/healthz` are unaffected.
- An empty string stops the server at startup with a message.
- The token is never logged, and the startup line of FR-24 says only that
  one is required.

---

## 5. Compatibility requirements

- **C-1.** With the three options at their defaults and without
  `bn.ext.metrics`, `/_stcore/metrics` serves exactly what it serves at
  `9c2e368`, in both formats, and logs are unchanged. The parity tests of
  the endpoint stay green.
- **C-2.** Streamlit's families keep their names, labels and order.
  Blitnoï's new families come after all the existing ones.
- **C-3.** On Streamlit, `bn.ext` is absent (A-7), and the
  `[blitnoi.observability]` table is reported as invalid and ignored (K-5).
  An app that uses the streamlit-extras extra on Streamlit, and wants the
  same metrics on Blitnoï, replaces `streamlit_registry()` with
  `bn.ext.metrics.registry()`. The documentation shows the change. Blitnoï
  does not reproduce `stats_mgr` (Q4).
- **C-4.** `/_stcore/health` and its answers are unchanged (overload, O-3).
- **C-5.** The sign-in gate of 8518 lets `/_stcore/metrics` through, as it
  does today. Without `metricsToken`, the endpoint is public, as on
  Streamlit. With it, the endpoint follows FR-25 (Q1).

---

## 6. Documentation requirements

- **D-1.** A guide, `docs/observability.md`:
  - the options;
  - every family, with its labels and what it answers;
  - the traces and an example of one run's waterfall;
  - the JSON log format;
  - the app metrics, with the two patterns of FR-13;
  - the cost measured (FR-9);
  - `metricsToken` and Prometheus's `authorization` block to go with it,
    what the endpoint reveals without it (page paths and cached functions'
    names), and restricting it at the proxy instead.
- **D-2.** Examples that work as shipped, under `docs/observability/`:
  - a Prometheus scrape configuration;
  - an OpenTelemetry Collector configuration that scrapes the endpoint and
    receives traces;
  - a Grafana dashboard (JSON) with the runs' p50, p95 and p99 by page, the
    wait for a turn against the overload limit, the caches' hit ratio,
    sessions, memory and CPU;
  - three alerts: the p95 wait above half of `blitnoi.overload.maxWait`,
    memory near the container's limit, and the error ratio of runs.
- **D-3.** The "Extensions" section of `docs/extensions.md`, and a row in
  the README's table.
- **D-4.** `docs/compatibility.md`: the streamlit-extras extra, and the
  change that replaces it (C-3).

---

## 7. Delivery (non-normative)

### 7.1 Rust

- **`metrics.rs`.** `Stat` gains a histogram value, with float sums, in
  both encodings. A new `RunMetrics` struct is kept on `App`:
  - atomic counters for the runs;
  - histograms, with one atomic per bucket;
  - a table of page labels capped at 100 (FR-4);
  - the traffic counters.

  It is created only when the option is on, and `None` otherwise, so the
  path with the option off is one branch.
- **`script.rs`.** `ScriptRun` gains `cause` and `requested_at: Instant`.
  Every place that builds a run says why:
  - `session.rs` for interactions, navigation, `st.rerun`, the first run
    and resumes;
  - `rerun_sessions` for the external causes;
  - the file watcher for `file_change`.
- **`scheduler.rs`.** Admission returns the time the run waited. The
  scheduler exposes the waiting and executing counts it already holds.
- **`session.rs`.** At `script_finished`, the status and the duration are
  recorded, with the times passed to Python for the spans (FR-15).
- **`lib.rs`.** An axum middleware on the router records the route class,
  the status class and the duration. Its classification is a match on the
  path prefix, done once per request.
- **`ws.rs`.** Messages and bytes are counted where frames are read and
  written.
- **The process families.** Linux reads `/proc/self/stat`, `statm`, `fd`
  and `limits`. macOS uses `getrusage` and `proc_pidinfo` through `libc`.
  No new crate is needed.
- **The JSON log writer.** It serves the `eprintln!` sites, routed through
  one function that picks the format at startup.

### 7.2 Python

- **`_caching.py`.** Counters per function, taken under the cache's
  existing lock, and the miss's duration. Returned with `memory_stats` to
  the scrape, through `_runner.cache_stats`.
- **`_observability.py`** (new):
  - the tracer set up at startup (FR-14);
  - `start_run(times, attributes)` and `end_run(status, exception)`, called
    by `_runner` around the body. The span's context is attached to the
    run's context variables;
  - the cache and store spans;
  - the logging `Filter` that adds `session_id`, `trace_id` and `span_id`;
  - the JSON `Formatter`.
- **`ext/metrics.py`** (new): `registry()` and `register()`. Collection
  happens on a runner thread through `blitnoi-py`, and the families are
  returned to Rust as tuples: name, type, help, unit and samples.
- **`_config_extensions.py`.** The three options, checked at startup.
- **`pyproject.toml`.** Two new extras:
  - `metrics = ["prometheus-client>=0.20"]`;
  - `otel = ["opentelemetry-sdk>=1.25", "opentelemetry-exporter-otlp-proto-http>=1.25"]`.

  Both are left out of `all`, as `pdf` is.

### 7.3 Suggested delivery order

1. Histograms in `Stat` and `RunMetrics`, the cause and times on
   `ScriptRun`, and the run families (FR-3, FR-4, FR-8). This alone
   answers the operator. Measure FR-9 here, before going on.
2. The process and traffic families (FR-6, FR-7).
3. The cache families (FR-5).
4. `bn.ext.metrics` (FR-10 to FR-13).
5. JSON logs (FR-20 to FR-22).
6. Traces (FR-14 to FR-19), which reuse the times of step 1.
7. `metricsToken` (FR-25), then the documentation, the dashboard and the
   alerts (§6). The dashboard is checked against a running server in the
   tests (criterion 12).

---

## 8. Acceptance criteria

1. With the defaults, `/_stcore/metrics` is byte for byte what `9c2e368`
   serves, in text and in protobuf, for the parity apps.
2. With `metrics` on, an app with two pages, run through 10 interactions on
   each page, shows the following:
   - `blitnoi_runs_total{kind="script",status="success"}` summed over `cause`
     equals the runs made;
   - the first run is under `cause="start"`;
   - the interactions are under `cause="interaction"`;
   - each page has its own `blitnoi_run_duration_seconds` series, with `_count`
     equal to its runs.
3. With `BLITNOI_MAX_CONCURRENT_RUNS=1` and a script that sleeps 0.5 s, two
   sessions that interact at once give a `blitnoi_run_wait_seconds` sample of
   at least 0.4 s. `blitnoi_runs_waiting` reads 1 while the second run
   waits.
4. A run that raises is counted under `status="error"`. A run cut by an
   interaction is counted under `status="rerun"`. `st.rerun()` gives a run
   under `cause="rerun"`.
5. An app with 150 pages gives 100 values of `page` and `page="other"`, and
   logs one warning.
6. A cached function called three times with the same argument counts one
   miss and two hits, and its compute histogram has one sample.
7. `process_resident_memory_bytes` is within 10 % of `ps`'s RSS on Linux.
   `blitnoi_info` names the Python version and the build.
8. A counter created with `registry=bn.ext.metrics.registry()` and
   incremented by a button appears on the endpoint in both formats.
   Registering `prometheus_client.REGISTRY` leaves out its `process_*`
   families, with one warning.
9. With `tracing` on and an in-memory exporter:
   - a run gives a `run /` span with a `script` child;
   - an `httpx` call instrumented in the script is a child of `script`;
   - a cache miss gives a `cache compute` span;
   - a hit gives none and increments `blitnoi.run.cache_hits`;
   - a run that waited has a `wait` span of the measured length;
   - an exception sets the status to `ERROR` with the stack recorded.
10. With `logFormat = "json"`, every line of standard error parses as JSON.
    A `logging.info` in the script carries the session's ID and, with
    tracing on, the trace ID of its run's span. An upload that cannot be
    stored writes a JSON line from `blitnoi.server`.
11. With `metrics` on, the rerun benchmark loses less than 2 % of its
    throughput, measured over three runs. With `tracing` on and the sampler
    at 1.0, the cost is measured and published in the guide.
12. The Grafana dashboard of D-2, loaded against a server running the
    showcase app, has no panel without data.
13. With `metricsToken` set, a scrape without the header or with another
    token gets 401 and no family. One with the token gets the families.
    `/_stcore/health` still answers 200 without it.

---

## 9. Open questions

All five were settled on 2026-09-27 as proposed. The decision follows
each one.

- **Q1. Protecting the endpoint.** It is public on Streamlit, and the
  sign-in gate lets it through. Should Blitnoï add
  `blitnoi.observability.metricsToken`, a bearer token the endpoint then
  requires? Prometheus supports one natively. *Decided:* yes, as a
  sensitive option (no flag, K-3), unset by default: FR-25, delivered in
  step 7.
- **Q2. OTLP push of metrics.** A deployment with a Collector but no
  Prometheus has to configure a scrape. OTLP push would need the
  OpenTelemetry metrics SDK in Python, reading the Rust counters, and
  double the paths. *Decided:* not now. The Collector's `prometheus`
  receiver is one block of configuration, given in D-2.
- **Q3. Configurable buckets.** Runs of an LLM app take tens of seconds,
  and those of a dashboard take milliseconds. *Decided:* fixed buckets
  covering 5 ms to 60 s. Add `blitnoi.observability.runBuckets` if users ask
  for it.
- **Q4. A shim of `stats_mgr`** for the streamlit-extras extra unchanged.
  It is internal API, which [Compatibility](../compatibility.md) excludes.
  *Decided:* no. The one-line change is documented.
- **Q5. Session labels for a few viewers.** An app for a handful of named
  users might want metrics by user. *Decided:* no. Traces carry the viewer
  (FR-18), and Streamlit's `user_session_events` exists for this under the
  same option.

---

## 10. Delivery

Delivered on 2026-09-27, the seven steps of §7.3.

**Rust.** `crates/blitnoi-server`:

- `observe.rs`: the `Observer` the app holds with the option on, the
  histograms, the page table capped at 100, the HTTP middleware and the
  process families;
- `log.rs`: the server's lines, as text or JSON;
- `metrics.rs`: `Stat` with float values, histograms, summaries and infos
  in both formats, the token, and the cache and app families;
- `scheduler.rs`: whether a turn was waited for, and the gauges;
- `script.rs`: the run's cause and times, and its outcome as the runner
  tells it;
- `session.rs`: the cause of each request, and the run's end recorded;
- `ws.rs`: the traffic.

`crates/blitnoi-py` passes the times to Python with tracing on, and takes back
the outcome, the cache counters and the app's families.

**Python.**

- `_observability.py`: the options, the cache counters, the registries, the
  tracer and its spans, and the JSON formatter.
- `ext/metrics.py`: `bn.ext.metrics`.
- Hooks in `_runner`, `_caching`, `_shared_cache`, `_fragment`,
  `_background_tasks`, `_sessions`, `cli` and `AppTest`.
- The extras `metrics` and `otel`.

**Tests.**

- 16 Rust tests in `observe.rs`, `log.rs`, `metrics.rs` and `session.rs`, the
  causes `start`, `interaction`, `navigation` and `resume` among them.
- `tests/test_observability.py`: 22 tests, against a server for criteria 1
  to 4, 6 to 10, 12 and 13, and under `AppTest`.
- The two examples, in `tests/test_examples_bn_ext.py`.

**Where it departs from the text.**

- **The wait (FR-3)** is the time a run spends in the scheduler's line, from
  the moment it asks for a turn, not from its request. A request that came
  while the session's previous run went on waits for that run, and that
  time is the session's, not the scheduler's. The duration counts from the
  request, and, for requests merged into one run, from the first.
- **The routes (FR-6)** are `static`, `media`, `upload`, `component`,
  `stcore`, `auth` and `blitnoi`, with `1xx` among the codes for the
  WebSocket's upgrade. `app` and `other` are not there. The routes of an
  `st.App` are served by its Starlette application, in front of Blitnoï's
  server, which only sees what the proxy hands it. The fallback that serves
  the frontend takes every other path, as `static`.
- **The process (FR-7).** On macOS, the file descriptor families are served
  too, from `/dev/fd` and `getrlimit`. On Windows, only `blitnoi_info` is
  served, and neither platform is tested yet. `blitnoi_info` is an
  OpenMetrics info: the family `blitnoi`, the sample `blitnoi_info`.
- **A collector that raises (FR-12)** is left out alone, through
  `prometheus_client`'s own map of a registry's collectors; for a registry
  without that map, the whole registry is left out.
- **A run that is not sampled (FR-19)** makes the one span OpenTelemetry's
  sampler needs, which records nothing, and nothing else: 1.6 µs.
- **The log (FR-20).** Blitnoï sets up no handler of Python's logging in the
  text format. In JSON, it sets one on the root logger, unless the operator
  set one there or on `blitnoi`'s. Its level is `logger.level`, `info` by
  default. The record attributes of FR-21 come from a record factory, so
  that any handler can name them.
- **The startup line (FR-24)** is a record in the JSON log, and a line
  under the welcome message in the text format, where no handler would show
  a record of level `info`.
- **Criterion 5** is checked in Rust, on the page table (150 pages give 100
  and `other`, with one warning), rather than by an app of 150 pages.
  **Criterion 12** is checked by a test: every metric the dashboard's
  queries name is served by a server running the showcase app. The
  dashboard was not loaded in Grafana.

**What it costs (FR-9, criterion 11).** Paired runs of
`bench/bench_load.py --only blitnoi --users 50` give the following medians of
the ratio of reruns per second, with the option on over off:

| Mode | `widgets` | `hello` |
|---|---:|---:|
| Run metrics | 1.00 | 1.01 to 1.02 |
| Tracing, every run | 0.83 | 0.44 to 0.58 |
| Tracing, one run in ten | 0.96 | in the noise |

A traced run costs about 0.1 ms: 18 µs to create its spans, and the rest to
OpenTelemetry's exporter, in Python, in the same process. The guide
recommends sampling on a busy server.

## Appendix A. Evidence

- `crates/blitnoi-server/src/metrics.rs`: the families served, `Stat`
  limited to integer counters and gauges, `?families=` in
  `requested_families`, and the Blitnoï families appended once their feature
  is in use.
- `crates/blitnoi-server/src/scheduler.rs`: the waiting line with its
  `Instant`s, and `longest_wait` for overload.
- `crates/blitnoi-server/src/script.rs`, `ScriptRun`: no cause and no time
  of request today.
- `python/blitnoi/_runner.py`, `cache_stats` and `storage_stats`: how the
  scrape reads Python's side.
- `python/blitnoi/_caching.py`, `_hit` and `_miss`: where hits and misses
  are decided.
- streamlit-extras 0.4.7, `streamlit_extras/prometheus/__init__.py`: a
  `CacheStatsProvider` registered with `runtime.get_instance().stats_mgr`,
  rendering `prometheus_client`'s OpenMetrics text, with a placeholder in
  the protobuf format.
- Streamlit issues, as of 2026-09-27: #9159 open, 18 👍, no maintainer
  comment; #13992 open, 4 👍; #16730 open, 6 👍; #16997 closed on
  2026-09-22 with OpenTelemetry's ASGI middleware passed to `st.App`;
  #15723 closed as already served by `logger.*`.

## Appendix B. Glossary

- **Scrape**: one request of Prometheus (or a Collector) to
  `/_stcore/metrics`.
- **Cardinality**: the number of distinct label combinations of a family.
  Each one is a series the monitoring system stores.
- **Span**: one timed operation of a trace. **Trace**: the tree of spans of
  one run.
- **Wait for a turn**: the time a run spends in the scheduler's line before
  it may execute (overload, O-4).
