# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An orders desk that counts what it does (Blitnoï extension,
docs/specs/speci_issue_9159.md): Blitnoï's run metrics, and the app's own
counters, served together on /_stcore/metrics.

    uv run blitnoi run examples/bn-ext/observability_metrics.py \\
        --blitnoi.observability.metrics true
    curl -s localhost:8501/_stcore/metrics | grep -E "^(blitnoi_runs|blitnoi_cache|cache_|orders)"

Place a few orders, switch pages, and scrape again: `blitnoi_runs_total`
counts the runs of each page by cause, `cache_lookups_total` the
catalog's hits and misses, and `orders_placed_total` and
`order_value_euros` are the app's own. Needs `prometheus_client`
(`pip install 'blitnoi[metrics]'`).
"""

import random
import time

import pandas as pd
import prometheus_client

import blitnoi as bn


# The app's metrics are made once per process, in a cached resource: a
# rerun must not make them again.
@bn.cache_resource
def metrics() -> tuple[prometheus_client.Counter, prometheus_client.Histogram]:
    registry = bn.ext.metrics.registry()
    placed = prometheus_client.Counter(
        "orders_placed",
        "Orders placed, by shop.",
        ["shop"],
        registry=registry,
    )
    value = prometheus_client.Histogram(
        "order_value_euros",
        "The value of the orders placed, in euros.",
        buckets=(10, 50, 100, 500, 1000),
        registry=registry,
    )
    return placed, value


@bn.cache_data(ttl=60)
def catalog() -> pd.DataFrame:
    # A slow query, which cache_compute_duration_seconds measures.
    time.sleep(0.2)
    return pd.DataFrame(
        {
            "product": ["Lamp", "Desk", "Chair", "Shelf"],
            "price": [39.0, 249.0, 129.0, 89.0],
        }
    )


def order() -> None:
    placed, value = metrics()
    bn.title("Place an order")
    shop = bn.selectbox("Shop", ["north", "south"])
    products = catalog()
    product = bn.selectbox("Product", products["product"])
    quantity = bn.number_input("Quantity", 1, 20, 1)
    price = float(products.set_index("product").loc[product, "price"])
    if bn.button("Place the order", type="primary"):
        placed.labels(shop=shop).inc()
        value.observe(price * quantity)
        bn.success(f"{quantity} × {product} for {price * quantity:.2f} €")


def report() -> None:
    bn.title("Report")
    bn.caption("A second page, so that the runs are counted by page.")
    bn.bar_chart(
        pd.DataFrame(
            {"orders": [random.randint(5, 30) for _ in range(7)]},
            index=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        )
    )


bn.navigation(
    [
        bn.Page(order, title="Order", default=True),
        bn.Page(report, title="Report", url_path="report"),
    ]
).run()
