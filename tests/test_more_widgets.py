# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Link and menu buttons, feedback, pagination, datetime inputs and
recorders, in-process."""

from datetime import date, datetime, time

import pytest

from blitnoi._media_inputs import _RecordingSerde
from blitnoi._time_widgets import _datetime_string, _datetime_values, _to_datetime
from blitnoi.errors import StreamlitAPIException, StreamlitInvalidMinMaxError


def test_datetimes_come_from_what_datetime_input_takes():
    day, moment = date(2024, 3, 1), time(0, 0)

    assert _to_datetime("2024-05-17 13:45:59", day, moment) == datetime(
        2024, 5, 17, 13, 45
    )
    assert _to_datetime("2024/05/17 08:30", day, moment) == datetime(2024, 5, 17, 8, 30)
    assert _to_datetime(date(2024, 5, 17), day, time(23, 59)) == datetime(
        2024, 5, 17, 23, 59
    )
    assert _to_datetime(time(7, 15), day, moment) == datetime(2024, 3, 1, 7, 15)
    assert _datetime_string(datetime(2024, 5, 17, 13, 45, 30)) == "2024-05-17T13:45"


def test_bounds_default_to_ten_years_around_the_value():
    value, low, high = _datetime_values(date(2020, 2, 29), None, None)

    assert value == datetime(2020, 2, 29)
    assert low == datetime(2010, 2, 28)
    assert high == datetime(2030, 2, 28, 23, 59)
    with pytest.raises(StreamlitInvalidMinMaxError):
        _datetime_values(None, datetime(2025, 1, 1), datetime(2024, 1, 1))


def test_sub_minute_steps_keep_seconds_as_streamlit_1_68_does():
    value, _, high = _datetime_values(
        datetime(2024, 5, 10, 13, 47, 30, 5),
        None,
        date(2024, 12, 31),
        keep_seconds=True,
    )

    assert value == datetime(2024, 5, 10, 13, 47, 30)
    assert high == datetime(2024, 12, 31, 23, 59, 59)
    assert _datetime_string(high, keep_seconds=True) == "2024-12-31T23:59:59"
    assert _datetime_values(value, None, None, keep_seconds=True)[2] == datetime(
        2034, 5, 10, 23, 59, 59
    )
    assert _to_datetime("2024-05-17 13:45:59", date.today(), time(0)) == datetime(
        2024, 5, 17, 13, 45
    )


def test_apptest_sets_a_datetime_with_seconds_for_a_sub_minute_step():
    from blitnoi.testing.v1 import AppTest

    def script():
        from datetime import datetime  # pylint: disable=reimported

        import blitnoi as st

        st.datetime_input("When", value=datetime(2024, 5, 10, 13, 47), step=30)

    at = AppTest.from_function(script).run()
    assert at.datetime_input[0].proto.max.endswith("T23:59:59")
    assert at.datetime_input[0].value == datetime(2024, 5, 10, 13, 47, 0)
    at.datetime_input[0].set_value(datetime(2024, 5, 10, 13, 47, 30)).run()
    assert at.datetime_input[0].value == datetime(2024, 5, 10, 13, 47, 30)


def test_recordings_must_have_their_extension():
    class File:
        name = "voice.mp3"
        file_id = "1"

    serde = _RecordingSerde(".wav")

    assert serde.deserialize(None) is None
    assert serde.serialize(None) == []
    from blitnoi._files import enforce_filename_restriction

    with pytest.raises(StreamlitAPIException):
        enforce_filename_restriction(File.name, [".wav"])
