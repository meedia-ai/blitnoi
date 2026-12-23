# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The options of the headers that protect the viewers (docs/security.md):
`blitnoi.security.frameAncestors`, `hstsMaxAge` and `hstsIncludeSubDomains`,
as `blitnoi run` hands them to the server."""

import pytest

from blitnoi import _config, cli
from blitnoi.errors import StreamlitAPIException

FRAME = "blitnoi.security.frameAncestors"


@pytest.fixture(autouse=True)
def reset_config():
    _config.load(None, {})
    yield
    _config.load(None, {})


def options(**overrides):
    _config.load(None, overrides)
    return cli._http_options("app.py", 8501)


def test_defaults_frame_the_app_in_its_own_origin_alone_without_hsts():
    http = options()
    assert http["frame_ancestors"] == ["'self'"]
    assert http["hsts_max_age_secs"] == 0
    assert http["hsts_include_subdomains"] is False


def test_keywords_take_their_quotes_and_origins_are_kept():
    http = options(**{FRAME: ["self", "https://intranet.example.org", "self"]})
    assert http["frame_ancestors"] == ["'self'", "https://intranet.example.org"]
    assert options(**{FRAME: ["NONE"]})["frame_ancestors"] == ["'none'"]


@pytest.mark.parametrize(
    "source",
    ["https:", "https://*.example.org", "http://localhost:8080", "intranet.local"],
)
def test_sources_of_csp_are_accepted(source):
    assert options(**{FRAME: [source]})["frame_ancestors"] == [source]


def test_a_star_lets_any_page_frame_the_app():
    assert options(**{FRAME: ["'self'", "*"]})["frame_ancestors"] == []


@pytest.mark.parametrize(
    "source",
    ["https://a.example; script-src *", "a.example b.example", "'unsafe-inline'", ""],
)
def test_what_is_no_source_stops_the_server(source):
    with pytest.raises(SystemExit, match="frameAncestors"):
        options(**{FRAME: [source]})


def test_none_goes_alone():
    with pytest.raises(SystemExit, match="'none' goes alone"):
        options(**{FRAME: ["none", "https://a.example"]})


def test_the_origins_that_talk_to_the_app_may_frame_it():
    http = options(
        **{"client.allowedOrigins": ["https://portal.example", "not a source!"]}
    )
    assert http["frame_ancestors"] == ["'self'", "https://portal.example"]
    # 'none' says no page, whatever else would.
    http = options(
        **{FRAME: ["none"], "client.allowedOrigins": ["https://portal.example"]}
    )
    assert http["frame_ancestors"] == ["'none'"]


def test_hsts_from_the_environment_and_flags(monkeypatch):
    monkeypatch.setenv("STREAMLIT_BLITNOI_SECURITY_HSTS_MAX_AGE", "600")
    flags, _ = _config.options_from_command_line([])
    _config.load(None, flags)
    assert cli._http_options("app.py", 8501)["hsts_max_age_secs"] == 600
    flags, _ = _config.options_from_command_line(
        [
            "--blitnoi.security.hstsMaxAge",
            "31536000",
            "--blitnoi.security.hstsIncludeSubDomains",
            "true",
        ]
    )
    _config.load(None, flags)
    http = cli._http_options("app.py", 8501)
    assert http["hsts_max_age_secs"] == 31536000
    assert http["hsts_include_subdomains"] is True


def test_frame_ancestors_from_config_toml(tmp_path):
    script = tmp_path / "app.py"
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit/config.toml").write_text(
        '[blitnoi.security]\nframeAncestors = ["self", "https://intranet.example"]\n',
        encoding="utf-8",
    )
    _config.load(str(script), {})
    assert cli._http_options(str(script), 8501)["frame_ancestors"] == [
        "'self'",
        "https://intranet.example",
    ]


@pytest.mark.parametrize("value", [-1, True, 1.5, "600"])
def test_hsts_max_age_rejects_what_is_no_number_of_seconds(value):
    with pytest.raises(SystemExit, match="hstsMaxAge"):
        options(**{"blitnoi.security.hstsMaxAge": value})


def test_scripts_cannot_change_them():
    with pytest.raises(StreamlitAPIException, match="cannot be set on the fly"):
        _config.set_option(FRAME, ["*"])
