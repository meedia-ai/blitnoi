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
# Parts adapted from Streamlit 1.69's
# `streamlit.elements.widgets.time_widgets` for Blitnoï.
"""Date and time widgets, with the signatures and rules of Streamlit 1.69:
`st.time_input` and `st.date_input`.

As in Streamlit, times travel as "HH:MM", or "HH:MM:SS" for a step that is
not whole minutes, and dates as "YYYY-MM-DD".
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from blitnoi import _agent_spec, _blitnoi, _docs, _form_rules
from blitnoi._commands import _check_width, _help_text
from blitnoi._dataframe_util import data_format, to_list
from blitnoi._state import current as current_run
from blitnoi._state import element_id, session_state, user_key
from blitnoi._widgets import (
    _NO_VALUE,
    _callback,
    _cleared,
    _label_visibility,
    _query_param_key,
    _register,
    _streamlit_required,
)
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitIncompatibleParametersError,
    StreamlitInvalidMinMaxError,
    StreamlitInvalidParameterTypeError,
    StreamlitValueAboveMaxError,
    StreamlitValueBelowMinError,
    StreamlitValueError,
    StreamlitValueOutOfRangeError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from blitnoi._delta_generator import DeltaGenerator

_TIME_FORMATS = ("12h", "24h", "localized")
_MAX_STEP = timedelta(hours=23).seconds
_DATE_FORMATS = [
    "YYYY/MM/DD",
    "DD/MM/YYYY",
    "MM/DD/YYYY",
    "YYYY.MM.DD",
    "DD.MM.YYYY",
    "MM.DD.YYYY",
    "YYYY-MM-DD",
    "DD-MM-YYYY",
    "MM-DD-YYYY",
]
_DATE_FORMAT = re.compile("^(" + "|".join(re.escape(f) for f in _DATE_FORMATS) + ")$")


@_docs.extends(_docs.callback("on_change"))
def time_input(
    self: DeltaGenerator,
    label: str,
    value: Any = "now",
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    disabled: bool = False,
    required: bool = False,
    label_visibility: str = "visible",
    step: int | timedelta = timedelta(minutes=15),
    format: str = "24h",
    width: int | str = "stretch",
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> time | None:
    key = user_key(key)
    required = _streamlit_required("time_input", required)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    visibility = _label_visibility(label_visibility)
    parsed = None if value is None else _to_time(value)
    if isinstance(step, timedelta):
        step_seconds = int(step.total_seconds())
    else:
        step_seconds = step if isinstance(step, int) else 0
    if parsed is not None and step_seconds > 0 and step_seconds % 60 == 0:
        parsed = parsed.replace(second=0, microsecond=0)

    widget_id = element_id(
        "time_input",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"step"}),
        label=label,
        value=parsed if isinstance(value, (datetime, time)) else value,
        help=help,
        step=step,
        width=width,
        required=required,
    )
    if _cleared(key):
        parsed = None
    if isinstance(step, bool) or not isinstance(step, (int, timedelta)):
        raise StreamlitInvalidParameterTypeError(
            "step", type(step).__name__, ["int", "timedelta"]
        )
    if isinstance(step, timedelta):
        step = int(step.total_seconds())
    if not 1 <= step <= _MAX_STEP:
        raise StreamlitValueOutOfRangeError(
            "step", f"{step} seconds", "1 second", "23 hours"
        )
    whole_minutes = step % 60 == 0
    wire_format = "%H:%M" if whole_minutes else "%H:%M:%S"
    if format not in _TIME_FORMATS:
        raise StreamlitValueError("format", ["'12h'", "'24h'", "'localized'"])
    default = parsed

    def deserialize(ui: str | None) -> time | None:
        if ui is None:
            return default
        for pattern in ("%H:%M:%S", "%H:%M"):
            try:
                moment = datetime.strptime(ui, pattern).time()
            except ValueError:
                continue
            return moment.replace(second=0, microsecond=0) if whole_minutes else moment
        return default

    def serialize(v: datetime | time | None) -> str | None:
        if v is None:
            return None
        if isinstance(v, datetime):
            v = v.time()
        return v.strftime(wire_format)

    # Streamlit's `required` is checked in the browser; a validator, on the
    # server.
    _, rule = _form_rules.rules_of(self, validator=validator)
    moment, changed = _register(
        widget_id,
        key,
        deserialize,
        "string_value",
        callback,
        args,
        kwargs,
        disabled,
        serialize,
        bind=bind,
        persist_state=persist_state,
        clearable=default is None,
        form_id=self._current_form_id(),
        validator=rule,
        label=str(label),
    )
    _check_width(width, allow_content=False)
    self._enqueue(
        _form_rules.marked(
            _blitnoi.time_input(
                widget_id,
                str(label),
                form_id=self._current_form_id(),
                default=None if default is None else default.strftime(wire_format),
                help=_help_text(help),
                disabled=disabled,
                label_visibility=visibility,
                step=step,
                format=format,
                width=width,
                set_value=changed,
                value=serialize(moment) if changed else None,
                query_param_key=_query_param_key(bind, key),
                required=required,
                ignore_rerun=ignore_rerun,
            ),
            widget_id,
            None,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "time_input",
                key=widget_id,
                action="value",
                # No initial time, and not required: a later value can be cleared.
                clearable=default is None and not required,
                # JSON Schema "time" requires an offset, which a naive time has not.
                value_schema=_agent_spec.STRING,
                label=label,
                step=step,
                format=format,
                help=_help_text(help) or None,
                disabled=disabled,
                required=required,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return cast("time | None", moment)


@_docs.extends(_docs.callback("on_change"))
def date_input(
    self: DeltaGenerator,
    label: str,
    value: Any = "today",
    min_value: Any = None,
    max_value: Any = None,
    key: str | int | None = None,
    help: str | None = None,
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    format: str = "YYYY/MM/DD",
    enabled_dates: Any = None,
    disabled_dates: Any = None,
    disabled: bool = False,
    required: bool = False,
    label_visibility: str = "visible",
    width: int | str = "stretch",
    bind: str | None = None,
    persist_state: str | None = None,
    quick_select_options: Any = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> Any:
    key = user_key(key)
    required = _streamlit_required("date_input", required)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    visibility = _label_visibility(label_visibility)

    # The ID depends on the dates as given, but not on today's date.
    identity_value: Any
    if _is_today(value):
        identity_value = None
    elif isinstance(value, Sequence):
        identity_value = [_date_for_id(v) for v in value]
    else:
        identity_value = _date_for_id(value)
    availability = _date_availability(enabled_dates, disabled_dates)
    filter_id = None if availability is None else availability.for_id()
    widget_id = element_id(
        "date_input",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"format"}),
        label=label,
        value=identity_value,
        min_value=_date_for_id(min_value),
        max_value=_date_for_id(max_value),
        help=help,
        format=format,
        width=width,
        required=required,
        enabled_dates=None if enabled_dates is None else filter_id,
        disabled_dates=None if disabled_dates is None else filter_id,
        quick_select_options=_quick_select_for_id(quick_select_options),
    )
    _check_date_format(format)
    # The presets are checked against the mode `value` gives.
    range_given = _is_date_sequence(value)
    quick_select_mode, presets = _quick_select(
        quick_select_options, is_range=range_given
    )
    is_today = _is_today(value)
    values = _date_values(value, min_value, max_value)
    explicit_bounds = min_value is not None or max_value is not None
    if is_today:
        # With a key, the session state can tell whether it is a range.
        shown = session_state().filtered_value(key, _NO_VALUE)
        if shown is not _NO_VALUE:
            values, is_today = _today_with_state(
                values, shown, min_value, max_value, availability
            )
    if availability is not None:
        values = _with_availability(values, availability, is_today=is_today)
        availability = availability.within(values.low, values.high)
    dates, is_range, low, high = values
    if quick_select_mode == _QUICK_SELECT_CUSTOM and is_range != range_given:
        # The session state changed the mode, which the presets do not fit.
        quick_select_mode, presets = _QUICK_SELECT_HIDDEN, []

    def deserialize(ui: list[str] | None) -> Any:
        chosen: Sequence[date] | None = dates
        if ui is not None:
            try:
                parsed = tuple(_parse_date(text) for text in ui)
            except ValueError:
                parsed = None
            # Out-of-range dates, those that cannot be chosen, and a range
            # whose start is after its end give the default, which removes a
            # bad query parameter.
            if parsed is not None and not (
                any(d < low or d > high for d in parsed)
                or (
                    availability is not None
                    and not all(availability.is_available(d) for d in parsed)
                )
                or (is_range and len(parsed) > 1 and parsed[0] > parsed[1])
            ):
                chosen = parsed
        if not chosen:
            return () if is_range else None
        return tuple(chosen) if is_range else chosen[0]

    def serialize(v: Any) -> list[str]:
        if v is None:
            return []
        return [_date_string(d) for d in (list(v) if isinstance(v, Sequence) else [v])]

    # What the browser sent, if anything, which may be a date it can no longer
    # choose.
    incoming = (
        session_state().incoming_value(widget_id, "string_array_value")
        if current_run() is not None
        else None
    )
    # Streamlit's `required` is checked in the browser; a validator, on the
    # server.
    _, rule = _form_rules.rules_of(self, validator=validator)
    current, changed = _register(
        widget_id,
        key,
        deserialize,
        "string_array_value",
        callback,
        args,
        kwargs,
        disabled,
        serialize,
        bind=bind,
        persist_state=persist_state,
        clearable=dates is None,
        form_id=self._current_form_id(),
        validator=rule,
        label=str(label),
    )
    current, reset = _checked_value(current, values, explicit_bounds, availability)
    if reset and key is not None:
        session_state().reset_state_value(key, current)
        if bind == "query-params":
            session_state().query_params.remove_param(key)
    shown_value = serialize(current) if changed or reset or incoming is not None else []
    changed = changed or reset or (incoming is not None and incoming != shown_value)
    _check_width(width, allow_content=False)
    self._enqueue(
        _form_rules.marked(
            _blitnoi.date_input(
                widget_id,
                str(label),
                form_id=self._current_form_id(),
                default=[_date_string(d) for d in dates or []],
                min=_date_string(low),
                max=_date_string(high),
                is_range=is_range,
                help=_help_text(help),
                disabled=disabled,
                label_visibility=visibility,
                format=format,
                width=width,
                set_value=changed,
                value=shown_value if changed else [],
                query_param_key=_query_param_key(bind, key),
                required=required,
                ignore_rerun=ignore_rerun,
                availability_mode=(
                    _AVAILABILITY_NONE if availability is None else availability.mode
                ),
                filter_dates=(
                    [] if availability is None else availability.date_strings()
                ),
                filter_weekdays=(
                    [] if availability is None else sorted(availability.weekdays)
                ),
                quick_select_mode=quick_select_mode,
                quick_select_options=presets,
            ),
            widget_id,
            None,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "date_input",
                key=widget_id,
                action="value",
                # No initial date, and not required: a later value can be cleared.
                clearable=dates is None and not required,
                value_schema=_agent_spec.range_of(_agent_spec.DATE, partial=True)
                if is_range
                else _agent_spec.DATE,
                label=label,
                min_value=_date_string(low) or None,
                max_value=_date_string(high) or None,
                format=format or None,
                help=_help_text(help) or None,
                disabled=disabled,
                required=required,
                enabled_dates=(
                    None
                    if availability is None or enabled_dates is None
                    else availability.agent_report()
                ),
                disabled_dates=(
                    None
                    if availability is None or disabled_dates is None
                    else availability.agent_report()
                ),
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return current


def _to_time(value: Any) -> time:
    if isinstance(value, str) and value == "now":
        return datetime.now().time().replace(microsecond=0)
    if isinstance(value, str):
        try:
            return time.fromisoformat(value).replace(microsecond=0)
        except ValueError:
            try:
                return datetime.fromisoformat(value).time().replace(microsecond=0)
            except ValueError:
                pass
    if isinstance(value, datetime):
        return value.time().replace(microsecond=0, tzinfo=None)
    if isinstance(value, time):
        return value
    raise StreamlitInvalidParameterTypeError(
        "value", type(value).__name__, ["datetime", "time", "ISO string"]
    )


def _is_today(value: Any) -> bool:
    return isinstance(value, str) and value == "today"


def _to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if _is_today(value):
        return datetime.now().date()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            try:
                return datetime.fromisoformat(value).date()
            except ValueError:
                pass
    raise StreamlitInvalidParameterTypeError(
        "value", type(value).__name__, ["date", "datetime", "ISO string", '"today"']
    )


def _date_for_id(value: Any) -> str | None:
    """A date as the widget ID takes it, which today's date must not change."""
    if _is_today(value):
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        return _date_string(value.date())
    if isinstance(value, date):
        return _date_string(value)
    return None


def _date_string(value: date) -> str:
    return f"{value.year:04d}-{value.month:02d}-{value.day:02d}"


def _parse_date(text: str) -> date:
    for pattern in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    raise ValueError(f"Unable to parse date: {text}")


def _check_date_format(date_format: Any) -> None:
    if not isinstance(date_format, str):
        raise StreamlitInvalidParameterTypeError(
            "format", type(date_format).__name__, ["str"]
        )
    if not _DATE_FORMAT.match(date_format):
        raise StreamlitValueError(
            "format",
            [repr(f) for f in _DATE_FORMATS],
            detail=f"Provided value: {date_format!r}.",
        )


class _DateValues(NamedTuple):
    """The dates of a date_input, whether it takes a range, and its bounds."""

    dates: list[date] | None
    is_range: bool
    low: date
    high: date


def _to_dates(value: Any) -> tuple[list[date] | None, bool]:
    if value is None:
        return None, False
    is_range = _is_date_sequence(value)
    values = value if is_range else [value]
    if len(values) not in (0, 1, 2):
        raise StreamlitInvalidParameterTypeError(
            "value",
            type(value).__name__,
            ["date", "datetime", "sequence of 0 to 2 date or datetime values"],
        )
    return [_to_date(v) for v in values], is_range


def _date_values(value: Any, min_value: Any, max_value: Any) -> _DateValues:
    """What a date_input takes, whose bounds default to ten years around its
    dates."""
    dates, is_range = _to_dates(value)
    low = _bound(min_value, dates, "min_value", -10)
    high = _bound(max_value, dates, "max_value", 10)
    if _is_today(value) and dates:
        today = dates[0]
        if today < low:
            dates = [low]
        if today > high:
            dates = [high]
    if low > high:
        raise StreamlitInvalidMinMaxError(low, high)
    if dates:
        if dates[0] < low:
            raise StreamlitValueBelowMinError(dates[0], low)
        if dates[-1] > high:
            raise StreamlitValueAboveMaxError(dates[-1], high)
    return _DateValues(dates, is_range, low, high)


def _bound(bound: Any, dates: list[date] | None, name: str, years: int) -> date:
    if isinstance(bound, (datetime, date, str)):
        return _to_date(bound)
    if bound is None:
        anchor = (dates[0] if years < 0 else dates[-1]) if dates else date.today()
        return _adjust_years(anchor, years)
    raise StreamlitInvalidParameterTypeError(
        name, type(bound).__name__, ["date", "datetime", "ISO string", "None"]
    )


def _adjust_years(day: date, years: int) -> date:
    target = day.year + years
    if target > date.max.year:
        return date.max
    if target < date.min.year:
        return date.min
    try:
        return day.replace(year=target)
    except ValueError as error:
        if day.month == 2 and day.day == 29:
            return day.replace(year=target, month=2, day=28)
        raise StreamlitAPIException(
            f"Date {day} does not exist in the target year {target}. This should "
            "never happen. Please report this bug."
        ) from error


def _checked_value(
    current: Any,
    values: _DateValues,
    explicit_bounds: bool,
    availability: _DateAvailability | None,
) -> tuple[Any, bool]:
    """Resets a value outside the bounds given, or that cannot be chosen, as
    the session state can set one; returns the value and whether it was
    reset."""
    if current is None or not (explicit_bounds or availability is not None):
        return current, False
    dates, is_range, low, high = values
    days: list[date] | None = None
    if not is_range:
        if isinstance(current, date):
            days = [_day(current)]
    elif (
        isinstance(current, Sequence)
        and not isinstance(current, (str, bytes))
        # An endpoint that is no date, such as an ISO string, is not compared.
        and all(isinstance(d, date) for d in current)
    ):
        days = [_day(d) for d in current]
    if (
        days is not None
        # An empty range is reset under the bounds given, not under a filter.
        and (not explicit_bounds or (days and days[0] >= low and days[-1] <= high))
        and (availability is None or all(availability.is_available(d) for d in days))
    ):
        return current, False
    if not dates:
        return (() if is_range else None), True
    return (tuple(dates) if is_range else dates[0]), True


def _day(value: date) -> date:
    return value.date() if isinstance(value, datetime) else value


# Dates the calendar offers (`enabled_dates`, `disabled_dates`) and the row of
# presets below it (`quick_select_options`), of Streamlit 1.69. The modes are
# the numbers of the protocol's `AvailabilityMode` and `QuickSelectMode`.
_AVAILABILITY_NONE, _AVAILABILITY_ALLOW, _AVAILABILITY_BLOCK = 0, 1, 2
_QUICK_SELECT_DEFAULT, _QUICK_SELECT_HIDDEN, _QUICK_SELECT_CUSTOM = 0, 1, 2

_WEEKDAYS = {
    "monday": 1,
    "tuesday": 2,
    "wednesday": 3,
    "thursday": 4,
    "friday": 5,
    "saturday": 6,
    "sunday": 7,
}
_WEEKDAY_NAMES = {number: name for name, number in _WEEKDAYS.items()}
_DATE_FILTER_FORMS = [
    "date",
    "datetime",
    "ISO string",
    '"today"',
    'weekday name ("monday" through "sunday")',
    "list-like of these",
]
# What `_dataframe_util.data_format` says of tables and matrices, which are
# not one list of dates.
_TABLE_FORMATS = frozenset(
    {
        "PANDAS_DATAFRAME",
        "POLARS_DATAFRAME",
        "POLARS_LAZYFRAME",
        "MODIN_OBJECT",
        "PYSPARK_OBJECT",
        "SNOWPARK_OBJECT",
        "SNOWPANDAS_OBJECT",
        "DASK_OBJECT",
        "XARRAY_DATASET",
        "XARRAY_DATA_ARRAY",
        "PYARROW_TABLE",
        "NUMPY_MATRIX",
    }
)


def _is_date_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, str)


def _quick_select_token(value: Any) -> Any:
    """A preset as the widget ID takes it, which never raises: its dates are
    checked later. "today" stays as it is, so that the ID outlives midnight."""
    if _is_date_sequence(value):
        return tuple(_quick_select_token(v) for v in value)
    if isinstance(value, datetime):
        return _date_string(value.date())
    if isinstance(value, date):
        return _date_string(value)
    if isinstance(value, str):
        return value
    return type(value).__name__


def _quick_select_for_id(options: Any) -> str | None:
    if options is None:
        return None
    if options is False:
        return "hidden"
    if not isinstance(options, Mapping):
        return type(options).__name__
    if not options:
        return "hidden"
    return repr(
        tuple(
            (str(label), _quick_select_token(preset))
            for label, preset in options.items()
        )
    )


def _quick_select_date(value: Any, label: str) -> str:
    try:
        return _date_string(_to_date(value))
    except StreamlitInvalidParameterTypeError as error:
        raise StreamlitInvalidParameterTypeError(
            "quick_select_options",
            type(value).__name__,
            ["date", "datetime", "ISO string", '"today"'],
            detail=f"Could not parse {value!r} as a date in preset {label!r}.",
        ) from error


def _quick_select(
    options: Any, *, is_range: bool
) -> tuple[int, list[tuple[str, list[str]]]]:
    """The mode of the presets, and each one's label and dates. The browser
    disables those the bounds or the availability rule out."""
    if options is None:
        return _QUICK_SELECT_DEFAULT, []
    if options is False:
        return _QUICK_SELECT_HIDDEN, []
    if not isinstance(options, Mapping):
        raise StreamlitInvalidParameterTypeError(
            "quick_select_options",
            type(options).__name__,
            ["None", "False", "Mapping of label to date or (start, end) dates"],
        )
    if not options:
        return _QUICK_SELECT_HIDDEN, []
    presets: list[tuple[str, list[str]]] = []
    for label, preset in options.items():
        if not isinstance(label, str) or not label.strip():
            raise StreamlitValueError(
                "quick_select_options",
                ["non-empty string labels"],
                detail=f"Got the label {label!r}.",
            )
        if is_range:
            if not _is_date_sequence(preset) or len(preset) != 2:
                raise StreamlitValueError(
                    "quick_select_options",
                    ["a (start, end) pair of dates for each range preset"],
                    detail=f"Preset {label!r} has {preset!r}, but this date range "
                    "input needs a list or tuple of exactly two dates per preset.",
                )
            dates = [_quick_select_date(v, label) for v in preset]
        else:
            if _is_date_sequence(preset):
                raise StreamlitValueError(
                    "quick_select_options",
                    ["a single date for each preset"],
                    detail=f"Preset {label!r} has {preset!r}, but this single date "
                    "input needs one date per preset.",
                )
            dates = [_quick_select_date(preset, label)]
        presets.append((label, dates))
    return _QUICK_SELECT_CUSTOM, presets


def _numpy_date(value: Any) -> date | None:
    """The date of a NumPy datetime64, None for anything else, NaT, and the
    years Python's dates do not have."""
    if type(value).__name__ != "datetime64":
        return None
    try:
        import pandas as pd

        return _calendar_date(pd.Timestamp(value).date())
    except Exception:  # noqa: BLE001
        # Without pandas, or past the years of its timestamps.
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None


def _calendar_date(value: Any) -> date | None:
    """`value` as a plain `date`, also from its subclasses; None for pandas'
    NaT, which claims to be a datetime, and for what is not a date."""
    if isinstance(value, datetime):
        value = value.date()
    # The date of NaT is NaT.
    if isinstance(value, datetime) or not isinstance(value, date):
        return None
    try:
        return date(value.year, value.month, value.day)
    except (TypeError, ValueError, OverflowError):
        return None


def _filter_entry(entry: Any, param: str) -> tuple[date | None, int | None, bool]:
    """One entry of a date filter: its date or its weekday, and whether it is
    "today"."""
    exact: date | None
    if isinstance(entry, str):
        text = entry.strip()
        weekday = _WEEKDAYS.get(text.casefold())
        if weekday is not None:
            return None, weekday, False
        if text.casefold() == "today":
            return _to_date("today"), None, True
        try:
            exact = _to_date(text)
        except StreamlitInvalidParameterTypeError:
            exact = None
    elif isinstance(entry, date):
        exact = _calendar_date(entry)
    else:
        exact = _numpy_date(entry)
    if exact is None:
        raise StreamlitInvalidParameterTypeError(
            param,
            type(entry).__name__,
            _DATE_FILTER_FORMS,
            detail=f"Could not parse {entry!r} as a date or weekday name.",
        )
    return exact, None, False


@dataclass(frozen=True, slots=True)
class _DateAvailability:
    """The dates `enabled_dates` or `disabled_dates` let choose."""

    mode: int
    dates: frozenset[date]
    weekdays: frozenset[int]
    # The dates as the widget ID takes them, "today" as it is.
    id_dates: tuple[str, ...]
    param: str

    def is_available(self, value: date) -> bool:
        listed = value in self.dates or value.isoweekday() in self.weekdays
        if self.mode == _AVAILABILITY_ALLOW:
            return listed
        return not listed or self.mode != _AVAILABILITY_BLOCK

    def within(self, low: date, high: date) -> _DateAvailability:
        """Without the listed dates out of the bounds, as the browser gets it."""
        return replace(self, dates=frozenset(d for d in self.dates if low <= d <= high))

    def for_id(self) -> dict[str, Any]:
        return {"dates": self.id_dates, "weekdays": tuple(sorted(self.weekdays))}

    def date_strings(self) -> list[str]:
        return [_date_string(d) for d in sorted(self.dates)]

    def agent_report(self) -> list[str]:
        """The weekday names, then the dates, for the agent API."""
        names = [_WEEKDAY_NAMES[number] for number in sorted(self.weekdays)]
        return names + self.date_strings()


def _date_filter(raw: Any, param: str, mode: int) -> _DateAvailability:
    if inspect.isgenerator(raw):
        raise StreamlitInvalidParameterTypeError(
            param,
            type(raw).__name__,
            _DATE_FILTER_FORMS,
            detail="Generators are not accepted. Pass a list, tuple, set, Series, "
            "Index, or NumPy array instead.",
        )
    entries: list[Any]
    if isinstance(raw, (str, date)):
        entries = [raw]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        entries = list(raw)
    elif data_format(raw) in _TABLE_FORMATS:
        raise StreamlitInvalidParameterTypeError(
            param,
            type(raw).__name__,
            _DATE_FILTER_FORMS,
            detail="DataFrames are not accepted. Pass a column as a Series, Index, "
            'or NumPy array instead (for example `df["date"]` or '
            '`df["date"].unique()`).',
        )
    else:
        entries = to_list(raw)
    dates: set[date] = set()
    weekdays: set[int] = set()
    id_dates: set[str] = set()
    for entry in entries:
        exact, weekday, is_today = _filter_entry(entry, param)
        if weekday is not None:
            weekdays.add(weekday)
        elif exact is not None:
            dates.add(exact)
            id_dates.add("today" if is_today else _date_string(exact))
    return _DateAvailability(
        mode, frozenset(dates), frozenset(weekdays), tuple(sorted(id_dates)), param
    )


def _date_availability(
    enabled_dates: Any, disabled_dates: Any
) -> _DateAvailability | None:
    if enabled_dates is not None and disabled_dates is not None:
        raise StreamlitIncompatibleParametersError("enabled_dates", "disabled_dates")
    if enabled_dates is not None:
        return _date_filter(enabled_dates, "enabled_dates", _AVAILABILITY_ALLOW)
    if disabled_dates is not None:
        return _date_filter(disabled_dates, "disabled_dates", _AVAILABILITY_BLOCK)
    return None


def _nearest_available(
    today: date, low: date, high: date, availability: _DateAvailability
) -> date | None:
    """`today` if it can be chosen, else the next date that can, else the
    last one before, else None."""
    if low <= today <= high and availability.is_available(today):
        return today
    # Read from the list rather than day by day through the bounds.
    if availability.mode == _AVAILABILITY_ALLOW and not availability.weekdays:
        listed = availability.within(low, high).dates
        later = [d for d in listed if d > today]
        return min(later) if later else max(listed, default=None)
    if availability.mode == _AVAILABILITY_BLOCK and len(availability.weekdays) == 7:
        return None
    for step in (timedelta(days=1), timedelta(days=-1)):
        candidate = today
        # The bounds hold the search within the dates Python has.
        while low <= candidate <= high and (
            candidate < high if step.days > 0 else candidate > low
        ):
            candidate += step
            if availability.is_available(candidate):
                return candidate
    return None


def _with_availability(
    values: _DateValues, availability: _DateAvailability, *, is_today: bool
) -> _DateValues:
    """The default moved to a date that can be chosen when it is "today";
    another default must be one."""
    if is_today:
        today = values.dates[0] if values.dates else _to_date("today")
        nearest = _nearest_available(today, values.low, values.high, availability)
        if nearest is not None:
            return values._replace(dates=[nearest])
        return values._replace(dates=[] if values.is_range else None)
    for day in values.dates or ():
        if values.low <= day <= values.high and availability.is_available(day):
            continue
        if values.is_range:
            raise StreamlitAPIException(
                f"The range `value` endpoint {day} is not selectable because of "
                f"`{availability.param}`. "
                "Pass a range whose start and end are both selectable.",
                error_id="date-input-value-unavailable",
            )
        raise StreamlitAPIException(
            f"The `value` {day} is not selectable because of `{availability.param}`. "
            'Pass a selectable date, or pass `value="today"` to snap to a '
            "selectable date instead of raising.",
            error_id="date-input-value-unavailable",
        )
    return values


def _today_with_state(
    values: _DateValues,
    shown: Any,
    min_value: Any,
    max_value: Any,
    availability: _DateAvailability | None,
) -> tuple[_DateValues, bool]:
    """The values of a date_input whose default is "today" and whose key holds
    `shown`, which tells whether it is a range; and whether the default is
    still "today", to move to a date that can be chosen.

    Without a filter, the value of the session state is the default. With one,
    or once the bounds leave that value out, "today" stays the default that a
    value which cannot be chosen gives way to."""
    in_range_mode = values._replace(
        is_range=values.is_range or _is_date_sequence(shown)
    )
    if availability is not None and (min_value is not None or max_value is not None):
        _to_dates(shown)
        return in_range_mode, True
    try:
        stored = _date_values(shown, min_value, max_value)
    except (StreamlitValueBelowMinError, StreamlitValueAboveMaxError):
        return in_range_mode, availability is not None
    if availability is None or (
        # An empty `disabled_dates` rules nothing out.
        availability.mode == _AVAILABILITY_BLOCK
        and not availability.dates
        and not availability.weekdays
    ):
        return stored, False
    # The bounds are ten years around "today": those around the value join
    # them, for a date of long ago to stay among those that can be chosen.
    return (
        in_range_mode._replace(
            low=min(values.low, stored.low), high=max(values.high, stored.high)
        ),
        True,
    )


# st.datetime_input: datetimes travel as "YYYY-MM-DDTHH:MM", to the minute,
# or "YYYY-MM-DDTHH:MM:SS" when the step is not a whole number of minutes.

_DATETIME_ISO_FORMAT = "%Y-%m-%dT%H:%M"
_DATETIME_ISO_FORMAT_WITH_SECONDS = "%Y-%m-%dT%H:%M:%S"
_DATETIME_LEGACY_FORMAT = "%Y/%m/%d, %H:%M"
_MIN_BOUND_TIME = time(hour=0, minute=0)
# With seconds, which a sub-minute step selects through the end of the day;
# a step of whole minutes drops them.
_MAX_BOUND_TIME = time(hour=23, minute=59, second=59)
_DATETIME_TEXT_FORMATS = (
    "%Y/%m/%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
)


@_docs.extends(_docs.callback("on_change"))
def datetime_input(
    self: DeltaGenerator,
    label: str,
    value: Any = "now",
    min_value: Any = None,
    max_value: Any = None,
    *,
    key: str | int | None = None,
    help: str | None = None,  # noqa: A002
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    format: str = "YYYY/MM/DD",  # noqa: A002
    step: int | timedelta = timedelta(minutes=15),
    disabled: bool = False,
    required: bool = False,
    label_visibility: str = "visible",
    width: int | str = "stretch",
    bind: str | None = None,
    persist_state: str | None = None,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> datetime | None:
    from blitnoi._extra_widgets import checked_label  # noqa: PLC0415 (import cycle)

    key = user_key(key)
    required = _streamlit_required("datetime_input", required)
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    label = checked_label(label)
    visibility = _label_visibility(label_visibility)
    _check_date_format(format)
    if isinstance(step, bool) or not isinstance(step, (int, timedelta)):
        raise StreamlitInvalidParameterTypeError(
            "step", type(step).__name__, ["int", "timedelta"]
        )
    step_seconds = int(step.total_seconds()) if isinstance(step, timedelta) else step
    if not 1 <= step_seconds <= _MAX_STEP:
        raise StreamlitValueOutOfRangeError(
            "step",
            value=f"{step_seconds} seconds",
            min_value="1 second",
            max_value="23 hours",
        )
    seconds = _step_includes_seconds(step_seconds)
    default, low, high = _datetime_values(
        value, min_value, max_value, keep_seconds=seconds
    )
    min_text = _datetime_string(low, keep_seconds=seconds)
    max_text = _datetime_string(high, keep_seconds=seconds)
    if isinstance(value, (datetime, date, time)):
        identity_value = (
            None if default is None else _datetime_string(default, keep_seconds=seconds)
        )
    else:
        identity_value = value
    widget_id = element_id(
        "date_time_input",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"format", "step"}),
        label=label,
        value=identity_value,
        min_value=min_text,
        max_value=max_text,
        help=help,
        format=format,
        step=step,
        width=width,
        required=required,
    )
    explicit_bounds = min_value is not None or max_value is not None
    clearable = default is None
    # A key cleared through st.session_state leaves the widget empty.
    if _cleared(key):
        default = None

    def deserialize(ui: list[str] | None) -> datetime | None:
        if not ui:
            return default
        # Seconds first, which a sub-minute step sends.
        for pattern in (
            _DATETIME_ISO_FORMAT_WITH_SECONDS,
            _DATETIME_ISO_FORMAT,
            _DATETIME_LEGACY_FORMAT,
        ):
            try:
                chosen = _normalize_datetime(
                    datetime.strptime(ui[0], pattern), keep_seconds=seconds
                )
                break
            except ValueError:
                continue
        else:
            return default
        return default if chosen < low or chosen > high else chosen

    def serialize(v: datetime | None) -> list[str]:
        return [] if v is None else [_datetime_string(v, keep_seconds=seconds)]

    # Streamlit's `required` is checked in the browser; a validator, on the
    # server.
    _, rule = _form_rules.rules_of(self, validator=validator)
    current, changed = _register(
        widget_id,
        key,
        deserialize,
        "string_array_value",
        callback,
        args,
        kwargs,
        disabled,
        serialize,
        bind=bind,
        persist_state=persist_state,
        clearable=clearable,
        form_id=self._current_form_id(),
        validator=rule,
        label=label,
    )
    # A value outside the bounds given, as the session state can set one,
    # gives way to the default.
    reset = (
        current is not None and explicit_bounds and (current < low or current > high)
    )
    if reset:
        current = default
        if key is not None:
            session_state().reset_state_value(key, current)
            if bind == "query-params":
                session_state().query_params.remove_param(str(key))
    changed = changed or reset
    _check_width(width, allow_content=False)
    self._enqueue(
        _form_rules.marked(
            _blitnoi.date_time_input(
                widget_id,
                str(label),
                default=serialize(default),
                min=min_text,
                max=max_text,
                help="" if help is None else _help_text(help),
                form_id=self._current_form_id(),
                value=serialize(current) if changed else [],
                set_value=changed,
                disabled=disabled,
                label_visibility=visibility,
                format=format,
                step=step_seconds,
                width=width,
                query_param_key=_query_param_key(bind, key),
                required=required,
                ignore_rerun=ignore_rerun,
            ),
            widget_id,
            None,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "datetime_input",
                key=widget_id,
                action="value",
                # The browser clears when the default it receives is empty, which
                # a session state of None makes it. A required one cannot be.
                clearable=default is None and not required,
                # JSON Schema "date-time" requires an offset, which a naive
                # datetime has not.
                value_schema=_agent_spec.STRING,
                label=label,
                min_value=min_text or None,
                max_value=max_text or None,
                step=step,
                format=format or None,
                help=_help_text(help) or None,
                disabled=disabled,
                required=required,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    _form_rules.error_after(self, widget_id)
    return cast("datetime | None", current)


def _step_includes_seconds(step: int) -> bool:
    """Whether a step is not a whole number of minutes, which shows and sends
    seconds."""
    return step % 60 != 0


def _normalize_datetime(value: datetime, *, keep_seconds: bool = False) -> datetime:
    """`value` without timezone or microseconds, and without seconds unless
    `keep_seconds`."""
    if keep_seconds:
        return value.replace(tzinfo=None, microsecond=0)
    return value.replace(tzinfo=None, second=0, microsecond=0)


def _combine(day: date, moment: time, *, keep_seconds: bool = False) -> datetime:
    second = moment.second if keep_seconds else 0
    return datetime.combine(
        day, moment.replace(second=second, microsecond=0, tzinfo=None)
    )


def _datetime_string(value: datetime, *, keep_seconds: bool = False) -> str:
    value = _normalize_datetime(value, keep_seconds=keep_seconds)
    text = f"{_date_string(value)}T{value.hour:02d}:{value.minute:02d}"
    return f"{text}:{value.second:02d}" if keep_seconds else text


def _to_datetime(
    value: Any, fallback_date: date, fallback_time: time, *, keep_seconds: bool = False
) -> datetime:
    """A datetime from what datetime_input takes: a datetime, a date or a
    time completed by the fallbacks, an ISO string, or "now"; to the second
    with `keep_seconds`, else to the minute."""
    if isinstance(value, str) and value == "now":
        return _normalize_datetime(datetime.now(), keep_seconds=keep_seconds)
    if isinstance(value, datetime):
        return _normalize_datetime(value, keep_seconds=keep_seconds)
    if isinstance(value, date):
        return _combine(value, fallback_time, keep_seconds=keep_seconds)
    if isinstance(value, time):
        return _combine(fallback_date, value, keep_seconds=keep_seconds)
    if isinstance(value, str):
        text = value.strip()
        try:
            return _normalize_datetime(
                datetime.fromisoformat(text), keep_seconds=keep_seconds
            )
        except ValueError:
            pass
        for pattern in _DATETIME_TEXT_FORMATS:
            try:
                return _normalize_datetime(
                    datetime.strptime(text, pattern), keep_seconds=keep_seconds
                )
            except ValueError:
                continue
        try:
            return _combine(
                date.fromisoformat(text), fallback_time, keep_seconds=keep_seconds
            )
        except ValueError:
            pass
        try:
            return _combine(
                fallback_date, time.fromisoformat(text), keep_seconds=keep_seconds
            )
        except ValueError:
            pass
    raise StreamlitInvalidParameterTypeError(
        "value",
        type(value).__name__,
        ["datetime", "date", "time", "ISO string", '"now"'],
    )


def _datetime_values(
    value: Any, min_value: Any, max_value: Any, *, keep_seconds: bool = False
) -> tuple[datetime | None, datetime, datetime]:
    """The datetime of a datetime_input and its bounds, which default to ten
    years around it."""
    default = (
        None
        if value is None
        else _to_datetime(
            value, date.today(), _MIN_BOUND_TIME, keep_seconds=keep_seconds
        )
    )
    base = default.date() if default is not None else date.today()
    low = (
        _combine(_adjust_years(base, -10), _MIN_BOUND_TIME)
        if min_value is None
        else _to_datetime(min_value, base, _MIN_BOUND_TIME, keep_seconds=keep_seconds)
    )
    high = (
        _combine(_adjust_years(base, 10), _MAX_BOUND_TIME, keep_seconds=keep_seconds)
        if max_value is None
        else _to_datetime(max_value, base, _MAX_BOUND_TIME, keep_seconds=keep_seconds)
    )
    if low > high:
        raise StreamlitInvalidMinMaxError(low, high)
    if default is not None:
        if default < low:
            raise StreamlitValueBelowMinError(default, low)
        if default > high:
            raise StreamlitValueAboveMaxError(default, high)
    return default, low, high
