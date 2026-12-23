# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The number of sessions connected, at the top of the page, kept up to date
in every tab (Blitnoï extensions, docs/specs/speci_issue_7688.md and
docs/specs/speci_issue_10067.md).

    uv run blitnoi run examples/bn-ext/hooks_online.py --blitnoi.sessions.disconnectedTtl 0

`on_start` and `on_end` count the sessions in `bn.ext.server_state`, and
every session that shows the count reruns when it changes: open a tab, and
the others go up at once, with no polling. A session is a tab, so one
person with two tabs counts twice. With `disconnectedTtl` at 0 a closed tab
leaves at once; by default the server waits two minutes for it to come back.
The count is the process's: replicas share it with
`blitnoi.serverstate.backend = "redis"`.
"""

import blitnoi as bn

state = bn.ext.server_state


@bn.ext.sessions.on_start
def arrive() -> None:
    """Once, in the session's first run: one more."""
    with state.lock("online"):
        state["online"] = state.get("online", 0) + 1


@bn.ext.sessions.on_end
def leave() -> None:
    """Once, when the session leaves: one less, for the sessions still here."""
    with state.lock("online"):
        state["online"] = max(state.get("online", 1) - 1, 0)


online = state.get("online", 0)  # this session now follows "online"
title, count = bn.columns([3, 1], vertical_alignment="center")
title.title("Who is here")
count.metric("Sessions connected", online)

bn.write(
    "Open this page in another tab: the count goes up here at once. Close "
    "that tab, and it goes down."
)
