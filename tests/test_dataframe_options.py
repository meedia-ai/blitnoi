# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Reading widget choices preserves the caller's dataframe and value types."""

import pandas as pd
import pytest

from blitnoi._dataframe_util import to_list


@pytest.mark.parametrize(
    "values",
    [
        [1, 2, 3],
        pd.array([1, None, 3], dtype="Int64"),
        pd.Categorical(["a", "b", "a"]),
        pd.date_range("2026-01-01", periods=3, tz="UTC"),
    ],
)
def test_dataframe_options_are_an_independent_list_without_mutation(values):
    frame = pd.DataFrame({"choice": values, "unrelated": [10, 20, 30]})
    original = frame.copy(deep=True)
    choices = to_list(frame)
    assert choices == frame.iloc[:, 0].to_list()
    choices[0] = "replacement"
    pd.testing.assert_frame_equal(frame, original)


@pytest.mark.parametrize("frame", [pd.DataFrame(), pd.DataFrame(columns=["choice"])])
def test_empty_dataframe_options(frame):
    assert to_list(frame) == []
