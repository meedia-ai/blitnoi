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
# Parts adapted from Streamlit 1.66's `streamlit.elements.map` and
# `streamlit.elements.deck_gl_json_chart` for Blitnoï.
"""`st.map` and `st.pydeck_chart`, with the signatures and rules of
Streamlit 1.66. Both send a deck.gl chart as JSON: `st.map` builds a
scatterplot layer from the data, `st.pydeck_chart` takes a pydeck Deck, whose
objects can be selected.
"""

from __future__ import annotations

import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
import logging
import os
import weakref
from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _alt, _blitnoi, _docs, _json
from blitnoi._color_util import is_color_like, to_int_color_tuple
from blitnoi._commands import _check_height, _check_width
from blitnoi._dataframe_util import to_pandas
from blitnoi._state import current, element_id, session_state, user_key
from blitnoi._vega_charts import ReadOnlyAttributeDictionary
from blitnoi._widgets import _callback, _register
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidParameterTypeError,
    StreamlitValueAssignmentNotAllowedError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)
_USE_CONTAINER_WIDTH_WARNING = (
    "Please replace `use_container_width` with `width`.\n\n`use_container_width` "
    "will be removed after 2025-12-31.\n\nFor `use_container_width=True`, use "
    "`width='stretch'`. For `use_container_width=False`, specify an integer width."
)
EMPTY_MAP: dict[str, Any] = {
    "initialViewState": {"latitude": 0, "longitude": 0, "pitch": 0, "zoom": 1}
}
_DEFAULT_LAT_COL_NAMES = {"lat", "latitude", "LAT", "LATITUDE"}
_DEFAULT_LON_COL_NAMES = {"lon", "longitude", "LON", "LONGITUDE"}
# The frontend resolves this placeholder to the theme's primary color at
# alpha 160 (Streamlit 1.67).
_DEFAULT_COLOR = "primary"
_DEFAULT_SIZE = 100
_DEFAULT_ZOOM_LEVEL = 12
# The longitude span each zoom level shows, from zoom 0.
_ZOOM_LEVELS = [
    360, 180, 90, 45, 22.5, 11.25, 5.625, 2.813, 1.406, 0.703, 0.352, 0.176,
    0.088, 0.044, 0.022, 0.011, 0.005, 0.003, 0.001, 0.0005, 0.00025,
]  # fmt: skip
# DeckGlJsonChart.SelectionMode numbers.
_SELECTION_MODES = {"single-object": 0, "multi-object": 1}


# st.map


def map(  # noqa: A001 (Streamlit's name)
    self: DeltaGenerator,
    data: Any = None,
    *,
    latitude: str | None = None,
    longitude: str | None = None,
    color: Any = None,
    size: str | float | None = None,
    zoom: int | None = None,
    width: int | str = "stretch",
    height: int | str = 500,
    use_container_width: bool | None = None,
    alt: str | None = None,
) -> DeltaGenerator:
    if use_container_width is not None:
        _LOGGER.warning(_USE_CONTAINER_WIDTH_WARNING)
        if use_container_width:
            width = "stretch"
    _check_width(width, allow_content=False)
    _check_height(height, allow_content=False)
    spec = to_deckgl_json(data, latitude, longitude, size, color, zoom)
    normalized_alt = _alt.normalize_alt(alt)
    return self._enqueue(
        _deck_gl_json_chart(
            spec,
            mapbox_token=os.environ.get("MAPBOX_API_KEY") or "",
            width=width,
            height=height,
            alt=normalized_alt,
        ),
        # The arguments the author passed; the generated spec is the map's
        # data (Streamlit 1.67).
        agent_props=(
            _agent_spec.element(
                "map",
                latitude=latitude,
                longitude=longitude,
                size=size,
                color=color,
                zoom=zoom,
                alt=normalized_alt or None,
                data_builder=lambda: _pydeck_agent_data(spec, ""),
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def _pydeck_agent_data(spec: str, tooltip: str) -> dict[str, Any] | None:
    """The agent `data` of a Deck.gl chart, from its spec and tooltip."""
    from types import SimpleNamespace  # noqa: PLC0415

    from blitnoi import _agent_data  # noqa: PLC0415

    return _agent_data.pydeck_data(SimpleNamespace(json=spec, tooltip=tooltip))


def to_deckgl_json(
    data: Any,
    lat: str | None,
    lon: str | None,
    size: str | float | None,
    color: Any,
    zoom: int | None,
) -> str:
    """The deck.gl JSON of a map of `data`, as Streamlit builds it."""
    if data is None:
        return json.dumps(EMPTY_MAP)
    if hasattr(data, "empty") and data.empty:
        return json.dumps(EMPTY_MAP)
    df = to_pandas(data)
    lat_col_name = _get_lat_or_lon_col_name(df, "latitude", lat, _DEFAULT_LAT_COL_NAMES)
    lon_col_name = _get_lat_or_lon_col_name(
        df, "longitude", lon, _DEFAULT_LON_COL_NAMES
    )
    size_arg, size_col_name = _get_value_and_col_name(df, size, _DEFAULT_SIZE)
    color_arg, color_col_name = _get_value_and_col_name(df, color, _DEFAULT_COLOR)
    used_columns = sorted(
        c
        for c in {lat_col_name, lon_col_name, size_col_name, color_col_name}
        if c is not None
    )
    df = df[used_columns].copy(deep=False)
    fill_color = _convert_color_arg_or_column(df, color_arg, color_col_name)
    zoom, center_lat, center_lon = _get_viewport_details(
        df, lat_col_name, lon_col_name, zoom
    )
    view = {"latitude": center_lat, "longitude": center_lon, "pitch": 0, "zoom": zoom}
    layer = {
        "@@type": "ScatterplotLayer",
        "getPosition": f"@@=[{lon_col_name}, {lat_col_name}]",
        "getRadius": size_arg,
        "radiusMinPixels": 3,
        "radiusUnits": "meters",
        "getFillColor": fill_color,
    }
    return _map_json(view, layer, df)


def _map_json(view: dict[str, Any], layer: dict[str, Any], df: Any) -> str:
    """Encode point records in batches, preserving stdlib JSON formatting."""
    batch_size = 2048
    if len(df) <= batch_size:
        return json.dumps(
            {
                "initialViewState": view,
                "layers": [{**layer, "data": df.to_dict("records")}],
            }
        )

    # Leave the layer object open for its final data field. Only one batch of
    # boxed Python records is live while encoding; join the JSON fragments once.
    parts = [
        '{"initialViewState": ',
        json.dumps(view),
        ', "layers": [',
        json.dumps(layer)[:-1],
        ', "data": [',
    ]
    for start in range(0, len(df), batch_size):
        if start:
            parts.append(", ")
        batch = df.iloc[start : start + batch_size]
        parts.append(json.dumps(batch.to_dict("records"))[1:-1])
    parts.append("]}]}")
    return "".join(parts)


def _get_lat_or_lon_col_name(
    data: Any,
    human_readable_name: str,
    col_name_from_user: str | None,
    default: set[str],
) -> str:
    if isinstance(col_name_from_user, str) and col_name_from_user in data.columns:
        col_name = col_name_from_user
    else:
        # As in Streamlit, the first default name found, in set order.
        candidate = next((c for c in default if c in data.columns), None)
        if candidate is None:
            # `map` is st.map here.
            allowed = ", ".join(repr(name) for name in sorted(default))
            existing = ", ".join(repr(name) for name in data.columns)
            raise StreamlitAPIException(
                f"Map data must contain a {human_readable_name} column named: "
                f"{allowed}. Existing columns: {existing}",
                error_id="map-missing-lat-lon-column",
            )
        col_name = candidate
    if data[col_name].isna().any():
        raise StreamlitAPIException(
            f"Column {col_name} is not allowed to contain null values, such as NaN, "
            "NaT, or None.",
            error_id="map-column-contains-nulls",
        )
    return col_name


def _get_value_and_col_name(
    data: Any, value_or_name: Any, default_value: Any
) -> tuple[Any, str | None]:
    """The deck.gl value of an argument, and the column it names, if any."""
    if isinstance(value_or_name, str) and value_or_name in data.columns:
        return f"@@={value_or_name}", value_or_name
    return (default_value if value_or_name is None else value_or_name), None


def _convert_color_arg_or_column(
    data: Any, color_arg: Any, color_col_name: str | None
) -> Any:
    if color_col_name is not None:
        column = data[color_col_name]
        if len(column) > 0 and is_color_like(column.iat[0]):
            # A category often supplies the same hex color for many points.
            # Limit reuse to this map and to strings: equal integer and float
            # RGB tuples denote different colors.
            parse_hex = lru_cache(maxsize=256)(to_int_color_tuple)
            data[color_col_name] = column.astype(object).map(
                lambda color: (
                    parse_hex(color)
                    if type(color) is str
                    else to_int_color_tuple(color)
                )
            )
        else:
            raise StreamlitAPIException(
                f'Column "{color_col_name}" does not appear to contain valid colors.',
                error_id="map-invalid-color-column",
            )
        return color_arg
    if color_arg is not None:
        # "primary" is resolved by the frontend; other colors become Deck.gl
        # int color tuples here.
        if isinstance(color_arg, str) and color_arg.lower() == "primary":
            return "primary"
        return to_int_color_tuple(color_arg)
    return None


def _get_viewport_details(
    data: Any, lat_col_name: str, lon_col_name: str, zoom: int | None
) -> tuple[int, float, float]:
    min_lat, max_lat = data[lat_col_name].min(), data[lat_col_name].max()
    min_lon, max_lon = data[lon_col_name].min(), data[lon_col_name].max()
    center_lat = (max_lat + min_lat) / 2.0
    center_lon = (max_lon + min_lon) / 2.0
    if zoom is None:
        distance = max(abs(max_lat - min_lat), abs(max_lon - min_lon))
        zoom = _get_zoom_level(distance)
    return zoom, center_lat, center_lon


def _get_zoom_level(distance: float) -> int:
    for i in range(len(_ZOOM_LEVELS) - 1):
        if _ZOOM_LEVELS[i + 1] < distance <= _ZOOM_LEVELS[i]:
            return i
    return _DEFAULT_ZOOM_LEVEL


# st.pydeck_chart


@_docs.extends(_docs.callback("on_select"))
def pydeck_chart(
    self: DeltaGenerator,
    pydeck_obj: Any = None,
    *,
    width: int | str = "stretch",
    use_container_width: bool | None = None,
    height: int | str = 500,
    selection_mode: str = "single-object",
    on_select: str | Callable[..., Any] = "ignore",
    key: str | int | None = None,
    alt: str | None = None,
) -> Any:
    if use_container_width is not None:
        _LOGGER.warning(_USE_CONTAINER_WIDTH_WARNING)
        if use_container_width:
            width = "stretch"
    _check_width(width, allow_content=False)
    _check_height(height, allow_content=False)
    _prepare_pydeck_for_json(pydeck_obj)
    spec = json.dumps(EMPTY_MAP) if pydeck_obj is None else pydeck_obj.to_json()
    tooltip = _get_pydeck_tooltip(pydeck_obj)
    mapbox_token = getattr(pydeck_obj, "mapbox_key", None) or ""
    key = None if key is None else str(key)
    selecting = on_select != "ignore"
    if on_select not in {"ignore", "rerun"} and not callable(on_select):
        raise StreamlitValueError(
            "on_select", ["'rerun'", "'ignore'", "a callback function"]
        )
    alt = _alt.normalize_alt(alt)
    fields: dict[str, Any] = {
        "alt": alt,
        "tooltip": json.dumps(tooltip) if tooltip else "",
        "mapbox_token": mapbox_token,
        "width": width,
        "height": height,
    }
    if not selecting:
        return self._enqueue(
            _deck_gl_json_chart(spec, **fields),
            agent_props=(
                _agent_spec.element(
                    "pydeck_chart",
                    key=key,
                    alt=alt or None,
                    data_builder=lambda: _pydeck_agent_data(spec, fields["tooltip"]),
                )
                if _agent_spec.ACTIVE
                else None
            ),
        )

    modes = [_parse_selection_mode(selection_mode)]
    callback, _ = _callback(self, on_select if callable(on_select) else None)
    if key is not None:
        user_key(key)
        if current() is not None and session_state().is_set_this_run(key):
            raise StreamlitValueAssignmentNotAllowedError(key)
    form_id = self._current_form_id()
    widget_id = element_id(
        "deck_gl_json_chart",
        user_key=key,
        key_as_main_identity=frozenset({"selection_mode"}),
        dg=self,
        is_selection_activated=selecting,
        selection_mode=selection_mode,
        use_container_width=use_container_width,
        spec=spec,
        alt=alt,
    )
    serde = _PydeckSelectionSerde()
    state, _ = _register(
        widget_id,
        key,
        serde.deserialize,
        "string_value",
        callback,
        None,
        None,
        False,
        serde.serialize,
    )
    self._enqueue(
        _deck_gl_json_chart(
            spec, id=widget_id, selection_mode=modes, form_id=form_id, **fields
        ),
        agent_props=(
            _agent_spec.element(
                "pydeck_chart",
                key=widget_id,
                support="action_unsupported",
                selection_mode=selection_mode,
                on_select="rerun",
                alt=alt or None,
                data_builder=lambda: _pydeck_agent_data(spec, fields["tooltip"]),
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    return state


def _deck_gl_json_chart(
    spec: str,
    *,
    width: int | str,
    height: int | str,
    tooltip: str = "",
    mapbox_token: str = "",
    id: str = "",  # noqa: A002 (the protobuf field)
    selection_mode: list[int] | None = None,
    form_id: str = "",
    alt: str | None = None,
) -> _blitnoi.Delta:
    return _blitnoi.deck_gl_json_chart(
        spec,
        tooltip=tooltip,
        id=id,
        mapbox_token=mapbox_token,
        selection_mode=selection_mode or [],
        form_id=form_id,
        width=width,
        height=height,
        alt=alt,
    )


def _parse_selection_mode(selection_mode: Any) -> int:
    if not isinstance(selection_mode, str):
        raise StreamlitInvalidParameterTypeError(
            "selection_mode",
            type(selection_mode).__name__,
            ["str"],
            detail="Selection mode must be a single value.",
        )
    if selection_mode not in _SELECTION_MODES:
        raise StreamlitValueError(
            "selection_mode", [f"'{mode}'" for mode in sorted(_SELECTION_MODES)]
        )
    return _SELECTION_MODES[selection_mode]


def _get_pydeck_tooltip(pydeck_obj: Any) -> dict[str, str] | None:
    if pydeck_obj is None:
        return None
    deck_widget = getattr(pydeck_obj, "deck_widget", None)
    if deck_widget is not None and isinstance(deck_widget.tooltip, dict):
        return deck_widget.tooltip
    tooltip = getattr(pydeck_obj, "_tooltip", None)
    if tooltip is not None and isinstance(tooltip, dict):
        return tooltip
    return None


def _prepare_pydeck_for_json(pydeck_obj: Any) -> None:
    """Turns the DataFrames of the deck's layers into records, which pydeck
    cannot serialize itself under pandas 3, as Streamlit does."""
    if pydeck_obj is None:
        return
    import pandas as pd

    if int(pd.__version__.split(".", maxsplit=1)[0]) < 3:
        return
    for layer in getattr(pydeck_obj, "layers", None) or []:
        data = getattr(layer, "data", None)
        if isinstance(data, weakref.ref):
            data = data()
        if isinstance(data, pd.DataFrame):
            layer.data = data.to_dict(orient="records")


class PydeckSelectionState(ReadOnlyAttributeDictionary):
    """The indices and objects selected, by layer ID."""


class PydeckState(ReadOnlyAttributeDictionary):
    """What a chart with selections returns: its `selection`."""

    def __getitem__(self, key: Any) -> Any:
        if key == "selection":
            item = dict.__getitem__(self, key)
            if not isinstance(item, PydeckSelectionState):
                item = PydeckSelectionState(item)
                dict.__setitem__(self, key, item)
            return item
        return super().__getitem__(key)


class _PydeckSelectionSerde:
    def deserialize(self, ui_value: str | None) -> PydeckState:
        empty = PydeckState(
            {"selection": PydeckSelectionState({"indices": {}, "objects": {}})}
        )
        if ui_value is None:
            return empty
        parsed = _json.loads(ui_value)
        if "selection" not in parsed:
            return empty
        parsed["selection"] = PydeckSelectionState(parsed["selection"])
        return PydeckState(parsed)

    def serialize(self, selection_state: PydeckState) -> str:
        return json.dumps(selection_state, default=str)
