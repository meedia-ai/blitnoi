# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A slow page, traced (Blitnoï extension, docs/specs/speci_issue_9159.md):
each run is a trace, with the wait for its turn, the script, the cached
query's miss, and the app's own spans inside; the log's lines carry the
run's session and trace.

    OTEL_TRACES_EXPORTER=console uv run blitnoi run \\
        examples/bn-ext/observability_tracing.py \\
        --blitnoi.observability.tracing true \\
        --blitnoi.observability.logFormat json

The console exporter prints each span on standard output. Change the region
to see a miss of the cached query, `cache compute ...`, and a hit, which
makes no span but counts in the run's `blitnoi.run.cache_hits`. Tick "Fail"
to see a run whose span is an error with its exception. To send the traces
to Jaeger or Tempo instead, leave `OTEL_TRACES_EXPORTER` out and set
`OTEL_EXPORTER_OTLP_ENDPOINT`. Needs OpenTelemetry's SDK
(`pip install 'blitnoi[otel]'`).
"""

import logging
import random
import time

import pandas as pd
from opentelemetry import trace

import blitnoi as bn

tracer = trace.get_tracer("orders-report")
log = logging.getLogger("orders-report")


@bn.cache_data(ttl=120)
def sales(region: str) -> pd.DataFrame:
    # The warehouse's query: its span is a child of the cache's miss.
    with tracer.start_as_current_span("warehouse query") as span:
        span.set_attribute("region", region)
        time.sleep(0.3)
        return pd.DataFrame(
            {
                "week": range(1, 13),
                "sales": [random.randint(80, 140) for _ in range(12)],
            }
        )


def quote(total: float) -> float:
    # A call to another service, which an instrumented HTTP client would
    # trace by itself.
    with tracer.start_as_current_span("pricing service") as span:
        time.sleep(random.uniform(0.02, 0.15))
        rate = 0.2
        span.set_attribute("rate", rate)
        return total * rate


bn.title("Sales report")
region = bn.selectbox("Region", ["North", "South", "East", "West"])
data = sales(region)
bn.line_chart(data, x="week", y="sales")
tax = quote(float(data["sales"].sum()))
if tax > 60:
    log.warning("The tax of %s is high: %.1f", region, tax)
bn.metric("Tax", f"{tax:.1f}")
if bn.checkbox("Fail"):
    raise RuntimeError("The report failed on purpose")
