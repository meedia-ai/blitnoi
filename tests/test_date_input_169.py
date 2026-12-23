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
# `lib/tests/streamlit/elements/date_input_test.py` for Blitnoï.
"""The dates `st.date_input` offers, of Streamlit 1.69: `enabled_dates`,
`disabled_dates` and `quick_select_options`, and its reset of values the
bounds or the filter rule out. Ported from Streamlit's own tests
(`date_input_test.py`, `time_widgets_test.py`), whose names they keep.

Adapted: the tests of `DateInputSerde`, `_validate_date_value` and
`_validate_date_availability` go through a widget or `_checked_value`, which
stand for them here. Not ported: `_is_date_selectable` has no counterpart,
and `date_input_types.py` checks return types Blitnoï gives as `Any`.
"""

# ruff: noqa: PLC0415, PT019

from __future__ import annotations

import contextlib
import json
import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
from agent_snapshot_support import SnapshotCase, parameterized

import blitnoi as st
from blitnoi import _agent_spec
from blitnoi._state import current, session_state
from blitnoi._time_widgets import (
    _AVAILABILITY_BLOCK,
    _calendar_date,
    _checked_value,
    _date_availability,
    _date_filter,
    _DateAvailability,
    _DateValues,
    _filter_entry,
    _nearest_available,
    _numpy_date,
)
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidParameterTypeError,
    StreamlitValueError,
)
from blitnoi.proto.DateInput_pb2 import DateInput as DateInputProto
from blitnoi.testing.v1 import AppTest

if TYPE_CHECKING:
    from collections.abc import Generator


class _WidgetCase(SnapshotCase):
    """Each test is the script of a run, whose messages it reads."""

    record_by_default = False


class _Forgetful(set[str]):
    def add(self, _element: str) -> None:
        pass


@contextlib.contextmanager
def _ids_not_checked() -> Generator[None]:
    """Lets the same widget be sent more than once in a run."""
    context = current()
    assert context is not None
    with (
        patch.object(context, "widget_ids", _Forgetful()),
        patch.object(context, "user_keys", _Forgetful()),
    ):
        yield


class DateInputAvailabilityTest(_WidgetCase):
    """Tests for enabled_dates / disabled_dates."""

    def test_today_bound_keeps_widget_id_stable_across_days(self) -> None:
        """Test that a ``"today"`` bound resolves per run but stays symbolic in the ID."""

        def render_on(day: date) -> DateInputProto:
            class FixedDateTime(datetime):
                @classmethod
                def now(cls, tz: Any = None) -> datetime:
                    return datetime(day.year, day.month, day.day, 12, 0)

            with patch("blitnoi._time_widgets.datetime", FixedDateTime):
                st.date_input(
                    "the label",
                    value=date(2024, 6, 1),
                    min_value="today",
                    max_value=date(2024, 12, 31),
                )
            return self.get_delta_from_queue().new_element.date_input

        with _ids_not_checked():
            first = render_on(date(2024, 3, 9))
            second = render_on(date(2024, 3, 10))

        assert first.min == "2024-03-09"
        assert second.min == "2024-03-10"
        assert first.id == second.id

    def test_disabled_weekends_proto(self) -> None:
        """BLOCK mode serializes weekend ISO weekdays and no exact dates."""
        st.date_input("day", disabled_dates=["saturday", "sunday"])
        c = self.get_delta_from_queue().new_element.date_input
        assert c.availability_mode == DateInputProto.AvailabilityMode.BLOCK
        assert list(c.filter_weekdays) == [6, 7]
        assert list(c.filter_dates) == []

    def test_enabled_dates_proto(self) -> None:
        """ALLOW mode serializes exact dates and weekdays into filter_* fields."""
        st.date_input(
            "day",
            value=date(2026, 8, 25),
            enabled_dates=[date(2026, 8, 24), date(2026, 8, 25), "monday"],
        )
        c = self.get_delta_from_queue().new_element.date_input
        assert c.availability_mode == DateInputProto.AvailabilityMode.ALLOW
        assert list(c.filter_weekdays) == [1]
        assert list(c.filter_dates) == ["2026-08-24", "2026-08-25"]

    def test_both_parameters_raise(self) -> None:
        """Passing enabled_dates and disabled_dates together is an error."""
        with pytest.raises(StreamlitAPIException, match="cannot be used together"):
            st.date_input(
                "day",
                enabled_dates=["monday"],
                disabled_dates=["saturday"],
            )

    def test_empty_enabled_with_none_value(self) -> None:
        """An empty allowlist is valid when value is None."""
        result = st.date_input("day", value=None, enabled_dates=[])
        c = self.get_delta_from_queue().new_element.date_input
        assert result is None
        assert c.availability_mode == DateInputProto.AvailabilityMode.ALLOW
        assert list(c.default) == []

    def test_range_available_endpoints_accepted(self) -> None:
        """Range mode allows values whose endpoints are selectable."""
        result = st.date_input(
            "period",
            value=(date(2026, 8, 24), date(2026, 8, 28)),  # Mon-Fri
            disabled_dates=["saturday", "sunday"],
        )
        assert result == (date(2026, 8, 24), date(2026, 8, 28))
        c = self.get_delta_from_queue().new_element.date_input
        assert c.is_range is True
        assert c.availability_mode == DateInputProto.AvailabilityMode.BLOCK
        assert list(c.filter_weekdays) == [6, 7]

    @parameterized.expand(
        [
            (
                (date(2026, 8, 22), date(2026, 8, 28)),  # Sat-Fri
                date(2026, 8, 22),
            ),
            (
                (date(2026, 8, 24), date(2026, 8, 29)),  # Mon-Sat
                date(2026, 8, 29),
            ),
        ]
    )
    def test_range_unavailable_endpoint_raises(
        self,
        value: tuple[date, date],
        expected_endpoint: date,
    ) -> None:
        """Unavailable range endpoints raise and name the blocked date."""
        with pytest.raises(
            StreamlitAPIException,
            match=(
                rf"The range `value` endpoint {re.escape(str(expected_endpoint))} "
                r"is not selectable because of `disabled_dates`\. "
                r"Pass a range whose start and end are both selectable\."
            ),
        ):
            st.date_input(
                "period",
                value=value,
                disabled_dates=["saturday", "sunday"],
            )

    def test_range_partial_unavailable_start_raises(self) -> None:
        """The start of a partial range must be selectable."""
        with pytest.raises(StreamlitAPIException, match="not selectable"):
            st.date_input(
                "period",
                value=(date(2026, 8, 22),),  # Saturday
                disabled_dates=["saturday", "sunday"],
            )

    def test_empty_enabled_with_empty_range(self) -> None:
        """An empty allowlist is valid with an empty range value."""
        result = st.date_input("period", value=(), enabled_dates=[])
        assert result == ()
        c = self.get_delta_from_queue().new_element.date_input
        assert c.is_range is True
        assert list(c.default) == []

    def test_explicit_unavailable_value_raises(self) -> None:
        """An explicit unavailable value raises instead of snapping."""
        with pytest.raises(StreamlitAPIException, match="not selectable"):
            st.date_input(
                "day",
                value=date(2024, 3, 9),  # Saturday
                disabled_dates=["saturday", "sunday"],
            )

    def test_out_of_window_exact_dates_dropped_from_proto(self) -> None:
        """Proto omits out-of-window exact dates; element ID still hashes them."""
        st.date_input(
            "day",
            value=date(2026, 8, 25),
            min_value=date(2026, 8, 1),
            max_value=date(2026, 8, 31),
            enabled_dates=[date(2026, 8, 25), date(2020, 1, 1)],
        )
        c = self.get_delta_from_queue().new_element.date_input
        assert list(c.filter_dates) == ["2026-08-25"]

        id_with_oob = c.id
        st.date_input(
            "day",
            value=date(2026, 8, 25),
            min_value=date(2026, 8, 1),
            max_value=date(2026, 8, 31),
            enabled_dates=[date(2026, 8, 25)],
        )
        id_without_oob = self.get_delta_from_queue().new_element.date_input.id
        assert id_with_oob != id_without_oob

    def test_series_and_numpy_unique_accepted(self) -> None:
        """Series, Index.unique(), and NumPy datetime64 arrays are accepted."""
        series = pd.Series([date(2026, 8, 24), date(2026, 8, 25)])
        st.date_input("day", value=date(2026, 8, 25), enabled_dates=series)
        c = self.get_delta_from_queue().new_element.date_input
        assert list(c.filter_dates) == ["2026-08-24", "2026-08-25"]

        unique = pd.Series(
            [pd.Timestamp("2026-08-24"), pd.Timestamp("2026-08-25")]
        ).unique()
        st.date_input("day2", value=date(2026, 8, 25), enabled_dates=unique)
        c2 = self.get_delta_from_queue().new_element.date_input
        assert list(c2.filter_dates) == ["2026-08-24", "2026-08-25"]

        arr = np.array(["2026-08-24", "2026-08-25"], dtype="datetime64[D]")
        st.date_input("day3", value=date(2026, 8, 25), enabled_dates=arr)
        c3 = self.get_delta_from_queue().new_element.date_input
        assert list(c3.filter_dates) == ["2026-08-24", "2026-08-25"]

    def test_availability_in_unkeyed_id(self) -> None:
        """Unkeyed widgets include availability in the element ID."""
        st.date_input("day", disabled_dates=["saturday"])
        id1 = self.get_delta_from_queue().new_element.date_input.id
        st.date_input("day", disabled_dates=["sunday"])
        id2 = self.get_delta_from_queue().new_element.date_input.id
        assert id1 != id2

    def test_availability_id_stable_for_equivalent_filters(self) -> None:
        """Semantically equivalent filters keep a stable unkeyed ID and proto."""
        with _ids_not_checked():
            st.date_input(
                "day",
                value=date(2026, 8, 25),
                enabled_dates=[
                    date(2026, 8, 25),
                    "monday",
                    "2026-08-24",
                    date(2026, 8, 25),
                    "monday",
                ],
            )
            first = self.get_delta_from_queue().new_element.date_input

            st.date_input(
                "day",
                value=date(2026, 8, 25),
                enabled_dates=["monday", "2026-08-25", date(2026, 8, 24)],
            )
            second = self.get_delta_from_queue().new_element.date_input

        assert first.id == second.id
        assert list(first.filter_dates) == ["2026-08-24", "2026-08-25"]
        assert list(second.filter_dates) == ["2026-08-24", "2026-08-25"]
        assert list(first.filter_weekdays) == [1]
        assert list(second.filter_weekdays) == [1]

    def test_availability_not_in_keyed_id(self) -> None:
        """Keyed widgets keep a stable ID when only availability changes."""
        with _ids_not_checked():
            st.date_input("day", key="k", disabled_dates=["saturday"])
            id1 = self.get_delta_from_queue().new_element.date_input.id
            st.date_input("day", key="k", disabled_dates=["sunday"])
            id2 = self.get_delta_from_queue().new_element.date_input.id
            assert id1 == id2

    def test_today_value_snaps_when_unavailable(self) -> None:
        """value='today' on a weekend snaps forward to the next weekday."""

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return datetime(2024, 3, 9, 12, 0, 0)  # Saturday

        with patch(
            "blitnoi._time_widgets.datetime",
            FixedDateTime,
        ):
            result = st.date_input(
                "day",
                value="today",
                min_value=date(2024, 1, 1),
                max_value=date(2024, 12, 31),
                disabled_dates=["saturday", "sunday"],
            )
        assert result == date(2024, 3, 11)  # Monday

    def test_today_literal_in_enabled_dates(self) -> None:
        """enabled_dates=['today'] materializes today's date in the proto."""
        today = datetime.now().date()
        result = st.date_input("day", value="today", enabled_dates=["today"])
        c = self.get_delta_from_queue().new_element.date_input
        assert result == today
        assert list(c.filter_dates) == [today.isoformat()]

    def test_today_in_filter_keeps_symbolic_id_token(self) -> None:
        """'today' is hashed as the literal token, not the resolved ISO date."""
        normalized = _date_filter(
            ["today", "monday"],
            "enabled_dates",
            DateInputProto.AvailabilityMode.ALLOW,
        )
        assert normalized.id_dates == ("today",)
        assert normalized.for_id()["weekdays"] == (1,)
        assert normalized.dates == frozenset({datetime.now().date()})

    def test_scalar_filter_accepted(self) -> None:
        """A bare date or weekday string is accepted without wrapping in a list."""
        st.date_input("day", value=date(2026, 8, 25), enabled_dates=date(2026, 8, 25))
        c = self.get_delta_from_queue().new_element.date_input
        assert list(c.filter_dates) == ["2026-08-25"]

        st.date_input("day2", value=date(2026, 8, 25), disabled_dates="saturday")
        c2 = self.get_delta_from_queue().new_element.date_input
        assert list(c2.filter_weekdays) == [6]

    def test_date_subclass_accepted(self) -> None:
        """date subclasses (e.g. freezegun FakeDate) normalize to datetime.date."""

        class FakeDate(date):
            pass

        st.date_input(
            "day",
            value=date(2026, 8, 25),
            enabled_dates=[FakeDate(2026, 8, 25)],
        )
        c = self.get_delta_from_queue().new_element.date_input
        assert list(c.filter_dates) == ["2026-08-25"]

    def test_generator_rejected(self) -> None:
        """Generators are rejected so availability cannot be consumed once."""

        def gen():
            yield date(2026, 8, 25)

        with pytest.raises(
            StreamlitInvalidParameterTypeError, match="Generators are not accepted"
        ):
            st.date_input("day", enabled_dates=gen())

    def test_dataframe_rejected(self) -> None:
        """DataFrames are rejected; pass a Series or column instead."""

        df = pd.DataFrame({"d": [date(2026, 8, 25)]})
        with pytest.raises(
            StreamlitInvalidParameterTypeError, match="DataFrames are not accepted"
        ):
            st.date_input("day", enabled_dates=df)

    def test_invalid_filter_entry_rejected(self) -> None:
        """Non-date / unknown weekday entries raise a typed parameter error."""
        with pytest.raises(StreamlitInvalidParameterTypeError, match="Could not parse"):
            st.date_input("day", enabled_dates=[123])

        with pytest.raises(
            StreamlitInvalidParameterTypeError, match="Could not parse 'satruday'"
        ):
            st.date_input("day", disabled_dates=["satruday"])

    def test_nat_in_filter_rejected(self) -> None:
        """Missing pandas timestamps raise a Streamlit type error, not a native crash."""

        with pytest.raises(StreamlitInvalidParameterTypeError, match="Could not parse"):
            st.date_input(
                "day",
                value=date(2026, 8, 25),
                enabled_dates=pd.Series([pd.Timestamp("2026-08-25"), pd.NaT]),
            )

    def test_keyed_today_keeps_stored_bounds_with_empty_disabled_dates(
        self,
    ) -> None:
        """Empty disabled_dates keeps historical Session State bounds around the stored date."""

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return datetime(2024, 3, 9, 12, 0, 0)

        st.session_state.day = date(1970, 1, 2)
        with patch(
            "blitnoi._time_widgets.datetime",
            FixedDateTime,
        ):
            result = st.date_input("day", key="day", disabled_dates=[])
        c = self.get_delta_from_queue().new_element.date_input
        assert result == date(1970, 1, 2)
        assert c.min == "1960-01-02"
        assert c.max == "1980-01-02"

    def test_keyed_default_today_resets_unavailable_session_state(self) -> None:
        """Keyed value='today' resets an unavailable stored date instead of raising."""

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return datetime(2024, 3, 9, 12, 0, 0)  # Saturday

        st.session_state.day = date(2024, 3, 9)  # Saturday
        with patch(
            "blitnoi._time_widgets.datetime",
            FixedDateTime,
        ):
            result = st.date_input(
                "day",
                key="day",
                min_value=date(2024, 1, 1),
                max_value=date(2024, 12, 31),
                disabled_dates=["saturday", "sunday"],
            )
        assert result == date(2024, 3, 11)
        assert st.session_state.day == date(2024, 3, 11)

    def test_keyed_range_resets_when_endpoint_becomes_unavailable(self) -> None:
        """Keyed range with an unavailable endpoint resets to the default range."""
        st.session_state.period = (date(2024, 3, 8), date(2024, 3, 9))  # Fri-Sat
        result = st.date_input(
            "period",
            key="period",
            value=(date(2024, 3, 8), date(2024, 3, 11)),
            disabled_dates=["saturday", "sunday"],
        )
        assert result == (date(2024, 3, 8), date(2024, 3, 11))
        assert st.session_state.period == (date(2024, 3, 8), date(2024, 3, 11))

    def test_keyed_range_keeps_selectable_list_session_state(self) -> None:
        """List-valued Session State ranges stay when endpoints remain selectable.

        Explicit bounds exercise the list-valued branch in ``_validate_date_value``.
        """
        st.session_state.period = [date(2024, 3, 12), date(2024, 3, 13)]
        result = st.date_input(
            "period",
            key="period",
            value=(date(2024, 3, 8), date(2024, 3, 11)),
            min_value=date(2024, 1, 1),
            max_value=date(2024, 12, 31),
            disabled_dates=["saturday", "sunday"],
        )
        assert result == [date(2024, 3, 12), date(2024, 3, 13)]
        assert st.session_state.period == [date(2024, 3, 12), date(2024, 3, 13)]

    def test_keyed_range_keeps_datetime_endpoints_on_exact_allowlist(self) -> None:
        """Datetime Session State endpoints still match exact enabled_dates."""
        st.session_state.period = (
            datetime(2024, 3, 8, 9, 30, 0),
            datetime(2024, 3, 11, 17, 0, 0),
        )
        result = st.date_input(
            "period",
            key="period",
            value=(date(2024, 3, 8), date(2024, 3, 11)),
            enabled_dates=[date(2024, 3, 8), date(2024, 3, 11)],
        )
        assert result == (
            datetime(2024, 3, 8, 9, 30, 0),
            datetime(2024, 3, 11, 17, 0, 0),
        )
        assert st.session_state.period == (
            datetime(2024, 3, 8, 9, 30, 0),
            datetime(2024, 3, 11, 17, 0, 0),
        )

    def test_keyed_range_resets_datetime_endpoint_on_exact_disabled_date(
        self,
    ) -> None:
        """A datetime endpoint on an exact disabled holiday resets the range."""
        st.session_state.period = (
            datetime(2024, 3, 8, 9, 30, 0),
            datetime(2024, 3, 11, 17, 0, 0),
        )
        result = st.date_input(
            "period",
            key="period",
            value=(date(2024, 3, 8), date(2024, 3, 12)),
            disabled_dates=[date(2024, 3, 11)],
        )
        assert result == (date(2024, 3, 8), date(2024, 3, 12))
        assert st.session_state.period == (date(2024, 3, 8), date(2024, 3, 12))

    def test_keyed_range_resets_non_date_string_endpoints(self) -> None:
        """ISO-string Session State endpoints reset instead of crashing.

        Explicit min/max matter: bounds validation runs before availability and
        must not compare strings to ``date`` bounds.
        """
        st.session_state.period = ("2024-03-08", "2024-03-11")
        result = st.date_input(
            "period",
            key="period",
            value=(date(2024, 3, 8), date(2024, 3, 11)),
            min_value=date(2024, 1, 1),
            max_value=date(2024, 12, 31),
            disabled_dates=["saturday", "sunday"],
        )
        assert result == (date(2024, 3, 8), date(2024, 3, 11))
        assert st.session_state.period == (date(2024, 3, 8), date(2024, 3, 11))

    def test_keyed_today_preserves_range_mode_on_unavailable_reset(self) -> None:
        """Unavailable stored range with value='today' stays in range mode."""

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return datetime(2024, 3, 9, 12, 0, 0)  # Saturday

        st.session_state.period = (date(2024, 3, 8), date(2024, 3, 9))
        with patch(
            "blitnoi._time_widgets.datetime",
            FixedDateTime,
        ):
            result = st.date_input(
                "period",
                key="period",
                min_value=date(2024, 1, 1),
                max_value=date(2024, 12, 31),
                disabled_dates=["saturday", "sunday"],
            )
        assert result == (date(2024, 3, 11),)
        assert st.session_state.period == (date(2024, 3, 11),)
        c = self.get_delta_from_queue().new_element.date_input
        assert c.is_range is True

    def test_keyed_today_keeps_historical_range_with_enabled_dates(self) -> None:
        """Historical allowlisted ranges keep stored endpoints under value='today'."""

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return datetime(2024, 3, 9, 12, 0, 0)

        stored = (date(2000, 3, 8), date(2000, 3, 9))
        st.session_state.period = stored
        with patch(
            "blitnoi._time_widgets.datetime",
            FixedDateTime,
        ):
            result = st.date_input(
                "period",
                key="period",
                enabled_dates=[date(2000, 3, 8), date(2000, 3, 9)],
            )
        c = self.get_delta_from_queue().new_element.date_input
        assert result == stored
        assert st.session_state.period == stored
        assert c.is_range is True
        assert list(c.filter_dates) == ["2000-03-08", "2000-03-09"]
        assert c.min <= "2000-03-08"
        assert c.max >= "2000-03-09"

    def test_today_empty_allowlist_resolves_to_empty_range_when_range_mode(
        self,
    ) -> None:
        """A keyed ``value="today"`` widget with an empty allowlist resets a stored range to ``()``."""

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return datetime(2024, 3, 9, 12, 0, 0)

        st.session_state.period = (date(2024, 3, 8), date(2024, 3, 11))
        with patch(
            "blitnoi._time_widgets.datetime",
            FixedDateTime,
        ):
            result = st.date_input(
                "period",
                key="period",
                min_value=date(2024, 1, 1),
                max_value=date(2024, 12, 31),
                enabled_dates=[],
            )
        assert result == ()
        assert st.session_state.period == ()
        c = self.get_delta_from_queue().new_element.date_input
        assert c.is_range is True
        assert list(c.default) == []

    def test_query_param_unavailable_value_is_cleared(self) -> None:
        """Unavailable URL-bound values reset and drop the query param."""

        st.session_state["day"] = date(2024, 3, 9)  # Saturday
        session_state().query_params.set_initial_query_params("day=2024-03-09")
        result = st.date_input(
            "day",
            key="day",
            value=date(2024, 3, 8),
            disabled_dates=["saturday", "sunday"],
            bind="query-params",
        )
        assert result == date(2024, 3, 8)
        assert st.session_state.day == date(2024, 3, 8)
        assert "day" not in st.query_params

    @parameterized.expand(
        [
            (
                {
                    "enabled_dates": [
                        date(2026, 8, 25),
                        date(2020, 1, 1),
                        "monday",
                    ]
                },
                "enabled_dates",
                "disabled_dates",
                ["monday", "2026-08-25"],
            ),
            (
                {
                    "disabled_dates": [
                        date(2026, 8, 25),
                        date(2020, 1, 1),
                        "saturday",
                    ]
                },
                "disabled_dates",
                "enabled_dates",
                ["saturday", "2026-08-25"],
            ),
        ]
    )
    def test_agent_props_report_availability_without_out_of_window_dates(
        self,
        kwargs: dict[str, object],
        present: str,
        absent: str,
        expected: list[str],
    ) -> None:
        """Agent descriptions report availability and omit out-of-window dates."""

        _agent_spec.register_agent_session(self.script_run_ctx.session_id)
        try:
            st.date_input(
                "day",
                value=date(2026, 8, 24),
                min_value=date(2026, 8, 1),
                max_value=date(2026, 8, 31),
                **kwargs,  # type: ignore[arg-type]
            )
            props = json.loads(self.get_message_from_queue().metadata.agent_props)
        finally:
            _agent_spec.forget_agent_session(self.script_run_ctx.session_id)

        assert props["props"][present] == expected
        assert absent not in props["props"]

    def test_availability_resets_session_state_without_explicit_bounds(self) -> None:
        """Unavailable stored values reset even when min/max are omitted."""
        st.session_state.trading = date(2024, 3, 9)  # Saturday
        result = st.date_input(
            "day",
            key="trading",
            value=date(2024, 3, 8),
            disabled_dates=["saturday", "sunday"],
        )
        assert result == date(2024, 3, 8)


class DateInputKeyedTodayBoundsTest(_WidgetCase):
    """Keyed value='today' resets when changed bounds invalidate Session State."""

    def test_keyed_default_today_resets_when_below_new_min(self) -> None:
        """Keyed value='today' resets a stored date below a raised min_value."""

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return datetime(2024, 7, 15, 12, 0, 0)

        st.session_state.day = date(2024, 3, 1)
        with patch(
            "blitnoi._time_widgets.datetime",
            FixedDateTime,
        ):
            result = st.date_input(
                "day",
                key="day",
                min_value=date(2024, 6, 1),
                max_value=date(2024, 12, 31),
            )
        assert result == date(2024, 7, 15)
        assert st.session_state.day == date(2024, 7, 15)

    def test_keyed_default_today_resets_when_above_new_max(self) -> None:
        """Keyed value='today' resets a stored date above a lowered max_value."""

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return datetime(2024, 3, 15, 12, 0, 0)

        st.session_state.day = date(2024, 9, 1)
        with patch(
            "blitnoi._time_widgets.datetime",
            FixedDateTime,
        ):
            result = st.date_input(
                "day",
                key="day",
                min_value=date(2024, 1, 1),
                max_value=date(2024, 6, 30),
            )
        assert result == date(2024, 3, 15)
        assert st.session_state.day == date(2024, 3, 15)

    def test_keyed_default_today_preserves_range_mode_when_bounds_change(
        self,
    ) -> None:
        """Out-of-bounds stored range with value='today' must not collapse to single-date."""

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return datetime(2024, 7, 15, 12, 0, 0)

        st.session_state.day = (date(2024, 3, 1), date(2024, 3, 15))
        with patch(
            "blitnoi._time_widgets.datetime",
            FixedDateTime,
        ):
            result = st.date_input(
                "day",
                key="day",
                min_value=date(2024, 6, 1),
                max_value=date(2024, 12, 31),
            )
        assert result == (date(2024, 7, 15),)
        assert st.session_state.day == (date(2024, 7, 15),)


def test_resolve_today_snaps_forward() -> None:
    """When today is blocked, resolve_today picks the next selectable date."""
    availability = _date_availability(
        enabled_dates=None,
        disabled_dates=["saturday", "sunday"],
    )
    assert _nearest_available(
        date(2024, 3, 9),
        date(2024, 1, 1),
        date(2024, 12, 31),
        availability,
    ) == date(2024, 3, 11)


def test_resolve_today_snaps_forward_for_weekday_allowlist() -> None:
    """ALLOW with weekdays walks day-by-day instead of treating the list as empty."""
    availability = _date_availability(
        enabled_dates=["monday"],
        disabled_dates=None,
    )
    assert _nearest_available(
        date(2024, 3, 9),  # Saturday
        date(2024, 1, 1),
        date(2024, 12, 31),
        availability,
    ) == date(2024, 3, 11)  # Monday


def test_resolve_today_returns_none_when_all_weekdays_blocked() -> None:
    """Blocking every weekday returns None without walking the full calendar."""
    availability = _date_availability(
        enabled_dates=None,
        disabled_dates=[
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        ],
    )
    assert (
        _nearest_available(
            date(2024, 3, 9),
            date.min,
            date.max,
            availability,
        )
        is None
    )


def test_resolve_today_snaps_backward_when_forward_exhausted() -> None:
    """When nothing after today is selectable, resolve_today walks backward."""
    availability = _date_availability(
        enabled_dates=None,
        disabled_dates=[date(2024, 3, 10)],
    )
    assert _nearest_available(
        date(2024, 3, 10),
        date(2024, 3, 1),
        date(2024, 3, 10),
        availability,
    ) == date(2024, 3, 9)


def test_resolve_today_returns_none_when_empty_window() -> None:
    """An empty allowlist yields None when no selectable date exists."""
    availability = _date_availability(enabled_dates=[], disabled_dates=None)
    assert (
        _nearest_available(
            date(2024, 3, 9),
            date(2024, 3, 1),
            date(2024, 3, 31),
            availability,
        )
        is None
    )


def test_resolve_today_returns_none_at_date_max_without_overflow() -> None:
    """Searching past date.max must not raise OverflowError."""
    availability = _date_availability(
        enabled_dates=None,
        disabled_dates=[date.max],
    )
    assert (
        _nearest_available(
            date.max,
            date.max,
            date.max,
            availability,
        )
        is None
    )


def test_resolve_today_returns_none_at_date_min_without_overflow() -> None:
    """Searching before date.min must not raise OverflowError."""
    availability = _date_availability(
        enabled_dates=None,
        disabled_dates=[date.min],
    )
    assert (
        _nearest_available(
            date.min,
            date.min,
            date.min,
            availability,
        )
        is None
    )


def test_resolve_today_exact_allowlist_prefers_next_then_previous() -> None:
    """Exact-date-only ALLOW snaps next, then previous — not nearest by distance."""
    # Saturday: Friday is closer, but Monday is the next selectable date.
    availability = _date_availability(
        enabled_dates=[date(2024, 3, 8), date(2024, 3, 11)],
        disabled_dates=None,
    )
    assert _nearest_available(
        date(2024, 3, 9),
        date(2024, 1, 1),
        date(2024, 12, 31),
        availability,
    ) == date(2024, 3, 11)

    # Only past dates remain: fall back to the latest previous allowlisted day.
    past_only = _date_availability(
        enabled_dates=[date(2020, 1, 1), date(2020, 6, 15)],
        disabled_dates=None,
    )
    assert _nearest_available(
        date(2024, 3, 9),
        date(2010, 1, 1),
        date(2030, 12, 31),
        past_only,
    ) == date(2020, 6, 15)


def test_availability_change_pushes_set_value_to_frontend() -> None:
    """Blocking a keyed browser value pushes set_value with the resolved default."""

    def script() -> None:
        from datetime import date  # pylint: disable=reimported

        import blitnoi as st  # pylint: disable=reimported

        disabled = (
            ["saturday", "sunday"] if st.session_state.get("block_weekends") else None
        )
        value = st.date_input(
            "day",
            value=date(2024, 3, 8),
            key="day",
            disabled_dates=disabled,
        )
        st.text(f"Value: {value}")

    at = AppTest.from_function(script).run()
    at = at.date_input[0].set_value(date(2024, 3, 9)).run()
    assert at.date_input[0].value == date(2024, 3, 9)

    at.session_state["block_weekends"] = True
    at = at.run()
    assert at.date_input[0].proto.set_value is True
    assert list(at.date_input[0].proto.value) == ["2024-03-08"]
    # Session State and the script return value are already reset on this run.
    assert at.date_input[0].value == date(2024, 3, 8)
    assert at.text[0].value == "Value: 2024-03-08"

    at = at.run()
    assert at.date_input[0].proto.set_value is False


def test_range_availability_change_pushes_set_value_to_frontend() -> None:
    """Blocking a keyed range endpoint pushes set_value with the default range."""

    def script() -> None:
        from datetime import date  # pylint: disable=reimported

        import blitnoi as st  # pylint: disable=reimported

        disabled = (
            ["saturday", "sunday"] if st.session_state.get("block_weekends") else None
        )
        value = st.date_input(
            "period",
            value=(date(2024, 3, 8), date(2024, 3, 11)),
            key="period",
            disabled_dates=disabled,
        )
        st.text(f"Value: {value}")

    at = AppTest.from_function(script).run()
    at = at.date_input[0].set_value((date(2024, 3, 8), date(2024, 3, 9))).run()
    assert at.date_input[0].value == (date(2024, 3, 8), date(2024, 3, 9))

    at.session_state["block_weekends"] = True
    at = at.run()
    assert at.date_input[0].proto.set_value is True
    assert list(at.date_input[0].proto.value) == ["2024-03-08", "2024-03-11"]
    assert at.date_input[0].value == (date(2024, 3, 8), date(2024, 3, 11))
    assert (
        at.text[0].value
        == "Value: (datetime.date(2024, 3, 8), datetime.date(2024, 3, 11))"
    )

    at = at.run()
    assert at.date_input[0].proto.set_value is False


def test_dynamic_min_value_pushes_set_value_to_frontend() -> None:
    """Raising min_value past a keyed browser date pushes set_value with the default."""

    def script() -> None:
        from datetime import date  # pylint: disable=reimported

        import blitnoi as st  # pylint: disable=reimported

        raise_min = st.session_state.get("raise_min", False)
        value = st.date_input(
            "day",
            value=date(2024, 7, 15),
            min_value=date(2024, 6, 1) if raise_min else date(2024, 1, 1),
            max_value=date(2024, 12, 31),
            key="day",
        )
        st.text(f"Value: {value}")

    at = AppTest.from_function(script).run()
    at = at.date_input[0].set_value(date(2024, 3, 1)).run()
    assert at.date_input[0].value == date(2024, 3, 1)

    at.session_state["raise_min"] = True
    at = at.run()
    assert at.date_input[0].proto.set_value is True
    assert list(at.date_input[0].proto.value) == ["2024-07-15"]
    # Session State and the script return value are already reset on this run.
    assert at.date_input[0].value == date(2024, 7, 15)
    assert at.text[0].value == "Value: 2024-07-15"

    at = at.run()
    assert at.date_input[0].proto.set_value is False


@pytest.mark.parametrize(
    ("script_kwargs", "enabled", "disabled"),
    [
        (
            {
                "value": date(2026, 8, 25),
                "enabled_dates": [date(2026, 8, 25), "monday"],
            },
            ["monday", "2026-08-25"],
            None,
        ),
        (
            {
                "value": date(2026, 8, 26),
                "disabled_dates": [date(2026, 8, 25), "saturday"],
            },
            None,
            ["saturday", "2026-08-25"],
        ),
    ],
)
def test_apptest_exposes_availability(
    script_kwargs: dict[str, object],
    enabled: list[str] | None,
    disabled: list[str] | None,
) -> None:
    """AppTest surfaces enabled_dates / disabled_dates from the proto."""

    def script(**widget_kwargs: object) -> None:
        import blitnoi as st  # pylint: disable=reimported

        st.date_input("day", **widget_kwargs)

    at = AppTest.from_function(script, kwargs=script_kwargs).run()
    assert at.date_input[0].enabled_dates == enabled
    assert at.date_input[0].disabled_dates == disabled


class DateInputQuickSelectOptionsTest(_WidgetCase):
    """Tests for the quick_select_options parameter."""

    def test_default_keeps_built_in_behavior(self) -> None:
        """None leaves the mode at DEFAULT and sends no presets."""
        st.date_input("day")
        c = self.get_delta_from_queue().new_element.date_input
        assert c.quick_select_mode == DateInputProto.QuickSelectMode.DEFAULT
        assert len(c.quick_select_options) == 0

    @parameterized.expand([("false", False), ("empty_mapping", {})])
    def test_false_and_empty_mapping_hide_quick_select(
        self, _name: str, options: Any
    ) -> None:
        """False and an empty mapping hide the row in single and range mode."""
        st.date_input("single", quick_select_options=options)
        single = self.get_delta_from_queue().new_element.date_input
        st.date_input("range", value=(), quick_select_options=options)
        range_ = self.get_delta_from_queue().new_element.date_input
        for c in (single, range_):
            assert c.quick_select_mode == DateInputProto.QuickSelectMode.HIDDEN
            assert len(c.quick_select_options) == 0

    def test_single_date_presets_proto(self) -> None:
        """Single-date presets keep mapping order and resolve every date form."""
        st.date_input(
            "day",
            value=date(2026, 8, 25),
            quick_select_options={
                "Zeta": date(2026, 8, 24),
                "Alpha": datetime(2026, 8, 26, 13, 30),
                "ISO": "2026-08-27",
                "Today": "today",
            },
        )
        c = self.get_delta_from_queue().new_element.date_input
        assert c.quick_select_mode == DateInputProto.QuickSelectMode.CUSTOM
        assert [(o.label, list(o.dates)) for o in c.quick_select_options] == [
            ("Zeta", ["2026-08-24"]),
            ("Alpha", ["2026-08-26"]),
            ("ISO", ["2026-08-27"]),
            ("Today", [datetime.now().date().isoformat()]),
        ]

    def test_range_presets_proto(self) -> None:
        """Range presets accept tuples and lists with two dates."""
        st.date_input(
            "period",
            value=(date(2026, 8, 24), date(2026, 8, 25)),
            quick_select_options={
                "Tuple": (date(2026, 8, 1), date(2026, 8, 7)),
                "List": ["2026-08-10", datetime(2026, 8, 12)],
            },
        )
        c = self.get_delta_from_queue().new_element.date_input
        assert c.is_range is True
        assert [(o.label, list(o.dates)) for o in c.quick_select_options] == [
            ("Tuple", ["2026-08-01", "2026-08-07"]),
            ("List", ["2026-08-10", "2026-08-12"]),
        ]

    def test_empty_range_value_implies_range_presets(self) -> None:
        """An empty list value is range mode, so presets need two dates."""
        st.date_input(
            "period",
            value=[],
            quick_select_options={"Week": ("2026-08-01", "2026-08-07")},
        )
        c = self.get_delta_from_queue().new_element.date_input
        assert c.is_range is True
        assert len(c.quick_select_options) == 1

    def test_value_none_implies_single_presets(self) -> None:
        """value=None is single-date mode."""
        st.date_input("day", value=None, quick_select_options={"A": "2026-08-01"})
        c = self.get_delta_from_queue().new_element.date_input
        assert c.is_range is False
        assert list(c.quick_select_options[0].dates) == ["2026-08-01"]

    @parameterized.expand(
        [
            ("true", True),
            ("list", ["2026-08-01"]),
            ("string", "today"),
        ]
    )
    def test_invalid_top_level_raises(self, _name: str, options: Any) -> None:
        """Anything other than None, False, or a mapping is rejected."""
        with pytest.raises(StreamlitInvalidParameterTypeError) as exc:
            st.date_input("day", quick_select_options=options)
        assert "quick_select_options" in str(exc.value)

    @parameterized.expand([("empty", ""), ("blank", "  "), ("non_string", 1)])
    def test_invalid_label_raises(self, _name: str, label: Any) -> None:
        """Labels must be non-empty strings."""
        with pytest.raises(StreamlitValueError) as exc:
            st.date_input("day", quick_select_options={label: "2026-08-01"})
        assert "quick_select_options" in str(exc.value)

    def test_single_mode_rejects_sequence_preset(self) -> None:
        """A single-date input needs one date per preset and names the label."""
        with pytest.raises(StreamlitValueError) as exc:
            st.date_input(
                "day",
                value=date(2026, 8, 1),
                quick_select_options={"Pair": ("2026-08-01", "2026-08-02")},
            )
        assert "'Pair'" in str(exc.value)

    @parameterized.expand(
        [
            ("scalar", "2026-08-01"),
            ("one_date", ("2026-08-01",)),
            ("three_dates", ("2026-08-01", "2026-08-02", "2026-08-03")),
        ]
    )
    def test_range_mode_requires_two_dates(self, _name: str, preset: Any) -> None:
        """A range input needs exactly two dates; a str is a scalar here."""
        with pytest.raises(StreamlitValueError) as exc:
            st.date_input(
                "period",
                value=(date(2026, 8, 1), date(2026, 8, 2)),
                quick_select_options={"Bad": preset},
            )
        assert "'Bad'" in str(exc.value)

    @parameterized.expand(
        [
            ("none", None),
            ("unparseable", "not a date"),
            ("int", 5),
        ]
    )
    def test_invalid_date_raises(self, _name: str, preset: Any) -> None:
        """None and unparseable dates raise, naming the parameter and label."""
        with pytest.raises(StreamlitInvalidParameterTypeError) as exc:
            st.date_input("day", quick_select_options={"Bad": preset})
        message = str(exc.value)
        assert "quick_select_options" in message
        assert "'Bad'" in message

    def test_range_mode_invalid_date_raises(self) -> None:
        """An unparseable endpoint in a range preset raises."""
        with pytest.raises(StreamlitInvalidParameterTypeError):
            st.date_input(
                "period",
                value=(),
                quick_select_options={"Bad": ("2026-08-01", "nope")},
            )

    def test_unselectable_presets_do_not_raise(self) -> None:
        """Bounds, availability, inverted ranges, and duplicates are not errors."""
        st.date_input(
            "period",
            value=(date(2026, 8, 24), date(2026, 8, 28)),
            min_value=date(2026, 8, 1),
            max_value=date(2026, 8, 31),
            disabled_dates=["saturday", "sunday"],
            quick_select_options={
                "Out of bounds": (date(2020, 1, 1), date(2020, 1, 7)),
                "Weekend": (date(2026, 8, 22), date(2026, 8, 23)),
                "Inverted": (date(2026, 8, 20), date(2026, 8, 10)),
                "Same": (date(2026, 8, 10), date(2026, 8, 12)),
                "Same again": (date(2026, 8, 10), date(2026, 8, 12)),
            },
        )
        c = self.get_delta_from_queue().new_element.date_input
        assert c.quick_select_mode == DateInputProto.QuickSelectMode.CUSTOM
        # Presets are sent exactly as given, never snapped or dropped.
        assert [o.label for o in c.quick_select_options] == [
            "Out of bounds",
            "Weekend",
            "Inverted",
            "Same",
            "Same again",
        ]
        assert list(c.quick_select_options[0].dates) == ["2020-01-01", "2020-01-07"]
        assert list(c.quick_select_options[2].dates) == ["2026-08-20", "2026-08-10"]

    def test_unkeyed_id_depends_on_presets(self) -> None:
        """Changing the presets changes the identity of an unkeyed widget."""
        st.date_input("day", quick_select_options={"A": "2026-08-01"})
        id_a = self.get_delta_from_queue().new_element.date_input.id
        st.date_input("day", quick_select_options={"A": "2026-08-02"})
        id_b = self.get_delta_from_queue().new_element.date_input.id
        st.date_input("day", quick_select_options={"B": "2026-08-01"})
        id_c = self.get_delta_from_queue().new_element.date_input.id
        st.date_input("day")
        id_default = self.get_delta_from_queue().new_element.date_input.id
        st.date_input("day", quick_select_options=False)
        id_hidden = self.get_delta_from_queue().new_element.date_input.id
        assert len({id_a, id_b, id_c, id_default, id_hidden}) == 5

    def test_false_and_empty_mapping_share_identity(self) -> None:
        """False and {} both hide the row, so they are the same widget."""
        with _ids_not_checked():
            st.date_input("day", quick_select_options=False)
            id_false = self.get_delta_from_queue().new_element.date_input.id
            st.date_input("day", quick_select_options={})
            id_empty = self.get_delta_from_queue().new_element.date_input.id
        assert id_false == id_empty

    def test_today_preset_keeps_unkeyed_id_stable_across_days(self) -> None:
        """A "today" preset is hashed symbolically, so midnight does not remount."""

        def fixed_datetime(day: int) -> type[datetime]:
            class FixedDateTime(datetime):
                @classmethod
                def now(cls, tz: Any = None) -> datetime:
                    return datetime(2026, 8, day, 12, 0, 0)

            return FixedDateTime

        date_input_protos = []
        for day in (10, 11):
            with (
                _ids_not_checked(),
                patch(
                    "blitnoi._time_widgets.datetime",
                    fixed_datetime(day),
                ),
            ):
                st.date_input("day", quick_select_options={"Today": "today"})
            date_input_protos.append(self.get_delta_from_queue().new_element.date_input)
        assert date_input_protos[0].id == date_input_protos[1].id
        # The payload still resolves "today" for the browser.
        assert list(date_input_protos[0].quick_select_options[0].dates) == [
            "2026-08-10"
        ]
        assert list(date_input_protos[1].quick_select_options[0].dates) == [
            "2026-08-11"
        ]

    def test_keyed_widget_keeps_id_when_presets_change(self) -> None:
        """A keyed widget keeps its identity when the presets change."""
        with _ids_not_checked():
            st.date_input("day", key="k", quick_select_options={"A": "2026-08-01"})
            id1 = self.get_delta_from_queue().new_element.date_input.id
            st.date_input("day", key="k", quick_select_options=False)
            id2 = self.get_delta_from_queue().new_element.date_input.id
        assert id1 == id2

    def test_keyed_session_state_range_hides_single_presets(self) -> None:
        """A single-mode "today" default that Session State turned into a range
        hides the presets for that run instead of raising."""
        st.session_state.period = (date(2024, 3, 8), date(2024, 3, 9))
        st.date_input(
            "period",
            key="period",
            min_value=date(2024, 1, 1),
            max_value=date(2024, 12, 31),
            quick_select_options={"Mar 1": "2024-03-01"},
        )
        c = self.get_delta_from_queue().new_element.date_input
        assert c.is_range is True
        assert c.quick_select_mode == DateInputProto.QuickSelectMode.HIDDEN
        assert len(c.quick_select_options) == 0


@pytest.mark.parametrize(
    ("script_kwargs", "expected"),
    [
        ({}, None),
        ({"quick_select_options": False}, False),
        ({"quick_select_options": {}}, False),
        (
            {"quick_select_options": {"A": date(2026, 8, 1), "B": "2026-08-02"}},
            {"A": "2026-08-01", "B": "2026-08-02"},
        ),
        (
            {
                "value": (date(2026, 8, 3), date(2026, 8, 4)),
                "quick_select_options": {"Week": ("2026-08-01", date(2026, 8, 7))},
            },
            {"Week": ["2026-08-01", "2026-08-07"]},
        ),
    ],
)
def test_apptest_exposes_quick_select_options(
    script_kwargs: dict[str, object],
    expected: object,
) -> None:
    """AppTest surfaces quick_select_options as None, False, or a label dict."""

    def script(**widget_kwargs: object) -> None:
        import blitnoi as st  # pylint: disable=reimported

        st.date_input("day", **widget_kwargs)

    at = AppTest.from_function(script, kwargs=script_kwargs).run()
    assert at.date_input[0].quick_select_options == expected


_FRIDAY = date(2024, 3, 8)
_SATURDAY = date(2024, 3, 9)
_SUNDAY = date(2024, 3, 10)


def _weekends_blocked() -> _DateAvailability:
    return _date_filter(["saturday", "sunday"], "disabled_dates", _AVAILABILITY_BLOCK)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (np.datetime64("2024-03-09"), _SATURDAY),
        (np.datetime64("2024-03-09T23:59", "ns"), _SATURDAY),
        (np.datetime64("NaT", "D"), None),
        # Beyond Python's `date` range: pandas and the ISO text both fail.
        (np.datetime64("20000-01-01"), None),
        ("2024-03-09", None),
    ],
    ids=["day", "nanoseconds", "nat", "out_of_range", "not_datetime64"],
)
def test_convert_numpy_datetime64_to_date(value: object, expected: date | None) -> None:
    assert _numpy_date(value) == expected


def test_convert_numpy_datetime64_falls_back_to_iso_text() -> None:
    with patch("pandas.Timestamp", side_effect=TypeError("unsupported")):
        assert _numpy_date(np.datetime64("2024-03-09T10:00")) == _SATURDAY


def test_as_real_calendar_date_rejects_date_subclass_with_invalid_fields() -> None:
    class YearZeroDate(date):
        @property
        def year(self) -> int:  # type: ignore[override]
            return 0

    assert _calendar_date(YearZeroDate(2024, 3, 9)) is None


def test_parse_date_filter_entry_accepts_numpy_datetime64() -> None:
    entry = np.datetime64("2024-03-09")
    assert _filter_entry(entry, "enabled_dates") == (_SATURDAY, None, False)


def test_parse_date_filter_entry_rejects_unsupported_entry() -> None:
    with pytest.raises(StreamlitInvalidParameterTypeError, match="Could not parse 42"):
        _filter_entry(42, "disabled_dates")


def test_resolve_today_walks_back_over_multiple_unavailable_days() -> None:
    assert (
        _nearest_available(_SUNDAY, date(2024, 1, 1), _SUNDAY, _weekends_blocked())
        == _FRIDAY
    )


_SINGLE_VALUES = _DateValues([_FRIDAY], False, date(2024, 1, 1), date(2024, 12, 31))
_RANGE_VALUES = _DateValues(
    [date(2024, 3, 4), _FRIDAY], True, date(2024, 1, 1), date(2024, 12, 31)
)


@pytest.mark.parametrize(
    ("current_value", "values", "expected"),
    [
        (_FRIDAY, _RANGE_VALUES, (date(2024, 3, 4), _FRIDAY)),
        ((), _RANGE_VALUES, (date(2024, 3, 4), _FRIDAY)),
        ((date(2024, 3, 4), _FRIDAY), _SINGLE_VALUES, _FRIDAY),
    ],
    ids=["single_for_range", "empty_range", "range_for_single"],
)
def test_validate_date_value_resets_value_not_matching_widget_mode(
    current_value: Any, values: _DateValues, expected: Any
) -> None:
    assert _checked_value(current_value, values, True, None) == (expected, True)


@pytest.mark.parametrize(
    ("current_value", "values", "expected"),
    [
        (("2024-03-04", "2024-03-05"), _RANGE_VALUES, (date(2024, 3, 4), _FRIDAY)),
        ((date(2024, 3, 4), _FRIDAY), _SINGLE_VALUES, _FRIDAY),
    ],
    ids=["string_range_endpoints", "range_for_single"],
)
def test_validate_date_availability_resets_values_it_cannot_compare(
    current_value: Any, values: _DateValues, expected: Any
) -> None:
    checked = _checked_value(current_value, values, False, _weekends_blocked())
    assert checked == (expected, True)


def test_an_empty_range_stays_under_a_filter_without_bounds() -> None:
    checked = _checked_value((), _RANGE_VALUES, False, _weekends_blocked())
    assert checked == ((), False)


def _picker(value, **kwargs):  # type: ignore[no-untyped-def]
    # Without annotations: it is the source of a script.
    import blitnoi as st  # pylint: disable=reimported

    st.text(repr(st.date_input("day", value, key="day", **kwargs)))


@pytest.mark.parametrize(
    ("value", "sent", "accepted"),
    [
        (_FRIDAY, _SATURDAY, False),
        (_FRIDAY, date(2024, 3, 11), True),
        ((_FRIDAY, date(2024, 3, 11)), (_FRIDAY, _SATURDAY), False),
        (
            (_FRIDAY, date(2024, 3, 11)),
            (date(2024, 3, 12), date(2024, 3, 13)),
            True,
        ),
    ],
    ids=["blocked_day", "free_day", "blocked_endpoint", "free_range"],
)
def test_serde_unavailable_date_reverts_to_default(
    value: Any, sent: Any, accepted: bool
) -> None:
    """A date the browser should not have let choose gives the default."""
    kwargs = {"disabled_dates": ["saturday", "sunday"]}
    at = AppTest.from_function(_picker, args=(value,), kwargs=kwargs).run()
    at.date_input[0].set_value(sent).run()
    assert at.date_input[0].value == (sent if accepted else value)
    assert at.text[0].value == repr(sent if accepted else value)


def test_unavailable_url_value_gives_the_default() -> None:
    kwargs = {"disabled_dates": "saturday", "bind": "query-params"}
    at = AppTest.from_function(_picker, args=(_FRIDAY,), kwargs=kwargs)
    at.query_params["day"] = "2024-03-09"
    at.run()
    assert at.date_input[0].value == _FRIDAY
    assert "day" not in at.query_params


def test_out_of_bounds_url_value_is_cleared() -> None:
    """The parameter goes with the value the session state holds."""

    def script() -> None:
        from datetime import date  # pylint: disable=reimported

        import blitnoi as st  # pylint: disable=reimported

        late = st.session_state.get("late", False)
        st.date_input(
            "day",
            date(2024, 7, 15),
            min_value=date(2024, 6 if late else 1, 1),
            key="day",
            bind="query-params",
        )

    at = AppTest.from_function(script)
    at.query_params["day"] = "2024-03-01"
    at.run()
    assert at.date_input[0].value == date(2024, 3, 1)
    assert at.query_params["day"] == "2024-03-01"
    at.session_state["late"] = True
    at.run()
    assert at.date_input[0].value == date(2024, 7, 15)
    assert "day" not in at.query_params


def test_a_form_and_a_validator_take_a_filter() -> None:
    """Blitnoï's form rules see the value the filter leaves."""

    def script() -> None:
        from datetime import date  # pylint: disable=reimported

        import blitnoi as st  # pylint: disable=reimported

        def early(value: date) -> str | None:
            st.session_state.seen = value
            return None if value.day < 20 else "Too late"

        with st.form("f"):
            st.date_input(
                "day",
                date(2024, 3, 8),
                key="day",
                disabled_dates="saturday",
                validator=early,
            )
            st.session_state.sent = st.form_submit_button("Send")

    at = AppTest.from_function(script).run()
    at.date_input[0].set_value(date(2024, 3, 9))
    at.button[0].click().run()
    assert not at.exception
    assert at.session_state.seen == _FRIDAY
    assert at.session_state.sent is True
    at.date_input[0].set_value(date(2024, 3, 21))
    at.button[0].click().run()
    assert at.session_state.seen == date(2024, 3, 21)
    assert at.session_state.sent is False
