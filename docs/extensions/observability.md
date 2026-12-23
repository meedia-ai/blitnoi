# Observability

The runs, their wait for a turn, the caches and the process on
`/_stcore/metrics`; the app's own counters beside them; a trace per run;
and a log in JSON. The [guide](../observability.md) has every family, span
and key, and [`docs/observability/`](../observability/) a Prometheus
configuration, alerts, an OpenTelemetry Collector and a Grafana dashboard.

```toml
[blitnoi.observability]
metrics = true      # blitnoi_runs_total, blitnoi_run_duration_seconds, blitnoi_run_wait_seconds…
tracing = true      # run <page> > wait, script > cache compute… (pip install 'blitnoi[otel]')
logFormat = "json"  # one object per line, with session_id, trace_id and span_id
```

```python
import prometheus_client

import blitnoi as bn


@bn.cache_resource
def orders_placed():
    # Served on /_stcore/metrics beside Blitnoï's (pip install 'blitnoi[metrics]').
    return prometheus_client.Counter(
        "orders_placed", "Orders placed.", registry=bn.ext.metrics.registry()
    )
```

- With the defaults, `/_stcore/metrics` serves what it always served.
  The new families come after every other, and their labels stay bounded:
  no session and no viewer, at most 100 pages.
- `blitnoi.observability.metricsToken`, a sensitive option, makes the
  endpoint require `Authorization: Bearer <token>`; `/_stcore/health` does
  not ask for it.
- `AppTest` makes the spans of its runs with tracing on, and
  `bn.ext.metrics.registry()` works under it.

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.observability.metrics` | `STREAMLIT_BLITNOI_OBSERVABILITY_METRICS` | `false` |
| `blitnoi.observability.tracing` | `STREAMLIT_BLITNOI_OBSERVABILITY_TRACING` | `false` |
| `blitnoi.observability.logFormat` | `STREAMLIT_BLITNOI_OBSERVABILITY_LOG_FORMAT` | `"text"` |
| `blitnoi.observability.metricsToken` | `STREAMLIT_BLITNOI_OBSERVABILITY_METRICS_TOKEN` | unset |

| Error | When |
|---|---|
| `metrics-prometheus-missing` | `bn.ext.metrics` without `prometheus_client` |
| `metrics-not-a-registry` | `bn.ext.metrics.register()` of anything that has no `collect()` |

[`observability_metrics.py`](../../examples/bn-ext/observability_metrics.py)
is an orders desk that counts its orders, and
[`observability_tracing.py`](../../examples/bn-ext/observability_tracing.py)
a slow report, traced.
