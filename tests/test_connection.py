# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""st.connection and st.connections, outside a script run."""

import gc
import inspect

import pytest

import blitnoi as bn
from blitnoi._signal import Signal
from blitnoi.errors import StreamlitAPIException, StreamlitValueError


class Echo(bn.connections.BaseConnection[dict]):
    """Returns its arguments, and counts how often it connects."""

    connects = 0

    def _connect(self, **kwargs):
        Echo.connects += 1
        return {"kwargs": kwargs}


def test_connection_has_streamlit_signature():
    streamlit = pytest.importorskip("streamlit")
    assert inspect.signature(bn.connection) == inspect.signature(streamlit.connection)
    assert bn.connections.__all__ == streamlit.connections.__all__


def test_connections_are_cached_by_name_and_arguments():
    first = bn.connection("echo-cached", type=Echo, answer=1)
    assert first._instance == {"kwargs": {"answer": 1}}
    assert bn.connection("echo-cached", type=Echo, answer=1) is first
    assert bn.connection("echo-cached", type=Echo, answer=2) is not first


def test_reset_connects_again_when_next_used():
    conn = bn.connection("echo-reset", type=Echo)
    before = Echo.connects
    conn.reset()
    assert conn._instance == {"kwargs": {}}
    assert Echo.connects == before + 1


def test_missing_attributes_point_to_the_underlying_connection():
    conn = bn.connection("echo-proxy", type=Echo)
    with pytest.raises(AttributeError, match=r"call `\._instance\.keys` instead"):
        _ = conn.keys
    with pytest.raises(AttributeError):
        _ = conn.nothing_like_this


def test_names_can_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("ECHO_NAME", "echo-env")
    conn = bn.connection("env:ECHO_NAME", type=Echo)
    assert conn._connection_name == "echo-env"


def test_types_can_be_class_paths():
    conn = bn.connection("echo-path", type=f"{__name__}.Echo")
    assert isinstance(conn, Echo)


@pytest.mark.parametrize(
    ("call", "error_id"),
    [
        (lambda: bn.connection("snowpark"), "snowpark-connection-removed"),
        (lambda: bn.connection("x", type="snowpark"), "snowpark-connection-removed"),
        (lambda: bn.connection("x", type="nope"), "invalid-first-party-connection"),
        (
            lambda: bn.connection("x", type=int),
            "connection-not-base-connection-subclass",
        ),
    ],
)
def test_invalid_types_are_rejected(call, error_id):
    with pytest.raises(StreamlitAPIException) as error:
        call()
    assert error.value.error_id == error_id


def test_invalid_types_list_the_supported_ones():
    with pytest.raises(StreamlitAPIException, match="Invalid connection 'nope'"):
        bn.connection("x", type="nope")


def test_scopes_must_be_global_or_session():
    class Odd(Echo):
        @classmethod
        def scope(cls):
            return "odd"

    with pytest.raises(StreamlitValueError, match="has scope 'odd'"):
        bn.connection("odd", type=Odd)


def test_missing_modules_name_the_package_to_install():
    class NeedsPostgres(Echo):
        def _connect(self, **kwargs):
            raise ModuleNotFoundError("No module named 'psycopg2'")

    with pytest.raises(ModuleNotFoundError, match="install the 'psycopg2-binary'"):
        bn.connection("postgres", type=NeedsPostgres)


def test_sql_connections_query_databases(tmp_path):
    from sqlalchemy import text

    conn = bn.connection("sqlite-test", type="sql", url=f"sqlite:///{tmp_path}/t.db")
    with conn.session as session:
        session.execute(text("CREATE TABLE t (n INTEGER)"))
        session.execute(text("INSERT INTO t VALUES (1), (2)"))
        session.commit()

    frame = conn.query("SELECT sum(n) AS total FROM t")

    assert frame["total"].tolist() == [3]
    assert conn.driver == "pysqlite"


def test_sql_connections_need_a_configuration():
    with pytest.raises(StreamlitAPIException, match="Missing SQL DB connection"):
        bn.connection("no-sql-config", type="sql")


def test_signals_hold_receivers_weakly():
    signal = Signal()
    calls = []

    class Receiver:
        def on_send(self, sender):
            calls.append(sender)

    receiver = Receiver()
    signal.connect(receiver.on_send)
    signal.send("first")
    del receiver
    gc.collect()
    signal.send("second")

    assert calls == ["first"]
    assert not signal.has_receivers()
