# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`st.echarts_chart` as of Streamlit 1.68: dataframes of `dataset.source`
sent as Arrow, selections through `on_select`, and the errors and warnings
that name what an option cannot carry."""

import hashlib
import json
import math
import os
import subprocess
import sys
import textwrap

import pandas as pd
import pyarrow as pa
import pytest

import blitnoi.typing
from blitnoi import _echarts_chart
from blitnoi._echarts_chart import (
    EChartsSelectionState,
    EChartsState,
    _EChartsChartSelectionSerde,
    _normalize_spec,
    _serialize_option,
)
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitDataframeConversionError,
)
from blitnoi.testing.v1 import AppTest

HEADER = "import blitnoi as st\nimport pandas as pd\n"
BARS = {
    "xAxis": {"type": "category", "data": ["A", "B"]},
    "yAxis": {"type": "value"},
    "series": [{"type": "bar", "data": [1, 2], "selectedMode": "multiple"}],
}


def run(body):
    at = AppTest.from_string(HEADER + f"BARS = {BARS!r}\n" + body).run()
    assert not at.exception, at.exception
    return at


def charts(at):
    return [element.proto for element in at.get("echarts_chart")]


@pytest.fixture
def warnings(monkeypatch):
    logged = []
    monkeypatch.setattr(
        _echarts_chart._LOGGER,
        "warning",
        lambda message, *args, **_: logged.append(message % args),
    )
    return logged


def test_dataframe_source_is_sent_as_a_named_arrow_dataset():
    option, datasets = _normalize_spec(
        {"dataset": {"source": pd.DataFrame({"x": ["a", "b"], "y": [1.5, None]})}}
    )
    # pylint: disable-next=unbalanced-dict-unpacking
    [(name, data)] = datasets.items()
    assert name == hashlib.blake2b(data, digest_size=16).hexdigest()
    assert option == {"dataset": {"source": {"name": name}}}
    table = pa.ipc.open_stream(data).read_all()
    assert table.column("y").to_pylist() == [1.5, None]


def test_identical_frames_share_one_dataset_in_walk_order():
    frames = [pd.DataFrame({"v": [i]}) for i in range(3)]
    option, datasets = _normalize_spec(
        {
            "dataset": [{"source": frames[0]}, {"source": frames[0].copy()}],
            "baseOption": {"dataset": {"source": frames[1]}},
            "options": [{"dataset": {"source": frames[2]}}],
        }
    )
    names = list(datasets)
    assert len(names) == 3
    assert [entry["source"]["name"] for entry in option["dataset"]] == [names[0]] * 2
    assert option["baseOption"]["dataset"]["source"]["name"] == names[1]
    assert option["options"][0]["dataset"]["source"]["name"] == names[2]


def test_inline_sources_and_json_add_no_dataset():
    for spec in (
        {"dataset": {"source": [["a", 1]]}},
        {"dataset": {"source": {"x": ["a"]}}},
        json.dumps({"dataset": {"source": [["a", 1]]}}),
    ):
        assert _normalize_spec(spec)[1] == {}


def test_the_caller_s_option_is_left_alone():
    frame = pd.DataFrame({"a": [1]})
    original = {"dataset": {"source": frame}}
    _normalize_spec(original)
    assert original["dataset"]["source"] is frame


def test_proto_carries_datasets_and_no_dimensions():
    at = run(
        "df = pd.DataFrame({'x': ['a'], 'y': [1]})\n"
        "st.echarts_chart({'dataset': {'source': df}, 'series': [{'type': 'bar'}]})\n"
    )
    [proto] = charts(at)
    spec = json.loads(proto.spec)
    [dataset] = proto.datasets
    assert dataset.has_name
    assert spec["dataset"] == {"source": {"name": dataset.name}}
    assert dataset.data.data
    assert not proto.selection_activated
    assert proto.id == ""


def test_duplicate_columns_raise_the_arrow_error():
    with pytest.raises(StreamlitDataframeConversionError) as error:
        _normalize_spec(
            {"dataset": {"source": pd.DataFrame([[1, 2]], columns=["a", "a"])}}
        )
    assert error.value.error_id == "echarts-dataset-not-arrow-serializable"
    assert "Duplicate column names found" in str(error.value)


@pytest.mark.parametrize(
    ("value", "named"),
    [
        (math.nan, "`series[0].data[0]` is `NaN`."),
        (pd.NaT, "is a `pandas.NaTType`. Use `None` for missing values."),
        (len, "Use an ECharts string template"),
        (pd.DataFrame({"a": [1]}), "Only `dataset.source` accepts dataframes"),
    ],
)
def test_serialization_errors_name_the_value(value, named):
    with pytest.raises(StreamlitAPIException) as error:
        _serialize_option({"series": [{"data": [value]}]})
    assert error.value.error_id == "echarts-spec-not-json-serializable"
    assert named in str(error.value)


def _scalars():
    import datetime as dt
    from decimal import Decimal

    import numpy as np

    return [
        np.int64(3),
        np.float32(1.5),
        np.bool_(True),
        np.str_("text"),
        np.datetime64("2024-01-02T03:04:05.678912"),
        np.datetime64("2024-01-02"),
        np.timedelta64(1500, "ms"),
        pd.Timestamp("2024-01-01 12:30"),
        pd.Timestamp("2024-01-01 12:30", tz="Europe/Paris"),
        pd.Timedelta(minutes=2),
        dt.datetime(2024, 5, 6, 7, 8, 9, 123456),
        dt.datetime(2024, 5, 6, 7, 8, tzinfo=dt.timezone(dt.timedelta(hours=-5))),
        dt.date(2024, 5, 6),
        dt.time(7, 8, 9),
        dt.time(7, 8, 9, 500, tzinfo=dt.UTC),
        dt.timedelta(days=1, microseconds=1),
        Decimal("1.25"),
    ]


def test_scalars_are_converted_as_streamlit_converts_them():
    from streamlit.elements import echarts_chart as streamlit_echarts

    option = {"series": [{"data": _scalars()}], "yAxis": {"max": _scalars()[0]}}
    assert _serialize_option(option) == streamlit_echarts._serialize_option(option)


def _unconvertible():
    import numpy as np

    return [
        np.float32("nan"),
        np.datetime64("NaT", "ms"),
        np.timedelta64("NaT", "ms"),
        pd.NA,
        pd.NaT,
        np.array([1, 2]),
        np.longdouble(1.5),
        pd.Series([1]),
        object(),
        math.inf,
    ]


@pytest.mark.parametrize("index", range(len(_unconvertible())))
def test_unconvertible_values_raise_streamlits_errors(index):
    from streamlit.elements import echarts_chart as streamlit_echarts
    from streamlit.errors import StreamlitAPIException as StreamlitsException

    option = {"series": [{"data": [1, _unconvertible()[index]]}]}
    with pytest.raises(StreamlitAPIException) as error:
        _serialize_option(option)
    with pytest.raises(StreamlitsException) as expected:
        streamlit_echarts._serialize_option(option)
    assert str(error.value) == str(expected.value)


def test_circular_option_raises_the_generic_error():
    option: dict = {}
    option["self"] = option
    with pytest.raises(StreamlitAPIException) as error:
        _serialize_option(option)
    assert str(error.value).startswith(
        "The provided ECharts spec is not JSON-serializable. `st.echarts_chart`"
    )


def test_gl_components_of_1_67():
    with pytest.raises(StreamlitAPIException, match="`mapbox3D` component"):
        _normalize_spec({"mapbox3D": {}})


def test_value_formatters(warnings):
    _normalize_spec(
        {
            "tooltip": [{"valueFormatter": "dollar"}, {"valueFormatter": "%,d s"}],
            "series": [
                {"tooltip": {"valueFormatter": "{value} €"}},
                {"data": [{"tooltip": {"valueFormatter": "per item"}}]},
                {"tooltip": {"valueFormatter": "100%%"}},
            ],
        }
    )
    assert len(warnings) == 2
    assert "'{value} €', which is not a number format" in warnings[0]
    assert "'100%%'" in warnings[1]


@pytest.mark.parametrize(
    ("spec", "formatter"),
    [
        ({"yAxis": {"axisLabel": {"formatter": "%q"}}}, "%q"),
        ({"xAxis": [{}, {"axisLabel": {"formatter": "100%"}}]}, "100%"),
        ({"xAxis": {"axisPointer": {"label": {"formatter": "%q"}}}}, "%q"),
        ({"series": [{"type": "bar", "label": {"formatter": "%.2q"}}]}, "%.2q"),
        ({"series": {"type": "line", "endLabel": {"formatter": "%q"}}}, "%q"),
        ({"baseOption": {"radiusAxis": {"axisLabel": {"formatter": "%q"}}}}, "%q"),
        (
            {"media": [{"option": {"yAxis": {"axisLabel": {"formatter": "%q"}}}}]},
            "%q",
        ),
    ],
)
def test_malformed_label_number_formats_are_logged(warnings, spec, formatter):
    option, _ = _normalize_spec(spec)
    assert len(warnings) == 1
    assert f"label `formatter` of {formatter!r}" in warnings[0]
    assert "neither a number format nor an ECharts template" in warnings[0]
    # The option goes to the browser unchanged.
    assert option == spec


@pytest.mark.parametrize(
    "formatter",
    ["percent", "%,.0f", "%.1f%%", "{value}%", "{value} %", "", None, 42, "km"],
)
def test_label_number_formats_and_templates_are_not_logged(warnings, formatter):
    _normalize_spec(
        {
            "xAxis": {"type": "category", "axisLabel": {"formatter": formatter}},
            "yAxis": {"type": "value", "axisLabel": {"formatter": formatter}},
            "series": [
                {
                    "type": "bar",
                    "label": {"formatter": formatter},
                    # The labels of data items are not read, as in the browser.
                    "data": [{"value": 1, "label": {"formatter": "%q"}}],
                }
            ],
        }
    )
    assert warnings == []


@pytest.mark.parametrize("on_select", ["'bad'", "None", "['rerun']"])
def test_invalid_on_select(on_select):
    at = AppTest.from_string(
        HEADER + f"st.echarts_chart({{}}, on_select={on_select})"
    ).run()
    [exception] = at.exception
    assert exception.message == (
        "Invalid `on_select` value. Supported values: 'rerun', 'ignore', "
        "a callback function."
    )


def test_on_select_returns_the_empty_state_and_registers_a_widget():
    at = run(
        "event = st.echarts_chart(BARS, on_select='rerun', key='sel')\n"
        "st.text(type(event).__name__)\n"
        "st.text(repr(st.session_state.sel))\n"
        "st.text(type(event.selection).__name__)\n"
        "out = st.echarts_chart(BARS)\n"
        "st.text(type(out).__name__)\n"
    )
    assert [t.value for t in at.text] == [
        "EChartsState",
        "{'selection': {'selected': [], 'areas': []}}",
        "EChartsSelectionState",
        "DeltaGenerator",
    ]
    widget, display = charts(at)
    assert widget.selection_activated
    assert widget.id.endswith("-sel")
    assert widget.form_id == ""
    assert not display.selection_activated
    assert display.id == ""


def test_inside_form():
    at = run(
        "with st.form('f'):\n"
        "    st.echarts_chart(BARS, on_select='rerun')\n"
        "    st.form_submit_button()\n"
    )
    [proto] = charts(at)
    assert proto.form_id == "f"
    at = AppTest.from_string(
        HEADER + "st.form('g').echarts_chart({}, on_select=lambda: None)\n"
    ).run()
    assert at.exception[0].message.startswith("Within a form, callbacks can only")


def test_ids():
    at = run(
        "st.echarts_chart(BARS, key='a')\n"
        "st.echarts_chart({**BARS, 'title': {'text': 'x'}}, key='b', renderer='svg')\n"
        "st.echarts_chart(BARS, on_select='rerun')\n"
        "st.echarts_chart(BARS, on_select='rerun', renderer='svg')\n"
    )
    keyed, keyed_other, widget, widget_svg = charts(at)
    assert keyed.id.endswith("-a")
    assert not keyed.selection_activated
    assert keyed_other.id.endswith("-b")
    assert widget.id.endswith("-None")
    assert widget.id != widget_svg.id


def test_keyed_id_follows_on_select_but_not_the_data(tmp_path):
    # One path for every run, since the ID hashes the script's.
    app = tmp_path / "app.py"

    def chart_id(body):
        app.write_text(HEADER + f"BARS = {BARS!r}\n" + body, encoding="utf-8")
        return charts(AppTest.from_file(str(app)).run())[0].id

    plain = chart_id("st.echarts_chart(BARS, key='k')")
    assert plain == chart_id("st.echarts_chart({'series': []}, key='k', theme=None)")
    selecting = chart_id("st.echarts_chart(BARS, key='k', on_select='rerun')")
    assert selecting != plain
    assert selecting == chart_id(
        "st.echarts_chart({'series': [], 'brush': {}}, key='k', on_select='rerun')"
    )


def test_selection_warning(warnings):
    run(
        "st.echarts_chart({'series': [{'selectedMode': False}]}, on_select='rerun')\n"
        "st.echarts_chart({'legend': {'selectedMode': True}}, on_select='rerun')\n"
        "st.echarts_chart({'toolbox': [{'feature': {'brush': {}}}]}, on_select='rerun')\n"
        "st.echarts_chart(BARS, on_select='rerun')\n"
        "st.echarts_chart({})\n"
    )
    assert len(warnings) == 2
    assert all("doesn't enable any" in message for message in warnings)


def test_serde():
    serde = _EChartsChartSelectionSerde()
    empty = serde.deserialize(None)
    assert empty == {"selection": {"selected": [], "areas": []}}
    assert serde.deserialize('{"selection": {"areas": []}}').selection.selected == []
    state = {
        "selection": {
            "selected": [
                {
                    "series_index": 0,
                    "series_id": None,
                    "series_name": None,
                    "data_type": "main",
                    "data_indices": [1, 2],
                }
            ],
            "areas": [
                {
                    "brush_index": 0,
                    "brush_type": "rect",
                    "coord_range": [[0, 1], [2, 3]],
                }
            ],
        }
    }
    value = serde.deserialize(json.dumps(state))
    assert isinstance(value, EChartsState)
    assert isinstance(value["selection"], EChartsSelectionState)
    assert value.selection is value["selection"]
    assert value.selection.selected[0]["data_indices"] == [1, 2]
    assert json.loads(serde.serialize(value)) == state
    with pytest.raises(TypeError):
        value["selection"] = {}
    with pytest.raises(TypeError):
        value.selection["areas"] = []


def test_typing():
    assert blitnoi.typing.EChartsState is EChartsState


_PARITY_APP = textwrap.dedent(
    """
    import importlib, os
    import numpy as np, pandas as pd, pyarrow as pa
    st = importlib.import_module(os.environ["MODULE"])
    bars = {"xAxis": {"type": "category", "data": ["A", "B"]},
            "series": [{"type": "bar", "data": [1, 2], "selectedMode": "single"}]}
    df = pd.DataFrame({"x": ["a", "b"], "y": [1.5, None],
                       "t": pd.date_range("2024-01-01", periods=2),
                       "n": pd.array([1, None], dtype="Int64"), "m": [1, "a"]})
    idx = pd.DataFrame({"v": [1, 2]}, index=pd.Index(["a", "b"], name="k"))
    st.echarts_chart(bars)
    st.echarts_chart(bars, key="k1", width="content")
    st.echarts_chart(bars, on_select="rerun")
    st.echarts_chart(bars, on_select="rerun", key="sel")
    st.echarts_chart({"dataset": [{"source": df}, {"source": df.style}],
                      "options": [{"dataset": {"source": idx}}],
                      "series": [{"type": "line"}]},
                     on_select=lambda: None, key="cb", renderer="svg", alt="A")
    st.echarts_chart({"dataset": {"source": pa.table({"a": [1]})}}, theme=None)
    st.echarts_chart({"dataset": {"source": np.array([[1, 2]])}}, on_select="rerun")
    with st.form("f"):
        st.echarts_chart(bars, on_select="rerun")
        st.form_submit_button()
    """
)
_PARITY_RUNNER = textwrap.dedent(
    """
    import os, sys
    module = os.environ["MODULE"]
    AppTest = __import__(module + ".testing.v1", fromlist=["AppTest"]).AppTest
    at = AppTest.from_file(sys.argv[1]).run()
    assert not at.exception, at.exception
    for element in at.get("echarts_chart"):
        sys.stdout.buffer.write(element.proto.SerializeToString().hex().encode() + b"\\n")
    """
)


def test_protos_match_streamlit_s(tmp_path):
    """Both `AppTest`s run the same file, so that the IDs, which hash the
    script's path, compare too."""
    pytest.importorskip("streamlit.testing.v1")
    app = tmp_path / "app.py"
    app.write_text(_PARITY_APP, encoding="utf-8")

    def protos(module):
        result = subprocess.run(
            [sys.executable, "-c", _PARITY_RUNNER, str(app)],
            env={**os.environ, "MODULE": module},
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr.decode()
        return result.stdout.split()

    expected = protos("streamlit")
    assert len(expected) == 8
    assert protos("blitnoi") == expected
