# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The widget of the 3D viewer of pythonocc shapes (docs/specs/occ_viewer.md,
§7.3 step 3): `bn.ext.occ_viewer`, its state and events, `value` and
session state, the mesh cache, the errors, and AppTest."""

import importlib
import pickle
import subprocess
import sys

import pytest

pytest.importorskip("OCC.Core.BRepPrimAPI")
pytest.importorskip("google.protobuf")

from blitnoi.testing.v1 import AppTest

# The module, which `bn.ext.occ_viewer`, the function, hides.
occ_module = importlib.import_module("blitnoi.ext.occ_viewer")

HEADER = """
import blitnoi as bn
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCC.Extend.TopologyUtils import TopologyExplorer



@bn.cache_resource
def shapes():
    return BRepPrimAPI_MakeBox(10, 20, 30).Shape(), BRepPrimAPI_MakeCylinder(5, 10).Shape()


box, cylinder = shapes()
bn.session_state.setdefault("changes", 0)
bn.session_state.setdefault("selects", [])


def changed():
    bn.session_state.changes += 1


def selected():
    event = bn.session_state.v.event
    bn.session_state.selects.append(event.action if event else None)
"""
FOOTER = """
bn.text(f"items={[(i.shape, i.kind, i.index) for i in state.items]}")
bn.text(f"event={state.event and (state.event.action, state.event.item)}")
"""


def app(call: str, before: str = "") -> AppTest:
    return AppTest.from_string(HEADER + before + "state = " + call + FOOTER).run()


def widget(at: AppTest):
    return at.get("occ_viewer")[0]


def ids(state) -> list[tuple]:
    return [(item.shape, item.kind, item.index) for item in state.items]


def test_a_box_shows_with_no_selection():
    at = app("bn.ext.occ_viewer('Box', box, key='v')")
    assert not at.exception
    viewer = widget(at)
    assert viewer.label == "Box"
    assert viewer.selectable == ["face", "edge", "vertex"]
    assert len(viewer.shapes) == 1
    assert viewer.shapes[0]["url"].startswith("/media/")
    assert viewer._data["value"] == []
    assert viewer._data["rev"] == 0
    for option in ("showTrihedron", "showGrid", "showShadows"):
        assert viewer._data[option] is False
    assert at.text[0].value == "items=[]"
    assert at.text[1].value == "event=None"


def test_a_click_selects_and_resolves_to_the_explorer_s_sub_shape():
    """AC-1: the ids resolve to the sub-shapes of TopologyExplorer."""
    at = app(
        "bn.ext.occ_viewer('Box', box, key='v', on_change=changed, on_select=selected)"
    )
    for index in range(6):
        widget(at).click(
            {"shape": 0, "kind": "face", "index": index},
            point=[1, 2, 3],
            normal=[0, 0, 1],
        ).run()
        assert not at.exception
        assert at.text[0].value == f"items={[(0, 'face', index)]}"
    assert at.session_state.changes == 6
    assert at.session_state.selects == ["replace"] * 6

    script = HEADER + (
        "state = bn.ext.occ_viewer('Box', box, key='v')\n"
        "faces = list(TopologyExplorer(box).faces())\n"
        "edges = list(TopologyExplorer(box).edges())\n"
        "for item in state.items:\n"
        "    expected = (faces if item.kind == 'face' else edges)[item.index]\n"
        "    bn.text(f'same={item.resolve().IsSame(expected)} {type(item.resolve()).__name__}')\n"
        "if state.event:\n"
        "    bn.text(f'point={state.event.point} normal={state.event.normal}')\n"
    )
    at = AppTest.from_string(script).run()
    widget(at).click({"shape": 0, "kind": "face", "index": 4}, point=[5, 10, 0]).run()
    widget(at).click(
        {"shape": 0, "kind": "edge", "index": 7}, add=True, point=[0, 0, 1]
    ).run()
    texts = [text.value for text in at.text]
    assert texts == [
        "same=True TopoDS_Face",
        "same=True TopoDS_Edge",
        "point=(0.0, 0.0, 1.0) normal=None",
    ]


def test_the_event_lasts_one_run():
    at = app("bn.ext.occ_viewer('Box', box, key='v')")
    widget(at).click({"shape": 0, "kind": "vertex", "index": 2}).run()
    assert at.text[1].value == (
        "event=('replace', OccItem(shape=0, kind='vertex', index=2, name=None, "
        "point=None))"
    )
    at.run()
    assert at.text[0].value == "items=[(0, 'vertex', 2)]"
    assert at.text[1].value == "event=None"


def test_modifiers_add_and_remove_and_the_background_clears():
    at = app("bn.ext.occ_viewer('Box', box, key='v', on_select=selected)")
    widget(at).click({"shape": 0, "kind": "face", "index": 0}).run()
    widget(at).click({"shape": 0, "kind": "face", "index": 1}, add=True).run()
    widget(at).click({"shape": 0, "kind": "face", "index": 0}, add=True).run()
    assert at.text[0].value == "items=[(0, 'face', 1)]"
    widget(at).click(None).run()
    assert at.text[0].value == "items=[]"
    assert at.session_state.selects == ["replace", "add", "remove", "clear"]


def test_session_state_sets_the_selection_and_a_click_adds_to_it():
    """AC-5."""
    before = (
        "if 'set' not in bn.session_state:\n"
        "    bn.session_state.set = True\n"
        "    bn.session_state.v = [{'shape': 0, 'kind': 'face', 'index': i} "
        "for i in (1, 3, 5)]\n"
    )
    at = app("bn.ext.occ_viewer('Box', box, key='v')", before)
    assert not at.exception
    viewer = widget(at)
    assert viewer._data["rev"] == 1
    assert [item["index"] for item in viewer._data["value"]] == [1, 3, 5]
    assert at.text[0].value == "items=[(0, 'face', 1), (0, 'face', 3), (0, 'face', 5)]"
    viewer.click({"shape": 0, "kind": "face", "index": 0}, add=True).run()
    assert ids(at.session_state.v) == [
        (0, "face", 1),
        (0, "face", 3),
        (0, "face", 5),
        (0, "face", 0),
    ]
    assert at.text[1].value.startswith(
        "event=('add', OccItem(shape=0, kind='face', index=0"
    )


def test_value_shows_a_selection_and_drops_unknown_ids_with_a_warning():
    at = app(
        "bn.ext.occ_viewer('Box', box, value=[{'shape': 0, 'kind': 'edge', "
        "'index': 11}, {'shape': 0, 'kind': 'face', 'index': 6}, "
        "{'shape': 1, 'kind': 'face', 'index': 0}])"
    )
    assert not at.exception
    assert at.text[0].value == "items=[(0, 'edge', 11)]"
    assert "face 6 of shape 0, face 0 of shape 1" in at.warning[0].value


def test_a_rerun_keeps_the_mesh_and_the_selection_and_a_new_shape_clears_it(
    monkeypatch,
):
    """AC-6."""
    occ_module._MESHES.clear()
    calls = []
    from blitnoi.ext._occ_viewer import mesh

    original = mesh.mesh

    def counted(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(mesh, "mesh", counted)
    at = app(
        "bn.ext.occ_viewer('Model', cylinder if bn.session_state.get('other') "
        "else box, key='v')"
    )
    fingerprint = widget(at).fingerprint
    widget(at).click({"shape": 0, "kind": "face", "index": 2}).run()
    at.run()
    at.run()
    assert len(calls) == 1
    assert at.text[0].value == "items=[(0, 'face', 2)]"
    assert widget(at).fingerprint == fingerprint

    at.session_state.other = True
    at.run()
    assert len(calls) == 2
    assert widget(at).fingerprint != fingerprint
    assert at.text[0].value == "items=[]"


def test_a_browser_selection_of_another_model_is_ignored():
    at = app("bn.ext.occ_viewer('Box', box, key='v')")
    viewer = widget(at)
    viewer._data["fingerprint"] = "another"
    viewer.click({"shape": 0, "kind": "face", "index": 1}).run()
    assert at.text[0].value == "items=[]"
    assert at.text[1].value == "event=None"


def test_single_mode_keeps_one_item():
    at = app(
        "bn.ext.occ_viewer('Box', box, selection_mode='single', value=[{'shape': 0, "
        "'kind': 'face', 'index': 1}, {'shape': 0, 'kind': 'face', 'index': 2}])"
    )
    assert at.text[0].value == "items=[(0, 'face', 1)]"
    widget(at).click({"shape": 0, "kind": "face", "index": 3}, add=True).run()
    assert at.text[0].value == "items=[(0, 'face', 3)]"


def test_shapes_take_names_colors_and_options():
    """FR-2 and FR-3: a list of shapes and OccShape, and the dict of
    read_step_file_with_names_colors."""
    at = app(
        "bn.ext.occ_viewer('Parts', [box, bn.ext.OccShape(cylinder, name='Pin', "
        "color=(1, 0, 0), transparency=0.5, edge_color='navy', selectable=False)], "
        "selectable='face', show_edges=False, show_vertices=True, show_trihedron=True, "
        "show_grid=True, show_shadows=True, height=300)"
    )
    assert not at.exception
    viewer = widget(at)
    first, second = viewer.shapes
    assert first["name"] is None
    assert first["color"] is None
    assert second["name"] == "Pin"
    assert second["color"] == "#ff0000"
    assert second["edgeColor"] == "navy"
    assert second["transparency"] == 0.5
    assert second["selectable"] is False
    assert viewer.selectable == ["face"]
    assert viewer._data["showEdges"] is False
    assert viewer._data["showVertices"] is True
    assert viewer._data["height"] == 300
    for option in ("showTrihedron", "showGrid", "showShadows"):
        assert viewer._data[option] is True

    before = (
        "from OCC.Core.Quantity import Quantity_Color, Quantity_TOC_sRGB\n"
        "parts = {box: ['Block', Quantity_Color(0, 0.5, 1, Quantity_TOC_sRGB)], "
        "cylinder: ['Pin', Quantity_Color(1, 1, 0, Quantity_TOC_sRGB)]}\n"
    )
    at = app("bn.ext.occ_viewer('Step', parts, key='v')", before)
    assert [(s["name"], s["color"]) for s in widget(at).shapes] == [
        ("Block", "#0080ff"),
        ("Pin", "#ffff00"),
    ]
    widget(at).click({"shape": 1, "kind": "face", "index": 0}).run()
    assert at.session_state.v.items[0].name == "Pin"


@pytest.mark.parametrize(
    ("call", "error_id"),
    [
        ("bn.ext.occ_viewer('X', 'box')", "occ-viewer-not-a-shape"),
        ("bn.ext.occ_viewer('X', [box, 3])", "occ-viewer-not-a-shape"),
        ("bn.ext.occ_viewer('X', [])", "occ-viewer-not-a-shape"),
        (
            (
                "bn.ext.occ_viewer('X', __import__('OCC.Core.TopoDS', "
                "fromlist=['x']).TopoDS_Shape())"
            ),
            "occ-viewer-null-shape",
        ),
        (
            "bn.ext.occ_viewer('X', box, selectable=('face', 'solid'))",
            "occ-viewer-kind",
        ),
        (
            "bn.ext.occ_viewer('X', box, selection_mode='many')",
            "occ-viewer-selection-mode",
        ),
        ("bn.ext.occ_viewer('X', box, mesh_quality=0)", "occ-viewer-mesh-quality"),
        ("bn.ext.occ_viewer('X', box, height='tall')", "occ-viewer-height"),
        (
            "bn.ext.occ_viewer('X', box, value=[('face', 1)])",
            "occ-viewer-invalid-value",
        ),
        (
            "bn.ext.occ_viewer('X', bn.ext.OccShape(box, color='', name='b'))",
            "occ-viewer-color",
        ),
        (
            "bn.ext.occ_viewer('X', bn.ext.OccShape(box, transparency=2))",
            "occ-viewer-transparency",
        ),
    ],
)
def test_errors(call, error_id):
    from blitnoi.errors import StreamlitAPIException

    assert app(call).exception, call

    with pytest.raises(StreamlitAPIException) as raised:
        exec(HEADER + call, {})
    assert raised.value.error_id == error_id


def options(monkeypatch, **values):
    """Sets the viewer's options as config.toml would."""
    get_option = occ_module._config.get_option
    monkeypatch.setattr(
        occ_module._config,
        "get_option",
        lambda key: values.get(key.rsplit(".", 1)[1]) or get_option(key),
    )


def test_a_model_over_the_triangle_limit_is_refused(monkeypatch):
    at = AppTest.from_string(HEADER + "bn.ext.occ_viewer('Box', box)\n")
    at.run()
    assert not at.exception
    options(monkeypatch, maxTriangles=5)
    at.run()
    assert "12 triangles" in at.exception[0].message
    assert "blitnoi.occviewer.maxTriangles" in at.exception[0].message


def test_disabled_shows_but_cannot_be_picked():
    from blitnoi.testing.v1.element_tree import AppTestError

    at = app("bn.ext.occ_viewer('Box', box, disabled=True)")
    assert widget(at).disabled
    with pytest.raises(AppTestError):
        widget(at).click({"shape": 0, "kind": "face", "index": 0})


def test_in_a_form_the_selection_waits_for_the_submission_and_sends_no_event():
    script = HEADER + (
        "with bn.form('f'):\n"
        "    state = bn.ext.occ_viewer('Box', box, key='v')\n"
        "    bn.form_submit_button('Go')\n" + FOOTER
    )
    at = AppTest.from_string(script).run()
    widget(at).click({"shape": 0, "kind": "face", "index": 2})
    at.run()
    assert at.text[0].value == "items=[]"
    widget(at).click({"shape": 0, "kind": "face", "index": 2})
    at.button[0].click().run()
    assert at.text[0].value == "items=[(0, 'face', 2)]"
    assert at.text[1].value == "event=None"


def test_items_compare_by_id_and_the_state_pickles():
    item = occ_module.OccItem(0, "face", 3, name="a", point=(1.0, 2.0, 3.0))
    assert item == occ_module.OccItem(0, "face", 3)
    assert item.to_dict() == {"shape": 0, "kind": "face", "index": 3}
    from blitnoi.errors import StreamlitAPIException

    with pytest.raises(StreamlitAPIException) as raised:
        item.resolve()
    assert raised.value.error_id == "occ-viewer-unbound-item"

    at = app("bn.ext.occ_viewer('Box', box, key='v')")
    widget(at).click({"shape": 0, "kind": "face", "index": 1}).run()
    state = at.session_state.v
    again = pickle.loads(pickle.dumps(state))
    assert ids(again) == [(0, "face", 1)]
    assert again.faces() == state.faces()
    assert again.edges() == []
    # The shapes are copies: their faces are equal in geometry, not the same.
    assert type(again.items[0].resolve()).__name__ == "TopoDS_Face"


def test_the_mesh_cache_keeps_to_its_byte_budget(monkeypatch):
    from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox

    cache = occ_module._MeshCache()
    shapes = [BRepPrimAPI_MakeBox(1, 2, 3 + n).Shape() for n in range(3)]
    first = cache.get(shapes[0], 1.0)
    assert cache.get(shapes[0], 1.0) is first
    options(monkeypatch, meshCacheBytes=2 * len(first.data) + 10)
    for shape in shapes:
        cache.get(shape, 1.0)
    assert len(cache._meshes) == 2
    assert (shapes[0], 1.0) not in cache._meshes
    # Another quality is another mesh; the same shape object is the key.
    assert cache.get(shapes[2], 2.0) is not cache.get(shapes[2], 1.0)


def test_blitnoi_imports_without_pythonocc_and_the_viewer_says_how_to_install_it():
    """AC-9."""
    code = (
        "import sys\n"
        "class Block:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'OCC' or name.startswith('OCC.'):\n"
        "            raise ImportError(name)\n"
        "sys.meta_path.insert(0, Block())\n"
        "import blitnoi as bn\n"
        "from blitnoi.ext.occ_viewer import _checked_shapes\n"
        "try:\n"
        "    _checked_shapes(object())\n"
        "except Exception as error:\n"
        "    print(error.error_id, 'conda install -c conda-forge pythonocc-core' in str(error))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "occ-viewer-no-pythonocc True"
