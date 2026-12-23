# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`st.connections`: the connection classes of Streamlit 1.66, which
`st.connection` creates, and the base class of custom connections."""

from blitnoi.connections.base_connection import BaseConnection
from blitnoi.connections.snowflake_connection import (
    SnowflakeCallersRightsConnection,
    SnowflakeConnection,
)
from blitnoi.connections.sql_connection import SQLConnection

ExperimentalBaseConnection = BaseConnection

__all__ = [
    "BaseConnection",
    "ExperimentalBaseConnection",
    "SQLConnection",
    "SnowflakeCallersRightsConnection",
    "SnowflakeConnection",
]

# Streamlit's docstrings, for what Streamlit documents (blitnoi/_docs.py).
from blitnoi import _docs  # noqa: E402

_docs.document(__name__)
