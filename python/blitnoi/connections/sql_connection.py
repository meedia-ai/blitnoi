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
# Parts adapted from Streamlit 1.66's `streamlit.connections.sql_connection`
# for Blitnoï.
"""`SQLConnection`: a SQLAlchemy engine, as Streamlit 1.66 makes it."""

from __future__ import annotations

from collections import ChainMap
from copy import deepcopy
from typing import TYPE_CHECKING, Any

from blitnoi._caching import cache_data
from blitnoi.connections.base_connection import BaseConnection
from blitnoi.connections.util import extract_from_dict
from blitnoi.errors import StreamlitAPIException, StreamlitMissingRequiredParameterError

if TYPE_CHECKING:
    from datetime import timedelta
    from uuid import UUID

    from pandas import DataFrame
    from sqlalchemy.engine import Connection as SQLAlchemyConnection
    from sqlalchemy.engine.base import Engine
    from sqlalchemy.orm import Session

_ALL_CONNECTION_PARAMS = {
    "url",
    "driver",
    "dialect",
    "username",
    "password",
    "host",
    "port",
    "database",
    "query",
}
_REQUIRED_CONNECTION_PARAMS = {"dialect", "username", "host"}


class SQLConnection(BaseConnection["Engine"]):
    """A connection to a SQL database, from a URL or its parts, given in the
    secrets or as arguments; other arguments go to `create_engine`."""

    def _connect(self, autocommit: bool = False, **kwargs: Any) -> Engine:
        import sqlalchemy  # noqa: PLC0415 (an optional dependency)
        from sqlalchemy.engine import URL, make_url  # noqa: PLC0415

        kwargs = deepcopy(kwargs)
        conn_param_kwargs = extract_from_dict(_ALL_CONNECTION_PARAMS, kwargs)
        conn_params = ChainMap(conn_param_kwargs, self._secrets.to_dict())
        if not conn_params:
            raise StreamlitAPIException(
                "Missing SQL DB connection configuration. "
                "Did you forget to set this in `secrets.toml` or as kwargs to "
                "`st.connection`?",
                error_id="sql-missing-connection-config",
            )
        if "url" in conn_params:
            url = make_url(conn_params["url"])
        else:
            for p in _REQUIRED_CONNECTION_PARAMS:
                if p not in conn_params:
                    raise StreamlitMissingRequiredParameterError(
                        p,
                        detail="Set this SQL DB connection parameter in "
                        "`secrets.toml` or pass it as a kwarg to `st.connection`.",
                    )
            drivername = conn_params["dialect"] + (
                f"+{conn_params['driver']}" if "driver" in conn_params else ""
            )
            url = URL.create(
                drivername=drivername,
                username=conn_params["username"],
                password=conn_params.get("password"),
                host=conn_params["host"],
                port=int(conn_params["port"]) if "port" in conn_params else None,
                database=conn_params.get("database"),
                query=conn_params.get("query", {}),
            )
        create_engine_kwargs = ChainMap(
            kwargs, self._secrets.get("create_engine_kwargs", {})
        )
        eng = sqlalchemy.create_engine(url, **create_engine_kwargs)
        if autocommit:
            return eng.execution_options(isolation_level="AUTOCOMMIT")
        return eng

    def query(
        self,
        sql: str,
        *,
        show_spinner: bool | str = "Running `sql.query(...)`.",
        ttl: float | timedelta | None = None,
        index_col: str | list[str] | None = None,
        chunksize: int | None = None,
        params: Any | None = None,
        **kwargs: Any,
    ) -> DataFrame:
        """Runs a read-only query, and caches its result as `st.cache_data` does."""
        from sqlalchemy import text  # noqa: PLC0415 (an optional dependency)
        from sqlalchemy.exc import (  # noqa: PLC0415
            DatabaseError,
            InternalError,
            OperationalError,
        )

        from blitnoi.connections import retry_util  # noqa: PLC0415

        @retry_util.retry(
            max_attempts=3,
            wait_seconds=1,
            retry_on_exception=lambda exc: isinstance(
                exc, (DatabaseError, InternalError, OperationalError)
            ),
            after=self.reset,
        )
        def _query(
            instance_id: UUID,
            sql: str,
            index_col: str | list[str] | None = None,
            chunksize: int | None = None,
            params: Any | None = None,
            **kwargs: Any,
        ) -> DataFrame:
            import pandas as pd  # noqa: PLC0415

            instance = self._instance.connect()
            return pd.read_sql(  # ty: ignore[invalid-explicit-return]
                text(sql),
                instance,
                index_col=index_col,
                chunksize=chunksize,
                params=params,
                **kwargs,
            )

        # One cache per connection and TTL, as in Streamlit.
        ttl_str = str(ttl).replace(".", "_")
        _query.__qualname__ = f"{_query.__qualname__}_{self._connection_name}_{ttl_str}"
        cached_query = cache_data(show_spinner=show_spinner, ttl=ttl)(_query)
        return cached_query(
            self._connection_instance_id,
            sql,
            index_col=index_col,
            chunksize=chunksize,
            params=params,
            **kwargs,
        )

    def connect(self) -> SQLAlchemyConnection:
        """A new SQLAlchemy connection to the database."""
        return self._instance.connect()

    @property
    def engine(self) -> Engine:
        return self._instance

    @property
    def driver(self) -> str:
        return self._instance.driver

    @property
    def session(self) -> Session:
        """A new SQLAlchemy session."""
        from sqlalchemy.orm import Session  # noqa: PLC0415 (an optional dependency)

        return Session(self._instance)
