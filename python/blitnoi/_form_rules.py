# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Rules that a form checks when it is submitted, a Blitnoï extension
(docs/specs/speci_issue_7165.md): the `required` and `validator` parameters
of the widgets, the `validator` of `st.form`, and the `skip_validation` of
its submit buttons.

The rules run on the server, in the run the submission triggers, after the
submitted values reach `st.session_state` and before any callback. A
submission that fails them is refused: its button returns False, its
callback does not run, nothing is cleared, and each message is shown as an
error alert after its widget, with a summary before the first submit
button: before the layout block that holds it, when the button sits in
columns or a container of the form, so that the summary spans the form
rather than a column. A form without rules behaves exactly as on Streamlit.
Both texts Blitnoï writes, the required field's and the summary, are
Streamlit built-in texts to `blitnoi.i18n.translateBuiltins`.

A form with `clear_on_submit=True` and rules is cleared only once a
submission is accepted: its block reaches the browser with the flag off, so
that the browser does not clear it as it submits, and at the end of the run
of an accepted submission the block goes again with `blitnoi_form_clear`, on
which the patched frontend clears it as it would have (FR-17). The block is
sent before the form's widgets say whether they have rules, so it goes with
the developer's flag, unless the form had rules in its last run, and again
with the flag it needs once that is known (§7.2).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from blitnoi import _blitnoi, _docs
from blitnoi.errors import StreamlitAPIException

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator
    from blitnoi._state import RunContext

# What a required field says when its parameter is True.
REQUIRED_MESSAGE = "This field is required."
# What the summary of a refused submission says, by the number of fields in
# error: the value is a named placeholder, as in the other built-in texts.
SUMMARY_ONE = (
    "This form was not submitted. Fix the {n} error in the form and submit again."
)
SUMMARY_MANY = (
    "This form was not submitted. Fix the {n} errors in the form and submit again."
)
# What follows the visible label of a required field (FR-15): a red
# asterisk, escaped so that no `*` of the label makes it emphasis.
REQUIRED_MARKER = " :red[\\*]"
REQUIRED_MARKER_OPTION = "blitnoi.forms.showRequiredMarker"

# The widgets that take `required`, and when each is empty (FR-1).
_EMPTY = {
    "text_input": 'None, "", or only whitespace',
    "text_area": 'None, "", or only whitespace',
    "number_input": "None",
    "selectbox": "None",
    "radio": "None",
    "multiselect": "[]",
    "date_input": "None; in range mode, () or a range with only its start chosen",
    "time_input": "None",
    "datetime_input": "None",
    "file_uploader": "None, or [] with accept_multiple_files",
    "camera_input": "None",
    "audio_input": "None",
    "feedback": "None",
    "checkbox": 'False: a box that must be ticked, such as "I accept the terms"',
    "toggle": "False: a toggle that must be on",
}
# The widgets that take `validator` only: they always have a value, or keep
# Streamlit's `required` (FR-2).
_VALIDATED = ("slider", "select_slider", "color_picker", "pills", "segmented_control")


def document(widgets: type[DeltaGenerator]) -> None:
    """Documents the parameters of the rules on the widgets, the form and
    its submit buttons of `widgets`, the DeltaGenerator (D-1, D-2)."""
    for name, empty in _EMPTY.items():
        _docs.extend(
            getattr(widgets, name),
            f"""
            required : bool or str
                Whether the form refuses a submission while the widget is
                empty, when its value is {empty}. True says "{REQUIRED_MESSAGE}";
                a string is the message. The widget's visible label ends with
                a red asterisk, unless `blitnoi.forms.showRequiredMarker` is
                false. Only inside `st.form`.
            """,
        )
    for name in (*_EMPTY, *_VALIDATED):
        note = (
            " It is separate from `validate`, which the browser checks: both"
            " can be used."
            if name == "text_input"
            else ""
        )
        _docs.extend(
            getattr(widgets, name),
            f"""
            validator : callable or None
                Called with the widget's value when its form is submitted: it
                returns a message, which refuses the submission and shows after
                the widget, or None or "" for a good value. It is not called
                for an empty value, which is `required`'s to refuse. Only
                inside `st.form`.{note}
            """,
        )
    _docs.extend(
        widgets.form,
        """
        validator : callable or None
            Called with no argument when the form is submitted and no widget
            is in error. It reads the submitted values in `st.session_state`,
            and returns None, "" or an empty mapping for a valid form, a
            message for the form as a whole, or a mapping from widget keys to
            the messages shown after those widgets. A refused submission
            keeps what was typed, every submit button returns False, and no
            callback runs. A form with rules and `clear_on_submit=True`
            clears once a submission is accepted only.
        """,
    )
    _docs.extend(
        widgets.form_submit_button,
        """
        skip_validation : bool
            Whether a submission with this button runs no rule, for a button
            such as "Cancel" or "Save draft".
        """,
    )


def required_message(required: Any) -> str | None:
    """The message a `required` parameter asks for; None when it asks for
    nothing."""
    if required is False or required is None:
        return None
    if required is True:
        return translated(REQUIRED_MESSAGE)
    if not isinstance(required, str):
        raise StreamlitAPIException(
            f"`required` must be True, False or a message string, not "
            f"{type(required).__name__}.",
            error_id="required-invalid-type",
        )
    if not required:
        raise StreamlitAPIException(
            "`required` cannot be an empty string. Pass True to use the "
            "default message.",
            error_id="required-empty-message",
        )
    return required


def shown_label(label: str, required: str | None, label_visibility: str) -> str:
    """The label the browser shows: a required widget's has a red asterisk
    after it, when it is visible and the option leaves the marker on. The
    widget's ID and what AppTest reports keep the label as given."""
    if required is None or label_visibility != "visible" or not label:
        return label
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    if not _config.get_option(REQUIRED_MARKER_OPTION):
        return label
    return label + REQUIRED_MARKER


def checked_validator(validator: Any) -> Callable[..., Any] | None:
    """The validator a parameter gives, checked."""
    if validator is None:
        return None
    if not callable(validator):
        raise StreamlitAPIException(
            f"`validator` must be a callable or None, not {type(validator).__name__}.",
            error_id="validator-invalid-type",
        )
    return cast("Callable[..., Any] | None", validator)


def rules_of(
    dg: DeltaGenerator, required: Any = False, validator: Any = None
) -> tuple[str | None, Callable[..., Any] | None]:
    """The rules a widget declares, checked; both are None outside a form,
    where they mean nothing."""
    message = required_message(required)
    rule = checked_validator(validator)
    if message is None and rule is None:
        return None, None
    form_id = dg._current_form_id()
    if not form_id:
        raise StreamlitAPIException(
            "`required` and `validator` can only be used on widgets inside st.form.",
            error_id="validation-outside-form",
        )
    note_rules(form_id)
    return message, rule


@dataclass
class FormBlock:
    """A form's block as the run sent it, which the run sends again when
    the browser must clear the form differently, or clear it now."""

    form_id: str
    # The block's arguments but `clear_on_submit`, and where it is.
    options: dict[str, Any]
    delta_path: list[int]
    fragment_id: str
    script_hash: str
    # What the developer asked for, and what the browser was last told.
    clear_on_submit: bool
    sent_clear: bool
    # Whether the run declared a rule for the form, so far.
    has_rules: bool = False

    def send(
        self, form_clear: int | None = None, form_focus: int | None = None
    ) -> None:
        _blitnoi.enqueue(
            _blitnoi.form(
                self.form_id,
                clear_on_submit=self.sent_clear,
                blitnoi_form_clear=form_clear,
                blitnoi_form_focus=form_focus,
                **self.options,
            ),
            self.delta_path,
            self.fragment_id,
            self.script_hash,
        )


def browser_clears(form_id: str, clear_on_submit: bool, has_rules: bool) -> bool:
    """Whether a form's block goes with `clear_on_submit` on: as the
    developer asks, unless the form has rules, or had some in its last run,
    in which case the server clears it once a submission is accepted."""
    from blitnoi._state import session_state  # noqa: PLC0415 (import cycle)

    return clear_on_submit and not (
        has_rules or session_state().form_had_rules(form_id)
    )


def note_rules(form_id: str) -> None:
    """Records that the form has a rule; a form the browser was told to
    clear by itself is told not to, from now on."""
    from blitnoi._state import current  # noqa: PLC0415 (import cycle)

    context = current()
    if context is None:
        return
    state = context.session_state
    state.note_form_rules(form_id, True)
    block = context.form_blocks.get(form_id)
    if block is None or block.has_rules:
        return
    block.has_rules = True
    if block.sent_clear:
        block.sent_clear = False
        state.set_form_server_clear(form_id, True)
        block.send()


def finish_run(context: RunContext, *, keep_pending: bool) -> None:
    """At the end of a run: clears the forms whose submission it accepted,
    moves focus to the first field in error of those whose submission it
    refused (option B), and gives back to the browser the clearing of the
    forms that had rules in their last run and have none now. `keep_pending`
    keeps the clears of forms the run did not show, for the next run, when
    a rerun cut it short."""
    state = context.session_state
    to_clear, to_focus = state.take_forms_to_clear()
    for form_id, block in context.form_blocks.items():
        clears = block.clear_on_submit and not block.has_rules
        clear_now = form_id in to_clear
        focus_now = form_id in to_focus
        if clear_now or focus_now or clears != block.sent_clear:
            block.sent_clear = clears
            block.send(
                state.next_form_number() if clear_now else None,
                state.next_form_number() if focus_now else None,
            )
        state.set_form_server_clear(form_id, block.clear_on_submit and not clears)
        if not block.has_rules:
            state.note_form_rules(form_id, False)
    if keep_pending:
        state.keep_forms_to_clear(to_clear.difference(context.form_blocks))
    else:
        # Only forms in the scope of this run can have disappeared.
        state.forget_forms_but(context.form_blocks, context.fragment_ids_this_run)


def is_empty(value: Any) -> bool:
    """Whether a widget has no value, as the specification's table says: no
    value at all, blank text, nothing chosen, or a box left unticked. A date
    range with only its start chosen counts as empty too."""
    if value is None or value is False:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, set, frozenset)):
        return len(value) < 2 if isinstance(value, tuple) else not value
    return False


def widget_message(validator: Callable[..., Any], value: Any, label: str) -> str | None:
    """What a widget's validator says about `value`."""
    message = validator(value)
    if message is None or isinstance(message, str):
        return message or None
    raise StreamlitAPIException(
        f'The validator of "{label}" must return a message string or None, '
        f"not {type(message).__name__}.",
        error_id="validator-invalid-return",
    )


def form_messages(
    validator: Callable[..., Any], form_id: str, keys: Mapping[str, str]
) -> tuple[str | None, dict[str, str]]:
    """What a form's validator says: a message for the form as a whole, and
    one for each widget it names by key."""
    result = validator()
    if result is None or result == "":
        return None, {}
    if isinstance(result, str):
        return result, {}
    if isinstance(result, Mapping):
        errors = {}
        for key, message in result.items():
            widget_id = keys.get(str(key))
            if widget_id is None:
                raise StreamlitAPIException(
                    f'The validator of form "{form_id}" returned an error for '
                    f'"{key}", which is not the key of a widget in this form.',
                    error_id="form-validator-unknown-key",
                )
            errors[widget_id] = str(message)
        return None, errors
    raise StreamlitAPIException(
        f'The validator of form "{form_id}" must return a message string, a '
        f"mapping of widget keys to messages, or None, not "
        f"{type(result).__name__}.",
        error_id="validator-invalid-return",
    )


# What Markdown reads as markup anywhere in a line, and at its start.
_MARKUP = re.compile(r"([\\`*_\[\]<>#~|$:&])")
_LINE_START = re.compile(r"^([ \t]*)([-+=]|\d+(?=[.)]))", re.MULTILINE)


def as_text(message: str) -> str:
    """The message as Markdown that shows it as it is written: an error is
    plain text (FR-13), so it may repeat what the user typed."""
    text = _MARKUP.sub(r"\\\1", message)
    # A line that would start a list or a heading underline.
    return _LINE_START.sub(
        lambda match: (
            match[1] + (match[2] + "\\" if match[2][0].isdigit() else "\\" + match[2])
        ),
        text,
    ).replace("\n", "  \n")


def from_text(text: str) -> str:
    """The message `as_text` made `text` of."""
    return re.sub(r"\\(.)", r"\1", text.replace("  \n", "\n"), flags=re.DOTALL)


def translated(text: str) -> str:
    """One of the built-in texts of the form rules, in the session's language
    when `blitnoi.i18n.translateBuiltins` asks for it."""
    from blitnoi import _i18n  # noqa: PLC0415 (import cycle)

    return _i18n.builtin(text) or text


def summary(count: int) -> str:
    """What the alert before the first submit button says."""
    template = SUMMARY_ONE if count == 1 else SUMMARY_MANY
    return translated(template).replace("{n}", str(count))


def summary_slot(
    dg: DeltaGenerator, cursor: Any, context: RunContext
) -> DeltaGenerator | None:
    """Keeps a place for the summary of a refused submission before a block
    that `dg` opens right in its form, where `cursor` would put it: the form's
    first submit button may be in that block, a column say, and the summary
    then goes there rather than into the column. None when the form shows no
    summary in this run, or already has, or the block is not the form's own
    (docs/specs/speci_issue_7165.md, FR-14)."""
    # Every block comes through here: a run without forms stops at once.
    if not context.form_blocks:
        return None
    from blitnoi import _caching  # noqa: PLC0415 (import cycle)

    form_id = dg._form_id_in(context)
    if not form_id or form_id in context.form_summaries_shown:
        return None
    block = context.form_blocks.get(form_id)
    if block is None or cursor.delta_path[:-1] != block.delta_path:
        return None
    if context.session_state.form_summary(form_id) is None or _caching.recording():
        return None
    # An empty element, which the summary replaces or which shows nothing.
    return dg._enqueue(_blitnoi.empty())


def summary_place(
    dg: DeltaGenerator, context: RunContext, form_id: str
) -> DeltaGenerator:
    """Where the summary goes, the first submit button of the form being
    written by `dg`: the place kept before the form's block that holds the
    button, if any, else right before the button."""
    place = dg._place(context, is_element=True)
    block = context.form_blocks.get(form_id)
    if place is None or block is None:
        return dg
    container = place[1].delta_path[:-1]
    depth = len(block.delta_path)
    if len(container) <= depth or container[:depth] != block.delta_path:
        return dg
    return cast(
        "DeltaGenerator",
        context.form_summary_slots.get(tuple(container[: depth + 1]), dg),
    )


def error_after(dg: DeltaGenerator, widget_id: str) -> None:
    """Shows the message a widget has from the last submission, right after
    it, as `st.error` shows one."""
    from blitnoi._state import session_state  # noqa: PLC0415 (import cycle)

    message = session_state().validation_error(widget_id)
    if message is not None:
        error(dg, message, widget_id)


def error(dg: DeltaGenerator, message: str, describes: str = "") -> None:
    """An error alert that shows `message` as it is written, and names the
    widget whose error it is, "" for the form's summary: the patched
    frontend gives the alert an ID the widget points to (option B)."""
    from blitnoi._display import _ERROR  # noqa: PLC0415 (import cycle)

    delta = _blitnoi.alert(
        as_text(message), format=_ERROR, icon="", title="", width="stretch"
    )
    _blitnoi.set_form_rules(delta, describes=describes)
    dg._enqueue(delta)


def marked(
    delta: Any, widget_id: str, required: str | None, focus: bool = False
) -> Any:
    """The widget's element, with Blitnoï's fields of its rules for the
    patched frontend (option B): the error it shows since its form's last
    submission, and the message of its `required`; and with the field of
    its `focus` (docs/specs/speci_issue_3899.md). A widget without any is
    sent as on Streamlit."""
    from blitnoi import _focus  # noqa: PLC0415 (import cycle)
    from blitnoi._state import current  # noqa: PLC0415 (import cycle)

    context = current()
    message = (
        None if context is None else context.session_state.validation_error(widget_id)
    )
    if message is not None or required is not None:
        _blitnoi.set_form_rules(delta, validation_error=message, required=required)
    return _focus.mark(delta, focus)
