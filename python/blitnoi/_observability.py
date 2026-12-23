# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Observability (Blitnoï extension, docs/specs/speci_issue_9159.md): what the
Python side of the run metrics counts, the app's own metrics, the traces of
runs through OpenTelemetry, and the log's JSON format.

Nothing here does any work until an option or `bn.ext.metrics` asks for it:
the hooks the runner and the caches call return at once while `METRICS` and
`TRACING` are false, which they stay by default.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime
import logging
import math
import os
import platform
import sys
import sysconfig
import threading
import time
from collections.abc import Generator
from typing import Any

from blitnoi import _blitnoi, _json
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)

# `blitnoi.observability.metrics` and `blitnoi.observability.tracing`, as the
# server read them at startup (FR-1).
METRICS = False
TRACING = False
# Whether the log is in JSON (FR-20).
JSON_LOG = False

# The upper bounds of the histograms, in seconds, as the server's (FR-8).
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)

LOG_FORMATS = ("text", "json")


# --- Setup.


def configure() -> None:
    """Reads the options of `[blitnoi.observability]` once, at startup, and
    sets up what they ask for: the run metrics, the tracer, the log's
    format. A value it cannot take stops the server with a message
    (FR-1, FR-14, FR-25)."""
    global METRICS, TRACING, JSON_LOG  # noqa: PLW0603 (read once, at startup)
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    log_format = str(_config.get_option("blitnoi.observability.logFormat"))
    if log_format not in LOG_FORMATS:
        raise SystemExit(
            f'Error: blitnoi.observability.logFormat must be "text" or "json", '
            f"not {log_format!r}."
        )
    if _config.is_manually_set("blitnoi.observability.metricsToken") and not str(
        _config.get_option("blitnoi.observability.metricsToken") or ""
    ):
        raise SystemExit(
            "Error: blitnoi.observability.metricsToken is empty. Set a token, or "
            "leave the option out for a public endpoint."
        )
    # The metrics answer any `Host`, as Prometheus asks by the server's
    # address: only their token keeps a page that DNS rebinding brought to
    # the server from reading them.
    if _config.get_option("server.allowedHosts") and not _config.get_option(
        "blitnoi.observability.metricsToken"
    ):
        _LOGGER.warning(
            "server.allowedHosts is set, but /_stcore/metrics answers any Host: "
            "set blitnoi.observability.metricsToken if the endpoint is reachable."
        )
    METRICS = bool(_config.get_option("blitnoi.observability.metrics"))
    tracing = bool(_config.get_option("blitnoi.observability.tracing"))
    if tracing:
        _set_up_tracing()
    TRACING = tracing
    _blitnoi.set_tracing(tracing)
    json_logs = log_format == "json"
    JSON_LOG = json_logs
    _blitnoi.set_json_logs(json_logs)
    if json_logs or tracing:
        _add_record_attributes()
    if json_logs:
        _log_as_json()


def json_log() -> bool:
    """Whether the log is in JSON (FR-20), which the audit log's lines
    follow (docs/specs/gateway_contract.md, FR-21)."""
    return JSON_LOG


def configure_for_app_test() -> None:
    """`AppTest`: no endpoint, and the runs' spans with tracing on, through
    the tracer provider the test installed (FR-23)."""
    global TRACING  # noqa: PLW0603 (the process's own)
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    tracing = bool(_config.get_option("blitnoi.observability.tracing"))
    if tracing and _tracer is None:
        _set_up_tracing()
    TRACING = tracing
    _blitnoi.set_tracing(tracing)


def http_options() -> dict[str, Any]:
    """What the server needs of the options: whether it counts the runs,
    the labels of `blitnoi_info`, and the endpoint's token (FR-7, FR-25)."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    get = _config.get_option
    token = str(get("blitnoi.observability.metricsToken") or "")
    signing_in = get("blitnoi.auth.required") or (
        get("blitnoi.gateway.required") and get("blitnoi.gateway.publicKey")
    )
    if signing_in and not token:
        # As in Streamlit, the endpoint needs no sign-in: without a token,
        # anyone reads what it tells of the app and its sessions.
        _LOGGER.warning(
            "Signing in is required, but /_stcore/metrics is open to anyone%s: "
            "set blitnoi.observability.metricsToken to keep it to your scraper.",
            " and labels sessions with st.user"
            if get("server.unsafeMetricsUserAttributes")
            else "",
        )
    return {
        "run_metrics": METRICS,
        "metrics_info": info_labels(),
        "metrics_token": token or None,
    }


def info_labels() -> list[tuple[str, str]]:
    """The labels of `blitnoi_info` (FR-7): the versions of Blitnoï, of the
    Streamlit API it has, and of Python, and whether Python has its lock."""
    import blitnoi  # noqa: PLC0415 (import cycle)

    return [
        ("version", str(getattr(_blitnoi, "__version__", ""))),
        ("streamlit_version", blitnoi.__version__),
        ("python", platform.python_version()),
        ("free_threaded", "true" if _free_threaded() else "false"),
    ]


def _free_threaded() -> bool:
    is_gil_enabled = getattr(sys, "_is_gil_enabled", None)
    if is_gil_enabled is not None:
        return not is_gil_enabled()
    return bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def announce(metrics_url: str) -> None:
    """One line at startup that says where the metrics are served and where
    traces go, when either is on (FR-24)."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    lines = []
    if METRICS:
        token = _config.get_option("blitnoi.observability.metricsToken")
        guarded = ", with a bearer token" if token else ""
        lines.append(f"Run metrics are served at {metrics_url}{guarded}.")
    if TRACING:
        lines.append(f"Traces of runs go to {_traces_destination()}.")
    # As a record where logging is set up, the JSON log's included; else
    # beside the welcome message.
    logged = _LOGGER.isEnabledFor(logging.INFO) and _LOGGER.hasHandlers()
    for line in lines:
        if logged:
            _LOGGER.info("%s", line)
        else:
            print(f"  {line}", flush=True)  # noqa: T201 (beside the welcome message)


def _traces_destination() -> str:
    exporters = os.environ.get("OTEL_TRACES_EXPORTER", "otlp")
    if exporters.strip() in {"", "otlp"}:
        return os.environ.get(
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
            os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318"),
        )
    return f"the exporters {exporters}"


# --- The caches (FR-5).
#
# Streamlit's families of the cached functions (`cache_lookups`,
# `cache_compute_duration_seconds`, `cache_wait_duration_seconds`,
# `cache_evictions`, `cache_background_refreshes`) are counted by `_cache_metrics`, always, as
# Streamlit counts them. With the run metrics, Blitnoï adds what Streamlit
# lacks: the lookups the shared store answered, and the entries in memory.

# Whether the shared store answered the read under way on this thread.
_shared_read = threading.local()


def note_shared_hit() -> None:
    """The shared store answered a read of this thread (docs/specs/speci_issue_5849.md)."""
    if METRICS:
        _shared_read.hit = True


def take_shared_hit() -> bool:
    """Whether the shared store answered the last read of this thread, which
    is forgotten."""
    if not getattr(_shared_read, "hit", False):
        return False
    _shared_read.hit = False
    return True


def count_hit() -> None:
    """A cached function was called, and its value was there: the run's
    span counts it (FR-16)."""
    run = _current_run.get()
    if run is not None:
        run.cache_hits += 1


class _Computing:
    """The span of a miss, with tracing on (FR-16)."""

    __slots__ = ("_cache_type", "_name", "_span")

    def __init__(self, cache_type: str, name: str) -> None:
        self._cache_type = cache_type
        self._name = name
        self._span: Any = None

    def __enter__(self) -> None:
        if _tracer is not None:
            self._span = _tracer.start_as_current_span(
                f"cache compute {self._name}",
                attributes={
                    "blitnoi.cache.type": self._cache_type,
                    "blitnoi.cache.function": self._name,
                },
            )
            self._span.__enter__()

    def __exit__(self, *exc_info: object) -> None:
        if self._span is not None:
            self._span.__exit__(*exc_info)


_NOT_COMPUTING = contextlib.nullcontext()


def computing(cache_type: str, name: str) -> Any:
    """What surrounds the call of a cached function on a miss."""
    if TRACING:
        return _Computing(f"st_{cache_type}", name)
    return _NOT_COMPUTING


def cache_metrics() -> list[tuple[Any, ...]]:
    """The metrics of each cached function, for `/_stcore/metrics`: those
    `_cache_metrics` keeps for Streamlit's families (the `cache_type` and
    `cache` labels, the hits and the misses, the compute-duration histograms,
    the wait-duration histogram, the evictions, the background refreshes), then the lookups the shared
    store answered and the entries held in memory (FR-5)."""
    from blitnoi import _cache_metrics, _caching  # noqa: PLC0415 (import cycle)

    entries: dict[tuple[str, str], int] = {}
    for cache_type, caches in (
        ("st_cache_data", _caching._data_caches),
        ("st_cache_resource", _caching._resource_caches),
    ):
        for cache in caches.all():
            key = (cache_type, cache.display_name)
            entries[key] = entries.get(key, 0) + cache.entry_count()
    return [
        (*snapshot, entries.get((snapshot[0], snapshot[1]), 0))
        for snapshot in _cache_metrics.get_cache_metrics().snapshot()
    ]


# --- The app's own metrics (FR-10 to FR-13).

_registries: list[Any] = []
_registries_lock = threading.Lock()
_own_registry: Any = None


def _prometheus_client() -> Any:
    try:
        import prometheus_client  # noqa: PLC0415 (optional)
    except ImportError:
        raise StreamlitAPIException(
            "bn.ext.metrics needs prometheus_client, which Blitnoï's `metrics` "
            "extra installs: `pip install 'blitnoi[metrics]'`.",
            error_id="metrics-prometheus-missing",
        ) from None
    return prometheus_client


def registry() -> Any:
    """The registry Blitnoï serves on `/_stcore/metrics`, made on the first
    call, and the same one after, from any session (FR-10)."""
    global _own_registry  # noqa: PLW0603 (one per process)
    prometheus_client = _prometheus_client()
    with _registries_lock:
        if _own_registry is None:
            _own_registry = prometheus_client.CollectorRegistry(auto_describe=True)
            _registries.append(_own_registry)
        made = _own_registry
    _blitnoi.enable_app_metrics()
    return made


def register(registry: Any) -> None:
    """Serves `registry` on `/_stcore/metrics` too, once, however many times
    it is registered (FR-11)."""
    _prometheus_client()
    if not callable(getattr(registry, "collect", None)):
        raise StreamlitAPIException(
            f"bn.ext.metrics.register() takes a prometheus_client registry, not "
            f"{type(registry).__name__}.",
            error_id="metrics-not-a-registry",
        )
    with _registries_lock:
        if not any(known is registry for known in _registries):
            _registries.append(registry)
    _blitnoi.enable_app_metrics()


def _collectors(registry: Any) -> list[Any]:
    """The collectors of a registry, so that one that raises is left out
    alone; the registry itself where it does not tell them."""
    lock = getattr(registry, "_lock", None)
    by_collector = getattr(registry, "_collector_to_names", None)
    if lock is None or not isinstance(by_collector, dict):
        return [registry]
    with lock:
        return list(by_collector)


_Metric = tuple[list[tuple[str, str]], float, list[tuple[float, float]], float, float]


def app_metric_families() -> list[tuple[str, str, str, str, list[_Metric]]]:
    """The families of the registries the app gave, for `/_stcore/metrics`:
    each metric with its labels and value, its buckets or quantiles, its sum
    and its count (FR-12). A collector that raises is left out of this
    scrape, and logged."""
    with _registries_lock:
        registries = list(_registries)
    families = []
    seen: set[str] = set()
    for registry in registries:
        for collector in _collectors(registry):
            try:
                collected = list(collector.collect())
            except Exception:
                _LOGGER.exception("A collector of the app's metrics raised.")
                continue
            for family in collected:
                if family.name in seen:
                    continue
                seen.add(family.name)
                families.append(_family(family))
    return families


def _family(family: Any) -> tuple[str, str, str, str, list[_Metric]]:
    """A family of `prometheus_client`, as the server takes it: a state set
    as the gauges it is made of."""
    kind = "gauge" if family.type == "stateset" else family.type
    metrics: dict[tuple[tuple[str, str], ...], list[Any]] = {}
    for sample in family.samples:
        name, labels, value = sample.name, dict(sample.labels), float(sample.value)
        bound = labels.pop("le", None) if kind == "histogram" else None
        quantile = labels.pop("quantile", None) if kind == "summary" else None
        key = tuple(labels.items())
        metric = metrics.setdefault(key, [list(key), 0.0, [], 0.0, 0.0])
        suffix = name[len(family.name) :]
        if suffix == "_created":
            continue
        if bound is not None and suffix == "_bucket":
            metric[2].append((_float(bound), value))
        elif quantile is not None:
            metric[2].append((_float(quantile), value))
        elif suffix == "_sum" and kind in {"histogram", "summary"}:
            metric[3] = value
        elif suffix == "_count" and kind in {"histogram", "summary"}:
            metric[4] = value
        else:
            metric[1] = value
    return (
        family.name,
        kind,
        family.documentation,
        getattr(family, "unit", "") or "",
        # As tuples, which the server takes.
        [tuple(metric) for metric in metrics.values()],
    )


def _float(text: str) -> float:
    return math.inf if text == "+Inf" else float(text)


# --- Traces (FR-14 to FR-19).

_tracer: Any = None
# OpenTelemetry's `trace` and `context` modules, once tracing is set up.
_otel: Any = None
_otel_context: Any = None
# The attributes of `st.user` the run's span carries (FR-18), read once.
_user_attribute_names: tuple[str, ...] = ()
# The run under way on this thread's context, for the hits it counts.
_current_run: contextvars.ContextVar[_RunTrace | None] = contextvars.ContextVar(
    "blitnoi_run_trace", default=None
)


def _set_up_tracing() -> None:
    """Takes the tracer provider the app or `opentelemetry-instrument` set,
    or sets one from OpenTelemetry's environment variables (FR-14)."""
    global _tracer, _otel, _otel_context, _user_attribute_names  # noqa: PLW0603 (one per process)
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    missing = (
        "Error: blitnoi.observability.tracing needs OpenTelemetry's SDK, which "
        "Blitnoï's `otel` extra installs: pip install 'blitnoi[otel]'."
    )
    try:
        from opentelemetry import trace  # noqa: PLC0415 (optional)
    except ImportError:
        raise SystemExit(missing) from None
    provider = trace.get_tracer_provider()
    if isinstance(provider, (trace.ProxyTracerProvider, trace.NoOpTracerProvider)):
        try:
            from opentelemetry.sdk.resources import Resource  # noqa: PLC0415
            from opentelemetry.sdk.trace import TracerProvider  # noqa: PLC0415
        except ImportError:
            raise SystemExit(missing) from None
        attributes = {}
        resource_attributes = os.environ.get("OTEL_RESOURCE_ATTRIBUTES", "")
        if not os.environ.get("OTEL_SERVICE_NAME") and (
            "service.name=" not in resource_attributes
        ):
            attributes["service.name"] = "blitnoi"
        sdk_provider = TracerProvider(resource=Resource.create(attributes))
        for processor in _span_processors(missing):
            sdk_provider.add_span_processor(processor)
        trace.set_tracer_provider(sdk_provider)
    from opentelemetry import context  # noqa: PLC0415 (optional)

    _otel, _otel_context = trace, context
    _user_attribute_names = tuple(
        str(name)
        for name in _config.get_option("server.unsafeMetricsUserAttributes") or []
    )
    _tracer = trace.get_tracer("blitnoi", str(getattr(_blitnoi, "__version__", "")))


def _span_processors(missing: str) -> list[Any]:
    """The processors of `OTEL_TRACES_EXPORTER`: `otlp` by default, over
    HTTP, `console`, or `none`."""
    from opentelemetry.sdk.trace.export import (  # noqa: PLC0415 (optional)
        BatchSpanProcessor,
        ConsoleSpanExporter,
    )

    processors = []
    for listed in os.environ.get("OTEL_TRACES_EXPORTER", "otlp").split(","):
        name = listed.strip().lower()
        if name in {"", "none"}:
            continue
        if name == "console":
            processors.append(BatchSpanProcessor(ConsoleSpanExporter()))
        elif name == "otlp":
            try:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # noqa: PLC0415
                    OTLPSpanExporter,
                )
            except ImportError:
                raise SystemExit(missing) from None
            processors.append(BatchSpanProcessor(OTLPSpanExporter()))
        else:
            raise SystemExit(
                f"Error: OTEL_TRACES_EXPORTER names {name!r}; Blitnoï takes "
                "otlp, console or none."
            )
    return processors


class _RunTrace:
    """The spans of a run: the run's, and the script's, current while the
    script runs."""

    __slots__ = (
        "cache_hits",
        "exception",
        "run_span",
        "run_token",
        "script_span",
        "token",
    )

    def __init__(self) -> None:
        self.run_span: Any = None
        self.script_span: Any = None
        self.token: Any = None
        self.run_token: Any = None
        self.cache_hits = 0
        self.exception: BaseException | None = None


def start_run(
    trace: tuple[str, int, int | None, int] | None,
    session_id: str,
    fragment_run: bool,
    viewer: dict[str, Any],
) -> _RunTrace | None:
    """Starts the spans of a run the server timed (FR-15): `run`, from its
    request, `wait`, while it waited for its turn, and `script`, from its
    turn, which is current until `end_run`."""
    if trace is None or _tracer is None:
        return None
    try:
        otel = _otel
        cause, requested, queued, admitted = trace
        attributes: dict[str, Any] = {
            "blitnoi.session.id": session_id,
            "blitnoi.run.kind": "fragment" if fragment_run else "script",
            "blitnoi.run.cause": cause,
        }
        if _user_attribute_names:
            attributes.update(_user_attributes(viewer))
        run_span = _tracer.start_span(
            "run",
            kind=otel.SpanKind.SERVER,
            start_time=requested,
            attributes=attributes,
        )
        if not run_span.is_recording():  # FR-19: sampled out
            return None
        traced = _RunTrace()
        traced.run_span = run_span
        in_run = otel.set_span_in_context(run_span)
        if queued is not None and admitted > queued:
            wait_span = _tracer.start_span("wait", context=in_run, start_time=queued)
            wait_span.end(end_time=admitted)
        traced.script_span = _tracer.start_span(
            "script", context=in_run, start_time=admitted
        )
        traced.token = _otel_context.attach(
            otel.set_span_in_context(traced.script_span)
        )
        traced.run_token = _current_run.set(traced)
    except Exception:
        _LOGGER.exception("The trace of a run could not start.")
        return None
    return traced


def _user_attributes(viewer: dict[str, Any]) -> dict[str, str]:
    """The viewer's attributes `server.unsafeMetricsUserAttributes` names,
    as `blitnoi.user.<attribute>` (FR-18)."""
    return {
        f"blitnoi.user.{name}": str(viewer[name])
        for name in _user_attribute_names
        if viewer.get(name) is not None
    }


def note_exception(traced: _RunTrace | None, exception: BaseException) -> None:
    """The exception the run shows, which its span records."""
    if traced is not None:
        traced.exception = exception


def end_run(traced: _RunTrace, status: str, page: str) -> None:
    """Ends the spans of a run: `script`, then `run`, named after the page it
    ran, with its status (FR-15)."""
    try:
        otel = _otel
        _current_run.reset(traced.run_token)
        _otel_context.detach(traced.token)
        traced.script_span.end()
        run_span = traced.run_span
        run_span.update_name(f"run {page}")
        run_span.set_attribute("blitnoi.page", page)
        run_span.set_attribute("blitnoi.run.status", status)
        run_span.set_attribute("blitnoi.run.cache_hits", traced.cache_hits)
        if status in {"error", "compile_error"}:
            if traced.exception is not None:
                run_span.record_exception(traced.exception)
            run_span.set_status(
                otel.Status(
                    otel.StatusCode.ERROR,
                    None if traced.exception is None else str(traced.exception),
                )
            )
        run_span.end()
    except Exception:
        _LOGGER.exception("The trace of a run could not end.")


def capture() -> Any:
    """The trace context of this thread, which another thread of the run
    takes up with `attached` (the parallel fragments)."""
    if not TRACING:
        return None
    from opentelemetry import context  # noqa: PLC0415

    return context.get_current(), _current_run.get()


@contextlib.contextmanager
def attached(captured: Any) -> Generator[None]:
    """Runs in the trace context `capture` took."""
    if captured is None:
        yield
        return
    from opentelemetry import context  # noqa: PLC0415

    otel_context, run = captured
    token = context.attach(otel_context)
    run_token = _current_run.set(run)
    try:
        yield
    finally:
        _current_run.reset(run_token)
        context.detach(token)


def span_link() -> Any:
    """A link to the span current here, for work that outlives it (FR-17)."""
    if not TRACING:
        return None
    from opentelemetry import trace as otel  # noqa: PLC0415

    span_context = otel.get_current_span().get_span_context()
    return otel.Link(span_context) if span_context.is_valid else None


@contextlib.contextmanager
def task_span(function: Any, link: Any) -> Generator[Any]:
    """The root span of a background task, linked to the run that started
    it (FR-17). Yields a function that marks the task failed."""
    if not TRACING or _tracer is None:
        yield _no_failure
        return
    from opentelemetry import trace as otel  # noqa: PLC0415

    name = getattr(function, "__qualname__", None) or repr(function)
    with _tracer.start_as_current_span(
        f"task {name}",
        context=otel.set_span_in_context(otel.INVALID_SPAN),
        links=[link] if link is not None else None,
        attributes={"blitnoi.task.function": name},
        record_exception=False,
        set_status_on_exception=False,
    ) as span:

        def failed(error: BaseException) -> None:
            span.record_exception(error)
            span.set_status(otel.Status(otel.StatusCode.ERROR, str(error)))

        yield failed


def _no_failure(error: BaseException) -> None:
    pass


@contextlib.contextmanager
def session_end_span(session_id: str, ending: str) -> Generator[None]:
    """The span of a session's `on_end` functions (FR-17)."""
    if not TRACING or _tracer is None:
        yield
        return
    from opentelemetry import trace as otel  # noqa: PLC0415

    with _tracer.start_as_current_span(
        "session end",
        context=otel.set_span_in_context(otel.INVALID_SPAN),
        attributes={
            "blitnoi.session.id": session_id,
            "blitnoi.session.ending": ending,
        },
    ):
        yield


# The start of the store request under way on this thread (FR-16).
_store_request = threading.local()


def store_began() -> None:
    """The shared cache sends a request to its store."""
    if TRACING:
        _store_request.started = time.time_ns()


def store_ended(operation: str, result: str) -> None:
    """The request ended with `result`: its span (FR-16)."""
    if not TRACING or _tracer is None:
        return
    started = getattr(_store_request, "started", None)
    if started is None:
        return
    _store_request.started = None
    span = _tracer.start_span(
        f"cache store {operation}",
        start_time=started,
        attributes={
            "blitnoi.cache.operation": operation,
            "blitnoi.cache.result": result,
        },
    )
    span.end()


# --- Logs (FR-20 to FR-22).


def _add_record_attributes() -> None:
    """Every record carries `session_id`, `trace_id` and `span_id`, empty
    outside a run, for a format or a handler that names them (FR-21)."""
    from blitnoi._state import current  # noqa: PLC0415 (import cycle)

    make_record = logging.getLogRecordFactory()
    if getattr(make_record, "_blitnoi_observability", False):
        return

    def record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = make_record(*args, **kwargs)
        context = current()
        record.session_id = getattr(context, "session_id", "") or ""
        record.trace_id = record.span_id = ""
        if TRACING:
            from opentelemetry import trace as otel  # noqa: PLC0415

            span_context = otel.get_current_span().get_span_context()
            if span_context.is_valid:
                record.trace_id = format(span_context.trace_id, "032x")
                record.span_id = format(span_context.span_id, "016x")
        return record

    record_factory._blitnoi_observability = True  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    logging.setLogRecordFactory(record_factory)


class JsonFormatter(logging.Formatter):
    """A record as one JSON object on one line (FR-20)."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.datetime.fromtimestamp(record.created, datetime.UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        elif record.exc_text:
            entry["exception"] = record.exc_text
        if record.stack_info:
            entry["stack"] = self.formatStack(record.stack_info)
        for key in ("session_id", "trace_id", "span_id"):
            value = getattr(record, key, "")
            if value:
                entry[key] = value
        # The fields of an audit record (docs/specs/gateway_contract.md,
        # FR-21).
        audit = getattr(record, "audit", None)
        if isinstance(audit, dict):
            entry["audit"] = audit
        return _json.dumps(entry)


def _log_as_json() -> None:
    """Writes the records on standard error as JSON, unless the operator set
    logging up: a handler on the root logger or on `blitnoi`'s is theirs to
    keep (FR-22). `logger.level` filters, `info` by default."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    root = logging.getLogger()
    if root.handlers or logging.getLogger("blitnoi").handlers:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    level = str(_config.get_option("logger.level") or "info").upper()
    root.setLevel(
        logging.getLevelNamesMapping()[level] if level in _LEVELS else logging.INFO
    )


_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


# --- Pages.


def page_path(pages: Any) -> str:
    """The URL path of the page a run ran, `/` for the main page (FR-3)."""
    info = (pages.pages or {}).get(pages.current_page_script_hash) if pages else None
    url = (info or {}).get("url_pathname") or ""
    return f"/{url}"
