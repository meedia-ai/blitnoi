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
# `streamlit.elements.lib.column_types` for Blitnoï.
"""`st.column_config`, with the signatures of Streamlit 1.66: how
`st.dataframe` and `st.data_editor` show and edit each column.

Each function returns the column's config, as a dict the browser reads;
a button column with a key also registers a widget, which the dataframe
does.
"""

from __future__ import annotations

import datetime
import functools
import inspect
import itertools
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from blitnoi._color_util import is_css_color_like
from blitnoi._commands import _icon
from blitnoi.errors import StreamlitMissingRequiredParameterError, StreamlitValueError

__all__ = [
    "AreaChartColumn",
    "AudioColumn",
    "BarChartColumn",
    "ButtonColumn",
    "CheckboxColumn",
    "Column",
    "DateColumn",
    "DatetimeColumn",
    "ImageColumn",
    "JsonColumn",
    "LineChartColumn",
    "LinkColumn",
    "ListColumn",
    "MarkdownColumn",
    "MultiselectColumn",
    "NumberColumn",
    "ProgressColumn",
    "SelectboxColumn",
    "TextColumn",
    "TimeColumn",
    "VideoColumn",
]

_CHART_COLORS = [
    "auto",
    "auto-inverse",
    "red",
    "blue",
    "green",
    "yellow",
    "violet",
    "orange",
    "gray",
    "grey",
    "primary",
]


def _validate_chart_color(maybe_color: str) -> None:
    if maybe_color not in _CHART_COLORS and not is_css_color_like(maybe_color):
        raise StreamlitValueError(
            "color", [*_CHART_COLORS, "a valid hex color", "an rgb() or rgba() color"]
        )


def _seconds(step: Any) -> Any:
    return step.total_seconds() if isinstance(step, datetime.timedelta) else step


def _iso(value: Any) -> str | None:
    return None if value is None else value.isoformat()


@dataclass(frozen=True)
class ButtonColumnResult:
    """A button column with a key, whose clicks the dataframe registers as a
    widget."""

    config: dict[str, Any]
    on_click: Callable[..., Any] | None = None
    args: Sequence[Any] | None = None
    kwargs: dict[str, Any] | None = None
    key: str | None = None


# Cell tooltips (Blitnoï extension, docs/specs/speci_issue_7564.md): every
# column takes `tooltip_field`, keyword-only and last, the column of the data
# whose values its cells show on hover. The config holds it only when given:
# without it, the config is Streamlit's, key for key.
_TOOLTIP_FIELD_DOC = """
    tooltip_field : str or None
        The name of a column of the data whose value, in the same row, each
        cell of this column shows when the pointer rests on it, as Markdown.
        The column may be hidden with ``None`` in ``column_config``; an empty
        or missing value shows nothing. ``st.dataframe`` and
        ``st.data_editor`` only; a lazy dataframe has none.
    """


def _with_tooltip_field(function: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(function)
    def column(*args: Any, tooltip_field: Any = None, **kwargs: Any) -> Any:
        config = function(*args, **kwargs)
        if tooltip_field is not None:
            target = config.config if isinstance(config, ButtonColumnResult) else config
            target["tooltip_field"] = tooltip_field
        return config

    signature = inspect.signature(function)
    column.__signature__ = signature.replace(  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
        parameters=[
            *signature.parameters.values(),
            inspect.Parameter(
                "tooltip_field",
                inspect.Parameter.KEYWORD_ONLY,
                default=None,
                annotation="str | None",
            ),
        ]
    )
    del column.__wrapped__
    return column


# The keys of each config come in Streamlit's order, which the JSON the
# browser gets keeps.


@_with_tooltip_field
def Column(  # noqa: N802 (Streamlit's name)
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    alignment: str | None = None,
) -> dict[str, Any]:
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "alignment": alignment,
    }


@_with_tooltip_field
def NumberColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    alignment: str | None = None,
    default: float | None = None,
    format: str | None = None,  # noqa: A002
    min_value: float | None = None,
    max_value: float | None = None,
    step: float | None = None,
) -> dict[str, Any]:
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "alignment": alignment,
        "default": default,
        "type_config": {
            "type": "number",
            "min_value": min_value,
            "max_value": max_value,
            "format": format,
            "step": step,
        },
    }


@_with_tooltip_field
def TextColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    alignment: str | None = None,
    default: str | None = None,
    max_chars: int | None = None,
    validate: str | None = None,
) -> dict[str, Any]:
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "alignment": alignment,
        "default": default,
        "type_config": {"type": "text", "max_chars": max_chars, "validate": validate},
    }


@_with_tooltip_field
def LinkColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    alignment: str | None = None,
    default: str | None = None,
    max_chars: int | None = None,
    validate: str | None = None,
    display_text: str | None = None,
) -> dict[str, Any]:
    if display_text and display_text.startswith(":material/"):
        display_text = _icon(display_text)
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "alignment": alignment,
        "default": default,
        "type_config": {
            "type": "link",
            "max_chars": max_chars,
            "validate": validate,
            "display_text": display_text,
        },
    }


@_with_tooltip_field
def CheckboxColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    alignment: str | None = None,
    default: bool | None = None,
) -> dict[str, Any]:
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "alignment": alignment,
        "default": default,
        "type_config": {"type": "checkbox"},
    }


@_with_tooltip_field
def SelectboxColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    default: Any = None,
    options: Iterable[Any] | None = None,
    format_func: Callable[[Any], str] | None = None,
) -> dict[str, Any]:
    processed: Iterable[Any] | None = options
    if options and format_func is not None:
        processed = [
            {"value": option, "label": format_func(option)} for option in options
        ]
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "default": default,
        "type_config": {
            "type": "selectbox",
            "options": list(processed) if processed is not None else None,
        },
    }


def _chart_column(
    chart_type: str,
    label: str | None,
    width: str | int | None,
    help: str | None,  # noqa: A002
    pinned: bool | None,
    y_min: float | None,
    y_max: float | None,
    color: str | None,
) -> dict[str, Any]:
    if color is not None:
        _validate_chart_color(color)
    return {
        "label": label,
        "width": width,
        "help": help,
        "pinned": pinned,
        "type_config": {
            "type": chart_type,
            "y_min": y_min,
            "y_max": y_max,
            "color": color,
        },
    }


@_with_tooltip_field
def BarChartColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    pinned: bool | None = None,
    y_min: float | None = None,
    y_max: float | None = None,
    color: str | None = None,
) -> dict[str, Any]:
    return _chart_column("bar_chart", label, width, help, pinned, y_min, y_max, color)


@_with_tooltip_field
def LineChartColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    pinned: bool | None = None,
    y_min: float | None = None,
    y_max: float | None = None,
    color: str | None = None,
) -> dict[str, Any]:
    return _chart_column("line_chart", label, width, help, pinned, y_min, y_max, color)


@_with_tooltip_field
def AreaChartColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    pinned: bool | None = None,
    y_min: float | None = None,
    y_max: float | None = None,
    color: str | None = None,
) -> dict[str, Any]:
    return _chart_column("area_chart", label, width, help, pinned, y_min, y_max, color)


def _media_column(
    media_type: str,
    label: str | None,
    width: str | int | None,
    help: str | None,  # noqa: A002
    pinned: bool | None,
    alignment: str | None,
) -> dict[str, Any]:
    return {
        "label": label,
        "width": width,
        "help": help,
        "pinned": pinned,
        "alignment": alignment,
        "type_config": {"type": media_type},
    }


@_with_tooltip_field
def ImageColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    pinned: bool | None = None,
    alignment: str | None = None,
) -> dict[str, Any]:
    return _media_column("image", label, width, help, pinned, alignment)


@_with_tooltip_field
def AudioColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    pinned: bool | None = None,
    alignment: str | None = None,
) -> dict[str, Any]:
    return _media_column("audio", label, width, help, pinned, alignment)


@_with_tooltip_field
def VideoColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    pinned: bool | None = None,
    alignment: str | None = None,
) -> dict[str, Any]:
    return _media_column("video", label, width, help, pinned, alignment)


@_with_tooltip_field
def JsonColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    pinned: bool | None = None,
    alignment: str | None = None,
) -> dict[str, Any]:
    return _media_column("json", label, width, help, pinned, alignment)


@_with_tooltip_field
def ListColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    pinned: bool | None = None,
    disabled: bool | None = None,
    required: bool | None = None,
    default: Iterable[str] | None = None,
) -> dict[str, Any]:
    return {
        "label": label,
        "width": width,
        "help": help,
        "pinned": pinned,
        "disabled": disabled,
        "required": required,
        "default": None if default is None else list(default),
        "type_config": {"type": "list"},
    }


@_with_tooltip_field
def MultiselectColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    default: Iterable[str] | None = None,
    options: Iterable[str] | None = None,
    accept_new_options: bool | None = None,
    color: str | Iterable[str] | None = None,
    format_func: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    processed: list[dict[str, Any]] | None = None
    if options is not None:
        processed = []
        colors: Iterator[str] | None = None
        if color is not None:
            colors = (
                itertools.repeat(color)
                if isinstance(color, str)
                else itertools.cycle(color)
            )
        for option in options:
            option_dict: dict[str, Any] = {"value": option}
            if format_func is not None:
                option_dict["label"] = format_func(option)
            if colors is not None:
                option_dict["color"] = next(colors)
            processed.append(option_dict)
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "default": None if default is None else list(default),
        "type_config": {
            "type": "multiselect",
            "options": processed,
            "accept_new_options": accept_new_options,
        },
    }


@_with_tooltip_field
def DatetimeColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    alignment: str | None = None,
    default: datetime.datetime | None = None,
    format: str | None = None,  # noqa: A002
    min_value: datetime.datetime | None = None,
    max_value: datetime.datetime | None = None,
    step: float | datetime.timedelta | None = None,
    timezone: str | None = None,
) -> dict[str, Any]:
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "alignment": alignment,
        "default": _iso(default),
        "type_config": {
            "type": "datetime",
            "format": format,
            "min_value": _iso(min_value),
            "max_value": _iso(max_value),
            "step": _seconds(step),
            "timezone": timezone,
        },
    }


@_with_tooltip_field
def TimeColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    alignment: str | None = None,
    default: datetime.time | None = None,
    format: str | None = None,  # noqa: A002
    min_value: datetime.time | None = None,
    max_value: datetime.time | None = None,
    step: float | datetime.timedelta | None = None,
) -> dict[str, Any]:
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "alignment": alignment,
        "default": _iso(default),
        "type_config": {
            "type": "time",
            "format": format,
            "min_value": _iso(min_value),
            "max_value": _iso(max_value),
            "step": _seconds(step),
        },
    }


@_with_tooltip_field
def DateColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    alignment: str | None = None,
    default: datetime.date | None = None,
    format: str | None = None,  # noqa: A002
    min_value: datetime.date | None = None,
    max_value: datetime.date | None = None,
    step: int | None = None,
) -> dict[str, Any]:
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "alignment": alignment,
        "default": _iso(default),
        "type_config": {
            "type": "date",
            "format": format,
            "min_value": _iso(min_value),
            "max_value": _iso(max_value),
            "step": step,
        },
    }


@_with_tooltip_field
def ProgressColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    pinned: bool | None = None,
    format: str | None = None,  # noqa: A002
    min_value: float | None = None,
    max_value: float | None = None,
    step: float | None = None,
    color: str | None = None,
) -> dict[str, Any]:
    if color is not None:
        _validate_chart_color(color)
    return {
        "label": label,
        "width": width,
        "help": help,
        "pinned": pinned,
        "type_config": {
            "type": "progress",
            "format": format,
            "min_value": min_value,
            "max_value": max_value,
            "step": step,
            "color": color,
        },
    }


@_with_tooltip_field
def MarkdownColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    disabled: bool | None = None,
    required: bool | None = None,
    pinned: bool | None = None,
    alignment: str | None = None,
    default: str | None = None,
) -> dict[str, Any]:
    return {
        "label": label,
        "width": width,
        "help": help,
        "disabled": disabled,
        "required": required,
        "pinned": pinned,
        "alignment": alignment,
        "default": default,
        "type_config": {"type": "markdown"},
    }


@_with_tooltip_field
def ButtonColumn(  # noqa: N802
    label: str | None = None,
    *,
    width: str | int | None = None,
    help: str | None = None,  # noqa: A002
    pinned: bool | None = None,
    alignment: str | None = None,
    type: str = "secondary",  # noqa: A002
    on_click: Callable[..., Any] | None = None,
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    key: str | None = None,
) -> ButtonColumnResult | dict[str, Any]:
    config = {
        "label": label,
        "width": width,
        "help": help,
        "pinned": pinned,
        "alignment": alignment,
        "disabled": True,
        "type_config": {"type": "button", "button_type": type},
    }
    if key is not None:
        return ButtonColumnResult(
            config=config, on_click=on_click, args=args, kwargs=kwargs, key=key
        )
    if on_click is not None or args is not None or kwargs is not None:
        raise StreamlitMissingRequiredParameterError(
            "key",
            detail="Callbacks passed via `on_click`, `args`, or `kwargs` need a "
            "unique key to be registered.",
        )
    return config


# Streamlit's docstrings, for what Streamlit documents (blitnoi/_docs.py).
from blitnoi import _docs  # noqa: E402

for _name in __all__:
    _docs.extend(globals()[_name], _TOOLTIP_FIELD_DOC)
_docs.document(__name__)
