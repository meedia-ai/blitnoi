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
# `streamlit.elements.form` for Blitnoï.
"""`st.form` and `st.form_submit_button`, with the rules of Streamlit 1.66.

A form is a block whose widgets the browser holds back until one of its
submit buttons is pressed, then sends all at once; the browser also clears
the form after a submission when asked to. The server marks the block and
its widgets with the form's ID, and enforces Streamlit's rules.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _blitnoi, _docs, _form_rules, _i18n
from blitnoi._caching import check_cache_replay_rules
from blitnoi._commands import _check_height, _check_width
from blitnoi._state import current, session_state
from blitnoi._widgets import _button, _check_button_type
from blitnoi.errors import (
    StreamlitDuplicateElementKey,
    StreamlitInvalidLayoutContextError,
    StreamlitValueAssignmentNotAllowedError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator


def form(
    self: DeltaGenerator,
    key: str,
    clear_on_submit: bool = False,
    *,
    enter_to_submit: bool = True,
    border: bool = True,
    width: int | str = "stretch",
    height: int | str = "content",
    validator: Callable[..., Any] | None = None,
) -> DeltaGenerator:
    if self._current_form_id():
        raise StreamlitInvalidLayoutContextError(
            "Forms cannot be nested in other forms."
        )
    check_cache_replay_rules()
    context = current()
    if context is not None and key is not None and session_state().is_set_this_run(key):
        raise StreamlitValueAssignmentNotAllowedError(key)

    # A form is identified by its key.
    form_id = key
    if context is not None:
        if form_id in context.form_ids:
            raise StreamlitDuplicateElementKey(key)
        context.form_ids.add(form_id)

    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True)
    rule = _form_rules.checked_validator(validator)
    # A form with rules is cleared by the server, once a submission is
    # accepted, rather than by the browser as it submits
    # (docs/specs/speci_issue_7165.md, FR-17).
    clear_on_submit = bool(clear_on_submit)
    options: dict[str, Any] = {
        "enter_to_submit": enter_to_submit,
        "border": border,
        "width": width,
        "height": height,
    }
    sent_clear = context is not None and _form_rules.browser_clears(
        form_id, clear_on_submit, rule is not None
    )
    block = self._block(
        _blitnoi.form(
            form_id,
            clear_on_submit=clear_on_submit if context is None else sent_clear,
            **options,
        ),
        "form",
        agent_props=(
            _agent_spec.block(
                "form",
                key=form_id,
                clear_on_submit=clear_on_submit,
                enter_to_submit=enter_to_submit,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    if context is not None:
        block._form_id = form_id
        # The rules of the form, as the run that renders it declares them.
        state = session_state()
        context.form_blocks[form_id] = _form_rules.FormBlock(
            form_id,
            options,
            block._block_delta_path,
            block._creating_fragment_id or "",
            context.script_hash,
            clear_on_submit,
            sent_clear,
            has_rules=rule is not None,
        )
        state.set_form_server_clear(form_id, clear_on_submit and not sent_clear)
        if rule is not None:
            state.note_form_rules(form_id, True)
        state.set_form_validator(
            form_id, rule, fragment_id=block._creating_fragment_id or ""
        )
    return block


@_docs.extends(_docs.callback("on_click"))
def form_submit_button(
    self: DeltaGenerator,
    label: str = "Submit",
    help: str | None = None,
    on_click: Callable[..., Any] | None = None,
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    key: str | int | None = None,
    type: str = "secondary",
    icon: str | None = None,
    icon_position: str = "left",
    disabled: bool = False,
    use_container_width: bool | None = None,
    width: int | str = "content",
    shortcut: str | None = None,
    wrap: bool | None = None,
    size: str | None = None,
    skip_validation: bool = False,
    focus: bool = False,
) -> bool:
    if use_container_width is not None:
        width = "stretch" if use_container_width else "content"
    _check_button_type(type, icon_position)
    # Without a key, a submit button gets one, which st.session_state shows.
    form_id = self._current_form_id()
    submit_key = (
        None if key is None else str(key)
    ) or f"FormSubmitter:{form_id}-{label}"
    # Streamlit's own label, translated; the key keeps the widget's identity.
    label = _i18n.builtin_default(label, "Submit", markdown=True)
    # The summary of a refused submission, before the form's first submit
    # button, or before the form's columns or container that hold it
    # (docs/specs/speci_issue_7165.md).
    context = current()
    if context is not None and form_id not in context.form_summaries_shown:
        summary = session_state().form_summary(form_id)
        if summary is not None:
            place = _form_rules.summary_place(self, context, form_id)
            _form_rules.error(place, summary)
        context.form_summaries_shown.add(form_id)
    return _button(
        self, label, submit_key, help, True, on_click, args, kwargs,
        type=type, icon=icon, icon_position=icon_position, disabled=disabled,
        width=width, shortcut=shortcut, wrap=wrap, size=size,
        skip_validation=bool(skip_validation), focus=focus,
    )  # fmt: skip
