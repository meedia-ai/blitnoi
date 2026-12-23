# Functional specification: a 3D viewer of pythonocc shapes, with picking

| | |
|---|---|
| Source request | The project owner, 2026-10-08: show a pythonocc-core model in a Blitnoï app, and get the ids of the vertex, edge or face the viewer clicks |
| Related requests | None in Streamlit. Third-party components show meshes (stpyvista, streamlit-stl), none knows a B-rep's topology |
| Status | **Delivered** ([Extensions](../extensions/occ-viewer.md)). The Python mesh path is written and measured (§10); the viewer bundle builds and picks (§7.3, step 2); the widget is written (step 3); pythonocc-core's export is written on its own branch (step 4, §7.2); the docs and the end-to-end benchmark are written (step 5, §10) |
| Date | 2026-10-08 |
| Baseline | Streamlit 1.69.0 |
| Written against | Blitnoï at `85755ad`, pythonocc-core at `b3284df7` (8.0.1.1, OCCT 8.0.1) |
| Policy | [Blitnoï extensions policy](extensions_policy.md): Tier 2, entry point under `bn.ext` (A-2) |
| Builds on | Components v2 and the image annotator's pattern ([875](speci_issue_875.md)), the media store |

---

## 1. Summary

pythonocc-core can show a shape in a browser: `ThreejsRenderer` writes a
three.js page and serves it, and `JupyterRenderer` draws it in a notebook.
Neither tells Python which face, edge or vertex the user clicked. The
tessellator merges every face into one triangle soup and then drops the faces
(`face_list.clear()` in `ShapeTesselator::JoinPrimitives`). Its edges are
numbered in an order that skips free edges, and it never exports vertices.
Picking only works per whole mesh: the Jupyter renderer gets face picking by
making one mesh per face, which does not scale.

Blitnoï adds **`bn.ext.occ_viewer`**, a widget that shows one or more
`TopoDS_Shape`s and returns what the user selected:

```python
import blitnoi as bn
from OCC.Extend.DataExchange import read_step_file_with_names_colors

parts = read_step_file_with_names_colors("bracket.step")
selection = bn.ext.occ_viewer("Bracket", parts, selectable=("face", "edge"))

for item in selection.items:  # face 12 of part 0, …
    bn.write(item.kind, item.index, item.name)
    sub_shape = item.resolve()  # the TopoDS_Face itself
```

Every face, edge and vertex has an id: its index in `TopologyExplorer(shape)`
order, which is OCCT's `TopExp::MapShapes` order minus one. That order is
deterministic for a given shape, so the id means the same thing on every
rerun, and Python turns it back into the sub-shape.

The mesh that keeps this mapping comes from a new export in pythonocc-core
(§7.2), with a Python fallback for the released versions that lack it. Both
read the same OCCT triangulation, so they give the same bytes.

---

## 2. Understanding the need

### 2.1 What the owner asked for

- Show a 3D model in a Blitnoï app.
- Interact with it: clicking a vertex, an edge or a face gives back its id.

Answers to the first round of questions (2026-10-08):

- The mapping is computed in C++ in pythonocc-core, with a slower Python
  fallback.
- The selection persists, with events, a filter by kind, and a selection the
  app can set.
- The input is shapes with colors and names, as
  `read_step_file_with_names_colors` returns them. Assembly trees are left out.
- The viewer runs on the server only: `blitnoi pack` (Pyodide) is out of
  scope.

### 2.2 Who needs it

- Engineering apps built on pythonocc: choose the face to machine, the edge to
  fillet, the hole to measure, then act on the sub-shape in Python.
- Model checking: show the faces a check flagged, and let the user walk
  through them.
- Teaching OCCT topology: click and see what a face, an edge or a vertex is.

### 2.3 Needs derived from the request

- **N1.** Picking at the level of the B-rep's topology, not of the mesh: a
  triangle means its face, a segment means its edge.
- **N2.** Ids that Python can turn back into the `TopoDS` sub-shape, and that
  stay the same over reruns of the same model.
- **N3.** Fast enough on real parts (10⁵ to 10⁶ triangles), which rules out
  one three.js object per face.
- **N4.** Two-way: the app can highlight sub-shapes, and not only read the
  clicks.

### 2.4 What exists today

| | Shows a shape | Picks a sub-shape | Talks to Python |
|---|---|---|---|
| `ThreejsRenderer` (three.js 0.186.1, unpkg) | Yes | Highlights the whole mesh, in the browser only | No, static files |
| `JupyterRenderer` (pythreejs) | Yes | Faces with `topo_level="Face"`, one mesh per face; edges not pickable | Yes, through ipywidgets |
| `X3DomRenderer` | Yes | Whole shape, in the browser only | No |
| Blitnoï: `st.plotly_chart` with `Mesh3d` | A mesh, not a shape | A point of the mesh, with `on_select` | Yes, but with no topology |

---

## 3. Goals and non-goals

### Goals

- **G1.** A Blitnoï widget that shows pythonocc shapes with their colors, edges
  and vertices, and that orbits, pans and zooms.
- **G2.** Picking of faces, edges and vertices, returned as stable ids that
  resolve to sub-shapes.
- **G3.** A selection that persists and that the app can read and set, plus an
  event for each click.
- **G4.** Scale: one draw call per kind (faces, edges, vertices) per shape,
  whatever the number of sub-shapes.
- **G5.** A mesh format that does not depend on pythonocc, so the browser side
  works with any source of the same buffers.

### Non-goals

- `blitnoi pack` (Pyodide). pythonocc-core has no Pyodide build. G5 keeps that
  door open.
- Assembly trees (XCAF labels, instances, a navigable product structure).
  Shapes come flat, each with a name and a color.
- Editing the model in the browser: dragging, transforming, sketching.
- Measuring in the browser. The app measures in Python, with OCCT, on what was
  picked.
- Sections, exploded views, clipping planes, PMI and GD&T.
- A pip extra for pythonocc. pythonocc-core is not on PyPI: it is installed
  with conda or built from source.

---

## 4. Functional requirements

### 4.1 The call

**FR-1.** `bn.ext.occ_viewer(label, shapes, *, value=None, selectable=("face",
"edge", "vertex"), selection_mode="multi", show_edges=True,
show_vertices="selectable", show_trihedron=False, show_grid=False,
show_shadows=False, mesh_quality=1.0, key=None, help=None,
on_change=None, on_select=None, args=None, kwargs=None, disabled=False,
label_visibility="visible", width="stretch", height=400)` shows the shapes and
returns an `OccViewerState` (FR-14).

**FR-2.** `shapes` takes:

- a `TopoDS_Shape`;
- a list whose items are each a `TopoDS_Shape` or a `bn.ext.OccShape`;
- the dict that `read_step_file_with_names_colors` returns, mapping a
  `TopoDS_Shape` to `[name, Quantity_Color]`.

The order of the shapes defines their index, `shape` in the ids (FR-9). A
dict keeps its insertion order.

**FR-3.** `bn.ext.OccShape(shape, *, name=None, color=None, transparency=0.0,
edge_color=None, selectable=True)` describes one shape:

- `color` takes a `Quantity_Color`, a CSS color string or an RGB tuple of
  floats in [0, 1].
- Without a color, a shape takes the theme's neutral surface color.
- `selectable=False` shows the shape but does not let it be picked: a
  fixture, a stock, a context part.

**FR-4.** Shapes of any type are accepted: solids, shells, faces, wires,
edges, vertices and compounds of them. Free edges and free vertices, which
belong to no face, are shown and picked too.

**FR-5.** `mesh_quality` scales the deflection, as in
`ShapeTesselator.Compute`. The default deflection is the tessellator's: 2% of
the largest side of the bounding box. Edges are discretized with the same
deflection, so that they lie on the faces' triangles.

### 4.2 Showing

**FR-6.** The view:

- orbits with the left button, pans with the right button or Shift + left,
  and zooms with the wheel, toward the pointer;
- frames the model on first display;
- has a "fit" button and the six standard views plus an isometric one, in a
  small toolbar that follows the theme, reached by a quick turn (around the
  vertical axis and a tilt, combined, eased in and out) unless the user
  prefers reduced motion;
- uses orthographic and perspective projection, with a toggle.

**FR-7.** Faces are lit and drawn with their shape's color. Edges are drawn on
top as lines one or two pixels wide (`show_edges`). Vertices are drawn as
points:

- `show_vertices="selectable"` (the default) shows them only when vertices
  are in `selectable`.
- `True` always shows them, and `False` never does.

**FR-7a.** Three aids to reading the model, off by default, which cannot be
picked:

- `show_trihedron` draws the X, Y and Z axes, red, green and blue, in a
  corner of the view, turned as the camera turns.
- `show_grid` draws a grid on the plane Z = the bottom of the model's box,
  wide enough for the shadows, with a step of 1, 2 or 5 times a power of ten
  that gives about twenty cells over the model. The step shows in a corner.
- `show_shadows` casts the shapes' shadows on that plane from a light above,
  with or without the grid. The shapes do not shade one another.

**FR-8.** The viewer keeps its camera across reruns as long as the model is
the same (FR-10). A new model is framed again. The camera is not part of the
widget's value: the browser keeps it by fingerprint, so that another widget
on the same model, or the same one mounted again, opens on it.

### 4.3 Ids

**FR-9.** An item has an id made of three parts:

- **`shape`**: the shape's index in `shapes` (FR-2), from 0.
- **`kind`**: `"face"`, `"edge"` or `"vertex"`.
- **`index`**: the sub-shape's index in `TopologyExplorer(shape)`, that is
  `TopExp::MapShapes(shape, TopAbs_<KIND>, map)`, from 0. A sub-shape shared
  by two faces has one index: an edge between two faces is one edge.

In JSON, an id is `{"shape": 0, "kind": "face", "index": 12}`.

**FR-10.** The model has a **fingerprint**: a hash of the mesh bytes (§4.6)
and of the shapes' order. Ids are only compared between runs that share a
fingerprint. When the fingerprint changes, the selection is cleared and the
event is dropped, unless the app sets `value` (FR-12).

### 4.4 Selecting

**FR-11.** Picking:

- **Hover.** The item under the pointer is highlighted in the theme's primary
  color. A tooltip gives its kind, its index and its shape's name.
- **Click.** It selects the item: `selection_mode="multi"` replaces the
  selection, and `"single"` allows one item at most.
- **Shift + click and Ctrl + click.** In `"multi"`, they add or remove the
  item.
- **Click on the background.** It clears the selection, and so does Esc.
- **A drag over 3 pixels** is an orbit, not a click, as in `ThreejsRenderer`.
- **Priority.** Within 6 CSS pixels of the pointer, a vertex comes before an
  edge, and an edge before a face. Only the kinds in `selectable` are
  candidates.
- **Disabled.** `disabled=True` shows and orbits, but neither hovers nor
  selects.

**FR-12.** `value` takes the selection to show, as a list of ids (dicts or
`OccItem`s, FR-15). Unknown ids are dropped with a warning in the app. The
app can also set `st.session_state[key]`, as for any widget. That is how the
app highlights the faces a check found (N4).

**FR-13.** Each change of the selection by the user:

- updates the widget's value, a `json_value` widget;
- runs `on_change`;
- emits one **select event**, which the state exposes until the next rerun
  (a trigger value of the component, `select`), and runs `on_select`.

`on_change` and `on_select` take `args` and `kwargs`, as Streamlit's
callbacks do. `on_select` reads the event as `st.session_state[key].event`.
Inside a form, the browser sends no event, as components v2 send no trigger
from a form: the selection waits for the submission.

The event holds:

- the item clicked, or None for a click on the background;
- the action: `"replace"`, `"add"`, `"remove"` or `"clear"`;
- the 3D point under the pointer, in the model's coordinates;
- for a face, the face's normal at that point.

### 4.5 The returned state

**FR-14.** `OccViewerState` is a read-only dict that is also read by
attribute, as `ImageAnnotationState` is:

- `items`: the selection, a list of `OccItem`, in the order of selection;
- `event`: the last select event (FR-13), or None;
- `fingerprint`: the model's fingerprint (FR-10);
- `faces()`, `edges()`, `vertices()`: the items of one kind.

**FR-15.** `OccItem` is a frozen dataclass:

- `shape`, `kind`, `index`;
- `name`: the shape's name;
- `point`: for an event's item, the 3D point;
- `resolve()`: returns the `TopoDS_Face`, `TopoDS_Edge` or `TopoDS_Vertex`,
  taken from the same `TopologyExplorer` order as the id.

`resolve()` needs the shapes of the current run. It is bound to them when the
state is built.

### 4.6 The mesh

**FR-16.** Python makes one mesh per shape, in a binary format (Appendix C):

- **Faces.** Indexed triangles: positions and normals as float32, indices as
  uint32. Each face has a range `[first, count)` of triangles, in face index
  order. A face with no triangle has an empty range, so face indices never
  shift.
- **Edges.** Polylines: positions as float32, and a range of segments per
  edge, in edge index order. An edge is taken from `Polygon3D`, else from
  `PolygonOnTriangulation` on an adjacent face, else discretized with the
  same deflection.
- **Vertices.** One point per vertex, in vertex index order.

Reversed faces have their winding swapped, so that front faces face out,
and so do faces under a mirrored location; both together cancel out.

**FR-17.** The mesh is served from the media store as
`application/octet-stream`, and the element carries its URL, as the image
annotator carries its image's. The element therefore stays small. Under the
session protocol, the browser caches the mesh by content.

**FR-18.** Meshes are cached in the process by shape (`TShape`, location,
orientation) and deflection. An LRU with a byte budget,
`blitnoi.occviewer.meshCacheBytes` (default 256 MiB), bounds the cache. A
rerun that shows the same shapes does not tessellate again. The same shapes
are the same objects: a script that builds or reads them again on each run
keeps them with `st.cache_resource`, which the docstring says. The section is
`occviewer`, in one lowercase word, as the extensions policy names them.

**FR-19.** Picking draws ids into a small render target around the pointer,
13 × 13 CSS pixels. Each face node carries its face's index, each edge node
its edge's and each vertex its own, all taken from the ranges. The faces are
drawn first and keep their depth, so that a hidden edge or vertex is not
picked. The edges and then the vertices are drawn and read on their own, as
FR-11's priority asks. The 3D point and the face's normal come from a ray cast
on the picked face's triangle range alone. No per-face object exists in the
scene (G4).

### 4.7 Validation and errors

**FR-20.** Errors and warnings:

- **pythonocc-core missing:** `StreamlitAPIException` with
  `error_id="occ-viewer-no-pythonocc"`. Its message says to install it with
  `conda install -c conda-forge pythonocc-core`.
- **An item of `shapes` that is not a `TopoDS_Shape`:** `occ-viewer-not-a-shape`.
- **A null shape:** `occ-viewer-null-shape`.
- **`selectable` with an unknown kind:** `occ-viewer-kind`.
- **A model over `blitnoi.occviewer.maxTriangles`** (default 5 million
  triangles): `occ-viewer-too-large`. The message names the count and the
  option.
- **A face that does not triangulate:** shown with no triangles, with a
  warning in the app. The face keeps its index.

**FR-21.** Without the new pythonocc-core export (§7.2), the viewer uses the
Python fallback and logs once at `info` that it does. Both paths give the
same bytes (AC-3).

### 4.8 Interaction with existing behavior

**FR-22.** The widget follows widget identity as the image annotator does:

- `key`, or else the label and the parameters, give the id;
- `key_as_main_identity` is `{"shapes"}`;
- forms, fragments, `disabled` and `st.session_state` behave as for any
  widget.

**FR-23.** The viewer follows the theme:

- the background, the toolbar, the hover color (the primary color), the
  edges and the default face color come from the theme's variables, which v2
  components receive;
- a change of theme redraws without reloading the mesh.

**FR-24.** Accessibility:

- the canvas is focusable and named by `label`;
- the toolbar is made of buttons with names;
- Esc clears the selection;
- a live region announces the selection ("Face 12 of Bracket selected,
  3 items").

Picking itself needs a pointer. Keyboard navigation of the topology is Q4.

---

## 5. Compatibility requirements

**C-1.** Tier 2: a components v2 component inside Blitnoï's package:

- its JS and CSS are inline, as the annotator's;
- it is not declared in Blitnoï's `pyproject.toml` (875, C-2), so it serves
  no files for other apps;
- it makes no network access at runtime: three.js is bundled, not loaded
  from unpkg as `ThreejsRenderer` does.

**C-2.** It runs on both frontends, the patched bundle and the session
protocol's. It patches nothing: a v2 component renders in the page's shadow
DOM, where WebGL works, and same-origin, which `crossOriginIsolation` allows.
*2026-11-24:* the patched bundle is removed; the session
protocol's frontend is the only one.

**C-3.** pythonocc-core is imported on first call only. `import blitnoi`, and
apps that never call the viewer, do not need it.

**C-4.** Supported versions:

- pythonocc-core 8.0.1 through the Python fallback, and older 7.x releases if
  the fallback's tests pass on them (Q7). The release that ships §7.2 uses the
  fast path (Q1);
- Python 3.11 to 3.15, as Blitnoï;
- browsers with WebGL 2.

**C-5.** The bundled three.js is pinned, and listed in `THIRD-PARTY-LICENSES`
(MIT). pythonocc-core (LGPL-3.0) is imported, not shipped.

**C-6.** AppTest finds the element by its component name,
`blitnoi.occ_viewer`, as `at.get("occ_viewer")`. It can set the selection as
for the annotator (`element_tree.py`): `set_value(items, event=None)` sends a
selection, and `click(item, add=False, point=None, normal=None)` what a click
sends, the selection and its select event.

---

## 6. Documentation requirements

**D-1.** A section "3D viewer of pythonocc shapes" in
[Extensions](../extensions/README.md):

- the install (conda for pythonocc-core, pip for Blitnoï, in one
  environment);
- an example with a STEP file;
- the ids and `resolve()`;
- highlighting from the app;
- the limits.

**D-2.** The mesh format (Appendix C), for whoever feeds the viewer from
another source later (G5).

**D-3.** The new pythonocc-core export (§7.2) is documented in pythonocc-core's
own docs and NEWS.

---

## 7. Delivery (non-normative)

### 7.1 Hard constraints

- **Inline JS.** v2 loads inline JS as a `blob:` module, so the JS cannot
  import anything. three.js, its controls and the viewer must be bundled into
  one ES module.
  - Recent three.js releases split `three.module.js` into modules that
    import each other, so concatenating files is not enough: a bundler is.
  - The extensions have no JS build today: the annotator is hand-written.
- **Reproducible build.** Tier 2 asks for a source in the repository and a
  reproducible build:
  - `python/blitnoi/ext/_occ_viewer/src/` holds the viewer;
  - a `package.json` and its lockfile pin three.js and esbuild;
  - `scripts/build-occ-viewer.py` builds `viewer.js`, which is committed, as
    the session frontend's bundle is built from pinned sources.
- **Size.** The bundle, three.js 0.186.1 with the orbit controls and the
  wide lines, is 611 KB minified and 153 KB gzipped (2026-10-08). The element
  carries it inline, but the legacy protocol's `RefHash` caching and the
  session protocol's externalized elements send it once per browser.

### 7.2 The pythonocc-core side

The fast path is a new export next to `ShapeTesselator`, in pythonocc-core. It
is proposed here and owned by pythonocc-core.

Written on 2026-10-08, on the branch `review/topology-tesselator` of
pythonocc-core (`6da29526`, from `b3284df7`), pushed to GitHub:

- **Where.** A class `TopologyTesselator` in `src/Tesselator`
  (`TopologyTesselator.h`, `.cpp`), wrapped in the `Tesselator` module next
  to `ShapeTesselator`, which keeps its behavior (Q1).
- **What it computes.** It runs `BRepMesh_IncrementalMesh` with the
  parameters of `ShapeTesselator`, computed in double as the Python path
  does. Then it walks `TopExp::MapShapes` for faces, edges and vertices in
  index order, by the rules of the Python path: the triangulation's normals
  (computed by `BRepLib_ToolTriangulatedShape::ComputeNormals` when it has
  none), the location applied, the winding swapped for reversed faces and
  mirrors, and the edges from their 3D polygon, else their polygon on a
  face, else their curve. `Compute(mesh_quality=1.0, parallel=True)`
  releases the GIL while it meshes.
- **What it returns.** NumPy arrays, float32 and uint32: `Positions()`,
  `Normals()`, `TriangleIndices()`, `FaceRanges()`, `EdgePositions()`,
  `EdgeRanges()`, `VertexPositions()`. Each is one copy from the C++ vector
  into an array NumPy owns: a view would dangle once the tesselator goes,
  and the copy costs milliseconds against the meshing. It returns no
  Appendix C buffer: that format is Blitnoï's, which builds it from the
  arrays.
- **Tests.** `test/test_core_topology_tesselator.py`: the counts and the
  geometry against `TopologyExplorer`, the winding of reversed and mirrored
  shapes, free and degenerated edges, an unmeshed shape, the GIL, and a
  reference written with the Python API on 15 models.

Blitnoï detects it with `hasattr` (`mesh.has_export()`), and falls back
otherwise.

The default deflection reads the bounding box, which `BRepBndLib` takes
from the triangulation when the shape has one: two meshings of the same
shape, one before and one after another meshing, can get different
deflections. Both paths compute it the same way; the differential tests give
both the same deflection.

### 7.3 Suggested delivery order

1. **The mesh export in Python.** Appendix C, the fallback, and unit tests on
   a box, a cylinder, a shape with free edges and a STEP file with names and
   colors.
2. **The viewer bundle.** The build script, a static page, and a picking test
   in Playwright on a box: a click on each of the six faces gives faces 0 to
   5.
3. **The widget.** `bn.ext.occ_viewer`, state, events, `value`, AppTest, and a
   browser test that clicks and reads `item.resolve()`.
4. **The pythonocc-core export.** §7.2, on its own branch of pythonocc-core,
   and the differential test (AC-3).
5. **The docs** (D-1, D-2), and a benchmark on a large STEP file.

---

## 8. Acceptance criteria

**AC-1.** A box shows 6 faces, 12 edges and 8 vertices. A click on each face
in turn gives `kind="face"` and indices 0 to 5, and `resolve()` returns the
same faces as `TopologyExplorer(box).faces()`.

**AC-2.** On the edge two faces share, a click gives that edge, whichever face
is in front. A click within 6 pixels of a corner gives the vertex.

**AC-3.** The fast path and the fallback give the same mesh on the test
models: the same ranges and indices, and the same positions and normals to
one float32 ulp. This includes free edges, a face that does not triangulate,
reversed faces and mirrored locations. Byte equality is not asked: §10 shows
that two orders of the same float64 operations already differ by one ulp.

**AC-4.** A STEP file read with `read_step_file_with_names_colors` shows each
part in its color. Hover shows the part's name.

**AC-5.** Setting `st.session_state[key]` to three faces highlights them on
the next run. The user's Shift + click on a fourth gives four items, and an
event with action `"add"`.

**AC-6.** A rerun with the same shapes:

- does not tessellate again (FR-18);
- keeps the camera;
- keeps the selection.

A rerun with another shape clears the selection and frames the new model.

**AC-7.** A model of 1 million triangles shows and picks without per-face
objects: one mesh, one line set and one point set per shape. Picking answers
within one frame on the reference machine. The time to mesh, export and
first paint is measured and published (Q5).
*Met on 2026-10-08 (§10, end-to-end table):* 0.7 and 2 million triangles
show in 1.4 s and 2.2 s from a cold mesh cache, 0.35 s warm; the slowest of
62 picks takes 6.3 ms and 5.2 ms on the reference machine (RTX 5070 Ti).

**AC-8.** The app works with no network access after it is served. It works
on both frontends, with `crossOriginIsolation` on.

**AC-9.** Without pythonocc-core, `import blitnoi` works. Calling the viewer
raises `occ-viewer-no-pythonocc`.

---

## 9. Open questions

**Q1.** Should the pythonocc-core export be a new class or an extension of
`ShapeTesselator`? Which release would ship it?
**Decided, 2026-10-08:** a new class, written (§7.2); the release is still
to choose.
**Recommendation:** a new `TopologyTesselator`. `ShapeTesselator` and the
renderers that use it keep their behavior, and the new class is free to keep
per-face data and return NumPy arrays. Ship it in the next 8.0.x release.

**Q2.** The name: `bn.ext.occ_viewer`, `bn.ext.cad_viewer` or
`bn.ext.shape_viewer`?
**Recommendation:** `occ_viewer`. It says what it takes. `cad_viewer` would
promise formats it does not read.

**Q3.** Should picking also return the UV parameters of the face at the point,
and the parameter of the edge?
**Recommendation:** not in the first version. Python computes them from
`point` with `GeomAPI_ProjectPointOnSurf` and `GeomAPI_ProjectPointOnCurve`.

**Q4.** Should there be keyboard navigation of the topology (Tab through
faces, arrows to adjacent faces)?
**Recommendation:** later. The first version announces the selection and
clears it with Esc. The app can offer a list of sub-shapes in a selectbox
that sets `value`.

**Q5.** What performance targets apply, and on which models?
**Measured, 2026-10-08:** §10 gives the fallback and the export, and the
viewer from end to end on 5·10³ to 2·10⁶ triangles. Proposed targets, which
the measurements meet on the reference machine: a pick within one frame;
a first paint within 0.5 s for a model already meshed, up to 2 million
triangles as one shape; the meshing within 2 s for 2 million triangles.
Assemblies of thousands of parts miss the first: they cost per part (§10).
**Recommendation:** measure first, on three reference STEP files (10⁴, 10⁵ and
10⁶ triangles), with the fallback and with the fast path. Then fix the targets
in AC-7. The fallback is measured in §10.

**Q6.** Should the viewer show pythonocc's mesh as it is, or recompute normals
in the browser to save bytes?
**Recommendation:** send normals. They come from the surface
(`BRepGProp_Face`), which is what makes a cylinder look round. The browser
could only average the normals of the triangles, which is faceted on coarse
meshes.

**Q7.** Which older pythonocc-core releases should the fallback support?
**Recommendation:** 8.0.x only at first. Hashing of `TopoDS_Shape` changed
with OCCT 7.8 (`std::hash`), which the mesh cache (FR-18) relies on. Add 7.x
releases only if someone asks.

**Q8.** How should large meshes be sent?
**Recommendation:** measure three options before choosing. The media store's
compression on the wire. Normals as two octahedral int16 (a third of the bytes of
float32 normals). Positions quantized to the bounding box as uint16 or
uint32. None of them needs pythonocc-core.

---

## 10. Measurements (2026-10-08)

The Python path of §7.2's fallback is
`python/blitnoi/ext/_occ_viewer/mesh.py`, measured with
`bench/bench_occ_mesh.py` against pythonocc-core 8.0.1.1 (OCCT 8.0.1,
Python 3.11) on the development machine. Each time is the best of three runs,
and every run meshes from scratch.

| Model | Faces | Edges | Quality | Triangles | MB | OCCT meshing | Python reading | `ShapeTesselator` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| as1-oc-214 | 160 | 354 | 1 | 4,784 | 0.2 | 3 ms | 9 ms | 5 ms |
| Ventilator | 305 | 790 | 0.25 | 94,676 | 2.5 | 40 ms | 28 ms | 42 ms |
| KR600_R2830-4 | 4,123 | 10,176 | 1 | 58,353 | 2.9 | 128 ms | 219 ms | 142 ms |
| KR600_R2830-4 | 4,123 | 10,176 | 0.25 | 278,804 | 10.2 | 192 ms | 242 ms | 206 ms |
| RC_Buggy_2_front_suspension | 10,665 | 26,768 | 1 | 292,614 | 12.3 | 287 ms | 617 ms | 343 ms |
| RC_Buggy_2_front_suspension | 10,665 | 26,768 | 0.25 | 2,006,954 | 62.3 | 1,081 ms | 677 ms | 1,130 ms |

`ShapeTesselator` meshes the same way and reads in C++, without the mapping
to the topology: its time minus the meshing is what a C++ reading costs,
5 to 60 ms.

What the numbers say:

- **The reading costs per sub-shape, not per triangle.** It is 15 to 20 µs per
  face or edge, the price of a dozen pythonocc calls. Each face's
  triangulation is read into NumPy in one call per array: a million
  triangles read in milliseconds.
- **A C++ export would save up to 0.7 s** on the largest model, on top of
  0.3 to 1.1 s of meshing. On parts of a few hundred faces, it would save
  less than 30 ms. The mesh cache (FR-18) pays the cost once per shape.
- **The bytes cost more than the reading.** 2 million triangles are 62 MB,
  31.6 MB once gzipped (1.7 s to compress). Normals are 27% of the bytes.
  Sending the mesh, not reading it, is what a large model waits for. That
  makes Q6 and Q8 worth more than the C++ export.

With `TopologyTesselator` (§7.2), measured with the same script on the
same machine, the reading takes:

| Model | Quality | Triangles | Python reading | Export reading |
|---|---:|---:|---:|---:|
| as1-oc-214 | 1 | 4,784 | 9 ms | 0 ms |
| Ventilator | 0.25 | 94,676 | 34 ms | 15 ms |
| KR600_R2830-4 | 1 | 58,353 | 224 ms | 19 ms |
| KR600_R2830-4 | 0.25 | 278,804 | 234 ms | 29 ms |
| RC_Buggy_2_front_suspension | 1 | 292,614 | 659 ms | 75 ms |
| RC_Buggy_2_front_suspension | 0.25 | 2,006,954 | 716 ms | 119 ms |

On these models and on the tests' models, the two paths give the same
bytes (AC-3 asks one ulp). The meshing, which the export does not change,
is now most of the time.

### The viewer from end to end

`bench/bench_occ_viewer.py` runs an app with the viewer, and drives a
headless Chromium on the machine's GPU (an NVIDIA RTX 5070 Ti, through
ANGLE's OpenGL backend) or on SwiftShader. *STEP reading* is the file read
once, with `st.cache_resource`; *Server*, the `occ_viewer` call that meshes;
*First paint*, from the navigation to the frame that shows the model, cold
(the run meshes) and warm (a new session, the mesh cache filled); *Pick*,
`Viewer.pick` at 62 points over the canvas, on the static test page with the
same meshes. With `TopologyTesselator`:

| Model | Shapes | Quality | Triangles | MB | STEP reading | Server | First paint, cold | First paint, warm | Pick, median | Pick, slowest |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| as1-oc-214 | 1 | 1 | 4,784 | 0.2 | 38 ms | 20 ms | 489 ms | 322 ms | 0.3 ms | 3.2 ms |
| KR600_R2830-4 | 1 | 1 | 58,353 | 2.9 | 2,117 ms | 237 ms | 480 ms | 234 ms | 1.0 ms | 7.3 ms |
| RC_Buggy_2_front_suspension | 1 | 1 | 292,614 | 12.3 | 5,169 ms | 479 ms | 707 ms | 236 ms | 0.6 ms | 5.3 ms |
| RC_Buggy_2_front_suspension | 1 | 0.5 | 693,342 | 24.7 | 5,186 ms | 722 ms | 1,351 ms | 335 ms | 0.2 ms | 6.3 ms |
| RC_Buggy_2_front_suspension | 1 | 0.25 | 2,006,954 | 62.3 | 5,156 ms | 1,653 ms | 2,206 ms | 347 ms | 0.4 ms | 5.2 ms |
| KR600_R2830-4, by part | 3,490 | 1 | 267,862 | 13.3 | 2,285 ms | 1,641 ms | 3,897 ms | 2,215 ms | 3.1 ms | 10.3 ms |
| RC_Buggy_2_front_suspension, by part | 684 | 1 | 506,362 | 19.2 | 5,294 ms | 1,753 ms | 2,504 ms | 649 ms | 0.5 ms | 4.2 ms |
| RC_Buggy_2_front_suspension, SwiftShader | 1 | 0.5 | 693,342 | 24.7 | 5,194 ms | 756 ms | 1,021 ms | 433 ms | 29.3 ms | 64.8 ms |

- The pick is within a frame on the GPU, whatever the size: it draws a
  13 × 13 window and reads 169 pixels. On SwiftShader it is not (65 ms).
- Once meshed, the first paint barely grows with the triangles: 0.23 s to
  0.35 s from 5,000 to 2 million. The bytes come from the same machine here;
  over a network, 62 MB is what a large model waits for (Q8).
- Parts cost more than triangles. 3,490 parts as shapes of their own take
  2.2 s to show warm, ten times the same triangles as one shape: a request
  per part (six at a time, since thousands at once exhausted Chromium,
  `net::ERR_INSUFFICIENT_RESOURCES`, which the measurement found), and a mesh,
  a line set, a point set and their pick objects per part. One buffer for all
  the parts (Q8) would remove the requests.

What the measurement found on the way:

- pythonocc's `triangulation.MapNormalArray().Array1()` returns a reference
  into an array that Python frees at once: the chained call reads freed
  memory, and crashed on a box. The handle has to be kept in a variable. This
  is a lifetime bug of pythonocc-core's wrappers, worth fixing there.
- A **mirrored** location (`gp_Trsf.IsNegative()`, which STEP
  assemblies can hold) turns the triangles inside out. The Python path swaps their
  winding back, and the tests cover it. FR-16 now says so.

---

## Appendix A. Evidence

- `src/Tesselator/ShapeTesselator.cpp`, pythonocc-core:
  - faces are collected with `TopExp_Explorer`, which does not deduplicate;
  - faces with no triangles are skipped;
  - `JoinPrimitives` ends with `face_list.clear(); face_list.shrink_to_fit();`;
  - `ComputeEdges` iterates `MapShapesAndAncestors` and skips free edges
    (`if (face_list_for_edge.IsEmpty()) continue;`);
  - no vertices are exported.
- `src/Display/WebGl/threejs_renderer.py`:
  - `THREEJS_VERSION = "0.186.1"`, loaded from unpkg through an importmap;
  - non-indexed `BufferGeometry` JSON per shape;
  - clicks colour the hit mesh and only `console.log` it.
- `src/Display/WebGl/jupyter_renderer.py`:
  - picking by `Picker(event="dblclick")`;
  - `id_clicked = obj.name`, a uuid4 per mesh;
  - face picking only with `topo_level="Face"`, one mesh per face.
- `src/Extend/TopologyUtils.py`: `TopologyExplorer(ignore_orientation=True)`
  returns sub-shapes in `TopTools_IndexedMapOfShape` order.
- `src/Extend/DataExchange.py`: `read_step_file_with_names_colors` returns
  `dict[TopoDS_Shape, [name, Quantity_Color]]`. The shapes are located copies.
- Blitnoï:
  - `python/blitnoi/ext/image_annotator.py` is the Tier 2 pattern: inline JS,
    `_widgets._register(..., "json_value")`, the media store for large data,
    and `_blitnoi.bidi_component`;
  - `docs/specs/extensions_policy.md`, Tier 2;
  - `docs/specs/speci_issue_875.md`, §7.1 and C-2.

## Appendix B. Glossary

- **B-rep**: boundary representation. A solid is described by its faces,
  edges and vertices, with their geometry.
- **Sub-shape**: a face, an edge or a vertex of a shape.
- **Deflection**: the largest distance between a surface or a curve and the
  triangles or segments that approximate it.
- **Fingerprint**: the hash that tells whether two runs show the same model
  (FR-10).

## Appendix C. Mesh format (version 1)

One little-endian buffer per shape:

```
magic        4 bytes   "OCV1"
header_len   uint32    length of the JSON header, in bytes
header       JSON      {"faces": F, "triangles": T, "nodes": N,
                        "edges": E, "edge_nodes": M, "vertices": V,
                        "bbox": [xmin, ymin, zmin, xmax, ymax, zmax]}
padding      to a multiple of 4 bytes
positions    float32 × 3N
normals      float32 × 3N
indices      uint32  × 3T
face_ranges  uint32  × 2F      (first triangle, triangle count)
edge_nodes   float32 × 3M
edge_ranges  uint32  × 2E      (first node, node count); an edge of k nodes
                               has k − 1 segments
vertices     float32 × 3V
```

Face `i`, edge `i` and vertex `i` are the sub-shapes of index `i` in FR-9.
A node belongs to one face, since each face has its own normals, and an edge
node to one edge: the viewer gives each node the index of its face or edge
for picking (FR-19).
Names, colors and the shape index are not in the buffer: they come with the
element's JSON data, so that one mesh serves a shape whatever its color.
