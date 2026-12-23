# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A grid layout, fixed and rearrangeable: `bn.ext.grid`, a Blitnoï extension
(docs/specs/speci_issue_11101.md).

A grid is an `st.container` whose children, the tiles, are containers too,
placed by column and row. Nothing in Streamlit's frontend changes: the grid
and each tile carry a key, which Streamlit gives them as a CSS class, and a
style-only `st.html` inside them places the tiles with CSS grid (the
specification's Q2, Tier 1). The grid's style, its first child, lays it out;
each tile's style, the tile's first child, gives it its cell. Both are
hidden, and so is anything else written straight into the grid.

With `draggable` or `resizable`, the grid is also a widget: a component of
`blitnoi.components.v2`, the grid's second child, adds handles to the tiles
and reports what the viewer arranged. That arrangement is the widget's
value, which a rerun places the tiles from, and `st.session_state[key]`
shows the grid's whole layout. When the script gives the grid a layout
(`st.session_state[key] = ...`, `grid.reset()`), a new revision of it goes
into the widget's ID: what the browser holds for the old one is left
behind, as a widget whose parameters change starts afresh.

The selectors name only Streamlit's `stXxx` classes, its `st-key-*` classes
and `data-testid` attributes, which the browser tests check against the
pinned bundle.
"""

from __future__ import annotations

import hashlib
import html
import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
import re
from bisect import bisect_left, insort
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeGuard

from blitnoi import _blitnoi, _config, _json
from blitnoi._state import (
    ID_PREFIX,
    STREAMLIT_INTERNAL_KEY_PREFIX,
    current,
    element_id,
    session_state,
)
from blitnoi.errors import StreamlitAPIException

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from blitnoi._delta_generator import DeltaGenerator

__all__ = ["Grid", "grid", "grid_layout"]

COMPONENT = "blitnoi.grid"
# The keys of the grid's container and of its tiles' (`st-key-*` classes).
KEY_PREFIX = "bngrid_"
TILE_SEPARATOR = "__"
# The attributes of the styles, which carry what they place, for the
# component and for AppTest.
GRID_ATTRIBUTE = "data-blitnoi-grid"
TILE_ATTRIBUTE = "data-blitnoi-grid-tile"
_STYLE = re.compile(rf'<style (?:{GRID_ATTRIBUTE}|{TILE_ATTRIBUTE})="([^"]*)">')
MAX_COLUMNS = 24
AUTO = "auto"
LAYOUT_FIELDS = ("i", "x", "y", "w", "h")
_ASSETS = Path(__file__).parent / "_grid"
_WRAPPER = '[data-testid="stLayoutWrapper"]'
# What an arrangeable grid remembers between runs, hidden from
# st.session_state as Streamlit's own entries are: the revision of the
# layout the script last gave, and that layout.
_STATE_PREFIX = f"{STREAMLIT_INTERNAL_KEY_PREFIX}_BLITNOI_GRID_"
_OPTIONS = {
    "columns": "blitnoi.layout.gridColumns",
    "row_height": "blitnoi.layout.gridRowHeight",
    "breakpoint": "blitnoi.layout.gridBreakpoint",
}


def _error(message: str, error_id: str) -> StreamlitAPIException:
    return StreamlitAPIException(message, error_id=error_id)


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


# -- Layouts ----------------------------------------------------------------


def _invalid_entry(index: int, entry: Any) -> StreamlitAPIException:
    return _error(
        'A grid layout is a list of {"i", "x", "y", "w", "h"}; '
        f"item {index} is {entry!r}.",
        "grid-layout-invalid",
    )


def _entry(index: int, entry: Any) -> dict[str, Any]:
    """One tile of a layout, checked: a name, a cell from (0, 0) and a span
    of at least one column and one row. Other keys, such as Solara's
    `moved`, are left out."""
    if not isinstance(entry, Mapping) or any(f not in entry for f in LAYOUT_FIELDS):
        raise _invalid_entry(index, entry)
    name = entry["i"]
    if not isinstance(name, (str, int)) or isinstance(name, bool) or name == "":
        raise _invalid_entry(index, entry)
    x, y, w, h = (entry[f] for f in ("x", "y", "w", "h"))
    if not all(_is_int(n) for n in (x, y, w, h)) or x < 0 or y < 0 or w < 1 or h < 1:
        raise _invalid_entry(index, entry)
    return {"i": str(name), "x": x, "y": y, "w": w, "h": h}


def _out_of_bounds(name: str, x: int, w: int, columns: int) -> StreamlitAPIException:
    return _error(
        f'The grid item "{name}" spans to column {x + w}, past columns={columns}.',
        "grid-layout-out-of-bounds",
    )


def _overlap(first: str, second: str, cell: tuple[int, int]) -> StreamlitAPIException:
    return _error(
        f'The grid items "{first}" and "{second}" overlap at ({cell[0]}, {cell[1]}).',
        "grid-layout-overlap",
    )


def _duplicate(name: str) -> StreamlitAPIException:
    return _error(
        f'The grid already has an item named "{name}".', "grid-item-duplicate"
    )


class _Occupancy:
    """Sorted row intervals per column; memory depends on tiles, not area."""

    def __init__(self, columns: int) -> None:
        self.columns: list[list[tuple[int, int, str]]] = [[] for _ in range(columns)]
        self.tiles: dict[str, dict[str, Any]] = {}

    def add(self, tile: dict[str, Any]) -> None:
        self.tiles[tile["i"]] = tile
        interval = (tile["y"], tile["y"] + tile["h"], tile["i"])
        for x in range(tile["x"], tile["x"] + tile["w"]):
            insort(self.columns[x], interval)

    def remove(self, name: str) -> None:
        tile = self.tiles.pop(name, None)
        if tile is None:
            return
        interval = (tile["y"], tile["y"] + tile["h"], name)
        for x in range(tile["x"], tile["x"] + tile["w"]):
            rows = self.columns[x]
            rows.pop(bisect_left(rows, interval))

    def overlap(self, x: int, y: int, w: int, h: int) -> tuple[int, int, str] | None:
        # Intervals in each column are disjoint. Only the predecessor and
        # successor of y can be the first collision in that column.
        found = None
        for cx in range(x, x + w):
            rows = self.columns[cx]
            index = bisect_left(rows, (y,))
            if index and rows[index - 1][1] > y:
                index -= 1
            if index < len(rows) and rows[index][0] < y + h:
                candidate = (max(y, rows[index][0]), cx, rows[index][2])
                if found is None or candidate < found:
                    found = candidate
        return found


def grid_layout(
    layout: Sequence[Mapping[str, Any]], *, columns: int | None = None
) -> list[dict[str, Any]]:
    """Checks a grid layout, such as one read from storage, and returns it
    as `grid.layout` gives it (Blitnoï extension).

    A layout is a list of `{"i": name, "x": ..., "y": ..., "w": ..., "h": ...}`,
    in columns and rows from 0. It raises the errors `bn.ext.grid` would:
    an invalid tile, a name used twice, two tiles that overlap, and, with
    `columns`, a tile that runs past the last column.
    """
    if columns is not None:
        _check_columns(columns)
    if isinstance(layout, (str, bytes, Mapping)) or not isinstance(
        layout, (list, tuple)
    ):
        raise _error(
            'A grid layout is a list of {"i", "x", "y", "w", "h"}, not '
            f"{type(layout).__name__}.",
            "grid-layout-invalid",
        )
    checked = [_entry(index, entry) for index, entry in enumerate(layout)]
    names: set[str] = set()
    events = []
    for index, tile in enumerate(checked):
        name = tile["i"]
        if name in names:
            raise _duplicate(name)
        names.add(name)
        if columns is not None and tile["x"] + tile["w"] > columns:
            raise _out_of_bounds(name, tile["x"], tile["w"], columns)
        events.append((tile["y"], 1, index))
        events.append((tile["y"] + tile["h"], 0, index))
    # Sweep rows, removing endings before beginnings. Until a collision,
    # active x intervals are disjoint, so only adjacent intervals matter.
    # This also handles layouts without a column limit without expanding w.
    active: list[tuple[int, int]] = []
    for y, entering, index in sorted(events):
        tile = checked[index]
        interval = (tile["x"], index)
        at = bisect_left(active, interval)
        if not entering:
            active.pop(at)
            continue
        for _, other in active[max(0, at - 1) : at + 1]:
            previous = checked[other]
            if (
                previous["x"] < tile["x"] + tile["w"]
                and tile["x"] < previous["x"] + previous["w"]
            ):
                first, second = sorted((other, index))
                raise _overlap(
                    checked[first]["i"],
                    checked[second]["i"],
                    (max(tile["x"], previous["x"]), y),
                )
        active.insert(at, interval)
    return checked


def _quiet_layout(layout: Any, columns: int) -> list[dict[str, Any]] | None:
    """A layout the browser sent, checked; None when it is not one this grid
    can show, which then shows the script's."""
    try:
        return grid_layout(layout, columns=columns)
    except StreamlitAPIException:
        return None


# -- Parameters -------------------------------------------------------------


def _option(name: str) -> int:
    key = _OPTIONS[name]
    value = _config.get_option(key)
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = None
    if number is None or number < (0 if name == "breakpoint" else 1):
        raise ValueError(
            f"Config {key!r} expects a {'non-negative' if name == 'breakpoint' else 'positive'} "
            f"whole number. Current value: {value}"
        )
    return number


def _check_columns(columns: Any) -> int:
    if not _is_int(columns) or not 1 <= columns <= MAX_COLUMNS:
        raise _error(
            f"columns must be between 1 and {MAX_COLUMNS}, not {columns!r}.",
            "grid-columns-invalid",
        )
    return columns


def _check_row_height(row_height: Any, resizable: bool) -> int | str:
    if row_height == AUTO:
        if resizable:
            raise _error(
                'row_height="auto" cannot be resized; give a number of pixels.',
                "grid-row-height-invalid",
            )
        return AUTO
    if not _is_int(row_height) or row_height < 1:
        raise _error(
            f'row_height must be a number of pixels or "auto", not {row_height!r}.',
            "grid-row-height-invalid",
        )
    return row_height


def _check_breakpoint(breakpoint: Any) -> int:
    if not _is_int(breakpoint) or breakpoint < 0:
        raise _error(
            f"breakpoint must be a width in pixels, 0 or more, not {breakpoint!r}.",
            "grid-breakpoint-invalid",
        )
    return breakpoint


def _class_part(text: str) -> str:
    """Text as it can go in a key's CSS class, and stay apart from another
    text that looks the same there."""
    readable = re.sub(r"[^A-Za-z0-9-]", "-", text)[:32]
    digest = hashlib.blake2b(text.encode(), digest_size=4).hexdigest()
    return f"{readable}-{digest}"


def _keyless_id() -> str:
    """The name of a grid without a key: its rank among the grids its
    fragment, or the script, drew in the run, which a fragment's rerun gives
    again."""
    context = current()
    if context is None:
        return "g0"
    if context.grid_counts is None:
        context.grid_counts = {}
    fragment = context.fragment_id or ""
    rank = context.grid_counts.get(fragment, 0)
    context.grid_counts[fragment] = rank + 1
    return f"{_class_part(fragment)}-{rank}" if fragment else f"g{rank}"


# -- Styles -----------------------------------------------------------------


def _media(breakpoint: int, rules: str) -> str:
    """Rules that apply from the breakpoint up; below it, the grid is
    Streamlit's column of blocks, in the order the tiles were declared."""
    return f"@media (min-width:{breakpoint}px){{{rules}}}" if breakpoint else rules


def _grid_css(
    grid_key: str,
    *,
    columns: int,
    row_height: int | str,
    breakpoint: int,
    handles: bool,
) -> str:
    """The grid's own rules. The block Streamlit wraps around each tile is
    `display: contents`, so that the tile itself is the grid's item, which a
    rule on its own key class places: a page of hundreds of tiles then costs
    one rule per tile, matched by class, rather than hundreds matched
    against every wrapper."""
    block = f".stVerticalBlock.st-key-{grid_key}"
    wrapper = f"{block}>{_WRAPPER}"
    tile = f"{wrapper}>.stVerticalBlock"
    rows = AUTO if row_height == AUTO else f"{row_height}px"
    hidden = (
        f"{block}>.stElementContainer,"
        f"{tile}>.stElementContainer:has(style[{TILE_ATTRIBUTE}])"
        "{display:none}"
    )
    overflow = ";overflow:auto" if row_height != AUTO else ""
    placed = (
        f"{block}{{display:grid;grid-template-columns:repeat({columns},minmax(0,1fr));"
        f"grid-auto-rows:{rows};align-items:stretch;justify-items:stretch;"
        "align-content:start;justify-content:normal}"
        f"{wrapper}{{display:contents}}"
        f"{tile}{{min-width:0;min-height:0;width:auto;height:auto;"
        f"max-width:none;align-self:stretch{overflow}}}"
    )
    if not handles:
        return hidden + _media(breakpoint, placed)
    # The handles are items of the grid too, over their tile's cells, where
    # the component puts them.
    handle = f"{wrapper}>.bn-grid-handle"
    return (
        hidden
        + f"{handle}{{display:none}}"
        + _media(
            breakpoint,
            placed + f"{handle}{{display:flex;z-index:2;width:1.5rem;height:1.5rem;"
            "margin:.25rem;padding:0;align-items:center;justify-content:center;"
            "border:1px solid var(--bn-grid-border,rgba(49,51,63,.2));"
            "border-radius:.375rem;background:var(--bn-grid-background,#fff);"
            "color:var(--bn-grid-text,#31333f);opacity:0;touch-action:none;"
            "transition:opacity .15s}"
            f"{handle} svg{{width:.875rem;height:.875rem;pointer-events:none}}"
            f"{wrapper}:hover>.bn-grid-handle,{handle}:focus-visible,"
            f"{wrapper}:has(>.bn-grid-active)>.bn-grid-handle{{opacity:1}}"
            f"{handle}:focus-visible{{outline:2px solid var(--bn-grid-accent,#ff4b4b);"
            "outline-offset:1px}"
            # Moving from the top middle, clear of the elements' toolbars.
            f"{wrapper}>.bn-grid-move{{align-self:start;justify-self:center;"
            "width:2rem;height:1rem;cursor:grab}"
            f"{wrapper}>.bn-grid-resize{{align-self:end;justify-self:end;"
            "cursor:nwse-resize}"
            f"{tile}.bn-grid-active{{z-index:1;outline:2px dashed "
            "var(--bn-grid-accent,#ff4b4b);outline-offset:2px;border-radius:.5rem}"
            f"{wrapper}:has(>.bn-grid-active)>.bn-grid-move{{cursor:grabbing}}",
        )
    )


def _area(tile: dict[str, Any]) -> str:
    return f"{tile['y'] + 1}/{tile['x'] + 1}/span {tile['h']}/span {tile['w']}"


def _tile_css(tile_key: str, tile: dict[str, Any], breakpoint: int) -> str:
    return _media(
        breakpoint, f".stVerticalBlock.st-key-{tile_key}{{grid-area:{_area(tile)}}}"
    )


def _style(attribute: str, carried: dict[str, Any], css: str) -> str:
    value = html.escape(_json.dumps(carried), quote=True)
    return f'<style {attribute}="{value}">{css}</style>'


def of_style(body: str) -> tuple[str, dict[str, Any]] | None:
    """What a grid's or a tile's style carries, and which of the two it is
    ("grid" or "tile"); None for any other HTML."""
    match = _STYLE.match(body)
    if match is None:
        return None
    kind = "grid" if body.startswith(f"<style {GRID_ATTRIBUTE}=") else "tile"
    return kind, _json.loads(html.unescape(match[1]))


def _html(body: str) -> _blitnoi.Delta:
    return _blitnoi.html(body, unsafe_allow_javascript=False, width=None)


# -- The component ------------------------------------------------------------


def _component() -> Any:
    """The component's definition, registered the first time an arrangeable
    grid is drawn, and again if the registry was cleared since."""
    import blitnoi as bn  # noqa: PLC0415 (import cycle)
    from blitnoi.components.v2.component_manager import (  # noqa: PLC0415
        get_bidi_component_manager,
    )

    manager = get_bidi_component_manager()
    definition = manager.get(COMPONENT)
    if definition is None:
        bn.components.v2.component(
            COMPONENT, js=(_ASSETS / "grid.js").read_text(encoding="utf-8")
        )
        definition = manager.get(COMPONENT)
    return definition


def _record(key: str) -> dict[str, Any]:
    """What the script last gave an arrangeable grid: the revision, and the
    layout, None for the script's coordinates."""
    try:
        record: dict[str, Any] = session_state()[f"{_STATE_PREFIX}{key}"]
    except KeyError:
        return {"rev": 0, "layout": None}
    return record


def _set_record(key: str, layout: list[dict[str, Any]] | None) -> int:
    """Gives the grid a layout from the script, under a new revision, which
    the arrangement the browser still holds does not have."""
    revision: int = _record(key)["rev"] + 1
    session_state()[f"{_STATE_PREFIX}{key}"] = {"rev": revision, "layout": layout}
    return revision


def _widget_id(key: str, revision: int, *, register: bool) -> str:
    """The ID of an arrangeable grid's widget, at a revision of the script's
    layout; registered, as `element_id` does, or only computed, for the
    revision a reset brings during the run."""
    if register:
        return element_id(
            "blitnoi_grid",
            user_key=key,
            key_as_main_identity=frozenset({"revision"}),
            revision=revision,
        )
    context = current()
    identity: list[tuple[str, str | bytes]] = [("revision", str(revision))]
    if context is not None:
        identity.append(("active_script_hash", context.script_hash))
    digest = _blitnoi.element_id_hash("blitnoi_grid", key, identity)
    return f"{ID_PREFIX}-{digest}-{key}"


def _arrangement_of(ui_value: Any) -> Any:
    """The layout a browser's state holds."""
    state = ui_value
    if isinstance(state, str):
        try:
            state = _json.loads(state)
        except (_json.JSONDecodeError, TypeError):
            return None
    if not isinstance(state, Mapping):
        return None
    arrangement = state.get("arrangement")
    if not isinstance(arrangement, Mapping):
        return None
    return arrangement.get("layout")


# -- The grid ---------------------------------------------------------------


class Grid:
    """A grid whose tiles are placed by column and row (Blitnoï extension),
    as `bn.ext.grid` returns it. `item` opens a tile, `layout` says where
    every tile is, and `reset` puts them back where the script placed them.
    """

    def __init__(
        self,
        block: DeltaGenerator,
        grid_key: str,
        *,
        key: str | None,
        columns: int,
        row_height: int | str,
        breakpoint: int,
        base: list[dict[str, Any]] | None,
        arrangement: list[dict[str, Any]] | None,
        revision: int,
        component: Callable[[int], _blitnoi.Delta] | None,
        component_dg: DeltaGenerator | None,
    ) -> None:
        self._block = block
        self._grid_key = grid_key
        self._key = key
        self._columns = columns
        self._row_height = row_height
        self._breakpoint = breakpoint
        self._code_layout = base
        self._arrangement = arrangement
        self._revision = revision
        self._component = component
        self._component_dg = component_dg
        context = current()
        self._context = context
        self._fragment_id = context.fragment_id if context is not None else None
        # What `item` was given, and where each tile went, in order.
        self._requests: list[dict[str, Any]] = []
        self._names: set[str] = set()
        self._tiles: list[dict[str, Any]] = []
        self._styles: list[DeltaGenerator] = []
        self._was_reset = False
        self._place_all(record_only=True)

    # -- Placement --

    def _in_effect(self) -> tuple[dict[str, dict[str, Any]], bool]:
        """The layout the tiles start from, by name, and whether it is the
        viewer's arrangement."""
        if self._arrangement is not None:
            return {t["i"]: t for t in self._arrangement}, True
        if self._code_layout is not None:
            return {t["i"]: t for t in self._code_layout}, False
        return {}, False

    def _place_all(self, *, record_only: bool = False) -> None:
        """Places every tile requested so far, from the start."""
        base, arranged = self._in_effect()
        self._base, self._arranged = base, arranged
        self._taken = _Occupancy(self._columns)
        # A layout's tiles keep their intervals until they are drawn.
        self._reserved = _Occupancy(self._columns)
        for tile in base.values():
            self._reserved.add(tile)
        self._cursor = (0, 0)
        self._tiles = []
        if not record_only:
            for request in self._requests:
                self._tiles.append(self._place(request))

    def _fits(self, x: int, y: int, w: int, h: int, *, reserved: bool = True) -> bool:
        if x + w > self._columns:
            return False
        return self._taken.overlap(x, y, w, h) is None and (
            not reserved or self._reserved.overlap(x, y, w, h) is None
        )

    def _free_place(self, request: dict[str, Any]) -> tuple[int, int]:
        """First free position, jumping past blocking intervals, not rows."""
        w, h = request["w"], request["h"]
        x0, y0 = self._cursor
        if request["y"] is not None:
            y0, x0 = request["y"], 0
        y = y0
        while True:
            xs = (
                [request["x"]]
                if request["x"] is not None
                else range(x0 if y == y0 else 0, self._columns - w + 1)
            )
            next_rows = []
            for x in xs:
                blockers = []
                for occupied in (self._taken, self._reserved):
                    collision = occupied.overlap(x, y, w, h)
                    if collision is not None:
                        tile = occupied.tiles[collision[2]]
                        blockers.append(tile["y"] + tile["h"])
                if not blockers:
                    return x, y
                next_rows.append(max(blockers))
            # The first row may exclude columns before the cursor; those
            # must be tried on the very next row before jumping further.
            if not next_rows or (y == y0 and x0 and request["x"] is None):
                y += 1
            else:
                y = min(next_rows)

    def _release(self, name: str) -> None:
        self._reserved.remove(name)

    def _place(self, request: dict[str, Any]) -> dict[str, Any]:
        name, w, h = request["i"], request["w"], request["h"]
        static = request["static"]
        if w > self._columns or (
            request["x"] is not None and request["x"] + w > self._columns
        ):
            raise _out_of_bounds(name, request["x"] or 0, w, self._columns)
        from_base = self._base.get(name)
        if from_base is not None and static and self._arranged:
            # A pinned tile keeps the place the script gives it.
            from_base = None
        self._release(name)
        position: tuple[int, int] | None = None
        if from_base is not None:
            w, h = from_base["w"], from_base["h"]
            if self._fits(from_base["x"], from_base["y"], w, h, reserved=False):
                position = from_base["x"], from_base["y"]
        elif request["x"] is not None and request["y"] is not None:
            x, y = request["x"], request["y"]
            collision = self._taken.overlap(x, y, w, h)
            if collision is not None and not self._base:
                cy, cx, owner = collision
                raise _overlap(owner, name, (cx, cy))
            if static and self._arranged:
                # The arranged tiles give way to it.
                while (collision := self._reserved.overlap(x, y, w, h)) is not None:
                    self._release(collision[2])
            if self._fits(x, y, w, h):
                position = x, y
        if position is None:
            # A tile that cannot have its place goes after the previous one.
            anywhere = from_base is not None or (
                request["x"] is not None and request["y"] is not None
            )
            position = self._free_place(
                {**request, "w": w, "h": h}
                | ({"x": None, "y": None} if anywhere else {})
            )
        x, y = position
        tile = {"i": name, "x": x, "y": y, "w": w, "h": h, "static": static}
        self._taken.add(tile)
        self._cursor = (x + w, y)
        return tile

    # -- Drawing --

    def _tile_key(self, index: int) -> str:
        return f"{self._grid_key}{TILE_SEPARATOR}{index}"

    def _tile_style(self, index: int) -> _blitnoi.Delta:
        tile = self._tiles[index]
        return _html(
            _style(
                TILE_ATTRIBUTE,
                tile,
                _tile_css(self._tile_key(index), tile, self._breakpoint),
            )
        )

    def _drawing(self) -> bool:
        """Whether this is the run that drew the grid, outside a callback."""
        context = current()
        return (
            context is not None
            and context is self._context
            and not context.in_callback
            and context.fragment_id == self._fragment_id
        )

    def item(
        self,
        name: str,
        *,
        x: int | None = None,
        y: int | None = None,
        w: int = 1,
        h: int = 1,
        static: bool = False,
        border: bool = False,
    ) -> DeltaGenerator:
        """Opens a tile named `name` at column `x` and row `y`, from 0, over
        `w` columns and `h` rows, and returns its container, to use with
        `with` (Blitnoï extension).

        Without `x` or `y`, the tile goes to the first free place after the
        previous one. A `static` tile is one the viewer cannot move or
        resize. `border` is as on `st.container`.
        """
        if isinstance(name, bool) or not isinstance(name, (str, int)) or name == "":
            raise _error(
                f"A grid item's name is a non-empty string, not {name!r}.",
                "grid-layout-invalid",
            )
        name = str(name)
        if current() is not None and not self._drawing():
            raise _error(
                f'The grid item "{name}" is drawn by a run that did not draw its '
                "grid: draw a grid and its items in the same run and fragment.",
                "grid-item-other-run",
            )
        for field, value, least in (("x", x, 0), ("y", y, 0), ("w", w, 1), ("h", h, 1)):
            if value is None and field in "xy":
                continue
            if not _is_int(value) or value < least:
                raise _error(
                    f'The grid item "{name}" needs whole numbers, x and y from 0 '
                    f"and w and h from 1; got {field}={value!r}.",
                    "grid-layout-invalid",
                )
        if name in self._names:
            raise _duplicate(name)
        request = {"i": name, "x": x, "y": y, "w": w, "h": h, "static": bool(static)}
        tile = self._place(request)
        self._names.add(name)
        self._requests.append(request)
        self._tiles.append(tile)
        index = len(self._tiles) - 1
        container = self._block.container(key=self._tile_key(index), border=border)
        self._styles.append(container._enqueue(self._tile_style(index)))
        return container

    @property
    def layout(self) -> list[dict[str, Any]]:
        """Where each tile is, in the order they were drawn: a list of
        `{"i": name, "x": column, "y": row, "w": columns, "h": rows}`, which
        `bn.ext.grid(layout=...)` takes back."""
        return [{f: tile[f] for f in LAYOUT_FIELDS} for tile in self._tiles]

    def _presented(self, value: Any) -> list[dict[str, Any]]:
        """The layout `st.session_state[key]` shows for the widget's value:
        this run's, or, for an arrangement that came since, where it puts
        the tiles this run drew."""
        if value is None or self._was_reset or value == self._arrangement:
            return self.layout
        arranged = {t["i"]: t for t in value if isinstance(t, Mapping)}
        return [
            {f: arranged[t["i"]][f] for f in LAYOUT_FIELDS}
            if t["i"] in arranged and not t["static"]
            else {f: t[f] for f in LAYOUT_FIELDS}
            for t in self._tiles
        ]

    def reset(self) -> None:
        """Puts the tiles back where the script placed them, forgetting what
        the viewer arranged and the layout the script gave (Blitnoï
        extension). Called while the grid is drawn, the tiles move in this
        run; called from a callback, in the run that follows."""
        if self._key is None:
            self._code_layout = None
        else:
            self._revision = _set_record(self._key, None)
        if not self._drawing():
            return
        self._arrangement = None
        self._code_layout = None
        self._was_reset = True
        self._place_all()
        for index, style in enumerate(self._styles):
            style._enqueue(self._tile_style(index))
        if self._component is not None and self._component_dg is not None:
            self._component_dg._enqueue(self._component(self._revision))


def grid(
    *,
    columns: int | None = None,
    row_height: int | str | None = None,
    gap: str | int | None = "small",
    draggable: bool = False,
    resizable: bool = False,
    layout: Sequence[Mapping[str, Any]] | None = None,
    key: str | int | None = None,
    breakpoint: int | None = None,  # noqa: A002
    border: bool | None = None,
    height: int | str = "content",
    on_change: Callable[..., Any] | None = None,
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
) -> Grid:
    """A container whose children are placed on a grid (Blitnoï extension).

    `grid.item(name, x=..., y=..., w=..., h=...)` opens a tile over `w` of the
    `columns` and `h` rows of `row_height` pixels, or of the height of their
    content with `"auto"`. `layout`, a list of `{"i", "x", "y", "w", "h"}`,
    places the tiles it names over what `item` says.

    With `draggable` or `resizable`, the viewer moves or resizes the tiles:
    the grid is a widget, whose `key` is required, and `st.session_state[key]`
    and `grid.layout` hold the layout the viewer left. Each move reruns the
    app and calls `on_change`. Below `breakpoint` pixels of width, the tiles
    stack in one column. `gap`, `border` and `height` are as on
    `st.container`.
    """
    from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)
    from blitnoi._widgets import _register  # noqa: PLC0415 (import cycle)

    columns = _check_columns(_option("columns") if columns is None else columns)
    arrangeable = bool(draggable) or bool(resizable)
    row_height = _check_row_height(
        _option("row_height") if row_height is None else row_height, bool(resizable)
    )
    breakpoint = _check_breakpoint(  # noqa: A001 (the parameter, named by the API)
        _option("breakpoint") if breakpoint is None else breakpoint
    )
    key = None if key is None else str(key)
    if arrangeable and key is None:
        flag = "draggable" if draggable else "resizable"
        raise _error(
            f"bn.ext.grid({flag}=True) needs a key, so the arrangement can be read back.",
            "grid-key-required",
        )
    base = None if layout is None else grid_layout(layout, columns=columns)
    grid_key = KEY_PREFIX + (_class_part(key) if key is not None else _keyless_id())
    block = main_dg.container(key=grid_key, border=border, height=height, gap=gap)
    carried = {
        "key": key,
        "columns": columns,
        "rowHeight": row_height,
        "breakpoint": breakpoint,
        "draggable": bool(draggable),
        "resizable": bool(resizable),
    }
    block._enqueue(
        _html(
            _style(
                GRID_ATTRIBUTE,
                carried,
                _grid_css(
                    grid_key,
                    columns=columns,
                    row_height=row_height,
                    breakpoint=breakpoint,
                    handles=arrangeable,
                ),
            )
        )
    )
    if not arrangeable:
        return Grid(
            block,
            grid_key,
            key=key,
            columns=columns,
            row_height=row_height,
            breakpoint=breakpoint,
            base=base,
            arrangement=None,
            revision=0,
            component=None,
            component_dg=None,
        )

    assert key is not None  # noqa: S101 (given a key above)
    definition = _component()
    record = _record(key)
    widget_id = _widget_id(key, record["rev"], register=True)
    holder: dict[str, Grid] = {}

    def deserialize(ui_value: Any) -> list[dict[str, Any]] | None:
        """The viewer's arrangement; before any, the layout the script gave
        with this revision, None for the script's coordinates."""
        if ui_value is None:
            layout: list[dict[str, Any]] | None = record["layout"]
            return layout
        return _quiet_layout(_arrangement_of(ui_value), columns)

    def present(value: Any, _session_state: Any) -> Any:
        shown = holder.get("grid")
        return value if shown is None else shown._presented(value)

    value, set_by_script = _register(
        widget_id,
        key,
        deserialize,
        "json_value",
        on_change,
        args,
        kwargs,
        False,
        json.dumps,
        presenter=present,
    )
    revision = record["rev"]
    if set_by_script:
        value = None if value is None else grid_layout(value, columns=columns)
        # The browser still holds the arrangement it had: the component
        # takes the next revision's ID at once, which the next run registers.
        revision = _set_record(key, value)
    elif value is not None:
        value = _quiet_layout(value, columns)

    def component(revision: int) -> _blitnoi.Delta:
        data = json.dumps({**carried, "grid": grid_key, "rev": revision})
        return _blitnoi.bidi_component(
            id=_widget_id(key, revision, register=False),
            component_name=COMPONENT,
            js_content=definition.js_content or "",
            js_source_path=definition.js_url or "",
            html_content="",
            css_content="",
            css_source_path="",
            form_id=block._current_form_id(),
            isolate_styles=True,
            data=data,
            width="stretch",
            height="content",
        )

    component_dg = block._enqueue(component(revision))
    shown = Grid(
        block,
        grid_key,
        key=key,
        columns=columns,
        row_height=row_height,
        breakpoint=breakpoint,
        base=base,
        arrangement=value,
        revision=revision,
        component=component,
        component_dg=component_dg,
    )
    holder["grid"] = shown
    return shown
