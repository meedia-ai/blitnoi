# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Focus on a widget, a Blitnoï extension (docs/specs/speci_issue_3899.md):
`focus=True` on an input widget puts the keyboard focus in it when it
appears on the page, once, as the widget mounts; a rerun that keeps the
widget leaves the focus where it is (FR-3, FR-4).

The command's element carries one Blitnoï field, `blitnoi_focus`, which the
patched frontend's element renderer reads (FR-2); without it, the element
is Streamlit's, byte for byte.
"""

from __future__ import annotations

from typing import Any

from blitnoi import _blitnoi, _docs
from blitnoi.errors import StreamlitAPIException

# The commands that take `focus` (FR-1).
COMMANDS = (
    "text_input",
    "text_area",
    "number_input",
    "selectbox",
    "multiselect",
    "date_input",
    "time_input",
    "datetime_input",
    "slider",
    "select_slider",
    "checkbox",
    "toggle",
    "radio",
    "color_picker",
    "file_uploader",
    "audio_input",
    "camera_input",
    "pills",
    "segmented_control",
    "feedback",
    "button",
    "download_button",
    "form_submit_button",
    "chat_input",
)

DOC = """
focus : bool
    Whether the widget takes the keyboard focus when it appears on the
    page: once, as it is shown, on its first control. A rerun that keeps
    the widget leaves the focus where it is. Ask on one widget of a page;
    when several ask, the last shown wins. Blitnoï extension.
"""


def check(focus: Any) -> bool:
    """`focus` as a bool; anything else raises `focus-not-bool` (FR-7)."""
    if isinstance(focus, bool):
        return focus
    raise StreamlitAPIException(
        f"`focus` must be True or False, not {type(focus).__name__}.",
        error_id="focus-not-bool",
    )


def mark(delta: Any, focus: Any) -> Any:
    """The widget's element, with Blitnoï's field when `focus` asks for it
    (FR-2); as Streamlit sends it otherwise."""
    if check(focus):
        _blitnoi.set_focus(delta)
    return delta


def document(widgets: type) -> None:
    """Documents `focus` on the commands of `widgets`, the DeltaGenerator
    (D-1)."""
    for name in COMMANDS:
        _docs.extend(getattr(widgets, name), DOC)
