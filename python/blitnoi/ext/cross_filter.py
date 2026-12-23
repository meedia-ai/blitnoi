# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Cross-filtering between charts and dataframes: `bn.ext.cross_filter`, a
Blitnoï extension (docs/specs/speci_issue_12395.md).

A cross-filter is a set of views over one frame. A view is one element's
selection and the column it filters, and each view is given the data
filtered by every other view but never by its own selection, so that a click
in any of them updates all the others and further clicks drill down.

A view drawn at the top of the script is filtered by a selection made at the
bottom, with no placeholder and no second rerun: the selection of the
previous run is in `st.session_state` before this one draws anything, and
declaring the views before the first `cf.data()` call is what lets the first
element know what the last one filters.

Nothing is added to the page and no element changes: this reads the
selections Streamlit already writes and returns frames. A frame that comes
in lazy goes out lazy, its filters composed into the source's own
expressions (FR-8).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, cast

from blitnoi import _dataframe_util as data_util
from blitnoi import _json
from blitnoi._state import (
    STREAMLIT_INTERNAL_KEY_PREFIX,
    current,
    current_fragment_id,
    session_state,
)
from blitnoi.errors import StreamlitAPIException

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from numpy.typing import NDArray

__all__ = ["CrossFilter", "cross_filter"]

MODES = ("in", "range", "rows")
SCOPES = ("auto", "app", "fragment")
# What a cross-filter remembers between runs, hidden from st.session_state as
# Streamlit's own entries are: what each view was given when it was drawn,
# which turns a row selection into values (§4.2), the fragment it was drawn
# in (FR-2's `scope`), the filters of the widgets that joined after the
# frames went out (FR-6), and what the last run of the page saw (FR-11).
_STATE_PREFIX = f"{STREAMLIT_INTERNAL_KEY_PREFIX}_BLITNOI_CROSS_FILTER_"


@dataclass(frozen=True)
class _Filter:
    """One mapped selection: the rows it keeps, in the source's terms."""

    kind: str  # "values", "range", "rows" or "call"
    column: str | None = None
    values: tuple[Any, ...] = ()
    bounds: tuple[Any, ...] = ()  # (low, high) for a range
    rows: tuple[int, ...] = ()
    call: Any = None  # what a `transform` returned, applied to the frame
    view: str = ""

    def described(self) -> dict[str, Any]:
        """What `cf.selections` shows of it."""
        if self.kind == "values":
            return {"column": self.column, "values": self.values}
        if self.kind == "range":
            return {"column": self.column, "range": self.bounds}
        if self.kind == "rows":
            return {"rows": self.rows}
        return {"column": self.column, "filter": "transform"}


@dataclass
class _View:
    """An element's selection, and what it filters (FR-2)."""

    name: str
    column: str | None = None
    columns: dict[str, str] | None = None
    transform: Any = None
    mode: str = "in"
    scope: str = "auto"


@dataclass
class _Drawn:
    """What a view was given the last time it was drawn: the filters that
    made its frame, and the fragment the call was in."""

    filters: tuple[Any, ...] = ()
    fragment: str = ""


@dataclass
class _Memory:
    """A cross-filter's own entry in the session state."""

    drawn: dict[str, _Drawn] = field(default_factory=dict)
    widgets: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    params: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    cleared: dict[str, Any] = field(default_factory=dict)
    seen: Any = None


def cross_filter(data: Any, *, key: str | None = None) -> CrossFilter:
    """Blitnoï extension: a set of views over `data` that filter each other.

    Declare a view per element that has a selection, draw each from
    `cf.data(name)`, and read `cf.filtered` for a metric or a download::

        cf = bn.ext.cross_filter(sales, key="sales")
        cf.view("by_region", column="region")
        cf.view("orders", column="order_id")

        bn.plotly_chart(bar(cf.data("by_region")), on_select="rerun", key="by_region")
        bn.dataframe(cf.data("orders"), on_select="rerun", key="orders")
        bn.caption(cf.report(clear=False))

    `key` names the cross-filter, as a widget key names a widget; without
    one, the call site names it. Called again with the same key in the same
    run, it gives the same object back.
    """
    context = current()
    name = key if key is not None else _call_site_key()
    if not isinstance(name, str) or not name:
        raise StreamlitAPIException(
            "A cross-filter's key must be a non-empty string.",
            error_id="cross-filter-key-invalid",
        )
    existing = _registry(context).get(name)
    if existing is not None:
        return existing
    built = CrossFilter(data, name)
    _registry(context)[name] = built
    return built


class CrossFilter:
    """A frame, its views, and the selections in play (FR-1).

    Built by `bn.ext.cross_filter`, rebuilt at every run: it keeps nothing of
    its own between runs but what the views were given when they were drawn.
    """

    def __init__(self, data: Any, key: str) -> None:
        self._key = key
        self._source = _source_for(data)
        self._views: dict[str, _View] = {}
        self._widgets: dict[str, tuple[_Filter, ...]] = {}
        self._mapped: dict[str, tuple[_Filter, ...]] | None = None
        self._served = False

    # -- Declaring what filters what -------------------------------------

    def view(
        self,
        name: str,
        *,
        column: str | None = None,
        columns: Mapping[str, str] | None = None,
        transform: Callable[[Any], Any] | None = None,
        mode: str = "in",
        scope: str = "auto",
    ) -> CrossFilter:
        """Declares that the element keyed `name` filters `column` (FR-2).

        `columns` gives a column per selection field, for a brush over two
        axes (`{"x": "date", "y": "amount"}`). `transform` takes the raw
        selection and returns what it filters, for a shape Blitnoï does not
        map by itself. `mode` is `"in"` for a set of values, `"range"` for an
        interval and `"rows"` for a row selection kept as rows. `scope` says
        what a selection in this view reruns: `"fragment"`, `"app"`, or
        `"auto"`, which is the fragment when every view is drawn in it.

        Every view is declared before the first `cf.data()` of the run: the
        element drawn first must already know what the last one filters.
        """
        if self._served:
            raise StreamlitAPIException(
                "All cross-filter views must be declared before the first "
                "cf.data() call of a run.",
                error_id="cross-filter-late-view",
            )
        if name in self._views:
            raise StreamlitAPIException(
                f'The cross-filter already has a view named "{name}".',
                error_id="cross-filter-duplicate-view",
            )
        if mode not in MODES:
            raise StreamlitAPIException(
                f"mode must be one of {', '.join(repr(m) for m in MODES)}, not {mode!r}.",
                error_id="cross-filter-mode-invalid",
            )
        if scope not in SCOPES:
            raise StreamlitAPIException(
                f"scope must be one of {', '.join(repr(s) for s in SCOPES)}, not {scope!r}.",
                error_id="cross-filter-scope-invalid",
            )
        self._check_column(column)
        for mapped in (columns or {}).values():
            self._check_column(mapped)
        self._views[name] = _View(
            name, column, dict(columns) if columns else None, transform, mode, scope
        )
        return self

    def views(self, views: Mapping[str, Mapping[str, Any] | str]) -> CrossFilter:
        """Declares several views at once, each by its name and its column or
        its parameters: `cf.views({"by_region": "region", "orders":
        {"column": "order_id", "mode": "in"}})`."""
        for name, spec in views.items():
            self.view(name, **({"column": spec} if isinstance(spec, str) else spec))  # ty: ignore[invalid-argument-type]
        return self

    def widget(
        self,
        name: str,
        value: Any,
        *,
        column: str,
        mode: str = "in",
    ) -> CrossFilter:
        """Brings an ordinary widget into the cross-filter (FR-6).

        A widget filters every view and is filtered by none, so it is read
        where it is drawn: called before the first `cf.data()` of the run its
        value filters this run, called after it filters from the next one, as
        every Streamlit widget already does.
        """
        if mode not in MODES[:2]:
            raise StreamlitAPIException(
                f"A widget's mode is 'in' or 'range', not {mode!r}.",
                error_id="cross-filter-mode-invalid",
            )
        self._check_column(column)
        self._widgets[name] = _widget_filters(name, value, column, mode)
        memory = self._memory()
        memory.widgets[name] = tuple(_freeze(f) for f in self._widgets[name])
        self._remember(memory)
        return self

    # -- The frames ------------------------------------------------------

    def data(self, name: str | None = None) -> Any:
        """The frame filtered by every view but `name`'s own (FR-3).

        Without a name, the frame filtered by all of them, which is what a
        metric, a total or a download should show.
        """
        if name is not None and name not in self._views:
            raise StreamlitAPIException(
                f'"{name}" is not a cross-filter view. Declare it with '
                f'cf.view("{name}", column=...).',
                error_id="cross-filter-unknown-view",
            )
        self._served = True  # no view may be declared after this (FR-2)
        filters = self._filters(excluding=name)
        frame = self._source.apply(filters)
        if name is not None:
            self._draws(name, filters)
        return frame

    @property
    def filtered(self) -> Any:
        """The frame filtered by every view, as `cf.data()` gives it."""
        return self.data()

    @property
    def selections(self) -> dict[str, Any]:
        """What each view and each widget selects, after mapping (FR-5)."""
        self._map()
        described: dict[str, Any] = {}
        for name, filters in (self._mapped or {}).items():
            if not filters:
                continue
            shown = [f.described() for f in filters]
            described[name] = shown[0] if len(shown) == 1 else shown
        return described

    @property
    def key(self) -> str:
        """The name the cross-filter goes by."""
        return self._key

    # -- The report ------------------------------------------------------

    def report(self, *, container: Any = None, clear: bool = True) -> str:
        """A line stating what is filtered, and a button that clears it.

        With `clear=False` the text is returned alone, for an app that lays
        it out itself, or for an `alt` that says what a chart shows.
        """
        text = self._report_text()
        if not clear:
            return text
        import blitnoi as bn  # noqa: PLC0415 (a module that imports this one)

        target = container if container is not None else bn
        line, action = target.columns([5, 1], vertical_alignment="center")
        line.caption(text)
        if action.button(
            "Clear",
            key=f"cross-filter-clear-{self._key}",
            disabled=not self.selections,
            width="stretch",
        ):
            self.reset()
            bn.rerun()
        return text

    def reset(self, *names: str) -> None:
        """Clears the named views, or every view and every widget filter."""
        state = session_state()
        memory = self._memory()
        for name in names or tuple(self._views):
            if name not in self._views:
                raise StreamlitAPIException(
                    f'"{name}" is not a cross-filter view. Declare it with '
                    f'cf.view("{name}", column=...).',
                    error_id="cross-filter-unknown-view",
                )
            try:
                current_value = state[name]
            except KeyError:
                current_value = None
            memory.params.pop(name, None)
            if _is_empty_selection(current_value):
                continue
            # The selection the view is cleared at, which it filters by no
            # more until it changes. Only a dataframe takes a value set from
            # the server, so only its grid clears itself; a chart keeps the
            # marks it highlighted until the viewer clicks them again.
            memory.cleared[name] = _plain(current_value)
            if _is_dataframe_selection(current_value):
                # As a widget's own command sets its value: the report is
                # drawn after the grid it clears, and `st.session_state`
                # refuses to write to a widget already instantiated.
                state.reset_state_value(name, _emptied(current_value))
        if not names:
            self._widgets.clear()
            memory.widgets.clear()
        self._remember(memory)
        self._mapped = None

    # -- Query parameters -------------------------------------------------

    def to_query_params(self) -> dict[str, str]:
        """The selections as query parameters, ready for
        `st.query_params.update(cf.to_query_params())` (FR-11)."""
        params: dict[str, str] = {}
        self._map()
        for name, filters in (self._mapped or {}).items():
            payload = [_as_param(f) for f in filters if f.kind in {"values", "range"}]
            if payload:
                params[f"{self._key}.{name}"] = _json.dumps(payload, default=str)
        return params

    def from_query_params(self, params: Mapping[str, Any] | None = None) -> list[str]:
        """Applies the filters a link carries, and names the views it set.

        A view keeps the filter the link gave until its own element reports a
        selection, or until `cf.reset()`.
        """
        if params is None:
            import blitnoi as bn  # noqa: PLC0415 (a module that imports this one)

            params = bn.query_params
        memory = self._memory()
        applied = []
        for name in self._views:
            raw = params.get(f"{self._key}.{name}")
            if raw is None:
                continue
            filters = tuple(
                _freeze(f)
                for f in _from_param(name, raw if isinstance(raw, str) else raw[0])
            )
            memory.params[name] = filters
            applied.append(name)
        self._remember(memory)
        self._mapped = None
        return applied

    # -- Mapping selections to filters -------------------------------------

    def _filters(self, *, excluding: str | None) -> tuple[_Filter, ...]:
        self._map()
        mapped = self._mapped or {}
        return tuple(
            one
            for name, filters in mapped.items()
            if name != excluding
            for one in filters
        )

    def _map(self) -> None:
        """Maps every selection once per run, and reruns the page when a view
        of another fragment has to hear of it (FR-11)."""
        if self._mapped is not None:
            return
        memory = self._memory()
        mapped: dict[str, tuple[_Filter, ...]] = {}
        for name, view in self._views.items():
            mapped[name] = self._map_view(view, memory)
        for name, frozen in memory.widgets.items():
            if name not in self._widgets:
                mapped[name] = tuple(_thaw(one) for one in frozen)
        mapped.update(self._widgets)
        # A brush over a time axis gives milliseconds, and a link gives text:
        # both are read in the column's own terms, once, so that the frames,
        # `cf.selections` and the report all say the same thing.
        mapped = {
            name: tuple(self._source.coerce(one) for one in filters)
            for name, filters in mapped.items()
        }
        self._mapped = mapped
        self._settle_scope(mapped, memory)

    def _map_view(self, view: _View, memory: _Memory) -> tuple[_Filter, ...]:
        state = session_state()
        try:
            raw = state[view.name]
        except KeyError:
            raw = None
        if _is_empty_selection(raw):
            # Nothing selected: a link's filter holds until the element has
            # a selection of its own.
            return tuple(_thaw(one) for one in memory.params.get(view.name, ()))
        if view.name in memory.cleared:
            if memory.cleared[view.name] == _plain(raw):
                return ()  # Cleared, and the element still holds it.
            memory.cleared.pop(view.name)
            self._remember(memory)
        if view.transform is not None:
            return _transformed(view, raw)
        return self._from_element(view, raw, memory)

    def _from_element(
        self, view: _View, raw: Any, memory: _Memory
    ) -> tuple[_Filter, ...]:
        selection = raw.get("selection") if isinstance(raw, dict) else None
        if not isinstance(selection, dict):
            raise _unmappable(view)
        if {"rows", "columns", "cells"} & set(selection):
            return self._from_dataframe(view, selection, memory)
        if {"points", "box", "lasso"} & set(selection):
            return _from_plotly(view, selection)
        if {"objects", "indices"} & set(selection):
            return _from_pydeck(view, selection)
        return _from_vega(view, selection)

    def _from_dataframe(
        self, view: _View, selection: Mapping[str, Any], memory: _Memory
    ) -> tuple[_Filter, ...]:
        """A row selection: positions into the frame the view was given,
        which is why the cross-filter remembers what it gave it."""
        rows = [int(row) for row in selection.get("rows") or ()]
        if not rows:
            return ()  # A column or cell selection filters no rows.
        if not self._source.eager:
            raise StreamlitAPIException(
                f'The filter of "{view.name}" cannot be pushed into this lazy '
                "dataframe. A row selection is positional: give the view a "
                "transform=, or filter on a column's values.",
                error_id="cross-filter-not-pushable",
            )
        drawn = memory.drawn.get(view.name, _Drawn())
        given = tuple(_thaw(one, self._views) for one in drawn.filters)
        if view.mode == "rows" or view.column is None:
            positions = self._source.positions(given)
            kept = tuple(int(positions[row]) for row in rows if row < len(positions))
            return (_Filter("rows", rows=kept, view=view.name),)
        frame = self._source.apply(given)
        kept_values = tuple(_source_for(frame).values_at(view.column, rows))
        return (_Filter("values", view.column, values=kept_values, view=view.name),)

    def _settle_scope(
        self, mapped: Mapping[str, tuple[_Filter, ...]], memory: _Memory
    ) -> None:
        """What a selection reruns: a fragment run whose views are seen
        elsewhere asks for a run of the page instead (FR-2, FR-11)."""
        state = [(name, tuple(_freeze(f) for f in fs)) for name, fs in mapped.items()]
        fragment = current_fragment_id()
        if not fragment:
            memory.seen = state
            self._remember(memory)
            return
        if memory.seen is None or memory.seen == state:
            return
        changed = {
            name for name, fs in state if dict(memory.seen or {}).get(name) != fs
        }
        if any(self._scope_of(name, memory) == "app" for name in changed):
            memory.seen = state
            self._remember(memory)
            import blitnoi as bn  # noqa: PLC0415 (a module that imports this one)

            bn.rerun(scope="app")

    def _scope_of(self, name: str, memory: _Memory) -> str:
        view = self._views.get(name)
        scope = view.scope if view is not None else "auto"
        if scope != "auto":
            return scope
        fragments = {drawn.fragment for drawn in memory.drawn.values()}
        here = current_fragment_id()
        return "fragment" if fragments <= {here} and here else "app"

    # -- What the views were given ----------------------------------------

    def _draws(self, name: str, filters: tuple[_Filter, ...]) -> None:
        memory = self._memory()
        memory.drawn[name] = _Drawn(
            tuple(_freeze(f) for f in filters), current_fragment_id()
        )
        self._remember(memory)

    def _memory(self) -> _Memory:
        state = session_state()
        try:
            memory = state[f"{_STATE_PREFIX}{self._key}"]
        except KeyError:
            memory = None
        return memory if isinstance(memory, _Memory) else _Memory()

    def _remember(self, memory: _Memory) -> None:
        session_state()[f"{_STATE_PREFIX}{self._key}"] = memory

    # -- The text of the report -------------------------------------------

    def _report_text(self) -> str:
        self._map()
        clauses = [
            _clause(name, one)
            for name, filters in (self._mapped or {}).items()
            for one in filters
        ]
        counts = self._counts()
        return " · ".join([counts, *clauses] if counts else clauses) or "no data"

    def _counts(self) -> str:
        """Rows left of the rows there are, when the source counts them
        without a scan (FR-7)."""
        total = self._source.length
        if total is None:
            return ""
        kept = self._source.count(self._filters(excluding=None))
        if kept == total:
            return f"{total:,} rows"
        return f"{kept:,} of {total:,} rows"

    def _check_column(self, column: str | None) -> None:
        if column is None:
            return
        known = self._source.columns
        if known is not None and column not in known:
            raise StreamlitAPIException(
                f'Column "{column}" is not in the cross-filter\'s data.',
                error_id="cross-filter-unknown-column",
            )


# -- Reading each element's selection (FR-4) --------------------------------


def _transformed(view: _View, raw: Any) -> tuple[_Filter, ...]:
    """What a `transform` returned: a callable that filters the frame, the
    values or the interval to filter on, or nothing."""
    result = view.transform(raw)
    if result is None or (isinstance(result, (list, tuple, set)) and not result):
        return ()
    if callable(result):
        return (_Filter("call", view.column, call=result, view=view.name),)
    if isinstance(result, dict):
        if "values" in result:
            column = result.get("column") or view.column
            return (
                _Filter(
                    "values", column, values=tuple(result["values"]), view=view.name
                ),
            )
        if "range" in result:
            column = result.get("column") or view.column
            low, high = result["range"]
            return (_Filter("range", column, bounds=(low, high), view=view.name),)
        raise _unmappable(view)
    if view.mode == "range":
        low, high = result
        return (_Filter("range", view.column, bounds=(low, high), view=view.name),)
    return (_Filter("values", view.column, values=tuple(result), view=view.name),)


def _from_plotly(view: _View, selection: Mapping[str, Any]) -> tuple[_Filter, ...]:
    """Points through `customdata`, then the trace's `x` or `y`; boxes and
    lassos as an interval per axis (Q2)."""
    filters: list[_Filter] = []
    points = selection.get("points") or ()
    if points:
        field = (view.columns or {}).get("point") or "customdata"
        values = []
        for point in points:
            value = _point_value(point, field)
            if value is _MISSING:
                raise _unmappable(view)
            values.append(value)
        filters.append(
            _Filter("values", view.column, values=tuple(values), view=view.name)
        )
    for shape in (*(selection.get("box") or ()), *(selection.get("lasso") or ())):
        for axis in ("x", "y"):
            column = (view.columns or {}).get(axis)
            if column is None and axis == "x" and not view.columns:
                column = view.column
            bounds = shape.get(axis)
            if column is None or not bounds:
                continue
            filters.append(
                _Filter(
                    "range",
                    column,
                    bounds=(min(bounds), max(bounds)),
                    view=view.name,
                )
            )
    if not filters:
        raise _unmappable(view)
    return tuple(filters)


_MISSING = object()


def _point_value(point: Mapping[str, Any], field: str) -> Any:
    if field == "customdata":
        custom = point.get("customdata")
        if custom:
            return custom[0] if isinstance(custom, (list, tuple)) else custom
        for axis in ("x", "y"):
            if point.get(axis) is not None:
                return point[axis]
        return _MISSING
    value = point.get(field)
    return _MISSING if value is None else value


def _from_pydeck(view: _View, selection: Mapping[str, Any]) -> tuple[_Filter, ...]:
    objects = selection.get("objects") or {}
    values = []
    for picked in objects.values():
        for item in picked:
            if not isinstance(item, dict) or view.column not in item:
                raise _unmappable(view)
            values.append(item[view.column])
    if not values:
        return ()
    return (_Filter("values", view.column, values=tuple(values), view=view.name),)


def _from_vega(view: _View, selection: Mapping[str, Any]) -> tuple[_Filter, ...]:
    """Each parameter's value: the rows a point parameter selected, or, field
    by field, the values or the interval it holds.

    A point parameter gives the rows it picked, each with the fields the
    parameter names; an interval parameter gives a list per field, which is
    an interval over a quantitative or temporal axis and the values held
    over a nominal one, as a brush over a bar chart gives both at once.
    `mode="range"` reads a pair of dates written as text as an interval too.
    """
    filters: list[_Filter] = []
    for value in selection.values():
        if isinstance(value, list):
            if not value:
                continue
            if view.column is None or not isinstance(value[0], dict):
                raise _unmappable(view)
            if view.column not in value[0]:
                raise _unmappable(view)
            filters.append(
                _Filter(
                    "values",
                    view.column,
                    values=tuple(row[view.column] for row in value),
                    view=view.name,
                )
            )
        elif isinstance(value, dict):
            for name, held in value.items():
                if not isinstance(held, (list, tuple)) or not held:
                    continue  # `vlPoint` and the other signals Vega adds.
                column = (view.columns or {}).get(name) or view.column or name
                if _interval_like(held, view.mode):
                    filters.append(
                        _Filter(
                            "range", column, bounds=(held[0], held[1]), view=view.name
                        )
                    )
                else:
                    filters.append(
                        _Filter("values", column, values=tuple(held), view=view.name)
                    )
    if not filters:
        return ()
    return tuple(filters)


def _interval_like(held: Sequence[Any], mode: str) -> bool:
    """Whether a field's pair is the ends of an interval rather than the two
    values a brush holds: numbers always are, text only where the view asked
    for a range."""
    if len(held) != 2:
        return False
    if all(isinstance(end, (int, float)) and not isinstance(end, bool) for end in held):
        return True
    return mode == "range"


def _widget_filters(
    name: str, value: Any, column: str, mode: str
) -> tuple[_Filter, ...]:
    if value is None:
        return ()
    if mode == "range":
        low, high = value
        return (_Filter("range", column, bounds=(low, high), view=name),)
    values = value if isinstance(value, (list, tuple, set, frozenset)) else (value,)
    if not values:
        return ()
    return (_Filter("values", column, values=tuple(values), view=name),)


def _is_dataframe_selection(raw: Any) -> bool:
    selection = raw.get("selection") if isinstance(raw, dict) else None
    return isinstance(selection, dict) and bool(
        {"rows", "columns", "cells"} & set(selection)
    )


def _plain(value: Any) -> Any:
    """A selection as plain data, which compares equal to the shaped value
    the elements return and which session state may persist."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _is_empty_selection(raw: Any) -> bool:
    if raw is None:
        return True
    if isinstance(raw, dict):
        selection = raw.get("selection", raw)
        if isinstance(selection, dict):
            return not any(bool(value) for value in selection.values())
    return not bool(raw)


def _unmappable(view: _View) -> StreamlitAPIException:
    return StreamlitAPIException(
        f'The selection of "{view.name}" cannot be mapped to a filter on '
        f'"{view.column}". Pass transform= to map it yourself.',
        error_id="cross-filter-unmappable",
    )


# -- Filters that survive a run ---------------------------------------------


def _freeze(one: _Filter) -> tuple[Any, ...]:
    """A filter as plain data, which session state may hold and persist."""
    if one.kind == "call":
        return ("call", one.view, one.column)
    return (one.kind, one.column, one.values, one.bounds, one.rows)


def _thaw(frozen: tuple[Any, ...], views: Mapping[str, _View] | None = None) -> _Filter:
    if frozen[0] == "call":
        # A transform is a function of the selection alone, so it is run
        # again rather than kept.
        name, column = frozen[1], frozen[2]
        view = (views or {}).get(name)
        if view is not None and view.transform is not None:
            state = session_state()
            try:
                raw = state[name]
            except KeyError:
                raw = None
            filters = _transformed(view, raw)
            if filters:
                return filters[0]
        return _Filter("values", column, values=(), view=name)
    kind, column, values, bounds, rows = frozen
    return _Filter(kind, column, values, bounds, rows)


def _as_param(one: _Filter) -> dict[str, Any]:
    if one.kind == "range":
        return {"column": one.column, "range": list(one.bounds)}
    return {"column": one.column, "values": list(one.values)}


def _from_param(name: str, raw: str) -> list[_Filter]:
    try:
        payload = _json.loads(raw)
    except ValueError as error:
        raise StreamlitAPIException(
            f'The query parameter of "{name}" is not a cross-filter selection.',
            error_id="cross-filter-unmappable",
        ) from error
    filters = []
    for entry in payload if isinstance(payload, list) else [payload]:
        column = entry.get("column")
        if "range" in entry:
            low, high = entry["range"]
            filters.append(_Filter("range", column, bounds=(low, high), view=name))
        else:
            filters.append(
                _Filter(
                    "values", column, values=tuple(entry.get("values", ())), view=name
                )
            )
    return filters


def _emptied(value: Any) -> Any:
    """The same selection with nothing selected, whatever its shape."""
    if isinstance(value, dict):
        return {key: _emptied(item) for key, item in value.items()}
    if isinstance(value, list):
        return []
    if isinstance(value, tuple):
        return ()
    return value


def _as_time(value: Any) -> Any:
    """A bound over a time axis: Vega brushes give milliseconds and a link
    gives text; anything else is already a moment."""
    import pandas as pd  # noqa: PLC0415 (pandas is a dependency, imported late)

    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return pd.to_datetime(value, unit="ms")
    if isinstance(value, str):
        return pd.to_datetime(value)
    return value


def _clause(name: str, one: _Filter) -> str:
    if one.kind == "values":
        if len(one.values) == 1:
            return f"{name}: {one.values[0]}"
        return f"{name}: {len(one.values)} selected"
    if one.kind == "range":
        low, high = one.bounds
        return f"{name}: {_short(low)} – {_short(high)}"
    if one.kind == "rows":
        return f"{name}: {len(one.rows)} rows"
    return f"{name}: filtered"


def _short(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:,.4g}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)[:19]


# -- The sources ------------------------------------------------------------


def _within(rows: Sequence[int], length: int) -> list[int]:
    """The positions of `rows` in a column of `length`, those from the end
    counted from the start, as a list indexes them, without those past the
    end."""
    return [row + length if row < 0 else row for row in rows if -length <= row < length]


class _Source:
    """What a cross-filter needs of the data: its columns, and a frame of the
    same type with the rows a set of filters keeps."""

    eager = True

    def __init__(self, data: Any) -> None:
        self.data = data

    @property
    def columns(self) -> set[str] | None:
        return None

    @property
    def length(self) -> int | None:
        return None

    def apply(self, filters: Sequence[_Filter]) -> Any:
        raise NotImplementedError

    def count(self, filters: Sequence[_Filter]) -> int:
        raise NotImplementedError

    def positions(self, filters: Sequence[_Filter]) -> Sequence[int] | NDArray[Any]:
        raise NotImplementedError

    def values_at(self, column: str, rows: Sequence[int]) -> Sequence[Any]:
        """The values of `column` at the positions `rows`, as a list indexes
        them, without those past the end: only the rows a selection names
        are read, not the whole column."""
        raise NotImplementedError

    def coerce(self, one: _Filter) -> _Filter:
        """The filter in the column's own terms; unchanged where the source
        cannot tell what those are."""
        return one


class _EagerSource(_Source):
    """An eager frame: the filters become one boolean mask per view, applied
    once, so that `cf.data` costs no more than the mask a hand-written
    dashboard writes (AC-11)."""

    eager = True

    @property
    def length(self) -> int:
        return self._length()

    def apply(self, filters: Sequence[_Filter]) -> Any:
        mask, calls = self._mask(filters)
        frame = self.data if mask is None else self._take_mask(mask)
        for one in calls:
            frame = one.call(frame)
        return frame

    def count(self, filters: Sequence[_Filter]) -> int:
        mask, calls = self._mask(filters)
        if calls:
            return _length_of(self.apply(filters))
        return self._length() if mask is None else int(mask.sum())

    def positions(self, filters: Sequence[_Filter]) -> Sequence[int] | NDArray[Any]:
        import numpy as np  # noqa: PLC0415 (optional until a view is positional)

        mask, calls = self._mask(filters)
        if calls:
            raise StreamlitAPIException(
                f'The selection of "{calls[0].view}" cannot be mapped to rows '
                "of the data. Give the view a column= to filter on.",
                error_id="cross-filter-unmappable",
            )
        if mask is None:
            return range(self._length())
        return np.flatnonzero(mask)

    def _mask(self, filters: Sequence[_Filter]) -> tuple[Any, list[_Filter]]:
        import numpy as np  # noqa: PLC0415 (optional until a view filters)

        mask = None
        calls = []
        for one in filters:
            if one.kind == "call":
                calls.append(one)
                continue
            if one.kind == "rows":
                here = np.zeros(self._length(), dtype=bool)
                rows = [row for row in one.rows if 0 <= row < self._length()]
                here[rows] = True
            elif one.kind == "values":
                here = self._mask_values(one)
            else:
                here = self._mask_range(one)
            mask = here if mask is None else (mask & here)
        return mask, calls

    def _mask_values(self, one: _Filter) -> Any:
        raise NotImplementedError

    def _mask_range(self, one: _Filter) -> Any:
        raise NotImplementedError

    def _take_mask(self, mask: Any) -> Any:
        raise NotImplementedError

    def _length(self) -> int:
        raise NotImplementedError

    def _refuse_unordered(self, column: str, dtype: Any) -> None:
        raise StreamlitAPIException(
            f'mode="range" needs an ordered column; "{column}" is {dtype}.',
            error_id="cross-filter-mode-invalid",
        )


class _PandasSource(_EagerSource):
    @property
    def columns(self) -> set[str]:
        return {str(name) for name in self.data.columns}

    def values_at(self, column: str, rows: Sequence[int]) -> Sequence[Any]:
        return list(self.data[column].iloc[_within(rows, self._length())])

    def _length(self) -> int:
        return len(self.data)

    def _take_mask(self, mask: Any) -> Any:
        return self.data[mask]

    def coerce(self, one: _Filter) -> _Filter:
        import pandas as pd  # noqa: PLC0415 (pandas is a dependency, imported late)

        if one.column is None or one.column not in self.data:
            return one
        column = self.data[one.column]
        if not pd.api.types.is_datetime64_any_dtype(column):
            return one
        if one.kind == "values":
            return replace(one, values=tuple(_as_time(v) for v in one.values))
        if one.kind == "range":
            low, high = one.bounds
            return replace(one, bounds=(_as_time(low), _as_time(high)))
        return one

    def _mask_values(self, one: _Filter) -> Any:
        return self.data[one.column].isin(list(one.values)).to_numpy()

    def _mask_range(self, one: _Filter) -> Any:
        import pandas as pd  # noqa: PLC0415 (pandas is a dependency, imported late)

        column = self.data[one.column]
        if not (
            pd.api.types.is_numeric_dtype(column)
            or pd.api.types.is_datetime64_any_dtype(column)
            or pd.api.types.is_timedelta64_dtype(column)
        ):
            self._refuse_unordered(one.column or "", column.dtype)
        low, high = one.bounds
        return column.between(low, high).to_numpy()


class _PolarsSource(_EagerSource):
    @property
    def columns(self) -> set[str]:
        return set(self.data.columns)

    def values_at(self, column: str, rows: Sequence[int]) -> Sequence[Any]:
        values: Sequence[Any] = (
            self.data[column].gather(_within(rows, self._length())).to_list()
        )
        return values

    def _length(self) -> int:
        height: int = self.data.height
        return height

    def _take_mask(self, mask: Any) -> Any:
        import polars as pl  # noqa: PLC0415 (polars is not a dependency)

        return self.data.filter(pl.Series(mask))

    def _mask_values(self, one: _Filter) -> Any:
        return self.data[one.column].is_in(list(one.values)).to_numpy()

    def _mask_range(self, one: _Filter) -> Any:
        column = self.data[one.column]
        if not (column.dtype.is_numeric() or column.dtype.is_temporal()):
            self._refuse_unordered(one.column or "", column.dtype)
        low, high = one.bounds
        return column.is_between(low, high).to_numpy()


class _ArrowSource(_EagerSource):
    @property
    def columns(self) -> set[str]:
        return set(self.data.column_names)

    def values_at(self, column: str, rows: Sequence[int]) -> Sequence[Any]:
        values: Sequence[Any] = (
            self.data[column].take(_within(rows, self._length())).to_pylist()
        )
        return values

    def _length(self) -> int:
        rows: int = self.data.num_rows
        return rows

    def _take_mask(self, mask: Any) -> Any:
        import pyarrow as pa  # noqa: PLC0415 (pyarrow is a dependency, imported late)

        return self.data.filter(pa.array(mask))

    def _mask_values(self, one: _Filter) -> Any:
        import pyarrow as pa  # noqa: PLC0415 (pyarrow is a dependency, imported late)
        import pyarrow.compute as pc  # noqa: PLC0415

        column = self.data[one.column]
        found = pc.is_in(column, value_set=pa.array(list(one.values), column.type))
        return found.to_numpy(zero_copy_only=False)

    def _mask_range(self, one: _Filter) -> Any:
        import pyarrow as pa  # noqa: PLC0415 (pyarrow is a dependency, imported late)
        import pyarrow.compute as pc  # noqa: PLC0415

        column = self.data[one.column]
        if not (
            pa.types.is_integer(column.type)
            or pa.types.is_floating(column.type)
            or pa.types.is_decimal(column.type)
            or pa.types.is_temporal(column.type)
        ):
            self._refuse_unordered(one.column or "", column.type)
        low, high = one.bounds
        within = pc.and_(pc.greater_equal(column, low), pc.less_equal(column, high))
        return within.to_numpy(zero_copy_only=False)


class _LazySource(_Source):
    """A source that computes its rows on demand: the filters are composed
    into its own expressions and nothing is materialized (FR-8). It has no
    length, so it is never counted, and a positional selection is refused
    before it is asked for positions or values."""

    eager = False

    def apply(self, filters: Sequence[_Filter]) -> Any:
        frame = self.data
        for one in filters:
            if one.kind == "call":
                frame = one.call(frame)
            elif one.kind == "values":
                frame = self._values(frame, one)
            elif one.kind == "range":
                frame = self._range(frame, one)
            else:
                raise StreamlitAPIException(
                    f'The filter of "{one.view}" cannot be pushed into this '
                    "lazy dataframe.",
                    error_id="cross-filter-not-pushable",
                )
        return frame

    def _values(self, frame: Any, one: _Filter) -> Any:
        raise NotImplementedError

    def _range(self, frame: Any, one: _Filter) -> Any:
        raise NotImplementedError


# pylint: disable-next=abstract-method
class _PolarsLazySource(_LazySource):
    @property
    def columns(self) -> set[str]:
        return set(self.data.collect_schema().names())

    def _values(self, frame: Any, one: _Filter) -> Any:
        import polars as pl  # noqa: PLC0415 (polars is not a dependency)

        return frame.filter(pl.col(cast("str", one.column)).is_in(list(one.values)))

    def _range(self, frame: Any, one: _Filter) -> Any:
        import polars as pl  # noqa: PLC0415 (polars is not a dependency)

        low, high = one.bounds
        return frame.filter(pl.col(cast("str", one.column)).is_between(low, high))


# pylint: disable-next=abstract-method
class _IbisSource(_LazySource):
    @property
    def columns(self) -> set[str]:
        return set(self.data.columns)

    def _values(self, frame: Any, one: _Filter) -> Any:
        return frame.filter(frame[one.column].isin(list(one.values)))

    def _range(self, frame: Any, one: _Filter) -> Any:
        low, high = one.bounds
        return frame.filter(frame[one.column].between(low, high))


# pylint: disable-next=abstract-method
class _DuckDBSource(_LazySource):
    @property
    def columns(self) -> set[str]:
        return set(self.data.columns)

    def _values(self, frame: Any, one: _Filter) -> Any:
        literals = ", ".join(_sql(value) for value in one.values)
        return frame.filter(f'"{one.column}" IN ({literals})')

    def _range(self, frame: Any, one: _Filter) -> Any:
        low, high = one.bounds
        return frame.filter(
            f'"{one.column}" >= {_sql(low)} AND "{one.column}" <= {_sql(high)}'
        )


# pylint: disable-next=abstract-method
class _UnpushableSource(_LazySource):
    """Data whose rows are computed elsewhere, and whose language Blitnoï does
    not write: it passes through until something asks it to filter."""

    def apply(self, filters: Sequence[_Filter]) -> Any:
        if not filters:
            return self.data
        return super().apply(filters)

    def _values(self, frame: Any, one: _Filter) -> Any:
        raise self._refuse(one)

    def _range(self, frame: Any, one: _Filter) -> Any:
        raise self._refuse(one)

    @staticmethod
    def _refuse(one: _Filter) -> StreamlitAPIException:
        return StreamlitAPIException(
            f'The filter of "{one.view}" cannot be pushed into this lazy dataframe.',
            error_id="cross-filter-not-pushable",
        )


def _sql(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    text = str(value).replace("'", "''")
    return f"'{text}'"


def _source_for(data: Any) -> _Source:
    """The source of a frame, by what `st.dataframe` makes of it."""
    fmt = data_util.data_format(data)
    if fmt == "PANDAS_DATAFRAME":
        return _PandasSource(data)
    if fmt == "POLARS_DATAFRAME":
        return _PolarsSource(data)
    if fmt == "PYARROW_TABLE":
        return _ArrowSource(data)
    if fmt == "POLARS_LAZYFRAME":
        return _PolarsLazySource(data)
    if fmt == "DUCKDB_RELATION":
        return _DuckDBSource(data)
    if _is_ibis(data):
        return _IbisSource(data)
    if data_util.is_unevaluated(data):
        return _UnpushableSource(data)
    # Everything else st.dataframe draws: filtered as pandas, and drawn as
    # pandas, which is what it was going to be converted to anyway.
    return _PandasSource(data_util.to_pandas(data))


def _is_ibis(data: Any) -> bool:
    return type(data).__module__.split(".")[0] == "ibis" and hasattr(data, "filter")


def _length_of(frame: Any) -> int:
    for attribute in ("height", "num_rows"):
        value = getattr(frame, attribute, None)
        if isinstance(value, int):
            return value
    return len(frame)


# -- The run's cross-filters ------------------------------------------------


def _registry(context: Any) -> dict[str, CrossFilter]:
    """The cross-filters of this run, so that a second call with the same key
    gives the same object (FR-1)."""
    if context is None:
        return {}
    registry = getattr(context, "_cross_filters", None)
    if registry is None:
        registry = {}
        context._cross_filters = registry  # noqa: SLF001 (the run owns it)
    return registry


def _call_site_key() -> str:
    """Where the call is written, which is stable across the reruns of a
    script and of a fragment."""
    import inspect  # noqa: PLC0415 (only for a call that names no key)

    frame = inspect.currentframe()
    while frame is not None and frame.f_globals.get("__name__") == __name__:
        frame = frame.f_back
    if frame is None:  # pragma: no cover (there is always a caller)
        return "cross_filter"
    return f"{frame.f_code.co_filename}:{frame.f_lineno}"
