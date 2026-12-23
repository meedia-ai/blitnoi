# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The startup of `blitnoi run`, and the commands that answer without one,
in-process."""

import contextlib

import pytest

import blitnoi
from blitnoi import _blitnoi, _config, _skills, cli


class _Libc:
    """A C library whose `mallopt` records its calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def mallopt(self, option: int, value: int) -> int:
        self.calls.append((option, value))
        return 1


@pytest.fixture
def libc(monkeypatch):
    fake = _Libc()
    monkeypatch.setattr(cli.ctypes, "CDLL", lambda name: fake)
    monkeypatch.setattr(cli.sys, "platform", "linux")
    monkeypatch.delenv("MALLOC_ARENA_MAX", raising=False)
    monkeypatch.delenv("GLIBC_TUNABLES", raising=False)
    return fake


def test_malloc_gets_two_arenas(libc):
    cli._limit_malloc_arenas()

    assert libc.calls == [(-8, 2)]


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("MALLOC_ARENA_MAX", "4"),
        ("GLIBC_TUNABLES", "glibc.malloc.arena_max=4"),
    ],
)
def test_an_arena_setting_of_the_environment_wins(libc, monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)

    cli._limit_malloc_arenas()

    assert libc.calls == []


def test_other_systems_keep_their_allocator(libc, monkeypatch):
    monkeypatch.setattr(cli.sys, "platform", "darwin")

    cli._limit_malloc_arenas()

    assert libc.calls == []


def test_arrow_allocates_with_malloc(monkeypatch):
    monkeypatch.delenv("ARROW_DEFAULT_MEMORY_POOL", raising=False)

    cli._keep_arrow_on_malloc()

    assert cli.os.environ["ARROW_DEFAULT_MEMORY_POOL"] == "system"


def test_an_arrow_pool_of_the_environment_wins(monkeypatch):
    monkeypatch.setenv("ARROW_DEFAULT_MEMORY_POOL", "jemalloc")

    cli._keep_arrow_on_malloc()

    assert cli.os.environ["ARROW_DEFAULT_MEMORY_POOL"] == "jemalloc"


def test_one_run_at_a_time_with_the_interpreter_lock(monkeypatch):
    monkeypatch.delenv("BLITNOI_MAX_CONCURRENT_RUNS", raising=False)
    monkeypatch.setattr(cli.sys, "_is_gil_enabled", lambda: True, raising=False)

    assert cli.max_concurrent_runs() == 1


def test_a_run_per_core_without_the_interpreter_lock(monkeypatch):
    monkeypatch.delenv("BLITNOI_MAX_CONCURRENT_RUNS", raising=False)
    monkeypatch.setattr(cli.sys, "_is_gil_enabled", lambda: False, raising=False)
    monkeypatch.setattr(cli.os, "process_cpu_count", lambda: 6, raising=False)

    assert cli.max_concurrent_runs() == 6


def test_one_run_when_the_cores_are_unknown(monkeypatch):
    monkeypatch.delenv("BLITNOI_MAX_CONCURRENT_RUNS", raising=False)
    monkeypatch.setattr(cli.sys, "_is_gil_enabled", lambda: False, raising=False)
    monkeypatch.setattr(cli.os, "process_cpu_count", lambda: None, raising=False)

    assert cli.max_concurrent_runs() == 1


@pytest.mark.parametrize(("value", "expected"), [("4", 4), ("0", 0), (" 2 ", 2)])
def test_the_environment_sets_the_number_of_runs(monkeypatch, value, expected):
    monkeypatch.setenv("BLITNOI_MAX_CONCURRENT_RUNS", value)

    assert cli.max_concurrent_runs() == expected


def test_a_wrong_number_of_runs_is_ignored(monkeypatch, capsys):
    monkeypatch.setenv("BLITNOI_MAX_CONCURRENT_RUNS", "many")
    monkeypatch.setattr(cli.sys, "_is_gil_enabled", lambda: True, raising=False)

    assert cli.max_concurrent_runs() == 1
    assert "BLITNOI_MAX_CONCURRENT_RUNS" in capsys.readouterr().err


# `blitnoi --version` and `blitnoi version`, which `streamlit` also has.


def _version_output(argv: list[str], capsys) -> str:
    """What the command prints; `--version` leaves through argparse, which
    exits, and the subcommand returns."""
    try:
        cli.main(argv)
    except SystemExit as stopped:
        code = stopped.code
    else:
        code = None
    assert code in {0, None}
    return capsys.readouterr().out


@pytest.mark.parametrize("argv", [["--version"], ["version"]])
def test_the_version_is_blitnoi_s_with_the_streamlit_api_it_has(argv, capsys):
    """Both forms of the command name Blitnoï and its version, then the
    version of the Streamlit whose API it has, which `st.__version__` gives a
    script (docs/specs/extensions_policy.md, P-4)."""
    assert _version_output(argv, capsys) == (
        f"Blitnoï, version {_blitnoi.__version__} "
        f"(Streamlit API {blitnoi.__version__})\n"
    )


# The URLs printed once the server listens.


skills_updates: list[bool] = []


@pytest.fixture
def announce(monkeypatch, capsys):
    """Announces a server on port 8501 with the given flags, at once and
    without a network; returns what it printed and the page it opened."""
    opened: list[str] = []
    monkeypatch.setattr(cli.socket, "create_connection", _connected)
    monkeypatch.setattr(cli.threading, "Thread", _Inline)
    monkeypatch.setattr(cli, "_internal_ip", lambda: "10.0.0.5")
    monkeypatch.setattr(cli, "_external_ip", lambda: "203.0.113.7")
    monkeypatch.setattr(cli, "_open_browser", opened.append)
    # The home's skills are not the test's: the update is recorded.
    monkeypatch.setattr(
        _skills,
        "update_global_skills_in_background",
        lambda *, headless: skills_updates.append(headless),
    )

    def run(**flags) -> tuple[list[str], list[str]]:
        _config.load(None, {"server.port": 8501, **flags})
        cli._announce_when_listening(*cli._listen_address()[::2])
        lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
        return [line for line in lines if "URL" in line], opened

    yield run
    _config.load(None, {})


@contextlib.contextmanager
def _connected(address, timeout):
    yield None


class _Inline:
    def __init__(self, target, name, daemon) -> None:
        self.target = target

    def start(self) -> None:
        self.target()


def test_a_specific_address_is_the_url(announce):
    urls, _ = announce(**{"server.address": "127.0.0.1", "server.headless": True})

    assert urls == ["URL: http://127.0.0.1:8501"]


def test_a_wildcard_browser_address_names_the_listening_address(announce):
    urls, _ = announce(
        **{
            "server.address": "127.0.0.1",
            "browser.serverAddress": "0.0.0.0",
            "server.headless": True,
        }
    )

    assert urls == ["URL: http://127.0.0.1:8501"]


def test_a_browser_address_is_the_url(announce):
    urls, _ = announce(
        **{"browser.serverAddress": "app.example.com", "server.headless": True}
    )

    assert urls == ["URL: http://app.example.com:8501"]


def test_a_headless_server_on_every_interface_names_its_external_url(announce):
    urls, _ = announce(**{"server.headless": True})

    assert urls == [
        "Local URL: http://localhost:8501",
        "Network URL: http://10.0.0.5:8501",
        "External URL: http://203.0.113.7:8501",
    ]


def test_a_server_with_a_browser_names_no_external_url(announce, monkeypatch):
    monkeypatch.setattr(cli, "_headless", lambda: False)

    urls, opened = announce(**{"browser.serverAddress": "::"})

    assert urls == [
        "Local URL: http://localhost:8501",
        "Network URL: http://10.0.0.5:8501",
    ]
    assert opened == ["http://localhost:8501"]


def test_a_start_updates_the_global_skill_unless_headless(announce, monkeypatch):
    """Streamlit 1.68 (#18019): once the server listens, the meta-skill an
    older Blitnoï installed in the home folder is brought up to date, which
    `update_global_skills_in_background` skips when headless."""
    skills_updates.clear()
    monkeypatch.setattr(cli, "_headless", lambda: False)
    announce()
    monkeypatch.setattr(cli, "_headless", lambda: True)
    announce()

    assert skills_updates == [False, True]


def test_the_agent_api_s_urls_are_printed_when_it_is_on(announce, monkeypatch, capsys):
    """Streamlit 1.69 (#18335)."""
    monkeypatch.setattr(_skills, "print_recommendation", lambda: None)
    printed: list[str] = []
    monkeypatch.setattr("builtins.print", lambda *parts, **_: printed.extend(parts))
    options = {
        "server.address": "127.0.0.1",
        "server.headless": True,
        "server.baseUrlPath": "base",
    }

    announce(**options)
    assert not any("Agent API" in part or "MCP" in part for part in printed)

    announce(**options, **{"server.enableAgentApi": True})
    text = "\n".join(printed)
    url = "http://127.0.0.1:8501/base/_stcore/agent"
    assert f"  Agent API: {url}/openapi.json" in text
    assert f"  MCP Server: {url}/mcp" in text


def test_the_welcome_message_can_be_hidden(announce):
    urls, _ = announce(**{"logger.hideWelcomeMessage": True, "server.headless": True})

    assert urls == []


def test_the_external_address_is_what_the_check_answers(monkeypatch):
    answers = iter([OSError("unreachable"), b"203.0.113.7\n"])

    def urlopen(url, timeout):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return contextlib.nullcontext(_Body(answer))

    monkeypatch.setattr("urllib.request.urlopen", urlopen)

    assert cli._external_ip() == "203.0.113.7"


def test_an_answer_that_is_no_address_gives_none(monkeypatch, capsys):
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda url, timeout: contextlib.nullcontext(_Body(b"<html>")),
    )

    assert cli._external_ip() is None
    assert "Did not auto detect external IP." in capsys.readouterr().err


class _Body:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def read(self) -> bytes:
        return self.data


@pytest.mark.parametrize(
    ("websockets", "uvicorn", "warns"),
    [
        ("17.0", "0.51.0", True),
        ("16.1", "0.40.0", True),
        ("16.1.1", "0.40.0", False),
        ("16.0", "0.40.0", False),
        ("17.0", "0.52.0", False),
    ],
)
def test_serving_an_app_warns_of_a_websockets_uvicorn_mismatch(
    monkeypatch, caplog, websockets, uvicorn, warns
):
    """As Streamlit 1.66 (#17115): uvicorn before 0.52.0 with a websockets
    that decodes headers as ISO-8859-1 can abort the WebSocket handshake."""
    import importlib.metadata

    versions = {"websockets": websockets, "uvicorn": uvicorn}
    monkeypatch.setattr(importlib.metadata, "version", versions.__getitem__)
    with caplog.at_level("WARNING", logger="blitnoi.cli"):
        cli._warn_of_uvicorn_websockets_mismatch()
    assert bool(caplog.records) is warns
    if warns:
        assert f"websockets {websockets} with uvicorn {uvicorn}" in caplog.text
