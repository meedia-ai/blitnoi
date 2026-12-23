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
# Parts adapted from Streamlit 1.67's `streamlit.elements.echarts_chart` for
# Blitnoï.
"""`st.echarts_chart`, with the signature and rules of Streamlit 1.67.

The option object goes to the browser as JSON, which ECharts renders, and the
dataframes of its `dataset.source` as Arrow tables, which the browser puts
back in their place. Only JSON-compatible options are supported: JavaScript
callbacks, and the chart families that need them or an ECharts extension, are
refused here, where the cause can be named, rather than drawn as an empty
chart. With `on_select`, the chart is a widget that returns the selection.
"""

from __future__ import annotations

import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
import logging
import math
import re
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _alt, _blitnoi, _docs, _json
from blitnoi._commands import _check_height, _check_width
from blitnoi._dataframe_util import (
    arrow_conversion_errors,
    is_dataframe_like,
    to_arrow_bytes,
)
from blitnoi._state import current, element_id, session_state, user_key
from blitnoi._vega_charts import ReadOnlyAttributeDictionary
from blitnoi._widgets import _callback, _register
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitDataframeConversionError,
    StreamlitInvalidParameterTypeError,
    StreamlitValueAssignmentNotAllowedError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)

# An ECharts option has no size of its own, so "content" resolves to these.
# The height is the frontend's `theme.sizes.defaultChartHeight`, so that an
# ECharts chart lines up with the Vega-based ones; there is no matching
# width, so that one is a plain fallback.
_DEFAULT_CONTENT_WIDTH = 700
_DEFAULT_CONTENT_HEIGHT = 350

# pyecharts fills `InitOpts` with these whether or not the author chose a
# size, so they are read as "unset".
_PYECHARTS_DEFAULT_WIDTH = "900px"
_PYECHARTS_DEFAULT_HEIGHT = "500px"

# Series of the ECharts GL extension, which is not bundled: ECharts draws
# nothing for them and only writes to the browser's console.
_GL_SERIES_TYPES = frozenset(
    {
        "bar3D",
        "flowGL",
        "globe",
        "graphGL",
        "line3D",
        "lines3D",
        "linesGL",
        "map3D",
        "polygons3D",
        "scatter3D",
        "scatterGL",
        "surface",
    }
)
# Components of that same extension, which are top-level option keys.
_GL_COMPONENT_KEYS = frozenset({"geo3D", "globe", "grid3D", "mapbox3D", "maptalks3D"})
# Series of other extensions, and the package each needs.
_EXTENSION_SERIES_TYPES = {
    "liquidFill": "echarts-liquidfill",
    "wordCloud": "echarts-wordcloud",
}

# A bare `function (...)`, as pyecharts' `dump_options` writes one. Looking
# for "function" alone would call a parse failure that merely mentions the
# word a callback.
_BARE_JS_FUNCTION = re.compile(r"\bfunction\s*\(")
# pyecharts' `JsCode` wraps JavaScript as `--x_x--<code>--x_x--`.
_PYECHARTS_JSCODE_SENTINEL = "--x_x--"
# A pixel size, as pyecharts writes one.
_PIXELS = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*px\s*$")

_RENDERERS = {"canvas": 0, "svg": 1}

# The named formats a tooltip `valueFormatter` takes, those of `st.metric`.
_NAMED_NUMBER_FORMATS = frozenset(
    {
        "plain",
        "localized",
        "dollar",
        "euro",
        "yen",
        "percent",
        "compact",
        "scientific",
        "engineering",
        "accounting",
        "bytes",
    }
)
# One token of a printf format: literal text, an escaped `%%`, or a
# placeholder, as the browser's sprintf parses them.
# The axis components whose `axisLabel` and `axisPointer.label` formatters
# take number formats, as the browser converts them.
_NUMBER_FORMAT_AXIS_KEYS = (
    "xAxis",
    "yAxis",
    "radiusAxis",
    "angleAxis",
    "singleAxis",
    "parallelAxis",
)

_PRINTF_TOKEN = re.compile(
    r"[^%]+|%%|(?P<placeholder>%(?:[1-9][0-9]*\$|\([^)]+\))?\+?(?:0|'[^$])?-?"
    r"[,_]?[0-9]*(?:\.[0-9]+)?[b-gijostTuvxX])"
)


class EChartsSelectionState(ReadOnlyAttributeDictionary):
    """The selection of an ECharts chart: `selected`, the selected data by
    series, and `areas`, the brushed regions."""


class EChartsState(ReadOnlyAttributeDictionary):
    """What a chart with selections returns: its `selection`."""

    def __getitem__(self, key: Any) -> Any:
        if key == "selection":
            item = dict.__getitem__(self, key)
            if not isinstance(item, EChartsSelectionState):
                item = EChartsSelectionState(item)
                # Kept, so that the same instance comes back each time.
                dict.__setitem__(self, key, item)
            return item
        return super().__getitem__(key)


class _EChartsChartSelectionSerde:
    def deserialize(self, ui_value: str | None) -> EChartsState:
        empty: dict[str, Any] = {"selection": {"selected": [], "areas": []}}
        state: Any = empty if ui_value is None else _json.loads(ui_value)
        if "selection" not in state:
            state = empty
        else:
            state["selection"].setdefault("selected", [])
            state["selection"].setdefault("areas", [])
        state["selection"] = EChartsSelectionState(state["selection"])
        return EChartsState(state)

    def serialize(self, selection_state: EChartsState) -> str:
        return json.dumps(selection_state)


def _js_callback_error() -> StreamlitAPIException:
    return StreamlitAPIException(
        "The provided ECharts spec contains JavaScript callbacks (e.g. "
        "`function` values or `JsCode`), which `st.echarts_chart` does not "
        "support. Only JSON-compatible option objects are supported. Use "
        "ECharts string-template formatters instead of JavaScript functions.",
        error_id="echarts-js-callbacks-not-supported",
    )


def _unparsed_suffix_looks_like_js_callback(raw: str, error: BaseException) -> bool:
    """Whether a parse failure looks like a JavaScript function rather than
    bad JSON. Only the part that was not parsed counts, so that a `=>` inside
    a string that was already read is not taken for a callback."""
    start = error.pos if isinstance(error, _json.JSONDecodeError) else 0
    rest = raw[start:]
    return _BARE_JS_FUNCTION.search(rest) is not None or "=>" in rest


def _contains_pyecharts_jscode(value: Any) -> bool:
    """Whether any string is a pyecharts `JsCode`. A label that merely
    contains the sentinel is not one."""
    if isinstance(value, str):
        stripped = value.strip()
        return (
            stripped.startswith(_PYECHARTS_JSCODE_SENTINEL)
            and stripped.endswith(_PYECHARTS_JSCODE_SENTINEL)
            and len(stripped) > 2 * len(_PYECHARTS_JSCODE_SENTINEL)
        )
    if isinstance(value, dict):
        return any(_contains_pyecharts_jscode(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_pyecharts_jscode(item) for item in value)
    return False


def _loads_json_option(raw: str) -> Any:
    try:
        option = _json.loads(raw)
    except (TypeError, ValueError) as error:  # a JSONDecodeError too
        if _unparsed_suffix_looks_like_js_callback(raw, error):
            raise _js_callback_error() from error
        raise StreamlitAPIException(
            "The provided ECharts spec could not be parsed as JSON. "
            "`st.echarts_chart` only supports JSON-compatible option objects.",
            error_id="echarts-spec-invalid-json",
        ) from error
    # `dump_options_with_quotes` writes valid JSON whose strings still hold
    # the `--x_x--` encoding, so the parsed values are what is checked.
    if _contains_pyecharts_jscode(option):
        raise _js_callback_error()
    return option


def _convert_single_dataset(
    dataset: dict[str, Any], arrow_datasets: dict[str, bytes]
) -> None:
    """Puts a dataframe-like `source` in `arrow_datasets` under the hash of
    its Arrow table, and leaves `{"name": <hash>}` in its place, so that the
    same frame twice is sent once."""
    source = dataset.get("source")
    if source is None or not is_dataframe_like(source):
        return
    conversion_errors: tuple[type[BaseException], ...] = (
        StreamlitDataframeConversionError,
        *arrow_conversion_errors(),
        TypeError,
        ValueError,
    )
    try:
        data = to_arrow_bytes(source)
    except conversion_errors as error:
        raise StreamlitDataframeConversionError(
            "The provided ECharts `dataset.source` could not be converted for "
            "display. Convert or drop the columns that cannot be serialized "
            "(for example, cast object columns to strings, or call "
            f"`.sparse.to_dense()` on sparse columns).\n\n{error}",
            error_id="echarts-dataset-not-arrow-serializable",
        ) from error
    # Streamlit's `calc_hash`.
    name = _blitnoi.dataset_name(data)
    arrow_datasets.setdefault(name, data)
    dataset["source"] = {"name": name}


def _iter_sequence_entries(value: Any, key: str) -> Iterator[Any]:
    if value is None:
        return
    if not isinstance(value, (list, tuple)):
        raise StreamlitAPIException(
            f"The provided ECharts spec has a `{key}` value that is not a list. "
            "`st.echarts_chart` only supports JSON-compatible option objects.",
            error_id="echarts-spec-invalid-structure",
        )
    yield from value


def _iter_media_options(option: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for entry in _iter_sequence_entries(option.get("media"), "media"):
        if isinstance(entry, dict):
            media_option = entry.get("option")
            if isinstance(media_option, dict):
                yield media_option


def _iter_option_variants(option: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The option itself, and its timeline and media variants: a timeline
    keeps the chart under `baseOption` and its ticks under `options`, and a
    responsive spec keeps its breakpoints under `media[*].option`."""
    yield option
    yield from _iter_media_options(option)
    base_option = option.get("baseOption")
    if isinstance(base_option, dict):
        yield base_option
        yield from _iter_media_options(base_option)
    for timeline_option in _iter_sequence_entries(option.get("options"), "options"):
        if isinstance(timeline_option, dict):
            yield timeline_option
            yield from _iter_media_options(timeline_option)


def _iter_config_entries(value: Any) -> Iterator[dict[str, Any]]:
    """The dicts of a value that is one dict or a list of them, as `series`
    and `tooltip` are."""
    if isinstance(value, dict):
        yield value
    elif isinstance(value, (list, tuple)):
        for entry in value:
            if isinstance(entry, dict):
                yield entry


def _iter_series(option: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for variant in _iter_option_variants(option):
        yield from _iter_config_entries(variant.get("series"))


def _enables_selection(option: dict[str, Any]) -> bool:
    """Whether the option sets up a selection ECharts can report: a series'
    `selectedMode`, a `brush`, or a toolbox brush. `legend.selectedMode` is
    another feature, and does not count."""
    for variant in _iter_option_variants(option):
        if "brush" in variant:
            return True
        toolbox = variant.get("toolbox")
        for entry in toolbox if isinstance(toolbox, (list, tuple)) else [toolbox]:
            if (
                isinstance(entry, dict)
                and isinstance(feature := entry.get("feature"), dict)
                and "brush" in feature
            ):
                return True
    return any(series.get("selectedMode") for series in _iter_series(option))


def _check_supported_features(option: dict[str, Any]) -> None:
    """Refuses what this version cannot draw. ECharts fails these late and
    unhelpfully: a GL series draws nothing and only writes to the console,
    and a geo chart raises a TypeError of its own."""
    uses_geo = any(
        "geo" in variant for variant in _iter_option_variants(option)
    ) or any(series.get("coordinateSystem") == "geo" for series in _iter_series(option))

    gl_components = sorted(
        component
        for variant in _iter_option_variants(option)
        for component in _GL_COMPONENT_KEYS & variant.keys()
    )
    if gl_components:
        raise StreamlitAPIException(
            f"The provided ECharts spec uses the `{gl_components[0]}` component, "
            "which requires the ECharts GL extension. `st.echarts_chart` does not "
            "support 3D or WebGL charts.",
            error_id="echarts-gl-series-not-supported",
        )

    for series in _iter_series(option):
        series_type = series.get("type")
        if series_type in _GL_SERIES_TYPES:
            raise StreamlitAPIException(
                f"The provided ECharts spec uses the `{series_type}` series, which "
                "requires the ECharts GL extension. `st.echarts_chart` does not "
                "support 3D or WebGL charts.",
                error_id="echarts-gl-series-not-supported",
            )
        if isinstance(series_type, str) and (
            extension := _EXTENSION_SERIES_TYPES.get(series_type)
        ):
            raise StreamlitAPIException(
                f"The provided ECharts spec uses the `{series_type}` series, which "
                f"requires the `{extension}` extension. `st.echarts_chart` bundles "
                "only core ECharts, so this chart would render empty.",
                error_id="echarts-extension-series-not-supported",
            )
        if series_type == "map":
            uses_geo = True
        if series_type == "custom":
            raise StreamlitAPIException(
                "The provided ECharts spec uses a `custom` series, which requires "
                "a JavaScript `renderItem` callback. `st.echarts_chart` only "
                "supports JSON-compatible option objects, so custom series are not "
                "supported.",
                error_id="echarts-custom-series-not-supported",
            )

    if uses_geo:
        raise StreamlitAPIException(
            "The provided ECharts spec uses a map or geo coordinate system, which "
            "requires registering GeoJSON map data. `st.echarts_chart` does not "
            "support map charts.",
            error_id="echarts-map-charts-not-supported",
        )


def _iter_tooltips(option: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The top-level and series tooltips of every variant; not those of data
    items, which the browser does not read either."""
    for variant in _iter_option_variants(option):
        yield from _iter_config_entries(variant.get("tooltip"))
    for series in _iter_series(option):
        yield from _iter_config_entries(series.get("tooltip"))


def _is_printf_format(value: str) -> bool:
    """Whether `value` parses as printf with at least one placeholder."""
    has_placeholder = False
    position = 0
    while position < len(value):
        token = _PRINTF_TOKEN.match(value, position)
        if token is None:
            return False
        has_placeholder = has_placeholder or token["placeholder"] is not None
        position = token.end()
    return has_placeholder


def _is_number_format(value: Any) -> bool:
    return isinstance(value, str) and (
        value in _NAMED_NUMBER_FORMATS or _is_printf_format(value)
    )


def _warn_on_unsupported_value_formatters(option: dict[str, Any]) -> None:
    """Logs the tooltip `valueFormatter`s that are not number formats, which
    the browser drops."""
    for tooltip in _iter_tooltips(option):
        value_formatter = tooltip.get("valueFormatter")
        if value_formatter is None or _is_number_format(value_formatter):
            continue
        message = (
            "The provided ECharts spec sets a tooltip `valueFormatter` of "
            f"{value_formatter!r}, which is not a number format, so Blitnoï "
            "ignores it and uses the default tooltip formatting. Use a named "
            'format such as "dollar" or "compact", or a printf-style string '
            'such as "%.2f" (for example, "%.2f €" instead of "{value} €").'
        )
        _LOGGER.warning("%s", message, stack_info=True)


def _iter_label_formatters(option: dict[str, Any]) -> Iterator[Any]:
    """The formatters of the labels that take number formats, in every
    variant: `axisLabel` and `axisPointer.label` of each axis, `label` and
    `endLabel` of each series, where the browser converts them."""
    for variant in _iter_option_variants(option):
        labels: list[Any] = []
        for axis_key in _NUMBER_FORMAT_AXIS_KEYS:
            for axis in _iter_config_entries(variant.get(axis_key)):
                labels.append(axis.get("axisLabel"))
                axis_pointer = axis.get("axisPointer")
                if isinstance(axis_pointer, dict):
                    labels.append(axis_pointer.get("label"))
        for series in _iter_config_entries(variant.get("series")):
            labels.extend((series.get("label"), series.get("endLabel")))
        for label in labels:
            if isinstance(label, dict):
                yield label.get("formatter")


def _warn_on_malformed_label_number_formats(option: dict[str, Any]) -> None:
    """Logs the label formatters with an unescaped `%` that are neither a
    number format nor an ECharts template: ECharts prints them as they are on
    every tick or label, likely a mistyped number format."""
    for formatter in _iter_label_formatters(option):
        if (
            not isinstance(formatter, str)
            or "{" in formatter
            or "%" not in formatter.replace("%%", "")
            or _is_number_format(formatter)
        ):
            continue
        message = (
            "The provided ECharts spec sets an axis or series label `formatter` "
            f"of {formatter!r}, which is neither a number format nor an ECharts "
            "template, so ECharts shows it as literal text. Use a named format "
            'such as "percent", a printf-style string such as "%.1f%%", or a '
            'template such as "{value}%".'
        )
        _LOGGER.warning("%s", message, stack_info=True)


def _convert_dataset_sources(option: dict[str, Any]) -> dict[str, bytes]:
    """Turns every dataframe-like `dataset.source` into a named Arrow
    dataset, and returns them by name, in the order found. The `dataset` may
    be one object or a list of them, and a timeline or a responsive spec
    nests them in its variants."""
    arrow_datasets: dict[str, bytes] = {}
    for variant in _iter_option_variants(option):
        dataset = variant.get("dataset")
        if isinstance(dataset, dict):
            _convert_single_dataset(dataset, arrow_datasets)
        elif isinstance(dataset, (list, tuple)):
            for entry in dataset:
                if isinstance(entry, dict):
                    _convert_single_dataset(entry, arrow_datasets)
    return arrow_datasets


def _author_aria_label_description(option: dict[str, Any]) -> str | None:
    """The option's own `aria.label.description`, if not blank, from the
    root or a timeline or media variant."""
    for variant in _iter_option_variants(option):
        aria = variant.get("aria")
        if not isinstance(aria, dict):
            continue
        label = aria.get("label")
        if not isinstance(label, dict):
            continue
        description = label.get("description")
        if isinstance(description, str) and description.strip():
            return description
    return None


def _copy_option(value: Any) -> Any:
    """A copy of the dicts that may be changed, leaving the dataframes of
    `dataset.source` where they are: a deep copy would copy them for nothing,
    and fail on the ones that cannot be deep-copied. Plain arrays, such as
    `series.data`, are shared with the caller's object."""
    if isinstance(value, dict):
        copied: dict[str, Any] = {}
        for key, item in value.items():
            if key == "source" and is_dataframe_like(item):
                copied[key] = item
            else:
                copied[key] = _copy_option(item)
        return copied
    if isinstance(value, (list, tuple)):
        if any(isinstance(item, dict) for item in value):
            items = [_copy_option(item) for item in value]
            return items if isinstance(value, list) else tuple(items)
        return value
    return value


def _normalize_spec(spec: Any) -> tuple[dict[str, Any], dict[str, bytes]]:
    """The `spec` as a JSON-compatible option dict, from a mapping, a JSON
    string, or a pyecharts chart, which is recognized by its `dump_options`;
    and the Arrow datasets its `dataset.source`s name."""
    if isinstance(spec, str):
        option = _loads_json_option(spec)
    elif isinstance(spec, Mapping):
        option = _copy_option(dict(spec))
    elif callable(getattr(spec, "dump_options", None)):
        option = _loads_json_option(spec.dump_options())
    else:
        raise StreamlitInvalidParameterTypeError(
            "spec", type(spec).__name__, ["dict", "str", "pyecharts chart"]
        )

    if not isinstance(option, dict):
        raise StreamlitInvalidParameterTypeError(
            "spec",
            type(option).__name__,
            ["dict"],
            detail="An ECharts spec must be a JSON object (mapping).",
        )

    _check_supported_features(option)
    _warn_on_unsupported_value_formatters(option)
    _warn_on_malformed_label_number_formats(option)
    return option, _convert_dataset_sources(option)


def _to_json_value(value: object) -> object:
    """A value JSON has no type for, converted as `dataset.source` converts
    it in the browser; `json.dumps` calls it for those values only.

    NumPy scalars become their Python value; naive datetimes keep their
    wall-clock time, aware ones become UTC with a trailing `Z`; dates become
    `YYYY-MM-DD`, times `HH:mm:ss[.sss]` without their tzinfo (a time has no
    date to shift); durations become milliseconds and a `Decimal` a float.
    Missing values, arrays and other objects raise.
    """
    import numpy as np
    import pandas as pd

    # pd.NaT subclasses datetime, and its isoformat() returns "NaT".
    if value is pd.NaT or (
        isinstance(value, (np.datetime64, np.timedelta64)) and np.isnat(value)
    ):
        raise ValueError("NaT is not JSON-serializable.")
    if isinstance(value, np.datetime64):
        return np.datetime_as_string(value, unit="ms")
    if isinstance(value, np.timedelta64):
        return float(value / np.timedelta64(1, "ms"))
    if isinstance(value, np.generic):
        item = value.item()
        # np.longdouble.item() is another np.longdouble, for which json would
        # call this hook forever.
        if isinstance(item, np.generic):
            raise TypeError(f"{type(value).__name__} is not JSON-serializable.")
        return item
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            return value.isoformat(timespec="milliseconds")
        utc_value = value.astimezone(UTC).replace(tzinfo=None)
        return f"{utc_value.isoformat(timespec='milliseconds')}Z"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        text = value.replace(tzinfo=None).isoformat(timespec="milliseconds")
        return text.removesuffix(".000")
    if isinstance(value, timedelta):
        return value / timedelta(milliseconds=1)
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON-serializable.")


def _find_unserializable_value(value: Any, path: str) -> tuple[str, Any] | None:
    """The option path and value of the first value JSON refuses, or None
    when no single value is to blame, as with a key that is not a string."""
    if isinstance(value, float):
        return None if math.isfinite(value) else (path, value)
    if value is None or isinstance(value, (str, int)):
        return None
    if isinstance(value, dict):
        for key, item in value.items():
            found = _find_unserializable_value(
                item, f"{path}.{key}" if path else str(key)
            )
            if found is not None:
                return found
        return None
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found = _find_unserializable_value(item, f"{path}[{index}]")
            if found is not None:
                return found
        return None
    try:
        converted = _to_json_value(value)
    except (TypeError, ValueError):
        return path, value
    # A converted value can still be NaN, as `np.float32("nan")` is.
    return _find_unserializable_value(converted, path)


def _describe_unserializable_value(value: Any) -> str:
    """Names a value JSON refuses, and how to fix it."""
    import numpy as np
    import pandas as pd

    if isinstance(value, float):
        name = "NaN" if math.isnan(value) else repr(value)
        return f"`{name}`. Use `None` for missing or non-finite numbers"
    value_type = type(value)
    module = value_type.__module__.split(".")[0]
    type_name = (
        value_type.__qualname__
        if module == "builtins"
        else f"{module}.{value_type.__qualname__}"
    )
    description = f"a `{type_name}`"
    if (
        value is pd.NaT
        or value is pd.NA
        or (isinstance(value, (np.datetime64, np.timedelta64)) and np.isnat(value))
    ):
        return f"{description}. Use `None` for missing values"
    if is_dataframe_like(value):
        return (
            f"{description}. Only `dataset.source` accepts dataframes and "
            "arrays, so pass the data there"
        )
    if callable(value):
        return (
            f"{description}. Use an ECharts string template such as "
            '`"{b}: {c}"` instead of a callback'
        )
    return f"{description}. Convert it to a plain Python value"


def _serialize_option(option: dict[str, Any]) -> str:
    """The option as JSON. NumPy and pandas scalars, datetimes, durations and
    `Decimal`s are converted (`_to_json_value`); a callback, an arbitrary
    object, an array, a missing value or a non-finite number raises here,
    named, instead of reaching the browser as a string."""
    try:
        return json.dumps(
            option, allow_nan=False, separators=(",", ":"), default=_to_json_value
        )
    except (TypeError, ValueError) as error:
        try:
            unserializable = _find_unserializable_value(option, "")
        except RecursionError:
            # A circular reference has no single value to name.
            unserializable = None
        detail = ""
        if unserializable is not None:
            path, value = unserializable
            detail = f" `{path}` is {_describe_unserializable_value(value)}."
        raise StreamlitAPIException(
            f"The provided ECharts spec is not JSON-serializable.{detail} "
            "`st.echarts_chart` only supports JSON-compatible option objects. "
            "NumPy and pandas scalars, datetimes, durations, and `Decimal` "
            "values are converted anywhere in the option. Pass chart data, "
            "including arrays and Series, as a dataframe in `dataset.source`, "
            "which turns missing values into `null`. "
            "Elsewhere (for example `series.data`), use plain Python lists and "
            "`None` for missing values.",
            error_id="echarts-spec-not-json-serializable",
        ) from error


def _chart_dimension(value: Any, library_default: str, parameter: str) -> Any:
    """A pyecharts chart's own `InitOpts` width or height: a size in pixels,
    "stretch" for a full one, or None to use Blitnoï's default."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if value > 0 else None
    if not isinstance(value, str):
        return None

    dimension = value.strip()
    if not dimension:
        return None
    if dimension == library_default:
        # pyecharts' own default, not a size the author chose.
        return None
    if dimension == "100%":
        return "stretch"

    match = _PIXELS.match(dimension)
    if match:
        pixels = int(float(match.group(1)))
        return pixels if pixels > 0 else None

    # Any other CSS unit has no meaning here, and pyecharts may have set it
    # without the author, so the default takes over instead of raising.
    _LOGGER.warning(
        "The pyecharts chart passed to `st.echarts_chart` sets an unsupported "
        "`%s` of %r. Only pixel values and `100%%` are supported, so Blitnoï's "
        "default is used instead. Set the `%s` parameter of `st.echarts_chart` "
        "to size the chart explicitly.",
        parameter,
        dimension,
        parameter,
        stack_info=True,
    )
    return None


def _content_width(width: Any, spec: Any) -> Any:
    if width != "content":
        return width
    dimension = _chart_dimension(
        getattr(spec, "width", None), _PYECHARTS_DEFAULT_WIDTH, "width"
    )
    return _DEFAULT_CONTENT_WIDTH if dimension is None else dimension


def _content_height(height: Any, spec: Any) -> Any:
    if height != "content":
        return height
    dimension = _chart_dimension(
        getattr(spec, "height", None), _PYECHARTS_DEFAULT_HEIGHT, "height"
    )
    return _DEFAULT_CONTENT_HEIGHT if dimension is None else dimension


@_docs.extends(_docs.callback("on_select"))
def echarts_chart(
    self: DeltaGenerator,
    spec: Any,
    *,
    width: int | str = "stretch",
    height: int | str = "content",
    theme: str | None = "streamlit",
    key: str | int | None = None,
    on_select: str | Callable[..., Any] = "ignore",
    renderer: str = "canvas",
    alt: str | None = None,
) -> Any:
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True)
    if theme not in {"streamlit", None}:
        raise StreamlitValueError("theme", ["'streamlit'", "None"])
    if renderer not in _RENDERERS:
        raise StreamlitValueError("renderer", ["'canvas'", "'svg'"])
    if not callable(on_select) and not (
        isinstance(on_select, str) and on_select in {"rerun", "ignore"}
    ):
        raise StreamlitValueError(
            "on_select", ["'rerun'", "'ignore'", "a callback function"]
        )

    key = None if key is None else str(key)
    selecting = on_select != "ignore"
    callback = None
    if selecting:
        callback, _ = _callback(self, on_select if callable(on_select) else None)
        if key is not None:
            user_key(key)
            if current() is not None and session_state().is_set_this_run(key):
                raise StreamlitValueAssignmentNotAllowedError(key)

    option, arrow_datasets = _normalize_spec(spec)
    alt = _alt.normalize_alt(alt)
    # The browser gives the text to ECharts as the aria description.
    existing_description = (
        _author_aria_label_description(option) if alt is not None else None
    )
    if existing_description:
        _LOGGER.warning(
            "The ECharts option already sets aria.label.description=%r. "
            "The alt=%r parameter overrides it for the accessible name.",
            existing_description,
            alt,
            stack_info=True,
        )
    if selecting and not _enables_selection(option):
        # The chart draws, but can never return a selection.
        _LOGGER.warning(
            "`st.echarts_chart` has selections activated through `on_select`, "
            "but the provided spec doesn't enable any: no series sets "
            "`selectedMode`, there is no `brush` component, and no "
            "`toolbox.feature.brush`. The chart will render, but it will never "
            "return a selection.",
            stack_info=True,
        )
    spec_json = _serialize_option(option)

    # The backend only resolves "content"; the browser lays the rest out.
    final_width = _content_width(width, spec)
    final_height = _content_height(height, spec)
    form_id = self._current_form_id() if selecting else ""

    # A chart with selections is a widget, and has an ID. So has a chart
    # with a key, from which the browser takes the `st-key-<key>` CSS class
    # and a stable identity across reruns, so that ECharts does not remount
    # and replay its entry animation. Without either, it has no ID.
    chart_id = ""
    if selecting or key is not None:
        chart_id = element_id(
            "echarts_chart",
            user_key=key,
            # A keyed chart keeps its ID across changes of data, theme and
            # renderer, but not of `on_select`, so that the browser drops
            # the selection then. Without a key, a widget's ID changes with
            # any parameter, its data included through the spec's hashes.
            key_as_main_identity=(
                frozenset({"is_selection_activated"}) if selecting else True
            ),
            dg=self if selecting else None,
            spec=spec_json,
            theme=theme,
            renderer=renderer,
            width=width,
            height=height,
            is_selection_activated=selecting,
            alt=alt,
        )

    state = None
    if selecting:
        serde = _EChartsChartSelectionSerde()
        state, _ = _register(
            chart_id,
            key,
            serde.deserialize,
            "string_value",
            callback,
            None,
            None,
            False,
            serde.serialize,
        )
    delta = _blitnoi.echarts_chart(
        spec_json,
        theme=theme or "",
        id=chart_id,
        renderer=_RENDERERS[renderer],
        width=final_width,
        height=final_height,
        alt=alt,
        datasets=list(arrow_datasets.items()),
        form_id=form_id,
        selection_activated=selecting,
    )
    output = self._enqueue(
        delta,
        # A display-only chart has an element ID only when keyed; an active
        # selection is reported, not settable here (Streamlit 1.67).
        agent_props=(
            _agent_spec.element(
                "echarts_chart",
                key=chart_id or None,
                support="action_unsupported" if selecting else None,
                on_select="rerun" if selecting else None,
                alt=alt or None,
                data_builder=lambda: _echarts_agent_data(
                    delta, coordinates=self._get_delta_path_str()
                ),
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    return state if selecting else output


def _echarts_agent_data(
    delta: _blitnoi.Delta, *, coordinates: str
) -> dict[str, Any] | None:
    """Streamlit 1.67's agent `data` of an ECharts chart: its option, and
    the one Arrow dataset it may have, served like a dataframe's."""
    from blitnoi import _agent_data  # noqa: PLC0415

    proto = _agent_data.element_proto(delta)
    datasets = proto.datasets
    if not datasets:
        return _agent_data.raw_spec(proto.spec)
    data: dict[str, Any]
    if len(datasets) > 1:
        data = _agent_data.unavailable("multiple_datasets")
    else:
        data = _agent_data.arrow(
            datasets[0].data.data, coordinates=coordinates
        ) or _agent_data.unavailable("too_large_to_serve")
    spec = _agent_data.parse_spec(proto.spec)
    if spec is not None:
        data["spec"] = spec
    return data
