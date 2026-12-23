# Annotating images

`bn.ext.image_annotator` is a Blitnoï extension
([specification](specs/speci_issue_875.md)): an image on which the viewer
draws, moves, reshapes, labels and deletes boxes, polygons, lines and
points. This guide builds an app that corrects a detector's predictions,
image after image, and saves them for training.

## Correcting model predictions

The app below reads the images of a folder, runs a detector on the current
one, lets a person correct the boxes, saves them as COCO and YOLO files, and
moves to the next image.

```python
from pathlib import Path

import json
import blitnoi as bn
from PIL import Image

FOLDER = Path("frames")
LABELS = {"car": "blue", "person": "red", "bike": None}  # None: a theme color
images = sorted(FOLDER.glob("*.jpg"))

index = bn.session_state.setdefault("index", 0)
path = images[index]
image = Image.open(path)


@bn.cache_data
def predictions(path: str) -> list[dict]:
    """The detector's boxes, as annotations in the image's pixels."""
    return [
        {"type": "box", "bbox": [x, y, w, h], "label": label, "meta": {"score": score}}
        for label, (x, y, w, h), score in detector(path)
    ]


state = bn.ext.image_annotator(
    f"{path.name} ({index + 1} of {len(images)})",
    image,
    predictions(str(path)),
    labels=LABELS,
    shape_types=["box", "polygon"],
    key=f"annotations-{path.name}",
)

left, right = bn.columns(2)
if left.button("Save and next", type="primary"):
    for folder in ("coco", "labels"):
        Path(folder).mkdir(exist_ok=True)
    Path("coco", f"{path.stem}.json").write_text(
        json.dumps(bn.ext.to_coco(state, image_id=index))
    )
    Path("labels", f"{path.stem}.txt").write_text("\n".join(bn.ext.to_yolo(state)))
    bn.session_state.index = min(index + 1, len(images) - 1)
    bn.rerun()
if right.button("Previous") and index:
    bn.session_state.index = index - 1
    bn.rerun()
```

What happens:

- **Coordinates are the image's own pixels**, whatever size it is shown at
  and however far it is zoomed: the origin is the top-left corner of the
  top-left pixel, x grows to the right and y down, and values have two
  decimals. A box is `points: [[x1, y1], [x2, y2]]` and `bbox: [x, y, w, h]`.
- **The value is the model's output**, and each annotation keeps its `id`
  and `meta`, here the score, through every edit. Shapes the viewer draws
  get an `id` of their own and `meta: None`.
- **The key names the image.** While the image stays, the viewer's edits
  stay, even if the script passes a new `value`. A new image, here the next
  file, starts again from its predictions. To load new shapes for the same
  image, such as a second model's, assign `st.session_state[key] = [...]`
  before the call: the browser replaces its shapes, and its undo history
  goes with them.
- **Each completed edit reruns the app once**: a shape finished, a move or a
  resize released, a relabel, a deletion, an undo. `on_change` runs before
  the rerun.
- **Undo retains the latest 100 edits**, bounding the memory used by long
  annotation sessions. Loading a new revision clears that history and
  cancels any unfinished drag or keyboard move.
- **The conversions** are pure functions. `to_coco` gives boxes, polygons
  (`segmentation`, `bbox`, `area`) and points (`keypoints`); COCO has no
  lines, which it leaves out with a warning. `to_yolo` gives boxes and
  polygons, normalized; points and lines are left out, with a warning. Both
  take the classes in the order of the widget's labels, unless given, and
  refuse a shape whose label is not one of them. `from_coco` and
  `from_yolo` go the other way, for `value`.

### Sending edits only on "Save"

In a form, edits stay in the browser, undo included, until the form is
submitted. With `clear_on_submit=True`, the run sees what was submitted, and
the widget then goes back to its `value`:

```python
with bn.form("review", clear_on_submit=True):
    state = bn.ext.image_annotator("Frame", image, predictions, key="frame")
    if bn.form_submit_button("Save"):
        save(state.annotations)
```

A widget in a form takes no `on_change`, as Streamlit's widgets in forms.

### Showing annotations only

`disabled=True` shows the shapes and their labels: the viewer can select,
zoom and pan, but not change them.

```python
bn.ext.image_annotator("Ground truth", image, truth, disabled=True)
```

### Testing

```python
from blitnoi.testing.v1 import AppTest

at = AppTest.from_file("app.py").run()
annotator = at.get("image_annotator")[0]
annotator.set_value([{"type": "box", "bbox": [10, 20, 30, 40], "label": "car"}]).run()
assert annotator.value.annotations[0]["bbox"] == [10, 20, 30, 40]
```

## Keyboard shortcuts

They act while the drawing area has focus, so they never reach the rest of
the app. The toolbar's `?` button shows them too.

| Key | Action |
|---|---|
| `V` | Select tool |
| `B`, `P`, `L`, `K` | Box, polygon, line and point tools, those `shape_types` allows |
| `1` … `9` | Set the active label, and relabel the selected shape |
| `Tab`, `Shift+Tab` | Select the next or previous shape; past the last, focus leaves the widget |
| Arrow keys | Move the selected shape by 1 pixel of the image, 10 with `Shift`; with a drawing tool, move the crosshair |
| `Enter` | With a drawing tool, place a point, a corner or a vertex at the crosshair; twice in the same place, finish a polygon or a line |
| `Delete`, `Backspace` | Delete the selected shape |
| `Escape` | Cancel the shape being drawn, or deselect |
| `Ctrl/⌘+Z`, `Ctrl/⌘+Shift+Z` | Undo and redo |
| `+`, `-`, `0` | Zoom in, zoom out, and fit the image |
| `?` | Show or hide the shortcuts |

With a pointer: drag from corner to corner for a box, or click one corner
and then the other; click each vertex of a polygon, then its first vertex,
`Enter` or a double click; click each point of a line, then `Enter` or a
double click. In the select tool, drag a shape to move it and a handle to
reshape it; `Alt`-click (`Option`-click) an edge to add a vertex, or a
vertex to remove it. `Ctrl/⌘` and the wheel, or a pinch, zoom; the plain
wheel scrolls the page. Drag with the space bar held, with the middle
button, or with two fingers to pan. The zoom goes from the whole image to
32 screen pixels per pixel of the image.

## Accessibility

- The drawing area is an application named by the widget's label, and
  described by its `help` and by how to use the keyboard.
- Every operation has a keyboard way: tools, labels, selection, moving,
  deleting, undoing and zooming have their keys, and a crosshair moved with
  the arrow keys places points, corners and vertices with `Enter`.
- A list of the shapes, such as "car, box, x 120, y 40, width 60, height
  30", is always exposed to screen readers, and shown with the toolbar's
  "Shapes" button; choosing an entry selects the shape, and `Delete`
  deletes it.
- Each change is announced, such as "Box 'car' created" or "Polygon 3
  deleted".
- Labels are written next to their shapes, so that colors are never the
  only way to tell them apart; the colors are the theme's.

The limits: annotating is a visual task. Everything can be done without a
pointer, but a person who cannot see the image cannot judge where an
object is in it; the widget does not describe the image's content. The
widget was checked with automated browser tests; it has not yet been tried
with NVDA, JAWS or VoiceOver.
