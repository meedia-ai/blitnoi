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
# Parts adapted from Streamlit 1.66's
# `streamlit.elements.lib.built_in_chart_utils` for Blitnoï.
"""The charts of `st.line_chart`, `st.area_chart`, `st.bar_chart` and
`st.scatter_chart`, built with Altair from the data, as Streamlit 1.66 builds
them, so that the browser gets the same Vega-Lite specs."""

from __future__ import annotations

import re
import threading
from datetime import date
from enum import Enum
from typing import Any, Literal, NoReturn

from blitnoi import _dataframe_util as data_util
from blitnoi._color_util import (
    is_builtin_color_name,
    is_color_like,
    is_color_tuple_like,
    is_hex_color_like,
    to_css_color,
)
from blitnoi.errors import (
    Error,
    StreamlitAPIException,
    StreamlitInvalidParameterTypeError,
    StreamlitValueError,
)

# The types of an encoding in Vega-Lite.
_VegaLiteType = Literal["quantitative", "ordinal", "temporal", "nominal"]

# Above this many points, hovering a line chart is throttled to about 60 fps.
_LARGE_DATASET_POINT_THRESHOLD = 1000

# Color and size legends differ so that they line up.
_COLOR_LEGEND_SETTINGS = {"titlePadding": 5, "offset": 5, "orient": "bottom"}
_SIZE_LEGEND_SETTINGS = {"titlePadding": 0.5, "offset": 5, "orient": "bottom"}

# Titles for the index and melted columns, and the names they get in the data,
# which do not collide with the user's.
_SEPARATED_INDEX_COLUMN_TITLE = "index"
_MELTED_Y_COLUMN_TITLE = "value"
_MELTED_COLOR_COLUMN_TITLE = "color"
_PROTECTION_SUFFIX = " -- streamlit-generated"
_SEPARATED_INDEX_COLUMN_NAME = _SEPARATED_INDEX_COLUMN_TITLE + _PROTECTION_SUFFIX
_MELTED_Y_COLUMN_NAME = _MELTED_Y_COLUMN_TITLE + _PROTECTION_SUFFIX
_MELTED_COLOR_COLUMN_NAME = _MELTED_COLOR_COLUMN_TITLE + _PROTECTION_SUFFIX
# A column that does not exist, so that empty charts keep their axes.
_NON_EXISTENT_COLUMN_NAME = "DOES_NOT_EXIST" + _PROTECTION_SUFFIX
# Columns whose names Vega-Lite would read as paths get aliases.
_COLUMN_ALIAS_PREFIX = "col" + _PROTECTION_SUFFIX + "-"
_VEGA_LITE_FIELD_SPECIAL_CHARS = (".", "[", "]", "\\")


class ChartType(Enum):
    AREA = {"mark_type": "area", "command": "area_chart"}  # noqa: RUF012
    VERTICAL_BAR = {"mark_type": "bar", "command": "bar_chart", "horizontal": False}  # noqa: RUF012
    HORIZONTAL_BAR = {"mark_type": "bar", "command": "bar_chart", "horizontal": True}  # noqa: RUF012
    LINE = {"mark_type": "line", "command": "line_chart"}  # noqa: RUF012
    SCATTER = {"mark_type": "circle", "command": "scatter_chart"}  # noqa: RUF012


def altair_version_less_than(version: str) -> bool:
    import altair as alt

    def parts(text: str) -> tuple[int, ...]:
        return tuple(int(part) for part in re.findall(r"\d+", text)[:3])

    return parts(alt.__version__) < parts(version)


def maybe_raise_stack_warning(stack: Any) -> None:
    if stack not in {None, True, False, "normalize", "center", "layered"}:
        raise StreamlitValueError(
            "stack",
            ["True", "False", "'normalize'", "'center'", "'layered'", "None"],
        )


def generate_chart(
    chart_type: ChartType,
    data: Any,
    x_from_user: str | None = None,
    y_from_user: Any = None,
    x_axis_label: str | None = None,
    y_axis_label: str | None = None,
    color_from_user: Any = None,
    size_from_user: Any = None,
    width: Any = None,
    height: Any = None,
    stack: Any = None,
    sort_from_user: bool | str = False,
) -> Any:
    """The Altair chart for a built-in chart command."""
    chart, _ = build_chart(
        prepare_chart(
            chart_type,
            data,
            x_from_user,
            y_from_user,
            x_axis_label,
            y_axis_label,
            color_from_user,
            size_from_user,
            width,
            height,
            stack,
            sort_from_user,
        )
    )
    return chart


class PreparedChart:
    """A built-in chart's data, ready to chart, and what the command asked
    for: everything its Altair chart is built from."""

    __slots__ = (
        "alias_to_original",
        "chart_height",
        "chart_type",
        "chart_width",
        "color_column",
        "color_from_user",
        "color_value",
        "df",
        "size_column",
        "size_from_user",
        "size_value",
        "sort_column",
        "sort_from_user",
        "stack",
        "x_axis_label",
        "x_column",
        "x_from_user",
        "y_axis_label",
        "y_column",
        "y_column_list",
        "y_from_user",
    )

    alias_to_original: dict[str, str]
    chart_height: int | None
    chart_type: ChartType
    chart_width: int | None
    color_column: str | None
    color_from_user: Any
    color_value: Any
    df: Any
    size_column: str | None
    size_from_user: Any
    size_value: Any
    sort_column: str | None
    sort_from_user: bool | str
    stack: Any
    x_axis_label: str | None
    x_column: str | None
    x_from_user: str | None
    y_axis_label: str | None
    y_column: str | None
    y_column_list: list[str]
    y_from_user: Any

    def __init__(self, **fields: Any) -> None:
        for name in self.__slots__:
            setattr(self, name, fields.pop(name))
        if fields:
            raise TypeError(f"unexpected fields: {sorted(fields)}")


def prepare_chart(
    chart_type: ChartType,
    data: Any,
    x_from_user: str | None = None,
    y_from_user: Any = None,
    x_axis_label: str | None = None,
    y_axis_label: str | None = None,
    color_from_user: Any = None,
    size_from_user: Any = None,
    width: Any = None,
    height: Any = None,
    stack: Any = None,
    sort_from_user: bool | str = False,
) -> PreparedChart:
    """Checks the command's arguments against the data and prepares the
    data, as the first half of Streamlit's `generate_chart` does."""
    # Not copied here: `_prep_data` reads the frame and never writes to it,
    # or copies it first on the paths that do.
    df = data_util.to_pandas(data)
    del data

    x_column = _parse_x_column(df, x_from_user)
    y_column_list = _parse_y_columns(df, y_from_user, x_column)
    color_column, color_value = _parse_generic_column(df, color_from_user)
    size_column, size_value = _parse_generic_column(df, size_from_user)
    sort_column = _parse_sort_column(df, sort_from_user)
    (
        df,
        x_column,
        y_column,
        y_column_list,
        color_column,
        size_column,
        sort_column,
        alias_to_original,
    ) = _prep_data(df, x_column, y_column_list, color_column, size_column, sort_column)
    return PreparedChart(
        chart_type=chart_type,
        df=df,
        x_column=x_column,
        y_column=y_column,
        y_column_list=y_column_list,
        color_column=color_column,
        color_value=color_value,
        size_column=size_column,
        size_value=size_value,
        sort_column=sort_column,
        alias_to_original=alias_to_original,
        x_from_user=x_from_user,
        y_from_user=y_from_user,
        x_axis_label=x_axis_label,
        y_axis_label=y_axis_label,
        color_from_user=color_from_user,
        size_from_user=size_from_user,
        chart_width=width if isinstance(width, int) else None,
        chart_height=height if isinstance(height, int) else None,
        stack=stack,
        sort_from_user=sort_from_user,
    )


def build_chart(prepared: PreparedChart) -> tuple[Any, list[Any] | None]:
    """The Altair chart of a prepared chart, as the second half of
    Streamlit's `generate_chart` builds it; with the charts a line chart
    layers, in their order, which Altair names from their data."""
    import altair as alt

    df = prepared.df
    chart_type = prepared.chart_type
    x_column = prepared.x_column
    y_column = prepared.y_column
    color_column = prepared.color_column
    size_column = prepared.size_column
    alias_to_original = prepared.alias_to_original
    stack = prepared.stack

    x_encoding, y_encoding = _get_axis_encodings(
        df,
        chart_type,
        x_column,
        y_column,
        prepared.x_from_user,
        prepared.y_from_user,
        prepared.x_axis_label,
        prepared.y_axis_label,
        stack,
        prepared.sort_from_user,
        alias_to_original,
    )
    chart_width = prepared.chart_width
    chart_height = prepared.chart_height
    chart = alt.Chart(
        data=df,
        mark=chart_type.value["mark_type"],  # ty: ignore[invalid-argument-type]
        width=chart_width or 0,
        height=chart_height or 0,
    ).encode(x=x_encoding, y=y_encoding)

    altair_5 = not altair_version_less_than("5.0.0")
    if altair_5 and stack is False and color_column is not None:
        x_offset, y_offset = _get_offset_encoding(chart_type, color_column)
        chart = chart.encode(xOffset=x_offset, yOffset=y_offset)

    opacity = _get_opacity_encoding(chart_type, stack, color_column)
    if opacity is not None:
        chart = chart.encode(opacity=opacity)

    color_enc = _get_color_encoding(
        df,
        prepared.color_value,
        color_column,
        prepared.y_column_list,
        prepared.color_from_user,
        alias_to_original,
    )
    if color_enc is not None:
        chart = chart.encode(color=color_enc)

    size_enc = _get_size_encoding(
        chart_type, size_column, prepared.size_value, alias_to_original
    )
    if size_enc is not None:
        chart = chart.encode(size=size_enc)

    if x_column is not None and y_column is not None:
        chart = chart.encode(
            tooltip=_get_tooltip_encoding(
                x_column,
                y_column,
                size_column,
                color_column,
                color_enc,
                alias_to_original,
            )
        )

    if chart_type is ChartType.LINE and x_column is not None and altair_5:
        layered, subcharts = _add_improved_hover_tooltips(
            chart, x_column, chart_width, chart_height, len(df)
        )
        return layered.interactive(), subcharts
    return chart.interactive(), None


def shape_key(prepared: PreparedChart) -> tuple[Any, ...] | None:
    """What the Vega-Lite spec of `prepared` depends on, besides the values
    of its data: two prepared charts with the same key get the same spec,
    with the names of their data in it. None when the chart cannot be told
    from its arguments, which then build their own chart."""
    import altair as alt
    import numpy as np
    import pandas as pd
    from altair.utils.core import infer_vegalite_type_for_pandas

    from blitnoi._vega_charts import altair_active_theme

    df = prepared.df
    try:
        columns = tuple(df.columns)
        # Altair and Streamlit infer the type of a column from its values
        # when its dtype leaves it open.
        inferred: list[Any] = []
        for position, name in enumerate(columns):
            array = _column_array(df, position)
            dtype = array.dtype
            if isinstance(dtype, np.dtype) and dtype.kind in _NUMPY_TYPED_KINDS:
                inferred.append(str(dtype))
            elif isinstance(dtype, pd.StringDtype):
                # Strings, whatever their values: "nominal" for both.
                inferred.append((str(dtype), "nominal", ("str", "nominal")))
            else:
                column = df[name]
                inferred.append(
                    (
                        str(dtype),
                        _infer_vegalite_type(column),
                        _freeze(infer_vegalite_type_for_pandas(column)),
                    )
                )
        # A column of colors colors the chart with its values.
        color_column = prepared.color_column
        colors: Any = None
        if color_column is not None:
            column = df[color_column]
            if len(column) and is_color_like(column.iat[0]):
                colors = tuple(_freeze(c) for c in column.unique())
        return (
            alt.__version__,
            altair_active_theme(),
            prepared.chart_type,
            columns,
            tuple(inferred),
            _is_date_column(df, prepared.x_column),
            _is_date_column(df, prepared.y_column),
            len(df) > _LARGE_DATASET_POINT_THRESHOLD,
            colors,
            prepared.x_column,
            prepared.y_column,
            tuple(prepared.y_column_list),
            color_column,
            _freeze(prepared.color_value),
            prepared.size_column,
            _freeze(prepared.size_value),
            prepared.sort_column,
            tuple(prepared.alias_to_original.items()),
            prepared.x_from_user,
            prepared.y_from_user is None,
            prepared.x_axis_label,
            prepared.y_axis_label,
            _freeze(prepared.color_from_user),
            prepared.chart_width,
            prepared.chart_height,
            _freeze(prepared.stack),
            prepared.sort_from_user,
        )
    except (TypeError, ValueError):
        return None


# The dtypes whose columns Altair and Streamlit type without looking at
# their values: NumPy's booleans, numbers, datetimes and timedeltas.
_NUMPY_TYPED_KINDS = frozenset("biufcmM")


def _freeze(value: Any) -> Any:
    """`value` as a hashable that tells it apart from other values; raises
    TypeError for values that cannot be."""
    if value is None or isinstance(value, (str, bytes, bool, int, float)):
        return (type(value).__name__, value)
    if isinstance(value, (list, tuple)):
        return (type(value).__name__, tuple(_freeze(item) for item in value))
    hash(value)
    return (type(value).__name__, value)


def _add_improved_hover_tooltips(
    chart: Any,
    x_column: str,
    width: int | None,
    height: int | None,
    data_point_count: int,
) -> tuple[Any, list[Any]]:
    """Layers invisible points to find the nearest one on hover, and the
    points hovered, over a line chart; with the layered charts in order."""
    import altair as alt

    hover_event = (
        "mousemove{16}"
        if data_point_count > _LARGE_DATASET_POINT_THRESHOLD
        else "mousemove"
    )
    nearest = alt.selection_point(
        nearest=True,
        on=hover_event,
        fields=[x_column],
        empty=False,
        clear="mouseleave",
    )
    detection_points = chart.mark_point(opacity=0).add_params(nearest)
    highlighted_points = chart.mark_point(filled=True, size=65).transform_filter(
        nearest
    )
    subcharts = [chart, detection_points, highlighted_points]
    return (
        alt.layer(*subcharts)  # ty: ignore[missing-attribute]
        .configure_legend(symbolType="stroke")
        .properties(width=width or 0, height=height or 0)
    ), subcharts


def _infer_vegalite_type(data: Any) -> _VegaLiteType:
    """The Vega-Lite type of a column, as Altair infers it."""
    from pandas.api.types import infer_dtype

    typ = infer_dtype(data)
    if typ in {
        "floating",
        "mixed-integer-float",
        "integer",
        "mixed-integer",
        "complex",
    }:
        return "quantitative"
    if typ == "categorical" and data.cat.ordered:
        return "ordinal"
    if typ in {"string", "bytes", "categorical", "boolean", "mixed", "unicode"}:
        return "nominal"
    if typ in {
        "datetime", "datetime64", "timedelta", "timedelta64", "date", "time", "period",
    }:  # fmt: skip
        return "temporal"
    return "nominal"


def _prep_data(
    df: Any,
    x_column: str | None,
    y_column_list: list[str],
    color_column: str | None,
    size_column: str | None,
    sort_column: str | None = None,
) -> tuple[Any, ...]:
    """The data ready to chart, with the names its columns now have.

    The usual frame, with unique column names and one level of index, is
    prepared without pandas' `reset_index`, column selection and `melt`,
    which cost more than the rest of the chart: its columns are taken as
    they are stored and melted with NumPy, to the same frame. Any other
    frame takes pandas' way, on a copy, since that way writes to it.
    """
    prepared = _prep_data_fast(
        df, x_column, y_column_list, color_column, size_column, sort_column
    )
    if prepared is not None:
        return prepared
    return _prep_data_with_pandas(
        df.copy(), x_column, y_column_list, color_column, size_column, sort_column
    )


def _prep_data_fast(
    df: Any,
    x_column: str | None,
    y_column_list: list[str],
    color_column: str | None,
    size_column: str | None,
    sort_column: str | None,
) -> tuple[Any, ...] | None:
    """`_prep_data` without pandas' generic machinery; None for a frame it
    does not take, which `_prep_data_with_pandas` prepares as pandas would."""
    import pandas as pd

    columns = df.columns
    if isinstance(columns, pd.MultiIndex) or not columns.is_unique:
        return None
    index = df.index
    x_values = None
    if x_column is None and y_column_list:
        # As `reset_index` makes the index a column: an index of objects
        # would be converted on the way, and a multi-index spread over
        # several columns, which pandas' way handles.
        if isinstance(index, pd.MultiIndex) or index.dtype == object:
            return None
        x_column = (
            _SEPARATED_INDEX_COLUMN_NAME if index.name is None else str(index.name)
        )
        if x_column in columns:
            return None  # `reset_index` refuses a name the frame has.
        x_values = index._values
        index = pd.RangeIndex(len(df))
    keep = list(
        dict.fromkeys(
            name
            for name in (
                x_column,
                color_column,
                size_column,
                sort_column,
                *y_column_list,
            )
            if name is not None
        )
    )
    arrays = []
    for name in keep:
        if x_values is not None and name == x_column:
            arrays.append(x_values)
        else:
            arrays.append(_column_array(df, columns.get_loc(name)))
    if color_column is not None:
        colors = arrays[keep.index(color_column)]
        # Color tuples are converted in place, which is pandas' way.
        if len(colors):
            first = colors[0]
            if not is_hex_color_like(first) and is_color_tuple_like(first):
                return None
    (
        final_names,
        x_column,
        y_column_list,
        color_column,
        size_column,
        sort_column,
        alias_to_original,
    ) = _str_column_names(
        keep, x_column, y_column_list, color_column, size_column, sort_column
    )

    y_column: str | None = None
    melted = None
    if len(y_column_list) == 1:
        y_column = y_column_list[0]
    elif len(y_column_list) > 1 and x_column is not None:
        y_column = _MELTED_Y_COLUMN_NAME
        color_column = _MELTED_COLOR_COLUMN_NAME
        id_vars = [x_column]
        if size_column and size_column not in id_vars:
            id_vars.append(size_column)
        if sort_column and sort_column not in id_vars:
            id_vars.append(sort_column)
        melted = _melt_fast(
            arrays, final_names, id_vars, y_column_list, y_column, color_column
        )
        if melted is None:
            return None
        melted = data_util.fix_arrow_incompatible_columns(
            melted,
            selected_columns=[*id_vars, color_column, y_column],
            trial_conversion=False,
        )
    if melted is None:
        melted = pd.DataFrame._from_arrays(
            arrays, columns=_index_of(final_names), index=index, verify_integrity=False
        )
    if (
        color_column == _MELTED_COLOR_COLUMN_NAME
        and alias_to_original
        and color_column in melted.columns
    ):
        melted[color_column] = melted[color_column].map(
            lambda v: alias_to_original.get(v, v)
        )
        y_column_list = [alias_to_original.get(c, c) for c in y_column_list]
    return (
        melted,
        x_column,
        y_column,
        y_column_list,
        color_column,
        size_column,
        sort_column,
        alias_to_original,
    )


def _column_array(df: Any, position: int) -> Any:
    """The values of a column as the frame stores them, without a Series
    around them."""
    get = getattr(df, "_get_column_array", None)
    if get is not None:
        return get(position)
    return df.iloc[:, position]._values


def _melt_fast(
    arrays: list[Any],
    names: list[str],
    id_vars: list[str],
    value_vars: list[str],
    value_name: str,
    var_name: str,
) -> Any:
    """`pd.melt(df, id_vars, value_vars, var_name, value_name)`, to the same
    frame, over the columns of `df` given as its `arrays` named `names`, for
    value columns of one NumPy dtype, or of NumPy numbers; None for the
    others, which pandas melts."""
    import numpy as np
    import pandas as pd

    value_columns = [name for name in dict.fromkeys(value_vars) if name not in id_vars]
    count = len(value_columns)
    if count == 0:
        return None
    # Index once: a scan for each series makes wide charts quadratic in
    # their column count. Reversing preserves list.index's first match.
    by_name = dict(zip(reversed(names), reversed(arrays), strict=True))
    value_arrays = [by_name[name] for name in value_columns]
    dtypes = [array.dtype for array in value_arrays]
    if not all(isinstance(dtype, np.dtype) for dtype in dtypes):
        return None
    first = dtypes[0]
    if all(dtype == first for dtype in dtypes):
        common = first
    elif all(dtype.kind in "iuf" for dtype in dtypes):
        # As pandas finds the common type of numbers.
        common = np.result_type(*dtypes)
    else:
        return None
    rows = len(value_arrays[0])
    melted: list[Any] = []
    for name in id_vars:
        array = by_name[name]
        if isinstance(array.dtype, np.dtype):
            melted.append(np.tile(array, count))
        else:
            melted.append(
                pd.concat([pd.Series(array, name=name)] * count, ignore_index=True)
            )
    melted.append(_index_of(value_columns).repeat(rows))
    values = np.concatenate(value_arrays)
    if values.dtype != common:
        values = values.astype(common)
    melted.append(values)
    columns = [*id_vars, var_name, value_name]
    if any(array.dtype == object for array in melted):
        # pandas infers the type of a column of objects as it builds the
        # frame, which the constructor does.
        return pd.DataFrame(dict(zip(columns, melted, strict=True)), columns=columns)
    return pd.DataFrame._from_arrays(
        [getattr(array, "_values", array) for array in melted],
        columns=_index_of(columns),
        index=pd.RangeIndex(rows * count),
        verify_integrity=False,
    )


# The column indexes of the prepared frames, by their names: an Index is
# immutable, so the frames share them, as pandas' own do.
_INDEXES_MAX = 256
_indexes: dict[tuple[str, ...], Any] = {}
_indexes_lock = threading.Lock()


def _index_of(names: list[str]) -> Any:
    """`pd.Index(names)`, remembered."""
    import pandas as pd

    key = tuple(names)
    with _indexes_lock:
        index = _indexes.get(key)
    if index is None:
        index = pd.Index(names)
        with _indexes_lock:
            _indexes[key] = index
            if len(_indexes) > _INDEXES_MAX:
                del _indexes[next(iter(_indexes))]
    return index


def _str_column_names(
    names: list[Any],
    x_column: Any,
    y_column_list: list[Any],
    color_column: Any,
    size_column: Any,
    sort_column: Any,
) -> tuple[Any, ...]:
    """Column names as strings, with aliases for those Vega-Lite would read
    as paths; returns the names in order, the new names of the columns the
    command uses, and the aliases' original names."""
    str_column_names = [str(c) for c in names]
    reserved_names = {name for name in str_column_names if not _needs_field_alias(name)}
    original_to_alias: dict[str, str] = {}
    alias_to_original: dict[str, str] = {}
    # Each duplicate of a name takes the next alias, in column order.
    per_name_aliases: dict[str, list[str]] = {}
    final_column_names: list[str] = []
    for idx, name in enumerate(str_column_names):
        if _needs_field_alias(name):
            alias = f"{_COLUMN_ALIAS_PREFIX}{idx}"
            counter = 0
            while alias in reserved_names or alias in alias_to_original:
                counter += 1
                alias = f"{_COLUMN_ALIAS_PREFIX}{idx}-{counter}"
            alias_to_original[alias] = name
            original_to_alias.setdefault(name, alias)
            per_name_aliases.setdefault(name, []).append(alias)
            final_column_names.append(alias)
        else:
            final_column_names.append(name)

    def remap(name: str | None) -> str | None:
        if name is None:
            return None
        name = str(name)
        return original_to_alias.get(name, name)

    def remap_y(name: str) -> str:
        name = str(name)
        aliases = per_name_aliases.get(name)
        if aliases:
            return aliases.pop(0)
        return original_to_alias.get(name, name)

    return (
        final_column_names,
        remap(x_column),
        [remap_y(c) for c in y_column_list],
        remap(color_column),
        remap(size_column),
        remap(sort_column),
        alias_to_original,
    )


def _prep_data_with_pandas(
    df: Any,
    x_column: str | None,
    y_column_list: list[str],
    color_column: str | None,
    size_column: str | None,
    sort_column: str | None = None,
) -> tuple[Any, ...]:
    """`_prep_data` as Streamlit's `prep_chart_data` does it, on a frame of
    its own, which it writes to."""
    df, x_column = _maybe_reset_index_in_place(df, x_column, y_column_list)
    selected_data = _drop_unused_columns(
        df, x_column, color_column, size_column, sort_column, *y_column_list
    )
    _maybe_convert_color_column_in_place(selected_data, color_column)
    # pylint: disable-next=unbalanced-tuple-unpacking
    (
        x_column,
        y_column_list,
        color_column,
        size_column,
        sort_column,
        alias_to_original,
    ) = _convert_col_names_to_str_in_place(
        selected_data, x_column, y_column_list, color_column, size_column, sort_column
    )
    melted_data, y_column, color_column = _maybe_melt(
        selected_data, x_column, y_column_list, color_column, size_column, sort_column
    )
    # The legend shows the columns' own names, not their aliases.
    if (
        color_column == _MELTED_COLOR_COLUMN_NAME
        and alias_to_original
        and color_column in melted_data.columns
    ):
        melted_data[color_column] = melted_data[color_column].map(
            lambda v: alias_to_original.get(v, v)
        )
        y_column_list = [alias_to_original.get(c, c) for c in y_column_list]
    return (
        melted_data,
        x_column,
        y_column,
        y_column_list,
        color_column,
        size_column,
        sort_column,
        alias_to_original,
    )


def _is_date_column(df: Any, name: str | None) -> bool:
    if name is None:
        return False
    columns = df.columns
    if not columns.is_unique:
        column = df[name]
        if column.size == 0:
            return False
        return isinstance(column.iat[0], date)
    array = _column_array(df, columns.get_loc(name))
    if len(array) == 0:
        return False
    # A datetime, with or without a zone, is a Timestamp in a Series, and a
    # Timestamp is a date.
    dtype = array.dtype
    if getattr(dtype, "kind", None) == "M":
        return True
    return isinstance(array[0], date)


def _melt_data(
    df: Any,
    columns_to_leave_alone: list[str],
    columns_to_melt: list[str] | None,
    new_y_column_name: str,
    new_color_column_name: str,
) -> Any:
    """The data from wide format to long format."""
    import pandas as pd
    from pandas.api.types import infer_dtype

    melted_df = pd.melt(
        df,
        id_vars=columns_to_leave_alone,
        value_vars=columns_to_melt,
        var_name=new_color_column_name,
        value_name=new_y_column_name,
    )
    y_series = melted_df[new_y_column_name]
    if (
        y_series.dtype == "object"
        and "mixed" in infer_dtype(y_series)
        and len(y_series.unique()) > 100
    ):
        raise StreamlitAPIException(
            "The columns used for rendering the chart contain too many values with "
            "mixed types. Please select the columns manually via the y parameter.",
            error_id="chart-mixed-type-columns",
        )
    # This runs for every chart, so it skips the trial conversion: the
    # columns it would find are fixed by the retry of
    # `pandas_to_arrow_table`, which serializes this frame.
    return data_util.fix_arrow_incompatible_columns(
        melted_df,
        selected_columns=[
            *columns_to_leave_alone,
            new_color_column_name,
            new_y_column_name,
        ],
        trial_conversion=False,
    )


def _maybe_reset_index_in_place(
    df: Any, x_column: str | None, y_column_list: list[str]
) -> tuple[Any, str | None]:
    if x_column is None and len(y_column_list) > 0:
        # The index is renamed below: it may be the caller's own, which a
        # frame made from a dict of Series keeps.
        df.index = df.index.copy()
        if df.index.name is None:
            x_column = _SEPARATED_INDEX_COLUMN_NAME
        else:
            x_column = str(df.index.name)
        df.index.name = x_column
        import pandas as pd

        if int(pd.__version__.split(".", maxsplit=1)[0]) < 3:
            # A private copy: without copy-on-write (pandas < 3), only the
            # in-place call avoids copying all the data.
            df.reset_index(inplace=True)  # noqa: PD002
        else:
            # Copy-on-write avoids the copy, and pandas 3.1 deprecates inplace.
            df = df.reset_index()
    return df, x_column


def _drop_unused_columns(df: Any, *column_names: str | None) -> Any:
    keep = list(dict.fromkeys(name for name in column_names if name is not None))
    return df[keep]


def _maybe_convert_color_column_in_place(df: Any, color_column: str | None) -> None:
    """Color tuples become CSS colors; other values stay Vega-Lite's to color."""
    if color_column is None or len(df[color_column]) == 0:
        return
    first_color_datum = df[color_column].iat[0]
    if not is_hex_color_like(first_color_datum) and is_color_tuple_like(
        first_color_datum
    ):
        df.loc[:, color_column] = df[color_column].apply(to_css_color)


def _convert_col_names_to_str_in_place(
    df: Any,
    x_column: str | None,
    y_column_list: list[str],
    color_column: str | None,
    size_column: str | None,
    sort_column: str | None,
) -> tuple[Any, ...]:
    """Column names as strings, with aliases for those Vega-Lite would read as
    paths; returns the new names and the aliases' original names."""
    import pandas as pd

    final_column_names, *renamed = _str_column_names(
        list(df.columns),
        x_column,
        y_column_list,
        color_column,
        size_column,
        sort_column,
    )
    df.columns = pd.Index(final_column_names)
    return tuple(renamed)


def _needs_field_alias(name: str) -> bool:
    return any(ch in name for ch in _VEGA_LITE_FIELD_SPECIAL_CHARS)


def _parse_generic_column(df: Any, column_or_value: Any) -> tuple[str | None, Any]:
    if isinstance(column_or_value, str) and column_or_value in df.columns:
        return column_or_value, None
    return None, column_or_value


def _parse_x_column(df: Any, x_from_user: Any) -> str | None:
    if x_from_user is None:
        return None
    if isinstance(x_from_user, str):
        if x_from_user not in df.columns:
            _raise_chart_column_not_found(df, x_from_user)
        return x_from_user
    raise StreamlitInvalidParameterTypeError(
        "x",
        type(x_from_user).__name__,
        ["str", "None"],
        detail="Pass a column name or None to use the dataframe's index.",
    )


def _parse_sort_column(df: Any, sort_from_user: bool | str) -> str | None:
    if sort_from_user is False or sort_from_user is True:
        return None
    sort_column = sort_from_user.removeprefix("-")
    if sort_column not in df.columns:
        _raise_chart_column_not_found(df, sort_column)
    return sort_column


def _parse_y_columns(df: Any, y_from_user: Any, x_column: str | None) -> list[str]:
    if y_from_user is None:
        y_column_list = list(df.columns)
    elif isinstance(y_from_user, str):
        y_column_list = [y_from_user]
    else:
        y_column_list = [str(col) for col in data_util.to_list(y_from_user)]
    for col in y_column_list:
        if col not in df.columns:
            _raise_chart_column_not_found(df, col)
    # y includes x only when the user asked for it.
    if x_column in y_column_list and (not y_from_user or x_column not in y_from_user):
        y_column_list.remove(x_column)  # ty: ignore[invalid-argument-type]
    return y_column_list


def _get_offset_encoding(chart_type: ChartType, color_column: str | None) -> Any:
    """Offsets, which group bars side by side."""
    import altair as alt

    x_offset = alt.XOffset()
    y_offset = alt.YOffset()
    field = color_column if color_column is not None else alt.Undefined
    if chart_type is ChartType.VERTICAL_BAR:
        x_offset = alt.XOffset(field=field)
    elif chart_type is ChartType.HORIZONTAL_BAR:
        y_offset = alt.YOffset(field=field)
    return x_offset, y_offset


def _get_opacity_encoding(
    chart_type: ChartType, stack: Any, color_column: str | None
) -> Any:
    import altair as alt

    if color_column and (chart_type == ChartType.AREA or stack == "layered"):
        return alt.OpacityValue(0.7)
    return None


def _get_axis_config(df: Any, column_name: str | None, grid: bool) -> Any:
    import altair as alt
    from pandas.api.types import is_integer_dtype

    if column_name is not None and is_integer_dtype(df[column_name]):
        # Integer axes do not zoom into fractions.
        return alt.Axis(tickMinStep=1, grid=grid)
    return alt.Axis(grid=grid)


def _maybe_melt(
    df: Any,
    x_column: str | None,
    y_column_list: list[str],
    color_column: str | None,
    size_column: str | None,
    sort_column: str | None,
) -> tuple[Any, str | None, str | None]:
    """With several y columns, the data in long format, colored by column."""
    y_column: str | None = None
    if len(y_column_list) == 1:
        y_column = y_column_list[0]
    elif len(y_column_list) > 1 and x_column is not None:
        y_column = _MELTED_Y_COLUMN_NAME
        color_column = _MELTED_COLOR_COLUMN_NAME
        columns_to_leave_alone = [x_column]
        if size_column and size_column not in columns_to_leave_alone:
            columns_to_leave_alone.append(size_column)
        if sort_column and sort_column not in columns_to_leave_alone:
            columns_to_leave_alone.append(sort_column)
        df = _melt_data(
            df=df,
            columns_to_leave_alone=columns_to_leave_alone,
            columns_to_melt=y_column_list,
            new_y_column_name=y_column,
            new_color_column_name=color_column,
        )
    return df, y_column, color_column


def _get_axis_encodings(
    df: Any,
    chart_type: ChartType,
    x_column: str | None,
    y_column: str | None,
    x_from_user: Any,
    y_from_user: Any,
    x_axis_label: str | None,
    y_axis_label: str | None,
    stack: Any,
    sort_from_user: bool | str,
    alias_to_original: dict[str, str],
) -> tuple[Any, Any]:
    if chart_type == ChartType.HORIZONTAL_BAR:
        # Horizontal bars swap the axes.
        x_encoding = _get_x_encoding(
            df, y_column, y_from_user, y_axis_label, chart_type, alias_to_original
        )
        y_encoding = _get_y_encoding(
            df, x_column, x_from_user, x_axis_label, chart_type, alias_to_original
        )
        stack_encoding, sort_encoding = x_encoding, y_encoding
    else:
        x_encoding = _get_x_encoding(
            df, x_column, x_from_user, x_axis_label, chart_type, alias_to_original
        )
        y_encoding = _get_y_encoding(
            df, y_column, y_from_user, y_axis_label, chart_type, alias_to_original
        )
        stack_encoding, sort_encoding = y_encoding, x_encoding
    _update_encoding_with_stack(stack, stack_encoding)
    if chart_type in {ChartType.VERTICAL_BAR, ChartType.HORIZONTAL_BAR}:
        _update_encoding_with_sort(sort_from_user, sort_encoding, alias_to_original)
    return x_encoding, y_encoding


def _get_x_encoding(
    df: Any,
    x_column: str | None,
    x_from_user: Any,
    x_axis_label: str | None,
    chart_type: ChartType,
    alias_to_original: dict[str, str],
) -> Any:
    import altair as alt

    if x_column is None:
        x_field, x_title = _NON_EXISTENT_COLUMN_NAME, ""
    elif x_column == _SEPARATED_INDEX_COLUMN_NAME:
        x_field, x_title = x_column, ""
    else:
        x_field = x_column
        x_title = (
            "" if x_from_user is None else alias_to_original.get(x_column, x_column)
        )
    if x_axis_label is not None:
        x_title = x_axis_label
    return alt.X(
        x_field,
        title=x_title,
        type=_get_x_encoding_type(df, chart_type, x_column),
        scale=alt.Scale(),
        axis=_get_axis_config(
            df, x_column, grid=chart_type == ChartType.HORIZONTAL_BAR
        ),
    )


def _get_y_encoding(
    df: Any,
    y_column: str | None,
    y_from_user: Any,
    y_axis_label: str | None,
    chart_type: ChartType,
    alias_to_original: dict[str, str],
) -> Any:
    import altair as alt

    if y_column is None:
        y_field, y_title = _NON_EXISTENT_COLUMN_NAME, ""
    elif y_column == _MELTED_Y_COLUMN_NAME:
        y_field, y_title = y_column, ""
    else:
        y_field = y_column
        y_title = (
            "" if y_from_user is None else alias_to_original.get(y_column, y_column)
        )
    if y_axis_label is not None:
        y_title = y_axis_label
    return alt.Y(
        field=y_field,
        title=y_title,
        type=_get_y_encoding_type(df, chart_type, y_column),
        scale=alt.Scale(),
        axis=_get_axis_config(
            df, y_column, grid=chart_type != ChartType.HORIZONTAL_BAR
        ),
    )


def _update_encoding_with_stack(stack: Any, encoding: Any) -> None:
    if stack is None:
        return
    # "layered" is Vega-Lite's stack=False.
    encoding["stack"] = False if stack == "layered" else stack


def _update_encoding_with_sort(
    sort_from_user: bool | str, encoding: Any, alias_to_original: dict[str, str]
) -> None:
    """False keeps the data's order, True sorts as Altair does, and a column
    name, with "-" for descending order, sorts by that column."""
    import altair as alt

    if sort_from_user is False:
        encoding["sort"] = None
    elif sort_from_user is not True:
        order: Literal["ascending", "descending"] = (
            "descending" if sort_from_user.startswith("-") else "ascending"
        )
        sort_field = sort_from_user.removeprefix("-")
        sort_field = next(
            (alias for alias, orig in alias_to_original.items() if orig == sort_field),
            sort_field,
        )
        encoding["sort"] = alt.SortField(field=sort_field, order=order)


def _get_color_encoding(
    df: Any,
    color_value: Any,
    color_column: str | None,
    y_column_list: list[str],
    color_from_user: Any,
    alias_to_original: dict[str, str],
) -> Any:
    import altair as alt

    # A color given as a value wins over a color column.
    if color_value not in [None, [], ()]:
        if is_color_like(color_value):
            if len(y_column_list) != 1:
                _raise_chart_color_length_mismatch(
                    [color_value] if color_value else [], y_column_list
                )
            return alt.ColorValue(to_css_color(color_value))
        if isinstance(color_value, str) and is_builtin_color_name(color_value):
            if len(y_column_list) != 1:
                _raise_chart_color_length_mismatch(
                    [color_value] if color_value else [], y_column_list
                )
            return alt.ColorValue(color_value)
        if isinstance(color_value, (list, tuple)):
            if len(color_value) != len(y_column_list):
                _raise_chart_color_length_mismatch(color_value, y_column_list)
            if len(color_value) == 1:
                first_color = color_value[0]
                if isinstance(first_color, str) and is_builtin_color_name(first_color):
                    return alt.ColorValue(first_color)
                return alt.ColorValue(to_css_color(first_color))
            resolved_colors = [
                c
                if isinstance(c, str) and is_builtin_color_name(c)
                else to_css_color(c)
                for c in color_value
            ]
            return alt.Color(
                field=color_column if color_column is not None else alt.Undefined,
                scale=alt.Scale(domain=y_column_list, range=resolved_colors),
                legend=_COLOR_LEGEND_SETTINGS,
                type="nominal",
                title=" ",
            )
        raise StreamlitAPIException(
            f"""
This does not look like a valid color argument: `{color_from_user}`.

The color argument can be:

* A hex string like "#ffaa00" or "#ffaa0088".
* An RGB or RGBA tuple with the red, green, blue, and alpha
  components specified as ints from 0 to 255 or floats from 0.0 to
  1.0.
* The name of a column.
* Or a list of colors, matching the number of y columns to draw.
            """,
            error_id="chart-invalid-color",
        )

    if color_column is None:
        return None
    column_type: _VegaLiteType = (
        "nominal"
        if color_column == _MELTED_COLOR_COLUMN_NAME
        else _infer_vegalite_type(df[color_column])
    )
    color_enc = alt.Color(
        field=color_column, legend=_COLOR_LEGEND_SETTINGS, type=column_type
    )
    if color_column == _MELTED_COLOR_COLUMN_NAME:
        # A space: an empty title would hide the y axis.
        color_enc["title"] = " "
    else:
        if color_column in alias_to_original:
            color_enc["title"] = alias_to_original[color_column]
        # A column of colors colors the chart, without a legend.
        if len(df[color_column]) and is_color_like(df[color_column].iat[0]):
            color_range = [to_css_color(c) for c in df[color_column].unique()]
            color_enc["scale"] = alt.Scale(range=color_range)
            color_enc["legend"] = None
    return color_enc


def _get_size_encoding(
    chart_type: ChartType,
    size_column: str | None,
    size_value: Any,
    alias_to_original: dict[str, str],
) -> Any:
    import altair as alt

    if chart_type == ChartType.SCATTER:
        if size_column is not None:
            return alt.Size(
                size_column,
                title=alias_to_original.get(size_column, size_column),
                legend=_SIZE_LEGEND_SETTINGS,
            )
        if isinstance(size_value, (float, int)):
            return alt.SizeValue(size_value)
        if size_value is None:
            return alt.SizeValue(100)
        raise StreamlitValueError(
            "size", ["a column name", "a number"], detail=f"Got {size_value!r}."
        )
    if size_column is not None or size_value is not None:  # pragma: no cover
        raise Error(
            f"Chart type {chart_type.name} does not support size argument. "
            "This should never happen!"
        )
    return None


def _get_tooltip_encoding(
    x_column: str,
    y_column: str,
    size_column: str | None,
    color_column: str | None,
    color_enc: Any,
    alias_to_original: dict[str, str],
) -> list[Any]:
    import altair as alt

    def titled(column: str) -> Any:
        if column in alias_to_original:
            return alt.Tooltip(column, title=alias_to_original[column])
        return alt.Tooltip(column)

    tooltip = []
    if x_column == _SEPARATED_INDEX_COLUMN_NAME:
        tooltip.append(alt.Tooltip(x_column, title=_SEPARATED_INDEX_COLUMN_TITLE))
    else:
        tooltip.append(titled(x_column))
    if y_column == _MELTED_Y_COLUMN_NAME:
        tooltip.append(
            alt.Tooltip(y_column, title=_MELTED_Y_COLUMN_TITLE, type="quantitative")
        )
    else:
        tooltip.append(titled(y_column))
    # A column of colors has no legend, and no tooltip.
    if color_column and getattr(color_enc, "legend", True) is not None:
        if color_column == _MELTED_COLOR_COLUMN_NAME:
            tooltip.append(
                alt.Tooltip(
                    color_column, title=_MELTED_COLOR_COLUMN_TITLE, type="nominal"
                )
            )
        else:
            tooltip.append(titled(color_column))
    if size_column:
        tooltip.append(titled(size_column))
    return tooltip


def _get_x_encoding_type(
    df: Any, chart_type: ChartType, x_column: str | None
) -> _VegaLiteType:
    if x_column is None:
        return "quantitative"
    # Vertical bars have a discrete x axis, unless it holds dates.
    if chart_type == ChartType.VERTICAL_BAR and not _is_date_column(df, x_column):
        return "ordinal"
    return _infer_vegalite_type(df[x_column])


def _get_y_encoding_type(
    df: Any, chart_type: ChartType, y_column: str | None
) -> _VegaLiteType:
    if chart_type == ChartType.HORIZONTAL_BAR and not _is_date_column(df, y_column):
        return "ordinal"
    if y_column:
        return _infer_vegalite_type(df[y_column])
    return "quantitative"


def _raise_chart_column_not_found(df: Any, col_name: str) -> NoReturn:
    available_columns = ", ".join(str(c) for c in list(df.columns))
    raise StreamlitAPIException(
        f'Data does not have a column named `"{col_name}"`. '
        f"Available columns are `{available_columns}`",
        error_id="chart-column-not-found",
    )


def _raise_chart_color_length_mismatch(
    color_values: object, y_column_list: list[str]
) -> NoReturn:
    raise StreamlitAPIException(
        f"The list of colors `{color_values}` must have the same "
        "length as the list of columns to be colored "
        f"`{y_column_list}`.",
        error_id="chart-color-length-mismatch",
    )
