# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Annotating an image, a Blitnoï extension (docs/specs/speci_issue_875.md):
the value, its identity, the errors, AppTest, and the conversions."""

import json
import logging
import subprocess
import sys

import pytest

from blitnoi.testing.v1 import AppTest

HEADER = """
import json
import numpy as np
import blitnoi as bn

image = np.zeros((100, 200, 3), dtype=np.uint8)
bn.session_state.setdefault("changes", 0)


def changed():
    bn.session_state.changes += 1
"""
VALUE = [
    {
        "type": "box",
        "bbox": [10, 20, 100, 50],
        "label": "car",
        "id": "b",
        "meta": {"score": 0.9},
    },
    {"type": "polygon", "points": [[0, 0], [10, 0], [5, 5]]},
    {"type": "line", "points": [[1, 1], [2, 2], [3, 1]], "label": "road"},
    {"type": "point", "points": [[5, 6]], "meta": [1, 2]},
]


@pytest.mark.parametrize(
    "annotation",
    [
        {"type": "box", "points": [[1, 2]], "bbox": [1, 2, 3, 4]},
        {"type": "box", "bbox": [1e308, 0, 1e308, 1]},
        {"type": "line", "points": [[-1e308, 0], [1e308, 1]]},
        {"type": "point", "points": [[10**400, 0]]},
    ],
)
def test_malformed_geometry_is_rejected_without_crashing(annotation):
    from blitnoi.errors import StreamlitAPIException
    from blitnoi.ext.image_annotator import _browser_value, _checked_value

    with pytest.raises(StreamlitAPIException):
        _checked_value([annotation])
    valid = {"type": "point", "points": [[1, 2]], "id": "good"}
    assert [shape["id"] for shape in _browser_value([annotation, valid])] == ["good"]


def app(call: str, before: str = "") -> AppTest:
    return AppTest.from_string(
        f"{HEADER}{before}state = {call}\n"
        "bn.text(json.dumps(state.annotations))\n"
        "bn.text(str(bn.session_state.changes))\n"
    ).run()


def shown(at: AppTest) -> list[dict]:
    return json.loads(at.text[0].value)


def widget(at: AppTest):
    return at.get("image_annotator")[0]


def test_the_value_comes_back_in_the_widget_s_form():
    at = app(f"bn.ext.image_annotator('Shapes', image, {VALUE!r}, key='a')")

    assert not at.exception
    assert shown(at) == [
        {
            "type": "box",
            "points": [[10.0, 20.0], [110.0, 70.0]],
            "bbox": [10.0, 20.0, 100.0, 50.0],
            "label": "car",
            "id": "b",
            "meta": {"score": 0.9},
        },
        {
            "type": "polygon",
            "points": [[0.0, 0.0], [10.0, 0.0], [5.0, 5.0]],
            "bbox": [0.0, 0.0, 10.0, 5.0],
            "label": None,
            "id": "1",
            "meta": None,
        },
        {
            "type": "line",
            "points": [[1.0, 1.0], [2.0, 2.0], [3.0, 1.0]],
            "bbox": [1.0, 1.0, 2.0, 1.0],
            "label": "road",
            "id": "2",
            "meta": None,
        },
        {
            "type": "point",
            "points": [[5.0, 6.0]],
            "bbox": [5.0, 6.0, 0.0, 0.0],
            "label": None,
            "id": "3",
            "meta": [1, 2],
        },
    ]


def test_the_state_reads_by_key_and_attribute():
    at = AppTest.from_string(
        HEADER + "state = bn.ext.image_annotator('Shapes', image, key='a')\n"
        "bn.text(f'{state.image_width}x{state[\"image_height\"]} {len(state.annotations)}')\n"
        "bn.text(type(bn.session_state.a).__name__)\n"
    ).run()

    assert at.text[0].value == "200x100 0"
    assert at.text[1].value == "ImageAnnotationState"


def test_the_output_is_valid_input():
    at = app(f"bn.ext.image_annotator('Shapes', image, {VALUE!r})")
    first = shown(at)

    again = app(f"bn.ext.image_annotator('Shapes', image, {first!r})")

    assert shown(again) == first


def test_a_box_given_the_other_way_round_is_normalized():
    at = app(
        "bn.ext.image_annotator('Shapes', image, "
        "[{'type': 'box', 'points': [[50, 60], [10, 20]]}])"
    )

    assert shown(at)[0]["points"] == [[10.0, 20.0], [50.0, 60.0]]


def test_the_browser_s_edit_is_the_value_and_calls_on_change_once():
    at = app(
        f"bn.ext.image_annotator('Shapes', image, {VALUE!r}, key='a', "
        "on_change=changed)"
    )
    edited = [dict(shown(at)[0], points=[[20, 30], [60, 90]], bbox=[20, 30, 40, 60])]

    widget(at).set_value(edited).run()

    assert shown(at)[0]["points"] == [[20.0, 30.0], [60.0, 90.0]]
    assert shown(at)[0]["bbox"] == [20.0, 30.0, 40.0, 60.0]
    assert (shown(at)[0]["id"], shown(at)[0]["meta"]) == ("b", {"score": 0.9})
    assert at.text[1].value == "1"
    assert at.session_state["a"].annotations == shown(at)

    at.run()

    assert at.text[1].value == "1"


def test_a_keyed_widget_keeps_the_edits_when_value_changes():
    script = (
        "value = [{'type': 'point', 'points': [[bn.session_state.get('x', 1), 1]]}]\n"
    )
    at = app("bn.ext.image_annotator('Shapes', image, value, key='a')", script)
    widget(at).set_value([{"type": "point", "points": [[9, 9]], "id": "e"}]).run()
    at.session_state["x"] = 5
    at.run()

    assert [s["id"] for s in shown(at)] == ["e"]


def test_a_new_image_starts_again_from_value():
    before = (
        "image = np.full((100, 200, 3), bn.session_state.get('shade', 0), "
        "dtype=np.uint8)\n"
    )
    at = app(
        "bn.ext.image_annotator('Shapes', image, [{'type': 'point', "
        "'points': [[1, 1]], 'id': 'v'}], key='a')",
        before,
    )
    widget(at).set_value([{"type": "point", "points": [[9, 9]], "id": "e"}]).run()
    assert [s["id"] for s in shown(at)] == ["e"]

    at.session_state["shade"] = 50
    at.run()

    assert [s["id"] for s in shown(at)] == ["v"]


def test_without_a_key_new_labels_start_again():
    before = "labels = bn.session_state.get('labels', ['car'])\n"
    at = app("bn.ext.image_annotator('Shapes', image, labels=labels)", before)
    widget(at).set_value([{"type": "point", "points": [[9, 9]], "id": "e"}]).run()
    assert len(shown(at)) == 1

    at.session_state["labels"] = ["car", "bike"]
    at.run()

    assert shown(at) == []


def test_session_state_sets_the_value_before_the_call():
    before = (
        "if bn.session_state.get('load'):\n"
        "    bn.session_state.load = False\n"
        "    bn.session_state.a = [{'type': 'point', 'points': [[3, 4]], 'id': 'z'}]\n"
    )
    at = app("bn.ext.image_annotator('Shapes', image, key='a')", before)
    widget(at).set_value([{"type": "point", "points": [[9, 9]], "id": "e"}]).run()
    rev = widget(at)._data["rev"]

    at.session_state["load"] = True
    at.run()

    assert [s["id"] for s in shown(at)] == ["z"]
    # A new revision: the browser replaces its shapes, and what it still
    # sends for the old one is set aside.
    assert widget(at)._data["rev"] == rev + 1
    assert widget(at)._data["value"][0]["id"] == "z"
    at.run()
    assert [s["id"] for s in shown(at)] == ["z"]


def test_session_state_is_checked_like_value():
    before = "bn.session_state.a = [{'type': 'circle'}]\n"
    at = app("bn.ext.image_annotator('Shapes', image, key='a')", before)

    assert at.exception
    assert "Annotation 0 has type 'circle'" in at.exception[0].value


def test_session_state_accepts_an_annotation_state_as_a_new_revision():
    at = app(
        "bn.ext.image_annotator('Shapes', image, key='a')",
        "if bn.session_state.get('load'):\n"
        "    bn.session_state.a = bn.ext.ImageAnnotationState(\n"
        "        [{'type': 'point', 'points': [[3, 4]], 'id': 'z'}], 200, 100)\n",
    )
    rev = widget(at)._data["rev"]
    at.session_state["load"] = True
    at.run()
    assert not at.exception
    assert widget(at)._data["rev"] == rev + 1
    assert widget(at)._data["value"][0]["id"] == "z"


def test_form_validator_can_name_the_annotator_and_refuse_its_clear():
    at = AppTest.from_string(
        HEADER + "def check():\n"
        "    return {'a': 'Add a shape.'} if not bn.session_state.a.annotations else None\n"
        "with bn.form('f', clear_on_submit=True, validator=check):\n"
        "    state = bn.ext.image_annotator('Shapes', image, key='a')\n"
        "    sent = bn.form_submit_button('Send')\n"
        "bn.text(str(sent))\n"
    ).run()
    rev = widget(at)._data["rev"]
    at.button[0].click().run()
    assert not at.exception
    assert at.text[0].value == "False"
    assert widget(at)._data["rev"] == rev
    assert [error.value for error in at.error] == [
        "Add a shape.",
        "This form was not submitted. Fix the 1 error in the form and submit again.",
    ]
    widget(at).set_value([{"type": "point", "points": [[2, 3]]}])
    at.button[0].click().run()
    assert not at.exception
    assert not at.error
    assert at.text[0].value == "True"
    assert widget(at)._data["rev"] == rev + 1


def test_a_form_sends_the_edits_on_submission_and_clears_if_asked():
    at = AppTest.from_string(
        HEADER + "with bn.form('f', clear_on_submit=True):\n"
        "    state = bn.ext.image_annotator('Shapes', image, "
        "[{'type': 'point', 'points': [[1, 1]], 'id': 'v'}], key='a')\n"
        "    bn.form_submit_button('Send')\n"
        "bn.text(json.dumps(state.annotations))\n"
    ).run()
    widget(at).set_value([{"type": "point", "points": [[9, 9]], "id": "e"}])
    at.button[0].click().run()

    # The run sees what was submitted; the browser goes back to `value`.
    assert [s["id"] for s in json.loads(at.text[0].value)] == ["e"]
    assert [s["id"] for s in widget(at)._data["value"]] == ["v"]
    at.run()
    assert [s["id"] for s in json.loads(at.text[0].value)] == ["v"]


def test_on_change_inside_a_form_is_refused():
    at = AppTest.from_string(
        HEADER + "with bn.form('f'):\n"
        "    bn.ext.image_annotator('Shapes', image, on_change=changed)\n"
        "    bn.form_submit_button('Send')\n"
    ).run()

    assert at.exception
    assert "on_change" in at.exception[0].value or "callback" in at.exception[0].value


def test_a_disabled_widget_cannot_be_set():
    at = app("bn.ext.image_annotator('Shapes', image, disabled=True)")

    assert widget(at).disabled
    with pytest.raises(Exception, match="disabled"):
        widget(at).set_value([])


def test_apptest_reports_the_options():
    at = app(
        "bn.ext.image_annotator('Shapes', image, labels={'car': 'red', 'bike': None}, "
        "shape_types=['polygon', 'box'])"
    )

    assert widget(at).label == "Shapes"
    assert widget(at).labels == ["car", "bike"]
    assert widget(at).shape_types == ["box", "polygon"]
    assert not widget(at).disabled


@pytest.mark.parametrize(
    ("call", "message", "error_id"),
    [
        (
            "bn.ext.image_annotator('x', [image, image])",
            "`image_annotator` takes a single image, not a list. Call it once per image.",
            "image-annotator-multiple-images",
        ),
        (
            "bn.ext.image_annotator('x', '<svg xmlns=\"http://www.w3.org/2000/svg\"></svg>')",
            (
                "`image_annotator` cannot annotate SVG images: pass a raster image (PNG, "
                "JPEG, WebP, NumPy array or PIL image)."
            ),
            "image-annotator-svg-image",
        ),
        (
            "bn.ext.image_annotator('x', image, shape_types=[])",
            (
                '`shape_types` must be one or more of "box", "polygon", "line" and '
                '"point", not [].'
            ),
            "image-annotator-invalid-shape-types",
        ),
        (
            "bn.ext.image_annotator('x', image, shape_types=['circle'])",
            (
                '`shape_types` must be one or more of "box", "polygon", "line" and '
                "\"point\", not ['circle']."
            ),
            "image-annotator-invalid-shape-types",
        ),
        (
            "bn.ext.image_annotator('x', image, labels=[])",
            "`labels` must be a non-empty sequence of non-empty strings, or None.",
            "image-annotator-invalid-labels",
        ),
        (
            "bn.ext.image_annotator('x', image, labels=['car', ''])",
            "`labels` must be a non-empty sequence of non-empty strings, or None.",
            "image-annotator-invalid-labels",
        ),
        (
            "bn.ext.image_annotator('x', image, labels=['car', 'car'])",
            '`labels` contains "car" more than once.',
            "image-annotator-duplicate-labels",
        ),
        (
            "bn.ext.image_annotator('x', image, labels={'car': 'pink'})",
            (
                'The color of label "car" must be a CSS hex color or one of red, orange, '
                'yellow, green, blue, violet, gray, primary, not "pink".'
            ),
            "image-annotator-invalid-label-color",
        ),
        (
            "bn.ext.image_annotator('x', image, 5)",
            "`value` must be a list of annotations (dicts), not int.",
            "image-annotator-invalid-value",
        ),
        (
            "bn.ext.image_annotator('x', image, [5])",
            "`value` must be a list of annotations (dicts), not int.",
            "image-annotator-invalid-value",
        ),
        (
            "bn.ext.image_annotator('x', image, [{'points': [[1, 2]]}])",
            'Annotation 0 has type None: expected "box", "polygon", "line" or "point".',
            "image-annotator-invalid-annotation-type",
        ),
        (
            "bn.ext.image_annotator('x', image, [{'type': 'polygon', 'points': [[1, 2], [3, 4]]}])",
            "Annotation 0 (polygon) needs 3 or more points as [x, y] pairs of finite numbers.",
            "image-annotator-invalid-points",
        ),
        (
            "bn.ext.image_annotator('x', image, [{'type': 'point', 'points': [[1, float('nan')]]}])",
            "Annotation 0 (point) needs 1 points as [x, y] pairs of finite numbers.",
            "image-annotator-invalid-points",
        ),
        (
            "bn.ext.image_annotator('x', image, [{'type': 'box', 'bbox': [1, 2, 3]}])",
            "Annotation 0 (box) needs 2 points as [x, y] pairs of finite numbers.",
            "image-annotator-invalid-points",
        ),
        (
            (
                "bn.ext.image_annotator('x', image, [{'type': 'box', 'bbox': [0, 0, 5, 5], "
                "'points': [[0, 0], [4, 4]]}])"
            ),
            (
                "Annotation 0 (box) has both `points` and `bbox`, and they describe "
                "different boxes. Give one of them."
            ),
            "image-annotator-conflicting-box",
        ),
        (
            (
                "bn.ext.image_annotator('x', image, [{'type': 'point', 'points': [[1, 1]], 'id': 'a'}, "
                "{'type': 'point', 'points': [[1, 1]], 'id': 'a'}])"
            ),
            'Annotations 0 and 1 have the same id "a".',
            "image-annotator-duplicate-id",
        ),
        (
            (
                "bn.ext.image_annotator('x', image, [{'type': 'point', 'points': [[1, 1]], "
                "'meta': object()}])"
            ),
            "The `meta` of annotation 0 must be JSON-serializable.",
            "image-annotator-invalid-meta",
        ),
        (
            (
                "bn.ext.image_annotator('x', image, [{'type': 'point', 'points': [[1, 1]], "
                "'meta': {'n': 2**70}}])"
            ),
            "The `meta` of annotation 0 must be JSON-serializable.",
            "image-annotator-invalid-meta",
        ),
    ],
)
def test_what_the_widget_refuses(call, message, error_id):
    import numpy as np

    import blitnoi as bn
    from blitnoi.errors import StreamlitAPIException

    at = app(call)

    assert at.exception, "the call should have raised"
    assert at.exception[0].value == message
    # The same error, raised where it can be caught.
    with pytest.raises(StreamlitAPIException) as info:
        eval(call, {"bn": bn, "image": np.zeros((4, 4, 3), dtype=np.uint8)})
    assert info.value.error_id == error_id


def test_the_widget_and_its_conversions_are_only_under_ext():
    import blitnoi as bn

    for name in ("image_annotator", "to_coco", "to_yolo", "from_coco", "from_yolo"):
        assert not hasattr(bn, name)
        assert getattr(bn.ext, name).__doc__
    assert "Blitnoï extension" in bn.ext.image_annotator.__doc__


def test_nothing_is_registered_until_the_widget_is_drawn():
    code = (
        "import blitnoi as bn, sys\n"
        "from blitnoi.components.v2.component_manager import get_bidi_component_manager\n"
        "assert 'blitnoi.ext' not in sys.modules\n"
        "bn.ext.to_yolo({'annotations': [], 'image_width': 1, 'image_height': 1}, [])\n"
        "print(get_bidi_component_manager().get('blitnoi.image_annotator'))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "None"


# -- Conversions --------------------------------------------------------------


def state(annotations, width=200, height=100, labels=("car", "bike")):
    from blitnoi.ext import ImageAnnotationState
    from blitnoi.ext.image_annotator import _checked_value

    return ImageAnnotationState(_checked_value(annotations), width, height, labels)


def test_to_yolo_normalizes_boxes():
    import blitnoi as bn

    box = state([{"type": "box", "bbox": [10, 20, 100, 50], "label": "car"}])

    assert bn.ext.to_yolo(box, ["car"]) == ["0 0.300000 0.450000 0.500000 0.500000"]
    # The widget's labels are the default classes.
    assert bn.ext.to_yolo(box) == ["0 0.300000 0.450000 0.500000 0.500000"]


def test_yolo_round_trips():
    import blitnoi as bn

    shapes = state(
        [
            {"type": "box", "bbox": [10.25, 20.5, 100.75, 50], "label": "car"},
            {"type": "polygon", "points": [[1, 2], [30, 4], [10, 50]], "label": "bike"},
        ]
    )
    back = bn.ext.from_yolo(bn.ext.to_yolo(shapes), ["car", "bike"], 200, 100)

    again = state(back)
    for got, want in zip(again["annotations"], shapes["annotations"], strict=True):
        assert got["type"] == want["type"]
        assert got["label"] == want["label"]
        for (gx, gy), (wx, wy) in zip(got["points"], want["points"], strict=True):
            assert abs(gx - wx) <= 0.01
            assert abs(gy - wy) <= 0.01


def test_yolo_leaves_points_and_lines_out(caplog):
    import blitnoi as bn

    shapes = state(
        [
            {"type": "point", "points": [[1, 1]], "label": "car"},
            {"type": "line", "points": [[1, 1], [2, 2]], "label": "car"},
        ]
    )
    with caplog.at_level(logging.WARNING):
        assert bn.ext.to_yolo(shapes) == []
    assert "2 points and lines left out" in caplog.text


def test_to_coco_gives_a_triangle_s_segmentation_bbox_and_area(caplog):
    import blitnoi as bn

    shapes = state(
        [
            {"type": "polygon", "points": [[0, 0], [10, 0], [0, 10]], "label": "bike"},
            {"type": "box", "bbox": [1, 2, 3, 4], "label": "car", "id": "b"},
            {"type": "point", "points": [[5, 6]], "label": "car"},
            {"type": "line", "points": [[1, 1], [2, 2]], "label": "car"},
        ]
    )
    with caplog.at_level(logging.WARNING):
        coco = bn.ext.to_coco(shapes, image_id=7)

    assert coco["images"] == [{"id": 7, "width": 200, "height": 100}]
    assert coco["categories"] == [{"id": 1, "name": "car"}, {"id": 2, "name": "bike"}]
    # pylint: disable-next=unbalanced-tuple-unpacking
    triangle, box, point = coco["annotations"]
    assert triangle["segmentation"] == [[0, 0, 10, 0, 0, 10]]
    assert triangle["bbox"] == [0, 0, 10, 10]
    assert triangle["area"] == 50
    assert (box["bbox"], box["area"], box["category_id"]) == ([1, 2, 3, 4], 12, 1)
    assert (point["keypoints"], point["num_keypoints"]) == ([5, 6, 2], 1)
    assert "1 lines left out" in caplog.text

    back = bn.ext.from_coco(coco["annotations"], coco["categories"])
    assert [a["type"] for a in back] == ["polygon", "box", "point"]
    assert state(back)["annotations"][1]["bbox"] == [1, 2, 3, 4]


def test_an_unknown_label_cannot_be_exported():
    import blitnoi as bn
    from blitnoi.errors import StreamlitAPIException

    shapes = state([{"type": "box", "bbox": [1, 2, 3, 4], "label": "truck", "id": "t"}])

    with pytest.raises(StreamlitAPIException) as info:
        bn.ext.to_yolo(shapes)
    assert str(info.value) == (
        "Annotation \"t\" has label 'truck', which is not in `classes`."
    )
    assert info.value.error_id == "annotation-export-unknown-label"


def test_a_box_whose_bbox_misses_its_corners_by_a_rounding_is_kept():
    """The browser sends a box's corners and its bbox, each rounded to a
    hundredth of a pixel: y + h may miss the bottom edge by a float's error,
    and the box is the same."""
    from blitnoi.ext.image_annotator import _browser_value, _checked_value

    box = {
        "type": "box",
        "points": [[454.55, 136.36], [522.73, 181.82]],
        "bbox": [454.55, 136.36, 68.18, 45.46],
        "label": None,
        "id": "b",
        "meta": None,
    }
    assert 136.36 + 45.46 != 181.82
    (kept,) = _browser_value([box])
    assert kept["points"] == box["points"]
    assert kept["bbox"] == box["bbox"]
    assert _checked_value([box])[0]["points"] == box["points"]
    # A hundredth more than the rounding is another box.
    assert _browser_value([{**box, "bbox": [454.55, 136.36, 68.18, 45.48]}]) == []


def test_two_boxes_drawn_in_a_row_both_reach_the_script():
    at = app("bn.ext.image_annotator('Shapes', image, key='a')")
    first = {
        "type": "box",
        "points": [[113.64, 90.91], [181.82, 136.36]],
        "bbox": [113.64, 90.91, 68.18, 45.45],
        "id": "a",
    }
    second = {
        "type": "box",
        "points": [[454.55, 136.36], [522.73, 181.82]],
        "bbox": [454.55, 136.36, 68.18, 45.46],
        "id": "b",
    }
    widget(at).set_value([first]).run()
    widget(at).set_value([first, second]).run()
    assert [shape["id"] for shape in widget(at).value.annotations] == ["a", "b"]
