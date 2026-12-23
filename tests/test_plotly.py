# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""st.plotly_chart, run in-process."""

import json

import pytest

import blitnoi as bn
from blitnoi import _blitnoi, _plotly_chart

go = pytest.importorskip("plotly.graph_objects")
pio = pytest.importorskip("plotly.io")


@pytest.fixture
def charts(monkeypatch):
    """The charts built: their specs as dicts, and their other fields."""
    built = []
    build = _blitnoi.plotly_chart

    def record(spec, **fields):
        built.append((json.loads(spec), fields))
        return build(spec, **fields)

    monkeypatch.setattr(_blitnoi, "plotly_chart", record)
    return built


def test_streamlit_theme_is_the_default_template():
    assert pio.templates.default == "streamlit"
    assert go.Figure().layout.template.layout.colorway[0] == "#000001"


def test_content_sizes_come_from_the_figure(charts):
    figure = go.Figure(go.Bar(y=[1]), layout={"width": 500})

    bn.plotly_chart(figure, width="content", height="content")

    fields = charts[0][1]
    assert (fields["width"], fields["height"]) == (500, 450)
    assert fields["id"].startswith("$$ID-")
    assert fields["selection_mode"] == []


def test_selections_return_a_read_only_state(charts):
    state = bn.plotly_chart(
        go.Figure(go.Scatter(y=[1, 2])),
        on_select="rerun",
        selection_mode=["lasso", "points"],
    )

    assert state.selection.points == []
    with pytest.raises(TypeError):
        state.selection["box"] = []
    assert charts[0][1]["selection_mode"] == [0, 2]


def test_selection_states_come_from_the_browser():
    serde = _plotly_chart._PlotlyChartSelectionSerde()

    state = serde.deserialize(
        '{"selection": {"points": [{"x": 1}], "point_indices": [0]}}'
    )

    assert state.selection.points[0]["x"] == 1
    assert state.selection.point_indices == [0]


def test_write_shows_plotly_figures(charts):
    bn.write(go.Figure(go.Pie(values=[1, 2])))
    bn.write({"data": [go.Scatter(y=[1])]})

    assert [spec["data"][0]["type"] for spec, _ in charts] == ["pie", "scatter"]


def _in_fresh_interpreter(code: str) -> None:
    import subprocess
    import sys

    subprocess.run([sys.executable, "-c", code], check=True, timeout=120)


def test_the_theme_is_registered_once_plotly_is_imported():
    # Importing Blitnoï does not import Plotly; the theme comes with Plotly.
    _in_fresh_interpreter(
        "import sys\n"
        "import blitnoi\n"
        "assert 'plotly' not in sys.modules\n"
        "import plotly.express as px\n"
        "import plotly.io as pio\n"
        "assert pio.templates.default == 'streamlit', pio.templates.default\n"
        "assert not any(type(f).__name__ == '_PlotlyImportHook' for f in sys.meta_path)\n"
    )


def test_the_theme_is_registered_when_plotly_was_imported_first():
    _in_fresh_interpreter(
        "import plotly.io as pio\n"
        "import blitnoi\n"
        "assert pio.templates.default == 'streamlit', pio.templates.default\n"
    )


def test_looking_plotly_up_does_not_lose_the_theme():
    # A look at whether Plotly is installed is not an import.
    _in_fresh_interpreter(
        "import importlib.util, sys\n"
        "import blitnoi\n"
        "assert importlib.util.find_spec('plotly') is not None\n"
        "assert 'plotly' not in sys.modules\n"
        "import plotly.io as pio\n"
        "assert pio.templates.default == 'streamlit', pio.templates.default\n"
    )
