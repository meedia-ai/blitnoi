# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`st.pills` and `st.segmented_control`, with the signatures and rules of
Streamlit 1.69.

Both are button groups: a row of options, of which the user selects one or
several. An option's label can start with an icon, which the browser shows
apart from the rest of the label.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _blitnoi, _docs, _form_rules
from blitnoi._commands import (
    _ALPHANUMERIC,
    _button_size,
    _check_width,
    _help_text,
    _icon,
)
from blitnoi._state import current, element_id, session_state, user_key
from blitnoi._widgets import (
    _callback,
    _check_comparable,
    _coerce_enum,
    _coerce_enum_sequence,
    _default_indices,
    _label_visibility,
    _mappings,
    _options,
    _query_param_key,
    _register,
    _resolve_against_options,
    save_for_app_testing,
)
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitIncompatibleParametersError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

# ButtonGroup.ClickMode and ButtonGroup.Style numbers.
_SINGLE_SELECT, _MULTI_SELECT = 0, 1
_STYLES = {"segmented_control": 0, "pills": 1}
_MATERIAL_PREFIX = re.compile(r"^(:[^:]+:)\s*(.*)", re.DOTALL)
_EMOJI_SEPARATOR = re.compile(r"^[_ -]*")
# How protobuf's text format escapes characters, which widget IDs depend on.
_TEXT_FORMAT_ESCAPES = {
    "\n": r"\n",
    "\r": r"\r",
    "\t": r"\t",
    '"': r"\"",
    "'": r"\'",
    "\\": r"\\",
}


@_docs.extends(_docs.callback("on_change"))
def pills(
    self: DeltaGenerator,
    label: str,
    options: Any,
    *,
    selection_mode: str = "single",
    default: Any = None,
    required: bool = False,
    format_func: Callable[[Any], str] | None = None,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    disabled: bool = False,
    label_visibility: str = "visible",
    width: int | str = "content",
    wrap: bool | None = None,
    size: str | None = None,
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> Any:
    return _button_group(
        self, "pills", label, options, selection_mode, default, required,
        format_func, key, help, on_change, args, kwargs, disabled,
        label_visibility, width, wrap, size, bind, persist_state, validator, focus,
    )  # fmt: skip


@_docs.extends(_docs.callback("on_change"))
def segmented_control(
    self: DeltaGenerator,
    label: str,
    options: Any,
    *,
    selection_mode: str = "single",
    default: Any = None,
    required: bool = False,
    format_func: Callable[[Any], str] | None = None,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    disabled: bool = False,
    label_visibility: str = "visible",
    width: int | str = "content",
    wrap: bool | None = None,
    size: str | None = None,
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> Any:
    return _button_group(
        self, "segmented_control", label, options, selection_mode, default,
        required, format_func, key, help, on_change, args, kwargs, disabled,
        label_visibility, width, wrap, size, bind, persist_state, validator, focus,
    )  # fmt: skip


def _button_group(
    dg: DeltaGenerator,
    style: str,
    label: str,
    options: Any,
    selection_mode: str,
    default: Any,
    required: bool,
    format_func: Callable[[Any], str] | None,
    key: str | int | None,
    help: str | None,
    on_change: Callable[..., Any] | str | None,
    args: Sequence[Any] | None,
    kwargs: dict[str, Any] | None,
    disabled: bool,
    label_visibility: str,
    width: int | str,
    wrap: bool | None,
    size: str | None,
    bind: str | None,
    persist_state: str | None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> Any:
    visibility = _label_visibility(label_visibility)
    if required and selection_mode == "multi":
        raise StreamlitIncompatibleParametersError(
            "required=True",
            "selection_mode='multi'",
            explanation="`required` is only supported for single-select mode.",
        )
    format_func = format_func or str
    opt = _options(options)
    _check_comparable(opt)
    default_indices = _default_indices(opt, default)
    formatted, to_index = _mappings(opt, format_func)
    plain_strings = format_func is str and all(type(item) is str for item in opt)
    single = selection_mode != "multi"

    # When the browser sends an option that no longer exists, the value the
    # session state holds for the key stands, if it is still an option.
    fallback: Any = None
    if key is not None:
        try:
            state_value = session_state()[str(key)]
            if single:
                if state_value is not None and state_value in opt:
                    fallback = state_value
            elif isinstance(state_value, list):
                fallback = [
                    v
                    for v in state_value
                    if (v in to_index if plain_strings and type(v) is str else v in opt)
                ] or None
        except Exception:  # noqa: BLE001, S110
            pass

    default_index = default_indices[0] if default_indices else None

    def deserialize_one(ui: list[str] | None) -> Any:
        if not opt:
            return None
        if ui is None:
            return opt[default_index] if default_index is not None else None
        if not ui:
            return None
        index = to_index.get(ui[0])
        if index is not None:
            return opt[index]
        if fallback is not None:
            return fallback
        return opt[default_index] if default_index is not None else None

    def deserialize_many(ui: list[str] | None) -> list[Any]:
        if ui is None:
            return [opt[i] for i in default_indices]
        values = [opt[to_index[v]] for v in ui if v in to_index]
        if len(values) < len(ui) and fallback is not None:
            candidates = [o for o in fallback if o not in values]
            if len(ui) - len(values) >= len(candidates):
                return list(fallback) + [o for o in values if o not in fallback]
            return values
        if not values and ui and default_indices:
            return [opt[i] for i in default_indices]
        return values

    def serialize_one(value: Any) -> str:
        if plain_strings and type(value) is str:
            return value
        for index, option in enumerate(opt):
            if option == value:
                return formatted[index]
        try:
            return format_func(value)
        except Exception:  # noqa: BLE001
            return str(value)

    def serialize(value: Any) -> list[str]:
        if value is None:
            return []
        if single:
            return [serialize_one(value)] if opt else []
        return [serialize_one(v) for v in _options(value)]

    if selection_mode not in ("single", "multi"):
        raise StreamlitValueError("selection_mode", ["'single'", "'multi'"])
    click_mode = _SINGLE_SELECT if single else _MULTI_SELECT
    if single and len(default_indices) > 1:
        raise StreamlitAPIException(
            f"The default argument to `st.{style}` must be a single value when "
            "`selection_mode='single'`."
        )
    key = user_key(key)
    _check_width(width, allow_content=True)
    # Not part of the ID, so that a selection outlives a change of size.
    size_number = _button_size(size)
    callback, ignore_rerun = _callback(dg, on_change, modes=True)
    form_id = dg._current_form_id()
    proto_options = [_split_icon(text) for text in formatted]
    widget_id = element_id(
        style,
        user_key=key,
        dg=dg,
        key_as_main_identity=frozenset({"click_mode"}),
        options=_as_text_format(proto_options) if key is None else None,
        default=default_indices,
        click_mode=click_mode,
        style=style,
        width=width,
        label=label,
        help=help,
    )

    # What the browser sent, if anything, to tell whether its labels are stale.
    incoming = (
        session_state().incoming_value(widget_id, "string_array_value")
        if current() is not None
        else None
    )
    required_message, rule = _form_rules.rules_of(dg, False, validator)
    value, changed = _register(
        widget_id,
        key,
        deserialize_one if single else deserialize_many,
        "string_array_value",
        callback,
        args,
        kwargs,
        disabled,
        serialize,
        bind=bind,
        persist_state=persist_state,
        clearable=True,
        formatted_options=formatted if bind == "query-params" else None,
        max_array_length=1 if single else None,
        form_id=dg._current_form_id(),
        required=required_message,
        validator=rule,
        label=str(label),
    )
    save_for_app_testing(widget_id, format_func)
    if single:
        value, reset = _resolve_against_options(
            value, opt, to_index, default_index, key, format_func
        )
    else:
        value, reset = _resolve_many_against_options(value, to_index, key, format_func)
    raw_values = serialize(value) if changed or reset or incoming is not None else []
    changed = changed or reset or (incoming is not None and incoming != raw_values)
    dg._enqueue(
        _form_rules.marked(
            _blitnoi.button_group(
                widget_id,
                str(label),
                form_id=form_id,
                options=proto_options,
                default=default_indices,
                disabled=disabled,
                click_mode=click_mode,
                style=_STYLES[style],
                label_visibility=visibility,
                help=None if help is None else _help_text(help),
                required=required,
                wrap=wrap,
                width=width,
                size=size_number,
                set_value=changed,
                raw_values=raw_values if changed else [],
                query_param_key=_query_param_key(bind, key),
                ignore_rerun=ignore_rerun,
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                # st.pills and st.segmented_control share this proto.
                "pills" if style == "pills" else "segmented_control",
                key=widget_id,
                action="value",
                # A second click on the selected option clears a single
                # selection, unless the widget requires one.
                clearable=selection_mode == "single" and not required,
                value_schema=_agent_spec.STRING
                if selection_mode == "single"
                else _agent_spec.list_of(_agent_spec.STRING),
                label=label,
                # The labels the widget accepts, copied only while recording.
                options=list(formatted) if _agent_spec.is_recording() else None,
                selection_mode=selection_mode,
                help=_help_text(help) or None,
                required=bool(required),
                disabled=disabled,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(dg, widget_id)
    if single:
        return _coerce_enum(value, options, opt)
    return _coerce_enum_sequence(value, options, opt)


def _split_icon(label: str) -> tuple[str, str | None]:
    """An option's label, and the icon it starts with, which Streamlit shows
    apart when a space follows it."""
    parts = label.split(" ", 1)
    icon, rest = _leading_icon(parts[0].strip())
    if icon and not rest:
        return (parts[1] if len(parts) > 1 else ""), icon
    return label, None


def _leading_icon(text: str) -> tuple[str, str]:
    """The icon `text` starts with, if any, and the rest of it."""
    if not text:
        return "", text
    if text.startswith(":material"):
        match = _MATERIAL_PREFIX.match(text)
        if match:
            try:
                return _icon(match.group(1)), match.group(2)
            except StreamlitAPIException:
                pass
    if _ALPHANUMERIC.match(text) is not None:
        return "", text
    emoji = _blitnoi.leading_emoji(text)
    if not emoji:
        return "", text
    return emoji, _EMOJI_SEPARATOR.sub("", text[len(emoji) :], count=1)


def _as_text_format(options: list[tuple[str, str | None]]) -> str:
    """The options as Python shows the list of their protobufs, which is what
    Streamlit's widget IDs hash."""
    return "[" + ", ".join(_option_text(*option) for option in options) + "]"


def _option_text(content: str, icon: str | None) -> str:
    text = f'content: "{_escape(content)}"\n' if content else ""
    if icon is not None:
        text += f'content_icon: "{_escape(icon)}"\n'
    return text


def _escape(text: str) -> str:
    return "".join(
        _TEXT_FORMAT_ESCAPES.get(c)
        or (f"\\{ord(c):03o}" if ord(c) < 32 or ord(c) == 127 else c)
        for c in text
    )


def _resolve_many_against_options(
    values: list[Any],
    to_index: dict[str, int],
    key: str | None,
    format_func: Callable[[Any], str],
) -> tuple[list[Any], bool]:
    """Drops the values that are not among the options, for instance after
    they changed; returns the values and whether some were dropped."""
    if not values:
        return values, False
    valid = []
    for value in values:
        try:
            if format_func(value) in to_index:
                valid.append(value)
        except Exception:  # noqa: BLE001, S112
            continue
    if len(valid) == len(values):
        return values, False
    if key is not None:
        session_state().reset_state_value(key, valid)
    return valid, True
