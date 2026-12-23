# The 3D viewer

`bn.ext.occ_viewer` is a Blitnoï extension
([specification](specs/occ_viewer.md)): pythonocc-core shapes in 3D, whose
faces, edges and vertices the viewer clicks, and which the app gets back as
the sub-shapes themselves. This guide builds an app that inspects a STEP
assembly, then one that shows what a design check found, and says what the
viewer costs and where it stops.

## Installing

pythonocc-core is published on conda-forge. Blitnoï installs with pip in the
same environment:

```bash
conda create -n cad -c conda-forge python=3.12 pythonocc-core
conda activate cad
pip install blitnoi
```

`import blitnoi` does not import pythonocc: an app that never calls the
viewer runs without it, and a call without it raises
`occ-viewer-no-pythonocc`, whose message says how to install it.

## Inspecting an assembly

```python
from OCC.Core.BRepGProp import brepgprop
from OCC.Core.GProp import GProp_GProps
from OCC.Extend.DataExchange import read_step_file_with_names_colors

import blitnoi as bn


@bn.cache_resource
def parts(path):
    # The same shapes on every run: the viewer meshes them once.
    return read_step_file_with_names_colors(path)


selection = bn.ext.occ_viewer(
    "Bracket",
    parts("bracket.step"),  # shape -> [name, color]: each part in its color
    selectable=("face", "edge"),
    key="bracket",
    height=560,
)

for item in selection.items:
    props = GProp_GProps()
    if item.kind == "face":
        brepgprop.SurfaceProperties(item.resolve(), props)  # a TopoDS_Face
        bn.write(f"Face {item.index} of {item.name}: {props.Mass():.1f} mm²")
    else:
        brepgprop.LinearProperties(item.resolve(), props)  # a TopoDS_Edge
        bn.write(f"Edge {item.index} of {item.name}: {props.Mass():.1f} mm")

if selection.event and selection.event.item:
    bn.caption(f"Clicked at {selection.event.point}, normal {selection.event.normal}")
```

[`occ_viewer_inspect.py`](../examples/bn-ext/occ_viewer_inspect.py) is this
app, with an upload of a STEP file and a mesh quality to choose.

### The shapes

`shapes` takes:

- a `TopoDS_Shape`;
- a list of `TopoDS_Shape` and `bn.ext.OccShape`;
- the dict `read_step_file_with_names_colors` returns, in its order.

`bn.ext.OccShape(shape, name=None, color=None, transparency=0.0,
edge_color=None, selectable=True)` says how a shape shows. `color` is a
`Quantity_Color`, a CSS color or an RGB tuple of floats in [0, 1]; without
one, the shape takes the theme's neutral surface color. `selectable=False`
shows a fixture or a context part that cannot be picked.

### The ids

Every face, edge and vertex has an id of three parts: `shape`, the shape's
place in `shapes`; `kind`, `"face"`, `"edge"` or `"vertex"`; and `index`, its
index in `TopologyExplorer(shape)` order, which is `TopExp::MapShapes`
order, from 0. An edge two faces share is one edge.

The order is OCCT's, and depends only on the shape: the same id means the
same sub-shape on every run, and `item.resolve()` gives it back, a
`TopoDS_Face`, a `TopoDS_Edge` or a `TopoDS_Vertex`, from the shapes of the
run that returned the item. An id saved with a file means the same thing
the next time the same file is read, as long as the file has not changed.

In JSON, an id is `{"shape": 0, "kind": "face", "index": 12}`; an `OccItem`
gives it with `to_dict()`.

### Picking

- A click selects the item under the pointer. Shift + click and
  Ctrl + click add it or remove it; a click on the background, or Esc,
  clears.
- Within 6 pixels of the pointer, a vertex comes before an edge, and an
  edge before a face, whichever face is in front: the edge two faces share
  is easy to click. Hidden edges and vertices cannot be picked.
- `selectable` says which kinds can be picked; the vertices show only when
  they can (`show_vertices=True` shows them always). `selection_mode="single"`
  keeps one item at most.
- A drag of more than 3 pixels orbits: it does not select.
- `disabled=True` shows the model, which orbits, pans and zooms, but
  cannot be picked.

The view orbits with the left button, pans with the right button or
Shift + left, and zooms with the wheel, toward the pointer. Its toolbar fits
the model, gives the six standard views and an isometric one, and switches
between perspective and orthographic projection. A view of the toolbar is
reached by a quick turn, about a quarter to half a second: around the
vertical axis and a tilt at once, while the view moves and zooms to frame
the model. A drag or the wheel stops it where it is, and a user who
prefers reduced motion jumps to the view. The camera stays across
reruns while the model does, and the colors follow the theme, light or
dark.

Three aids, off by default, help to read the model:

- `show_trihedron=True` draws the X, Y and Z axes, in red, green and blue,
  in the bottom left corner; they turn as the camera turns.
- `show_grid=True` lays a grid on the plane under the model, Z being up, a
  little below its lowest point. The step, 1, 2 or 5 times a power of ten
  so that about twenty cells span the model, shows in the bottom right
  corner, in the model's units; every tenth line is stronger.
- `show_shadows=True` casts the shapes' shadows on that plane, from a light
  above, to the left and to the back, so that they fall where the
  isometric view sees them. They show with or without the grid; the
  shapes do not shade one another. The shadows draw the model once more
  per frame, which a model of millions of triangles feels.

The grid and the shadows cannot be picked: a click on them is a click on
the background.

### The state and the events

`bn.ext.occ_viewer` returns an `OccViewerState`, a read-only dict also read
by attribute:

- `items`: the selection, `OccItem`s in the order of selection, and
  `faces()`, `edges()` and `vertices()`;
- `event`: the select event of this run, or None: `action` (`"replace"`,
  `"add"`, `"remove"` or `"clear"`), `item` (None for a click on the
  background), the 3D `point` clicked, in the model's coordinates, and, for
  a face, its `normal` there;
- `fingerprint`: a hash of the meshes and of their order.

Each change of the selection reruns the app once. `on_change` runs first,
then `on_select`, both with `args` and `kwargs`; `on_select` reads the event
as `st.session_state[key].event`. The event lasts the run it causes.

In `st.form`, the selection waits for the submission, and sends no event:
components send no trigger from a form.

## Showing what a check found

The app selects items itself with `value=[...]`, or with
`st.session_state[key] = [...]` before the call, which replaces what the
viewer had selected:

```python
from OCC.Core.BRepAdaptor import BRepAdaptor_Surface
from OCC.Core.GeomAbs import GeomAbs_Cylinder
from OCC.Extend.TopologyUtils import TopologyExplorer

plate = part()  # kept with st.cache_resource
smallest = bn.slider("Smallest drill (mm)", 2.0, 8.0, 4.0, step=0.5)
if bn.button("Highlight the holes that are too thin"):
    too_thin = []
    for index, face in enumerate(TopologyExplorer(plate).faces()):
        surface = BRepAdaptor_Surface(face)
        if (
            surface.GetType() == GeomAbs_Cylinder
            and 2 * surface.Cylinder().Radius() < smallest
        ):
            too_thin.append({"shape": 0, "kind": "face", "index": index})
    bn.session_state.plate = too_thin

state = bn.ext.occ_viewer("Plate", plate, selectable="face", key="plate")
```

The index of `enumerate(TopologyExplorer(plate).faces())` is the viewer's
index: the ids the app computes are the ones the viewer shows.
[`occ_viewer_check.py`](../examples/bn-ext/occ_viewer_check.py) is this
app, with a click that says whether a face passes.

Ids the model does not have are dropped, with a warning in the app.

## Keeping the shapes, and the mesh

The viewer meshes each shape with OCCT, as `ShapeTesselator` does, and
keeps the mesh in the process, by shape and `mesh_quality`. A rerun that
shows the same shapes does not mesh again, and a session that opens the
same model takes the meshes already made.

The same shapes are the same objects. A script that reads its STEP file on
every run gets new shapes each time, and meshes them each time: keep the
shapes with `st.cache_resource`, as above. Reading a large STEP file takes
longer than meshing it.

- `mesh_quality` scales the deflection, 2% of the model's largest side by
  default: 0.5 is finer, 2 is coarser.
- `blitnoi.occviewer.meshCacheBytes` bounds the cache, 256 MiB by default,
  the least recently used meshes going first.
- `blitnoi.occviewer.maxTriangles` refuses a larger model, 5 million
  triangles by default; the error names the count and the option.

```toml
# .streamlit/config.toml
[blitnoi.occviewer]
meshCacheBytes = 1073741824   # 1 GiB
maxTriangles = 10000000
```

pythonocc-core's `TopologyTesselator` reads the mesh in C++, and releases
the GIL while OCCT meshes, so that the other sessions keep running. A
pythonocc-core without it, 8.0.1 and older, takes a Python path that gives
the same bytes, more slowly; the server logs once, at `info`, that it does.

## Performance

Measured on 2026-10-08 with [`bench/bench_occ_viewer.py`](../bench/bench_occ_viewer.py),
pythonocc-core with `TopologyTesselator`, OCCT 8.0.1, Python 3.11, and
Chromium on an NVIDIA RTX 5070 Ti. The STEP files are pythonocc-demos'.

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

- **STEP reading** is pythonocc-core's, once per file with
  `st.cache_resource`; for a large file, it is usually the longest step.
- **Server** is the `occ_viewer` call that meshes the model: OCCT's meshing,
  most of it, then the reading of the mesh and its bytes.
- **First paint** runs from the navigation to the frame that shows the
  model, in a new page: cold, the run meshes; warm, a new session takes the
  meshes the process keeps. A model of 2 million triangles, 62 MB, shows in
  0.35 s once meshed.
- **Pick** draws the ids of a 13 × 13 pixel window around the pointer and
  reads them back: a millisecond or less in the median, 3 ms with thousands
  of parts, and within a frame (16.7 ms) at worst. With the software renderer
  of a machine without a GPU, SwiftShader, it takes 30 to 65 ms.
- **By part**, each part of the file is a shape of its own, with its name and
  color: thousands of parts cost more than their triangles, a request and a few
  objects each. 3,490 parts take 2.2 s to show warm, where the same file as one
  shape, with fewer triangles, takes 0.23 s. Show an assembly as one compound
  when the parts' names and colors do not matter.

## Testing

AppTest finds the viewer with `at.get("occ_viewer")`:

```python
from blitnoi.testing.v1 import AppTest

at = AppTest.from_file("app.py").run()
viewer = at.get("occ_viewer")[0]
viewer.click({"shape": 0, "kind": "face", "index": 5}, point=[5, 10, 30]).run()
assert at.session_state.bracket.items[0].index == 5

viewer = at.get("occ_viewer")[0]
viewer.click({"shape": 0, "kind": "edge", "index": 2}, add=True).run()  # Shift + click
viewer = at.get("occ_viewer")[0]
viewer.click(None).run()  # the background
```

`click(item, add=False, point=None, normal=None)` sends what a browser
sends for a click, the selection and its event; `set_value(items)` sends a
selection alone. `value` is the state the script reads, and `shapes` what
the browser receives: the names, colors and mesh URLs.

## Limits

- Picking needs a pointer: a keyboard user can orbit with the toolbar's
  views, clear with Esc, and hears the selection, but cannot pick an item.
- The viewer shows the shapes it is given; it does not read files. STEP,
  IGES and BREP files are read by pythonocc-core.
- The mesh is sent whole, about 30 to 50 bytes per triangle, normals included,
  once per page; the browser keeps it by content. A model of millions of
  triangles is tens of megabytes on the network.
- Ids follow OCCT's order of the shape the app gives: a boolean operation,
  a healing or another version of the file renumbers them.
- WebGL 2 is needed, which every current browser has.

## The mesh format

Each shape's mesh is one little-endian buffer, which the media store serves
as `application/octet-stream`:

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
edge_ranges  uint32  × 2E      (first node, node count)
vertices     float32 × 3V
```

Face `i`, edge `i` and vertex `i` are the sub-shapes of index `i` above. A
node belongs to one face, and an edge node to one edge: the viewer gives
each node the index of its face or edge for picking. A face that does not
triangulate has an empty range, and keeps its index; an edge of k nodes has
k − 1 segments, and a degenerated edge none. Reversed faces, and faces under
a mirroring location, have their winding swapped, so that front faces face
out. Names, colors and the shape's place are not in the buffer, so that one
mesh serves a shape whatever its color.

Another source of meshes, another CAD kernel or a mesh file, can feed the
viewer's bundle with buffers in this format: `parseMesh` and `Viewer` are
the named exports of `python/blitnoi/ext/_occ_viewer/viewer.js`, which its
static test page uses.
