# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Server snapshot quota configuration through TOML, environment and flags."""

import pytest

from blitnoi import _config, cli
from blitnoi.errors import StreamlitAPIException

OPTION = "blitnoi.protocol.mediaSnapshotMaxBytes"


@pytest.fixture(autouse=True)
def reset_config():
    _config.load(None, {})
    yield
    _config.load(None, {})


def test_snapshot_quota_default_and_toml(tmp_path):
    script = tmp_path / "app.py"
    assert cli._http_options(str(script), 8501)["media_snapshot_max_bytes"] == 1 << 30
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit/config.toml").write_text(
        "[blitnoi.protocol]\nmediaSnapshotMaxBytes = 8192\n", encoding="utf-8"
    )
    _config.load(str(script), {})
    assert cli._http_options(str(script), 8501)["media_snapshot_max_bytes"] == 8192


def test_snapshot_quota_environment_and_flag_precedence(monkeypatch):
    monkeypatch.setenv("STREAMLIT_BLITNOI_PROTOCOL_MEDIA_SNAPSHOT_MAX_BYTES", "16384")
    flags, _ = _config.options_from_command_line([])
    _config.load(None, flags)
    assert cli._http_options("app.py", 8501)["media_snapshot_max_bytes"] == 16384
    flags, _ = _config.options_from_command_line([f"--{OPTION}", "32768"])
    _config.load(None, flags)
    assert cli._http_options("app.py", 8501)["media_snapshot_max_bytes"] == 32768


@pytest.mark.parametrize("value", [4096, (1 << 64) - 1])
def test_snapshot_quota_accepts_bounds(value):
    _config.load(None, {OPTION: value})
    assert cli._http_options("app.py", 8501)["media_snapshot_max_bytes"] == value


@pytest.mark.parametrize(
    "value", [True, False, None, "8192", 4096.5, -1, 0, 4095, 1 << 64]
)
def test_snapshot_quota_rejects_invalid_values(value):
    _config.load(None, {OPTION: value})
    with pytest.raises(SystemExit, match="mediaSnapshotMaxBytes"):
        cli._http_options("app.py", 8501)


def test_snapshot_quota_cannot_be_changed_by_scripts():
    with pytest.raises(StreamlitAPIException, match="cannot be set on the fly"):
        _config.set_option(OPTION, 4096)
