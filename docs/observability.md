# Observability

Blitnoï serves a crowd, and this guide shows how to watch it do so in
production. It covers the runs, their wait for a turn, the caches and the
process on the metrics endpoint Prometheus already scrapes, the app's own
counters beside them, one trace per run through OpenTelemetry, and a log in
JSON. Each is off until an option or a call asks for it. The design is in
[its specification](specs/speci_issue_9159.md).

```toml
[blitnoi.observability]
metrics = true      # the run metrics on /_stcore/metrics
tracing = true      # a trace per run, through OpenTelemetry
logFormat = "json"  # one JSON object per line on standard error
```

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.observability.metrics` | `STREAMLIT_BLITNOI_OBSERVABILITY_METRICS` | `false` |
| `blitnoi.observability.tracing` | `STREAMLIT_BLITNOI_OBSERVABILITY_TRACING` | `false` |
| `blitnoi.observability.logFormat` | `STREAMLIT_BLITNOI_OBSERVABILITY_LOG_FORMAT` | `"text"` |
| `blitnoi.observability.metricsToken` | `STREAMLIT_BLITNOI_OBSERVABILITY_METRICS_TOKEN` | unset |

The options are read once, at startup, and `st.set_option` cannot change
them. `metricsToken` is sensitive: only `config.toml` or its variable can
set it, never a flag. Streamlit reports the `[blitnoi.observability]` table
as invalid and ignores it.

With `metrics` or `tracing` on, `blitnoi run` says where the metrics are and
where traces go, after its welcome message:

```
  Run metrics are served at http://localhost:8501/_stcore/metrics.
  Traces of runs go to http://localhost:4318.
```

## Run metrics

`/_stcore/metrics` is Streamlit's endpoint, in the OpenMetrics text format,
or as the `MetricSet` protobuf for a client that accepts
`application/x-protobuf`, with `?families=` to pick families. Without the
option it serves exactly what it served before: Streamlit's families, and
those of the other extensions in use. With it, these families follow:

**The runs.** A run is the script, or fragments alone, from the viewer's
request to the end of the script.

| Family | Type | Labels | What it answers |
|---|---|---|---|
| `blitnoi_runs_total` | counter | `page`, `kind`, `cause`, `status` | How many runs, of which page, why, and how they ended |
| `blitnoi_run_duration_seconds` | histogram | `page`, `kind` | How long the viewer waited for each page, the wait for a turn included |
| `blitnoi_run_wait_seconds` | histogram | `kind` | How long runs waited in the scheduler's line for a turn |
| `blitnoi_runs_executing` | gauge | | Runs that hold a turn |
| `blitnoi_runs_waiting` | gauge | | Runs waiting for a turn |
| `blitnoi_run_slots` | gauge | | The runs that may execute at once (`BLITNOI_MAX_CONCURRENT_RUNS`), 0 for any number |

- `page` is the URL path of the page the run ran: `/` for the main page,
  `/other` for the page of `st.Page(..., url_path="other")`.
- `kind` is `script` or `fragment`.
- `cause` is one of:
  - `start`, a session's first run;
  - `resume`, the first run of a session taken back from memory or from
    the store ([durable sessions](sessions.md));
  - `interaction`, a widget or a query string the browser sent;
  - `navigation`, a page the browser asked for;
  - `rerun`, `st.rerun()`;
  - `external`, something outside the session: `bn.ext.server_state`, a
    background task that landed, browser storage;
  - `file_change`, a source file saved, with run on save.
- `status` is one of:
  - `success`;
  - `error`, an uncaught exception, shown on the page;
  - `compile_error`, a script that does not compile;
  - `rerun`, a run cut short by a newer one, or ended by `st.rerun()`;
  - `stopped`, `st.stop()`, or a session that ended while it ran.

**The wait for a turn** is what tells whether the server needs another core
or another replica. Runs take turns (the [architecture](architecture.md),
Scheduler): one at a time on Python with its lock, as many as there are
cores on free-threaded Python. A run whose turn is free waits 0. The wait
grows as runs pile up, and [overload](extensions/overload.md) turns new
sessions away once it passes `blitnoi.overload.maxWait`.

**The caches.** Streamlit's own families for the cached functions,
`cache_lookups_total`, `cache_compute_duration_seconds`,
`cache_wait_duration_seconds` (1.68), `cache_evictions_total` and
`cache_background_refreshes_total`, are served always, with or without the
option, under Streamlit's names, labels and semantics. Since 1.68, a call
that waited for another caller's computation of the same value is a hit,
and its wait goes to `cache_wait_duration_seconds`. With the option, Blitnoï adds what Streamlit lacks:

| Family | Type | Labels | What it answers |
|---|---|---|---|
| `blitnoi_cache_shared_hits_total` | counter | `cache_type`, `cache` | The hits the [shared store](shared-cache.md) answered, among `cache_lookups_total{result="hit"}`; once it answered one |
| `blitnoi_cache_entries` | gauge | `cache_type`, `cache` | The entries it holds in memory |

Before Streamlit 1.67, `blitnoi_cache_requests_total` and
`blitnoi_cache_compute_seconds` counted the calls and the time of the
misses: `cache_lookups_total` and `cache_compute_duration_seconds` replace
them, `blitnoi_cache_shared_hits_total` replaces `result="shared_hit"`, and
a stale value is a hit where it was a miss.

**The traffic.**

| Family | Type | Labels | What it answers |
|---|---|---|---|
| `blitnoi_websocket_messages_total` | counter | `direction` | The session protocol's frames received from browsers (`in`) and sent to them (`out`) |
| `blitnoi_websocket_bytes_total` | counter | `direction` | Their bytes |
| `blitnoi_http_requests_total` | counter | `route`, `code` | HTTP requests answered |
| `blitnoi_http_request_duration_seconds` | histogram | `route` | The time to their response's headers |

`route` is `static` (the frontend's files and the pages), `media`,
`upload`, `component`, `stcore` (the health checks, the metrics), `auth`
or `blitnoi` (Blitnoï's own endpoints, the WebSocket's upgrade on
`/_blitnoi/session` among them). `code` is the class of the status, `1xx`
to `5xx`. The routes of an `st.App` are the app's to trace: its proxy hands
Blitnoï's server the requests they do not take.

**The process**, under the names every dashboard expects:
`process_cpu_seconds_total`, `process_start_time_seconds`,
`process_resident_memory_bytes`, `process_virtual_memory_bytes`,
`process_open_fds`, `process_max_fds` and `process_threads`, on Linux and
macOS. `blitnoi_info` is 1, with the labels `version`, `streamlit_version`,
`python` and `free_threaded`.

The histograms' buckets are 5, 10, 25, 50, 100, 250 and 500 ms, then 1,
2.5, 5, 10, 30 and 60 s, the same for all of them but Streamlit's
`cache_compute_duration_seconds` and `cache_wait_duration_seconds`.

**No label grows without bound.** The metrics carry no session ID and no
viewer: traces and logs do. `page` takes at most 100 values per process,
and the runs of further pages count under `page="other"`, with one warning
in the log. The cached functions are as many as the code has.

**What it costs.** The server counts in Rust, without the interpreter's
lock; only the caches count in Python, where they are. On the `hello` app
of the benchmarks, the reruns per second change within the noise with the
metrics on ([measured](#what-it-costs)).

## The session protocol's metrics

The endpoint also reports the
protocol's budgets, refusals, lazy selections, checkpoints, restorations and
connection events: the `blitnoi_protocol_*` families listed in
[the session protocol](session-protocol.md#metrics).

## Behind a gateway

With [`[blitnoi.gateway]`](gateway.md), `blitnoi_gateway_refusals_total`
counts the requests refused for their assertion, by `reason`, and
`blitnoi_sessions_drained_total` the new sessions a draining process
turned away; the control endpoint's `status` tells a supervisor the
sessions, the runs and the last activity.

## The app's own metrics

`bn.ext.metrics` serves the app's `prometheus_client` metrics on the same
endpoint: no second server, no port, no multiprocess setup. It needs the
`metrics` extra, `pip install 'blitnoi[metrics]'`.

```python
import prometheus_client

import blitnoi as bn


@bn.cache_resource
def orders_placed():
    return prometheus_client.Counter(
        "orders_placed",
        "Orders placed.",
        ["shop"],
        registry=bn.ext.metrics.registry(),
    )


if bn.button("Place the order"):
    orders_placed().labels(shop="north").inc()
```

```
# TYPE orders_placed counter
# HELP orders_placed Orders placed.
orders_placed_total{shop="north"} 3.0
```

- `bn.ext.metrics.registry()` returns the registry Blitnoï serves, made on
  the first call. Every later call, from any session, returns the same one.
- `bn.ext.metrics.register(registry)` serves a registry the app already
  has, such as `prometheus_client.REGISTRY` with its `python_*` families.
  Registering it again changes nothing.
- A metric is made once per process, not once per run: in a module the
  script imports, or in a `st.cache_resource` function as above. Making it
  again raises `prometheus_client`'s own "Duplicated timeseries" error, and
  so does the function of a `st.cache_resource.clear()` that runs again: an
  app that clears its resources keeps its metrics in a module.
- A family whose name Blitnoï serves is left out, and the log says so once:
  Streamlit's families, the `blitnoi_*` ones, and `process_*` with the run
  metrics on. Blitnoï's family wins, so the endpoint never carries a family
  twice.
- A collector that raises is left out of that scrape, its error logged; the
  endpoint still answers with the others.
- Counters, gauges, histograms, summaries and infos are served in both
  formats; a state set, as the gauges it is made of. `AppTest` serves no
  endpoint, but `registry()` works under it, so the app's code runs as is.

**Coming from streamlit-extras.** Its Prometheus extra registers with
Streamlit's internal `stats_mgr`, which Blitnoï does not have. Change one
line:

```diff
-from streamlit_extras.prometheus import streamlit_registry
+streamlit_registry = bn.ext.metrics.registry
```

## Traces

With `tracing` on, each run is a trace, which any OpenTelemetry backend
shows: Jaeger, Tempo, Honeycomb, Datadog. It needs the `otel` extra,
`pip install 'blitnoi[otel]'`, and the server stops at startup without it.

```
run /                                  [==========================] 612 ms
├─ wait                                [=======]                    180 ms
└─ script                                      [==================] 432 ms
   ├─ cache compute app.load_orders            [======]             140 ms
   │  └─ SELECT orders                         [=====]              131 ms
   └─ POST https://pricing/quote                       [====]        96 ms
```

**Setup.** Blitnoï uses OpenTelemetry's global tracer provider. If the app or
`opentelemetry-instrument` has set one, Blitnoï uses it as it is. Otherwise
it sets one from the standard variables:

| Variable | Default | |
|---|---|---|
| `OTEL_SERVICE_NAME` | `blitnoi` | The service the traces belong to |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://localhost:4318` | Where OTLP over HTTP sends them |
| `OTEL_TRACES_EXPORTER` | `otlp` | `otlp`, `console` (standard output, to try it) or `none` |
| `OTEL_TRACES_SAMPLER`, `OTEL_TRACES_SAMPLER_ARG` | `parentbased_always_on` | Which runs are traced: `traceidratio` and `0.1` keep one in ten |

The others (`OTEL_RESOURCE_ATTRIBUTES`, `OTEL_EXPORTER_OTLP_HEADERS`,
`OTEL_BSP_*`…) apply as OpenTelemetry documents them.

**The spans of a run.**

| Span | From, to | Attributes |
|---|---|---|
| `run <page>` (`SERVER`) | The run's request to its end | `blitnoi.session.id`, `blitnoi.run.kind`, `blitnoi.run.cause`, `blitnoi.page`, `blitnoi.run.status`, `blitnoi.run.cache_hits` |
| `wait` | The time in the scheduler's line, for a run that waited | |
| `script` | The turn to the end of the script | |
| `cache compute <function>` | A miss of `st.cache_data` or `st.cache_resource` | `blitnoi.cache.type`, `blitnoi.cache.function` |
| `cache store <operation>` | A request of the [shared cache](shared-cache.md) to its store | `blitnoi.cache.operation`, `blitnoi.cache.result` |

- `script` is the current span while the script runs: the spans of the app,
  and those of instrumented libraries (`requests`, `httpx`, SQLAlchemy, a
  model's client), are its children. This holds in callbacks, in
  fragments, parallel ones included, and across `await`.
- A run that raises has the status `ERROR`, with the exception and its
  stack as OpenTelemetry's `exception` event.
- A cache hit makes no span. The run counts them in `blitnoi.run.cache_hits`.
- A [background task](background-tasks.md) has a trace of its own, `task
  <function>`, linked to the run that started it, which it outlives. A
  session's `on_end` functions make a span `session end`.

**What spans never carry**: widget values, `st.session_state`, query
parameters' values, uploaded files' names, the arguments and values of
cached functions. The viewer only with `server.unsafeMetricsUserAttributes`,
the choice Streamlit's option already gives: the attributes of `st.user` it
names become `blitnoi.user.<attribute>` on the run's span.

**A run that is not sampled** makes one span that records nothing, and no
other.

**Tracing an `st.App`'s routes.** Pass OpenTelemetry's ASGI middleware to the
constructor. Its requests are then traced, and the runs are traced as
above:

```python
from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
from starlette.middleware import Middleware

app = st.App(
    "streamlit_app.py", routes=[...], middleware=[Middleware(OpenTelemetryMiddleware)]
)
```

**In tests.** `AppTest` makes the spans of its runs with the option on,
through the provider the test installed:

```python
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

exporter = InMemorySpanExporter()
provider = TracerProvider()
provider.add_span_processor(SimpleSpanProcessor(exporter))
trace.set_tracer_provider(provider)
# with blitnoi.observability.tracing on, in the test's config
at = AppTest.from_file("app.py").run()
names = [span.name for span in exporter.get_finished_spans()]
```

## The log in JSON

With `logFormat = "json"`, standard error has one JSON object per line: the
records of Python's `logging`, the app's and the libraries' included, and
the Rust server's own lines.

```json
{"time":"2026-09-27T10:04:05.123Z","level":"WARNING","logger":"app","message":"The pricing service is slow","session_id":"d0bf9709-8485-400b-84b1-f2516e6a6376","trace_id":"267757672724b6ba9f39ce5100ae7863","span_id":"b2205635cc80ad3d"}
{"time":"2026-09-27T10:04:06.001Z","level":"WARNING","logger":"blitnoi.server","message":"Websocket message size limit exceeded. Showing error to the user: 2000123 bytes over 1000000."}
```

- The keys are `time` (RFC 3339, UTC, milliseconds), `level`, `logger` and
  `message`, then `exception` with the traceback, `session_id` for a record
  written during a session's run or hook, and `trace_id` and `span_id` while
  a span is current.
- `logger.level` filters, `info` by default. `logger.messageFormat` does not
  apply.
- A handler the operator set, on the root logger or on `blitnoi`'s, is kept
  as it is. Its records carry `session_id`, `trace_id` and `span_id` as
  attributes, for a format that names them, such as
  `%(asctime)s %(session_id)s %(message)s`. So do the records of any handler
  with tracing on, in the text format too.
- The Rust server's lines take the logger `blitnoi.server`.

## Protecting the endpoint

`/_stcore/metrics` is public, as on Streamlit, and the
[sign-in gate](authentication.md) lets it through. It tells the paths of the
pages and the names of the cached functions. Either restrict it at the proxy,
or set a token:

```toml
[blitnoi.observability]
metricsToken = "a long random string"
```

A request without `Authorization: Bearer <token>`, or with another token,
then gets `401 Unauthorized` and no family. The token guards every family,
Streamlit's and the app's included. `/_stcore/health` does not ask for it.
Prometheus sends it with its `authorization` block, as in
[`prometheus.yml`](observability/prometheus.yml). The token is never logged,
and an empty one stops the server at startup.

## Deploying

[`docs/observability/`](observability/) has files that work as they are:

| File | What it is |
|---|---|
| [`prometheus.yml`](observability/prometheus.yml) | A scrape of every replica, with the token, and the alerts |
| [`alerts.yml`](observability/alerts.yml) | Three alerts: runs waiting for a turn, memory near the container's limit, and runs that fail |
| [`otel-collector.yaml`](observability/otel-collector.yaml) | An OpenTelemetry Collector that scrapes the endpoint and receives the traces, for a deployment without Prometheus |
| [`grafana-dashboard.json`](observability/grafana-dashboard.json) | A Grafana dashboard: runs per second, their p50, p95 and p99 by page, the wait for a turn against the limit, sessions, the caches' hit ratio, memory, CPU and traffic |

Each replica serves its own counters; Prometheus adds them up across
replicas. A deployment with a Collector and no Prometheus scrapes the
endpoint with the Collector's `prometheus` receiver, which forwards the
metrics wherever OTLP goes.

## What it costs

Measured on 2026-09-27 with `bench/bench_load.py --only blitnoi --users 50`,
Python 3.13 with its lock, five paired rounds, each mode right after the
run without anything. Traces went over OTLP to a local receiver that took
every export. The medians of the paired ratios of reruns per second:

| App | A run takes | Run metrics | Traces, every run | Traces, one run in ten |
|---|---:|---:|---:|---:|
| `widgets`, 17 widgets | 0.57 ms | 1.00 | 0.83 | 0.96 |
| `hello`, a title and a paragraph | 0.09 ms | 1.02 (1.01 at 250 users) | 0.44 to 0.58 | within the noise |

- **The run metrics cost nothing measurable.** Rust counts with atomics,
  outside the interpreter's lock, and a run's end takes one lock for a few
  hundred nanoseconds.
- **A traced run costs about 0.1 ms.** 18 µs go to creating its spans, and
  the rest to OpenTelemetry's exporter, which encodes them in Python in a
  thread of the same process. That is 17% of a run of `widgets`, and half
  of a run of `hello`, which does almost nothing. A run of an app that
  queries a database or draws charts takes tens of milliseconds, where it
  disappears.
- **A run that is not sampled** costs 1.6 µs. On a busy server, set
  `OTEL_TRACES_SAMPLER=parentbased_traceidratio` and
  `OTEL_TRACES_SAMPLER_ARG=0.1`. On free-threaded Python, the exporter's
  thread no longer takes the interpreter's lock from the runs.
