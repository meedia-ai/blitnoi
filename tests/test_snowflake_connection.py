# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Parts adapted from Streamlit's
# `lib/tests/streamlit/connections/snowflake_connection_test.py` for Blitnoï.
"""`st.connection("snowflake")` in Snowpark Container Services, without any
other configuration: the container's environment and service token
(Streamlit 1.68, #18118). The connector is faked, as in Streamlit's tests."""

from __future__ import annotations

import pathlib
import sys
import types
from contextlib import contextmanager
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from blitnoi._secrets import AttrDict
from blitnoi.connections.snowflake_connection import SnowflakeConnection
from blitnoi.errors import StreamlitAPIException

_MODULE = "blitnoi.connections.snowflake_connection"


def _snowflake_connector_modules() -> dict[str, types.ModuleType]:
    snowflake_mod = types.ModuleType("snowflake")
    connector_mod = types.ModuleType("snowflake.connector")
    connector_mod.Error = type("SnowflakeError", (Exception,), {})  # type: ignore[attr-defined]
    connector_mod.connect = MagicMock()  # type: ignore[attr-defined]
    constants_mod = types.ModuleType("snowflake.connector.constants")
    constants_mod.CONNECTIONS_FILE = pathlib.Path("/nonexistent/connections.toml")  # type: ignore[attr-defined]
    constants_mod.CONFIG_FILE = pathlib.Path("/nonexistent/config.toml")  # type: ignore[attr-defined]
    connector_mod.constants = constants_mod  # type: ignore[attr-defined]
    version_mod = types.ModuleType("snowflake.connector.version")
    version_mod.VERSION = (3, 11, 0, None)  # type: ignore[attr-defined]
    connector_mod.version = version_mod  # type: ignore[attr-defined]
    snowflake_mod.connector = connector_mod  # type: ignore[attr-defined]
    return {
        "snowflake": snowflake_mod,
        "snowflake.connector": connector_mod,
        "snowflake.connector.constants": constants_mod,
        "snowflake.connector.version": version_mod,
    }


@pytest.fixture(autouse=True)
def _clear_container_env(monkeypatch):
    """The developer's own Snowflake environment stays out of the tests."""
    for name in (
        "SNOWFLAKE_CONNECTIONS",
        "SNOWFLAKE_ACCOUNT",
        "SNOWFLAKE_HOST",
        "SNOWFLAKE_DATABASE",
        "SNOWFLAKE_SCHEMA",
        "SNOWFLAKE_PROTOCOL",
        "SNOWFLAKE_PORT",
    ):
        monkeypatch.delenv(name, raising=False)


@contextmanager
def _patched_snowflake(secrets=None):
    """The connector faked, and the secrets given; yields the connector."""
    modules = _snowflake_connector_modules()
    with (
        patch.dict(sys.modules, modules),
        patch(f"{_MODULE}.running_in_sis", MagicMock(return_value=False)),
        patch(
            f"{_MODULE}.SnowflakeConnection._secrets",
            PropertyMock(return_value=AttrDict(secrets or {})),
        ),
    ):
        yield modules["snowflake.connector"]


@contextmanager
def _patched_container_env(
    tmp_path, monkeypatch, *, extra_env=None, token_file_exists=True
):
    """The container's variables and its service token file; yields the
    file, which exists only with `token_file_exists`."""
    token_file = tmp_path / "token"
    if token_file_exists:
        token_file.write_text("service-token\n", encoding="utf-8")
    env = {
        "SNOWFLAKE_ACCOUNT": "acct",
        "SNOWFLAKE_HOST": "acct.example.com",
        **(extra_env or {}),
    }
    with monkeypatch.context() as patched:
        for name, value in env.items():
            patched.setenv(name, value)
        patched.setattr(f"{_MODULE}.SNOWPARK_CONNECTION_TOKEN_FILE", str(token_file))
        yield token_file


def test_the_container_environment_makes_the_connection(tmp_path, monkeypatch):
    with (
        _patched_snowflake() as connector,
        _patched_container_env(
            tmp_path, monkeypatch, extra_env={"SNOWFLAKE_DATABASE": "db"}
        ) as token_file,
    ):
        SnowflakeConnection("snowflake")
    connector.connect.assert_called_once_with(
        authenticator="oauth",
        ocsp_fail_open=True,
        client_session_keep_alive=True,
        account="acct",
        host="acct.example.com",
        database="db",
        token_file_path=str(token_file),
    )


def test_arguments_override_the_container_s_parameters(tmp_path, monkeypatch):
    with (
        _patched_snowflake() as connector,
        _patched_container_env(
            tmp_path, monkeypatch, extra_env={"SNOWFLAKE_DATABASE": "db"}
        ) as token_file,
    ):
        SnowflakeConnection("snowflake", warehouse="wh", database="other")
    kwargs = connector.connect.call_args.kwargs
    assert kwargs["warehouse"] == "wh"
    assert kwargs["database"] == "other"
    assert kwargs["token_file_path"] == str(token_file)
    assert "token" not in kwargs


@pytest.mark.parametrize("constant_name", ["CONNECTIONS_FILE", "CONFIG_FILE"])
def test_a_connector_configuration_file_comes_first(
    tmp_path, monkeypatch, constant_name
):
    config_file = tmp_path / "connector_config.toml"
    config_file.write_text("", encoding="utf-8")
    with (
        _patched_snowflake() as connector,
        _patched_container_env(tmp_path, monkeypatch),
        patch.object(
            sys.modules["snowflake.connector.constants"], constant_name, config_file
        ),
    ):
        SnowflakeConnection("snowflake")
    connector.connect.assert_called_once_with()


@pytest.mark.parametrize(
    ("snowflake_connections", "uses_fallback"), [("{}", False), (None, True)]
)
def test_snowflake_connections_comes_first(
    tmp_path, monkeypatch, snowflake_connections, uses_fallback
):
    extra_env = (
        {}
        if snowflake_connections is None
        else {"SNOWFLAKE_CONNECTIONS": snowflake_connections}
    )
    with (
        _patched_snowflake() as connector,
        _patched_container_env(
            tmp_path, monkeypatch, extra_env=extra_env
        ) as token_file,
    ):
        SnowflakeConnection("snowflake")
    if uses_fallback:
        assert connector.connect.call_args.kwargs["token_file_path"] == str(token_file)
    else:
        connector.connect.assert_called_once_with()


@pytest.mark.parametrize("empty_var", ["SNOWFLAKE_ACCOUNT", "SNOWFLAKE_HOST"])
def test_an_empty_variable_counts_as_none(tmp_path, monkeypatch, empty_var):
    with (
        _patched_snowflake() as connector,
        _patched_container_env(tmp_path, monkeypatch, extra_env={empty_var: ""}),
    ):
        SnowflakeConnection("snowflake")
    connector.connect.assert_called_once_with()


@pytest.mark.parametrize(
    ("skip_reason", "expected_message"),
    [
        ("snowflake_connections", "SNOWFLAKE_CONNECTIONS"),
        ("config_file", "configuration file exists"),
        ("old_connector", "3.11.0 or later is required"),
    ],
)
def test_a_fallback_skipped_in_a_container_says_why(
    tmp_path, monkeypatch, skip_reason, expected_message
):
    config_file = tmp_path / "config.toml"
    config_file.write_text("", encoding="utf-8")
    extra_env = (
        {"SNOWFLAKE_CONNECTIONS": "{}"}
        if skip_reason == "snowflake_connections"
        else {}
    )
    with (
        _patched_snowflake(),
        _patched_container_env(tmp_path, monkeypatch, extra_env=extra_env),
        patch(f"{_MODULE}._LOGGER") as logger,
        patch.object(
            sys.modules["snowflake.connector.constants"],
            "CONFIG_FILE",
            config_file if skip_reason == "config_file" else tmp_path / "missing",
        ),
        patch.object(
            sys.modules["snowflake.connector.version"],
            "VERSION",
            (3, 10, 9, None) if skip_reason == "old_connector" else (5, 2, 0, None),
        ),
    ):
        SnowflakeConnection("snowflake")
    messages = [call.args[0] % call.args[1:] for call in logger.info.call_args_list]
    assert any(expected_message in message for message in messages)


def test_nothing_is_said_of_the_fallback_outside_a_container(tmp_path):
    with (
        _patched_snowflake(),
        patch(f"{_MODULE}.SNOWPARK_CONNECTION_TOKEN_FILE", str(tmp_path / "missing")),
        patch(f"{_MODULE}._LOGGER") as logger,
    ):
        SnowflakeConnection("snowflake")
    messages = [call.args[0] % call.args[1:] for call in logger.info.call_args_list]
    assert not any("Not using the container environment" in m for m in messages)


def test_a_token_argument_is_passed_on_and_warned_of(tmp_path, monkeypatch):
    with (
        _patched_snowflake() as connector,
        _patched_container_env(tmp_path, monkeypatch) as token_file,
        patch(f"{_MODULE}._LOGGER") as logger,
    ):
        SnowflakeConnection("snowflake", token="my-token")
    kwargs = connector.connect.call_args.kwargs
    assert kwargs["token"] == "my-token"
    assert kwargs["token_file_path"] == str(token_file)
    logger.warning.assert_called_once()
    assert "ignores `token`" in logger.warning.call_args.args[0]


def test_no_warning_without_a_token_argument(tmp_path, monkeypatch):
    with (
        _patched_snowflake(),
        _patched_container_env(tmp_path, monkeypatch),
        patch(f"{_MODULE}._LOGGER") as logger,
    ):
        SnowflakeConnection("snowflake", warehouse="wh")
    logger.warning.assert_not_called()


def test_no_fallback_without_the_token_file(tmp_path, monkeypatch):
    with (
        _patched_snowflake() as connector,
        _patched_container_env(tmp_path, monkeypatch, token_file_exists=False),
    ):
        SnowflakeConnection("snowflake")
    connector.connect.assert_called_once_with()


def test_the_fallback_s_connector_error_is_raised_as_it_is(tmp_path, monkeypatch):
    with (
        _patched_snowflake() as connector,
        _patched_container_env(tmp_path, monkeypatch),
    ):
        connector.connect.side_effect = connector.Error("token rejected")
        with pytest.raises(connector.Error, match="token rejected"):
            SnowflakeConnection("snowflake")


def test_secrets_come_first(tmp_path, monkeypatch):
    with (
        _patched_snowflake({"account": "secret-acct", "user": "alice"}) as connector,
        _patched_container_env(tmp_path, monkeypatch),
    ):
        SnowflakeConnection("snowflake")
    connector.connect.assert_called_once_with(account="secret-acct", user="alice")


def test_a_named_connection_never_falls_back(tmp_path, monkeypatch):
    with (
        _patched_snowflake() as connector,
        _patched_container_env(tmp_path, monkeypatch),
    ):
        SnowflakeConnection("my_connection")
    connector.connect.assert_called_once_with(connection_name="my_connection")


def test_arguments_are_still_ignored_with_a_configuration_file(tmp_path, monkeypatch):
    connections_file = tmp_path / "connections.toml"
    connections_file.write_text("", encoding="utf-8")
    with (
        _patched_snowflake() as connector,
        _patched_container_env(tmp_path, monkeypatch),
        patch.object(
            sys.modules["snowflake.connector.constants"],
            "CONNECTIONS_FILE",
            connections_file,
        ),
    ):
        SnowflakeConnection("snowflake", warehouse="wh")
    connector.connect.assert_called_once_with()


def test_a_connector_without_the_constants_keeps_the_default(tmp_path, monkeypatch):
    with (
        _patched_snowflake() as connector,
        _patched_container_env(tmp_path, monkeypatch),
    ):
        del sys.modules["snowflake.connector.constants"].CONFIG_FILE
        SnowflakeConnection("snowflake")
    connector.connect.assert_called_once_with()


@pytest.mark.parametrize(
    ("version", "uses_fallback"),
    [((3, 10, 9, None), False), ((3, 11, 0, None), True), ((5, 2, 0, None), True)],
)
def test_the_fallback_needs_a_connector_with_token_file_path(
    tmp_path, monkeypatch, version, uses_fallback
):
    with (
        _patched_snowflake() as connector,
        _patched_container_env(tmp_path, monkeypatch) as token_file,
        patch.object(sys.modules["snowflake.connector.version"], "VERSION", version),
    ):
        SnowflakeConnection("snowflake")
    if uses_fallback:
        assert connector.connect.call_args.kwargs["token_file_path"] == str(token_file)
    else:
        connector.connect.assert_called_once_with()


def test_without_the_token_file_the_configuration_error_stays(tmp_path, monkeypatch):
    with (
        _patched_snowflake() as connector,
        _patched_container_env(tmp_path, monkeypatch, token_file_exists=False),
    ):
        connector.connect.side_effect = connector.Error("no default connection")
        with pytest.raises(StreamlitAPIException, match="Missing Snowflake"):
            SnowflakeConnection("snowflake")
