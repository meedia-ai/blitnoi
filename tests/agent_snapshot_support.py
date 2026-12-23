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
# `lib/tests/streamlit/runtime/agent/snapshot_test_case.py` for Blitnoï.
"""A Blitnoï counterpart of Streamlit 1.67's `snapshot_test_case`: a test of
the agent API whose body runs inside a script run, with the session
recording its descriptions, and a helper that builds the snapshot of the
messages the body sent so far.

Streamlit's `DeltaGeneratorTestCase` runs `st.*` calls in the test itself
and reads its queue. Blitnoï's commands need a session, so each test method
of a `SnapshotCase` runs as the script of an `AppTest`, in the same process,
and the deltas it sends are captured, as Streamlit's queue holds them.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import threading
import unittest
from typing import Any, get_args
from zoneinfo import ZoneInfo

import blitnoi as st
from blitnoi import _agent_data as agent_data
from blitnoi import _agent_spec as agent_spec
from blitnoi import _blitnoi
from blitnoi._agent.media import MemoryFile
from blitnoi._agent.snapshot import (
    ElementState,
    Snapshot,
    build_snapshot,
    public_key,
)
from blitnoi._agent.state_common import unpack_widget_state_value
from blitnoi._state import SessionState, current
from blitnoi.proto.Delta_pb2 import Delta as DeltaProto
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg
from blitnoi.testing.v1 import AppTest


def _walk(node: dict[str, Any]) -> list[dict[str, Any]]:
    """``node`` and every descendant, in tree order."""
    found = [node]
    for child in node.get("children") or []:
        found.extend(_walk(child))
    return found


def _by_type(document: dict[str, Any], element_type: str) -> list[dict[str, Any]]:
    """Every node in ``document`` whose ``type`` is ``element_type``."""
    return [
        node for node in _walk(document["tree"]) if node.get("type") == element_type
    ]


def _one(document: dict[str, Any], element_type: str) -> dict[str, Any]:
    """The only node of ``element_type``."""
    matches = _by_type(document, element_type)
    assert len(matches) == 1, matches
    return matches[0]


def _one_keyed(
    document: dict[str, Any], element_type: str, key: str | None
) -> dict[str, Any]:
    """The only node of ``element_type`` with ``key``."""
    matches = [
        node for node in _by_type(document, element_type) if node.get("key") == key
    ]
    assert len(matches) == 1, matches
    return matches[0]


def _assert_data_resolves(data: dict[str, Any]) -> None:
    """The `data` invariant: complete, or a URL, or a known reason; never both."""
    assert data["complete"] is True or "url" in data or "unavailable" in data, data
    assert not ("url" in data and "unavailable" in data), data
    if "unavailable" in data:
        assert data["unavailable"] in get_args(agent_data.UnavailableReason), data
        assert data["complete"] is False, data


def _describe(path: list[int], body: dict[str, Any]) -> ForwardMsg:
    """A markdown element at ``path`` described by ``body``."""
    message = ForwardMsg()
    message.metadata.delta_path[:] = path
    message.metadata.agent_props = json.dumps(body)
    message.delta.new_element.markdown.body = str(body.get("props", {}).get("body", ""))
    return message


def render_value_widgets() -> None:
    """Render one of each value widget, plus the variants a request treats apart.

    Covers empty defaults, `accept_new_options`, a `format_func`, temporal
    sliders including a time-zone-aware one, and stateful containers. Each
    widget's key names what it is.
    """
    st.checkbox("Check", key="check")
    st.toggle("Toggle", key="toggle")
    st.radio("Choose", ["a", "b"], key="radio")
    st.radio("Maybe choose", ["a", "b"], index=None, key="maybe_radio")
    st.selectbox("Select", ["a", "b"], key="select")
    st.selectbox("Maybe select", ["a", "b"], index=None, key="maybe_select")
    st.selectbox("City", ["Paris", "Berlin"], accept_new_options=True, key="city")
    st.selectbox(
        "Month",
        [1, 12],
        format_func=lambda month: "January" if month == 1 else "December",
        key="month",
    )
    st.multiselect("Many", ["a", "b"], default=["a"], key="many")
    st.multiselect(
        "Tags", ["a", "b"], default=["a"], accept_new_options=True, key="tags"
    )
    st.select_slider("Step", options=["a", "b", "c"], key="step")
    st.select_slider("Span", options=["a", "b", "c"], value=("a", "c"), key="span")
    st.slider("Amount", key="amount")
    st.slider("Range", 0, 100, (20, 80), key="range")
    st.slider("Day slider", value=dt.date(2026, 1, 2), key="day_slider")
    st.slider("Time slider", value=dt.time(9, 30), key="time_slider")
    st.slider(
        "Moment slider",
        value=dt.datetime(2026, 1, 2, 9, 30, tzinfo=ZoneInfo("Europe/Berlin")),
        key="moment_slider",
    )
    st.number_input("Whole", value=3, key="whole")
    st.number_input("Fraction", value=1.5, key="fraction")
    st.number_input("Maybe number", value=None, key="maybe_number")
    st.text_input("Text", value="hello", key="text")
    st.text_area("Area", value="lines", key="area")
    st.date_input("Day", dt.date(2026, 1, 2), key="day")
    st.date_input(
        "Days",
        (dt.date(2026, 1, 1), dt.date(2026, 1, 31)),
        key="days",
    )
    st.time_input("Time", dt.time(9, 30), key="time")
    st.datetime_input("When", dt.datetime(2026, 1, 2, 9, 30), key="when")
    st.color_picker("Color", key="color")
    st.pills("Pills", ["a", "b"], default="a", key="pills")
    st.segmented_control(
        "Segments",
        ["a", "b"],
        selection_mode="multi",
        default=["a"],
        key="segments",
    )
    st.feedback("stars", key="stars")
    st.feedback("thumbs", default=1, key="thumbs")
    st.pagination(10, key="page")
    st.tabs(["A", "B"], on_change="rerun", key="tabs")
    st.expander("Open?", on_change="rerun", key="open")
    st.popover("Menu", on_change="rerun", key="pop")


def _state(snapshot: Snapshot, command: str, key: str) -> ElementState:
    """Element state for the node whose public key is ``key``."""
    matches = [
        state
        for element_id, state in snapshot.element_states.items()
        if state.command == command and public_key(element_id) == key
    ]
    assert len(matches) == 1, matches
    return matches[0]


_SCRIPT = "import agent_snapshot_support as support\nsupport._run_current()\n"
_current: dict[str, Any] = {}
_lock = threading.Lock()


def _run_current() -> None:
    """The script of a `SnapshotCase` test: the test's body, recording."""
    context = current()
    assert context is not None
    session_id = context.session_id or ""
    if _current["record"]:
        agent_spec.register_agent_session(session_id)
    original = _blitnoi.enqueue
    captured: list[ForwardMsg] = _current["messages"]

    def enqueue(
        delta: Any,
        delta_path: list[int],
        fragment_id: str = "",
        page_script_hash: str | None = None,
        agent_props: str | None = None,
    ) -> None:
        _, (encoded,) = delta.__reduce__()
        message = ForwardMsg()
        message.metadata.delta_path[:] = delta_path
        if agent_props is not None:
            message.metadata.agent_props = agent_props
        message.delta.CopyFrom(DeltaProto.FromString(encoded))
        message.delta.fragment_id = fragment_id
        captured.append(message)
        original(delta, delta_path, fragment_id, page_script_hash, agent_props)

    from blitnoi import _media  # noqa: PLC0415

    original_store = _media.store_media
    storage: _Storage = _current["storage"]

    def store_media(data: Any, mimetype: str, *args: Any, **kwargs: Any) -> str:
        url: str = original_store(data, mimetype, *args, **kwargs)
        if url and isinstance(data, bytes):
            file_id = url.rsplit("/", 1)[-1].split(".", 1)[0]
            storage._files_by_id[file_id] = MemoryFile(data, mimetype)
        return url

    _blitnoi.enqueue = enqueue  # type: ignore[assignment]
    _media.store_media = store_media  # type: ignore[assignment]
    try:
        _current["body"]()
    except BaseException as error:  # noqa: BLE001 (raised in the test's thread)
        _current["error"] = error
    finally:
        _blitnoi.enqueue = original  # type: ignore[assignment]
        _media.store_media = original_store  # type: ignore[assignment]
        agent_spec.forget_agent_session(session_id)
        _current["ran"] = True


class _Storage:
    """The media files a test's run stored, by id, as Streamlit's in-memory
    storage holds them."""

    def __init__(self) -> None:
        self._files_by_id: dict[str, MemoryFile] = {}

    def get_file(self, file_id: str) -> MemoryFile:
        return self._files_by_id[file_id.split(".", 1)[0]]


class _Queue:
    def __init__(self, messages: list[ForwardMsg]) -> None:
        self._queue = messages


class _ScriptRunCtx:
    @property
    def session_id(self) -> str:
        context = current()
        assert context is not None
        return context.session_id or ""

    @property
    def session_state(self) -> Any:
        context = current()
        assert context is not None
        return context.session_state


class SnapshotCase(unittest.TestCase):
    """A script run with agent recording on, and a helper that builds its
    snapshot. Each `test_*` method runs as the script of an `AppTest`."""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for name, method in list(vars(cls).items()):
            if name.startswith("test") and callable(method):
                setattr(cls, name, _in_script(method))

    script_run_ctx = _ScriptRunCtx()
    # Whether the session records from the start; else `_record()` starts it.
    record_by_default = True

    def _record(self) -> None:
        agent_spec.register_agent_session(self.script_run_ctx.session_id)

    @property
    def media_file_storage(self) -> _Storage:
        storage: _Storage = _current["storage"]
        return storage

    @property
    def forward_msg_queue(self) -> _Queue:
        return _Queue(_current["messages"])

    def clear_queue(self) -> None:
        _current["messages"].clear()

    def get_message_from_queue(self, index: int = -1) -> ForwardMsg:
        message: ForwardMsg = _current["messages"][index]
        return message

    def get_delta_from_queue(self, index: int = -1) -> Any:
        return _current["messages"][index].delta

    def _session_state(self) -> SessionState:
        context = current()
        assert context is not None
        return context.session_state

    def _set_stored(self, key: str, value: Any) -> None:
        """Store ``value`` as the widget's base value, before a snapshot."""
        state = self._session_state()
        element_id = next(
            widget_id for widget_id in state._metadata if public_key(widget_id) == key
        )
        state._new_widget_state[element_id] = value

    def _set_metadata(self, metadata: Any) -> None:
        self._session_state()._metadata[metadata.id] = metadata

    def _read_back(self, encoded: Any) -> Any:
        """What the app reads for ``encoded``, unpacked the way session state does."""
        metadata = self._session_state().get_widget_metadata(encoded.id)
        assert metadata is not None
        return metadata.deserializer(unpack_widget_state_value(encoded))

    def _build(
        self,
        *extra: ForwardMsg,
        query_params: dict[str, list[str]] | None = None,
        session_state: SessionState | None = None,
        use_session_state: bool = True,
    ) -> Snapshot:
        """Build a snapshot from the queued messages plus ``extra``."""
        messages = [*_current["messages"], *extra]
        state = self._session_state() if use_session_state else session_state
        return build_snapshot(
            session_id="s_7f3a",
            messages=messages,
            session_state=state,
            query_params={} if query_params is None else query_params,
        )


def _in_script(method: Any) -> Any:
    def test(self: SnapshotCase, *args: Any, **kwargs: Any) -> None:
        with _lock:
            _current.clear()
            _current["messages"] = []
            _current["storage"] = _Storage()
            _current["record"] = self.record_by_default
            _current["body"] = lambda: method(self, *args, **kwargs)
            at = AppTest.from_string(_SCRIPT, default_timeout=60)
            at.run()
            error = _current.get("error")
            ran = _current.get("ran")
        if error is not None:
            raise error
        assert ran, [e.value for e in at.exception]

    test.__name__ = method.__name__
    test.__doc__ = method.__doc__
    test.__qualname__ = method.__qualname__
    return test


__all__ = [
    "ElementState",
    "SnapshotCase",
    "agent_data",
    "dataclasses",
    "dt",
    "json",
    "render_value_widgets",
    "st",
]


# pylint: disable-next=invalid-name
class parameterized:  # noqa: N801 (the `parameterized` package's name)
    """`parameterized.expand`, which Streamlit's tests use, for a
    `unittest.TestCase` method: one method per case."""

    @staticmethod
    def expand(cases: Any) -> Any:
        def decorate(method: Any) -> Any:
            import inspect  # noqa: PLC0415
            import sys  # noqa: PLC0415

            frame = inspect.currentframe()
            assert frame is not None
            assert frame.f_back is not None
            namespace = frame.f_back.f_locals
            for index, case in enumerate(cases):
                arguments = case if isinstance(case, tuple) else (case,)

                def bound(self: Any, _arguments: Any = arguments) -> Any:
                    return method(self, *_arguments)

                suffix = arguments[0] if isinstance(arguments[0], str) else str(index)
                name = f"{method.__name__}_{index}_{''.join(c if c.isalnum() else '_' for c in str(suffix))[:40]}"
                bound.__name__ = name
                bound.__qualname__ = name
                bound.__doc__ = method.__doc__
                namespace[name] = bound
            del sys
            # None in the method's place: its cases stand for it.

        return decorate
