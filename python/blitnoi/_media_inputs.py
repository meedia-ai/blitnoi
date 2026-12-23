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
# `streamlit.elements.widgets.audio_input` for Blitnoï.
"""Widgets that record, with the signatures and rules of Streamlit 1.66:
`st.audio_input` and `st.camera_input`.

The browser uploads the recording or the snapshot as `st.file_uploader`
uploads files, and names it in the widget's state.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _blitnoi, _docs, _form_rules
from blitnoi._commands import _check_width, _help_text
from blitnoi._extra_widgets import _check_policies, checked_label
from blitnoi._files import (
    DeletedFile,
    UploadedFile,
    _get_upload_files,
    enforce_filename_restriction,
)
from blitnoi._state import element_id
from blitnoi._widgets import _label_visibility, _register
from blitnoi.errors import StreamlitValueError

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

ALLOWED_SAMPLE_RATES = frozenset(
    {8000, 11025, 16000, 22050, 24000, 32000, 44100, 48000}
)
_RESOLUTION_TO_HEIGHT = {"480p": 480, "720p": 720, "1080p": 1080}


class _RecordingSerde:
    """One uploaded file, whose name must have this extension."""

    def __init__(self, extension: str) -> None:
        self.extension = extension

    def deserialize(self, ui_value: Any) -> UploadedFile | DeletedFile | None:
        files = _get_upload_files(ui_value)
        file = files[0] if files else None
        if file is not None and not isinstance(file, DeletedFile):
            enforce_filename_restriction(file.name, [self.extension])
        return file

    def serialize(self, file: Any) -> list[tuple[Any, ...]]:
        if file is None or isinstance(file, DeletedFile):
            return []
        return [(file.file_id, file.name, file.size, file._file_urls._fields())]


@_docs.extends(_docs.callback("on_change"))
def audio_input(
    self: DeltaGenerator,
    label: str,
    *,
    sample_rate: int | None = 16000,
    key: str | int | None = None,
    help: str | None = None,  # noqa: A002
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    disabled: bool = False,
    label_visibility: str = "visible",
    width: int | str = "stretch",
    required: bool | str = False,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> UploadedFile | None:
    if sample_rate is not None and sample_rate not in ALLOWED_SAMPLE_RATES:
        raise StreamlitValueError(
            "sample_rate",
            [str(rate) for rate in sorted(ALLOWED_SAMPLE_RATES)] + ["None"],
        )
    key = None if key is None else str(key)
    callback = _check_policies(self, key, on_change, writes_allowed=False, modes=True)
    label = checked_label(label)
    visibility = _label_visibility(label_visibility)
    widget_id = element_id(
        "audio_input",
        user_key=key,
        dg=self,
        key_as_main_identity=True,
        label=label,
        help=help,
        width=width,
        sample_rate=sample_rate,
    )
    _check_width(width, allow_content=False)
    serde = _RecordingSerde(".wav")
    required_message, rule = _form_rules.rules_of(self, required, validator)
    recording, _ = _register(
        widget_id,
        key,
        serde.deserialize,
        "file_uploader_state_value",
        callback,
        args,
        kwargs,
        disabled,
        serde.serialize,
        form_id=self._current_form_id(),
        required=required_message,
        validator=rule,
        label=str(label),
    )
    self._enqueue(
        _form_rules.marked(
            _blitnoi.audio_input(
                widget_id,
                _form_rules.shown_label(str(label), required_message, label_visibility),
                # As in Streamlit, a label-less recorder has no help.
                help=_help_text(help) if label and help is not None else "",
                form_id=self._current_form_id(),
                disabled=disabled,
                label_visibility=visibility,
                sample_rate=sample_rate,
                width=width,
                ignore_rerun=on_change == "ignore",
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "audio_input",
                key=widget_id,
                support="action_unsupported",
                label=label,
                sample_rate=sample_rate,
                help=(_help_text(help) if label and help is not None else "") or None,
                disabled=disabled,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return None if isinstance(recording, DeletedFile) else recording


@_docs.extends(_docs.callback("on_change"))
def camera_input(
    self: DeltaGenerator,
    label: str,
    key: str | int | None = None,
    help: str | None = None,  # noqa: A002
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    disabled: bool = False,
    label_visibility: str = "visible",
    resolution: str | None = None,
    width: int | str = "stretch",
    required: bool | str = False,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> UploadedFile | None:
    if resolution is not None and resolution not in _RESOLUTION_TO_HEIGHT:
        raise StreamlitValueError("resolution", ["'480p'", "'720p'", "'1080p'", "None"])
    key = None if key is None else str(key)
    callback = _check_policies(self, key, on_change, writes_allowed=False, modes=True)
    label = checked_label(label)
    visibility = _label_visibility(label_visibility)
    widget_id = element_id(
        "camera_input",
        user_key=key,
        dg=self,
        key_as_main_identity=True,
        label=label,
        help=help,
        width=width,
        resolution=resolution,
    )
    _check_width(width, allow_content=False)
    serde = _RecordingSerde(".jpg")
    required_message, rule = _form_rules.rules_of(self, required, validator)
    snapshot, _ = _register(
        widget_id,
        key,
        serde.deserialize,
        "file_uploader_state_value",
        callback,
        args,
        kwargs,
        disabled,
        serde.serialize,
        form_id=self._current_form_id(),
        required=required_message,
        validator=rule,
        label=str(label),
    )
    self._enqueue(
        _form_rules.marked(
            _blitnoi.camera_input(
                widget_id,
                _form_rules.shown_label(str(label), required_message, label_visibility),
                help="" if help is None else _help_text(help),
                form_id=self._current_form_id(),
                disabled=disabled,
                label_visibility=visibility,
                resolution_height=None
                if resolution is None
                else _RESOLUTION_TO_HEIGHT[resolution],
                width=width,
                ignore_rerun=on_change == "ignore",
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "camera_input",
                key=widget_id,
                support="action_unsupported",
                label=label,
                resolution=resolution,
                help=_help_text(help) or None,
                disabled=disabled,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return None if isinstance(snapshot, DeletedFile) else snapshot
