# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Cell tooltips, a Blitnoï extension (docs/specs/speci_issue_7564.md):
`tooltip_field` on every column of `st.column_config`, the position of its
column that `st.dataframe` and `st.data_editor` send, and the configs that
stay Streamlit's without it."""

import inspect
import json

import pytest

from blitnoi import column_config
from blitnoi.testing.v1 import AppTest


def test_every_column_takes_tooltip_field_last_and_keyword_only():
    for name in column_config.__all__:
        *_, added = inspect.signature(getattr(column_config, name)).parameters.values()
        assert (added.name, added.kind, added.default) == (
            "tooltip_field",
            inspect.Parameter.KEYWORD_ONLY,
            None,
        ), name
        assert "tooltip_field : str or None" in (
            getattr(column_config, name).__doc__ or ""
        )


def test_the_config_holds_it_only_when_given():
    assert "tooltip_field" not in column_config.TextColumn("Car")
    assert column_config.TextColumn("Car", tooltip_field="Notes")["tooltip_field"] == (
        "Notes"
    )
    button = column_config.ButtonColumn("Go", key="go", tooltip_field="Notes")
    assert button.config["tooltip_field"] == "Notes"


def columns_of(at, index=0):
    return json.loads(at.dataframe[index].proto.columns)


def run(tmp_path, source):
    path = tmp_path / "app.py"
    path.write_text(
        "import pandas as pd\nimport pyarrow as pa\nimport blitnoi as st\n" + source,
        encoding="utf-8",
    )
    return AppTest.from_file(str(path)).run()


@pytest.mark.parametrize(
    ("data", "position"),
    [
        # A range index, which the browser counts as a column, then the data.
        ("pd.DataFrame({'Car': ['Zoe'], 'Notes': ['n'], 'More': ['m']})", 2),
        # Two levels of index.
        (
            (
                "pd.DataFrame({'Car': ['Zoe'], 'Notes': ['n'], 'More': ['m']})"
                ".set_index(['Car', 'More'])"
            ),
            2,
        ),
        # An Arrow table without pandas' metadata has no index column.
        ("pa.table({'Car': ['Zoe'], 'Notes': ['n']})", 1),
    ],
)
def test_the_browser_gets_the_position_of_the_column(tmp_path, data, position):
    at = run(
        tmp_path,
        f"st.dataframe({data}, column_config={{"
        "'Car': st.column_config.Column(tooltip_field='Notes'),"
        "'Notes': None})\n",
    )

    columns = columns_of(at)
    assert columns["Car"] == {"blitnoi_tooltip": position}
    assert columns["Notes"] == {"hidden": True}


def test_the_data_editor_gets_it_too(tmp_path):
    at = run(
        tmp_path,
        "st.data_editor(pd.DataFrame({'Car': ['Zoe'], 'Notes': ['n']}),"
        " column_config={'Car': st.column_config.TextColumn(tooltip_field='Notes')})\n",
    )

    assert columns_of(at)["Car"]["blitnoi_tooltip"] == 2
    assert "tooltip_field" not in columns_of(at)["Car"]


def test_without_tooltip_field_the_columns_are_streamlit_s(tmp_path):
    at = run(
        tmp_path,
        "st.dataframe(pd.DataFrame({'Car': ['Zoe']}),"
        " column_config={'Car': st.column_config.TextColumn('Model')})\n",
    )

    assert at.dataframe[0].proto.columns == (
        '{"Car": {"label": "Model", "type_config": {"type": "text"}}}'
    )


def test_an_unknown_column_is_refused(tmp_path):
    at = run(
        tmp_path,
        "st.dataframe(pd.DataFrame({'Car': ['Zoe']}),"
        " column_config={'Car': st.column_config.Column(tooltip_field='Notes')})\n",
    )

    assert at.exception[0].message == (
        "The `tooltip_field` of the column `Car`, `Notes`, is not a column of the data."
    )


def test_tooltips_need_every_row(tmp_path):
    at = run(
        tmp_path,
        "st.dataframe(pd.DataFrame({'Car': ['Zoe'], 'Notes': ['n']}), lazy=True,"
        " column_config={'Car': st.column_config.Column(tooltip_field='Notes')})\n",
    )

    assert at.exception[0].message.startswith(
        "`lazy=True` is not supported with `tooltip_field`."
    )
