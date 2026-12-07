# Functional specification: annotating images with boxes, polygons, lines and points

| | |
|---|---|
| Source request | [streamlit/streamlit#875](https://github.com/streamlit/streamlit/issues/875), "Native component to draw lines, bounding boxes, polygons, and keypoints" |
| Related requests | [#298](https://github.com/streamlit/streamlit/issues/298) (click coordinates on `st.image`), [#8760](https://github.com/streamlit/streamlit/issues/8760) (`st.plotly_chart` `on_select` returns nothing for `imshow` and heatmaps) |
| Status | **Delivered** ([Extensions](../extensions/image-annotation.md), [guide](../image-annotation.md)): step 1 of §7.3 on 2026-09-16, steps 2 to 6 on 2026-09-18, but for the standalone package of option B, which §9, Q2 leaves to the project. §10 records how the delivery reads the open points |
| Date | 2026-09-12 |
| Baseline | Streamlit 1.68.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | Streamlit 1.63.0, where the behavior this document reports and the evidence in it were checked |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |

---

## 1. Summary

App developers want to show an image and let the viewer **draw, edit and
label shapes on it**: bounding boxes, polygons, lines and points (keypoints).
The shapes come back to Python as coordinates in the image's own pixels.
The main use is building and correcting computer-vision datasets: the app
loads a model's predictions, a person fixes them, and the app saves the
result. Streamlit 1.63 has nothing for this. The community component that
filled the gap, `streamlit-drawable-canvas`, is archived and does not import
on current Streamlit.

Blitnoï adds one widget, `bn.ext.image_annotator`, in the Blitnoï-only
`blitnoi.ext` namespace (extensions policy, A-2). It
takes an image, optional existing annotations, a set of labels and the
shape types allowed. It returns the current annotations. It follows
Streamlit's widget conventions: `key`, `on_change`, session state, forms,
`disabled`, width, height and theme. It is a Tier 2 extension (policy §5): a
components v2 component shipped inside Blitnoï, so it needs no change to
Streamlit's frontend. Nothing is loaded, registered or served for scripts
that do not call it (P-2).

---

## 2. Understanding the need

### 2.1 Demand signals

- 137 reactions on the opening post (128 👍) as of 2026-09-12. The issue is
  labeled `type:enhancement`, `area:widgets` and `type:possible-component`.
- **The original need is human-in-the-loop correction** (avn3r-dn,
  2019-12-19): "the input is the model bounding boxes, then we can easily go
  over every box and fix any issues." The post asks for three things:
  drawing on images; lines, boxes, polygons and keypoints; and
  "coordinates based on image location clicks based on image dimensions".
  The goal is to make Streamlit serve "both a platform for creating the
  Datasets and later visualizing how these datasets are doing".
- **Maintainers first pointed to components.** tvst (2019-12-25) suggested
  either a library that draws markers on NumPy arrays or a plug-in once
  components existed. randyzwitch closed the issue in 2021 because
  `streamlit-drawable-canvas` existed.
- **Maintainers then reopened it for a native widget.** jrieke
  (2024-07-23, the most endorsed comment with 81 reactions): "the
  drawable-canvas component is unmaintained now and we'd also love to have
  this as a native component." As of 2026-09-12, nothing has shipped.
- **Polygons are the gap most often named.** andfanilo, the author of
  `streamlit-drawable-canvas` (2020-09-12), said his component covers the
  request "aside for polygon". ternaus (2020-09-22, 5 reactions) wants to
  build "my own customized data labeling tool", "except the situation with
  polygons".
- **The workaround has died.** mattkoch614 (2025-05-03) found
  `streamlit-drawable-canvas` "archived and no longer maintained".
  Other comments: chuong98 (2024-09-11, 34 reactions: "a must-have
  component"), macsunmood (2025-12-29, 13 reactions), xcao38 (2025-08-06,
  6 reactions, asking for an ETA).
- **Configuring zones on an image is a second use.** fn-hide (2025-05-21)
  needs it "for annotating or add configuration into an image": drawing
  regions or lines that a downstream process uses.
- **Related #298** (23 reactions, open since 2019) asks for the x, y
  coordinates of a click on `st.image`. Commenters want drill-down, and
  filtering a table by clicking an image. blackary answered with the
  `streamlit-image-coordinates` component. jrieke (2024-10-22) suggested
  Plotly `imshow` with selections instead. Related #8760 (22 reactions,
  labeled `upstream`) reports that this suggestion does not work: `on_select`
  returns nothing for `imshow` and heatmaps.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **ML engineer building a dataset** | Label images with boxes, polygons or keypoints and a class per shape, quickly and with the keyboard, and export to COCO or YOLO. |
| **Data scientist reviewing a model** (human in the loop) | Load the model's predictions as editable shapes; move, resize, relabel or delete the wrong ones; add the missed ones; save the corrected set. |
| **Domain expert** (inspector, radiologist, agronomist) | Mark a region of interest or measure a distance on an image, without learning a labeling tool. |
| **Computer-vision engineer configuring a system** | Draw counting lines and polygon zones on a camera frame, and get their coordinates for the pipeline. |
| **App developer** | One maintained widget that behaves like the others (`key`, `on_change`, session state, forms, theme), instead of an archived third-party component. |

### 2.3 Needs derived from the discussion

- **N1. Draw four shape types on an image:** axis-aligned bounding boxes,
  polygons, lines (polylines) and points (keypoints).
- **N2. Coordinates in image pixels.** Results are in the pixel space of the
  source image, whatever size the image is displayed at (opening post,
  item 3). The developer must not rescale by hand.
- **N3. Start from existing shapes and edit them.** Load annotations, for
  example a model's predictions; move, resize, reshape, relabel and delete
  them. This is the core of the opening post.
- **N4. A label per shape**, chosen from a set the developer gives, with a
  color per label.
- **N5. Round trip and export.** What comes out can go back in unchanged,
  and converts simply to the usual dataset formats (COCO, YOLO).
- **N6. Precision and speed.** Zoom and pan for small objects, keyboard
  shortcuts, and nudging with the arrow keys, because labeling is repetitive
  work.
- **N7. Maintained and native in feel.** jrieke's reason for reopening the
  issue is that the component people rely on is unmaintained. The widget
  must follow the app's theme and Streamlit's widget conventions.
- **N8. A read-only mode** to show annotations (ground truth or
  predictions) on an image with their labels. This is tvst's first
  suggestion, and also the "visualizing how these datasets are doing" half
  of the opening post.

Interpretations considered and **rejected**:

- **A general drawing canvas** (freehand strokes, signatures, sketches that
  return a raster image), which `streamlit-drawable-canvas` also offers.
  That is a different need: its output is pixels, not labeled geometry.
  Nobody in the issue asks for it.
- **Adding click or selection events to `st.image`** (#298). `st.image` is
  rendered by Streamlit's frontend, whose `ImageList` has no event handler.
  Adding one would take a Tier 3 patch of the bundle and new proto fields
  (policy §5), for a click point that is only a small part of N1–N5.
- **Plotly's drawing tools.** Plotly.js, bundled in Streamlit's frontend,
  can draw rectangles and closed paths (`drawrect`, `drawclosedpath`). But
  `st.plotly_chart` only sends selections and clicks back to Python, not
  drawn shapes (§2.4). Plotly selections are also transient ranges, not
  persistent labeled shapes.
- **A full labeling platform** (projects, task queues, several annotators,
  dataset storage, review workflows). That is Label Studio's or CVAT's job.
  The app builds these around the widget with Python.
- **Pixel masks painted with a brush** (semantic segmentation). Polygons
  cover instance segmentation for most uses. Masks need raster tooling and
  are left to §9, Q3.

### 2.4 What Streamlit 1.63 does today

Verified in the installed Streamlit 1.63.0 sources
(`.venv/lib/python3.13/site-packages/streamlit`) and in the frontend bundle
Blitnoï serves (`frontend/build/static/js/`):

| Feature | What it offers | Why it does not meet the need |
|---|---|---|
| `st.image` | Displays images, with a caption and a link. | No events of any kind: its signature has no `on_select` or `on_click`, and it returns a `DeltaGenerator`. |
| `st.plotly_chart(on_select=..., selection_mode="box" \| "lasso")` | Returns `selection.box` as `{xref, yref, x: [x0, x1], y: [y0, y1]}` and `selection.lasso` as point lists, in data coordinates. | A selection is transient: one gesture, no label, and it cannot be edited or deleted. It selects data points, and returns nothing for `imshow` and heatmaps (#8760). The frontend's `PlotlyChart` only wires `onSelected`, `onClick` and `onDeselect` to the widget: shapes drawn with Plotly's `drawrect` or `drawclosedpath` never reach Python. |
| Vega-Lite interval selections (`st.altair_chart`, `st.vega_lite_chart` with `on_select`) | One rectangle as data ranges. | One shape at a time, rectangles only, no labels, no editing. |
| `st.camera_input`, `st.file_uploader` | Get an image into the app. | Input only. |
| Custom components v1 and v2 | Any UI a developer writes. | This is what the community uses (below). Nothing is maintained by Streamlit. |

Third-party components people use today, and their reported limitations:

| Component | What it does | Reported limitations |
|---|---|---|
| `streamlit-drawable-canvas` (andfanilo) | A Fabric.js canvas: freehand, line, rectangle, circle, polygon, point and transform modes, over a background image. Returns the Fabric.js JSON and the RGBA pixels. | Archived by its owner on 2025-03-01. It fails at import on Streamlit ≥ 1.40 with `AttributeError: module 'streamlit.elements.image' has no attribute 'image_to_url'`: the function moved to `streamlit.elements.lib.image_utils`, where it still is in 1.63. Users switch to forks such as `streamlit-drawable-canvas-fix`. Shapes come back as Fabric.js objects in canvas coordinates, without labels. |
| `streamlit-image-annotation` (hirune924) | Separate components for classification, detection (boxes), points and segmentation. Detection returns `[{'bbox': [x, y, w, h], 'label_id': ..., 'label': ...}]`. | One component per task, and no line type. Maintained by one person. |
| `streamlit-image-coordinates` (blackary, a Streamlit engineer) | Returns the x, y of a click on an image. | Points only, no shapes, no editing (the answer to #298). |
| `streamlit-labelstudio` and its forks | Embed the Label Studio Frontend. | The standalone Label Studio Frontend is deprecated upstream. Heavy, and its configuration is Label Studio's XML, not a Python API. |
| `streamlit-cropper` | One rectangle to crop an image. | A single box, no labels. |

---

## 3. Goals and non-goals

### Goals

- **G1.** Let viewers draw, edit, label and delete boxes, polygons, lines
  and points on an image, and return them to Python in image pixel
  coordinates.
- **G2.** Accept existing annotations as the starting value, and make the
  output valid input (round trip).
- **G3.** Behave like a Streamlit widget: `key`, `on_change`, `args`,
  `kwargs`, session state, forms, `disabled`, `help`, labels, width, height
  and theme.
- **G4.** Be efficient to operate with keyboard and pointer, with zoom and
  pan.
- **G5.** Keep every valid Streamlit 1.63 script behaving and rendering
  exactly as on Streamlit.

### Non-goals

- A freehand drawing or signature canvas that returns pixels.
- Brush masks and pixel-level segmentation (§9, Q3).
- Rotated boxes, circles and ellipses (§9, Q5).
- Keypoint skeletons, meaning named joints connected in a template, as in
  COCO person keypoints (§9, Q4). Individual labeled points are in scope.
- Video annotation, object tracking across frames, and navigation between
  images inside the widget. The app changes the image between reruns.
- Model-assisted tools inside the widget (click-to-segment, auto-suggest).
  The app runs the model in Python and passes its output as the value.
- Project management, several annotators, storage of datasets.

---

## 4. Functional requirements

### 4.1 API surface

**FR-1.** Blitnoï adds the function `image_annotator` in a new module,
`blitnoi.ext`, reached as `bn.ext.image_annotator` with `import blitnoi as bn`
(policy A-2). It is **not** added to the top-level `blitnoi` namespace (C-1).
Its docstring marks it as a "Blitnoï extension" (A-6).

```python
def image_annotator(
    label: str,
    image: ImageLike,
    value: Sequence[Mapping[str, Any]] | None = None,
    *,
    labels: Sequence[str] | Mapping[str, str | None] | None = None,
    shape_types: Sequence[ShapeType] | ShapeType = ("box", "polygon", "line", "point"),
    key: str | int | None = None,
    help: str | None = None,
    on_change: WidgetCallback | None = None,
    args: WidgetArgs | None = None,
    kwargs: WidgetKwargs | None = None,
    disabled: bool = False,
    label_visibility: Literal["visible", "hidden", "collapsed"] = "visible",
    width: int | Literal["stretch", "content"] = "stretch",
    height: int | Literal["content"] = "content",
    channels: Literal["RGB", "BGR"] = "RGB",
) -> ImageAnnotationState: ...


ShapeType = Literal["box", "polygon", "line", "point"]
```

- `image`: one image, of the kinds `st.image` accepts: a NumPy array, a
  PIL image, `bytes` or `BytesIO`, a path, or a URL. A list of images is
  rejected (FR-23). SVG is rejected, because it has no intrinsic pixel grid
  for the coordinates.
- `channels` works as in `st.image`, for OpenCV's BGR arrays.
- The widget is placed like any command: in the main area, or inside
  `with` blocks for columns, containers, the sidebar, tabs, expanders,
  dialogs, fragments and forms.

```python
import blitnoi as bn

img = load_frame()
preds = model(img)  # [{"type": "box", "label": "car", "bbox": [x, y, w, h]}, ...]

state = bn.ext.image_annotator(
    "Correct the detections",
    img,
    value=preds,
    labels={"car": "blue", "person": "red", "bike": None},
    shape_types=["box", "polygon"],
    key=f"ann-{image_id}",
)
if bn.button("Save"):
    save(bn.ext.to_coco(state, image_id=image_id))
```

### 4.2 Coordinate system

**FR-2.** All coordinates are in the **pixel space of the source image**:

- The origin is the top-left corner of the top-left pixel. x grows to the
  right and y grows down. The pixel `(i, j)` covers
  `[i, i+1) × [j, j+1)`, so its center is `(i + 0.5, j + 0.5)`.
- The unit is one source pixel, **whatever size the image is displayed
  at**, whatever the zoom, and whatever the device pixel ratio.
- Values are floats, rounded to 2 decimal places.
- Shapes drawn or moved by the viewer are clamped to
  `[0, image_width] × [0, image_height]`. Shapes given in `value` are not
  clamped (FR-9).
- `image_width` and `image_height` are the decoded image's dimensions in
  pixels: `array.shape[1]` and `array.shape[0]` for NumPy, and `size` for
  PIL. For a URL, they are the natural size the browser reports once it
  loads the image (FR-6).

Normalized coordinates and dataset formats are provided by conversion
functions (FR-7), not by an option. Code that stores shapes then has one
representation to deal with.

### 4.3 Annotations (input and output)

**FR-3.** An annotation is a mapping with these keys:

| Key | Type | In `value` | In the result |
|---|---|---|---|
| `type` | `"box"`, `"polygon"`, `"line"` or `"point"` | Required | Always |
| `points` | list of `[x, y]` | Required, except for a box given by `bbox` | Always |
| `bbox` | `[x, y, width, height]` (COCO order) | A box can give it instead of `points`; ignored on other types | Always: the box itself, or the bounding box of the points. A point has width and height 0. |
| `label` | `str` or `None` | Optional, default `None` | Always |
| `id` | `str` | Optional | Always |
| `meta` | any JSON-serializable value | Optional | Passed through unchanged, or `None` |

The number of points each type takes:

| Type | `points` |
|---|---|
| `box` | Exactly 2: the top-left and bottom-right corners. A box given the other way round is normalized. |
| `polygon` | 3 or more, implicitly closed. The first point is not repeated. |
| `line` | 2 or more: a polyline. Two points make a segment. |
| `point` | Exactly 1. |

- `meta` carries anything the app needs back, such as a model score, a
  track ID or an annotation ID in a database. The widget never reads or
  changes it. Shapes the viewer creates have `meta: None`.
- An annotation given without an `id` gets `"0"`, `"1"`, … from its
  position in `value`. Shapes the viewer creates get a new unique ID.
  Moving, reshaping or relabeling a shape keeps its ID.

**FR-4. The result.** The widget returns an `ImageAnnotationState`. This is
a read-only, dictionary-like object that supports key and attribute access,
like `PlotlyState`:

| Attribute | Type | Meaning |
|---|---|---|
| `annotations` | `list[dict]` | The current annotations, in the form of FR-3, in creation order: those of `value` first, then new ones. |
| `image_width`, `image_height` | `int`, or `None` | The image size of FR-2. `None` only for a URL image before the browser has reported it. |

The same object is in `st.session_state[key]` when a `key` is given.

**FR-5. Round trip.** Passing `state.annotations` back as `value` renders
the same shapes, with the same IDs, labels and `meta`.

**FR-6. URL images.** For an image given by URL, the server does not
download it. The browser reports the natural size together with the first
value it sends. Until then, `image_width` and `image_height` are `None`, and
the bounds check of FR-9 is skipped.

**FR-7. Conversion functions** in `blitnoi.ext`, reached as `bn.ext.to_coco`,
`bn.ext.to_yolo`, `bn.ext.from_yolo` and `bn.ext.from_coco` (policy A-2).
They are pure functions, with no effect on the widget. Calling them
registers no component and serves no file (C-2). Their docstrings mark them
as "Blitnoï extension" (A-6).

| Function | Output |
|---|---|
| `to_coco(state, image_id=0, categories=None)` | A dict with `images`, `annotations` and `categories` in COCO format. Boxes become `bbox`, polygons become `segmentation` (and their `bbox` and `area`), and points become `keypoints` `[x, y, 2]` with `num_keypoints`. Lines are left out, and a warning is logged naming how many were left out. |
| `to_yolo(state, classes)` | A list of strings, one per box: `"<class> <xc> <yc> <w> <h>"`, normalized to `[0, 1]`, with 6 decimal places. Polygons give the YOLO segmentation format `"<class> x1 y1 x2 y2 ..."`. Points and lines are left out, with a warning. |
| `from_yolo(lines, classes, image_width, image_height)` | A list of annotations (FR-3), for use as `value`. |
| `from_coco(annotations, categories)` | The same, from COCO annotation dicts. |

- `classes` and `categories` default to the order of the widget's `labels`.
- An annotation whose label is `None` or not in `classes` raises the error
  `annotation-export-unknown-label` (FR-23).

### 4.4 Labels and shape types

**FR-8.**

- `labels=None`: shapes have no label (`label: None`), and no label picker
  is shown.
- A sequence of strings: the allowed labels, in that order. Colors come from
  the theme's categorical chart colors, in order.
- A mapping from label to color: the color is a CSS hex color or one of
  Streamlit's named colors (`red`, `orange`, `yellow`, `green`, `blue`,
  `violet`, `gray`, `primary`). `None` uses the next theme color.
- The first label is the active label when the widget first renders. New
  shapes take the active label.
- A selected shape can be relabeled.
- An annotation in `value` whose label is not in `labels` is shown in
  gray, and keeps its label until the viewer changes it. It is not an error:
  predictions often use a class the current task does not.

**FR-9.** `shape_types` sets the drawing tools offered. Annotations in
`value` of other types are still shown and can be selected, moved and
deleted, but no new ones can be drawn. Annotations in `value` outside the
image bounds are shown clipped. Their coordinates are kept until the viewer
edits them, and then they are clamped.

### 4.5 Interaction

**FR-10. Pointer.** With the matching tool active:

| Shape | Create |
|---|---|
| Box | Drag from corner to corner, **or** click one corner and then the other. The two clicks are the single-pointer alternative to dragging that WCAG 2.2 criterion 2.5.7 requires. |
| Polygon | Click each vertex. Click the first vertex, press Enter or double-click to close. It needs at least 3 vertices. |
| Line | Click each point. Press Enter or double-click to finish. It needs at least 2 points. |
| Point | Click. |

In select mode:

- Clicking a shape selects it and shows its handles. Dragging the shape
  moves it, and dragging a handle moves that corner or vertex.
- Alt-clicking (Option-clicking) a polygon or line edge inserts a vertex.
  Alt-clicking a vertex removes it, down to the type's minimum.
- Clicking an empty area deselects.
- A shape with a label shows the label in a small tag at its top-left
  corner, in the label's color.

**FR-11. Keyboard.** Shortcuts act only while the widget has focus, so they
never conflict with the rest of the app, including `st.button` shortcuts.

| Key | Action |
|---|---|
| `V` | Select tool |
| `B`, `P`, `L`, `K` | Box, polygon, line and point tools (only those in `shape_types`) |
| `1` … `9` | Set the active label (and relabel the selected shape) to the nth label |
| `Tab` / `Shift+Tab` | Select the next or previous shape |
| Arrow keys | Move the selected shape by 1 source pixel, or by 10 with `Shift` |
| `Delete`, `Backspace` | Delete the selected shape |
| `Enter` | Finish the polygon or line being drawn |
| `Escape` | Cancel the shape being drawn, or deselect |
| `Ctrl/⌘+Z`, `Ctrl/⌘+Shift+Z` | Undo and redo |
| `+`, `-`, `0` | Zoom in, zoom out, and fit the image |

The toolbar shows each tool's shortcut in its tooltip.

**FR-12. Zoom and pan.**

- Zooming uses the toolbar buttons, `Ctrl/⌘` plus the mouse wheel, a pinch
  on a trackpad or touch screen, or the keys of FR-11. The plain mouse
  wheel scrolls the page, as everywhere else in the app.
- The zoom range goes from fitting the image to 32 source pixels per screen
  pixel.
- Panning is done by dragging with the space bar held down, with the
  middle button, or with two fingers.
- Zoom and pan are local to the browser. They are not part of the value,
  and a rerun that keeps the widget keeps them.

**FR-13. Undo.**

- Undo and redo cover every change of the value made in the browser since
  the widget last took its value from Python (first render, reset, or a new
  value set through session state).
- Undoing sends the new value as any edit does (FR-14).

### 4.6 Value semantics and widget conventions

**FR-14. When the value is sent.** A value is sent to Python and the app
reruns once per **completed** operation:

- a shape finished,
- a move or a reshape released,
- a relabel,
- a deletion,
- an undo or a redo.

Intermediate pointer moves are never sent. This matches `st.data_editor`,
which reruns once per edit. `on_change(*args, **kwargs)` runs before the
rerun, as for other widgets, and `state` holds the new value.

**FR-15. Identity and reset.**

- Without `key`: the widget ID comes from the image content, `value`,
  `labels` and `shape_types`. Changing any of them creates a new widget,
  which starts from `value`.
- With `key`: the widget ID comes from the key and the image content only.
  Changing the image resets the widget to `value`, which is the "next image"
  flow. Changing `value`, `labels` or `shape_types` with the same key and
  image keeps the viewer's edits, as Streamlit 1.63 does for keyed widgets
  whose identity is the key.
- To load new shapes for the same image, such as a second model run, set
  `st.session_state[key]` (FR-16) or change the key.
- `disabled`, `help`, `label`, `label_visibility`, `width` and `height` are
  not part of the identity.

**FR-16. Session state.**

- `st.session_state[key]` reads the `ImageAnnotationState`.
- Assigning a list of annotations (FR-3) to `st.session_state[key]` before
  the widget is created in a run sets its value. The browser then replaces
  its shapes and clears its undo history.
- Assigning after the widget is created in the same run raises Streamlit's
  error for this case, as for any widget.
- The assigned list is validated like `value` (FR-23).

**FR-17. Forms.**

- Inside `st.form`, edits stay in the browser and are sent when the form is
  submitted, as for other widgets in forms. Undo works locally before
  submitting.
- `on_change` inside a form raises the error Streamlit raises for callbacks
  on widgets in forms other than the submit button.
- `clear_on_submit=True` resets the widget to `value` after submission.

**FR-18. Disabled.** With `disabled=True`, the image and the shapes are
shown with their labels, and zoom, pan and shape selection still work, but
nothing can be created, changed or deleted. The toolbar shows only the zoom
controls. This is the read-only viewer of N8.

**FR-19. Layout.**

- `width`: `"stretch"` (the default) fills the container; `"content"` uses
  the image's natural width, capped at the container width; an int is a
  width in pixels. The values and errors match those of `st.image`'s
  `width`.
- `height`: `"content"` (the default) keeps the image's aspect ratio at the
  chosen width. An int fixes the height of the drawing area in pixels, and
  the image is fitted inside it and centered.
- The toolbar and the label picker sit above the image and are included in
  the element's height.

**FR-20. Label, help and theme.**

- `label`, `label_visibility` and `help` behave as on Streamlit's input
  widgets. An empty label logs the warning Streamlit logs for empty widget
  labels.
- The widget follows the active theme: primary color for the selection and
  the active tool, text and background colors, fonts, border radius, and
  light or dark mode. It updates when the theme changes, without rerunning.
- It reads the theme only from the `--st-*` CSS custom properties that
  components v2 gives every component (policy §5, Tier 2), including the
  categorical chart colors of FR-8.

**FR-21. Accessibility.**

- The drawing area has `role="application"`, with the widget's label as its
  accessible name. The `help` text is its accessible description.
- Next to the image, a list of the annotations (`role="listbox"`) is
  visible on demand ("Shapes" toggle) and always exposed to assistive
  technologies. Each entry reads, for example, "car, box, x 120, y 40,
  width 60, height 30". Selecting an entry selects the shape; `Delete`
  deletes it.
- Every operation of FR-10 has a keyboard way, per WCAG 2.1.1:
  - `K`, then arrows to move a crosshair, then `Enter` creates a point.
  - `B`, arrows, `Enter` for the first corner, arrows, `Enter` for the
    second corner creates a box.
  - Polygons and lines work the same way, with `Enter` twice to finish.
- Changes are announced through an `aria-live="polite"` region, such as
  "Box 'car' created" or "Polygon 3 deleted".
- Label colors are never the only way to tell labels apart: tags show the
  label text. The default colors meet a 3:1 contrast against the image
  border or tag background.

**FR-22. Performance.**

- With 500 annotations on a 4000×3000 image, dragging a shape keeps the
  display following the pointer at 60 frames per second on a 2020-class
  laptop.
- The image is not sent again when only the annotations or the options
  change.

### 4.7 Validation and errors

**FR-23.** Invalid arguments raise `StreamlitAPIException`, shown in the
app like Streamlit's own errors, with a stable `error_id` in the existing
kebab-case convention (policy A-9). No message suggests that the widget or
its parameters exist on Streamlit. `<i>` is the position of the annotation
in `value`.

| Condition | Message | `error_id` |
|---|---|---|
| `image` is a list or tuple | `` `image_annotator` takes a single image, not a list. Call it once per image. `` | `image-annotator-multiple-images` |
| `image` is SVG | `` `image_annotator` cannot annotate SVG images: pass a raster image (PNG, JPEG, WebP, NumPy array or PIL image). `` | `image-annotator-svg-image` |
| `image` cannot be read | Same message and `error_id` as `st.image` for the same input. | as `st.image` |
| `shape_types` is empty or contains an unknown value | `` `shape_types` must be one or more of "box", "polygon", "line" and "point", not <value>. `` | `image-annotator-invalid-shape-types` |
| `labels` is empty, contains a non-string or an empty string | `` `labels` must be a non-empty sequence of non-empty strings, or None. `` | `image-annotator-invalid-labels` |
| `labels` contains duplicates | `` `labels` contains "<label>" more than once. `` | `image-annotator-duplicate-labels` |
| A label color is not a hex color or a named color | `` The color of label "<label>" must be a CSS hex color or one of red, orange, yellow, green, blue, violet, gray, primary, not "<value>". `` | `image-annotator-invalid-label-color` |
| `value` is not a sequence of mappings | `` `value` must be a list of annotations (dicts), not <type>. `` | `image-annotator-invalid-value` |
| Annotation `<i>` has an unknown or missing `type` | `` Annotation <i> has type <value>: expected "box", "polygon", "line" or "point". `` | `image-annotator-invalid-annotation-type` |
| Annotation `<i>` has the wrong number of points, or non-numeric or non-finite coordinates | `` Annotation <i> (<type>) needs <n> points as [x, y] pairs of finite numbers. `` | `image-annotator-invalid-points` |
| A box has both `points` and `bbox`, and they disagree | `` Annotation <i> (box) has both `points` and `bbox`, and they describe different boxes. Give one of them. `` | `image-annotator-conflicting-box` |
| Two annotations have the same `id` | `` Annotations <i> and <j> have the same id "<id>". `` | `image-annotator-duplicate-id` |
| `meta` is not JSON-serializable, holds NaN or infinity, or an integer beyond 64 bits | `` The `meta` of annotation <i> must be JSON-serializable. `` | `image-annotator-invalid-meta` |
| `channels` is invalid | Same message and `error_id` as `st.image`. | as `st.image` |
| Export of a shape whose label is not in `classes` | `` Annotation "<id>" has label <label>, which is not in `classes`. `` | `annotation-export-unknown-label` |

Errors on `width`, `key`, `on_change` in forms, and session state
assignment are those Streamlit raises for other widgets.

**FR-24. Testing.**

- `blitnoi.testing.v1.AppTest` finds the widget with
  `at.get("image_annotator")`. Its element wrapper exposes `value` (the
  `ImageAnnotationState`), `label`, `disabled`, `labels` and `shape_types`.
- It also has `set_value(annotations)`, which simulates the browser sending
  a value, followed by `run()`.
- Tests can then exercise `on_change`, session state and forms without a
  browser.

---

## 5. Compatibility requirements

- **C-1. Namespaced extension.** Under the extensions policy (A-2), the
  widget and its conversion functions live in `blitnoi.ext`, reached as
  `bn.ext`:
  - The only name added to `blitnoi` is `ext`, which the policy reserves for
    all Blitnoï extensions. No name is added to `blitnoi.components`.
  - `import blitnoi` does not import `blitnoi.ext`: `bn.ext` is resolved
    lazily on first access. Accessing `bn.ext` does not import the
    widget's component code either; that happens on the first call of
    `bn.ext.image_annotator`.
  - A future Streamlit command, whatever its name, can never conflict with
    it, because Streamlit 1.63 has no `ext`.
- **C-2. No effect on Streamlit scripts (P-1, P-2).**
  - A script that does not call `bn.ext.image_annotator` registers no
    component, serves no new file, logs nothing new, and sends
    byte-identical protobufs. The `index.html` Blitnoï serves is unchanged
    in all cases.
  - The component is registered on the first call of the widget in the
    process. It is not declared in a `[tool.streamlit.component]` table of
    Blitnoï's own `pyproject.toml`, because the manifest scanner would then
    register it, and serve its files, for every app.
  - The widget is not an ambient extension (P-3): it acts only where a
    script calls it.
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before the change.
- **C-3. Wire format.**
  - On the wire, the widget is a components v2 element (the vendored
    `BidiComponent` proto). There are no new proto fields and no change to
    the frontend bundle or its checksums.
  - Streamlit's unchanged frontend renders it as it renders any v2
    component.
- **C-4. Component name.**
  - The component is registered under the reserved name
    `blitnoi.image_annotator`.
  - A user or package component registered under that name gets the
    duplicate-name warning components v2 already gives, and Blitnoï's
    registration takes precedence.
- **C-5. Portability back to Streamlit (A-7).**
  - A script that calls `bn.ext.image_annotator` fails on Streamlit with an
    `AttributeError` for `bn.ext`.
  - Scripts that must run on both test `hasattr(st, "ext")` and use the
    widget only then, the pattern the policy documents.
  - If option B of §7 is adopted, the same widget is also published as a
    standalone package that runs on Streamlit 1.63 (allowed by Tier 2).
    Scripts that import that package run on both.
- **C-6. Convergence with Streamlit (A-4, A-5).**
  - Before implementation, the name is checked against Streamlit's main
    branch and its open specifications and pull requests. If Streamlit's
    maintainers have proposed a name for this widget, Blitnoï uses it.
  - If Streamlit ships a native annotation widget, Blitnoï implements
    Streamlit's command exactly, as for every other command.
  - When the semantics are compatible, `bn.ext.image_annotator` then stays
    as an alias for at least one minor release, with a deprecation warning
    pointing to Streamlit's command. Otherwise the release notes describe
    the differences and the replacement.
- **C-7. Style isolation.** The component's styles live in a shadow root
  (`isolate_styles=True`), so they never affect the rest of the page, and
  the app's CSS hacks do not break the widget.
- **C-8. Frontend tier.** The widget is a **Tier 2** extension (policy §5):
  - Tier 0 cannot provide it, because no element of the stock frontend
    draws editable shapes or sends shapes back (§2.4). Tier 1 forbids
    scripts in the served page. Tier 3 is for behavior inside existing
    elements, and this is new UI.
  - It is a components v2 component inside Blitnoï's package. Its source
    lives in the repository, and its shipped assets are built reproducibly
    from that source.
  - It makes no network access at runtime: its code, styles, icons and
    fonts are served by Blitnoï from the component's asset directory. The
    only other request is for an image the app passes as a URL (FR-6),
    which the browser loads as it does for `st.image`.
  - It follows the theme through the variables components v2 gives it
    (FR-20).
  - Its Python entry point is `bn.ext.image_annotator` (C-1). It may also
    be published as a standalone package for Streamlit (C-5).
- **C-9. Configuration.** The widget adds no configuration option. An
  option added later lives under `blitnoi.<section>` in a `[blitnoi.<section>]`
  table (K-1), never in a Streamlit section (K-2). It is set by the
  environment variable and flag derived as for Streamlit's options, such as
  `STREAMLIT_BLITNOI_<SECTION>_<OPTION>` and `--blitnoi.<section>.<option>`
  (K-3), and its default reproduces Streamlit's behavior (K-4).

---

## 6. Documentation requirements

- **D-1.** A docstring for `image_annotator`, `ImageAnnotationState` and the
  conversion functions, in Streamlit's docstring style. It covers
  parameters, the coordinate system of FR-2 with a small diagram, the
  annotation format of FR-3, and value semantics (FR-14 and FR-15). Its
  examples cover labeling, correcting predictions, and read-only display.
  Each docstring marks the command as a "Blitnoï extension" (A-6).
- **D-2.** The README's "Extensions" section (policy D-1) lists
  `bn.ext.image_annotator` and the conversion functions as a Tier 2
  extension with their status, and links to the portability pattern of
  C-5.
- **D-3.** A guide, "Correcting model predictions". It walks through a
  complete app: load images from a folder, run a detector, correct the
  boxes, save COCO and YOLO files, and move to the next image with a keyed
  widget. It also shows a form-based variant that sends edits only on
  "Save".
- **D-4.** A table of keyboard shortcuts (FR-11), shown in the docs and
  reachable from the widget's toolbar (`?`).
- **D-5.** An accessibility statement: what works with a keyboard and a
  screen reader (FR-21), and the known limits of annotating an image
  without seeing it.

---

## 7. How it can be delivered (non-normative)

This section records the constraints that shape the implementation. It does
not prescribe a design, which belongs in a separate technical design
document.

### 7.1 Hard constraints

- **No new native element.**
  - Nothing in Streamlit's frontend draws editable shapes or sends shapes
    back (§2.4).
  - The extensions policy puts new UI in Tier 2 (C-8): the public
    **components v2** mechanism, with no patch to the bundle. Blitnoï
    already implements it:
    - `python/blitnoi/components/v2/`, with the mount in
      `bidi_component/main.py`;
    - the files are served at `/_stcore/bidi-components/{name}/{file}` in
      `crates/blitnoi-server/src/lib.rs`;
    - packaged components are found through `[tool.streamlit.component]`
      in `pyproject.toml` (`manifest_scanner.py`). Blitnoï's own component
      must not use this path (C-2).
- **Blitnoï ships its own frontend code for the first time.** Today every
  byte of UI comes from Streamlit's bundle. The widget adds a JavaScript
  module and CSS to the wheel. They are served from the component's asset
  directory, never from a CDN. Their source lives in the repository, and a
  reproducible build produces the shipped assets (C-8). They need a build
  and test pipeline, and their own maintenance.
- **What components v2 gives and does not give** (verified in
  `BidiComponent.*.js`):
  - The module's default export is called with `name`, `data`, `key`,
    `parentElement` (a `ShadowRoot` when styles are isolated),
    `setStateValue` and `setTriggerValue`.
  - The theme is exposed as CSS custom properties prefixed `--st-` (arrays
    are joined with commas, booleans become `1`/`0`). This is enough for
    FR-20.
  - The widget cannot use Streamlit's own React and BaseWeb widgets, so its
    toolbar and label picker are reimplemented to *look consistent* with
    them. They cannot be pixel-identical by construction.
- **Forms.**
  - `setStateValue` honors the form ID, so edits are held until submit.
    FR-17 works with the stock frontend.
  - `setTriggerValue` is ignored inside forms, with the console warning
    "Triggers are not allowed in forms". So the value must be carried in
    state, not in trigger events.
- **Python → browser is only `data`.**
  - A v2 component's state lives in the browser's widget manager. Python
    can only send `data`.
  - Setting the value from session state (FR-16), and resetting on a new
    image (FR-15), therefore need a revision number in `data`. The module
    replaces its state when the revision changes. This is a protocol
    inside the component, not a change to Streamlit's.
- **Identity.**
  - Components v2 compute the ID from `data`, `default`, `width` and
    `height` when there is no key, and from the key alone when there is one
    (`key_as_main_identity=True`).
  - FR-15 needs the image hash in the identity of keyed widgets. The
    wrapper must add it, for example by deriving the component key from the
    user key and the image hash.
- **Transport of the image.**
  - v2 `data` carries either raw bytes as the *whole* payload, or JSON with
    Arrow blobs. It cannot carry an image next to the annotations.
  - Base64 in JSON would resend the image with every change of the
    annotations.
  - So the image goes through Blitnoï's media file store, as `st.image`
    does (`_media._image_to_url`), and `data` carries its URL.
  - The store keeps files by element coordinates (`add_media(...,
    coordinates)`). The wrapper must register the image under the
    component's coordinates, so that it lives as long as the widget is on
    the page.
- **Accessibility has limits.** Annotation is a visual task. FR-21 makes
  every operation possible without a pointer, but a screen-reader user
  cannot judge where an object is in an image. The accessibility statement
  (D-5) says so.

### 7.2 Options

- **A. A component bundled in Blitnoï.**
  - `bn.ext.image_annotator` is a Python wrapper around a v2 component
    whose assets ship in the Blitnoï wheel. This is Tier 2 of the
    extensions policy, which requires it.
  - Simple to install and version with Blitnoï.
  - Scripts that use it do not run on Streamlit (C-5).
- **B. A standalone package, built only on the public components v2
  API.**
  - The same code is published as its own package. It imports `streamlit`
    or `blitnoi`, whichever is running.
  - It runs on Streamlit 1.63 and on Blitnoï, which serves the same
    frontend: scripts stay portable, and Blitnoï's parity guarantees cover
    it.
  - The cost is a second release channel, and the discipline to use only
    public API (no Blitnoï internals, such as the media store, except
    behind a fallback).
  - Tier 2 of the extensions policy allows it, in addition to A.
- **C. A native element: proto extension plus patched frontend chunks.**
  - It would look fully native.
  - The extensions policy keeps Tier 3 patches for behavior inside
    existing elements, and puts new UI in Tier 2. A new element would also
    need a new member of Streamlit's `Element` `oneof`, which the policy
    forbids. It would have to be re-ported on each Streamlit upgrade, and
    gives nothing FR-1 to FR-24 need that components v2 cannot.
    **Rejected.**
- **D. Upstream contribution.**
  - Offer the design or the component to Streamlit, whose maintainers
    reopened the issue for a native widget.
  - Timing is not under Blitnoï's control. It can be pursued alongside A or
    B, and C-6 covers the outcome.

Recommended: **A and B from one code base.** Write the widget against the
public components v2 API only, ship it in Blitnoï as `bn.ext.image_annotator`,
and publish it standalone too. The one Blitnoï-specific piece is the media store
registration. The standalone build falls back to Streamlit's public media
mechanism.

### 7.3 Suggested delivery order

1. Read-only display (FR-18), with boxes and points. This covers the wire
   format, theming, image transport, identity, `AppTest` (FR-24), the lazy
   loading of C-1 and C-2, and the reproducible build of C-8.
2. Editing boxes and points: creation, move, resize, delete, labels, the
   keyboard of FR-11, and forms. This is the human-in-the-loop flow of the
   opening post.
3. Polygons and lines, with vertex editing.
4. Zoom, pan, undo and redo.
5. Conversion functions (FR-7), the guide (D-3), and the standalone
   package.
6. Accessibility completion (FR-21) and the performance target (FR-22).

---

## 8. Acceptance criteria

- **AC-1. Parity.**
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before the change.
  - The only name added to `blitnoi` is `ext`, which the signature parity
    check allowlists (A-6).
  - Importing `blitnoi` does not import `blitnoi.ext`, and accessing `bn.ext`
    does not import the component code (C-1).
  - Parity scenarios show that an app which never calls
    `bn.ext.image_annotator` sends byte-identical protobufs and the same
    `index.html`, logs nothing new, and has no
    `blitnoi.image_annotator` component: requests under
    `/_stcore/bidi-components/blitnoi.image_annotator/` get the response an
    unregistered component gets (P-2, D-3). Calling only the conversion
    functions gives the same result.
- **AC-2. Unchanged frontend.** The frontend bundle's checksums in
  `frontend/SOURCE` are unchanged. The component's files are served from
  `/_stcore/bidi-components/`. A page using the widget with a non-URL image
  makes no request to another host (C-8).
- **AC-3. Coordinates.**
  - Test setup: a 2000×1000 NumPy image, displayed 500 px wide.
  - Dragging a box in the browser from screen offset (50, 25) to (150, 75)
    returns `points ≈ [[200, 100], [600, 300]]` (±1 px) and
    `bbox ≈ [200, 100, 400, 200]`.
  - The same drag at 200% zoom returns half the size.
- **AC-4. BGR.** With `channels="BGR"`, a pure blue OpenCV array displays
  blue.
- **AC-5. Round trip.**
  - Passing `value` with a box, a polygon, a line and a point (with and
    without `id` and `meta`) returns them unchanged, except for the
    generated IDs and the derived `bbox`.
  - Passing `state.annotations` back as `value` gives the same result.
- **AC-6. Editing.**
  - Moving a box, relabeling it with `2`, and deleting a polygon each
    cause exactly one rerun and one `on_change` call.
  - The box keeps its `id` and `meta`.
  - Undo restores the deleted polygon with its `id`.
- **AC-7. Identity.**
  - Keyed, changing `value` for the same image keeps the edits.
  - Keyed, changing the image resets to the new `value`.
  - Without a key, changing `labels` resets.
  - Setting `st.session_state[key]` before the call replaces the shapes in
    the browser.
- **AC-8. Forms.** Inside `st.form`, edits cause no rerun. Submitting sends
  the final value once. `on_change` inside a form raises Streamlit's error.
- **AC-9. Disabled.** With `disabled=True`, no pointer or keyboard action
  changes the value. Zoom and selection still work.
- **AC-10. Validation.** Each row of FR-23 is triggered by a test and gives
  a `StreamlitAPIException` with exactly the message and the `error_id`.
- **AC-11. Export.**
  - `to_yolo` of a 100×50 box at (10, 20) in a 200×100 image with class 0
    gives `"0 0.300000 0.450000 0.500000 0.500000"`.
  - `to_coco` of a triangle gives its `segmentation`, `bbox` and `area`.
  - `from_yolo(to_yolo(s), ...)` reproduces the boxes to within 0.01 px.
- **AC-12. Theme.** In the dark theme and in a custom theme, the toolbar,
  selection and label tags use the theme's colors. Switching the theme in
  the settings menu updates the widget without a rerun.
- **AC-13. Keyboard only.** A test drives a browser with the keyboard only.
  It creates a box and a point, relabels the box, and deletes the point.
  The value is as expected.
- **AC-14. Accessibility audit.**
  - axe reports no violations on the widget.
  - The shape list announces each shape as in FR-21.
  - A manual check is done with NVDA and Firefox, and with VoiceOver and
    Safari.
- **AC-15. Performance.** FR-22's scenario, measured with the browser's
  performance tools, shows no dropped frames for 95% of the drag.
- **AC-16. Testing API.** `AppTest` finds the widget, reads its value,
  and `set_value` plus `run()` calls `on_change` and updates session state.
- **AC-17. Reproducible build.** Building the component from the source in
  the repository, with the pinned toolchain, gives files byte-identical to
  those shipped in the wheel. The check runs in CI.
- **AC-18. Portability.** A script that guards the widget with
  `hasattr(st, "ext")` runs on Streamlit 1.63 and on Blitnoï (C-5). If the
  standalone package is published, its test suite passes on Streamlit
  1.63 and on Blitnoï.

---

## 9. Open questions

- **Q1. Name and namespace.** Resolved by the extensions policy (§3, A-2,
  and §7): `bn.ext.image_annotator`, in module `blitnoi.ext`, with the
  conversion functions beside it. The name is still checked against
  Streamlit's work before implementation (C-6).
  - Alternatives were `annotate_image` (a verb, unlike Streamlit's widgets,
    which are nouns such as `data_editor` and `camera_input`) and
    `image_editor` (suggests pixel editing).
  - Exposing it as `st.image_annotator` is rejected by C-1: a future
    Streamlit command of that name, with different semantics, would break
    the drop-in promise.
- **Q2. Delivery.** Resolved by the extensions policy (§5, Tier 2): option
  A is the delivery, option C is rejected, and option B is allowed in
  addition to A. Whether to publish B remains a project decision; the
  recommendation is both from one code base, which gives portable scripts
  at the cost of a second release channel.
- **Q3. Masks.** Should a later version add brush masks (RLE in the COCO
  sense)? The recommendation is not before polygons have shipped and users
  ask. Polygons cover instance segmentation for most uses, and masks double
  the tooling.
- **Q4. Keypoint skeletons.** Should a later version add grouped keypoints
  with named joints, visibility flags and a skeleton template, as in COCO
  person keypoints? The recommendation is yes, as a fifth shape type
  `"keypoints"` with a `skeleton=` parameter, after step 3 of §7.3. Single
  labeled points (in scope) cover landmark marking now.
- **Q5. Other shapes.** Rotated boxes (oriented bounding boxes, used in
  aerial imagery and YOLO-OBB), circles and ellipses? The recommendation is
  rotated boxes first if demand appears, because they have standard export
  formats; not circles or ellipses.
- **Q6. Per-shape attributes.** Should the widget edit attributes
  (occluded, truncated, free text) besides the label? The recommendation is
  not in the widget:
  - `meta` carries them through.
  - Report the selected shape's `id` in the state (`selected_id`), without
    a rerun on selection, so the app can edit attributes with ordinary
    widgets on the next rerun.
  - Decide whether selection should rerun the app.
- **Q7. Rerun per edit.** Is one rerun per completed operation (FR-14) too
  chatty for heavy apps? The recommendation is to keep it, as
  `st.data_editor` does, and document forms (FR-17) and fragments as the
  way to batch or confine reruns.
- **Q8. JavaScript toolchain.** Plain JavaScript and SVG with no build step,
  or TypeScript bundled into one ES module at build time? The
  recommendation is TypeScript compiled into a single dependency-free ES
  module committed as a wheel asset, with SVG rendering. No runtime
  library, no CDN.
  - Partly resolved by the extensions policy (§5, Tier 2): the source lives
    in the repository, the shipped module is built reproducibly from it
    (AC-17), and nothing is loaded from the network at runtime. The choice
    of language and bundler remains open.
- **Q9. Integer coordinates.** Should there be a `snap_to_pixel=True`
  option that rounds to integers, which some datasets require? The
  recommendation is no: rounding belongs in the conversion functions, which
  can take a `round=` argument.

---

## 10. Delivery notes

What the deliveries of 2026-09-16 and 2026-09-18 settled where this
specification left room.

- **The value.** The first step returned a list, with a point as
  `{"point": [x, y]}`; the widget now follows FR-3 and FR-4: `points` for
  every type, `bbox` derived, and an `ImageAnnotationState`. The two
  examples moved with it.
- **The widget is registered as Blitnoï's widgets are**, not through
  `st.components.v2`'s mount: its value is the component's state `value`,
  `{rev, annotations, size}`, read by the widget's own deserializer, so that
  the identity of FR-15 holds (with a key, the key and a SHA-256 of the
  image's content; without, the image, `value`, `labels` and
  `shape_types`, and the form and root container, as Streamlit's widgets).
- **Revisions** (§7.1). A keyed widget keeps, hidden from
  `st.session_state`, the revision of the value the script last set, which
  `data.rev` carries. `st.session_state[key] = [...]` (FR-16) makes a new
  revision: the browser replaces its shapes and clears its history, and the
  state it still sends for the older revision is set aside. A form with
  `clear_on_submit=True` (FR-17) does the same once a submission is
  accepted: components v2 do not follow the browser's form clear, so the
  server does it, the run still seeing what was submitted.
- **The image** goes through the media store at its own resolution
  (`st.image` would scale it down to the content width), so that zooming
  shows its pixels; its URL is registered at the widget's place.
- **The editor is one ES module with no build step** (Q8): plain
  JavaScript and SVG, no library, committed as the asset the wheel ships.
  The shipped file is the source, which makes AC-17's check trivial; a
  bundler would be needed only if the module grew into several.
- **Keyboard** (FR-11, FR-21). Tab moves from shape to shape and, past the
  last, leaves the widget, so that the keyboard is never trapped (WCAG
  2.1.2). The crosshair of a drawing tool moves by 4 screen pixels, 20 with
  Shift, which works at every zoom; `Enter` twice in the same place finishes
  a polygon or a line. Arrow moves of a selected shape are reported once the
  keys rest, as one operation (FR-14). `?` shows the shortcuts (D-4).
- **Performance** (AC-15). With 500 shapes on a 4000×3000 image, dragging a
  box in headless Chromium on the development machine kept every frame at
  16.7 ms, none dropped: only the moving shape's nodes change. The machine
  is faster than FR-22's 2020 laptop.
- **Not done.** AC-14's axe scan and its manual checks with NVDA, JAWS and
  VoiceOver were not run; the browser tests check the roles, names, the
  list of shapes and the announcements. The standalone package of option B
  is not published (Q2). Theme changes are followed by a mutation observer
  on the element that carries the `--st-*` variables; the browser tests
  check a dark theme with a custom primary color, not a switch in the
  settings menu (AC-12).
- **Tests.** `tests/test_image_annotator.py` (AppTest, FR-23's every row,
  identity, forms, conversions, AC-5, AC-7, AC-10, AC-11, AC-16) and
  `tests/test_image_annotator_browser.py` (AC-2 to AC-4, AC-6 to AC-9,
  AC-13).

---

## Appendix A. Evidence

- Issue #875:
  - opening post (avn3r-dn, 2019-12-19, 137 reactions);
  - comments by tvst (2019-12-25), andfanilo (2020-09-12), ternaus
    (2020-09-22), randyzwitch (2021-03-25, closed), jrieke (2024-07-23,
    reopened, 81 reactions), chuong98 (2024-09-11, 34), mattkoch614
    (2025-05-03), fn-hide (2025-05-21), xcao38 (2025-08-06) and macsunmood
    (2025-12-29, 13).
- Issue #298 (23 reactions): comments by MarcSkovMadsen (2019), jrieke
  (2022), blackary (2022, `streamlit-image-coordinates`) and sfc-gh-jrieke
  (2024-10-22, Plotly `imshow` suggestion).
- Issue #8760 (22 reactions, `upstream`): `on_select` returns nothing for
  `imshow` and heatmaps.
- Streamlit 1.63.0 sources:
  - `elements/image.py`: `st.image` has no event parameter.
  - `elements/plotly_chart.py`: `selection_mode` is `points`, `box` or
    `lasso`, and `PlotlyState.selection` has `points`, `point_indices`,
    `box` and `lasso`.
  - `elements/lib/image_utils.py`: `image_to_url`, no longer in
    `elements/image.py`.
- Streamlit 1.63.0 frontend bundle, `frontend/build/static/js/`:
  - `PlotlyChart.*.js`: only `onSelected`, `onClick`, `onDeselect` reach
    the widget, and boxes are returned as `{xref, yref, x, y}`.
  - `BidiComponent.*.js`:
    - the default export's arguments;
    - `setStateValue` with the form ID;
    - `setTriggerValue` ignored in forms;
    - the shadow root;
    - the theme flattened into `--st-*` custom properties.
- Blitnoï:
  - `python/blitnoi/components/v2/bidi_component/main.py`: identity, form
    ID, state and trigger widgets.
  - `python/blitnoi/components/v2/presentation.py`: session-state write
    rules.
  - `python/blitnoi/components/v2/manifest_scanner.py`: packaged components.
  - `python/blitnoi/_media.py`: `add_media` keyed by coordinates.
  - `crates/blitnoi-server/src/lib.rs`: the `/_stcore/bidi-components/`
    route.
- Third-party components:
  - `streamlit-drawable-canvas` (archived 2025-03-01; its issues #156 and
    #157 report the `image_to_url` AttributeError);
  - `streamlit-drawable-canvas-fix` on PyPI;
  - `hirune924/Streamlit-Image-Annotation`;
  - `blackary/streamlit-image-coordinates`;
  - `deneland/streamlit-labelstudio` and
    `asehmi/streamlit-label-studio-frontend`.
- WCAG 2.2 success criteria 2.1.1 *Keyboard* and 2.5.7 *Dragging
  Movements*.

## Appendix B. Glossary

- **Annotation:** a shape on an image (box, polygon, line or point), with
  an optional label.
- **Bounding box:** an axis-aligned rectangle, given as
  `[x, y, width, height]` (COCO order) with `(x, y)` its top-left corner.
- **Keypoint:** a labeled point marking a landmark, such as a joint or a
  corner.
- **COCO, YOLO:** common dataset formats. COCO uses JSON with pixel
  coordinates. YOLO uses one text line per object, with coordinates
  normalized to the image size.
- **Human in the loop:** a workflow where a person reviews and corrects a
  model's output, often to build better training data.
- **Components v2:** Streamlit's bidirectional custom component mechanism.
  A JavaScript module mounts in the page (in a shadow root by default), and
  exchanges state and events with Python through the standard protocol.
