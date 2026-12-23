# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Vega-Lite charts, run in-process."""

import json

import pytest

import blitnoi as bn
from blitnoi import _blitnoi, _vega_charts
from blitnoi._color_util import to_css_color
from blitnoi.errors import StreamlitAPIException, StreamlitInvalidColorError

pd = pytest.importorskip("pandas")
alt = pytest.importorskip("altair")


@pytest.fixture
def charts(monkeypatch):
    """The specs of the charts built, as dicts."""
    built = []
    build = _blitnoi.vega_lite_chart

    def record(spec, **fields):
        built.append((json.loads(spec), fields))
        return build(spec, **fields)

    monkeypatch.setattr(_blitnoi, "vega_lite_chart", record)
    return built


def test_colors_become_css():
    assert to_css_color("#abc") == "#abc"
    assert to_css_color((255, 0, 0)) == "rgb(255, 0, 0)"
    assert to_css_color((1.0, 0.5, 0.0, 0.5)) == "rgba(255, 127, 0, 0.5)"
    with pytest.raises(StreamlitInvalidColorError):
        to_css_color("red")


def test_line_charts_melt_several_columns(charts):
    df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})

    bn.line_chart(df)

    spec, fields = charts[0]
    assert fields["data"] is None
    assert len(fields["datasets"]) == 1
    assert fields["width"] == "stretch"
    base = spec["layer"][0]
    assert base["encoding"]["y"]["field"] == "value -- streamlit-generated"
    assert base["encoding"]["color"]["title"] == " "
    assert spec["autosize"] == {"type": "fit", "contains": "padding"}


def test_bar_charts_sort_and_group(charts):
    df = pd.DataFrame({"k": ["x", "y"], "a": [1, 2], "b": [3, 4]})

    bn.bar_chart(df, x="k", y=["a", "b"], stack=False, sort=False)

    encoding = charts[0][0]["encoding"]
    assert encoding["x"]["sort"] is None
    assert encoding["xOffset"]["field"] == "color -- streamlit-generated"


def test_generated_names_are_stable(charts):
    df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
    chart = alt.Chart(df).mark_point().encode(x="a", y="b")

    bn.altair_chart(chart.add_params(alt.selection_point()))
    bn.altair_chart(chart.add_params(alt.selection_point()))

    first, second = (json.dumps(spec) for spec, _ in charts)
    assert first == second
    assert '"param_1"' in first


def test_selections_return_a_read_only_state(charts):
    df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
    chart = alt.Chart(df).mark_point().encode(x="a", y="b")

    state = bn.altair_chart(
        chart.add_params(alt.selection_point(name="pick")), on_select="rerun"
    )

    assert state == {"selection": {"pick": {}}}
    assert state.selection.pick == {}
    with pytest.raises(TypeError):
        state["selection"] = {}
    assert charts[0][1]["selection_mode"] == ["pick"]


def test_selection_states_come_from_the_browser():
    serde = _vega_charts._VegaLiteStateSerde(["pick"])

    state = serde.deserialize('{"selection": {"pick": {"a": [1]}}}')

    assert state.selection.pick.a == [1]
    assert json.loads(serde.serialize(state)) == {"selection": {"pick": {"a": [1]}}}


def test_selections_need_selection_parameters():
    df = pd.DataFrame({"a": [1]})

    with pytest.raises(StreamlitAPIException, match="does not have any selections"):
        bn.altair_chart(alt.Chart(df).mark_point(), on_select="rerun")


def test_write_shows_altair_charts(charts):
    df = pd.DataFrame({"a": [1]})

    bn.write(alt.Chart(df).mark_point().encode(x="a"))

    assert charts[0][0]["mark"] == {"type": "point"}


def _count_validations(monkeypatch):
    from altair.utils import schemapi

    calls = []
    validate = schemapi.SchemaBase.__dict__["validate"].__func__

    def counting(cls, instance, schema=None):
        calls.append(cls)
        return validate(cls, instance, schema)

    monkeypatch.setattr(schemapi.SchemaBase, "validate", classmethod(counting))
    return calls


def test_charts_of_the_same_shape_are_validated_once(charts, monkeypatch):
    monkeypatch.setattr(_vega_charts, "_validated_specs", {})
    monkeypatch.setattr(_vega_charts, "_spec_templates", {})
    calls = _count_validations(monkeypatch)

    def whole_specs():
        # Not the parts Altair checks as the chart is built.
        return [cls for cls in calls if cls.__name__ in {"Chart", "LayerChart"}]

    bn.line_chart(pd.DataFrame({"a": [1, 2], "b": [3, 4]}))
    first = len(whole_specs())
    bn.line_chart(pd.DataFrame({"a": [5, 6, 7], "b": [8, 9, 10]}))

    assert first > 0
    assert len(whole_specs()) == first
    first_spec, second_spec = charts[0][0], charts[1][0]
    assert first_spec.keys() == second_spec.keys()


def test_remembered_specs_are_the_validated_ones(monkeypatch):
    chart = alt.Chart(pd.DataFrame({"x": [1, 2]})).mark_line().encode(x="x")
    monkeypatch.setattr(_vega_charts, "_validated_specs", {})
    validated = _vega_charts._convert_altair_to_vega_lite_spec(chart)

    remembered = _vega_charts._convert_altair_to_vega_lite_spec(chart)

    assert json.dumps(remembered, sort_keys=True, default=repr) == json.dumps(
        validated, sort_keys=True, default=repr
    )


def test_invalid_charts_raise_every_time(monkeypatch):
    from altair.utils.schemapi import SchemaValidationError

    monkeypatch.setattr(_vega_charts, "_validated_specs", {})
    chart = alt.Chart(pd.DataFrame({"x": [1, 2]})).mark_line()
    object.__setattr__(chart, "_kwds", {**chart._kwds, "width": "wide"})

    for _ in range(2):
        with pytest.raises(SchemaValidationError):
            _vega_charts._convert_altair_to_vega_lite_spec(chart)
    assert _vega_charts._validated_specs == {}


def test_generated_names_do_not_change_the_shape():
    spec = {
        "data": {"name": "0123456789abcdef0123456789abcdef"},
        "params": [{"name": "param_7", "select": "point", "views": ["view_ab12_0"]}],
        "transform": [{"filter": {"param": "param_7"}}],
    }
    other = {
        "data": {"name": "fedcba9876543210fedcba9876543210"},
        "params": [{"name": "param_12", "select": "point", "views": ["view_cd34_0"]}],
        "transform": [{"filter": {"param": "param_12"}}],
    }

    assert _vega_charts._validation_key(spec) == _vega_charts._validation_key(other)
    assert _vega_charts._validation_key(spec) != _vega_charts._validation_key(
        {**spec, "mark": "line"}
    )


def _count_builds(monkeypatch):
    """The Altair charts built, which the remembered specs save."""
    monkeypatch.setattr(_vega_charts, "_spec_templates", {})
    built = []
    build = _vega_charts.build_chart

    def counting(prepared):
        built.append(prepared)
        return build(prepared)

    monkeypatch.setattr(_vega_charts, "build_chart", counting)
    return built


def _altair_spec(chart_type, data, **kwargs):
    """The spec Altair builds, as a comparable string."""
    from blitnoi._built_in_charts import generate_chart

    spec = _vega_charts._convert_altair_to_vega_lite_spec(
        generate_chart(chart_type, data, **kwargs)
    )
    datasets = spec.pop("datasets")
    stable = _vega_charts._stabilize_vega_json_spec(json.dumps(spec))
    return json.dumps(
        {**json.loads(stable), "datasets": datasets}, sort_keys=True, default=repr
    )


def test_charts_of_the_same_shape_come_from_one_altair_chart(charts, monkeypatch):
    from blitnoi._built_in_charts import ChartType

    built = _count_builds(monkeypatch)
    first = pd.DataFrame({"a": [1, 2, 3], "b": [3.0, 4.0, 5.0], "c": list("xyx")})
    second = pd.DataFrame(
        {"a": [4, 5, 6, 7], "b": [1.5, 2.5, 3.5, 4.5], "c": list("yyxz")}
    )

    bn.line_chart(first, x="a", y="b", color="c")
    bn.line_chart(second, x="a", y="b", color="c")
    bn.scatter_chart(first, x="a", y="b", size="b")
    bn.scatter_chart(second, x="a", y="b", size="b")

    assert len(built) == 2
    assert len(_vega_charts._spec_templates) == 2
    for index, (chart_type, kwargs) in enumerate(
        [
            (
                ChartType.LINE,
                {"x_from_user": "a", "y_from_user": "b", "color_from_user": "c"},
            ),
            (
                ChartType.SCATTER,
                {"x_from_user": "a", "y_from_user": "b", "size_from_user": "b"},
            ),
        ]
    ):
        spec, fields = charts[2 * index + 1]
        spec = {**spec, "datasets": dict(fields["datasets"])}
        del spec["autosize"]
        assert json.dumps(spec, sort_keys=True, default=repr) == _altair_spec(
            chart_type, second, **kwargs
        )


def test_layered_views_are_numbered_as_streamlit_1_67_numbers_them(charts, monkeypatch):
    built = _count_builds(monkeypatch)
    first = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
    second = pd.DataFrame({"a": [1, 2], "b": [5, 6]})

    bn.line_chart(first, x="a", y="b")
    bn.line_chart(second, x="a", y="b")
    bn.line_chart(first, x="a", y="b")

    assert len(built) == 1
    names = [
        [view for param in spec["params"] for view in param["views"]]
        for spec, _ in charts
    ]
    # Since 1.67, Altair 6's hashed view names are numbered too, whatever
    # the data: every chart of this shape names its views alike.
    assert names[0] == names[1] == names[2] == ["view_2", "view_1"]


def test_charts_of_another_shape_build_their_own_altair_chart(charts, monkeypatch):
    built = _count_builds(monkeypatch)

    bn.bar_chart(pd.DataFrame({"a": [1, 2], "b": [3, 4]}))
    bn.bar_chart(pd.DataFrame({"a": [1.5, 2.5], "b": [3, 4]}))
    bn.bar_chart(pd.DataFrame({"a": ["x", "y"], "b": [3, 4]}))
    bn.bar_chart(pd.DataFrame({"a": ["x", "y"], "b": [3, 4]}), x="a")
    bn.bar_chart(pd.DataFrame({"a": ["x", "y"], "b": [3, 4]}), x="a", horizontal=True)
    bn.bar_chart(pd.DataFrame({"a": ["x", "y"], "b": [3, 4]}), x="a", x_label="A")
    bn.bar_chart(pd.DataFrame({"a": ["x", "y"], "b": [3, 4]}), x="a", color="#ff0000")
    bn.bar_chart(pd.DataFrame({"a": ["x", "y"], "b": [3, 4]}), x="a", color="#00ff00")

    assert len(built) == len(charts) == 8
    specs = [json.dumps(spec, sort_keys=True) for spec, _ in charts]
    assert len(set(specs)) == 8


def test_color_columns_shape_their_charts(charts, monkeypatch):
    built = _count_builds(monkeypatch)
    colors = pd.DataFrame({"a": [1, 2], "b": [3, 4], "c": ["#ff0000", "#0000ff"]})
    other_colors = pd.DataFrame({"a": [1, 2], "b": [3, 4], "c": ["#00ff00", "#0000ff"]})

    bn.scatter_chart(colors, x="a", y="b", color="c")
    bn.scatter_chart(other_colors, x="a", y="b", color="c")
    bn.scatter_chart(colors, x="a", y="b", color="c")

    assert len(built) == 2
    ranges = [spec["encoding"]["color"]["scale"]["range"] for spec, _ in charts]
    assert ranges == [
        ["#ff0000", "#0000ff"],
        ["#00ff00", "#0000ff"],
        ["#ff0000", "#0000ff"],
    ]


def _frames():
    """Frames whose texts differ in the ways pandas shows."""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(0)
    frames = [
        pd.DataFrame(),
        pd.DataFrame({"x": [0.0, -0.0, np.nan, 1e12, 1 / 3]}),
        pd.DataFrame({"x": ["a", None, np.nan, 1, "1"]}, dtype=object),
        pd.DataFrame({"x": [None, "b"]}, dtype=object),
        pd.DataFrame({"x": [np.nan, "b"]}, dtype=object),
        pd.DataFrame(
            {"x": pd.array([1, None, 3], dtype="Int64"), "y": [True, False, True]}
        ),
        pd.DataFrame(
            {
                "when": pd.date_range(
                    "2024-01-01", periods=70, freq="h", tz="Europe/Paris"
                )
            }
        ),
        pd.DataFrame({"c": pd.Categorical(["b", "a", "b"], categories=["b", "a"])}),
        pd.DataFrame(rng.random((61, 3)), columns=["a", "b", "c"]),
        pd.DataFrame(rng.random((60, 3)), columns=["a", "b", "c"]),
        pd.DataFrame(rng.random((5, 30))),
        pd.DataFrame(
            {"v": range(4)},
            index=pd.MultiIndex.from_product([["x", "y"], [1, 2]], names=["k", "n"]),
        ),
        pd.DataFrame(
            [[1, 2]], columns=pd.MultiIndex.from_tuples([("a", "b"), ("a", "c")])
        ),
        pd.DataFrame({"long": ["w" * 80, "short"]}),
        # Does not pickle: not remembered.
        pd.DataFrame({"f": [lambda: 1, 2]}),
    ]
    big = pd.DataFrame({"x": range(2000), "y": rng.random(2000)})
    frames += [big, big.assign(y=big.y + 1)]
    return frames


def test_frame_texts_are_those_str_gives(monkeypatch):
    monkeypatch.setattr(_vega_charts, "_frame_texts", {})
    monkeypatch.setattr(_vega_charts, "_frame_texts_checked", False)
    frames = _frames()
    for _ in range(2):
        for number, frame in enumerate(frames):
            assert _vega_charts._frame_text(frame) == str(frame), number
    assert _vega_charts._frame_texts, "texts are remembered"


def test_frame_texts_follow_pandas_options(monkeypatch):
    import pandas as pd

    monkeypatch.setattr(_vega_charts, "_frame_texts", {})
    frame = pd.DataFrame({"x": [1 / 3, 2 / 3]})
    assert _vega_charts._frame_text(frame) == str(frame)
    for option, value in (
        ("display.precision", 2),
        ("display.float_format", "{:.1f}".format),
        ("display.max_rows", 1),
        ("display.show_dimensions", True),
    ):
        with pd.option_context(option, value):
            assert _vega_charts._frame_text(frame) == str(frame), option
    assert _vega_charts._frame_text(frame) == str(frame)
