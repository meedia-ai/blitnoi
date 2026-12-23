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
# Adapted from Streamlit 1.66's `streamlit.elements.widgets.time_widgets` and
# `streamlit.elements.widgets.slider` for Blitnoï.
"""The widget values AppTest sends, serialized as Streamlit 1.66's widgets
serialize them."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import Enum
from typing import Any, Final, Generic, Literal, TypeAlias, TypeVar, cast

from blitnoi.errors import StreamlitInvalidParameterTypeError
from blitnoi.proto.Slider_pb2 import Slider as SliderProto

T = TypeVar("T")


class HeadingProtoTag(Enum):
    TITLE_TAG = "h1"
    HEADER_TAG = "h2"
    SUBHEADER_TAG = "h3"


SliderStep: TypeAlias = int | float | timedelta
# Streamlit's alias, which names the "today" the widget takes.
NullableScalarDateValue: TypeAlias = date | datetime | str | Literal["today"] | None  # noqa: PYI051
DateValue: TypeAlias = NullableScalarDateValue | Sequence[NullableScalarDateValue]
DateWidgetRangeReturn: TypeAlias = tuple[()] | tuple[date] | tuple[date, date]
DateWidgetReturn: TypeAlias = date | DateWidgetRangeReturn | None

SECONDS_TO_MICROS: Final = 1000 * 1000
DAYS_TO_MICROS: Final = 24 * 60 * 60 * SECONDS_TO_MICROS
UTC_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


# Dates and times.


def _date_to_proto_string(value: date) -> str:
    """A date in ISO 8601, with the four-digit year the frontend requires."""
    return f"{value.year:04d}-{value.month:02d}-{value.day:02d}"


def _step_includes_seconds(step: int) -> bool:
    """Whether a step is not a whole number of minutes (seconds on the wire)."""
    return step % 60 != 0


def _datetime_to_iso_string(value: datetime, *, include_seconds: bool = False) -> str:
    base = f"{_date_to_proto_string(value)}T{value.hour:02d}:{value.minute:02d}"
    return f"{base}:{value.second:02d}" if include_seconds else base


def _normalize_datetime_value(
    value: datetime, *, keep_seconds: bool = False
) -> datetime:
    """A datetime without microseconds or timezone, and without seconds unless
    `keep_seconds`."""
    if value.tzinfo is not None:
        value = value.replace(tzinfo=None)
    if keep_seconds:
        return value.replace(microsecond=0)
    return value.replace(second=0, microsecond=0)


def _datetime_to_proto_string(value: datetime, *, include_seconds: bool = False) -> str:
    return _datetime_to_iso_string(
        _normalize_datetime_value(value, keep_seconds=include_seconds),
        include_seconds=include_seconds,
    )


def _convert_datelike_to_date(value: NullableScalarDateValue) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value == "today":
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
        "value",
        type(value).__name__,
        ["date", "datetime", "ISO string", '"today"'],
    )


def _parse_date_value(value: DateValue) -> tuple[list[date] | None, bool]:
    if value is None:
        return None, False
    value_tuple: Sequence[NullableScalarDateValue]
    if isinstance(value, Sequence) and not isinstance(value, str):
        is_range = True
        value_tuple = value
    else:
        is_range = False
        value_tuple = [cast("NullableScalarDateValue", value)]
    if len(value_tuple) not in {0, 1, 2}:
        raise StreamlitInvalidParameterTypeError(
            "value",
            type(value).__name__,
            ["date", "datetime", "sequence of 0 to 2 date or datetime values"],
        )
    return [_convert_datelike_to_date(v) for v in value_tuple], is_range


@dataclass
class DateInputSerde:
    value: Any

    def serialize(self, v: DateWidgetReturn) -> list[str]:
        if v is None:
            return []
        to_serialize = list(v) if isinstance(v, Sequence) else [v]
        return [_date_to_proto_string(d) for d in to_serialize]


@dataclass
class DateTimeInputSerde:
    value: datetime | None
    min: datetime
    max: datetime
    step: int = 900

    def serialize(self, v: datetime | None) -> list[str]:
        if v is None:
            return []
        return [
            _datetime_to_proto_string(
                v, include_seconds=_step_includes_seconds(self.step)
            )
        ]


@dataclass
class TimeInputSerde:
    value: time | None
    step: int = 900

    @property
    def _wire_fmt(self) -> str:
        return "%H:%M:%S" if _step_includes_seconds(self.step) else "%H:%M"

    def serialize(self, v: datetime | time | None) -> str | None:
        if v is None:
            return None
        if isinstance(v, datetime):
            v = v.time()
        return time.strftime(v, self._wire_fmt)


# Sliders.


def _delta_to_micros(delta: timedelta) -> int:
    return (
        delta.microseconds
        + delta.seconds * SECONDS_TO_MICROS
        + delta.days * DAYS_TO_MICROS
    )


def _datetime_to_micros(dt: datetime) -> int:
    # The frontend knows no time zones: the time shows as it is, in UTC.
    utc_dt = dt.replace(tzinfo=UTC)
    return _delta_to_micros(utc_dt - UTC_EPOCH)


def _date_to_datetime(date_: date) -> datetime:
    return datetime.combine(date_, time())


def _time_to_datetime(time_: time) -> datetime:
    # An arbitrary date well after the Unix epoch, as Streamlit picks.
    return datetime.combine(date(2000, 1, 1), time_)


@dataclass
class SliderSerde:
    value: list[float]
    data_type: int
    single_value: bool
    orig_tz: tzinfo | None
    min_value: float
    max_value: float

    def serialize(self, v: Any) -> list[Any]:
        range_value = isinstance(v, (list, tuple))
        processed_value = list(v) if range_value else [v]
        if self.data_type == SliderProto.DATE:
            return [
                _datetime_to_micros(_date_to_datetime(val)) for val in processed_value
            ]
        if self.data_type == SliderProto.TIME:
            return [
                _datetime_to_micros(_time_to_datetime(val)) for val in processed_value
            ]
        if self.data_type == SliderProto.DATETIME:
            return [_datetime_to_micros(val) for val in processed_value]
        return [float(val) for val in processed_value]


class SelectSliderSerde(Generic[T]):
    """Select slider values, as the formatted strings of their options."""

    def __init__(
        self,
        options: Sequence[T],
        *,
        formatted_option_to_index: dict[str, int],
        default_indices: list[int],
        format_func: Callable[[Any], str] = str,
    ) -> None:
        self.options = options
        self.formatted_option_to_index = formatted_option_to_index
        self.default_indices = default_indices
        self.format_func = format_func

    def serialize(self, v: T | tuple[T, T] | list[T]) -> list[str]:
        # A single option, which may itself be a tuple or a list.
        try:
            formatted = self.format_func(v)
            if formatted in self.formatted_option_to_index:
                return [formatted]
        except Exception:  # noqa: BLE001, S110
            pass
        if isinstance(v, (tuple, list)):
            return [self.format_func(x) for x in v]
        return [self.format_func(v)]
