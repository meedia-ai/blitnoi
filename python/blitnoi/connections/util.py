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
# Adapted from Streamlit 1.66's `streamlit.connections.util` for Blitnoï.
"""Helpers of the connection classes, as Streamlit 1.66 has them."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import Any

SNOWSQL_CONNECTION_FILE = "~/.snowsql/config"


def extract_from_dict(
    keys: Collection[str], source_dict: dict[str, Any]
) -> dict[str, Any]:
    """Moves the `keys` found in `source_dict` to a new dict."""
    d = {}
    for k in keys:
        if k in source_dict:
            d[k] = source_dict.pop(k)
    return d


def load_from_snowsql_config_file(connection_name: str) -> dict[str, Any]:
    """The parameters of a connection in the SnowSQL configuration file."""
    snowsql_config_file = Path(SNOWSQL_CONNECTION_FILE).expanduser()
    if not snowsql_config_file.exists():
        return {}
    import configparser  # noqa: PLC0415 (only for Snowflake)

    config = configparser.ConfigParser(inline_comment_prefixes="#")
    config.read(snowsql_config_file)
    if f"connections.{connection_name}" in config:
        raw_conn_params = config[f"connections.{connection_name}"]
    elif "connections" in config:
        raw_conn_params = config["connections"]
    else:
        return {}
    conn_params = {
        k.replace("name", ""): v.strip('"') for k, v in raw_conn_params.items()
    }
    if "db" in conn_params:
        conn_params["database"] = conn_params["db"]
        del conn_params["db"]
    return conn_params


def running_in_sis() -> bool:
    """Whether the app runs in Streamlit in Snowflake."""
    try:
        from snowflake.snowpark._internal.utils import (  # noqa: PLC0415
            is_in_stored_procedure,
        )

        return bool(is_in_stored_procedure())
    except ModuleNotFoundError:
        return False
