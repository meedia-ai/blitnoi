# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A workspace that goes to a store when its tab is left alone, and comes
back from it, after a reload or a restart of the server (Blitnoï extension,
docs/specs/speci_issue_6602.md): notes and filters travel; the database
connection does not, and `on_resume` opens it again; "Save and leave"
writes the session to the store at once.

    mkdir -p /tmp/blitnoi-sessions
    STREAMLIT_BLITNOI_SESSIONS_STORE_URL=file:///tmp/blitnoi-sessions \\
    STREAMLIT_BLITNOI_SESSIONS_SIGNING_KEY=change-me-to-32-random-characters \\
    uv run blitnoi run examples/bn-ext/sessions_workspace.py \\
        --blitnoi.sessions.backend store --blitnoi.sessions.namespace workspace \\
        --blitnoi.sessions.evictAfter 30
"""

import sqlite3

import blitnoi as bn
from blitnoi.errors import StreamlitAPIException


def open_database(notes: list[dict]) -> sqlite3.Connection:
    """The session's scratch database, rebuilt from its notes: a connection
    cannot be pickled, so it never goes to the store."""
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.execute("create table notes (topic text, body text)")
    connection.executemany(
        "insert into notes values (:topic, :body)", [dict(note) for note in notes]
    )
    return connection


bn.ext.sessions.exclude("database")
bn.session_state.setdefault("notes", [])


@bn.ext.sessions.on_resume
def reopen() -> None:
    bn.session_state.database = open_database(bn.session_state.notes)
    bn.session_state.resumes = bn.session_state.get("resumes", 0) + 1


if "database" not in bn.session_state:
    bn.session_state.database = open_database(bn.session_state.notes)

bn.title("Research notes")
if bn.ext.sessions.resumed:
    bn.toast(f"Welcome back: {len(bn.session_state.notes)} notes restored.")

with bn.form("note", clear_on_submit=True):
    topic = bn.selectbox("Topic", ["Market", "Product", "People"])
    body = bn.text_area("Note")
    if bn.form_submit_button("Add") and body:
        note = {"topic": topic, "body": body}
        bn.session_state.notes.append(note)
        bn.session_state.database.execute(
            "insert into notes values (:topic, :body)", note
        )

shown = bn.multiselect("Show", ["Market", "Product", "People"], key="topics")
query = "select topic, body from notes"
if shown:
    query += f" where topic in ({', '.join('?' * len(shown))})"
rows = bn.session_state.database.execute(query, shown).fetchall()
bn.dataframe([{"topic": topic, "body": body} for topic, body in rows], hide_index=True)
bn.caption(f"Resumed from the store {bn.session_state.get('resumes', 0)} times.")

if bn.button("Save and leave"):
    try:
        bn.ext.sessions.evict()
        bn.info("Saved: this tab now waits in the store, and comes back as it was.")
    except StreamlitAPIException:
        bn.info("Sessions stay in memory: start the app with a store to save them.")
