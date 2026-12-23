# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Correcting a model's detections on the image they come from (Blitnoï
extension, docs/specs/speci_issue_875.md).

    uv run blitnoi run examples/bn-ext/annotator_detections.py

`bn.ext.image_annotator` takes anything `st.image` takes, and annotations in
the image's own pixels: a box as `{"type": "box", "bbox": [x, y, w, h]}`,
polygons, lines and points as `{"type": ..., "points": [[x, y], ...]}`,
each with an optional `label`, `id` and `meta`, which the widget carries
through untouched. The viewer moves, reshapes, relabels (1, 2, 3), deletes
and draws (B for a box), zooms (Ctrl + wheel, + and -) and undoes
(Ctrl + Z); the app reruns once per completed edit, and saves the result as
COCO or YOLO.
"""

import io
import json

import pandas as pd
from PIL import Image, ImageDraw

import blitnoi as bn

WIDTH, HEIGHT = 640, 360
# What the frame shows, in its own pixels: the scene is drawn from this, and
# the detections below are the boxes a model would put around it, a little
# off, as a model's are.
OBJECTS = [
    ("car", (60, 210, 150, 80), (52, 205, 166, 84), "#2b4c7e", 0.94),
    ("car", (330, 195, 120, 66), (338, 190, 104, 74), "#7e2b4c", 0.71),
    ("van", (470, 165, 140, 100), (462, 170, 160, 90), "#4c7e2b", 0.52),
    ("person", (255, 205, 22, 60), (250, 200, 30, 70), "#7e6a2b", 0.38),
]
LABELS = {"car": "blue", "van": "red", "person": "green"}


@bn.cache_data
def frame() -> bytes:
    """A street seen from a camera, drawn once and kept in the cache."""
    image = Image.new("RGB", (WIDTH, HEIGHT), "#9fb8cf")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 180, WIDTH, HEIGHT), fill="#54585c")
    draw.rectangle((0, 180, WIDTH, 190), fill="#3c4045")
    for x in range(20, WIDTH, 80):  # the road's dashes
        draw.rectangle((x, 330, x + 40, 336), fill="#d9d9d9")
    for _, (x, y, width, height), _, color, _ in OBJECTS:
        draw.rounded_rectangle((x, y, x + width, y + height), 6, fill=color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def detections(threshold: float) -> list[dict]:
    """What the model reports, above a confidence, as annotations."""
    return [
        {
            "type": "box",
            "bbox": list(predicted),
            "label": label,
            "id": f"det-{number}",
            "meta": {"score": score},
        }
        for number, (label, _, predicted, _, score) in enumerate(OBJECTS)
        if score >= threshold
    ]


bn.title("Detections to correct")
threshold = bn.slider("Confidence at least", 0.0, 1.0, 0.5, step=0.01)

# The key follows the threshold: a new threshold starts again from the
# model's boxes, while the same one keeps the viewer's corrections.
state = bn.ext.image_annotator(
    "Detections of the 10:42 frame",
    frame(),
    detections(threshold),
    labels=LABELS,
    shape_types=["box", "point"],
    key=f"detections-{threshold}",
    help="Drag a box to move it, its corners to resize it; 1, 2 and 3 relabel it.",
    width=WIDTH,
)

bn.caption(f"{len(state.annotations)} annotations, in the frame's own pixels.")
bn.dataframe(
    pd.DataFrame(
        [
            {
                "Id": shape["id"],
                "Type": shape["type"],
                "Label": shape["label"],
                "Score": (shape["meta"] or {}).get("score"),
                "Box": ", ".join(f"{value:g}" for value in shape["bbox"]),
            }
            for shape in state.annotations
        ],
        columns=["Id", "Type", "Label", "Score", "Box"],
    ),
    hide_index=True,
    width="stretch",
    alt="The corrected annotations, one row per shape",
)

coco, yolo = bn.columns(2)
coco.download_button(
    "Save as COCO",
    data=json.dumps(bn.ext.to_coco(state, image_id=1042), indent=2),
    file_name="frame-1042.json",
    mime="application/json",
)
yolo.download_button(
    "Save as YOLO",
    data="\n".join(bn.ext.to_yolo(state)),
    file_name="frame-1042.txt",
    mime="text/plain",
)
bn.caption(
    "YOLO keeps the boxes: points are left out, with a warning in the "
    "server's log. Lower the confidence to bring the person back."
)
