# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Query parameters, logos and deck.gl maps, in-process."""

import json
import math

import pandas as pd
import pytest

from blitnoi._color_util import to_int_color_tuple
from blitnoi._deck_gl_charts import _PydeckSelectionSerde, to_deckgl_json
from blitnoi._query_params import QueryParams, sanitize_query_string
from blitnoi.errors import StreamlitAPIException, StreamlitQueryParamDictValueError


def test_the_last_value_of_a_key_is_its_value():
    params = QueryParams()
    params.populate_from_query_string("a=1&a=2&b=&embed=true")

    assert params["a"] == "2"
    assert params.get_all("a") == ["1", "2"]
    assert params["b"] == ""
    assert params.to_dict() == {"a": "2", "b": ""}
    assert "embed" not in params
    assert len(params) == 2


def test_embed_parameters_cannot_be_set_and_dicts_are_refused():
    params = QueryParams()

    with pytest.raises(StreamlitAPIException, match="cannot be set programmatically"):
        params["EMBED"] = "true"
    with pytest.raises(StreamlitQueryParamDictValueError):
        params["d"] = {"k": "v"}
    params["tags"] = ["x", 1]
    assert params.get_all("tags") == ["x", "1"]


def test_from_dict_keeps_the_parameters_on_errors():
    params = QueryParams()
    params.populate_from_query_string("keep=1")

    with pytest.raises(StreamlitQueryParamDictValueError):
        params.from_dict({"ok": "1", "bad": {"x": 1}})
    assert params.to_dict() == {"keep": "1"}


def test_query_strings_that_are_too_long_are_ignored():
    assert sanitize_query_string("a=1&" * 1000 + "b=2") == ""
    assert sanitize_query_string("a=1") == "a=1"


def test_colors_become_integer_rgba_tuples():
    assert to_int_color_tuple("#f00") == (255, 0, 0, 255)
    assert to_int_color_tuple("#00ff0080") == (0, 255, 0, 128)
    assert to_int_color_tuple((0.5, 0.2, 1.0)) == (127, 51, 255)


def test_maps_center_on_their_data():
    spec = json.loads(
        to_deckgl_json(
            pd.DataFrame({"lat": [0.0, 10.0], "lon": [20.0, 30.0]}),
            None,
            None,
            None,
            None,
            None,
        )
    )

    assert spec["initialViewState"] == {
        "latitude": 5.0,
        "longitude": 25.0,
        "pitch": 0,
        "zoom": 5,
    }
    assert spec["layers"][0]["getPosition"] == "@@=[lon, lat]"


def test_deck_selections_are_read_only_dicts():
    state = _PydeckSelectionSerde().deserialize(
        '{"selection": {"indices": {"points": [0]}, "objects": {}}}'
    )

    assert state.selection.indices == {"points": [0]}
    assert _PydeckSelectionSerde().deserialize(None).selection.objects == {}


@pytest.mark.parametrize("length", [1, 2048, 2049, 4097])
def test_map_json_matches_whole_document_with_custom_columns(length):
    lat, lon = 'lat "north"', "longitude°"
    colors = ["#abc", "#01020380", (1, 0, 1), [1.0, 0.0, 1.0]]
    df = pd.DataFrame(
        {
            lat: [1.5] * length,
            lon: [2.25] * length,
            "color": [colors[i % len(colors)] for i in range(length)],
            "data": [math.inf] * length,
        }
    )
    actual = to_deckgl_json(df, lat, lon, "data", "color", 8)
    assert df["color"].tolist() == [colors[i % len(colors)] for i in range(length)]
    expected_points = df[sorted(df.columns)].copy()
    expected_points["color"] = expected_points["color"].map(to_int_color_tuple)
    expected = {
        "initialViewState": {"latitude": 1.5, "longitude": 2.25, "pitch": 0, "zoom": 8},
        "layers": [
            {
                "@@type": "ScatterplotLayer",
                "getPosition": f"@@=[{lon}, {lat}]",
                "getRadius": "@@=data",
                "radiusMinPixels": 3,
                "radiusUnits": "meters",
                "getFillColor": "@@=color",
                "data": expected_points.to_dict("records"),
            }
        ],
    }
    assert actual == json.dumps(expected)
