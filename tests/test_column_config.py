# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""st.column_config gives the configs of Streamlit, key for key."""

import datetime

import pytest

streamlit_column_config = pytest.importorskip("streamlit.column_config")
from blitnoi import column_config  # noqa: E402

CALLS = [
    ("Column", ("Label",), {"width": "small", "help": "h", "pinned": True}),
    ("NumberColumn", (), {"format": "%d", "min_value": 0, "step": 2, "default": 1}),
    ("TextColumn", ("T",), {"max_chars": 3, "validate": "^a", "alignment": "center"}),
    ("LinkColumn", (), {"display_text": ":material/open_in_new:"}),
    ("LinkColumn", (), {"display_text": "Open"}),
    ("CheckboxColumn", (), {"default": True, "disabled": True}),
    ("SelectboxColumn", (), {"options": [1, 2], "format_func": lambda v: f"#{v}"}),
    ("SelectboxColumn", (), {"options": ["a"], "required": True}),
    ("BarChartColumn", (), {"y_min": 0, "y_max": 10, "color": "red"}),
    ("LineChartColumn", (), {"color": "#ff0000"}),
    ("AreaChartColumn", (), {"color": "auto-inverse"}),
    ("ImageColumn", ("I",), {"width": 100}),
    ("AudioColumn", (), {}),
    ("VideoColumn", (), {"alignment": "right"}),
    ("ListColumn", (), {"default": ("x", "y")}),
    (
        "MultiselectColumn",
        (),
        {
            "options": ["a", "b", "c"],
            "color": ["red", "blue"],
            "format_func": str.upper,
        },
    ),
    (
        "MultiselectColumn",
        (),
        {"options": ["a"], "color": "primary", "accept_new_options": True},
    ),
    (
        "DatetimeColumn",
        (),
        {
            "default": datetime.datetime(2024, 1, 2, 3, 4),
            "min_value": datetime.datetime(2024, 1, 1),
            "step": datetime.timedelta(minutes=5),
            "timezone": "UTC",
            "format": "distance",
        },
    ),
    ("TimeColumn", (), {"default": datetime.time(1, 2), "step": 60}),
    ("DateColumn", (), {"max_value": datetime.date(2025, 1, 1), "step": 1}),
    ("ProgressColumn", (), {"min_value": 0, "max_value": 100, "format": "percent"}),
    ("JsonColumn", (), {}),
    ("MarkdownColumn", (), {"default": "**x**"}),
    ("ButtonColumn", ("B",), {"type": "tertiary"}),
]


@pytest.mark.parametrize(("name", "args", "kwargs"), CALLS)
def test_configs_match_streamlit(name, args, kwargs):
    ours = getattr(column_config, name)(*args, **kwargs)
    theirs = getattr(streamlit_column_config, name)(*args, **kwargs)

    assert ours == theirs
    assert list(ours) == list(theirs)
    if "type_config" in ours:
        assert list(ours["type_config"]) == list(theirs["type_config"])


def test_button_columns_with_a_key_are_widgets():
    result = column_config.ButtonColumn("B", key="k", on_click=print)

    assert result.key == "k"
    assert result.config == streamlit_column_config.ButtonColumn("B")
