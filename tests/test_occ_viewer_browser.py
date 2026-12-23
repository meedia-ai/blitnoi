# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The bundle of the 3D viewer of pythonocc shapes in a browser
(docs/specs/occ_viewer.md, §7.3 step 2): the built viewer.js on its static
test page, fed with meshes that mesh.py writes, picks the faces, edges and
vertices of a box by their `TopologyExplorer` index."""

import io
from itertools import pairwise
from pathlib import Path

import pytest
from PIL import Image, ImageStat

pytest.importorskip("OCC.Core.BRepPrimAPI")

from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox

from blitnoi.ext._occ_viewer.mesh import mesh_shape

sync_api = pytest.importorskip("playwright.sync_api")

PACKAGE = Path(__file__).parents[1] / "python/blitnoi/ext/_occ_viewer"
ORIGIN = "http://occ-viewer.test"
# A box from (0, 0, 0) to (10, 20, 30): MapShapes gives its faces in the
# order x = 0, x = 10, y = 0, y = 20, z = 0, z = 30.
BOX = (10, 20, 30)
FACE_OF_VIEW = {"left": 0, "right": 1, "front": 2, "back": 3, "bottom": 4, "top": 5}


@pytest.fixture(scope="module")
def box():
    return mesh_shape(BRepPrimAPI_MakeBox(*(float(side) for side in BOX)).Shape())


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(
                args=["--enable-unsafe-swiftshader", "--use-angle=swiftshader"]
            )
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")
        yield browser
        browser.close()


@pytest.fixture(params=[1, 2], ids=["1x", "2x"])
def page(request, browser, box):
    """The test page, served from the package with no server, on the box, at
    one and two device pixels per CSS pixel."""
    # The toolbar's views jump, as for a user who prefers reduced motion,
    # so that a click right after one lands on the view; one test turns.
    page = browser.new_page(
        viewport={"width": 700, "height": 520},
        device_scale_factor=request.param,
        reduced_motion="reduce",
    )
    files = {
        "/viewer.js": ((PACKAGE / "viewer.js").read_bytes(), "text/javascript"),
        "/src/test.html": ((PACKAGE / "src/test.html").read_bytes(), "text/html"),
        "/src/box.ocv": (box.to_bytes(), "application/octet-stream"),
    }

    def serve(route):
        path = route.request.url.removeprefix(ORIGIN).split("?")[0]
        if path not in files:
            route.fulfill(status=404)
            return
        body, content_type = files[path]
        route.fulfill(body=body, content_type=content_type)

    page.route(f"{ORIGIN}/**", serve)
    errors = []
    # Playwright marks its handlers, which a builtin method cannot be.
    # pylint: disable-next=unnecessary-lambda
    page.on("pageerror", lambda error: errors.append(error))  # noqa: PLW0108
    # three.js reports a shader that does not compile on the console.
    page.on(
        "console",
        lambda message: message.type == "error" and errors.append(message.text),
    )
    page.goto(f"{ORIGIN}/src/test.html?mesh=box.ocv")
    page.wait_for_function("window.ready === true")
    if not page.evaluate(
        "() => !!document.createElement('canvas').getContext('webgl2')"
    ):
        pytest.skip("no WebGL 2 in this browser")
    yield page
    assert not errors
    page.close()


def frame(page):
    page.evaluate(
        "() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )


def view(page, name):
    page.evaluate("(name) => viewer.view(name)", name)
    frame(page)


def center(page):
    box = page.locator("canvas").bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def screen(page, point):
    """Where a point of the model shows, in the page's pixels."""
    found = page.evaluate("(point) => viewer.clientPoint(point)", list(point))
    return found["x"], found["y"]


def last_event(page):
    return page.evaluate("() => events.at(-1) ?? null")


def picked(event):
    item = event["item"]
    return item and (item["shape"], item["kind"], item["index"])


def edge_between(mesh, axis_values):
    """The index of the edge whose points all have the given coordinates,
    as {axis: value}."""
    for index, (first, count) in enumerate(mesh.edge_ranges):
        points = mesh.edge_nodes[first : first + count]
        if all(
            abs(points[:, axis] - value).max() < 1e-6
            for axis, value in axis_values.items()
        ):
            return index
    raise AssertionError(f"no edge at {axis_values}")


def vertex_at(mesh, point):
    for index, vertex in enumerate(mesh.vertices):
        if all(abs(vertex - point) < 1e-6):
            return index
    raise AssertionError(f"no vertex at {point}")


def test_the_bundle_imports_nothing(page):
    """Components v2 load inline JS as a blob: module, which resolves no
    import (§7.1)."""
    exported = page.evaluate(
        """async () => {
        const source = await (await fetch('/viewer.js')).text();
        const url = URL.createObjectURL(new Blob([source], {type: 'text/javascript'}));
        return Object.keys(await import(url)).sort();
    }"""
    )
    assert exported == ["KINDS", "Viewer", "default", "parseMesh"]


def test_a_click_on_each_face_of_a_box_gives_faces_0_to_5(page, box):
    assert page.evaluate("() => viewer.parts[0].mesh.header.faces") == 6
    found = {}
    for name, expected in FACE_OF_VIEW.items():
        view(page, name)
        page.mouse.click(*center(page))
        event = last_event(page)
        found[name] = picked(event)
        assert event["action"] == "replace"
        assert event["normal"] is not None
        # The point lies on the face's plane, and its normal is the face's.
        axis = expected // 2
        assert event["point"][axis] == pytest.approx(
            BOX[axis] * (expected % 2), abs=1e-4
        )
        assert abs(event["normal"][axis]) == pytest.approx(1, abs=1e-4)
    assert found == {name: (0, "face", index) for name, index in FACE_OF_VIEW.items()}
    assert sorted(item[2] for item in found.values()) == list(range(6))
    assert page.evaluate("() => viewer.selection") == [
        {"shape": 0, "kind": "face", "index": 5, "name": "box.ocv"}
    ]


def test_an_edge_comes_before_its_faces_and_a_vertex_before_its_edges(page, box):
    """AC-2: on the edge two faces share, a click gives the edge; within 6
    pixels of a corner, the vertex."""
    view(page, "iso")
    edge = edge_between(box, {0: BOX[0], 2: BOX[2]})
    x, y = screen(page, (BOX[0], BOX[1] / 2, BOX[2]))
    for dy in (-3, 0, 3):
        page.mouse.click(x, y + dy)
        assert picked(last_event(page)) == (0, "edge", edge)
    point = last_event(page)["point"]
    assert point[0] == pytest.approx(BOX[0], abs=1e-3)
    assert point[2] == pytest.approx(BOX[2], abs=1e-3)

    corner = (BOX[0], 0, BOX[2])
    vertex = vertex_at(box, corner)
    x, y = screen(page, corner)
    for dx, dy in ((0, 0), (4, 0), (-3, 3)):
        page.mouse.click(x + dx, y + dy)
        event = last_event(page)
        assert picked(event) == (0, "vertex", vertex)
        assert event["point"] == pytest.approx(list(corner))

    # Farther than 6 pixels, inside the top face, it is the face.
    x, y = screen(page, (BOX[0] / 2, BOX[1] / 2, BOX[2]))
    page.mouse.click(x, y)
    assert picked(last_event(page)) == (0, "face", 5)


def test_only_the_selectable_kinds_are_picked(page, box):
    view(page, "iso")
    page.evaluate("() => viewer.setOptions({selectable: ['face']})")
    frame(page)
    x, y = screen(page, (BOX[0], 0, BOX[2]))
    # Just inside the top face, by the corner.
    page.mouse.click(x - 2, y - 4)
    assert picked(last_event(page)) == (0, "face", 5)
    page.evaluate("() => viewer.setOptions({selectable: ['edge']})")
    frame(page)
    x, y = screen(page, (BOX[0] / 2, BOX[1] / 2, BOX[2]))
    page.mouse.click(x, y)
    # On a face that cannot be picked, the click is on the background.
    assert last_event(page)["action"] == "clear"


def test_modifiers_add_and_remove_and_the_background_clears(page):
    view(page, "iso")
    top = screen(page, (BOX[0] / 2, BOX[1] / 2, BOX[2]))
    front = screen(page, (BOX[0] / 2, 0, BOX[2] / 2))
    page.mouse.click(*top)
    page.keyboard.down("Shift")
    page.mouse.click(*front)
    page.keyboard.up("Shift")
    assert last_event(page)["action"] == "add"
    assert [item["index"] for item in page.evaluate("() => viewer.selection")] == [5, 2]
    page.keyboard.down("Control")
    page.mouse.click(*top)
    page.keyboard.up("Control")
    assert last_event(page)["action"] == "remove"
    assert [item["index"] for item in page.evaluate("() => viewer.selection")] == [2]
    assert (
        page.locator(".ocv-live").text_content()
        == "Face 5 of box.ocv deselected, 1 item"
    )

    canvas = page.locator("canvas").bounding_box()
    page.mouse.click(canvas["x"] + 5, canvas["y"] + canvas["height"] - 5)
    event = last_event(page)
    assert event["action"] == "clear"
    assert event["item"] is None
    assert page.evaluate("() => viewer.selection") == []

    page.mouse.click(*top)
    page.keyboard.press("Escape")
    assert last_event(page)["action"] == "clear"


def test_single_mode_ignores_the_modifiers(page):
    page.evaluate("() => viewer.setOptions({selectionMode: 'single'})")
    view(page, "iso")
    page.mouse.click(*screen(page, (BOX[0] / 2, BOX[1] / 2, BOX[2])))
    page.keyboard.down("Shift")
    page.mouse.click(*screen(page, (BOX[0] / 2, 0, BOX[2] / 2)))
    page.keyboard.up("Shift")
    assert last_event(page)["action"] == "replace"
    assert [item["index"] for item in page.evaluate("() => viewer.selection")] == [2]


def test_a_drag_orbits_and_does_not_select(page):
    view(page, "iso")
    before = page.evaluate("() => viewer.getCamera().position")
    x, y = center(page)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 40, y + 10, steps=5)
    page.mouse.up()
    frame(page)
    assert page.evaluate("() => events.length") == 0
    assert page.evaluate("() => viewer.getCamera().position") != before


def test_hover_shows_the_item_and_disabled_neither_hovers_nor_selects(page):
    view(page, "front")
    page.mouse.move(*center(page))
    page.wait_for_selector(".ocv-tooltip.ocv-shown")
    assert page.locator(".ocv-tooltip").text_content() == "Face 2 of box.ocv"
    page.mouse.move(5, 5)
    page.evaluate("() => viewer.setOptions({disabled: true})")
    page.mouse.move(*center(page))
    frame(page)
    assert not page.locator(".ocv-tooltip.ocv-shown").count()
    page.mouse.click(*center(page))
    assert page.evaluate("() => events.length") == 0


def test_the_projection_and_the_toolbar(page):
    view(page, "front")
    page.get_by_role("button", name="Switch to orthographic projection").click()
    assert page.evaluate("() => viewer.getCamera().projection") == "orthographic"
    frame(page)
    page.mouse.click(*center(page))
    assert picked(last_event(page)) == (0, "face", 2)
    page.get_by_role("button", name="Top view").click()
    frame(page)
    page.mouse.click(*center(page))
    assert picked(last_event(page)) == (0, "face", 5)
    page.get_by_role("button", name="Switch to perspective projection").click()
    assert page.evaluate("() => viewer.getCamera().projection") == "perspective"
    frame(page)
    page.mouse.click(*center(page))
    assert picked(last_event(page)) == (0, "face", 5)


def brightness(page, point):
    """The mean brightness, from 0 to 255, of the 5 by 5 pixels around a
    point of the page."""
    x, y = point
    shot = page.screenshot(clip={"x": x - 2, "y": y - 2, "width": 5, "height": 5})
    return ImageStat.Stat(Image.open(io.BytesIO(shot)).convert("L")).mean[0]


def test_the_trihedron_the_grid_and_the_shadows(page):
    """The axes in a corner, the grid and its step, and a shadow on the
    ground, none of which can be picked."""
    view(page, "top")
    assert not page.locator(".ocv-axis").first.is_visible()
    assert not page.locator(".ocv-grid-scale").is_visible()
    # In the shadow of the box's top, beside the box, seen from above: the
    # light comes from (-0.3, 0.3, 1), and moves the top by (9, -9) on the
    # ground.
    ground = screen(page, (14, -4, 0))
    lit = brightness(page, ground)

    page.evaluate(
        "() => viewer.setOptions({showTrihedron: true, showGrid: true, showShadows: true})"
    )
    frame(page)
    assert page.locator(".ocv-axis").all_text_contents() == ["X", "Y", "Z"]
    assert all(axis.is_visible() for axis in page.locator(".ocv-axis").all())
    # The box's bounding sphere has a radius of 18.7: about twenty cells
    # over 3.1 radii are 2.9 wide, and the step is the next of 1, 2 and 5.
    assert page.locator(".ocv-grid-scale").text_content() == "Grid 5"
    assert brightness(page, ground) < lit - 40

    # The ground is not picked: a click on it clears, and the faces are
    # picked as without it.
    page.mouse.click(*center(page))
    assert picked(last_event(page)) == (0, "face", 5)
    page.mouse.click(*ground)
    assert last_event(page)["action"] == "clear"
    for name, face in FACE_OF_VIEW.items():
        view(page, name)
        page.mouse.click(*center(page))
        assert picked(last_event(page)) == (0, "face", face)

    page.evaluate(
        "() => viewer.setOptions({showTrihedron: false, showGrid: false, showShadows: false})"
    )
    view(page, "top")
    assert not page.locator(".ocv-axis").first.is_visible()
    assert brightness(page, ground) == pytest.approx(lit, abs=3)


def direction(camera):
    """The unit vector from the camera's target to the camera."""
    offset = [p - t for p, t in zip(camera["position"], camera["target"], strict=True)]
    length = sum(c * c for c in offset) ** 0.5
    return [c / length for c in offset]


def turn_to(page, button):
    """Clicks a button of the toolbar, and the cameras of each frame until
    the turn it starts ends, with how long it took, in ms."""
    return page.evaluate(
        """async (name) => {
        const button = document.querySelector(`button[aria-label="${name}"]`);
        const began = performance.now();
        button.click();
        const cameras = [];
        while (viewer.moving) {
            await new Promise((resolve) => requestAnimationFrame(resolve));
            cameras.push(viewer.getCamera());
        }
        return {cameras, ms: performance.now() - began};
    }""",
        button,
    )


def test_the_toolbar_s_views_turn_quickly_to_their_direction(page):
    page.emulate_media(reduced_motion="no-preference")
    view(page, "top")
    turn = turn_to(page, "Front view")
    assert turn["ms"] < 1000
    cameras = turn["cameras"]
    assert len(cameras) >= 3
    # Each frame is nearer the front view than the one before: one turn,
    # with no detour, and ends on it.
    front = (0, -1, 0)
    gaps = [
        1 - sum(a * b for a, b in zip(direction(camera), front, strict=True))
        for camera in cameras
    ]
    assert all(later <= earlier + 1e-9 for earlier, later in pairwise(gaps))
    assert gaps[0] > 0
    assert gaps[-1] == pytest.approx(0, abs=1e-9)
    page.mouse.click(*center(page))
    assert picked(last_event(page)) == (0, "face", FACE_OF_VIEW["front"])

    # A half turn around the vertical axis, from the front to the back.
    cameras = turn_to(page, "Back view")["cameras"]
    heights = [direction(camera)[2] for camera in cameras]
    assert max(abs(height) for height in heights) < 1e-6
    page.mouse.click(*center(page))
    assert picked(last_event(page)) == (0, "face", FACE_OF_VIEW["back"])

    # A press on the view stops a turn where it is.
    page.evaluate("() => { viewer.view('iso', {animate: true}); }")
    assert page.evaluate("() => viewer.moving")
    page.mouse.move(*center(page))
    page.mouse.down()
    assert not page.evaluate("() => viewer.moving")
    page.mouse.up()


def test_a_user_who_prefers_reduced_motion_jumps_to_the_view(page):
    view(page, "top")
    page.get_by_role("button", name="Front view").click()
    assert not page.evaluate("() => viewer.moving")
    assert direction(page.evaluate("() => viewer.getCamera()")) == pytest.approx(
        [0, -1, 0], abs=1e-9
    )
