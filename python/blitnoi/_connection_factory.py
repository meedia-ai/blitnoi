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
# Adapted from Streamlit 1.66's `streamlit.runtime.connection_factory` for
# Blitnoï.
"""`st.connection`: creates a connection once, and keeps it in
`st.cache_resource`, as Streamlit 1.66 does."""

from __future__ import annotations

import importlib
import math
import os
import re
from datetime import timedelta
from typing import Any, Final, TypeVar, cast

from blitnoi import _config
from blitnoi._caching import cache_resource
from blitnoi._secrets import secrets_singleton
from blitnoi.connections import (
    BaseConnection,
    SnowflakeCallersRightsConnection,
    SnowflakeConnection,
    SQLConnection,
)
from blitnoi.errors import StreamlitAPIException, StreamlitValueError

_CONNECTION_DEFAULT_TTL_KEY: Final = "runner.connectionDefaultTTL"


class _TTLNotSpecified:
    """An omitted `ttl`, which takes `runner.connectionDefaultTTL`, where
    `ttl=None` means no expiry. Its repr keeps `help(st.connection)` readable."""

    def __repr__(self) -> str:
        return "<unset>"

    # Equal to Streamlit's sentinel, which signatures compare it with.
    def __eq__(self, other: object) -> bool:
        return type(other).__name__ == "_TTLNotSpecified"

    def __hash__(self) -> int:
        return hash("_TTLNotSpecified")


_TTL_NOT_SPECIFIED: float = cast("float", _TTLNotSpecified())

_FIRST_PARTY_CONNECTIONS: dict[str, type[BaseConnection[Any]]] = {
    "snowflake": SnowflakeConnection,
    "snowflake-callers-rights": SnowflakeCallersRightsConnection,
    "sql": SQLConnection,
}
_SNOWPARK_CONNECTION_TYPE = "snowpark"
_SNOWPARK_CONNECTION_REMOVED_ERROR = (
    "The Snowpark connection was removed in favor of the Snowflake connection. "
    'Update your app to use `st.connection("<name>", type="snowflake")` with '
    "`SnowflakeConnection` instead."
)
_MODULE_EXTRACTION_REGEX = re.compile(r"No module named \'(.+)\'")
# The packages to install for modules connections miss.
_MODULES_TO_PYPI_PACKAGES = {
    "MySQLdb": "mysqlclient",
    "psycopg2": "psycopg2-binary",
    "sqlalchemy": "sqlalchemy",
    "snowflake": "snowflake-connector-python",
    "snowflake.connector": "snowflake-connector-python",
    "snowflake.snowpark": "snowflake-snowpark-python",
}
# A name given as "env:VARIABLE" is read from that environment variable.
_USE_ENV_PREFIX = "env:"

ConnectionClass = TypeVar("ConnectionClass", bound=BaseConnection[Any])


def _create_connection(
    name: str,
    connection_class: type[ConnectionClass],
    max_entries: int | None = None,
    ttl: float | timedelta | str | None = None,
    **kwargs: Any,
) -> ConnectionClass:
    def __create_connection(
        name: str, connection_class: type[ConnectionClass], **kwargs: Any
    ) -> ConnectionClass:
        return connection_class(connection_name=name, **kwargs)

    if not issubclass(connection_class, BaseConnection):
        raise StreamlitAPIException(
            f"{connection_class} is not a subclass of BaseConnection!",
            error_id="connection-not-base-connection-subclass",
        )
    # Float seconds, so that `ttl=30`, `ttl=timedelta(seconds=30)` and the
    # server default share one cache entry.
    if isinstance(ttl, timedelta):
        ttl = ttl.total_seconds()
    elif isinstance(ttl, (int, float)) and not isinstance(ttl, bool):
        ttl = float(ttl)
    if issubclass(connection_class, SnowflakeCallersRightsConnection):
        # Checked on every call, not only on creation: a cached connection
        # returned while a module is being imported would be shared across
        # sessions too.
        connection_class._raise_if_module_being_imported()
    # One cache per TTL and size, as in Streamlit.
    ttl_str = str(ttl).replace(".", "_")
    __create_connection.__qualname__ = (
        f"{__create_connection.__qualname__}_{ttl_str}_{max_entries}"
    )
    scope = connection_class.scope()
    if scope not in {"global", "session"}:
        raise StreamlitValueError(
            "scope",
            ["'global'", "'session'"],
            detail=f"Connection class {connection_class.__name__} has scope {scope!r}.",
        )

    def on_release_wrapped(connection: ConnectionClass) -> None:
        connection.close()

    cached_create_connection = cache_resource(
        max_entries=max_entries,
        show_spinner="Running `st.connection(...)`.",
        ttl=ttl,
        scope=scope,
        on_release=on_release_wrapped,
    )(__create_connection)
    return cast(
        "ConnectionClass", cached_create_connection(name, connection_class, **kwargs)
    )


def _get_first_party_connection(connection_class: str) -> type[BaseConnection[Any]]:
    if connection_class == _SNOWPARK_CONNECTION_TYPE:
        raise StreamlitAPIException(
            _SNOWPARK_CONNECTION_REMOVED_ERROR, error_id="snowpark-connection-removed"
        )
    if connection_class in _FIRST_PARTY_CONNECTIONS:
        return _FIRST_PARTY_CONNECTIONS[connection_class]
    raise StreamlitAPIException(
        f"Invalid connection '{connection_class}'. "
        f"Supported connection classes: {_FIRST_PARTY_CONNECTIONS}",
        error_id="invalid-first-party-connection",
    )


def _invalid_connection_default_ttl(value: Any) -> StreamlitAPIException:
    return StreamlitAPIException(
        "Invalid `runner.connectionDefaultTTL` value. "
        "Use a finite, non-negative number of seconds, or leave the option unset "
        "to keep connections cached until they are cleared. "
        f"Received {value!r}.",
        error_id="connection-default-ttl-invalid",
    )


def _coerce_connection_default_ttl(value: Any) -> float:
    """`value` as a non-negative number of seconds."""
    original = value
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            raise _invalid_connection_default_ttl(original) from None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise _invalid_connection_default_ttl(original)
    return float(value)


def _configured_connection_ttl() -> float | None:
    """The server's default `st.connection` TTL."""
    configured = _config.get_option(_CONNECTION_DEFAULT_TTL_KEY)
    if configured is None:
        return None
    return _coerce_connection_default_ttl(configured)


# Without annotations, as Streamlit's, whose overloads alone have them:
# inspect.signature(st.connection) shows none (tests/test_connection.py).
def connection_factory(  # type: ignore[no-untyped-def]  # noqa: A002
    name, type=None, max_entries=None, ttl=_TTL_NOT_SPECIFIED, **kwargs
):
    # An omitted ttl takes the server's default; an explicit one, ttl=None
    # included, always wins.
    if ttl is _TTL_NOT_SPECIFIED:
        ttl = _configured_connection_ttl()
    if name.startswith(_USE_ENV_PREFIX):
        envvar_name = name.removeprefix(_USE_ENV_PREFIX)
        name = os.environ[envvar_name]
    connection_class = type
    if connection_class is None:
        if name == _SNOWPARK_CONNECTION_TYPE:
            raise StreamlitAPIException(
                _SNOWPARK_CONNECTION_REMOVED_ERROR,
                error_id="snowpark-connection-removed",
            )
        if name in _FIRST_PARTY_CONNECTIONS:
            connection_class = _get_first_party_connection(name)
        else:
            # The type in the `[connections.<name>]` section of the secrets.
            secrets_singleton.load_if_toml_exists()
            connection_class = secrets_singleton["connections"][name]["type"]
    if isinstance(connection_class, str):
        # A class path, such as "package.module.Class", or a first party type.
        if "." in connection_class:
            parts = connection_class.split(".")
            classname = parts.pop()
            connection_module = importlib.import_module(".".join(parts))
            connection_class = getattr(connection_module, classname)
        else:
            connection_class = _get_first_party_connection(connection_class)
    try:
        return _create_connection(
            name, connection_class, max_entries=max_entries, ttl=ttl, **kwargs
        )
    except ModuleNotFoundError as e:
        err_string = str(e)
        missing_module = re.search(_MODULE_EXTRACTION_REGEX, err_string)
        extra_info = "You may be missing a dependency required to use this connection."
        if missing_module:
            pypi_package = _MODULES_TO_PYPI_PACKAGES.get(missing_module.group(1))
            if pypi_package:
                extra_info = (
                    f"You need to install the '{pypi_package}' package to use "
                    "this connection."
                )
        raise ModuleNotFoundError(f"{e}. {extra_info}") from None
