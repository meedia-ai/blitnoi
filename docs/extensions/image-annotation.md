# Image annotation

`bn.ext.image_annotator` shows an image, and lets the viewer draw, move,
reshape, label and delete boxes, polygons, lines and points on it, in the
image's own pixels. It is meant for correcting a model's predictions: the
app passes them as the value, a person corrects them, and the app saves the
result.

```python
state = bn.ext.image_annotator(
    "Correct the detections",
    frame,  # anything st.image takes
    [
        {"type": "box", "bbox": [x, y, w, h], "label": "car"},
        {"type": "polygon", "points": [[x1, y1], [x2, y2], [x3, y3]]},
    ],
    labels={"car": "blue", "person": "red"},
    shape_types=["box", "polygon"],
    key=f"frame-{index}",
)
if st.button("Save"):
    save(bn.ext.to_coco(state, image_id=index))
```

- An annotation is a dict: `type` ("box", "polygon", "line" or "point"),
  `points` (a box's two corners, 3 or more for a polygon, 2 or more for a
  line, one for a point) or, for a box, `bbox` `[x, y, width, height]`, and
  an optional `label`, `id` and `meta`, which the widget carries through
  untouched.
- The widget returns an `ImageAnnotationState`: `annotations`, each with
  `type`, `points`, `bbox`, `label`, `id` and `meta`, and `image_width` and
  `image_height`. It is valid input again.
- The app reruns once per completed edit, and `on_change` runs before. In
  `st.form`, edits wait for the submission, and `clear_on_submit=True`
  brings the widget back to its `value` once one is accepted.
- With a key, the viewer's edits stay while the image does; a new image
  starts again from `value`, and `st.session_state[key] = [...]` before the
  call gives the widget new shapes. `disabled=True` shows them read-only.
- `bn.ext.to_coco`, `bn.ext.to_yolo`, `bn.ext.from_coco` and
  `bn.ext.from_yolo` convert to and from the datasets' formats.
- AppTest finds the widget with `at.get("image_annotator")`, reads its
  `value`, and `set_value(annotations)` sends an edit as the browser does.
- It is a component of `st.components.v2`: its module and styles ship with
  Blitnoï and are served from it. Nothing is loaded from the network, and a
  script that never calls it registers nothing.

[Annotating images](../image-annotation.md) walks through a complete app, and
lists the keyboard shortcuts and what works with a screen reader.
