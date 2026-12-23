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
# Parts adapted from Streamlit 1.66's
# `streamlit.connections.snowflake_connection` for Blitnoï.
"""`SnowflakeConnection`: a Snowflake Python connector connection, as
Streamlit 1.66 makes it."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

from blitnoi._caching import cache_data
from blitnoi.connections.base_connection import BaseConnection
from blitnoi.connections.util import running_in_sis
from blitnoi.errors import StreamlitAPIException

if TYPE_CHECKING:
    from datetime import timedelta
    from types import FrameType
    from uuid import UUID

    from pandas import DataFrame
    from snowflake.connector import SnowflakeConnection as InternalSnowflakeConnection
    from snowflake.connector.cursor import SnowflakeCursor
    from snowflake.snowpark.session import Session

_LOGGER = logging.getLogger(__name__)

SQLSTATE_CONNECTION_WAS_NOT_ESTABLISHED = "08001"
SNOWPARK_CONNECTION_TOKEN_FILE: Final = "/snowflake/session/token"  # noqa: S105 (a path)
SNOWPARK_USER_TOKEN_HEADER_NAME: Final = "Sf-Context-Current-User-Token"  # noqa: S105
# The first version of the Snowflake connector with `token_file_path`, which
# the container fallback needs.
_MIN_CONNECTOR_VERSION_FOR_FALLBACK: Final = (3, 11)


# Abstract too: its subclasses connect, each its own way.
# pylint: disable-next=abstract-method
class BaseSnowflakeConnection(BaseConnection["InternalSnowflakeConnection"]):
    """What Snowflake connections share: queries, cursors and sessions."""

    def query(
        self,
        sql: str,
        *,
        ttl: float | timedelta | None = None,
        show_spinner: bool | str = "Running `snowflake.query(...)`.",
        params: Any = None,
        **kwargs: Any,
    ) -> DataFrame:
        """Runs a read-only query, and caches its result as `st.cache_data` does."""
        from blitnoi.connections import retry_util  # noqa: PLC0415

        @retry_util.retry(
            max_attempts=3,
            wait_seconds=1,
            retry_on_exception=lambda exc: (
                hasattr(exc, "sqlstate")
                and exc.sqlstate == SQLSTATE_CONNECTION_WAS_NOT_ESTABLISHED
            ),
            after=self.reset,
        )
        def _query(instance_id: UUID, sql: str, params: Any = None) -> DataFrame:
            cur = self._instance.cursor()
            cur.execute(sql, params=params, **kwargs)
            return cur.fetch_pandas_all()

        # One cache per connection and TTL, as in Streamlit.
        ttl_str = str(ttl).replace(".", "_")
        _query.__qualname__ = f"{_query.__qualname__}_{self._connection_name}_{ttl_str}"
        # Query results share the connection's scope, so that results fetched
        # with a session's identity are never cached where other sessions can
        # read them.
        cached_query = cache_data(
            show_spinner=show_spinner, ttl=ttl, scope=self.scope()
        )(_query)
        return cached_query(self._connection_instance_id, sql, params)

    def write_pandas(
        self,
        df: DataFrame,
        table_name: str,
        database: str | None = None,
        schema: str | None = None,
        chunk_size: int | None = None,
        **kwargs: Any,
    ) -> tuple[bool, int, int]:
        """Writes a DataFrame to a table; returns (success, chunks, rows)."""
        from snowflake.connector.pandas_tools import write_pandas  # noqa: PLC0415

        success, nchunks, nrows, _ = write_pandas(
            conn=self._instance,
            df=df,
            table_name=table_name,
            database=database,
            schema=schema,
            chunk_size=chunk_size,
            **kwargs,
        )
        return (success, nchunks, nrows)

    def cursor(self) -> SnowflakeCursor:
        return self._instance.cursor()

    @property
    def raw_connection(self) -> InternalSnowflakeConnection:
        return self._instance

    def session(self) -> Session:
        """A Snowpark session on this connection."""
        from snowflake.snowpark.context import get_active_session  # noqa: PLC0415
        from snowflake.snowpark.session import Session  # noqa: PLC0415

        if running_in_sis():
            return get_active_session()
        return Session.builder.configs({"connection": self._instance}).create()

    def close(self) -> None:
        if self._raw_instance is not None:
            self._raw_instance.close()
            self._raw_instance = None


class SnowflakeConnection(BaseSnowflakeConnection):
    """A connection from the secrets, a Snowflake configuration file, the
    arguments of `st.connection`, or, in Snowpark Container Services and with
    nothing else, the container's environment and service token (Streamlit
    1.68, #18118)."""

    def _connect(self, **kwargs: Any) -> InternalSnowflakeConnection:
        import snowflake.connector  # noqa: PLC0415 (an optional dependency)
        from snowflake.connector import Error as SnowflakeError  # noqa: PLC0415

        if running_in_sis():
            from snowflake.snowpark.context import get_active_session  # noqa: PLC0415

            session = get_active_session()
            if hasattr(session, "connection"):
                return session.connection
            return session._conn._conn
        snowflake.connector.paramstyle = "qmark"
        st_secrets = self._secrets.to_dict()
        # The container fallback's errors are the connection's own, never a
        # missing configuration.
        used_container_env = False
        try:
            if st_secrets:
                _LOGGER.info(
                    "Connecting to Snowflake using the Streamlit secret defined "
                    "under [connections.snowflake]."
                )
                conn_kwargs = {**st_secrets, **kwargs}
                return snowflake.connector.connect(**conn_kwargs)
            if self._connection_name == "snowflake":
                if _should_use_container_env_fallback():
                    _LOGGER.info(
                        "No connector config file found. Connecting to Snowflake "
                        "using the SNOWFLAKE_* environment variables and the "
                        "service token file."
                    )
                    container_params = {
                        **_get_container_connection_params(),
                        "token_file_path": SNOWPARK_CONNECTION_TOKEN_FILE,
                        **kwargs,
                    }
                    # The token file's path is always there: a `token` came
                    # from the arguments.
                    if "token" in container_params:
                        _LOGGER.warning(
                            "Both `token` and `token_file_path` are set for the "
                            "Snowflake connection. The Snowflake connector uses "
                            "the contents of the token file and ignores `token`. "
                            "To use a different token, pass `token_file_path` "
                            "pointing to a file that contains the token instead."
                        )
                    used_container_env = True
                    return snowflake.connector.connect(**container_params)
                _LOGGER.info(
                    "Connecting to Snowflake using the default configuration as "
                    "defined in https://docs.snowflake.com/en/developer-guide/"
                    "python-connector/python-connector-connect#setting-a-default-connection"
                )
                return snowflake.connector.connect()
            if self._connection_name and not kwargs:
                _LOGGER.info(
                    "Connecting to Snowflake using connection_name=%s.",
                    self._connection_name,
                )
                return snowflake.connector.connect(
                    connection_name=self._connection_name
                )
            return snowflake.connector.connect(**kwargs)
        except SnowflakeError:
            if not st_secrets and not kwargs and not used_container_env:
                raise StreamlitAPIException(
                    "Missing Snowflake connection configuration. "
                    "Did you forget to set this in `secrets.toml`, a Snowflake "
                    "configuration file, or as kwargs to `st.connection`? "
                    "See the [SnowflakeConnection configuration documentation]"
                    "(https://docs.streamlit.io/st.connections.snowflakeconnection-configuration) "
                    "for more details and examples.",
                    error_id="snowflake-missing-connection-config",
                ) from None
            raise


def _get_container_connection_params() -> dict[str, str | bool]:
    """The OAuth parameters of a connection, from the container's
    `SNOWFLAKE_*` variables, without credentials: callers add `token` or
    `token_file_path`. Raises when `SNOWFLAKE_ACCOUNT` or `SNOWFLAKE_HOST`
    is not set."""
    params: dict[str, str | bool] = {
        "authenticator": "oauth",
        # OCSP checks do not work in Snowflake containers.
        "ocsp_fail_open": True,
        # The short-lived token a session opens with cannot open it again.
        "client_session_keep_alive": True,
    }
    for param_name, env_var_name in (
        ("account", "SNOWFLAKE_ACCOUNT"),
        ("host", "SNOWFLAKE_HOST"),
    ):
        value = os.getenv(env_var_name)
        if value is None:
            raise StreamlitAPIException(
                f"Environment variable `{env_var_name}` not found. "
                "Is this app running in a Snowflake container environment?",
                error_id="snowflake-env-var-not-found",
            )
        params[param_name] = value
    # Forwarded only when the container sets them: without a database and
    # schema, queries need fully qualified names; some containers route the
    # connector through a local proxy (protocol and port).
    for param_name, env_var_name in (
        ("database", "SNOWFLAKE_DATABASE"),
        ("schema", "SNOWFLAKE_SCHEMA"),
        ("protocol", "SNOWFLAKE_PROTOCOL"),
        ("port", "SNOWFLAKE_PORT"),
    ):
        optional = os.getenv(env_var_name)
        if optional is not None:
            params[param_name] = optional
    return params


def _should_use_container_env_fallback() -> bool:
    """Whether the default connection comes from the container's
    environment: the connector's configuration files and
    `SNOWFLAKE_CONNECTIONS` come first, so that a user or a role configured
    is never replaced."""
    # The container first: the reasons to skip are logged only where the
    # fallback could apply.
    if not _can_connect_from_container_env():
        return False
    if os.getenv("SNOWFLAKE_CONNECTIONS"):
        _LOGGER.info(
            "Not using the container environment for the Snowflake connection "
            "because the SNOWFLAKE_CONNECTIONS environment variable is set."
        )
        return False
    try:
        from snowflake.connector.constants import (  # noqa: PLC0415
            CONFIG_FILE,
            CONNECTIONS_FILE,
        )
        from snowflake.connector.version import VERSION  # noqa: PLC0415
    except ImportError:
        # A connector without them keeps the default connection.
        return False
    if tuple(VERSION[:2]) < _MIN_CONNECTOR_VERSION_FOR_FALLBACK:
        _LOGGER.info(
            "Not using the container environment for the Snowflake connection "
            "because snowflake-connector-python %s.%s.0 or later is required.",
            *_MIN_CONNECTOR_VERSION_FOR_FALLBACK,
        )
        return False
    # A file that cannot be read counts as none: the connector could not use
    # it either.
    if os.path.exists(CONNECTIONS_FILE) or os.path.exists(CONFIG_FILE):  # noqa: PTH110
        _LOGGER.info(
            "Not using the container environment for the Snowflake connection "
            "because a Snowflake connector configuration file exists."
        )
        return False
    return True


def _can_connect_from_container_env() -> bool:
    """Whether the container's variables and service token file are there;
    an empty variable counts as none."""
    return (
        bool(os.getenv("SNOWFLAKE_ACCOUNT"))
        and bool(os.getenv("SNOWFLAKE_HOST"))
        and os.path.exists(SNOWPARK_CONNECTION_TOKEN_FILE)  # noqa: PTH110
    )


# Module names of Python's import machinery, frozen or not.
_IMPORT_MACHINERY_MODULES: Final = frozenset(
    {
        "_frozen_importlib",
        "_frozen_importlib_external",
        "importlib._bootstrap",
        "importlib._bootstrap_external",
    }
)


def _is_module_being_imported() -> bool:
    """Whether the current call happens while a Python module is imported.
    Scripts and pages run with `exec`, so this is only true for code at the
    top level of an imported module, including one a function imports lazily."""
    frame: FrameType | None = sys._getframe(1)  # noqa: SLF001
    while frame is not None:
        if frame.f_globals.get("__name__") in _IMPORT_MACHINERY_MODULES:
            return True
        frame = frame.f_back
    return False


class SnowflakeCallersRightsConnection(SnowflakeConnection):
    """A connection per session, with the rights of the viewer, in Snowpark
    Container Services or on Snowflake serverless compute. Only the session
    that created it can use it, and its query results are cached per session."""

    def __init__(self, connection_name: str, **kwargs: Any) -> None:
        self._raise_if_module_being_imported()
        # The owning session is recorded before the base class opens the first
        # connection with that session's user token.
        self._owner_session_id = self._get_current_session_id()
        super().__init__(connection_name, **kwargs)

    @classmethod
    def scope(cls) -> Literal["session"]:
        return "session"

    @staticmethod
    def _raise_if_module_being_imported() -> None:
        """Raises when requested while a module is imported: what a module
        stores at import time would be shared by every later session, with the
        first user's identity. `st.connection` calls it before its cache
        lookup too."""
        if _is_module_being_imported():
            raise StreamlitAPIException(
                "Caller's rights connections can't be requested while a module is "
                "being imported, because every user would then share the first "
                'user\'s identity. Call `st.connection("snowflake-callers-rights")` '
                "inside the functions that use it or in your app script.",
                error_id="snowflake-callers-rights-during-import",
            )

    @staticmethod
    def _get_current_session_id() -> str:
        """The ID of the session running on the current thread."""
        from blitnoi._state import current  # noqa: PLC0415 (import cycle)

        context = current()
        if context is None or not context.session_id:
            raise StreamlitAPIException(
                "Caller's rights connections can only be created and used in an app "
                "execution thread. To use one from a thread you started, attach the "
                "session's context with "
                "`streamlit.runtime.scriptrunner.add_script_run_ctx`.",
                error_id="snowflake-callers-rights-outside-session",
            )
        return context.session_id

    def _verify_owner_session(self) -> None:
        """Raises when another session than its creator's uses the connection,
        which would act as that user."""
        if self._get_current_session_id() != self._owner_session_id:
            raise StreamlitAPIException(
                "This caller's rights connection belongs to a different session and "
                "can't be shared. Call `st.connection` inside the functions that use "
                "it instead of storing the connection in a module-level variable "
                "or a global `st.cache_resource` function.",
                error_id="snowflake-callers-rights-shared-across-sessions",
            )

    @property
    def _instance(self) -> InternalSnowflakeConnection:
        self._verify_owner_session()
        return super()._instance

    def query(
        self,
        sql: str,
        *,
        ttl: float | timedelta | None = None,
        show_spinner: bool | str = "Running `snowflake.query(...)`.",
        params: Any = None,
        **kwargs: Any,
    ) -> DataFrame:
        # Cached results don't touch `_instance`: ownership is checked before
        # the cache lookup.
        self._verify_owner_session()
        return super().query(
            sql, ttl=ttl, show_spinner=show_spinner, params=params, **kwargs
        )

    @classmethod
    def _read_token_file(cls) -> str:
        return Path(SNOWPARK_CONNECTION_TOKEN_FILE).read_text(encoding="utf-8")

    @classmethod
    def _get_connection_params(cls) -> dict[str, str | bool]:
        params = _get_container_connection_params()
        if not Path(SNOWPARK_CONNECTION_TOKEN_FILE).exists():
            raise StreamlitAPIException(
                f"Token file `{SNOWPARK_CONNECTION_TOKEN_FILE}` not found. "
                "Is this app running in a Snowflake container environment?",
                error_id="snowflake-token-file-not-found",
            )
        from blitnoi import context as st_context  # noqa: PLC0415 (import cycle)

        login_token = cls._read_token_file()
        if SNOWPARK_USER_TOKEN_HEADER_NAME not in st_context.headers:
            raise StreamlitAPIException(
                "Token header not found. Is this app running with caller's rights "
                "enabled, and is this connection being created in an app execution "
                "thread?",
                error_id="snowflake-token-header-not-found",
            )
        user_token = st_context.headers[SNOWPARK_USER_TOKEN_HEADER_NAME]
        params["token"] = cls._build_callers_rights_token(login_token, user_token)
        return params

    @staticmethod
    def _build_callers_rights_token(login_token: str, user_token: str) -> str:
        """The OAuth token of the calling user. A service token with a "."
        is Snowpark Container Services', which expects "<service>.<user>"; a
        dotless one is serverless compute's, whose user token is complete.
        Whitespace around the service token is ignored."""
        login_token = login_token.strip()
        if "." in login_token:
            return f"{login_token}.{user_token}"
        return user_token

    def _connect(self, **kwargs: Any) -> InternalSnowflakeConnection:
        import snowflake.connector  # noqa: PLC0415 (an optional dependency)

        snowflake.connector.paramstyle = "qmark"
        params = self._get_connection_params()
        return snowflake.connector.connect(**{**params, **kwargs})
