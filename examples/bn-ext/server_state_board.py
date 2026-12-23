# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A board every session shares, which reruns the viewers when it changes
(Blitnoï extension, docs/specs/speci_issue_10067.md).

    uv run blitnoi run examples/bn-ext/server_state_board.py

Open the page in two browser tabs and take a shift in one: the other shows
it at once, with no polling and no refresh button. A run that reads a key
follows it; assigning the key reruns the sessions that follow it, but not
the one that made the change, and keeps their widget values.
"""

import pandas as pd

import blitnoi as bn

SHIFTS = ["Mon 08:00", "Mon 20:00", "Tue 08:00", "Tue 20:00"]
state = bn.ext.server_state


def empty_board() -> pd.DataFrame:
    return pd.DataFrame({"Shift": SHIFTS, "Taken by": [""] * len(SHIFTS)})


# Reading a key is enough to follow it. The first session to arrive fills it.
if "board" not in state:
    state["board"] = empty_board()

bn.title("Shift board")
bn.caption("Open this page in a second tab: both follow the same board.")

bn.dataframe(
    state.board,  # this session now follows "board"
    hide_index=True,
    width="stretch",
    alt="The shifts of the week and who takes each one",
)

who = bn.text_input("Your name", key="who")
shift = bn.selectbox("Shift", SHIFTS, key="shift")
take, give_back = bn.columns(2)

if take.button("Take the shift", type="primary", width="stretch"):
    if not who:
        bn.warning("Type your name first.")
    else:
        # Read, change, write: the lock keeps two sessions from writing over
        # each other, and the value assigned is a new object, not the shared
        # one changed in place.
        with state.lock("board"):
            board = state.board.copy()
            board.loc[board["Shift"] == shift, "Taken by"] = who
            state.board = board
        bn.rerun()  # the other sessions were rerun; this one reruns itself

if give_back.button("Give it back", width="stretch"):
    with state.lock("board"):
        board = state.board.copy()
        board.loc[board["Shift"] == shift, "Taken by"] = ""
        state.board = board
    bn.rerun()


@bn.fragment
def notice_board():
    """A fragment that reads a key of its own: a change to it reruns this
    fragment alone, and leaves the rest of the page as it is."""
    notice = state.get("notice")
    if notice:
        bn.warning(notice, icon=":material/campaign:")
    else:
        bn.caption("No notice.")


notice_board()
message = bn.text_input("Notice for everybody", key="message")
if bn.button("Post the notice"):
    state["notice"] = message  # only the fragment above reruns elsewhere
    bn.rerun()
if bn.button("Clear the notice"):
    # A change nobody needs to see at once reruns nobody.
    with state.no_rerun():
        state["notice"] = ""
    bn.rerun()

bn.caption(
    "A value equal to the one held reruns nobody, and a burst of changes "
    "reruns each session at most once per "
    "`blitnoi.serverstate.minRerunInterval`. Several replicas share the "
    'board through Redis, with `[blitnoi.serverstate] backend = "redis"`.'
)
