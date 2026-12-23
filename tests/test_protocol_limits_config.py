# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The administrative limits of the session protocol: configured at startup,
validated by the server, visible with the protocol's metrics
(docs/session-protocol.md; docs/specs/session_protocol.md, R-12 and R-15)."""

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from blitnoi import _config, _config_extensions, cli
from blitnoi.errors import StreamlitAPIException

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", ROOT / "frontend/build-session")
)


@pytest.fixture(autouse=True)
def reset_config():
    _config.load(None, {})
    yield
    _config.load(None, {})


def test_every_limit_has_an_option_with_the_server_s_default(tmp_path):
    options = cli._http_options(str(tmp_path / "app.py"), 8501)["protocol_limits"]
    assert set(options) == set(cli.PROTOCOL_LIMITS)
    assert options["creditBytes"] == 262144
    assert options["chunkWorkers"] == 16
    assert options["ackTimeoutSecs"] == 30
    assert options["commandRatePerSec"] == 50
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit/config.toml").write_text(
        "[blitnoi.protocol]\ncreditBytes = 524288\nchunkWorkers = 4\n", encoding="utf-8"
    )
    _config.load(str(tmp_path / "app.py"), {})
    options = cli._http_options(str(tmp_path / "app.py"), 8501)["protocol_limits"]
    assert (options["creditBytes"], options["chunkWorkers"]) == (524288, 4)


def test_limits_come_from_the_environment_and_flags(monkeypatch):
    monkeypatch.setenv("STREAMLIT_BLITNOI_PROTOCOL_UPDATE_BATCH_SIZE", "32")
    flags, _ = _config.options_from_command_line(["--blitnoi.protocol.maxNodes", "500"])
    _config.load(None, flags)
    options = cli._http_options("app.py", 8501)["protocol_limits"]
    assert (options["updateBatchSize"], options["maxNodes"]) == (32, 500)


@pytest.mark.parametrize("value", [True, None, "64", 4.5, -1])
def test_limits_must_be_whole_numbers(value):
    _config.load(None, {"blitnoi.protocol.maxNodes": value})
    with pytest.raises(SystemExit, match="maxNodes"):
        cli._http_options("app.py", 8501)


def test_limits_cannot_be_changed_by_scripts():
    with pytest.raises(StreamlitAPIException, match="cannot be set on the fly"):
        _config.set_option("blitnoi.protocol.creditBytes", 4096)


def _server(tmp_path, port, *flags):
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\nst.text('READY')\n", encoding="utf-8")
    args = [
        "run",
        str(script),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        *flags,
    ]
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                f"from pathlib import Path; from blitnoi import cli; "
                f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); cli.main({args!r})"
            ),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


@pytest.mark.skipif(
    not (FRONTEND / "index.html").is_file(), reason="build the session frontend first"
)
@pytest.mark.parametrize(
    ("flag", "value", "reason"),
    [
        ("creditBytes", "1024", "between"),
        ("frameBytes", "1048576", "frameBytes cannot exceed creditBytes"),
        ("memoryBytes", "8388608", "memoryBytes cannot be below contentBytes"),
    ],
)
def test_the_server_refuses_out_of_range_or_inconsistent_limits(
    tmp_path, flag, value, reason
):
    from server_utils import free_port

    process = _server(tmp_path, free_port(), f"--blitnoi.protocol.{flag}", value)
    _, err = process.communicate(timeout=60)
    assert process.returncode != 0
    assert reason in err, err


@pytest.mark.skipif(
    not (FRONTEND / "index.html").is_file(), reason="build the session frontend first"
)
def test_the_metrics_show_the_limits_and_the_protocol_s_counters(tmp_path):
    sync_api = pytest.importorskip("playwright.sync_api")
    expect, sync_playwright = sync_api.expect, sync_api.sync_playwright
    from server_utils import free_port, server

    port = free_port()
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\nst.text('READY')\n", encoding="utf-8")
    args = [
        "run", str(script), "--server.port", str(port), "--server.headless", "true",
        "--blitnoi.protocol.creditBytes", "131072",
    ]  # fmt: skip
    command = [
        sys.executable,
        "-c",
        (
            f"from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); cli.main({args!r})"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("READY", exact=True)).to_be_visible(timeout=15000)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/_stcore/metrics"
            ) as response:
                metrics = response.read().decode()
            if 'blitnoi_protocol_connections_total{event="welcomed"} 1' in metrics:
                break
            time.sleep(0.1)
        browser.close()
    assert "blitnoi_protocol_credit_limit_bytes 131072" in metrics
    assert "blitnoi_protocol_sessions 1" in metrics
    assert "blitnoi_protocol_content_limit_bytes 536870912" in metrics
    assert "blitnoi_protocol_accounted_limit_bytes 2147483648" in metrics
    assert "blitnoi_protocol_media_snapshot_limit_bytes 1073741824" in metrics
    assert 'blitnoi_protocol_connections_total{event="welcomed"} 1' in metrics
    assert (
        "# HELP blitnoi_protocol_refusals" in metrics
        or "blitnoi_protocol_refusals" not in metrics
    )


def test_the_server_serves_the_session_frontend(monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setattr(cli, "_SESSION_FRONTEND_DIR", tmp_path)
    assert cli._frontend_dir() == tmp_path
    assert "session_protocol" not in cli._http_options("app.py", 8501)


def test_a_missing_frontend_stops_the_server(monkeypatch, tmp_path):
    """A checkout builds it with scripts/build-session-frontend.py."""
    monkeypatch.setattr(cli, "_SESSION_FRONTEND_DIR", tmp_path / "missing")
    with pytest.raises(SystemExit, match=r"build-session-frontend\.py"):
        cli._frontend_dir()


@pytest.mark.parametrize(
    "key",
    [
        "blitnoi.protocol.enabled",
        "blitnoi.sessions.resumeOnReload",
        "blitnoi.sessions.resumeAcrossVersions",
    ],
)
def test_a_removed_option_stops_the_server(monkeypatch, tmp_path, key):
    """Wherever it is set: a deployment does not run believing it applies."""
    with pytest.raises(SystemExit, match="no longer exists"):
        _config.options_from_command_line([f"--{key}", "false"])
    monkeypatch.setenv(_config_extensions.env_var(key), "false")
    with pytest.raises(SystemExit, match="environment variable"):
        _config.options_from_command_line([])
    monkeypatch.delenv(_config_extensions.env_var(key))
    section, name = key.rsplit(".", 1)
    script = tmp_path / "app.py"
    script.write_text("", encoding="utf-8")
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        f"[{section}]\n{name} = false\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match=r"config\.toml"):
        _config.load(str(script), {})
