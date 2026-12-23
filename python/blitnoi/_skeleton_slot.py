# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Skeletons and their slots (Streamlit 1.68's `st.skeleton`).

Whether code runs inside a `with st.skeleton()` block
(`is_in_skeleton_slot`): spinners there label the skeleton instead of adding
a second loading indicator, and a cached function's default spinner is
hidden.

And the skeletons held back for a moment: `st.skeleton()` sends a skeleton
element, then `with` replaces it with a loading block at the same place.
Streamlit's outgoing queue merges the two, so the browser never sees the
slot become an element; the server's tree would apply both, and an element
that replaces a block drops the block's children, the previous run's content
that the loading block keeps mounted under its skeleton. So the element
waits: `with` drops it, as does the run's next output when it goes to the
skeleton's place, which it replaces. Otherwise it goes before that output,
at the run's end, or after `HOLD_SECONDS`, so that a standalone skeleton
shows while slow work runs: in `slot.write(slow())`, the placeholder's
command comes after `slow()`.
"""

from __future__ import annotations

import contextvars
import sys
import threading
from typing import TYPE_CHECKING, Any, Final

from blitnoi import _blitnoi

if TYPE_CHECKING:
    from collections.abc import Callable

    from blitnoi._state import RunContext

_in_skeleton_slot: Final = contextvars.ContextVar("in_skeleton_slot", default=False)

# Long enough for `with` to follow the call, short enough not to be seen.
HOLD_SECONDS: Final = 0.05


def is_in_skeleton_slot() -> bool:
    """Whether the current code runs inside a `with st.skeleton()` block."""
    return _in_skeleton_slot.get()


def enter() -> contextvars.Token[bool]:
    """Marks the code that follows as inside a skeleton's slot."""
    return _in_skeleton_slot.set(True)


def leave(token: contextvars.Token[bool]) -> None:
    """Restores the value `enter` replaced."""
    _in_skeleton_slot.reset(token)


class Held:
    """A skeleton element not sent yet. Exactly one of sending it and
    dropping it happens, whichever comes first."""

    __slots__ = ("_done", "_lock", "_send", "_timer", "path")

    def __init__(self, path: list[int], send: Callable[[], Any]) -> None:
        self.path = path
        self._send = send
        self._lock = threading.Lock()
        self._done = False
        self._timer: threading.Timer | None = None

    def _take(self) -> bool:
        with self._lock:
            if self._done:
                return False
            self._done = True
        if self._timer is not None:
            self._timer.cancel()
        return True

    def send(self) -> None:
        """Sends the skeleton, unless it went or was dropped."""
        if self._take():
            self._send()

    def drop(self) -> None:
        """What replaces the skeleton goes instead."""
        self._take()


def hold(
    context: RunContext,
    delta: _blitnoi.Delta,
    path: list[int],
    fragment_id: str,
    script_hash: str | None,
    agent_props: str | None,
) -> None:
    """Holds the skeleton `delta` at `path`, last in the run's
    `held_skeletons`: the script's thread sends it with the run's next
    output elsewhere or at its end, or another thread after `HOLD_SECONDS`
    (none in the browser, docs/specs/wasm_spike.md)."""

    def send() -> None:
        if agent_props is None:
            _blitnoi.enqueue(delta, path, fragment_id, script_hash)
        else:
            _blitnoi.enqueue(delta, path, fragment_id, script_hash, agent_props)

    held = Held(path, send)
    context.held_skeletons.append(held)
    handle = None if sys.platform == "emscripten" else _blitnoi.current_run_handle()
    if handle is None:
        return

    def fire() -> None:
        if held._take():  # noqa: SLF001 (the timer's own entry)
            handle.enqueue(delta, path, fragment_id, agent_props)

    timer = threading.Timer(HOLD_SECONDS, fire)
    timer.daemon = True
    held._timer = timer  # noqa: SLF001 (set before it can fire)
    timer.start()


def flush(context: RunContext, path: list[int] | None = None) -> None:
    """Sends the skeletons the run holds, before its next output, which goes
    to `path`, or as the run ends; the output replaces one at its place,
    which goes no more."""
    held, context.held_skeletons = context.held_skeletons, []
    for skeleton in held:
        if skeleton.path == path:
            skeleton.drop()
        else:
            skeleton.send()
