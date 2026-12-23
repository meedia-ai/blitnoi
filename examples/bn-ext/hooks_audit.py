# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An audit trail of sessions (Blitnoï extension,
docs/specs/speci_issue_7688.md): `on_start` records an arrival, `on_end` a
departure with how the session ended and how long it lasted.

    uv run blitnoi run examples/bn-ext/hooks_audit.py --blitnoi.sessions.disconnectedTtl 0

Open the page in two tabs, close one, refresh the other: the trail fills.
With `disconnectedTtl` at 0 a closed tab ends its session at once; by
default the server waits two minutes for it to come back. Stop the server
with Ctrl-C: the sessions still open end with "shutdown".
"""

import datetime
import threading

import pandas as pd

import blitnoi as bn


@bn.cache_resource
def audit() -> tuple[list[dict], threading.Lock]:
    """The trail, the process's and shared by every session, with a lock that
    keeps two sessions from writing at once. A module global would not do:
    each run of the script makes it again."""
    return [], threading.Lock()


TRAIL, LOCK = audit()


def now() -> datetime.datetime:
    return datetime.datetime.now().replace(microsecond=0)


@bn.ext.sessions.on_start
def arrive() -> None:
    """Once, in the session's first run: who came, from where."""
    bn.session_state.started = now()
    headers = bn.context.headers
    agent = headers.get("User-Agent", "") if headers is not None else ""
    with LOCK:
        TRAIL.append(
            {
                "At": bn.session_state.started,
                "Event": "started",
                "From": bn.context.ip_address or "?",
                "Browser": agent[:40],
                "Lasted": None,
            }
        )


@bn.ext.sessions.on_end
def leave() -> None:
    """Once, when the session leaves: how, and after how long."""
    started = bn.session_state.get("started")
    with LOCK:
        TRAIL.append(
            {
                "At": now(),
                "Event": bn.ext.sessions.ending,
                "From": "",
                "Browser": "",
                "Lasted": str(now() - started) if started else None,
            }
        )


bn.title("Sessions")
with LOCK:
    trail = pd.DataFrame(TRAIL)
started_count = int((trail["Event"] == "started").sum()) if len(trail) else 0
ended_count = len(trail) - started_count
left, right = bn.columns(2)
left.metric("Sessions started", started_count)
right.metric("Sessions ended", ended_count)
bn.dataframe(trail.iloc[::-1], hide_index=True, width="stretch")
bn.button("Refresh")
bn.caption(
    "This session started at "
    f"{bn.session_state.get('started', now()):%H:%M:%S}. Close a tab and "
    "refresh this one: its departure shows, with how it ended, `closed` "
    "here, `evicted` with a store, `shutdown` when the server stops."
)
