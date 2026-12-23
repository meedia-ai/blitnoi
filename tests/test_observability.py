# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Observability (docs/specs/speci_issue_9159.md): the run metrics on
`/_stcore/metrics`, the app's own metrics, the traces of runs, the JSON log,
and the endpoint's token, against a server; the spans of `AppTest`."""

import asyncio
import contextlib
import json
import locale
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import session_socket
import websockets as _websockets
from server_utils import free_port

from blitnoi import _config, _observability
from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg
from blitnoi.proto.openmetrics_data_model_pb2 import COUNTER, HISTOGRAM, MetricSet
from blitnoi.testing.v1 import AppTest

websockets = session_socket.websockets_module(_websockets)

BLITNOI = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true"]
ROOT = Path(__file__).resolve().parents[1]


def standard_output(tmp_path) -> str:
    """What the server wrote to its standard output: in the locale's
    encoding, which is not UTF-8 everywhere, where its log is."""
    return (tmp_path / "out.txt").read_text(encoding=locale.getpreferredencoding(False))


@contextlib.contextmanager
def running(tmp_path, app: str, *options: str, env: dict[str, str] | None = None):
    """A server of `app`, whose standard output and error go to files, and
    its port."""
    script = tmp_path / "app.py"
    script.write_text(app, encoding="utf-8")
    port = free_port()
    out, err = tmp_path / "out.txt", tmp_path / "err.txt"
    with out.open("wb") as stdout, err.open("wb") as stderr:
        process = subprocess.Popen(
            [
                *BLITNOI, str(script),
                "--server.port", str(port),
                "--server.enableXsrfProtection", "false",
                *options,
            ],
            stdout=stdout,
            stderr=stderr,
            env={**os.environ, **(env or {})},
        )  # fmt: skip
        try:
            deadline = time.monotonic() + 60
            while True:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/_stcore/health", timeout=1
                    ):
                        break
                except OSError:
                    if process.poll() is not None or time.monotonic() > deadline:
                        pytest.fail(
                            f"the server did not start:\n{err.read_text(encoding='utf-8')}"
                        )
                    time.sleep(0.1)
            yield process, port
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def scrape(port: int, token: str | None = None, protobuf: bool = False):
    request = urllib.request.Request(f"http://127.0.0.1:{port}/_stcore/metrics")
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    if protobuf:
        request.add_header("Accept", "application/x-protobuf")
    with urllib.request.urlopen(request, timeout=10) as answer:
        body = answer.read()
    if protobuf:
        metric_set = MetricSet()
        metric_set.ParseFromString(body)
        return metric_set
    return body.decode()


def value(scraped: str, line_start: str) -> float:
    """The value of the line that starts with `line_start`."""
    for line in scraped.splitlines():
        if line.startswith(line_start + " "):
            return float(line.rsplit(" ", 1)[1])
    raise AssertionError(f"no {line_start} in\n{scraped}")


def connect(port: int):
    return websockets.connect(
        f"ws://127.0.0.1:{port}/_stcore/stream",
        subprotocols=["streamlit"],
        origin=f"http://127.0.0.1:{port}",
        max_size=None,
    )


async def ask(socket, page_script_hash: str = "", query_string: str = "") -> None:
    message = BackMsg()
    message.rerun_script.page_script_hash = page_script_hash
    message.rerun_script.query_string = query_string
    await socket.send(message.SerializeToString())


async def until_finished(socket) -> list[ForwardMsg]:
    """The messages of a run, until the browser learns it is over."""
    messages, finished = [], False
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(socket.recv(), timeout=30))
        messages.append(message)
        kind = message.WhichOneof("type")
        if kind == "script_finished":
            # A run st.rerun() ends is followed by another.
            finished = message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
        elif (
            kind == "session_status_changed"
            and finished
            and not message.session_status_changed.script_is_running
        ):
            return messages


async def run(socket, page_script_hash: str = "", query_string: str = ""):
    await ask(socket, page_script_hash, query_string)
    return await until_finished(socket)


PAGES_APP = """\
import time

import blitnoi as st


@st.cache_data
def load(n):
    time.sleep(0.03)
    return n * 2


def home():
    st.write(load(1))
    if st.query_params.get("boom"):
        raise ValueError("boom")
    if st.query_params.get("again") and not st.session_state.get("again"):
        st.session_state.again = True
        st.rerun()


def other():
    st.write("other")


st.navigation(
    [st.Page(home, title="Home", default=True), st.Page(other, title="Other")]
).run()
"""


def page_hashes(messages: list[ForwardMsg]) -> dict[str, str]:
    """The hash of each page, by URL path, as the navigation gives them."""
    for message in messages:
        if message.WhichOneof("type") == "navigation":
            return {
                page.url_pathname: page.page_script_hash
                for page in message.navigation.app_pages
            }
    raise AssertionError("no navigation")


def test_without_the_options_the_endpoint_serves_what_it_did(tmp_path):
    with running(tmp_path, PAGES_APP) as (_, port):

        async def once():
            async with connect(port) as socket:
                await run(socket)

        asyncio.run(once())
        scraped = scrape(port)
    assert "blitnoi_runs" not in scraped
    assert "process_" not in scraped
    assert "blitnoi_info" not in scraped
    assert "blitnoi_cache_entries" not in scraped
    # Streamlit's families of the cached functions, which it always serves.
    cache = 'cache="__main__.load",cache_type="st_cache_data"'
    assert value(scraped, f'cache_lookups_total{{{cache},result="miss"}}') == 1


def test_runs_are_counted_by_page_kind_cause_and_status(tmp_path):
    with running(tmp_path, PAGES_APP, "--blitnoi.observability.metrics", "true") as (
        process,
        port,
    ):

        async def session():
            async with connect(port) as socket:
                pages = page_hashes(await run(socket))
                for _ in range(3):
                    await run(socket)
                await run(socket, pages["other"])
                for _ in range(2):
                    await run(socket, pages["other"])
                await run(socket, pages[""])
                await run(socket, pages[""], "boom=1")
                await run(socket, pages[""], "again=1")

        asyncio.run(session())
        scraped = scrape(port)
        pid = process.pid
        # The process's own families are read on Linux and macOS.
        resident = (
            value(scraped, "process_resident_memory_bytes")
            if sys.platform != "win32"
            else 0.0
        )
        status = (
            Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
            if sys.platform == "linux"
            else ""
        )

    def runs(cause, page, status):
        return value(
            scraped,
            f'blitnoi_runs_total{{cause="{cause}",kind="script",page="{page}",'
            f'status="{status}"}}',
        )

    assert runs("start", "/", "success") == 1
    assert runs("interaction", "/", "success") == 3
    assert runs("navigation", "/other", "success") == 1
    assert runs("interaction", "/other", "success") == 2
    assert runs("navigation", "/", "success") == 1
    assert runs("interaction", "/", "error") == 1
    # The run st.rerun() ends, then the run it asks for.
    assert runs("interaction", "/", "rerun") == 1
    assert runs("rerun", "/", "success") == 1
    assert (
        value(scraped, 'blitnoi_run_duration_seconds_count{kind="script",page="/"}')
        == 8
    )
    assert (
        value(
            scraped, 'blitnoi_run_duration_seconds_count{kind="script",page="/other"}'
        )
        == 3
    )
    assert value(scraped, 'blitnoi_run_wait_seconds_count{kind="script"}') == 11
    assert value(scraped, "blitnoi_runs_executing") == 0
    # The cached function: computed once, then read on the seven other runs
    # of the home page.
    cache = 'cache="__main__.load",cache_type="st_cache_data"'
    assert value(scraped, f'cache_lookups_total{{{cache},result="miss"}}') == 1
    assert value(scraped, f'cache_lookups_total{{{cache},result="hit"}}') == 7
    miss = f'{cache},trigger="miss"'
    assert value(scraped, f"cache_compute_duration_seconds_count{{{miss}}}") == 1
    assert value(scraped, f"cache_compute_duration_seconds_sum{{{miss}}}") >= 0.03
    assert (
        value(
            scraped,
            f'cache_compute_duration_seconds_bucket{{{cache},le="0.025",trigger="miss"}}',
        )
        == 0
    )
    assert value(scraped, f'cache_evictions_total{{{cache},reason="ttl"}}') == 0
    assert "cache_background_refreshes" not in scraped
    assert value(scraped, f"blitnoi_cache_entries{{{cache}}}") == 1
    # Streamlit's families replace Blitnoï's former ones (policy A-5).
    assert "blitnoi_cache_requests" not in scraped
    assert "blitnoi_cache_compute_seconds" not in scraped
    assert "blitnoi_cache_shared_hits" not in scraped
    # The traffic of the session protocol: the hello and the ten runs'
    # commands, and the browser's acknowledgements; the server's frames.
    assert value(scraped, 'blitnoi_websocket_messages_total{direction="in"}') >= 11
    assert value(scraped, 'blitnoi_websocket_messages_total{direction="out"}') >= 11
    assert value(scraped, 'blitnoi_websocket_bytes_total{direction="out"}') > 0
    assert (
        value(scraped, 'blitnoi_http_requests_total{code="1xx",route="blitnoi"}') == 1
    )
    # The process, as the system sees it (criterion 7).
    if sys.platform != "win32":
        assert "# TYPE process_cpu_seconds counter" in scraped
        assert value(scraped, "process_threads") >= 1
    if status:
        vm_rss = next(
            int(line.split()[1]) * 1024
            for line in status.splitlines()
            if line.startswith("VmRSS:")
        )
        assert abs(resident - vm_rss) <= 0.1 * vm_rss
    info = next(
        line for line in scraped.splitlines() if line.startswith("blitnoi_info")
    )
    assert f'python="{sys.version.split()[0]}"' in info
    assert 'streamlit_version="1.69.0"' in info
    assert 'free_threaded="' in info


BUSY_APP = """\
import time

import blitnoi as st

end = time.monotonic() + 0.5
while time.monotonic() < end:
    pass
st.title("Busy")
"""


def test_a_run_that_waits_for_its_turn_is_measured(tmp_path):
    with running(
        tmp_path,
        BUSY_APP,
        "--blitnoi.observability.metrics", "true",
        env={"BLITNOI_MAX_CONCURRENT_RUNS": "1"},
    ) as (_, port):  # fmt: skip
        seen_waiting = []

        async def watch():
            loop = asyncio.get_running_loop()
            for _ in range(100):
                scraped = await loop.run_in_executor(None, scrape, port)
                if value(scraped, "blitnoi_runs_waiting") == 1:
                    seen_waiting.append(scraped)
                    return
                await asyncio.sleep(0.02)

        async def sessions():
            async with connect(port) as first, connect(port) as second:
                await ask(first)
                await ask(second)
                await asyncio.gather(
                    until_finished(first), until_finished(second), watch()
                )

        asyncio.run(sessions())
        scraped = scrape(port)
    assert seen_waiting, "no scrape saw a run waiting"
    assert value(seen_waiting[0], "blitnoi_run_slots") == 1
    assert value(scraped, 'blitnoi_run_wait_seconds_count{kind="script"}') == 2
    assert value(scraped, 'blitnoi_run_wait_seconds_sum{kind="script"}') >= 0.4
    assert (
        value(scraped, 'blitnoi_run_wait_seconds_bucket{kind="script",le="0.25"}') == 1
    )


SLOW_APP = """\
import time

import blitnoi as st

for step in range(40):
    time.sleep(0.05)
    st.write(step)
"""


def test_a_run_a_newer_one_stops_counts_as_a_rerun(tmp_path):
    with running(tmp_path, SLOW_APP, "--blitnoi.observability.metrics", "true") as (
        _,
        port,
    ):

        async def session():
            async with connect(port) as socket:
                await ask(socket)
                # Once the script shows something, the browser moves on.
                while True:
                    message = ForwardMsg()
                    message.ParseFromString(await socket.recv())
                    if message.WhichOneof("type") == "delta":
                        break
                await ask(socket)
                await until_finished(socket)

        asyncio.run(session())
        scraped = scrape(port)
    runs = 'blitnoi_runs_total{{cause="{}",kind="script",page="/",status="{}"}}'
    assert value(scraped, runs.format("start", "rerun")) == 1
    assert value(scraped, runs.format("interaction", "success")) == 1


APP_METRICS_APP = """\
import prometheus_client

import blitnoi as st


@st.cache_resource
def runs():
    st.ext.metrics.register(prometheus_client.REGISTRY)
    return prometheus_client.Counter(
        "demo_runs", "Runs of the demo.", ["page"],
        registry=st.ext.metrics.registry(),
    )


runs().labels(page="home").inc()
st.write("counted")
"""


def test_the_apps_metrics_are_served_in_both_formats(tmp_path):
    with running(
        tmp_path, APP_METRICS_APP, "--blitnoi.observability.metrics", "true"
    ) as (_, port):

        async def session():
            async with connect(port) as socket:
                for _ in range(3):
                    await run(socket)

        asyncio.run(session())
        scraped = scrape(port)
        metric_set = scrape(port, protobuf=True)
    assert "# TYPE demo_runs counter\n" in scraped
    assert 'demo_runs_total{page="home"} 3.0\n' in scraped
    # The default registry's own families, but those Blitnoï serves.
    assert "python_info" in scraped
    # Once, where Blitnoï reads the process: on Linux and macOS.
    assert scraped.count("# TYPE process_cpu_seconds counter") == (
        sys.platform != "win32"
    )
    assert "process_cpu_seconds_created" not in scraped
    # prometheus_client reads the process from /proc: elsewhere its registry
    # has no family of Blitnoï's, and nothing is left out.
    if sys.platform == "linux":
        assert "left out of /_stcore/metrics" in (tmp_path / "err.txt").read_text(
            encoding="utf-8"
        )
    families = {family.name: family for family in metric_set.metric_families}
    demo = families["demo_runs"]
    assert demo.type == COUNTER
    assert demo.metrics[0].metric_points[0].counter_value.double_value == 3.0
    duration = families["blitnoi_run_duration_seconds"]
    assert duration.type == HISTOGRAM
    histogram = duration.metrics[0].metric_points[0].histogram_value
    assert histogram.count == 3
    assert histogram.buckets[-1].upper_bound == math.inf
    assert histogram.buckets[-1].count == 3


def test_a_token_guards_the_endpoint_but_not_the_health_check(tmp_path):
    with running(
        tmp_path,
        "import blitnoi as st\nst.write('hi')\n",
        "--blitnoi.observability.metrics", "true",
        env={"STREAMLIT_BLITNOI_OBSERVABILITY_METRICS_TOKEN": "s3cret"},
    ) as (_, port):  # fmt: skip
        for token in (None, "wrong"):
            with pytest.raises(urllib.error.HTTPError) as refused:
                scrape(port, token)
            assert refused.value.code == 401
            assert refused.value.headers["WWW-Authenticate"] == "Bearer"
            assert refused.value.read() == b"Unauthorized"
        assert "blitnoi_run_slots" in scrape(port, "s3cret")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health") as ok:
            assert ok.status == 200
    assert "s3cret" not in (tmp_path / "err.txt").read_text(encoding="utf-8")
    assert "s3cret" not in standard_output(tmp_path)


def test_the_token_is_no_flag(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\n", encoding="utf-8")
    finished = subprocess.run(
        [*BLITNOI, str(script), "--blitnoi.observability.metricsToken", "s3cret"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert finished.returncode != 0
    assert "STREAMLIT_BLITNOI_OBSERVABILITY_METRICS_TOKEN" in finished.stderr


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("--blitnoi.observability.logFormat", "xml", 'must be "text" or "json"'),
    ],
)
def test_a_wrong_option_stops_the_server(tmp_path, option, value, message):
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\n", encoding="utf-8")
    finished = subprocess.run(
        [*BLITNOI, str(script), "--server.port", str(free_port()), option, value],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert finished.returncode != 0
    assert message in finished.stderr


def test_an_empty_token_stops_the_server(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\n", encoding="utf-8")
    finished = subprocess.run(
        [*BLITNOI, str(script), "--server.port", str(free_port())],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**os.environ, "STREAMLIT_BLITNOI_OBSERVABILITY_METRICS_TOKEN": ""},
    )
    assert finished.returncode != 0
    assert "metricsToken is empty" in finished.stderr


# --- Traces.


def spans_of(text: str) -> list[dict]:
    """The spans the console exporter wrote, one JSON object each."""
    decoder, spans, index = json.JSONDecoder(), [], 0
    while (start := text.find("{", index)) >= 0:
        try:
            found, index = decoder.raw_decode(text, start)
        except ValueError:
            index = start + 1
            continue
        if isinstance(found, dict) and "context" in found:
            spans.append(found)
    return spans


TRACED_APP = """\
import logging
import time

from opentelemetry import trace

import blitnoi as st


@st.cache_data
def load(n):
    # Busy, not asleep: a run that sleeps lets the next one take its turn.
    end = time.monotonic() + 0.02
    while time.monotonic() < end:
        pass
    return n * 2


with trace.get_tracer("app").start_as_current_span("query the database"):
    logging.getLogger("app").warning("queried")
st.write(load(4))
end = time.monotonic() + 0.4
while time.monotonic() < end:
    pass
if st.query_params.get("boom"):
    raise ValueError("boom")
"""


def test_a_run_is_traced_from_its_request_to_its_end(tmp_path):
    with running(
        tmp_path,
        TRACED_APP,
        "--blitnoi.observability.tracing", "true",
        "--blitnoi.observability.logFormat", "json",
        env={
            "BLITNOI_MAX_CONCURRENT_RUNS": "1",
            "OTEL_TRACES_EXPORTER": "console",
            "OTEL_BSP_SCHEDULE_DELAY": "50",
        },
    ) as (_, port):  # fmt: skip

        async def sessions():
            async with connect(port) as first, connect(port) as second:
                await ask(first)
                await ask(second)
                await asyncio.gather(until_finished(first), until_finished(second))
                await run(first, query_string="boom=1")

        asyncio.run(sessions())
        # Read before the server stops, which Windows does without leaving
        # it the time to export what it holds.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            written = spans_of(standard_output(tmp_path))
            if sum(span["name"] == "run /" for span in written) >= 3:
                break
            time.sleep(0.1)
    spans = spans_of(standard_output(tmp_path))
    by_id = {span["context"]["span_id"]: span for span in spans}
    runs = [span for span in spans if span["name"] == "run /"]
    assert len(runs) == 3
    for run_span in runs:
        assert run_span["kind"] == "SpanKind.SERVER"
        assert run_span["parent_id"] is None
        assert run_span["attributes"]["blitnoi.page"] == "/"
    causes = sorted(span["attributes"]["blitnoi.run.cause"] for span in runs)
    assert causes == ["interaction", "start", "start"]
    # The run that waited for the other one's turn.
    waits = [span for span in spans if span["name"] == "wait"]
    assert len(waits) == 1
    wait = waits[0]
    assert by_id[wait["parent_id"]]["name"] == "run /"
    assert wait_seconds(wait) >= 0.3
    # The app's own span is the script's child, and the cache's miss too;
    # a hit makes no span, and the run counts it.
    scripts = {s["context"]["span_id"] for s in spans if s["name"] == "script"}
    for name in ("query the database", "cache compute __main__.load"):
        assert all(s["parent_id"] in scripts for s in spans if s["name"] == name), name
    assert sum(s["name"] == "cache compute __main__.load" for s in spans) == 1
    assert sorted(s["attributes"]["blitnoi.run.cache_hits"] for s in runs) == [0, 1, 1]
    # The run that raised.
    failed = next(s for s in runs if s["attributes"]["blitnoi.run.status"] == "error")
    assert failed["status"]["status_code"] == "ERROR"
    assert any(event["name"] == "exception" for event in failed["events"])
    # The log's records of a run carry its session and its trace.
    records = [
        json.loads(line)
        for line in (tmp_path / "err.txt").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    queried = [record for record in records if record["message"] == "queried"]
    assert len(queried) == 3
    trace_ids = {s["context"]["trace_id"][2:] for s in runs}
    for record in queried:
        assert record["trace_id"] in trace_ids
        assert record["session_id"]
        assert record["logger"] == "app"


def wait_seconds(span: dict) -> float:
    from datetime import datetime

    def at(text: str) -> float:
        return datetime.fromisoformat(text).timestamp()

    return at(span["end_time"]) - at(span["start_time"])


def test_without_tracing_no_span_is_made(tmp_path):
    with running(
        tmp_path,
        TRACED_APP,
        env={"OTEL_TRACES_EXPORTER": "console", "OTEL_BSP_SCHEDULE_DELAY": "50"},
    ) as (_, port):

        async def session():
            async with connect(port) as socket:
                await run(socket)

        asyncio.run(session())
    names = {span["name"] for span in spans_of(standard_output(tmp_path))}
    # The app's own tracer has no provider: nothing is exported at all.
    assert "script" not in names
    assert not any(name.startswith("run") for name in names)


# --- The JSON log.

BIG_APP = """\
import logging

import blitnoi as st

logging.getLogger("app").info("a run")
st.write("x" * 2_000_000)
"""


def test_every_line_of_the_log_is_json(tmp_path):
    with running(
        tmp_path,
        BIG_APP,
        "--blitnoi.observability.logFormat", "json",
        "--server.maxMessageSize", "1",
    ) as (_, port):  # fmt: skip

        async def session():
            async with connect(port) as socket:
                await run(socket)

        asyncio.run(session())
    lines = [
        line
        for line in (tmp_path / "err.txt").read_text(encoding="utf-8").splitlines()
        if line
    ]
    records = [json.loads(line) for line in lines]
    assert {"time", "level", "logger", "message"} <= set(records[0])
    ran = next(record for record in records if record["message"] == "a run")
    assert ran["session_id"]
    assert "trace_id" not in ran
    # A line of the Rust server's own.
    server = next(
        record
        for record in records
        if record["logger"] == "blitnoi.server"
        and "message size limit" in record["message"]
    )
    assert server["level"] == "WARNING"
    assert server["time"].endswith("Z")


def test_a_handler_the_operator_set_is_kept(tmp_path):
    app = """\
import logging

import blitnoi as st

logging.getLogger("app").warning("a run")
st.write("x")
"""
    sitecustomize = tmp_path / "custom"
    sitecustomize.mkdir()
    (sitecustomize / "sitecustomize.py").write_text(
        "import logging, sys\n"
        "handler = logging.StreamHandler(sys.stderr)\n"
        "handler.setFormatter(logging.Formatter('OPERATOR %(message)s %(session_id)s'))\n"
        "logging.getLogger().addHandler(handler)\n",
        encoding="utf-8",
    )
    with running(
        tmp_path,
        app,
        "--blitnoi.observability.logFormat", "json",
        env={"PYTHONPATH": str(sitecustomize)},
    ) as (_, port):  # fmt: skip

        async def session():
            async with connect(port) as socket:
                await run(socket)

        asyncio.run(session())
    err = (tmp_path / "err.txt").read_text(encoding="utf-8")
    line = next(line for line in err.splitlines() if "a run" in line)
    assert line.startswith("OPERATOR a run ")
    assert len(line.split()) == 4


# --- AppTest (FR-23) and the Python side.


@pytest.fixture
def options():
    set_options = []

    def option(key, value):
        _config._ensure_loaded()
        _config._set_option(key, value, _config._USER_DEFINED)
        set_options.append(key)

    yield option
    _config._reset()
    _observability.configure_for_app_test()


def test_allowed_hosts_without_a_metrics_token_are_warned_of(options, caplog):
    options("server.allowedHosts", ["app.example.com"])
    with caplog.at_level("WARNING", logger=_observability._LOGGER.name):
        _observability.configure()
    assert "blitnoi.observability.metricsToken" in caplog.text
    caplog.clear()
    options("blitnoi.observability.metricsToken", "a long random string")
    with caplog.at_level("WARNING", logger=_observability._LOGGER.name):
        _observability.configure()
    assert "metricsToken" not in caplog.text


def test_the_registry_works_under_app_test():
    pytest.importorskip("prometheus_client")

    def app():
        import blitnoi as st

        registry = st.ext.metrics.registry()
        st.text(f"same={registry is st.ext.metrics.registry()}")

    at = AppTest.from_function(app, default_timeout=60).run()
    assert not at.exception, [exception.value for exception in at.exception]
    assert at.text[0].value == "same=True"


def test_register_refuses_what_is_no_registry():
    from blitnoi.errors import StreamlitAPIException

    with pytest.raises(StreamlitAPIException) as refused:
        _observability.register(object())
    assert refused.value.error_id == "metrics-not-a-registry"


def test_without_prometheus_client_the_registry_says_what_to_install(monkeypatch):
    from blitnoi.errors import StreamlitAPIException

    monkeypatch.setitem(sys.modules, "prometheus_client", None)
    with pytest.raises(StreamlitAPIException) as refused:
        _observability.registry()
    assert refused.value.error_id == "metrics-prometheus-missing"
    assert "blitnoi[metrics]" in str(refused.value)


def test_a_collector_that_raises_is_left_out():
    prometheus_client = pytest.importorskip("prometheus_client")
    registry = prometheus_client.CollectorRegistry()
    prometheus_client.Gauge("kept", "Kept.", registry=registry).set(2)

    class Broken:
        def collect(self):
            raise RuntimeError("broken")

        def describe(self):
            return []

    registry.register(Broken())
    _observability.register(registry)
    try:
        families = {
            family[0]: family for family in _observability.app_metric_families()
        }
    finally:
        _observability._registries.remove(registry)
    assert families["kept"][4][0][1] == 2.0


def test_the_apps_families_are_converted():
    prometheus_client = pytest.importorskip("prometheus_client")
    registry = prometheus_client.CollectorRegistry()
    histogram = prometheus_client.Histogram(
        "latency_seconds", "Latency.", ["route"], buckets=(0.1, 1.0), registry=registry
    )
    histogram.labels(route="a").observe(0.5)
    prometheus_client.Info("build", "Build.", registry=registry).info({"commit": "abc"})
    prometheus_client.Enum(
        "phase", "Phase.", states=["up", "down"], registry=registry
    ).state("up")
    families = {
        family[0]: family
        for family in [_observability._family(f) for f in registry.collect()]
    }
    _, kind, _, unit, metrics = families["latency_seconds"]
    # prometheus_client gives a unit only when the metric names one.
    assert (kind, unit) == ("histogram", "")
    labels, _, buckets, total, count = metrics[0]
    assert labels == [("route", "a")]
    assert buckets == [(0.1, 0.0), (1.0, 1.0), (math.inf, 1.0)]
    assert (total, count) == (0.5, 1.0)
    assert families["build"][4][0][0] == [("commit", "abc")]
    assert families["build"][1] == "info"
    # A state set, as the gauges it is made of.
    assert families["phase"][1] == "gauge"
    assert sorted(metric[:2] for metric in families["phase"][4]) == [
        ([("phase", "down")], 0.0),
        ([("phase", "up")], 1.0),
    ]


@pytest.fixture(scope="module")
def exported():
    """The spans of this process, in memory: OpenTelemetry takes one tracer
    provider per process."""
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(TracerProvider())
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


def test_app_test_makes_the_spans_of_a_run(exported, options):
    options("blitnoi.observability.tracing", True)
    exported.clear()

    def app():
        import time  # pylint: disable=reimported

        from opentelemetry import trace

        import blitnoi as st

        @st.cache_data
        def square(n):
            time.sleep(0.01)
            return n * n

        with trace.get_tracer("app").start_as_current_span("app work"):
            st.text(str(square(3)))
        st.text(str(square(3)))

    at = AppTest.from_function(app, default_timeout=60).run()
    assert at.text[0].value == "9"
    spans = {span.name: span for span in exported.get_finished_spans()}
    run_span, script = spans["run /"], spans["script"]
    assert run_span.attributes["blitnoi.run.cause"] == "start"
    assert run_span.attributes["blitnoi.run.status"] == "success"
    assert run_span.attributes["blitnoi.run.cache_hits"] == 1
    assert script.parent.span_id == run_span.context.span_id
    assert spans["app work"].parent.span_id == script.context.span_id
    compute = next(
        span
        for name, span in spans.items()
        if name.startswith("cache compute ") and name.endswith("square")
    )
    assert compute.parent.span_id == spans["app work"].context.span_id
    assert compute.attributes["blitnoi.cache.type"] == "st_cache_data"
    exported.clear()
    at.run()
    assert (
        exported.get_finished_spans()[-1].attributes["blitnoi.run.cause"]
        == "interaction"
    )


def test_parallel_fragments_and_tasks_keep_the_trace(exported, options):
    options("blitnoi.observability.tracing", True)
    exported.clear()

    def app():
        import time  # pylint: disable=reimported

        from opentelemetry import trace

        import blitnoi as st

        tracer = trace.get_tracer("app")

        @st.fragment(parallel=True)
        def side():
            with tracer.start_as_current_span("in the fragment"):
                st.text("side")

        def slow():
            with tracer.start_as_current_span("in the task"):
                return 1

        side()
        task = st.ext.background_task(slow)
        while not task.done:
            time.sleep(0.01)

    AppTest.from_function(app, default_timeout=60).run()
    spans = {span.name: span for span in exported.get_finished_spans()}
    script = spans["script"]
    assert spans["in the fragment"].parent.span_id == script.context.span_id
    task = next(span for name, span in spans.items() if name.startswith("task "))
    assert task.parent is None
    assert task.links[0].context.span_id == script.context.span_id
    assert spans["in the task"].parent.span_id == task.context.span_id


def test_without_tracing_app_test_makes_no_span(exported, options):
    options("blitnoi.observability.tracing", False)
    exported.clear()

    def app():
        import blitnoi as st

        st.text("x")

    AppTest.from_function(app, default_timeout=60).run()
    assert not [s for s in exported.get_finished_spans() if s.name.startswith("run")]


# --- The dashboard (criterion 12).


def test_the_dashboard_names_only_metrics_the_server_serves(tmp_path):
    dashboard = json.loads(
        (ROOT / "docs" / "observability" / "grafana-dashboard.json").read_text(
            encoding="utf-8"
        )
    )
    expressions = [
        target["expr"]
        for panel in dashboard["panels"]
        for target in panel.get("targets", [])
    ]
    assert expressions
    import re

    names = {
        name
        for expr in expressions
        for name in re.findall(r"\b((?:blitnoi|process|active)_[a-z_]+)", expr)
    }
    # As the benchmarks run it: on Blitnoï, one line changed.
    app = (
        (ROOT / "bench" / "apps" / "showcase.py")
        .read_text(encoding="utf-8")
        .replace("import streamlit as st", "import blitnoi as st")
    )
    with running(
        tmp_path,
        app,
        "--blitnoi.observability.metrics", "true",
        "--blitnoi.overload.maxWait", "5",
        env={"BLITNOI_MAX_CONCURRENT_RUNS": "2"},
    ) as (_, port):  # fmt: skip

        async def session():
            async with connect(port) as socket:
                await run(socket)
                await run(socket)

        asyncio.run(session())
        scraped = scrape(port)
    served = {line.split("{")[0].split(" ")[0] for line in scraped.splitlines()}
    if sys.platform == "win32":
        # The process's own families are read on Linux and macOS.
        names = {name for name in names if not name.startswith("process_")}
    for name in names:
        assert any(serving == name or serving.startswith(name) for serving in served), (
            f"{name} is not served"
        )
