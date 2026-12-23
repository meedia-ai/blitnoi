# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The end of a container, a Blitnoï extension (docs/specs/speci_issue_10126.md):
`bn.ext.end()` clears, at once, what the previous runs showed after the
current place of a container, rather than leaving it stale, faded, until the
run ends.

The browser keeps what a container showed in the last runs until the run
that replaces it ends, and Streamlit greys out what this run has not sent
again. A container that shows fewer elements than before keeps the extra
ones, faded, for as long as the run lasts: the ghosts of #10126. The server
knows how many places each container took in the session's last runs, which
`note` counts as elements are sent; `end` fills the places this run has not
taken with empty elements, which the browser hides, as it does those of
`st.empty()`. Only what the protocol already carries goes to the browser
(policy, Tier 0).

The count is what the browser may still show: a run that reached its end
gives it, as the browser then drops what the run did not send again; any
other run, a fragment's, one stopped or one that failed, can only add to it.
Too high a count costs empty elements, which show nothing; too low a one
leaves stale elements, as without the extension.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from blitnoi import _blitnoi
from blitnoi._state import current
from blitnoi.errors import StreamlitAPIException

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

# A container: its root, and the path of its block in it.
Key = tuple[int, tuple[int, ...]]

_lock = threading.Lock()
# For each session, how many places each container took in its last runs.
_counts: dict[str, dict[Key, int]] = {}


def note(
    context: Any, root_container: int, parent_path: tuple[int, ...], index: int
) -> None:
    """Counts the place `index` of a container as taken by the run."""
    counts = context.container_counts
    key = (root_container, parent_path)
    if counts.get(key, 0) <= index:
        counts[key] = index + 1


def finish_run(context: Any, *, complete: bool) -> None:
    """Keeps what the run took of each container: in place of what earlier
    runs took after a full run that reached its end, which the browser
    settles; in addition to it otherwise (FR-3)."""
    session_id = context.session_id
    if session_id is None:
        return
    taken = context.container_counts
    with _lock:
        if complete:
            _counts[session_id] = taken
            return
        counts = _counts.setdefault(session_id, {})
        for key, count in taken.items():
            if counts.get(key, 0) < count:
                counts[key] = count


def forget_session(session_id: str) -> None:
    if _counts:
        with _lock:
            _counts.pop(session_id, None)


def end(container: DeltaGenerator | None = None) -> None:
    """Blitnoï extension: ends a container here, clearing at once what the
    previous runs showed after this place, instead of leaving it greyed out
    until the run ends.

    On a rerun, Streamlit keeps what the last run showed, faded, until the
    run sends something new in its place or ends. A container that shows
    fewer elements than before, a chat message that streams a shorter
    answer, a step of a wizard that has fewer widgets than the one before,
    keeps the extra ones, faded, for as long as the run lasts. Call
    ``bn.ext.end()`` once the container has everything this run shows in it:
    what came after goes from the page at once.

        with st.chat_message("assistant"):
            st.write_stream(answer)
            bn.ext.end()            # the longer answer before goes now
        slow_computation()

    Parameters
    ----------
    container : DeltaGenerator or None
        The container to end: ``st.sidebar``, a container, a column, a tab,
        an expander... ``None`` (default) ends the one the next command would
        write to: the innermost ``with`` block, or the main area.

    What the script writes to the container afterwards goes after the
    places cleared. A placeholder, ``st.empty()``, holds one element: ending
    it does nothing. Outside a script run, ``end`` does nothing, as commands
    show nothing there. On Streamlit, ``st.ext`` does not exist: a script
    meant for both tests ``hasattr(st, "ext")`` first.
    """
    from blitnoi._delta_generator import (  # noqa: PLC0415 (import cycle)
        DeltaGenerator,
        LockedCursor,
        main_dg,
    )

    if container is not None and not isinstance(container, DeltaGenerator):
        raise StreamlitAPIException(
            "bn.ext.end() ends a container, such as st.sidebar or what "
            f"st.container() returns, not {type(container).__name__}.",
            error_id="end-not-a-container",
        )
    context = current()
    if context is None or context.session_id is None:
        return
    dg = main_dg if container is None else container
    place = dg._place(context, is_element=True)
    if place is None:
        return
    target, cursor = place
    if isinstance(cursor, LockedCursor):
        return
    key = (cursor.root_container, cursor.parent_path)
    with _lock:
        shown = _counts.get(context.session_id, {}).get(key, 0)
    for _ in range(cursor.index, shown):
        target._enqueue(_blitnoi.empty())
