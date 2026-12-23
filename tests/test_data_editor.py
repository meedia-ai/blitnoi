# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The data editor's edits, in-process."""

import re

import pandas as pd
import pytest

from blitnoi._data_editor import (
    _apply_dataframe_edits,
    _parse_value,
    _to_data_format,
)


def test_values_become_the_column_kind():
    assert _parse_value("3", "integer") == 3
    assert _parse_value(1, "string") == "1"
    assert _parse_value("x", "list") == ["x"]
    assert _parse_value("2024-01-02", "date") == pd.Timestamp("2024-01-02").date()
    assert _parse_value("nope", "integer") is None


def test_edits_apply_in_order():
    df = pd.DataFrame({"a": [1, 2, 3]})
    schema = {"_index": "integer", "a": "integer"}

    # Deletions give a new frame (Streamlit 1.67): the result is returned.
    df = _apply_dataframe_edits(
        df,
        {"edited_rows": {0: {"a": 10}}, "deleted_rows": [1], "added_rows": [{"a": 4}]},
        schema,
    )

    assert df["a"].tolist() == [10, 3, 4]
    assert df.index.tolist() == [0, 2, 3]


def test_data_goes_back_in_its_format():
    df = pd.DataFrame({"value": [1, None]})

    assert _to_data_format(df, "LIST_OF_VALUES") == [1.0, None]
    assert _to_data_format(df, "TUPLE_OF_VALUES") == (1.0, None)


@pytest.mark.parametrize(("level", "traceback"), [("INFO", False), ("DEBUG", True)])
def test_the_editor_retry_logs_its_traceback_at_debug_only(caplog, level, traceback):
    import logging

    from blitnoi import _data_editor
    from blitnoi.testing.v1 import AppTest

    def script():
        import pandas as pd  # pylint: disable=reimported

        import blitnoi as st

        st.data_editor(pd.DataFrame({"col1": pd.Series([[2**70], [1]])}))

    with caplog.at_level(getattr(logging, level), logger=_data_editor._LOGGER.name):
        AppTest.from_function(script).run()

    [record] = [
        r for r in caplog.records if "is not Arrow-compatible" in r.getMessage()
    ]
    assert record.levelname == "INFO"
    # pyarrow's words, which differ where a C long is 32 bits.
    assert re.search(r"too (large|big) to convert", record.getMessage())
    assert bool(record.exc_info) is traceback
