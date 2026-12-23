# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A 3D viewer of pythonocc shapes, with picking, a Blitnoï extension
(docs/specs/occ_viewer.md): `bn.ext.occ_viewer`, `bn.ext.OccShape` and the
state it returns.

The widget is a component of `blitnoi.components.v2`, whose module, three.js
bundled in, ships with Blitnoï: nothing is loaded from the network, and
nothing is registered for a script that never calls it. Each shape's mesh,
which keeps its faces, edges and vertices apart (`_occ_viewer/mesh.py`),
goes through the media store; the component's `data` carries the meshes'
URLs, the selection and the options.

An item's id is its shape's index and its index in `TopExp::MapShapes`
order, which `TopologyExplorer` follows: the same on every run for the same
shape, and `OccItem.resolve()` turns it back into the sub-shape. The
selection is the widget's state, as the image annotator's annotations are;
each change of it also sends a select event, a trigger that lasts one run.

pythonocc-core is imported on the first call only (C-3).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import KW_ONLY, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from blitnoi import _blitnoi, _config, _json
from blitnoi._state import (
    STREAMLIT_INTERNAL_KEY_PREFIX,
    current,
    element_id,
    session_state,
    user_key,
)
from blitnoi._vega_charts import ReadOnlyAttributeDictionary
from blitnoi.errors import StreamlitAPIException

if TYPE_CHECKING:
    from collections.abc import Callable

    from blitnoi._delta_generator import DeltaGenerator

__all__ = ["OccItem", "OccShape", "OccViewerState", "occ_viewer"]

_LOGGER = logging.getLogger(__name__)

COMPONENT = "blitnoi.occ_viewer"
_ASSETS = Path(__file__).parent / "_occ_viewer"
Kind = Literal["face", "edge", "vertex"]
KINDS: tuple[Kind, ...] = ("face", "edge", "vertex")
# An item's id: its shape's index, its kind and its index.
_Id = tuple[int, Kind, int]
ACTIONS = ("replace", "add", "remove", "clear")
# What a widget remembers between runs, hidden from st.session_state as
# Streamlit's own entries are: the revision of the selection the script last
# set, that selection, and the model it was set for.
_STATE_PREFIX = f"{STREAMLIT_INTERNAL_KEY_PREFIX}_BLITNOI_OCC_VIEWER_"
# The names of the component's state and of its trigger.
_STATE = "value"
_EVENT = "select"
_INSTALL = "conda install -c conda-forge pythonocc-core"
# The faces without triangles a warning names, at most.
_NAMED_FACES = 10


def _error(message: str, error_id: str) -> StreamlitAPIException:
    return StreamlitAPIException(message, error_id=error_id)


# -- The shapes ---------------------------------------------------------------


@dataclass(frozen=True)
class OccShape:
    """A shape of `bn.ext.occ_viewer` and how it shows (Blitnoï extension).

    - `shape`: a `TopoDS_Shape`;
    - `name`: shown when the pointer is over one of its items, and in the
      items' `name`;
    - `color`: a `Quantity_Color`, a CSS color, or an RGB tuple of floats in
      [0, 1]; without one, the theme's neutral surface color;
    - `transparency`: from 0, opaque, to 1;
    - `edge_color`: the color of its edges and vertices, the theme's text
      color without one;
    - `selectable`: False shows the shape without letting it be picked.
    """

    shape: Any
    _: KW_ONLY
    name: str | None = None
    color: Any = None
    transparency: float = 0.0
    edge_color: Any = None
    selectable: bool = True


def _occ() -> Any:
    """pythonocc's TopoDS module, or the error of FR-20."""
    try:
        from OCC.Core import TopoDS  # noqa: PLC0415
    except ImportError:
        raise _error(
            "`occ_viewer` needs pythonocc-core, which is not installed. Install "
            f"it in this environment with `{_INSTALL}`.",
            "occ-viewer-no-pythonocc",
        ) from None
    return TopoDS


def _css_color(color: Any, what: str) -> str | None:
    """A color as CSS: a `Quantity_Color` in sRGB, a CSS string as given, an
    RGB tuple of floats in [0, 1]."""
    if color is None:
        return None
    if isinstance(color, str):
        if not color.strip():
            raise _error(f"{what} is an empty string.", "occ-viewer-color")
        return color.strip()
    if hasattr(color, "Values") and hasattr(color, "Red"):
        from OCC.Core.Quantity import Quantity_TOC_sRGB  # noqa: PLC0415

        rgb = list(color.Values(Quantity_TOC_sRGB))
    else:
        try:
            rgb = [float(value) for value in color]
        except (TypeError, ValueError):
            rgb = []
    if len(rgb) != 3 or not all(  # noqa: PLR2004
        math.isfinite(value) and -1e-9 <= value <= 1 + 1e-9 for value in rgb
    ):
        raise _error(
            f"{what} must be a Quantity_Color, a CSS color or an RGB tuple of floats "
            f"in [0, 1], not {color!r}.",
            "occ-viewer-color",
        )
    return "#" + "".join(f"{round(min(max(value, 0), 1) * 255):02x}" for value in rgb)


def _checked_shapes(shapes: Any) -> list[OccShape]:
    """The shapes of FR-2, each an `OccShape`, in their order."""
    topods = _occ()
    if isinstance(shapes, topods.TopoDS_Shape):
        entries = [OccShape(shapes)]
    elif isinstance(shapes, OccShape):
        entries = [shapes]
    elif isinstance(shapes, Mapping):
        # `read_step_file_with_names_colors`: shape -> [name, Quantity_Color].
        entries = []
        for shape, description in shapes.items():
            name, color = None, None
            if isinstance(description, Sequence) and not isinstance(description, str):
                name = description[0] if len(description) > 0 else None
                color = description[1] if len(description) > 1 else None
            entries.append(
                OccShape(shape, name=None if name is None else str(name), color=color)
            )
    elif isinstance(shapes, Sequence) and not isinstance(shapes, (str, bytes)):
        entries = [
            item if isinstance(item, OccShape) else OccShape(item) for item in shapes
        ]
    else:
        raise _error(
            "`shapes` must be a TopoDS_Shape, a list of TopoDS_Shape and OccShape, or "
            f"the dict of read_step_file_with_names_colors, not {type(shapes).__name__}.",
            "occ-viewer-not-a-shape",
        )
    if not entries:
        raise _error("`shapes` holds no shape.", "occ-viewer-not-a-shape")
    for index, entry in enumerate(entries):
        if not isinstance(entry.shape, topods.TopoDS_Shape):
            raise _error(
                f"Shape {index} is a {type(entry.shape).__name__}, not a TopoDS_Shape.",
                "occ-viewer-not-a-shape",
            )
        if entry.shape.IsNull():
            raise _error(f"Shape {index} is a null shape.", "occ-viewer-null-shape")
        transparency = entry.transparency
        if (
            isinstance(transparency, bool)
            or not isinstance(transparency, (int, float))
            or not 0 <= transparency <= 1
        ):
            raise _error(
                f"The transparency of shape {index} must be a number from 0 to 1, not "
                f"{transparency!r}.",
                "occ-viewer-transparency",
            )
    return entries


# -- The meshes ---------------------------------------------------------------


@dataclass(frozen=True)
class _Mesh:
    """A shape's mesh in the format of Appendix C, and what the widget reads
    of it."""

    data: bytes
    digest: str
    faces: int
    edges: int
    vertices: int
    triangles: int
    # The faces that have no triangles, which keep their index (FR-20).
    empty_faces: tuple[int, ...]


class _MeshCache:
    """The meshes by shape (`TShape`, location and orientation, which
    `TopoDS_Shape.__eq__` compares) and mesh quality, least recently used
    first, within `blitnoi.occviewer.meshCacheBytes` (FR-18)."""

    def __init__(self) -> None:
        self._meshes: OrderedDict[tuple[Any, float], _Mesh] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self._logged = False

    def get(self, shape: Any, quality: float) -> _Mesh:
        key = (shape, quality)
        with self._lock:
            mesh = self._meshes.get(key)
            if mesh is not None:
                self._meshes.move_to_end(key)
                return mesh
        mesh = self._compute(shape, quality)
        budget = int(_config.get_option("blitnoi.occviewer.meshCacheBytes"))
        with self._lock:
            if key not in self._meshes:
                self._meshes[key] = mesh
                self._bytes += len(mesh.data)
            while self._bytes > budget and len(self._meshes) > 1:
                _, evicted = self._meshes.popitem(last=False)
                self._bytes -= len(evicted.data)
        return mesh

    def _compute(self, shape: Any, quality: float) -> _Mesh:
        from blitnoi.ext._occ_viewer import mesh as meshing  # noqa: PLC0415

        if not self._logged and not meshing.has_export():
            # FR-21: this pythonocc-core has no TopologyTesselator.
            self._logged = True
            _LOGGER.info(
                "This pythonocc-core has no TopologyTesselator: the 3D viewer "
                "meshes shapes in Python, more slowly."
            )
        mesh = meshing.mesh(shape, quality)
        data = mesh.to_bytes()
        counts: list[int] = [int(count) for count in mesh.face_ranges[:, 1]]
        return _Mesh(
            data=data,
            digest=hashlib.sha256(data).hexdigest(),
            faces=len(mesh.face_ranges),
            edges=len(mesh.edge_ranges),
            vertices=len(mesh.vertices),
            triangles=len(mesh.indices),
            empty_faces=tuple(i for i, count in enumerate(counts) if count == 0),
        )

    def clear(self) -> None:
        with self._lock:
            self._meshes.clear()
            self._bytes = 0


_MESHES = _MeshCache()


# -- The value ----------------------------------------------------------------


class _Model:
    """The shapes of one run, which the items resolve against."""

    def __init__(
        self,
        shapes: list[Any],
        names: list[str | None],
        counts: list[dict[str, int]],
        fingerprint: str,
    ) -> None:
        self.shapes = shapes
        self.names = names
        self.counts = counts
        self.fingerprint = fingerprint
        self._maps: dict[tuple[int, str], Any] = {}

    def __getstate__(self) -> dict[str, Any]:
        # OCCT's maps do not pickle; they are made again when needed.
        return {**self.__dict__, "_maps": {}}

    def knows(self, shape: int, kind: str, index: int) -> bool:
        return 0 <= shape < len(self.shapes) and 0 <= index < self.counts[shape][kind]

    def item(self, shape: int, kind: Kind, index: int, point: Any = None) -> OccItem:
        return OccItem(
            shape, kind, index, name=self.names[shape], point=point, _model=self
        )

    def resolve(self, shape: int, kind: str, index: int) -> Any:
        from OCC.Core.TopAbs import (  # noqa: PLC0415
            TopAbs_EDGE,
            TopAbs_FACE,
            TopAbs_VERTEX,
        )
        from OCC.Core.TopExp import topexp  # noqa: PLC0415
        from OCC.Core.TopoDS import topods  # noqa: PLC0415
        from OCC.Core.TopTools import TopTools_IndexedMapOfShape  # noqa: PLC0415

        found = self._maps.get((shape, kind))
        if found is None:
            found = TopTools_IndexedMapOfShape()
            types = {"face": TopAbs_FACE, "edge": TopAbs_EDGE, "vertex": TopAbs_VERTEX}
            topexp.MapShapes(self.shapes[shape], types[kind], found)
            self._maps[shape, kind] = found
        sub_shape = found.FindKey(index + 1)
        cast = {"face": topods.Face, "edge": topods.Edge, "vertex": topods.Vertex}
        return cast[kind](sub_shape)


@dataclass(frozen=True)
class OccItem:
    """A face, an edge or a vertex of `bn.ext.occ_viewer` (Blitnoï extension).

    - `shape`: the index of its shape in `shapes`;
    - `kind`: "face", "edge" or "vertex";
    - `index`: its index in `TopologyExplorer(shape)` order;
    - `name`: its shape's name;
    - `point`: for the item of a select event, the 3D point clicked.

    Two items are equal when their ids are, whatever their name and point.
    """

    shape: int
    kind: Kind
    index: int
    _: KW_ONLY
    name: str | None = field(default=None, compare=False)
    point: tuple[float, float, float] | None = field(default=None, compare=False)
    _model: _Model | None = field(default=None, compare=False, repr=False)

    def resolve(self) -> Any:
        """The `TopoDS_Face`, `TopoDS_Edge` or `TopoDS_Vertex` of the item,
        from the shapes of the run that returned it."""
        if self._model is None:
            raise _error(
                "This OccItem was not returned by occ_viewer, and has no shapes to "
                "resolve against.",
                "occ-viewer-unbound-item",
            )
        return self._model.resolve(self.shape, self.kind, self.index)

    def to_dict(self) -> dict[str, Any]:
        """The id, as JSON holds it."""
        return {"shape": self.shape, "kind": self.kind, "index": self.index}


class OccViewerState(ReadOnlyAttributeDictionary):
    """What `bn.ext.occ_viewer` returns (Blitnoï extension): a read-only dict,
    also read by attribute.

    - `items`: the selection, a list of `OccItem`, in the order of selection;
    - `event`: the select event of this run, or None: `item` (an `OccItem`
      with its `point`, or None for a click on the background), `action`
      ("replace", "add", "remove" or "clear"), `point` and, for a face,
      `normal`, in the model's coordinates;
    - `fingerprint`: the model's, a hash of its meshes and of their order.
    """

    def __init__(
        self,
        items: list[OccItem],
        event: dict[str, Any] | None,
        fingerprint: str,
    ) -> None:
        super().__init__(items=items, event=event, fingerprint=fingerprint)

    @property
    # pylint: disable-next=invalid-overridden-method
    def items(self) -> list[OccItem]:  # type: ignore[override]  # ty: ignore[incompatible-property-override]
        """The selection. It hides `dict.items`, as FR-14 names the key."""
        items: list[OccItem] = dict.__getitem__(self, "items")
        return items

    def faces(self) -> list[OccItem]:
        """The selected faces."""
        return [item for item in self["items"] if item.kind == "face"]

    def edges(self) -> list[OccItem]:
        """The selected edges."""
        return [item for item in self["items"] if item.kind == "edge"]

    def vertices(self) -> list[OccItem]:
        """The selected vertices."""
        return [item for item in self["items"] if item.kind == "vertex"]

    def __reduce__(self) -> tuple[Any, ...]:
        return (
            type(self),
            (self["items"], dict.__getitem__(self, "event"), self["fingerprint"]),
        )

    def __deepcopy__(self, memo: dict[int, Any]) -> OccViewerState:
        # The items are frozen, and their shapes are the run's: shared.
        event = dict.__getitem__(self, "event")
        return type(self)(
            list(self["items"]),
            None if event is None else dict(event),
            self["fingerprint"],
        )

    def __repr__(self) -> str:
        return f"OccViewerState({dict.__repr__(self)})"


def _integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _id_of(value: Any) -> _Id | None:
    """An id from an `OccItem`, a dict or a [shape, kind, index] triple."""
    if isinstance(value, OccItem):
        return value.shape, value.kind, value.index
    if isinstance(value, Mapping):
        shape, kind, index = value.get("shape"), value.get("kind"), value.get("index")
    elif isinstance(value, (list, tuple)) and len(value) == 3:  # noqa: PLR2004
        shape, kind, index = value
    else:
        return None
    shape, index = _integer(shape), _integer(index)
    if shape is None or index is None or kind not in KINDS:
        return None
    return shape, cast("Kind", kind), index


def _checked_value(value: Any) -> list[_Id]:
    """The ids of `value`, or of an assignment to `st.session_state[key]`,
    in their order and once each."""
    if value is None:
        return []
    if isinstance(value, OccViewerState):
        value = value["items"]
    if isinstance(value, (str, bytes, Mapping, OccItem)) or not isinstance(
        value, Sequence
    ):
        raise _error(
            "`value` must be a list of ids, each an OccItem or a dict with `shape`, "
            f"`kind` and `index`, not {type(value).__name__}.",
            "occ-viewer-invalid-value",
        )
    ids: list[_Id] = []
    for position, item in enumerate(value):
        found = _id_of(item)
        if found is None:
            raise _error(
                f"Item {position} of `value` is not an id: {item!r}. An id is an "
                'OccItem or a dict like {"shape": 0, "kind": "face", "index": 12}.',
                "occ-viewer-invalid-value",
            )
        if found not in ids:
            ids.append(found)
    return ids


def _number_triple(value: Any) -> tuple[float, float, float] | None:
    if not isinstance(value, list) or len(value) != 3:  # noqa: PLR2004
        return None
    numbers = []
    for number in value:
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            return None
        if not math.isfinite(number):
            return None
        numbers.append(float(number))
    return numbers[0], numbers[1], numbers[2]


def _event_of(payloads: Any, model: _Model) -> dict[str, Any] | None:
    """The last select event a browser sent for this model, or None."""
    if isinstance(payloads, dict):
        payloads = [payloads]
    if not isinstance(payloads, list):
        return None
    for payload in reversed(payloads):
        if not isinstance(payload, dict) or payload.get("event") != _EVENT:
            continue
        event = payload.get("value")
        if not isinstance(event, dict) or event.get("fingerprint") != model.fingerprint:
            continue
        action = event.get("action")
        if action not in ACTIONS:
            continue
        point = _number_triple(event.get("point"))
        item = None
        if event.get("item") is not None:
            found = _id_of(event.get("item"))
            if found is None or not model.knows(*found):
                continue
            item = model.item(*found, point=point)
        normal = (
            _number_triple(event.get("normal"))
            if item and item.kind == "face"
            else None
        )
        return {"item": item, "action": action, "point": point, "normal": normal}
    return None


# -- The component ------------------------------------------------------------


def _component() -> Any:
    """The component's definition, registered the first time the widget is
    drawn, and again if the registry was cleared since."""
    import blitnoi as bn  # noqa: PLC0415 (import cycle)
    from blitnoi.components.v2.component_manager import (  # noqa: PLC0415
        get_bidi_component_manager,
    )

    manager = get_bidi_component_manager()
    definition = manager.get(COMPONENT)
    if definition is None:
        bn.components.v2.component(
            COMPONENT,
            js=(_ASSETS / "viewer.js").read_text(encoding="utf-8"),
            isolate_styles=True,
        )
        definition = manager.get(COMPONENT)
    return definition


def _record(key: str) -> dict[str, Any]:
    """What the script last set a widget to: the revision, the ids, and the
    model they were for."""
    try:
        record: dict[str, Any] = session_state()[f"{_STATE_PREFIX}{key}"]
    except KeyError:
        return {"rev": 0, "value": None, "fingerprint": None}
    return record


def _set_record(key: str, record: dict[str, Any]) -> None:
    session_state()[f"{_STATE_PREFIX}{key}"] = record


def _browser_state(ui_value: Any) -> Mapping[str, Any] | None:
    """The selection a browser holds: `{"rev", "fingerprint", "items"}`."""
    state = ui_value
    if isinstance(state, str):
        try:
            state = _json.loads(state)
        except (_json.JSONDecodeError, TypeError):
            return None
    if not isinstance(state, Mapping):
        return None
    value = state.get(_STATE)
    return value if isinstance(value, Mapping) else None


def _checked_options(
    selectable: Any,
    selection_mode: Any,
    show_vertices: Any,
    mesh_quality: Any,
    height: Any,
) -> list[str]:
    given = [selectable] if isinstance(selectable, str) else selectable
    try:
        kinds = list(given)
    except TypeError:
        kinds = [given]
    if any(kind not in KINDS for kind in kinds):
        raise _error(
            '`selectable` must be some of "face", "edge" and "vertex", not '
            f"{selectable!r}.",
            "occ-viewer-kind",
        )
    if selection_mode not in ("multi", "single"):
        raise _error(
            f'`selection_mode` must be "multi" or "single", not {selection_mode!r}.',
            "occ-viewer-selection-mode",
        )
    if show_vertices not in ("selectable", True, False):
        raise _error(
            f'`show_vertices` must be "selectable", True or False, not {show_vertices!r}.',
            "occ-viewer-show-vertices",
        )
    if (
        isinstance(mesh_quality, bool)
        or not isinstance(mesh_quality, (int, float))
        or not math.isfinite(mesh_quality)
        or mesh_quality <= 0
    ):
        raise _error(
            f"`mesh_quality` must be a number greater than 0, not {mesh_quality!r}.",
            "occ-viewer-mesh-quality",
        )
    if isinstance(height, bool) or not isinstance(height, int) or height <= 0:
        raise _error(
            f"`height` must be a number of pixels greater than 0, not {height!r}.",
            "occ-viewer-height",
        )
    return [kind for kind in KINDS if kind in kinds]


def occ_viewer(
    label: str,
    shapes: Any,
    *,
    value: Sequence[Any] | None = None,
    selectable: Sequence[Kind] | Kind = KINDS,
    selection_mode: Literal["multi", "single"] = "multi",
    show_edges: bool = True,
    show_vertices: bool | Literal["selectable"] = "selectable",
    show_trihedron: bool = False,
    show_grid: bool = False,
    show_shadows: bool = False,
    mesh_quality: float = 1.0,
    key: str | int | None = None,
    help: str | None = None,  # noqa: A002
    on_change: Callable[..., Any] | None = None,
    on_select: Callable[..., Any] | None = None,
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    disabled: bool = False,
    label_visibility: Literal["visible", "hidden", "collapsed"] = "visible",
    width: int | Literal["stretch"] = "stretch",
    height: int = 400,
) -> OccViewerState:
    """Display pythonocc shapes in 3D, and the faces, edges and vertices the
    viewer picks (Blitnoï extension).

    The view orbits with the left button, pans with the right button or
    Shift + left, and zooms with the wheel. A click selects the item under
    the pointer, Shift + click and Ctrl + click add or remove one, and a click
    on the background or Esc clears the selection. Within 6 pixels, a vertex
    comes before an edge, and an edge before a face.

    Parameters
    ----------
    label : str
        What the widget is for, shown above it, and its accessible name.
    shapes : TopoDS_Shape, OccShape, list or dict
        A shape; a list of shapes and ``bn.ext.OccShape``; or the dict that
        ``read_step_file_with_names_colors`` returns. Their order gives each
        its index, ``shape`` in the ids. Meshes are kept by shape: keep the
        shapes across reruns, with ``st.cache_resource``, and a rerun does
        not mesh them again.
    value : list or None
        The selection to show: ids, each an ``OccItem`` or a dict like
        ``{"shape": 0, "kind": "face", "index": 12}``. Ids the model does not
        have are dropped, with a warning.
    selectable : str or list of str
        What can be picked: "face", "edge" and "vertex".
    selection_mode : "multi" or "single"
        "multi" lets Shift + click and Ctrl + click add and remove items;
        "single" keeps one item at most.
    show_edges : bool
        Draws the edges over the faces.
    show_vertices : "selectable", True or False
        Draws the vertices: when they can be picked, always, or never.
    show_trihedron : bool
        Draws the X, Y and Z axes, red, green and blue, in the view's bottom
        left corner, turned as the camera turns.
    show_grid : bool
        Draws a grid on the plane under the model, Z being up: its step, 1,
        2 or 5 times a power of ten, shows in the bottom right corner.
    show_shadows : bool
        Casts the shapes' shadows on that plane, from a light above, with
        or without the grid.
    mesh_quality : float
        Scales the meshing's deflection, 2% of the model's largest side by
        default: 2 is coarser, 0.5 finer.
    key : str or int
        The widget's key. With one, ``st.session_state[key] = [...]`` before
        the call sets the selection.
    help : str or None
        A tooltip next to the label, and the viewer's description.
    on_change : callable
        Called once per change of the selection by the viewer, before the
        rerun.
    on_select : callable
        Called with each select event, after ``on_change``; the event is
        ``st.session_state[key].event``.
    args, kwargs
        What ``on_change`` and ``on_select`` are called with.
    disabled : bool
        Shows the shapes, which orbit, pan and zoom, but cannot be picked.
    label_visibility : "visible", "hidden" or "collapsed"
        As for Streamlit's widgets.
    width : "stretch" or int
        The widget's width: its container's, or pixels.
    height : int
        The view's height, in pixels.

    Returns
    -------
    OccViewerState
        ``items``, the selection, each an ``OccItem`` whose ``resolve()``
        gives the sub-shape; ``event``, the select event of this run or
        None; ``fingerprint``.

    Examples
    --------
    >>> from OCC.Extend.DataExchange import read_step_file_with_names_colors
    >>> parts = read_step_file_with_names_colors("bracket.step")
    >>> selection = bn.ext.occ_viewer("Bracket", parts, selectable=("face", "edge"))
    >>> for item in selection.items:
    ...     bn.write(item.kind, item.index, item.name)
    ...     sub_shape = item.resolve()
    """
    from blitnoi._commands import _check_width  # noqa: PLC0415
    from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)
    from blitnoi._extra_widgets import checked_label  # noqa: PLC0415
    from blitnoi._media import add_media  # noqa: PLC0415
    from blitnoi._widgets import (  # noqa: PLC0415
        _callback,
        _label_visibility,
        _register,
    )
    from blitnoi.components.v2.bidi_component.main import (  # noqa: PLC0415
        _make_trigger_id,
    )
    from blitnoi.components.v2.bidi_component.serialization import (  # noqa: PLC0415
        deserialize_trigger_list,
    )

    # Where `bn.foo` writes: the innermost `with` container.
    self: DeltaGenerator = main_dg
    key = user_key(key)
    change_callback, _ = _callback(self, on_change)
    select_callback, _ = _callback(self, on_select, param_name="on_select")
    label = checked_label(label)
    _label_visibility(label_visibility)
    _check_width(width, allow_content=False)
    kinds = _checked_options(
        selectable, selection_mode, show_vertices, mesh_quality, height
    )
    entries = _checked_shapes(shapes)
    styles = [
        {
            "name": entry.name,
            "color": _css_color(entry.color, f"The color of shape {index}"),
            "edgeColor": _css_color(
                entry.edge_color, f"The edge color of shape {index}"
            ),
            "transparency": float(entry.transparency),
            "selectable": bool(entry.selectable),
        }
        for index, entry in enumerate(entries)
    ]
    initial = _checked_value(value)

    quality = float(mesh_quality)
    meshes = [_MESHES.get(entry.shape, quality) for entry in entries]
    triangles = sum(mesh.triangles for mesh in meshes)
    limit = int(_config.get_option("blitnoi.occviewer.maxTriangles"))
    if triangles > limit:
        raise _error(
            f"The model has {triangles:,} triangles, more than the {limit:,} that "
            "`blitnoi.occviewer.maxTriangles` allows. Raise the option, or show the "
            "shapes with a larger `mesh_quality`.",
            "occ-viewer-too-large",
        )
    fingerprint = hashlib.sha256(
        "\n".join(mesh.digest for mesh in meshes).encode()
    ).hexdigest()
    model = _Model(
        [entry.shape for entry in entries],
        [entry.name for entry in entries],
        [{"face": m.faces, "edge": m.edges, "vertex": m.vertices} for m in meshes],
        fingerprint,
    )
    warnings: list[str] = []
    for index, mesh in enumerate(meshes):
        if mesh.empty_faces:
            shown_faces = ", ".join(
                str(face) for face in mesh.empty_faces[:_NAMED_FACES]
            )
            more = "…" if len(mesh.empty_faces) > _NAMED_FACES else ""
            name = entries[index].name or f"shape {index}"
            warnings.append(
                f"{len(mesh.empty_faces)} faces of {name} did not triangulate and "
                f"are not shown: {shown_faces}{more}."
            )

    def known(ids: list[_Id]) -> list[_Id]:
        """The ids the model has; the others are dropped, with a warning."""
        kept = [found for found in ids if model.knows(*found)]
        unknown = [found for found in ids if not model.knows(*found)]
        if unknown:
            names = ", ".join(
                f"{kind} {index} of shape {shape}" for shape, kind, index in unknown
            )
            warnings.append(f"The model has no {names}: dropped from the selection.")
        if selection_mode == "single":
            kept = kept[:1]
        return kept

    initial_ids = known(initial)
    widget_id = element_id(
        "blitnoi_occ_viewer",
        user_key=key,
        dg=self,
        key_as_main_identity=frozenset({"shapes"}),
        shapes=fingerprint,
        value=_json.dumps(initial_ids) if key is None else "",
        selectable=",".join(kinds),
        selection_mode=selection_mode,
    )
    # A keyed widget's record is under its key; any other's, under its ID,
    # which only a form's clear gives one.
    record_key = key if key is not None else widget_id
    found = _record(record_key)
    record: dict[str, Any] | None = None if key is None and found["rev"] == 0 else found
    if record is not None and record["fingerprint"] != fingerprint:
        # A new model starts again from `value` (FR-10).
        record = {"rev": record["rev"], "value": None, "fingerprint": fingerprint}

    def state_of(ids: list[_Id], event: dict[str, Any] | None = None) -> OccViewerState:
        return OccViewerState([model.item(*found) for found in ids], event, fingerprint)

    def base() -> OccViewerState:
        """The selection before any pick: the script's, set or given."""
        if record is not None and record["value"] is not None:
            return state_of([tuple(found) for found in record["value"]])
        return state_of(initial_ids)

    def deserialize(ui_value: Any) -> OccViewerState:
        held = _browser_state(ui_value) if ui_value is not None else None
        revision = 0 if record is None else record["rev"]
        if (
            held is None
            or held.get("rev") != revision
            or held.get("fingerprint") != fingerprint
        ):
            # Nothing yet, a selection the script has replaced since, or one
            # of another model.
            return base()
        items = held.get("items")
        ids = []
        for item in items if isinstance(items, list) else []:
            found_id = _id_of(item)
            if found_id is not None and model.knows(*found_id) and found_id not in ids:
                ids.append(found_id)
        return state_of(ids)

    def serialize(state: Any) -> str:
        items = state["items"] if isinstance(state, OccViewerState) else []
        revision = 0 if record is None else record["rev"]
        return _json.dumps(
            {
                _STATE: {
                    "rev": revision,
                    "fingerprint": fingerprint,
                    "items": [[item.shape, item.kind, item.index] for item in items],
                }
            }
        )

    aggregator_id = _make_trigger_id(widget_id, "events")

    def present(state: Any, session: Any) -> Any:
        """The state with the select event of this run, as
        `st.session_state[key]` shows it."""
        if not isinstance(state, OccViewerState):
            return state
        try:
            payloads = session._widget_value(aggregator_id)
        except KeyError:
            payloads = None
        event = _event_of(payloads, model)
        if event is None:
            return state
        return OccViewerState(list(state["items"]), event, state["fingerprint"])

    form_id = self._current_form_id()
    shown, set_by_script = _register(
        widget_id,
        key,
        deserialize,
        "json_value",
        change_callback,
        args,
        kwargs,
        bool(disabled),
        serialize,
        presenter=present,
        form_id=form_id,
    )
    payloads, _ = _register(
        aggregator_id,
        None,
        deserialize_trigger_list,
        "json_trigger_value",
        select_callback,
        args,
        kwargs,
        bool(disabled),
        json.dumps,
    )
    if key is not None:
        record = record or {"rev": 0, "value": None, "fingerprint": fingerprint}
        if set_by_script:
            # `st.session_state[key] = [...]` (FR-12): a new revision, which
            # the browser takes in place of its selection.
            ids = known(_checked_value(shown))
            record = {
                "rev": record["rev"] + 1,
                "value": ids,
                "fingerprint": fingerprint,
            }
            shown = state_of(ids)
            session_state().reset_state_value(key, shown)
    if not isinstance(shown, OccViewerState):
        shown = base()
    ids_shown = [(item.shape, item.kind, item.index) for item in shown["items"]]
    context = current()
    block = context.form_blocks.get(form_id) if form_id and context else None
    if (
        block is not None
        and block.clear_on_submit
        and session_state().form_submitted(form_id)
    ):
        # `clear_on_submit=True`: the run sees what was submitted, and the
        # browser goes back to `value` under a new revision.
        revision = 0 if record is None else record["rev"]
        record = {"rev": revision + 1, "value": None, "fingerprint": fingerprint}
        ids_shown = initial_ids
    if record is not None and record != _record(record_key):
        _set_record(record_key, record)
    event = None if disabled else _event_of(payloads, model)
    if event is not None:
        shown = OccViewerState(list(shown["items"]), event, fingerprint)

    for warning in warnings:
        self.warning(warning)
    coordinates = self._get_delta_path_str()
    shapes_data = [
        {
            **style,
            "url": add_media(
                mesh.data, "application/octet-stream", f"{coordinates}-{index}"
            ),
        }
        for index, (style, mesh) in enumerate(zip(styles, meshes, strict=True))
    ]
    definition = _component()
    data = {
        "id": widget_id,
        "fingerprint": fingerprint,
        "shapes": shapes_data,
        "value": [
            {"shape": shape, "kind": kind, "index": index}
            for shape, kind, index in ids_shown
        ],
        "rev": 0 if record is None else record["rev"],
        "selectable": kinds,
        "selectionMode": selection_mode,
        "showEdges": bool(show_edges),
        "showVertices": show_vertices,
        "showTrihedron": bool(show_trihedron),
        "showGrid": bool(show_grid),
        "showShadows": bool(show_shadows),
        "disabled": bool(disabled),
        "height": height,
        "label": label,
        "labelVisibility": label_visibility,
        "help": "" if help is None else str(help),
        "inForm": bool(form_id),
    }
    self._enqueue(
        _blitnoi.bidi_component(
            id=widget_id,
            component_name=COMPONENT,
            js_content=definition.js_content or "",
            js_source_path=definition.js_url or "",
            html_content="",
            css_content="",
            css_source_path="",
            form_id=form_id,
            isolate_styles=True,
            data=_json.dumps(data),
            width=width,
            height="content",
        )
    )
    return shown
