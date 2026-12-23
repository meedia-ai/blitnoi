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
# Parts adapted from Streamlit's
# `streamlit.commands.execution_control` for Blitnoï.
"""`st.rerun` and `st.stop`, with the semantics of Streamlit 1.66."""

from __future__ import annotations

from collections.abc import Sequence
from itertools import dropwhile
from typing import Any, cast

from blitnoi import _blitnoi
from blitnoi._state import RerunScript, RunContext, current
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidLayoutContextError,
    StreamlitInvalidParameterTypeError,
    StreamlitValueError,
)

_SCOPES = ["'app'", "'fragment'", "a fragment key", "a list of keys"]


def rerun(scope: Any = "app") -> None:
    """Stops the script and runs it again: the whole app, the fragment that
    runs, or the fragments with the given keys."""
    if isinstance(scope, int):
        scope = str(scope)
    if isinstance(scope, (bytes, bytearray)) or not isinstance(scope, (str, Sequence)):
        raise StreamlitInvalidParameterTypeError(
            "scope", type(scope).__name__, ["str", "int", "list[str | int]"]
        )
    if isinstance(scope, str) and scope == "":
        raise StreamlitValueError("scope", _SCOPES, detail="Got an empty string.")
    if not isinstance(scope, str):
        if len(scope) == 0:
            raise StreamlitValueError("scope", _SCOPES, detail="Got an empty list.")
        scope = _fragment_keys(scope)  # pylint: disable=redefined-variable-type
    context = current()
    if context is None:
        return  # Outside a script run, as in Streamlit: nothing happens.
    fragment_ids = _new_fragment_id_queue(context, scope)
    if context.in_callback:
        # As in Streamlit, the callback stops; its rerun joins those of the
        # interaction's other callbacks once they have all run.
        raise RerunScript((fragment_ids, scope != "app", None))
    _blitnoi.request_rerun(fragment_ids, scope != "app")
    raise RerunScript


def _fragment_keys(scope: Sequence[Any]) -> list[str]:
    keys: list[str] = []
    for name in scope:
        if isinstance(name, int):
            keys.append(str(name))
        elif not isinstance(name, str):
            raise StreamlitInvalidParameterTypeError(
                "scope list items", type(name).__name__, ["str", "int"]
            )
        elif name == "":
            raise StreamlitValueError(
                "scope list items",
                ["non-empty strings or ints"],
                detail="Found an empty string in the list.",
            )
        else:
            keys.append(name)
    for name in keys:
        if name in {"app", "fragment"}:
            raise StreamlitValueError(
                "scope",
                ["fragment keys"],
                detail=f"'{name}' is a reserved scope name and cannot appear inside a "
                f"list. Pass '{name}' directly as a string.",
            )
    return keys


def _new_fragment_id_queue(context: RunContext, scope: str | list[str]) -> list[str]:
    """The fragments a rerun runs; none for the whole app."""
    if scope == "app":
        return []
    if scope != "fragment":
        # Fragment keys, which only callbacks may name.
        if not context.in_callback:
            raise StreamlitAPIException(
                "Passing a fragment key to `st.rerun()` is only allowed from a "
                "widget callback (e.g. `on_change` / `on_click`). Calling it "
                "from the main script body or a fragment body would abort the "
                "current run. If you meant to rerun the whole app or the "
                "current fragment, use `scope='app'` or `scope='fragment'`.",
                error_id="rerun-keyed-outside-callback",
            )
        return cast("list[str]", context.fragment_storage.resolve_target(scope))
    # The fragment that runs, and those after it, only in a fragment run.
    queue = context.fragment_ids_this_run
    if not queue:
        raise StreamlitInvalidLayoutContextError(
            'scope="fragment" can only be specified from `@st.fragment`-decorated '
            "functions during fragment reruns."
        )
    new_queue = list(dropwhile(lambda x: x != context.fragment_id, queue))
    if not new_queue:  # pragma: no cover
        raise RuntimeError(
            "Could not find current_fragment_id in fragment_id_queue. "
            "This should never happen."
        )
    return new_queue


def stop() -> None:
    """Stops the script; what it has shown so far stays on the page."""
    if current() is None:
        return  # Outside a script run, as in Streamlit: nothing happens.
    raise _blitnoi.StopScript("st.stop()")
