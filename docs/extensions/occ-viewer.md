# 3D viewer of pythonocc shapes

`bn.ext.occ_viewer` shows [pythonocc-core](https://github.com/tpaviot/pythonocc-core)
shapes in 3D, and returns the faces, edges and vertices the viewer clicks, as
ids the app turns back into the sub-shapes. It is meant for apps that check,
measure or annotate a CAD model: the app reads a STEP file, a person picks
what matters, and the app works on the picked `TopoDS_Face` itself.

pythonocc-core comes from conda-forge; install Blitnoï in the same
environment:

```bash
conda create -n cad -c conda-forge python=3.12 pythonocc-core
conda activate cad
pip install blitnoi
```

```python
from OCC.Extend.DataExchange import read_step_file_with_names_colors


@bn.cache_resource  # the same shapes on every run: meshed once
def parts():
    return read_step_file_with_names_colors("bracket.step")


selection = bn.ext.occ_viewer(
    "Bracket", parts(), selectable=("face", "edge"), key="bracket"
)
for item in selection.items:  # face 12 of part 0, ...
    bn.write(item.kind, item.index, item.name)
    face_or_edge = item.resolve()  # the TopoDS_Face or TopoDS_Edge itself
```

- `shapes` takes a `TopoDS_Shape`, a list of shapes and
  `bn.ext.OccShape(shape, name=..., color=..., transparency=...,
  edge_color=..., selectable=...)`, or the dict of
  `read_step_file_with_names_colors`, each part in its color.
- **The ids.** An item is `(shape, kind, index)`: the shape's place in
  `shapes`, `"face"`, `"edge"` or `"vertex"`, and its index in
  `TopologyExplorer(shape)` order, the same on every run.
  `item.resolve()` gives the sub-shape.
- **Picking.** A click selects the item under the pointer, Shift + click and
  Ctrl + click add or remove one, a click on the background or Esc clears.
  Within 6 pixels, a vertex comes before an edge and an edge before a face;
  only the kinds in `selectable` are picked. `selection_mode="single"`
  keeps one item.
- **The view.** `show_trihedron`, `show_grid` and `show_shadows`, off by
  default, draw the axes in a corner, a grid on the plane under the model,
  its step shown, and the shapes' shadows on that plane.
- **The state.** `OccViewerState`: `items`, the selection, `faces()`,
  `edges()` and `vertices()`; `event`, this run's select event, with the
  `action` ("replace", "add", "remove", "clear"), the item, the 3D `point`
  clicked and a face's `normal` there. `on_change` and `on_select` run
  before the rerun; `on_select` reads the event as
  `st.session_state[key].event`. In a form, the selection waits for the
  submission, without an event.
- **Highlighting from the app.** `value=[...]`, or
  `st.session_state[key] = [...]` before the call, selects ids, dicts like
  `{"shape": 0, "kind": "face", "index": 12}` or `OccItem`s: the faces a
  check found. Unknown ids are dropped with a warning.
- **The camera.** Orbit with the left button, pan with the right button or
  Shift + left, zoom with the wheel; the toolbar fits the model, gives the
  six views and an isometric one, and switches the projection. The camera
  stays across reruns while the model does; colors follow the theme.
- **The mesh** is made once per shape and `mesh_quality`, and kept within
  `blitnoi.occviewer.meshCacheBytes` (256 MiB by default); a model over
  `blitnoi.occviewer.maxTriangles` (5 million) is refused. pythonocc-core's
  `TopologyTesselator`, when the release has it, reads the mesh in C++ and
  releases the GIL; older releases take a Python path that gives the same
  bytes, more slowly.
- AppTest finds the widget with `at.get("occ_viewer")`; `click(item,
  add=False)` and `set_value(items)` send what a browser sends.

[The 3D viewer](../occ-viewer.md) walks through a complete app, the
performance, the limits, and the mesh format.
