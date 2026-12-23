# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A review queue: a person corrects the shapes of each frame in a form,
saves them, and moves on (Blitnoï extension, docs/specs/speci_issue_875.md).

    uv run blitnoi run examples/bn-ext/annotator_review.py

Inside `st.form`, edits stay in the browser, undo included, and go with
"Save" only. The widget's key names the frame, so moving through the queue
gives each frame its own shapes, and the saved ones come back as the next
visit's `value`. Polygons outline the damage, a point marks the gauge, and
the last frame saved is shown read-only, with `disabled=True`.
"""

import io
import json

from PIL import Image, ImageDraw

import blitnoi as bn

WIDTH, HEIGHT = 480, 320
LABELS = ["bottle", "box", "damage", "gauge"]  # a list: the theme's colors
# Three frames of a conveyor belt, and what the model found on each.
FRAMES = {
    "10:41:02": [("bottle", 40, 120, 70, 150), ("bottle", 150, 130, 70, 140)],
    "10:41:37": [("box", 60, 90, 180, 170), ("box", 280, 140, 120, 120)],
    "10:42:11": [("bottle", 300, 110, 66, 160)],
}
# Where the belt is measured, in the image's own pixels.
GAUGE = {
    "type": "point",
    "points": [[WIDTH // 2, HEIGHT - 30]],
    "label": "gauge",
    "id": "gauge",
}


@bn.cache_data
def frame(name: str) -> bytes:
    """The frame, drawn from the objects the model saw on it."""
    image = Image.new("RGB", (WIDTH, HEIGHT), "#20242a")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 60, WIDTH, HEIGHT - 60), fill="#3a4049")
    for _label, x, y, width, height in FRAMES[name]:
        draw.rounded_rectangle((x, y, x + width, y + height), 8, fill="#6c8ebf")
    if name == "10:41:37":  # a crushed corner the model did not see
        draw.polygon([(360, 140), (400, 140), (400, 185)], fill="#b4643c")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def predictions(name: str) -> list[dict]:
    """What the model reports for a frame, as annotations."""
    return [
        {
            "type": "box",
            "bbox": [x, y, w, h],
            "label": label,
            "id": f"{name}-{n}",
            "meta": {"frame": name, "source": "model"},
        }
        for n, (label, x, y, w, h) in enumerate(FRAMES[name])
    ] + [GAUGE]


saved: dict = bn.session_state.setdefault("saved", {})
bn.title("Review queue")
name = bn.selectbox("Frame", list(FRAMES), key="frame")

with bn.form("review"):
    state = bn.ext.image_annotator(
        f"Frame of {name}",
        frame(name),
        saved.get(name, predictions(name)),
        labels=LABELS,
        key=f"review-{name}",
        help="P draws the outline of the damage; Enter or a double click closes it.",
        width=WIDTH,
    )
    if bn.form_submit_button("Save", type="primary"):
        saved[name] = state.annotations
        bn.session_state.last = name

if last := bn.session_state.get("last"):
    bn.subheader(f"Saved: frame of {last}")
    bn.ext.image_annotator(
        f"Frame of {last}, as saved",
        frame(last),
        saved[last],
        labels=LABELS,
        disabled=True,
        key=f"saved-{last}",
        width=WIDTH,
    )
    bn.download_button(
        "Download every saved frame",
        data=json.dumps(saved, indent=2),
        file_name="review.json",
        mime="application/json",
    )
bn.caption(
    "Correct the boxes, outline the damage on the 10:41:37 frame, then Save: "
    "nothing reaches the app before. The `id` and `meta` each shape carries "
    "come back with it."
)
