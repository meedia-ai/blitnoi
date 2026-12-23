# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A resource per session, opened by `on_start` and closed by `on_end`
(Blitnoï extension, docs/specs/speci_issue_7688.md): an in-memory SQLite
database each viewer fills, and a server that stops once no one is left.

    uv run blitnoi run examples/bn-ext/hooks_resources.py \\
        --blitnoi.sessions.disconnectedTtl 0 --blitnoi.server.exitWhenIdle 120

Each tab has a database of its own, listed in a registry the page counts.
Closing a tab ends its session at once (`disconnectedTtl` 0), `on_end`
closes its database, and two minutes after the last one the server exits
(`exitWhenIdle`): what a kiosk, or a desktop bundle, wants.
"""

import datetime
import sqlite3
import threading
import uuid

import blitnoi as bn


@bn.cache_resource
def registry() -> tuple[dict[str, sqlite3.Connection], threading.Lock]:
    """The open connections of the process, by a token each session draws in
    on_start, for the count shown. A module global would not do: each run of
    the script makes it again."""
    return {}, threading.Lock()


OPEN, LOCK = registry()


@bn.ext.sessions.on_start
def open_database() -> None:
    """Once per session: a database of its own, kept in the session's state
    and listed in the registry."""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.execute("create table notes (at text, body text)")
    bn.session_state.conn = conn
    bn.session_state.token = uuid.uuid4().hex
    with LOCK:
        OPEN[bn.session_state.token] = conn


@bn.ext.sessions.on_end
def close_database() -> None:
    """Once, when the session leaves: the last visit is noted first, which
    travels with the session if it goes to a store; then the database goes."""
    bn.session_state.last_seen = datetime.datetime.now().isoformat(timespec="seconds")
    with LOCK:
        conn = OPEN.pop(bn.session_state.get("token"), None)
    if conn is not None:
        conn.close()


conn = bn.session_state.conn
bn.title("Notes of this session")
note = bn.text_input("A note", placeholder="Type and press Enter", focus=True)
if note:
    conn.execute(
        "insert into notes values (?, ?)",
        (datetime.datetime.now().strftime("%H:%M:%S"), note),
    )
rows = conn.execute("select at, body from notes order by at").fetchall()
with LOCK:
    open_count = len(OPEN)
left, right = bn.columns(2)
left.metric("Notes in this session", len(rows))
right.metric("Sessions with a database", open_count)
bn.table([{"At": at, "Note": body} for at, body in rows])
bn.caption(
    "Open a second tab: the count of databases grows; close it: `on_end` "
    "closes its database and the count falls. With "
    "`blitnoi.server.exitWhenIdle`, the server itself stops once no session "
    "has been open for that long, as a desktop bundle would want."
)
