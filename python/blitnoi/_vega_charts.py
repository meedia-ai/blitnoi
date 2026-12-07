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
# Parts adapted from Streamlit 1.66's `streamlit.elements.vega_charts` and
# `streamlit.util` for Blitnoï.
"""Vega-Lite charts, with the signatures and rules of Streamlit 1.66:
`st.line_chart`, `st.area_chart`, `st.bar_chart`, `st.scatter_chart`,
`st.altair_chart` and `st.vega_lite_chart`.

As in Streamlit, the built-in charts are Altair charts, Altair charts become
Vega-Lite specs, and their data goes to the browser as Arrow. Apps that chart
have Altair, pandas and pyarrow already; Blitnoï imports them only for charts.
"""

from __future__ import annotations

import contextlib
import hashlib
import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
import logging
import pickle
import re
import sys
import threading
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any, cast

from blitnoi import _agent_spec, _alt, _blitnoi, _docs, _json
from blitnoi import _dataframe_util as data_util
from blitnoi._built_in_charts import (
    ChartType,
    altair_version_less_than,
    build_chart,
    maybe_raise_stack_warning,
    prepare_chart,
    shape_key,
)
from blitnoi._commands import _check_height, _check_width
from blitnoi._state import current, element_id, session_state, user_key
from blitnoi._widgets import _callback, _register
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitMissingRequiredParameterError,
    StreamlitValueAssignmentNotAllowedError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)
# Altair's theme and data transformer are global to all threads.
_altair_globals_lock = threading.Lock()
_READ_ONLY_ERROR_MSG = (
    "Widget state is read-only because modifying nested values has no effect on "
    "the app. For widget states that support programmatic updates (e.g. "
    "st.dataframe selections), assign a new dictionary to the Session State key "
    "instead, for example:\n    st.session_state['my_key'] = {'selection': "
    "{'rows': [0]}}"
)
_USE_CONTAINER_WIDTH_WARNING = (
    "Please replace `use_container_width` with `width`.\n\n`use_container_width` "
    "will be removed after 2025-12-31.\n\nFor `use_container_width=True`, use "
    "`width='stretch'`. For `use_container_width=False`, use `width='content'` or "
    "specify an integer width."
)
_COMPOSITIONS = ("hconcat", "vconcat", "concat", "layer", "facet", "repeat")


def line_chart(
    self: DeltaGenerator,
    data: Any = None,
    *,
    x: str | None = None,
    y: str | Sequence[str] | None = None,
    x_label: str | None = None,
    y_label: str | None = None,
    color: Any = None,
    width: int | str = "stretch",
    height: int | str = "content",
    use_container_width: bool | None = None,
    alt: str | None = None,
) -> DeltaGenerator:
    return _render_built_in_chart(
        self,
        chart_type=ChartType.LINE,
        data=data,
        use_container_width=use_container_width,
        width=width,
        height=height,
        alt=alt,
        agent_command="line_chart",
        agent_encoding={
            "x": x,
            "y": y,
            "x_label": x_label,
            "y_label": y_label,
            "color": color,
        },
        x_from_user=x,
        y_from_user=y,
        x_axis_label=x_label,
        y_axis_label=y_label,
        color_from_user=color,
        size_from_user=None,
    )


def area_chart(
    self: DeltaGenerator,
    data: Any = None,
    *,
    x: str | None = None,
    y: str | Sequence[str] | None = None,
    x_label: str | None = None,
    y_label: str | None = None,
    color: Any = None,
    stack: bool | str | None = None,
    width: int | str = "stretch",
    height: int | str = "content",
    use_container_width: bool | None = None,
    alt: str | None = None,
) -> DeltaGenerator:
    maybe_raise_stack_warning(stack)
    # Areas are layered unless stacked: stack=False groups bars instead.
    if stack is False or stack is None:
        stack = "layered"
    return _render_built_in_chart(
        self,
        chart_type=ChartType.AREA,
        data=data,
        use_container_width=use_container_width,
        width=width,
        height=height,
        alt=alt,
        agent_command="area_chart",
        agent_encoding={
            "x": x,
            "y": y,
            "x_label": x_label,
            "y_label": y_label,
            "color": color,
            "stack": stack,
        },
        x_from_user=x,
        y_from_user=y,
        x_axis_label=x_label,
        y_axis_label=y_label,
        color_from_user=color,
        size_from_user=None,
        stack=stack,
    )


def bar_chart(
    self: DeltaGenerator,
    data: Any = None,
    *,
    x: str | None = None,
    y: str | Sequence[str] | None = None,
    x_label: str | None = None,
    y_label: str | None = None,
    color: Any = None,
    horizontal: bool = False,
    sort: bool | str = True,
    stack: bool | str | None = None,
    width: int | str = "stretch",
    height: int | str = "content",
    use_container_width: bool | None = None,
    alt: str | None = None,
) -> DeltaGenerator:
    maybe_raise_stack_warning(stack)
    if altair_version_less_than("5.0.0") and stack is False:
        raise StreamlitAPIException(
            "Streamlit does not support non-stacked (grouped) bar charts with "
            "Altair 4.x. Please upgrade to Version 5.",
            error_id="altair4-grouped-bar-not-supported",
        )
    return _render_built_in_chart(
        self,
        chart_type=ChartType.HORIZONTAL_BAR if horizontal else ChartType.VERTICAL_BAR,
        data=data,
        use_container_width=use_container_width,
        width=width,
        height=height,
        alt=alt,
        agent_command="bar_chart",
        agent_encoding={
            "x": x,
            "y": y,
            "x_label": x_label,
            "y_label": y_label,
            "color": color,
            "horizontal": horizontal,
            "sort": sort,
            "stack": stack,
        },
        x_from_user=x,
        y_from_user=y,
        x_axis_label=x_label,
        y_axis_label=y_label,
        color_from_user=color,
        size_from_user=None,
        stack=stack,
        sort_from_user=sort,
    )


def scatter_chart(
    self: DeltaGenerator,
    data: Any = None,
    *,
    x: str | None = None,
    y: str | Sequence[str] | None = None,
    x_label: str | None = None,
    y_label: str | None = None,
    color: Any = None,
    size: str | float | None = None,
    width: int | str = "stretch",
    height: int | str = "content",
    use_container_width: bool | None = None,
    alt: str | None = None,
) -> DeltaGenerator:
    return _render_built_in_chart(
        self,
        chart_type=ChartType.SCATTER,
        data=data,
        use_container_width=use_container_width,
        width=width,
        height=height,
        alt=alt,
        agent_command="scatter_chart",
        agent_encoding={
            "x": x,
            "y": y,
            "x_label": x_label,
            "y_label": y_label,
            "color": color,
            "size": size,
        },
        x_from_user=x,
        y_from_user=y,
        x_axis_label=x_label,
        y_axis_label=y_label,
        color_from_user=color,
        size_from_user=size,
    )


@_docs.extends(_docs.callback("on_select"))
def altair_chart(
    self: DeltaGenerator,
    altair_chart: Any,
    *,
    width: int | str | None = None,
    height: int | str = "content",
    use_container_width: bool | None = None,
    theme: str | None = "streamlit",
    key: str | int | None = None,
    on_select: str | Callable[..., Any] = "ignore",
    selection_mode: str | Iterable[str] | None = None,
    alt: str | None = None,
) -> Any:
    return _altair_chart(
        self,
        altair_chart,
        width=width,
        height=height,
        use_container_width=use_container_width,
        theme=theme,
        key=key,
        on_select=on_select,
        selection_mode=selection_mode,
        alt=alt,
        agent_command="altair_chart",
    )


@_docs.extends(_docs.callback("on_select"))
def vega_lite_chart(
    self: DeltaGenerator,
    data: Any = None,
    spec: dict[str, Any] | None = None,
    *,
    width: int | str | None = None,
    height: int | str = "content",
    use_container_width: bool | None = None,
    theme: str | None = "streamlit",
    key: str | int | None = None,
    on_select: str | Callable[..., Any] = "ignore",
    selection_mode: str | Iterable[str] | None = None,
    alt: str | None = None,
) -> Any:
    return cast(
        "DeltaGenerator",
        _vega_lite_chart(
            self,
            data=data,
            spec=spec,
            use_container_width=use_container_width,
            theme=theme,
            key=key,
            on_select=on_select,
            selection_mode=selection_mode,
            width=width,
            height=height,
            alt=alt,
        ),
    )


class ReadOnlyAttributeDictionary(dict[Any, Any]):  # noqa: FURB189 (Streamlit's: a dict with attributes)
    """A dict read by key or attribute, that cannot change, as widget states
    are in Streamlit."""

    def __getitem__(self, key: Any) -> Any:
        item = super().__getitem__(key)
        return ReadOnlyAttributeDictionary(item) if isinstance(item, dict) else item

    def __getattr__(self, key: str) -> Any:
        try:
            return self[key]
        except KeyError as err:
            raise AttributeError(
                f"'{type(self).__name__}' object has no attribute '{key}'"
            ) from err

    def __setattr__(self, name: str, value: Any) -> None:
        raise TypeError(_READ_ONLY_ERROR_MSG)

    def __setitem__(self, key: Any, value: Any) -> None:
        raise TypeError(_READ_ONLY_ERROR_MSG)

    def __delitem__(self, key: Any) -> None:
        raise TypeError(_READ_ONLY_ERROR_MSG)

    def __ior__(self, other: Any) -> ReadOnlyAttributeDictionary:  # type: ignore[misc]  # noqa: PYI034
        raise TypeError(_READ_ONLY_ERROR_MSG)

    def clear(self) -> None:
        raise TypeError(_READ_ONLY_ERROR_MSG)

    def pop(self, *args: Any) -> Any:
        raise TypeError(_READ_ONLY_ERROR_MSG)

    def popitem(self) -> tuple[Any, Any]:
        raise TypeError(_READ_ONLY_ERROR_MSG)

    def setdefault(self, key: Any, default: Any = None) -> Any:
        raise TypeError(_READ_ONLY_ERROR_MSG)

    def update(self, *args: Any, **kwargs: Any) -> None:
        raise TypeError(_READ_ONLY_ERROR_MSG)

    def __copy__(self) -> ReadOnlyAttributeDictionary:
        return type(self)(dict.copy(self))

    def __deepcopy__(self, memo: dict[Any, Any]) -> ReadOnlyAttributeDictionary:
        import copy

        return type(self)(
            {copy.deepcopy(k, memo): copy.deepcopy(v, memo) for k, v in self.items()}
        )


class VegaLiteState(ReadOnlyAttributeDictionary):
    """What a chart with selections returns: `selection`, by parameter name."""

    def __getitem__(self, key: Any) -> Any:
        if key == "selection":
            item = dict.__getitem__(self, key)
            if not isinstance(item, ReadOnlyAttributeDictionary):
                item = ReadOnlyAttributeDictionary(item)
                dict.__setitem__(self, key, item)
            return item
        return super().__getitem__(key)


class _VegaLiteStateSerde:
    def __init__(self, selection_parameters: Sequence[str]) -> None:
        self.selection_parameters = selection_parameters

    def deserialize(self, ui_value: str | None) -> VegaLiteState:
        empty = VegaLiteState(
            {
                "selection": ReadOnlyAttributeDictionary(
                    {param: {} for param in self.selection_parameters}
                )
            }
        )
        if ui_value is None:
            return empty
        parsed = _json.loads(ui_value)
        if "selection" not in parsed:
            return empty
        parsed["selection"] = ReadOnlyAttributeDictionary(parsed["selection"])
        return VegaLiteState(parsed)

    def serialize(self, selection_state: VegaLiteState) -> str:
        return json.dumps(selection_state, default=str)


def _altair_chart(
    dg: DeltaGenerator,
    altair_chart: Any,
    use_container_width: bool | None = None,
    theme: str | None = "streamlit",
    key: str | int | None = None,
    on_select: str | Callable[..., Any] = "ignore",
    selection_mode: str | Iterable[str] | None = None,
    width: int | str | None = None,
    height: int | str = "content",
    alt: str | None = None,
    agent_command: str = "altair_chart",
    agent_encoding: dict[str, Any] | None = None,
) -> Any:
    if altair_version_less_than("5.0.0") and on_select != "ignore":
        raise StreamlitAPIException(
            "Streamlit does not support selections with Altair 4.x. Please upgrade "
            "to Version 5. "
            "If you would like to use Altair 4.x with selections, please upvote "
            "this [Github issue](https://github.com/streamlit/streamlit/issues/8516).",
            error_id="altair4-selections-not-supported",
        )
    return cast(
        "DeltaGenerator",
        _vega_lite_chart(
            dg,
            data=None,
            spec=_convert_altair_to_vega_lite_spec(altair_chart),
            use_container_width=use_container_width,
            theme=theme,
            key=key,
            on_select=on_select,
            selection_mode=selection_mode,
            width=width,
            height=height,
            alt=alt,
            agent_command=agent_command,
            agent_encoding=agent_encoding,
        ),
    )


def _vega_lite_chart(
    dg: DeltaGenerator,
    data: Any = None,
    spec: dict[str, Any] | None = None,
    use_container_width: bool | None = None,
    theme: str | None = "streamlit",
    key: str | int | None = None,
    on_select: str | Callable[..., Any] = "ignore",
    selection_mode: str | Iterable[str] | None = None,
    width: int | str | None = None,
    height: int | str = "content",
    alt: str | None = None,
    agent_command: str = "vega_lite_chart",
    agent_encoding: dict[str, Any] | None = None,
) -> Any:
    if theme not in {"streamlit", None}:
        raise StreamlitValueError("theme", ["'streamlit'", "None"])
    if on_select not in {"ignore", "rerun"} and not callable(on_select):
        raise StreamlitValueError(
            "on_select", ["'rerun'", "'ignore'", "a callback function"]
        )
    key = None if key is None else str(key)
    selecting = on_select != "ignore"
    callback = None
    if selecting:
        callback, _ = _callback(dg, on_select if callable(on_select) else None)
        if key is not None:
            user_key(key)
            if current() is not None and session_state().is_set_this_run(key):
                raise StreamlitValueAssignmentNotAllowedError(key)

    # The data can come inside the spec.
    if isinstance(data, dict) and spec is None:
        spec, data = data, None
    if spec is None:
        spec = {}

    if use_container_width is not None:
        _LOGGER.warning(_USE_CONTAINER_WIDTH_WARNING)
        if use_container_width:
            width = "stretch"
        elif not isinstance(width, int):
            width = "content"
    elif width is None:
        # Charts of several views side by side do not stretch well.
        width = (
            "content"
            if _is_facet_chart(spec)
            or "hconcat" in spec
            or "repeat" in spec
            or _has_nested_composition(spec)
            else "stretch"
        )
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True)

    stretches = (
        use_container_width if use_container_width is not None else width == "stretch"
    )
    spec = _prepare_vega_lite_spec(spec, stretches)
    chart_data, datasets = _marshall_chart_data(spec, data)
    alt = _alt.normalize_alt(alt)
    # The browser gives the text to Vega as the chart's description; the
    # spec, which the ID hashes, stays the app's.
    existing_description = spec.get("description")
    if alt is not None and existing_description:
        _LOGGER.warning(
            "The Vega-Lite / Altair chart already sets description=%r. "
            "The alt=%r parameter overrides it for the accessible name.",
            existing_description,
            alt,
            stack_info=True,
        )
    spec_json = _stabilize_vega_spec_dict(spec)

    widget_id, modes, form_id, state = "", [], "", None
    if selecting:
        modes = _parse_selection_mode(_json.loads(spec_json), selection_mode)
        form_id = dg._current_form_id()
        widget_id = element_id(
            "vega_lite_chart",
            user_key=key,
            dg=dg,
            key_as_main_identity=frozenset({"selection_mode"}),
            vega_lite_spec=spec_json,
            vega_lite_data=chart_data if chart_data is not None else b"",
            named_datasets=[name for name, _ in datasets],
            theme=theme,
            use_container_width=use_container_width,
            selection_mode=modes,
            alt=alt,
        )
        serde = _VegaLiteStateSerde(modes)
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
    delta = _blitnoi.vega_lite_chart(
        spec_json,
        data=chart_data,
        datasets=datasets,
        use_container_width=bool(use_container_width),
        theme=theme or "",
        id=widget_id,
        selection_mode=modes,
        form_id=form_id,
        width=width,
        height=height,
        alt=alt,
    )
    output = dg._enqueue(
        delta,
        agent_props=_chart_agent_props(
            dg,
            delta,
            command=agent_command,
            encoding=agent_encoding,
            selection_mode=list(modes) if selecting else None,
            key=None if selecting else key,
            element_id=widget_id,
            alt=alt,
        ),
    )
    return state if selecting else output


def _chart_agent_props(
    dg: DeltaGenerator,
    delta: _blitnoi.Delta,
    *,
    command: str,
    encoding: dict[str, Any] | None,
    selection_mode: list[str] | None,
    key: str | None,
    element_id: str,
    alt: str | None,
) -> str | None:
    """Streamlit 1.67's description of a Vega chart, built only while
    recording: a built-in chart reports its own arguments, `theme` is left
    out, and a chart with selections cannot have them acted on here."""
    if not _agent_spec.is_recording():
        return None
    from blitnoi import _agent_data  # noqa: PLC0415

    own_arguments: dict[str, Any] = (
        dict(encoding)
        if encoding is not None
        else {"selection_mode": selection_mode or None}
    )
    if selection_mode:
        own_arguments["on_select"] = "rerun"
    return _agent_spec.element(
        command,
        key=element_id or key,
        support="action_unsupported" if selection_mode else None,
        data_builder=lambda: _agent_data.vega_data(
            _agent_data.element_proto(delta), coordinates=dg._get_delta_path_str()
        ),
        alt=alt or None,
        **own_arguments,
    )


def _is_facet_chart(spec: dict[str, Any]) -> bool:
    return "facet" in spec or (
        "encoding" in spec
        and any(x in spec["encoding"] for x in ("row", "column", "facet"))
    )


def _has_nested_composition(spec: dict[str, Any]) -> bool:
    """Whether a vertical concatenation holds other compositions."""
    if "vconcat" in spec and isinstance(spec["vconcat"], list):
        return any(
            isinstance(item, dict) and any(k in item for k in _COMPOSITIONS)
            for item in spec["vconcat"]
        )
    return False


def _patch_null_legend_titles(spec: dict[str, Any]) -> None:
    """Null color legend titles become spaces, which Vega-Lite lays out well."""
    encoding = spec.get("encoding")
    if not isinstance(encoding, dict):
        return
    color_spec = encoding.get("color")
    if not isinstance(color_spec, dict):
        return
    if "title" in color_spec and color_spec.get("title") is None:
        color_spec["title"] = " "
    legend = color_spec.get("legend")
    if isinstance(legend, dict) and "title" in legend and legend.get("title") is None:
        legend["title"] = " "


def _prepare_vega_lite_spec(
    spec: dict[str, Any], use_container_width: bool
) -> dict[str, Any]:
    spec = dict(spec)
    if len(spec) == 0:
        raise StreamlitMissingRequiredParameterError(
            "spec",
            detail="Vega-Lite charts require a non-empty spec dict.",
        )
    if "autosize" not in spec:
        nested = _has_nested_composition(spec)
        if "vconcat" in spec and use_container_width:
            # Fitting nested compositions fails with infinite extents.
            spec["autosize"] = {
                "type": "pad" if nested else "fit-x",
                "contains": "padding",
            }
        elif _is_facet_chart(spec) or (nested and not use_container_width):
            spec["autosize"] = {"type": "pad", "contains": "padding"}
        else:
            spec["autosize"] = {"type": "fit", "contains": "padding"}
    _patch_null_legend_titles(spec)
    return spec


_GEOJSON_GEOMETRY_TYPES = frozenset(
    {
        "Point",
        "MultiPoint",
        "LineString",
        "MultiLineString",
        "Polygon",
        "MultiPolygon",
    }
)


def _is_geojson_or_topojson(data: Any) -> bool:
    """Whether the data is GeoJSON or TopoJSON geometry rather than a table."""
    if isinstance(data, dict):
        geo_type = data.get("type")
        if geo_type == "FeatureCollection" and "features" in data:
            return True
        if geo_type == "Feature" and "geometry" in data:
            return True
        if geo_type == "GeometryCollection" and "geometries" in data:
            return True
        if geo_type in _GEOJSON_GEOMETRY_TYPES and "coordinates" in data:
            return True
        # TopoJSON may leave out `type: Topology`, so a shape a topology has
        # is required: a columnar table with `arcs` and `objects` columns is
        # not geometry. Every other dict is tabular.
        if geo_type is None or geo_type == "Topology":
            return isinstance(data.get("arcs"), list) and isinstance(
                data.get("objects"), dict
            )
        return False

    if isinstance(data, list) and data:
        # Only the first entry is looked at: Vega-Lite asks an array to hold
        # one kind of thing, so a leading Feature makes the whole array
        # GeoJSON.
        first = data[0]
        return (
            isinstance(first, dict)
            and first.get("type") == "Feature"
            and "geometry" in first
        )

    return False


def _marshall_chart_data(
    spec: dict[str, Any], data: Any
) -> tuple[bytes | None, list[tuple[str, bytes]]]:
    """Takes the data out of the spec: the main data and the named datasets,
    as Arrow.

    Geometry stays in the spec, which Vega-Lite compiles when it embeds the
    chart: a named GeoJSON or TopoJSON dataset keeps its place in
    `spec["datasets"]`, and top-level geometry its `data`, with its format.
    """
    datasets = []
    if "datasets" in spec:
        remaining: dict[str, Any] = {}
        for name, dataset in spec["datasets"].items():
            if _is_geojson_or_topojson(dataset):
                remaining[str(name)] = dataset
                continue
            datasets.append(
                (
                    str(name),
                    dataset
                    if isinstance(dataset, bytes)
                    else data_util.to_arrow_bytes(dataset),
                )
            )
        if remaining:
            spec["datasets"] = remaining
        else:
            del spec["datasets"]
    if "data" in spec:
        data_spec = spec["data"]
        if isinstance(data_spec, dict):
            if "values" in data_spec:
                values = data_spec["values"]
                if not _is_geojson_or_topojson(values):
                    data = values
                    del spec["data"]
        elif not _is_geojson_or_topojson(data_spec):
            data = data_spec
            del spec["data"]
    return (None if data is None else data_util.to_arrow_bytes(data)), datasets


def _render_built_in_chart(
    dg: DeltaGenerator,
    *,
    chart_type: ChartType,
    data: Any,
    use_container_width: bool | None,
    width: int | str | None,
    height: int | str,
    alt: str | None,
    agent_command: str,
    agent_encoding: dict[str, Any],
    **kwargs: Any,
) -> DeltaGenerator:
    """Fast path for built-in charts: reuses pre-prepared, pre-stabilized JSON
    templates without re-parsing JSON or formatting DataFrames as strings."""
    ensure_altair_fast_validation()
    prepared = prepare_chart(chart_type, data, width=width, height=height, **kwargs)
    key = shape_key(prepared)
    template: _SpecTemplate | None = None
    if key is not None:
        with _spec_templates_lock:
            template = _spec_templates.get(key)
    if template is not None and template.stretched_json is not None:
        resolved_width = width
        if use_container_width is not None:
            _LOGGER.warning(_USE_CONTAINER_WIDTH_WARNING)
            if use_container_width:
                resolved_width = "stretch"
            elif not isinstance(resolved_width, int):
                resolved_width = "content"
        elif resolved_width is None:
            resolved_width = "content" if template.wide_composition else "stretch"
        _check_width(resolved_width, allow_content=True)
        _check_height(height, allow_content=True)
        stretches = (
            use_container_width
            if use_container_width is not None
            else resolved_width == "stretch"
        )
        normalized_alt = _alt.normalize_alt(alt)
        data_bytes = data_util.to_arrow_bytes(prepared.df)
        name = _blitnoi.dataset_name(data_bytes)
        base_json = (
            template.stretched_json if stretches else template.unstretched_json
        ) or ""
        spec_json = base_json.replace(_DATASET_NAME, name)
        delta = _blitnoi.vega_lite_chart(
            spec_json,
            data=None,
            datasets=[(name, data_bytes)],
            use_container_width=bool(use_container_width),
            theme="streamlit",
            id="",
            selection_mode=[],
            form_id="",
            width=resolved_width,
            height=height,
            alt=normalized_alt,
        )
        return dg._enqueue(
            delta,
            agent_props=_chart_agent_props(
                dg,
                delta,
                command=agent_command,
                encoding=agent_encoding,
                selection_mode=None,
                key=None,
                element_id="",
                alt=normalized_alt,
            ),
        )
    chart, subcharts = build_chart(prepared)
    spec = _convert_altair_to_vega_lite_spec(chart)
    if key is not None:
        template = _SpecTemplate.of(spec, prepared.df, subcharts)
        if template is not None:
            with _spec_templates_lock:
                _spec_templates[key] = template
                if len(_spec_templates) > _SPEC_TEMPLATES_MAX:
                    del _spec_templates[next(iter(_spec_templates))]
    return cast(
        "DeltaGenerator",
        _vega_lite_chart(
            dg,
            data=None,
            spec=spec,
            use_container_width=use_container_width,
            theme="streamlit",
            width=width,
            height=height,
            alt=alt,
            agent_command=agent_command,
            agent_encoding=agent_encoding,
        ),
    )


def _built_in_chart_spec(
    chart_type: ChartType, data: Any, **kwargs: Any
) -> dict[str, Any]:
    """The Vega-Lite spec of a built-in chart, with its data as an Arrow
    dataset: what `_convert_altair_to_vega_lite_spec` makes of the chart
    `generate_chart` builds.

    Building the chart and its spec with Altair takes tens of milliseconds,
    for a spec that depends on the data only through its columns and the
    names Altair derives from the data. The spec of each shape of chart is
    remembered as a template, which the next chart of that shape fills with
    the names of its own data.
    """
    ensure_altair_fast_validation()
    prepared = prepare_chart(chart_type, data, **kwargs)
    key = shape_key(prepared)
    if key is not None:
        with _spec_templates_lock:
            template = _spec_templates.get(key)
        if template is not None:
            return template.fill(prepared.df)
    chart, subcharts = build_chart(prepared)
    spec = _convert_altair_to_vega_lite_spec(chart)
    if key is not None:
        template = _SpecTemplate.of(spec, prepared.df, subcharts)
        if template is not None:
            with _spec_templates_lock:
                _spec_templates[key] = template
                if len(_spec_templates) > _SPEC_TEMPLATES_MAX:
                    del _spec_templates[next(iter(_spec_templates))]
    return spec


_SPEC_TEMPLATES_MAX = 256
_spec_templates: dict[tuple[Any, ...], _SpecTemplate] = {}
_spec_templates_lock = threading.Lock()
# Stand-ins for the names of the data in a template.
_DATASET_NAME = "__blitnoi_dataset__"
_VIEW_NAME = "__blitnoi_view_{}__"
_VIEW_NAMES = re.compile(r"view_[0-9a-f]{16}_\d+")
_DATA_STAND_IN = "\x00blitnoi data\x00"


class _SpecTemplate:
    """The spec of a shape of built-in chart, with the names of its data
    left to fill: both as a raw dict template and as pre-stabilized JSON
    strings for stretched and content-sized layouts."""

    __slots__ = (
        "stretched_json",
        "text",
        "unstretched_json",
        "views",
        "wide_composition",
    )

    def __init__(
        self,
        text: str,
        views: tuple[tuple[int, str, str], ...],
        stretched_json: str | None = None,
        unstretched_json: str | None = None,
        *,
        wide_composition: bool = False,
    ) -> None:
        self.text = text
        self.views = views
        self.stretched_json = stretched_json
        self.unstretched_json = unstretched_json
        self.wide_composition = wide_composition

    @classmethod
    def of(cls, spec: dict[str, Any], df: Any, subcharts: list[Any] | None) -> Any:
        """The template of `spec`, built by Altair from `df` and, for a
        layered chart, from `subcharts`; None when the names in it are not
        the ones this template would give it."""
        datasets = spec.get("datasets")
        if not isinstance(datasets, dict) or len(datasets) != 1:
            return None
        (name,) = datasets
        base = {k: v for k, v in spec.items() if k != "datasets"}
        text = json.dumps(base)
        if name not in text or _DATASET_NAME in text:
            return None
        text = text.replace(name, _DATASET_NAME)
        # Since 1.67, _stabilize_vega_json_spec renumbers every view_<hex>_<i>
        # in order of appearance, which is invariant across datasets because
        # distinct subcharts carry distinct _<i> suffixes. Pre-compute both
        # autosize variants once so cache hits need neither JSON parsing nor
        # DataFrame string formatting.
        wide_composition = (
            _is_facet_chart(base)
            or "hconcat" in base
            or "repeat" in base
            or _has_nested_composition(base)
        )
        stretched = _stabilize_vega_spec_dict(_prepare_vega_lite_spec(base, True))
        unstretched = _stabilize_vega_spec_dict(_prepare_vega_lite_spec(base, False))
        if (
            name in stretched
            and name in unstretched
            and not _VIEW_NAMES.search(stretched)
            and not _VIEW_NAMES.search(unstretched)
        ):
            stretched_tpl = stretched.replace(name, _DATASET_NAME)
            unstretched_tpl = unstretched.replace(name, _DATASET_NAME)
            stabilized_raw = _stabilize_vega_spec_dict(dict(base)).replace(
                name, _DATASET_NAME
            )
            if not _VIEW_NAMES.search(stabilized_raw):
                return cls(
                    stabilized_raw,
                    (),
                    stretched_tpl,
                    unstretched_tpl,
                    wide_composition=wide_composition,
                )
        views = []
        if subcharts:
            data_text = _altair_data_text(df)
            for index, subchart in enumerate(subcharts):
                parts = _altair_view_hash_parts(subchart)
                if parts is None:
                    return None
                prefix, suffix = parts
                expected = _altair_view_name(prefix, data_text, suffix, index)
                if expected in text:
                    text = text.replace(expected, _VIEW_NAME.format(index))
                    views.append((index, prefix, suffix))
        # A name Altair gave that the template would not: no template.
        if _VIEW_NAMES.search(text):
            return None
        return cls(text, tuple(views), wide_composition=wide_composition)

    def fill(self, df: Any) -> dict[str, Any]:
        """The spec of a chart of this shape over `df`."""
        data_bytes = data_util.to_arrow_bytes(df)
        name = _blitnoi.dataset_name(data_bytes)
        text = self.text.replace(_DATASET_NAME, name)
        if self.views:
            # The dataset's name hashes its bytes already.
            data_text = _altair_data_text(df, name.encode())
            for index, prefix, suffix in self.views:
                text = text.replace(
                    _VIEW_NAME.format(index),
                    _altair_view_name(prefix, data_text, suffix, index),
                )
        spec = _json.loads(text)
        spec["datasets"] = {name: data_bytes}
        return cast("dict[str, Any]", spec)


def _altair_data_text(df: Any, data_bytes: bytes | None = None) -> str:
    """The data as Altair's hash of a view sees it: its text, as JSON;
    `data_bytes` is the data as Arrow, or a hash of it, when the caller has
    it already."""
    data = df
    # Altair reads the name of named data; a column named "name" answers.
    if data is not None and hasattr(data, "name") and data.name is not None:
        data = data.name
        data_bytes = None
    return json.dumps(_frame_text(data, data_bytes))


# The text of a DataFrame, which Altair hashes to name the views of built-in
# charts, takes pandas longer to make than the rest of the chart. It depends
# only on the rows and columns pandas shows, the frame's shape and pandas'
# display options, so the texts are remembered by those: by the frame as
# Arrow, which holds its values, columns, dtypes and index, or a hash of it,
# when the caller has one, and otherwise by a pickle of the rows and columns
# shown; frames that do not pickle, or show their info instead, are not
# remembered.
_FRAME_TEXTS_MAX = 256
_frame_texts: dict[bytes, str] = {}
_frame_texts_lock = threading.Lock()
# Whether the text made as pandas makes it is str()'s, checked once.
_frame_texts_checked = False


def _frame_text(data: Any, data_bytes: bytes | None = None) -> str:
    """str(data), as for a DataFrame pandas makes it: with the formatter of
    its repr, over the rows and columns it shows."""
    global _frame_texts_checked  # noqa: PLW0603
    try:
        import pandas as pd
        from pandas._config.config import _global_config
        from pandas.io.formats import format as fmt
    except ImportError:
        return str(data)
    if type(data) is not pd.DataFrame or data._info_repr():
        return str(data)
    params = fmt.get_dataframe_repr_params()
    key = None
    if data_bytes is not None:
        try:
            # The bytes hold the values, the columns, their dtypes and the
            # index, as pandas' metadata.
            shown = (
                repr(_global_config["display"]),
                sorted(params.items()),
                data.shape,
            )
            digest = hashlib.blake2b(repr(shown).encode())
            digest.update(data_bytes)
            key = digest.digest()
        except Exception:  # noqa: BLE001 (an option without a repr)
            key = None
        if key is not None:
            with _frame_texts_lock:
                text = _frame_texts.get(key)
            if text is not None:
                return text
    # As DataFrame.__repr__, through to_string.
    with pd.option_context("display.max_colwidth", params["max_colwidth"]):
        formatter = fmt.DataFrameFormatter(
            data,
            min_rows=params["min_rows"],
            max_rows=params["max_rows"],
            max_cols=params["max_cols"],
            show_dimensions=params["show_dimensions"],
        )
        if key is None:
            try:
                formatted = (
                    repr(_global_config["display"]),
                    sorted(params.items()),
                    data.shape,
                    formatter.tr_frame,
                )
                key = hashlib.blake2b(pickle.dumps(formatted, protocol=5)).digest()
            except Exception:  # noqa: BLE001 (what does not pickle)
                key = None
            if key is not None:
                with _frame_texts_lock:
                    text = _frame_texts.get(key)
                if text is not None:
                    return text
        text = fmt.DataFrameRenderer(formatter).to_string(
            line_width=params["line_width"]
        )
    if not _frame_texts_checked:
        _frame_texts_checked = True
        if text != str(data):
            # Another pandas makes its repr otherwise: none is remembered.
            _LOGGER.warning("pandas makes the text of frames otherwise")
            key = None
    if key is not None:
        with _frame_texts_lock:
            _frame_texts[key] = text  # ty: ignore[invalid-assignment]
            if len(_frame_texts) > _FRAME_TEXTS_MAX:
                del _frame_texts[next(iter(_frame_texts))]
    return cast("str", text)


def _altair_view_hash_parts(subchart: Any) -> tuple[str, str] | None:
    """What Altair hashes to name `subchart` as a view, before and after
    the text of its data."""
    hash_data = {
        "class": subchart.__class__.__name__,
        "mark": getattr(subchart, "mark", None),
        "encoding": getattr(subchart, "encoding", None),
        "data": _DATA_STAND_IN,
        "transform": getattr(subchart, "transform", None),
    }
    text = json.dumps(hash_data, sort_keys=True, default=str)
    stand_in = json.dumps(_DATA_STAND_IN)
    if text.count(stand_in) != 1:
        return None
    prefix, suffix = text.split(stand_in)
    return prefix, suffix


def _altair_view_name(prefix: str, data_text: str, suffix: str, index: int) -> str:
    digest = hashlib.sha256((prefix + data_text + suffix).encode()).hexdigest()[:16]
    return f"view_{digest}_{index}"


def altair_active_theme() -> str:
    """The name of Altair's active theme, which its specs follow."""
    import altair as alt

    alt_theme = alt.themes if altair_version_less_than("5.5.0") else alt.theme
    return cast("str", alt_theme.active)


_altair_fast_validation_installed = False
_altair_patch_lock = threading.Lock()
_altair_transformer_registered = False


def ensure_altair_fast_validation() -> None:
    """Caches Altair's static Vega-Lite schema converters, registries and
    validators so repeated chart construction and validation do not re-hash or
    deep-copy the entire Vega-Lite schema on every channel and chart."""
    global _altair_fast_validation_installed  # noqa: PLW0603
    if _altair_fast_validation_installed:
        return
    schemapi = sys.modules.get("altair.utils.schemapi")
    if schemapi is None:
        return
    with _altair_patch_lock:
        if _altair_fast_validation_installed:
            return
        _install_altair_schema_caches(schemapi)
        _altair_fast_validation_installed = True


def _collect_schema_dict_ids(obj: Any, seen: set[int]) -> None:
    if isinstance(obj, dict):
        obj_id = id(obj)
        if obj_id in seen:
            return
        seen.add(obj_id)
        for val in obj.values():
            if isinstance(val, (dict, list)):
                _collect_schema_dict_ids(val, seen)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _collect_schema_dict_ids(item, seen)


def _install_altair_schema_caches(schemapi: Any) -> None:
    schema_base = getattr(schemapi, "SchemaBase", None)
    from_dict_cls = getattr(schemapi, "_FromDict", None)
    if schema_base is None or from_dict_cls is None:
        return
    # Ensure Vega-Lite schema classes are loaded before indexing static schemas.
    with contextlib.suppress(ImportError):
        import altair as alt  # noqa: F401, PLC0415

    static_ids: set[int] = set()
    pinned_roots: list[Any] = []
    for sub in schemapi._subclasses(schema_base):
        for attr in ("_schema", "_rootschema"):
            val = getattr(sub, attr, None)
            if isinstance(val, dict) and id(val) not in static_ids:
                pinned_roots.append(val)
                _collect_schema_dict_ids(val, static_ids)

    # 1. Cache _FromDict.hash_schema for static Vega-Lite schema dicts.
    orig_hash_schema = from_dict_cls.hash_schema
    hash_cache: dict[tuple[int, bool], int] = {}

    def cached_hash_schema(
        cls: Any, schema: dict[str, Any], use_json: bool = True
    ) -> int:
        key = (id(schema), use_json)
        hit = hash_cache.get(key)
        if hit is not None:
            return hit
        computed: int = orig_hash_schema(schema, use_json)
        if id(schema) in static_ids:
            hash_cache[key] = computed
        return computed

    from_dict_cls.hash_schema = classmethod(cached_hash_schema)

    # 2. Reuse a single _FromDict converter across SchemaBase.from_dict calls
    # until a new SchemaBase subclass is defined.
    subclass_epoch = [0]
    orig_init_subclass = schema_base.__init_subclass__

    def tracked_init_subclass(cls: type[Any], /, **kwargs: Any) -> None:
        del cls
        subclass_epoch[0] += 1
        orig_init_subclass(**kwargs)

    schema_base.__init_subclass__ = classmethod(tracked_init_subclass)
    default_wrapper_func = getattr(
        schema_base._default_wrapper_classes, "__func__", None
    )
    converter_state: list[Any] = [-1, None]

    def cached_from_dict(cls: Any, dct: dict[str, Any], validate: bool = True) -> Any:
        if validate:
            cls.validate(dct)
        if (
            getattr(cls._default_wrapper_classes, "__func__", None)
            is default_wrapper_func
        ):
            epoch = subclass_epoch[0]
            converter = converter_state[1]
            if converter is None or converter_state[0] != epoch:
                converter = from_dict_cls(cls._default_wrapper_classes())
                converter_state[0] = epoch
                converter_state[1] = converter
        else:
            converter = from_dict_cls(cls._default_wrapper_classes())
        return converter.from_dict(dct, cls)

    schema_base.from_dict = classmethod(cached_from_dict)

    # 3. Cache referencing.Registry and resolved $ref schemas for static dicts.
    orig_get_registry = getattr(schemapi, "_get_referencing_registry", None)
    registries: dict[tuple[int, str | None], Any] = {}
    registries_lock = threading.Lock()
    if orig_get_registry is not None:

        def cached_get_registry(
            rootschema: dict[str, Any], json_schema_draft_url: str | None = None
        ) -> Any:
            if id(rootschema) not in static_ids:
                return orig_get_registry(rootschema, json_schema_draft_url)
            key = (id(rootschema), json_schema_draft_url)
            hit = registries.get(key)
            if hit is not None:
                return hit
            built = orig_get_registry(rootschema, json_schema_draft_url)
            with registries_lock:
                return registries.setdefault(key, built)

        schemapi._get_referencing_registry = cached_get_registry

    orig_resolve_refs = getattr(schemapi, "_resolve_references", None)
    resolved_cache: dict[tuple[int, int], dict[str, Any]] = {}
    if orig_resolve_refs is not None:

        def cached_resolve_refs(
            schema: dict[str, Any], rootschema: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            eff_root = rootschema or schema
            if id(schema) in static_ids and id(eff_root) in static_ids:
                key = (id(schema), id(eff_root))
                hit = resolved_cache.get(key)
                if hit is not None:
                    return hit
                res: dict[str, Any] = orig_resolve_refs(schema, rootschema)
                if isinstance(res, dict):
                    _collect_schema_dict_ids(res, static_ids)
                resolved_cache[key] = res
                return res
            return cast("dict[str, Any]", orig_resolve_refs(schema, rootschema))

        schemapi._resolve_references = cached_resolve_refs

    # 4. Cache per-thread compiled jsonschema validators for static schemas.
    orig_get_errors = getattr(schemapi, "_get_errors_from_spec", None)
    use_referencing_fn = getattr(schemapi, "_use_referencing_library", None)
    prepare_refs_fn = getattr(schemapi, "_prepare_references_in_schema", None)
    get_draft_fn = getattr(schemapi, "_get_json_schema_draft_url", None)
    if (
        orig_get_errors is not None
        and use_referencing_fn is not None
        and prepare_refs_fn is not None
        and get_draft_fn is not None
    ):
        import jsonschema.validators  # noqa: PLC0415

        uses_referencing = bool(use_referencing_fn())
        prepared_schemas: dict[int, dict[str, Any]] = {}
        prepared_lock = threading.Lock()
        thread_validators = threading.local()

        def cached_get_errors(
            spec: dict[str, Any],
            schema: dict[str, Any],
            rootschema: dict[str, Any] | None = None,
        ) -> list[Any]:
            eff_root = rootschema or schema
            if id(schema) not in static_ids or id(eff_root) not in static_ids:
                return cast("list[Any]", orig_get_errors(spec, schema, rootschema))
            cache: dict[tuple[int, int], Any] | None = getattr(
                thread_validators, "validators", None
            )
            if cache is None:
                cache = {}
                thread_validators.validators = cache
            key = (id(schema), id(eff_root))
            validator = cache.get(key)
            if validator is None:
                draft_url = get_draft_fn(eff_root)
                validator_cls = jsonschema.validators.validator_for(
                    {"$schema": draft_url}
                )
                v_kwargs: dict[str, Any] = {}
                if hasattr(validator_cls, "FORMAT_CHECKER"):
                    v_kwargs["format_checker"] = validator_cls.FORMAT_CHECKER
                if uses_referencing:
                    prep = prepared_schemas.get(id(schema))
                    if prep is None:
                        prep = prepare_refs_fn(schema)
                        with prepared_lock:
                            prep = prepared_schemas.setdefault(id(schema), prep)
                    v_kwargs["registry"] = schemapi._get_referencing_registry(
                        eff_root, draft_url
                    )
                    target_schema = prep
                else:
                    v_kwargs["resolver"] = (
                        jsonschema.RefResolver.from_schema(rootschema)
                        if rootschema is not None
                        else None
                    )
                    target_schema = schema
                validator = validator_cls(target_schema, **v_kwargs)
                cache[key] = validator
            return list(validator.iter_errors(spec))

        schemapi._get_errors_from_spec = cached_get_errors


def _prewarm_altair_datasets(chart: Any, prewarmed: dict[int, tuple[str, Any]]) -> None:
    """Converts tabular datasets attached to `chart` outside `_altair_globals_lock`
    so threads do not serialize DataFrames to Arrow while holding the global lock."""
    kwds = getattr(chart, "_kwds", None)
    if not isinstance(kwds, dict):
        return
    data = kwds.get("data")
    if (
        data is not None
        and not isinstance(data, (str, dict, list))
        and type(data).__name__ != "UndefinedType"
        and id(data) not in prewarmed
    ):
        with contextlib.suppress(Exception):
            data_bytes = data_util.to_arrow_bytes(data)
            prewarmed[id(data)] = (_blitnoi.dataset_name(data_bytes), data_bytes)
    for comp in ("layer", "hconcat", "vconcat", "concat"):
        children = kwds.get(comp)
        if isinstance(children, (list, tuple)):
            for child in children:
                _prewarm_altair_datasets(child, prewarmed)
    sub_spec = kwds.get("spec")
    if sub_spec is not None:
        _prewarm_altair_datasets(sub_spec, prewarmed)


def _convert_altair_to_vega_lite_spec(altair_chart: Any) -> dict[str, Any]:
    global _altair_transformer_registered  # noqa: PLW0603
    import altair as alt

    ensure_altair_fast_validation()
    alt_theme = alt.themes if altair_version_less_than("5.5.0") else alt.theme
    # Pre-convert tabular datasets before acquiring _altair_globals_lock so
    # Arrow serialization runs concurrently across threads.
    prewarmed: dict[int, tuple[str, Any]] = {}
    _prewarm_altair_datasets(altair_chart, prewarmed)
    datasets: dict[str, Any] = {}
    with _altair_globals_lock:
        if not _altair_transformer_registered:
            alt.data_transformers.register(
                "blitnoi_to_arrow_dataset", _to_arrow_dataset
            )
            _altair_transformer_registered = True
        # The default theme sets sizes, which Streamlit leaves to the browser.
        theme_context = (
            alt_theme.enable("none")
            if alt_theme.active == "default"
            else contextlib.nullcontext()
        )
        transformer = alt.data_transformers.enable(
            "blitnoi_to_arrow_dataset", datasets=datasets, prewarmed=prewarmed
        )
        with theme_context, transformer:  # ty: ignore[invalid-context-manager]
            chart_dict = altair_chart.to_dict(validate=False)
    key = _validation_key(chart_dict)
    if not _was_validated(key):
        # As in Streamlit, an invalid chart raises Altair's error. Validate
        # the already-built dict instead of running to_dict() a second time.
        validate_fn = getattr(altair_chart, "validate", None)
        if callable(validate_fn):
            import jsonschema  # noqa: PLC0415
            from altair.utils.schemapi import SchemaValidationError  # noqa: PLC0415

            try:
                validate_fn(chart_dict)
            except jsonschema.ValidationError as err:
                raise SchemaValidationError(altair_chart, err) from None
        else:
            with _altair_globals_lock:
                theme_context = (
                    alt_theme.enable("none")
                    if alt_theme.active == "default"
                    else contextlib.nullcontext()
                )
                transformer = alt.data_transformers.enable(
                    "blitnoi_to_arrow_dataset",
                    datasets=datasets,
                    prewarmed=prewarmed,
                )
                with theme_context, transformer:  # ty: ignore[invalid-context-manager]
                    chart_dict = altair_chart.to_dict()
        _remember_validated(key)
    # Datasets the chart carries already, as from alt.Chart.from_json, stay.
    existing = chart_dict.get("datasets")
    chart_dict["datasets"] = (
        {**existing, **datasets} if isinstance(existing, dict) else datasets
    )
    return cast("dict[str, Any]", chart_dict)


# Altair checks each spec against the Vega-Lite schema, which takes about as
# long as building the chart. A spec is valid or not whatever its data and
# the names Altair generates, so the specs found valid are remembered by
# their shape, and the next chart of the same shape is not checked again.
_VALIDATED_SPECS_MAX = 1024
_validated_specs: dict[bytes, None] = {}
_validated_specs_lock = threading.Lock()
# The names Altair gives parameters and views, from counters and hashes of
# the data: "param_3", "view_e53dc89cc3cb56ed_0".
_GENERATED_NAME = re.compile(r"^(param|view)(?:_[0-9a-f]+)?_\d+$")


def _validation_key(spec: dict[str, Any]) -> bytes:
    """What the schema sees of `spec`: without the names of its datasets and
    the names Altair generated, which change from one run to the next."""

    def shape(value: Any) -> Any:
        if isinstance(value, dict):
            if len(value) == 1 and "name" in value and isinstance(value["name"], str):
                name = value["name"]
                if name.startswith(("param_", "view_")):
                    return {"name": _GENERATED_NAME.sub(r"\1", name)}
                return value
            return {
                key: {"name": ""}
                if key == "data" and isinstance(item, dict) and item.keys() == {"name"}
                else shape(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [shape(item) for item in value]
        if isinstance(value, str):
            if value.startswith(("param_", "view_")):
                return _GENERATED_NAME.sub(r"\1", value)
            return value
        return value

    raw = _json.dumpb(shape(spec), default=repr, sort_keys=True)
    return hashlib.blake2b(raw, digest_size=16).digest()


def _was_validated(key: bytes) -> bool:
    with _validated_specs_lock:
        return key in _validated_specs


def _remember_validated(key: bytes) -> None:
    with _validated_specs_lock:
        _validated_specs[key] = None
        if len(_validated_specs) > _VALIDATED_SPECS_MAX:
            del _validated_specs[next(iter(_validated_specs))]


def _to_arrow_dataset(
    data: Any,
    datasets: dict[str, Any],
    prewarmed: dict[int, tuple[str, Any]] | None = None,
) -> dict[str, str]:
    """Altair's data transformer, which stores the chart's data under a name
    that its content gives. A table is serialized to Arrow; GeoJSON and
    TopoJSON are kept as they are, so that the geometry is not flattened."""
    if prewarmed is not None:
        hit = prewarmed.get(id(data))
        if hit is not None:
            name, data_bytes = hit
            datasets[name] = data_bytes
            return {"name": name}
    # A GeoPandas frame, or anything with `__geo_interface__`, is neither a
    # dict nor a list, so it still goes through Arrow.
    if _is_geojson_or_topojson(data):
        # The same transport as the spec, `json.dumps` without a fallback,
        # so that a value that is not JSON fails here rather than later.
        # Streamlit hashes that text.
        name = hashlib.blake2b(
            json.dumps(data, sort_keys=True).encode(), digest_size=16
        ).hexdigest()
        datasets[name] = data
    else:
        data_bytes = data_util.to_arrow_bytes(data)
        # Streamlit names the dataset by the hash of its bytes.
        name = _blitnoi.dataset_name(data_bytes)
        datasets[name] = data_bytes
    return {"name": name}


def _extract_selection_parameters(spec: dict[str, Any]) -> set[str]:
    """The names of the selection parameters, in every view of the chart."""
    if not spec:
        return set()
    names: set[str] = set()
    if "params" in spec and isinstance(spec["params"], list):
        for param in spec["params"]:
            if isinstance(param, dict) and param.get("name") and param.get("select"):
                names.add(param["name"])
    for key in ("layer", "hconcat", "vconcat", "concat"):
        if key in spec and isinstance(spec[key], list):
            for child in spec[key]:
                if isinstance(child, dict):
                    names.update(_extract_selection_parameters(child))
    if "spec" in spec and isinstance(spec["spec"], dict):
        names.update(_extract_selection_parameters(spec["spec"]))
    return names


def _parse_selection_mode(
    spec: dict[str, Any], selection_mode: str | Iterable[str] | None
) -> list[str]:
    all_selection_params = _extract_selection_parameters(spec)
    if not all_selection_params:
        raise StreamlitAPIException(
            "Selections are activated, but the provided chart spec does not "
            "have any selections defined. To add selections to `st.altair_chart`, "
            "check out the documentation "
            "[here](https://altair-viz.github.io/user_guide/interactions.html#selections-capturing-chart-interactions)."
            " For adding selections to `st.vega_lite_chart`, take a look "
            "at the specification [here](https://vega.github.io/vega-lite/docs/selection.html).",
            error_id="vega-on-select-without-spec-selections",
        )
    if selection_mode is None:
        return sorted(all_selection_params)
    if isinstance(selection_mode, str):
        selection_mode = [selection_mode]
    for selection_name in selection_mode:
        if selection_name not in all_selection_params:
            raise StreamlitAPIException(
                f"Selection parameter '{selection_name}' is not defined in the chart "
                f"spec. Available selection parameters are: {all_selection_params}.",
                error_id="vega-selection-parameter-not-defined",
            )
    return sorted(selection_mode)


_COUNTER_PATTERNS = {
    "param_": re.compile(r'"param_[0-9a-f]+(?:_[0-9]+)?"'),
    "view_": re.compile(r'"view_[0-9a-f]+(?:_[0-9]+)?"'),
}
_COMPOSITION_SPEC_RE = re.compile(r'"(?:vconcat|hconcat|facet|layer|concat|repeat)"')


def _reset_counter_pattern(prefix: str, vega_spec: str) -> str:
    """Names Altair generates, numbered from 1 in order of appearance."""
    pattern = _COUNTER_PATTERNS.get(prefix) or re.compile(
        rf'"{prefix}[0-9a-f]+(?:_[0-9]+)?"'
    )
    if matches := list(dict.fromkeys(pattern.findall(vega_spec))):
        # Replacements are marked, so that none is replaced twice.
        replacement_prefix = "__replace_prefix_o9hd101n22e1__"
        for counter, match in enumerate(matches, start=1):
            vega_spec = vega_spec.replace(
                match, f'"{replacement_prefix}{prefix}{counter}"'
            )
        vega_spec = vega_spec.replace(replacement_prefix, "")
    return vega_spec


_STABILIZE_UNSET: Any = object()


def _stabilize_vega_spec_dict(spec: dict[str, Any]) -> str:
    """Serializes `spec` with `json.dumps` and renumbers Altair's generated
    parameter and view names without re-parsing the JSON in the common case."""
    datasets: Any = _STABILIZE_UNSET
    geo_values: Any = _STABILIZE_UNSET
    data_spec = spec.get("data")
    has_geo_values = (
        isinstance(data_spec, dict)
        and "values" in data_spec
        and _is_geojson_or_topojson(data_spec["values"])
    )
    if "datasets" in spec:
        datasets = spec.pop("datasets")
    if has_geo_values and isinstance(data_spec, dict):
        geo_values = data_spec.pop("values")

    vega_spec = json.dumps(spec)
    if '"params"' in vega_spec:
        vega_spec = _reset_counter_pattern("param_", vega_spec)
    if _COMPOSITION_SPEC_RE.search(vega_spec):
        vega_spec = _reset_counter_pattern("view_", vega_spec)

    if datasets is not _STABILIZE_UNSET or geo_values is not _STABILIZE_UNSET:
        if datasets is not _STABILIZE_UNSET:
            spec["datasets"] = datasets
        if geo_values is not _STABILIZE_UNSET and isinstance(data_spec, dict):
            data_spec["values"] = geo_values
        restored = _json.loads(vega_spec)
        if datasets is not _STABILIZE_UNSET:
            restored["datasets"] = datasets
        if geo_values is not _STABILIZE_UNSET:
            data = restored.setdefault("data", {})
            if isinstance(data, dict):
                data["values"] = geo_values
        vega_spec = json.dumps(restored)
    return vega_spec


def _stabilize_vega_json_spec(vega_spec: str) -> str:
    """The spec with the names Altair counts across the process renumbered,
    so that it stays the same across runs and sessions."""
    # Fast path when neither `datasets` nor GeoJSON `values` can appear.
    if '"datasets"' not in vega_spec and '"values"' not in vega_spec:
        if '"params"' in vega_spec:
            vega_spec = _reset_counter_pattern("param_", vega_spec)
        if _COMPOSITION_SPEC_RE.search(vega_spec):
            vega_spec = _reset_counter_pattern("view_", vega_spec)
        return vega_spec
    try:
        parsed = _json.loads(vega_spec)
    except _json.JSONDecodeError:
        if '"params"' in vega_spec:
            vega_spec = _reset_counter_pattern("param_", vega_spec)
        if _COMPOSITION_SPEC_RE.search(vega_spec):
            vega_spec = _reset_counter_pattern("view_", vega_spec)
        return vega_spec
    if isinstance(parsed, dict):
        return _stabilize_vega_spec_dict(parsed)
    return vega_spec
