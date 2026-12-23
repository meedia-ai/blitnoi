# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï extension: the app's own metrics on `/_stcore/metrics`
(docs/specs/speci_issue_9159.md, FR-10 to FR-13).

An app counts what it does with `prometheus_client`, and Blitnoï serves the
metrics on the endpoint Prometheus already scrapes: no second server, no
multiprocess setup. Metrics are made once per process, in a module the
script imports or in a `st.cache_resource` function, never once per run:

    import blitnoi as bn
    from prometheus_client import Counter

    @bn.cache_resource
    def orders_placed():
        return Counter(
            "orders_placed", "Orders placed.", ["shop"],
            registry=bn.ext.metrics.registry(),
        )

    if bn.button("Place the order"):
        orders_placed().labels(shop="north").inc()

`register()` serves a registry the app already has, such as
`prometheus_client.REGISTRY`. A family whose name Blitnoï serves itself, as
`process_*` with `blitnoi.observability.metrics` on, is left out, with a
warning.

Needs `prometheus_client`: `pip install 'blitnoi[metrics]'`. On Streamlit,
`st.ext` does not exist: a script meant for both tests `hasattr(st, "ext")`
first.
"""

from __future__ import annotations

from typing import Any

from blitnoi import _observability

__all__ = ["register", "registry"]


def registry() -> Any:
    """The `prometheus_client.CollectorRegistry` Blitnoï serves on
    `/_stcore/metrics`: made on the first call, the same one after, from any
    session.

    Raises `StreamlitAPIException` (`metrics-prometheus-missing`) without
    `prometheus_client`.
    """
    return _observability.registry()


def register(registry: Any) -> None:
    """Serves `registry`, a `prometheus_client` registry the app already
    has, on `/_stcore/metrics` too. Registering it again changes nothing.

    Raises `StreamlitAPIException` (`metrics-not-a-registry`) for anything
    that has no `collect()`.
    """
    _observability.register(registry)
