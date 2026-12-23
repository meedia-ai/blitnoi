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
# Parts adapted from Streamlit 1.66's `streamlit.elements.plotly_chart` for
# Blitnoï.
"""`st.plotly_chart`, with the signature and rules of Streamlit 1.66.

The figure goes to the browser as Plotly's JSON. As in Streamlit, importing
Blitnoï makes Streamlit's theme Plotly's default template, if Plotly is
installed, so that figures created afterwards carry it.
"""

from __future__ import annotations

import contextlib
import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
import logging
import sys
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _alt, _blitnoi, _docs, _json
from blitnoi._commands import _check_height, _check_width
from blitnoi._state import current, element_id, session_state, user_key
from blitnoi._vega_charts import ReadOnlyAttributeDictionary
from blitnoi._widgets import _callback, _register
from blitnoi.errors import StreamlitValueAssignmentNotAllowedError, StreamlitValueError

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)
_SELECTION_MODES = {"lasso", "points", "box"}
# PlotlyChart.SelectionMode numbers.
_POINTS, _BOX, _LASSO = 0, 1, 2
_USE_CONTAINER_WIDTH_WARNING = (
    "Please replace `use_container_width` with `width`.\n\n`use_container_width` "
    "will be removed after 2025-12-31.\n\nFor `use_container_width=True`, use "
    "`width='stretch'`. For `use_container_width=False`, use `width='content'`."
)
# Plotly.js's size for figures that do not set theirs.
_DEFAULT_WIDTH, _DEFAULT_HEIGHT = 700, 450

# Placeholder colors, which the browser replaces with the theme's.
_CATEGORY = [f"#0000{n:02d}" for n in range(1, 11)]
_SEQUENTIAL = [f"#0000{n:02d}" for n in range(11, 21)]
_DIVERGING = [f"#0000{n:02d}" for n in range(21, 31)]
_INCREASING, _DECREASING, _TOTAL = "#000032", "#000033", "#000034"
_FADED_TEXT_70, _BODY_TEXT, _BG_COLOR = "#000036", "#000037", "#000038"
_FADED_TEXT_05, _BG_MIX = "#000039", "#000040"
_STOPS = [
    0.0,
    0.1111111111111111,
    0.2222222222222222,
    0.3333333333333333,
    0.4444444444444444,
    0.5555555555555556,
    0.6666666666666666,
    0.7777777777777778,
    0.8888888888888888,
    1.0,
]


def configure_streamlit_plotly_theme() -> None:
    """Makes Streamlit's theme Plotly's default template, if Plotly is
    installed."""
    with contextlib.suppress(ImportError):
        import plotly.graph_objects as go
        import plotly.io as pio

        colorscale = [list(pair) for pair in zip(_STOPS, _SEQUENTIAL, strict=True)]
        template = go.layout.template
        pio.templates["streamlit"] = go.layout.Template(
            data=template.Data(
                candlestick=[
                    template.data.Candlestick(
                        decreasing=go.candlestick.Decreasing(
                            line=go.candlestick.decreasing.Line(color=_DECREASING)
                        ),
                        increasing=go.candlestick.Increasing(
                            line=go.candlestick.increasing.Line(color=_INCREASING)
                        ),
                    )
                ],
                contour=[template.data.Contour(colorscale=colorscale)],
                contourcarpet=[template.data.Contourcarpet(colorscale=colorscale)],
                heatmap=[template.data.Heatmap(colorscale=colorscale)],
                histogram2d=[template.data.Histogram2d(colorscale=colorscale)],
                # The browser recognizes these text colors as the theme's.
                icicle=[
                    template.data.Icicle(textfont=go.icicle.Textfont(color="white"))
                ],
                sankey=[
                    template.data.Sankey(
                        textfont=go.sankey.Textfont(color=_FADED_TEXT_70)
                    )
                ],
                scatter=[
                    template.data.Scatter(
                        marker=go.scatter.Marker(line=go.scatter.marker.Line(width=0))
                    )
                ],
                table=[
                    template.data.Table(
                        cells=go.table.Cells(
                            fill=go.table.cells.Fill(color=_BG_COLOR),
                            font=go.table.cells.Font(color=_BODY_TEXT),
                            line=go.table.cells.Line(color=_FADED_TEXT_05),
                        ),
                        header=go.table.Header(
                            font=go.table.header.Font(color=_FADED_TEXT_70),
                            line=go.table.header.Line(color=_FADED_TEXT_05),
                            fill=go.table.header.Fill(color=_BG_MIX),
                        ),
                    )
                ],
                waterfall=[
                    template.data.Waterfall(
                        increasing=go.waterfall.Increasing(
                            marker=go.waterfall.increasing.Marker(color=_INCREASING)
                        ),
                        decreasing=go.waterfall.Decreasing(
                            marker=go.waterfall.decreasing.Marker(color=_DECREASING)
                        ),
                        totals=go.waterfall.Totals(
                            marker=go.waterfall.totals.Marker(color=_TOTAL)
                        ),
                        connector=go.waterfall.Connector(
                            line=go.waterfall.connector.Line(
                                color=_FADED_TEXT_70, width=2
                            )
                        ),
                    )
                ],
            ),
            layout=go.Layout(
                colorway=_CATEGORY,
                colorscale=go.layout.Colorscale(
                    sequential=colorscale,
                    sequentialminus=colorscale,
                    diverging=[
                        list(pair) for pair in zip(_STOPS, _DIVERGING, strict=True)
                    ],
                ),
                coloraxis=go.layout.Coloraxis(colorscale=colorscale),
            ),
        )
        pio.templates.default = "streamlit"


class _ThemeAfterPlotlyLoads:
    """The loader of the `plotly` package, which registers Streamlit's theme
    once the package is loaded, and retires the hook that waited for it."""

    def __init__(self, loader: Any, hook: _PlotlyImportHook) -> None:
        self._loader = loader
        self._hook = hook

    def create_module(self, spec: Any) -> Any:
        return self._loader.create_module(spec)

    def exec_module(self, module: Any) -> None:
        self._loader.exec_module(module)
        with contextlib.suppress(ValueError):
            sys.meta_path.remove(self._hook)
        configure_streamlit_plotly_theme()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._loader, name)


class _PlotlyImportHook:
    """A finder on `sys.meta_path` that waits for the first import of
    `plotly`, and has Streamlit's theme registered right after it.

    It stays until the package is loaded: a look at whether Plotly is
    installed, with `importlib.util.find_spec`, is not an import.
    """

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        if fullname != "plotly":
            return None
        # The finder that would have found it.
        for finder in sys.meta_path:
            if finder is self:
                continue
            find_spec = getattr(finder, "find_spec", None)
            spec = find_spec(fullname, path, target) if find_spec is not None else None
            if spec is not None:
                if spec.loader is not None:
                    spec.loader = _ThemeAfterPlotlyLoads(spec.loader, self)
                return spec
        return None


def _configure_theme_once_plotly_is_imported() -> None:
    """As Streamlit does when it is imported, makes Streamlit's theme
    Plotly's default template, if Plotly is installed: now, if Plotly is
    imported already; otherwise once it is. Importing Plotly takes longer
    than importing Blitnoï, and apps that do not use it should not wait."""
    if "plotly" in sys.modules:
        configure_streamlit_plotly_theme()
    elif not any(isinstance(finder, _PlotlyImportHook) for finder in sys.meta_path):
        sys.meta_path.insert(0, _PlotlyImportHook())


_configure_theme_once_plotly_is_imported()


@_docs.extends(_docs.callback("on_select"))
def plotly_chart(
    self: DeltaGenerator,
    figure_or_data: Any,
    use_container_width: bool | None = None,
    *,
    width: int | str = "stretch",
    height: int | str = "content",
    theme: str | None = "streamlit",
    key: str | int | None = None,
    on_select: str | Callable[..., Any] = "ignore",
    selection_mode: str | Iterable[str] = ("points", "box", "lasso"),
    config: dict[str, Any] | None = None,
    alt: str | None = None,
) -> Any:
    if use_container_width is not None:
        _LOGGER.warning(_USE_CONTAINER_WIDTH_WARNING)
        if use_container_width:
            width = "stretch"
        elif not isinstance(width, int):
            width = "content"
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True)

    import plotly.io
    import plotly.tools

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
        callback, _ = _callback(self, on_select if callable(on_select) else None)
        if key is not None:
            user_key(key)
            if current() is not None and session_state().is_set_this_run(key):
                raise StreamlitValueAssignmentNotAllowedError(key)

    if _qualified_type_name(figure_or_data) == "matplotlib.figure.Figure":
        figure = plotly.tools.mpl_to_plotly(figure_or_data)
    else:
        figure = plotly.tools.return_figure_from_figure_or_data(
            figure_or_data, validate_figure=True
        )
    form_id = self._current_form_id()
    spec = plotly.io.to_json(figure, validate=False)
    config_json = json.dumps(config or {})
    alt = _alt.normalize_alt(alt)
    # Charts without selections get an ID too, so that the browser keeps
    # their state when they are remounted.
    widget_id = element_id(
        "plotly_chart",
        user_key=key,
        key_as_main_identity=False,
        dg=self,
        plotly_spec=spec,
        plotly_config=config_json,
        selection_mode=selection_mode,
        is_selection_activated=selecting,
        theme=theme,
        width=width,
        height=height,
        alt=alt,
    )
    final_width = _resolve_content_size(width, figure, "width", _DEFAULT_WIDTH)
    final_height = _resolve_content_size(height, figure, "height", _DEFAULT_HEIGHT)

    modes: list[int] = []
    state = None
    if selecting:
        modes = list(_parse_selection_mode(selection_mode))
        serde = _PlotlyChartSelectionSerde()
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
    output = self._enqueue(
        _blitnoi.plotly_chart(
            spec,
            config=config_json,
            theme=theme or "",
            id=widget_id,
            selection_mode=modes,
            form_id=form_id,
            width=final_width,
            height=final_height,
            alt=alt,
        ),
        agent_props=_plotly_agent_props(spec, widget_id, key, modes, alt, selecting),
    )
    return state if selecting else output


def _plotly_agent_props(
    spec: str,
    widget_id: str,
    key: str | None,
    modes: list[int],
    alt: str | None,
    selecting: bool,
) -> str | None:
    """Streamlit 1.67's description of a Plotly chart: its figure as `data`,
    and with selections, what a browser user can select."""
    if not _agent_spec.ACTIVE:
        return None
    from blitnoi import _agent_data  # noqa: PLC0415

    if not selecting:
        return _agent_spec.element(
            "plotly_chart",
            key=key,
            data_builder=lambda: _agent_data.plotly_data(spec),
            alt=alt or None,
        )
    names = {_POINTS: "points", _BOX: "box", _LASSO: "lasso"}
    return _agent_spec.element(
        "plotly_chart",
        key=widget_id,
        data_builder=lambda: _agent_data.plotly_data(spec),
        support="action_unsupported",
        selection_mode=sorted(names[mode] for mode in modes) or None,
        on_select="rerun",
        alt=alt or None,
    )


def is_plotly_chart(value: Any) -> bool:
    """Whether `st.write` shows `value` with `st.plotly_chart`: a figure, a
    list of Plotly objects, or a dict of them."""
    return (
        _qualified_type_name(value) == "plotly.graph_objs._figure.Figure"
        or _is_list_of_plotly_objs(value)
        or _is_probably_plotly_dict(value)
    )


def _is_plotly_obj(value: Any) -> bool:
    return type(value).__module__.startswith("plotly.graph_objs")


def _is_list_of_plotly_objs(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) > 0
        and all(_is_plotly_obj(item) for item in value)
    )


def _is_probably_plotly_dict(value: Any) -> bool:
    if not isinstance(value, dict) or len(value) == 0:
        return False
    if any(k not in {"config", "data", "frames", "layout"} for k in value):
        return False
    return any(_is_plotly_obj(v) or _is_list_of_plotly_objs(v) for v in value.values())


def _qualified_type_name(value: Any) -> str:
    return f"{type(value).__module__}.{type(value).__qualname__}"


def _resolve_content_size(
    size: int | str, figure: Any, dimension: str, default: int
) -> int | str:
    """A "content" size as the figure's own, or Plotly.js's default."""
    if size != "content":
        return size
    figure_size = None
    if isinstance(figure, dict):
        figure_size = figure.get("layout", {}).get(dimension)
    else:
        try:
            figure_size = getattr(figure.layout, dimension)
        except (AttributeError, TypeError):
            _LOGGER.debug("Could not parse %s from figure", dimension)
    if isinstance(figure_size, (int, float)) and figure_size > 0:
        return int(figure_size)
    return default


def _parse_selection_mode(selection_mode: str | Iterable[str]) -> set[int]:
    modes = {selection_mode} if isinstance(selection_mode, str) else set(selection_mode)
    if not modes.issubset(_SELECTION_MODES):
        raise StreamlitValueError(
            "selection_mode", [f"'{mode}'" for mode in sorted(_SELECTION_MODES)]
        )
    numbers = {"points": _POINTS, "box": _BOX, "lasso": _LASSO}
    return {numbers[mode] for mode in modes}


class PlotlySelectionState(ReadOnlyAttributeDictionary):
    """The points, point indices, boxes and lassos selected."""


class PlotlyState(ReadOnlyAttributeDictionary):
    """What a chart with selections returns: its `selection`."""

    def __getitem__(self, key: Any) -> Any:
        if key == "selection":
            item = dict.__getitem__(self, key)
            if not isinstance(item, PlotlySelectionState):
                item = PlotlySelectionState(item)
                dict.__setitem__(self, key, item)
            return item
        return super().__getitem__(key)


class _PlotlyChartSelectionSerde:
    def deserialize(self, ui_value: str | None) -> PlotlyState:
        empty = PlotlyState(
            {
                "selection": PlotlySelectionState(
                    {"points": [], "point_indices": [], "box": [], "lasso": []}
                )
            }
        )
        if ui_value is None:
            return empty
        parsed = _json.loads(ui_value)
        if "selection" not in parsed:  # pragma: no cover
            return empty
        parsed["selection"] = PlotlySelectionState(parsed["selection"])
        return PlotlyState(parsed)

    def serialize(self, selection_state: PlotlyState) -> str:
        return json.dumps(selection_state, default=str)
