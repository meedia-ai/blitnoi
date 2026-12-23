# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The image annotator in a browser (docs/specs/speci_issue_875.md): the
shapes drawn, edited, labeled and deleted with a pointer and with the
keyboard alone, in the image's own pixels, zoom, undo, forms, the disabled
viewer and session state."""

import base64
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs+9AAAAFUlEQVR42mNk+M9QzzCKRs"
    "EoGgWjAAAf7wX9Y1z3owAAAABJRU5ErkJggg=="
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")
        yield browser
        browser.close()


@pytest.fixture
def editor(browser):
    """Exercise the shipped editor with deterministic, synchronous event bursts."""
    page = browser.new_page()
    page.set_content('<div id="editor" style="width:500px"></div>')
    source = (
        Path(__file__).parents[1] / "python/blitnoi/ext/_annotator/annotator.js"
    ).read_text(encoding="utf-8")
    # Expose the controller only in the test module, to drive interleavings
    # that depend on events arriving before the next animation frame.
    source += "\nexport {Annotator};"
    module = "data:text/javascript;base64," + base64.b64encode(source.encode()).decode()
    page.evaluate(
        """async (module) => {
        const {Annotator} = await import(module);
        window.editor = new Annotator(document.querySelector('#editor'));
        window.values = [];
        window.options = {id: 'test', rev: 0, width: 2000, height: 1000,
            value: [{type: 'box', id: 'box', label: null, points: [[200, 100], [600, 300]]}],
            labels: [], shapeTypes: ['box', 'point'], displayWidth: 500};
        window.update = (patch) => {
            Object.assign(options, patch);
            editor.update({...options}, (_, value) => values.push(value));
        };
        update({});
        editor.svg.setPointerCapture = () => {};
        window.pointer = (x, y = 50) => ({pointerId: 1, button: 0,
            clientX: editor.svg.getBoundingClientRect().left + x,
            clientY: editor.svg.getBoundingClientRect().top + y,
            target: editor.svg, preventDefault() {}});
    }""",
        module,
    )
    page.evaluate("() => new Promise(requestAnimationFrame)")
    yield page
    page.close()


def test_pan_coalesces_the_entire_distance_without_rebuilding_shapes(editor):
    result = editor.evaluate("""() => {
        editor.zoomBy(2);
        const before = editor.view.x;
        const shape = editor.layer.firstChild;
        const option = editor.list.firstChild;
        editor.space = true;
        editor.pointerDown(pointer(100));
        for (let x = 110; x <= 140; x += 10) editor.pointerMove(pointer(x));
        editor.pointerUp(pointer(150));
        return {dx: editor.view.x - before, sameShape: shape === editor.layer.firstChild,
            sameOption: option === editor.list.firstChild, edits: values.length};
    }""")
    assert result == {"dx": -100, "sameShape": True, "sameOption": True, "edits": 0}


def test_cancelled_drag_cannot_be_repainted_by_a_pending_frame(editor):
    editor.evaluate("""() => {
        const start = pointer(100);
        start.target = editor.layer.querySelector('rect');
        editor.pointerDown(start);
        editor.pointerMove(pointer(140));
        editor.pointerUp(pointer(140), true);
    }""")
    editor.evaluate("() => new Promise(requestAnimationFrame)")
    assert editor.evaluate("editor.shapes[0].points") == [[200, 100], [600, 300]]
    assert (
        editor.evaluate("editor.layer.querySelector('rect').getAttribute('x')") == "200"
    )
    assert editor.evaluate("values.length") == 0


@pytest.mark.parametrize("patch", [{"rev": 1, "value": []}, {"disabled": True}])
def test_new_revision_or_disabled_cancels_a_pending_keyboard_edit(editor, patch):
    editor.evaluate("() => {editor.select('box'); editor.nudge(1, 0);}")
    editor.evaluate("(patch) => update(patch)", patch)
    editor.wait_for_timeout(700)
    assert editor.evaluate("values.length") == 0
    assert editor.evaluate("editor.undoStack.length") == 0
    expected = [] if "rev" in patch else [[200, 100], [600, 300]]
    assert editor.evaluate("editor.shapes[0]?.points || []") == expected


def test_keyboard_move_then_delete_are_separate_undo_steps(editor):
    editor.evaluate(
        "() => {editor.select('box'); editor.nudge(1, 0); editor.deleteSelected();}"
    )
    editor.wait_for_timeout(700)
    assert editor.evaluate("values.length") == 2
    editor.evaluate("editor.undo()")
    assert editor.evaluate("editor.shapes[0].points") == [[201, 100], [601, 300]]
    editor.evaluate("editor.undo()")
    assert editor.evaluate("editor.shapes[0].points") == [[200, 100], [600, 300]]


def test_pointer_release_applies_the_final_position(editor):
    result = editor.evaluate("""() => {
        const start = pointer(100);
        start.target = editor.layer.querySelector('rect');
        editor.pointerDown(start);
        editor.pointerMove(pointer(110));
        editor.pointerUp(pointer(150));
        return values.map(v => v.annotations[0].points);
    }""")
    assert result == [[[400, 100], [800, 300]]]


def test_cancelled_box_leaves_no_draft(editor):
    editor.evaluate("""() => {
        editor.setTool('box');
        editor.pointerDown(pointer(100));
        editor.pointerMove(pointer(140));
        editor.pointerUp(pointer(140), true);
    }""")
    editor.evaluate("() => new Promise(requestAnimationFrame)")
    assert editor.evaluate("editor.drawing") is None
    assert editor.locator(".bn-preview").count() == 0
    assert editor.evaluate("values.length") == 0


def test_pinching_cancels_an_unfinished_shape_move(editor):
    editor.evaluate("""() => {
        const start = pointer(100);
        start.target = editor.layer.querySelector('rect');
        editor.pointerDown(start);
        editor.pointerMove(pointer(140));
        editor.pointerDown({...pointer(200), pointerId: 2});
    }""")
    editor.evaluate("() => new Promise(requestAnimationFrame)")
    assert editor.evaluate("editor.shapes[0].points") == [[200, 100], [600, 300]]
    assert editor.evaluate("values.length") == 0


def test_large_polylines_do_not_exceed_the_javascript_argument_limit(editor):
    result = editor.evaluate("""() => {
        const points = Array.from({length: 200000}, (_, i) => [i % 1000, 100]);
        editor.shapes = [{type: 'line', id: 'large', points}];
        const bounds = editor.output()[0].bbox;
        const moved = editor.moved(points, 1, 1);
        return {bounds, first: moved[0], last: moved.at(-1)};
    }""")
    assert result == {
        "bounds": [0, 100, 999, 0],
        "first": [1, 101],
        "last": [1000, 101],
    }


def test_undo_history_is_bounded_and_keeps_recent_edits(editor):
    result = editor.evaluate("""() => {
        for (let i = 0; i < 105; i++) editor.create('point', [i, i]);
        const history = editor.undoStack.length;
        for (let i = 0; i < 105; i++) editor.undo();
        return {history, shapes: editor.shapes.length, redo: editor.redoStack.length};
    }""")
    assert result == {"history": 100, "shapes": 6, "redo": 100}


def test_form_error_is_exposed_to_assistive_technology(editor):
    editor.evaluate("update({validationError: 'Add a shape.'})")
    assert editor.locator(".bn-canvas").get_attribute("aria-invalid") == "true"
    assert editor.locator("#bn-description").text_content() == "Add a shape."
    editor.evaluate("update({validationError: null})")
    assert editor.locator(".bn-canvas").get_attribute("aria-invalid") is None


@pytest.fixture
def open_app(browser, tmp_path):
    processes, pages = [], []

    def open_app(script):
        app = tmp_path / "app.py"
        app.write_text(script, encoding="utf-8")
        port = free_port()
        processes.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "blitnoi",
                    "run",
                    str(app),
                    "--server.headless",
                    "true",
                    "--server.port",
                    str(port),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=dict(os.environ),
            )
        )
        deadline = time.monotonic() + 30
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        page = browser.new_page(viewport={"width": 1280, "height": 1000})
        pages.append(page)
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_text("end", exact=True).wait_for()
        return page

    yield open_app
    for page in pages:
        page.close()
    for process in processes:
        process.terminate()
        process.wait(timeout=10)


HEADER = """
import json
import numpy as np
import blitnoi as bn

image = np.zeros((1000, 2000, 3), dtype=np.uint8)
image[:, :, 1] = 90
bn.session_state.setdefault("runs", 0)
bn.session_state.setdefault("changes", 0)
bn.session_state.runs += 1


def changed():
    bn.session_state.changes += 1
"""
FOOTER = """
bn.text(f"runs={bn.session_state.runs} changes={bn.session_state.changes}")
bn.code(json.dumps(state.annotations), language=None)
bn.text("end")
"""


def app(call, before=""):
    return (
        HEADER + before + "with bn.container(width=500):\n    state = " + call + FOOTER
    )


def annotations(page, runs=None):
    if runs is not None:
        page.get_by_text(f"runs={runs} ", exact=False).wait_for()
    return json.loads(page.locator("pre").inner_text())


def canvas(page):
    svg = page.locator(".bn-svg")
    svg.wait_for()
    page.wait_for_timeout(200)
    return svg.bounding_box()


def drag(page, box, start, end):
    page.mouse.move(box["x"] + start[0], box["y"] + start[1])
    page.mouse.down()
    page.mouse.move(
        box["x"] + (start[0] + end[0]) / 2, box["y"] + (start[1] + end[1]) / 2, steps=4
    )
    page.mouse.move(box["x"] + end[0], box["y"] + end[1], steps=4)
    page.mouse.up()


def click(page, box, at, alt=False):
    if alt:
        page.keyboard.down("Alt")
    page.mouse.click(box["x"] + at[0], box["y"] + at[1])
    if alt:
        page.keyboard.up("Alt")


VALUE = (
    "[{'type': 'box', 'bbox': [200, 100, 400, 200], 'label': 'car', 'id': 'b',"
    " 'meta': {'score': 0.9}},"
    " {'type': 'polygon', 'points': [[1200, 100], [1600, 100], [1400, 400]], 'id': 'p'}]"
)
CALL = (
    f"bn.ext.image_annotator('Boxes', image, {VALUE}, "
    "labels={'car': 'blue', 'bike': None}, key='a', on_change=changed)"
)


def test_the_shapes_are_drawn_in_the_image_s_pixels(open_app):
    page = open_app(app(CALL))
    canvas(page)

    drawn = page.evaluate(
        """() => {
          const svg = document.querySelector('iframe') ? null : null;
          const find = (root) => {
            const found = root.querySelector('.bn-svg');
            if (found) return found;
            for (const el of root.querySelectorAll('*'))
              if (el.shadowRoot) { const f = find(el.shadowRoot); if (f) return f; }
            return null;
          };
          const s = find(document);
          return {
            image: s.querySelector('image').getAttribute('href'),
            box: [...s.querySelectorAll('rect.bn-box')].map(r => ['x','y','width','height'].map(a => r.getAttribute(a))),
            polygon: s.querySelector('polygon.bn-polygon').getAttribute('points'),
            tags: [...s.querySelectorAll('text.bn-tag')].map(t => t.textContent),
          };
        }"""
    )
    assert drawn["image"].startswith("/media/")
    assert drawn["box"] == [["200", "100", "400", "200"]]
    assert drawn["polygon"] == "1200,100 1600,100 1400,400"
    assert drawn["tags"] == ["car"]
    application = page.get_by_role("application", name="Boxes")
    assert application.count() == 1
    # The list of shapes, exposed to assistive technologies.
    options = page.get_by_role("option").all_inner_texts()
    assert options == [
        "car, box, x 200, y 100, width 400, height 200",
        "unlabeled, polygon, 3 points, x 1200, y 100, width 400, height 300",
    ]


def test_a_dragged_box_is_in_the_image_s_pixels(open_app):
    page = open_app(app(CALL.replace(VALUE, "None")))
    box = canvas(page)
    assert (box["width"], box["height"]) == (500, 250)

    page.locator('[data-tool="box"]').click()
    drag(page, box, (50, 25), (150, 75))

    (drawn,) = annotations(page, runs=2)
    assert drawn["type"] == "box"
    assert drawn["label"] == "car"
    assert drawn["points"] == [[200, 100], [600, 300]]
    assert drawn["bbox"] == [200, 100, 400, 200]

    # Zoomed in: the same drag covers fewer source pixels.
    page.locator(".bn-canvas").focus()
    page.keyboard.press("+")
    page.keyboard.press("+")
    drag(page, box, (50, 25), (150, 75))
    _, zoomed = annotations(page, runs=3)
    assert abs(zoomed["bbox"][2] - 400 / 2.25) < 1
    assert abs(zoomed["bbox"][3] - 200 / 2.25) < 1


def test_each_edit_is_one_rerun_and_one_callback(open_app):
    page = open_app(app(CALL))
    box = canvas(page)

    # Move the box by 10 screen pixels, 40 source pixels.
    drag(page, box, (100, 50), (110, 50))
    moved = annotations(page, runs=2)
    assert moved[0]["points"] == [[240, 100], [640, 300]]
    assert (moved[0]["id"], moved[0]["meta"]) == ("b", {"score": 0.9})
    page.get_by_text("changes=1", exact=False).wait_for()

    # Relabel it with 2.
    page.keyboard.press("2")
    assert annotations(page, runs=3)[0]["label"] == "bike"

    # Select the polygon, and delete it.
    click(page, box, (350, 50))
    page.keyboard.press("Delete")
    assert [a["id"] for a in annotations(page, runs=4)] == ["b"]
    page.get_by_text("changes=3", exact=False).wait_for()

    # Undo brings it back, with its id.
    page.keyboard.press("Control+z")
    assert [a["id"] for a in annotations(page, runs=5)] == ["b", "p"]


def test_polygons_lines_and_points_are_drawn_with_clicks(open_app):
    page = open_app(app(CALL.replace(VALUE, "None")))
    box = canvas(page)

    page.locator('[data-tool="polygon"]').click()
    for at in ((50, 50), (150, 50), (100, 150)):
        click(page, box, at)
    click(page, box, (51, 51))  # the first vertex closes it
    (polygon,) = annotations(page, runs=2)
    assert polygon["type"] == "polygon"
    assert polygon["points"] == [[200, 200], [600, 200], [400, 600]]

    page.locator('[data-tool="line"]').click()
    click(page, box, (300, 50))
    click(page, box, (400, 100))
    page.keyboard.press("Enter")
    line = annotations(page, runs=3)[1]
    assert (line["type"], line["points"]) == ("line", [[1200, 200], [1600, 400]])

    page.locator('[data-tool="point"]').click()
    click(page, box, (250, 200))
    point = annotations(page, runs=4)[2]
    assert (point["type"], point["points"]) == ("point", [[1000, 800]])

    # Alt-click on an edge adds a vertex; on a vertex, removes it.
    page.locator('[data-tool="select"]').click()
    click(page, box, (100, 150))  # select the polygon
    click(page, box, (100, 50), alt=True)
    assert len(annotations(page, runs=5)[0]["points"]) == 4


def test_the_keyboard_alone_draws_labels_and_deletes(open_app):
    page = open_app(app(CALL.replace(VALUE, "None")))
    canvas(page)
    page.locator(".bn-canvas").focus()

    # A box: B, the crosshair to one corner, Enter, to the other, Enter.
    page.keyboard.press("b")
    page.keyboard.press("Enter")
    for _ in range(5):
        page.keyboard.press("Shift+ArrowRight")
    page.keyboard.press("Shift+ArrowDown")
    page.keyboard.press("Enter")
    (drawn,) = annotations(page, runs=2)
    assert drawn["type"] == "box"
    assert drawn["bbox"][2] > 0
    assert drawn["bbox"][3] > 0

    # A point: K, Enter.
    page.keyboard.press("k")
    page.keyboard.press("Enter")
    assert annotations(page, runs=3)[1]["type"] == "point"

    # Relabel the box: the select tool, nothing selected, Tab to it, 2.
    page.keyboard.press("v")
    page.keyboard.press("Escape")
    page.keyboard.press("Tab")
    page.keyboard.press("2")
    assert annotations(page, runs=4)[0]["label"] == "bike"

    # Delete the point: Tab to it, Delete.
    page.keyboard.press("Tab")
    page.keyboard.press("Delete")
    shapes = annotations(page, runs=5)
    assert [s["type"] for s in shapes] == ["box"]
    # Each change is announced.
    live = page.locator('[aria-live="polite"]')
    page.wait_for_function(
        "el => el.textContent.includes('deleted')", arg=live.element_handle()
    )


def test_arrows_move_the_selected_shape_as_one_edit(open_app):
    page = open_app(app(CALL))
    box = canvas(page)
    click(page, box, (100, 50))
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Shift+ArrowDown")
    moved = annotations(page, runs=2)
    assert moved[0]["points"] == [[201, 110], [601, 310]]


def test_inside_a_form_edits_wait_for_the_submission(open_app):
    script = (
        HEADER + "with bn.form('f'):\n"
        "    state = bn.ext.image_annotator('Boxes', image, key='a')\n"
        "    bn.form_submit_button('Send')\n" + FOOTER
    )
    page = open_app(script)
    box = canvas(page)
    page.locator('[data-tool="point"]').click()
    click(page, box, (100, 100))
    click(page, box, (200, 100))
    page.wait_for_timeout(800)
    assert page.get_by_text("runs=1 ", exact=False).count() == 1

    page.get_by_role("button", name="Send").click()
    assert len(annotations(page, runs=2)) == 2
    page.wait_for_timeout(500)
    assert page.get_by_text("runs=2 ", exact=False).count() == 1


def test_a_disabled_annotator_shows_and_zooms_only(open_app):
    page = open_app(app(CALL.replace("key='a'", "key='a', disabled=True")))
    box = canvas(page)

    tools = page.locator("[data-tool]")
    assert tools.count() == 0
    drag(page, box, (100, 50), (150, 80))
    page.keyboard.press("Delete")
    page.wait_for_timeout(800)
    assert page.get_by_text("runs=1 ", exact=False).count() == 1
    # Selection and zoom still work.
    selected = page.get_by_role("option", selected=True)
    assert selected.inner_text().startswith("car, box")
    before = page.locator(".bn-svg").get_attribute("viewBox")
    page.keyboard.press("+")
    assert page.locator(".bn-svg").get_attribute("viewBox") != before


def test_session_state_replaces_the_shapes(open_app):
    page = open_app(
        app(
            CALL,
            before=(
                "if bn.button('Load'):\n"
                "    bn.session_state.a = [{'type': 'point', 'points': [[10, 20]], 'id': 'z'}]\n"
                "    bn.rerun()\n"
            ),
        )
    )
    box = canvas(page)
    drag(page, box, (100, 50), (110, 50))
    annotations(page, runs=2)

    page.get_by_role("button", name="Load").click()
    page.get_by_text("runs=4 ", exact=False).wait_for()
    assert [a["id"] for a in annotations(page)] == ["z"]
    # The script's text can show before the component's frame repaints.
    page.locator(".bn-shapes circle").first.wait_for()
    assert page.locator(".bn-shapes circle").count() == 1
    # The browser's history went with its shapes: undo does nothing.
    page.locator(".bn-canvas").focus()
    page.keyboard.press("Control+z")
    page.wait_for_timeout(800)
    assert page.get_by_text("runs=4 ", exact=False).count() == 1


def test_bgr_arrays_show_their_colors(open_app):
    script = (
        "import numpy as np\nimport blitnoi as bn\n"
        "blue = np.zeros((20, 20, 3), dtype=np.uint8)\nblue[:, :, 0] = 255\n"
        "bn.ext.image_annotator('BGR', blue, channels='BGR')\nbn.text('end')\n"
    )
    page = open_app(script)
    canvas(page)
    href = page.locator(".bn-svg image").get_attribute("href")
    pixel = page.evaluate(
        """async (href) => {
          const bitmap = await createImageBitmap(await (await fetch(href)).blob());
          const c = new OffscreenCanvas(bitmap.width, bitmap.height);
          const g = c.getContext('2d'); g.drawImage(bitmap, 0, 0);
          return [...g.getImageData(5, 5, 1, 1).data];
        }""",
        href,
    )
    red, green, blue, _ = pixel
    assert blue > 200
    assert red < 40
    assert green < 40


def test_the_page_loads_nothing_from_another_host(open_app, browser):
    requests = []
    page = open_app(app(CALL))
    page.on("request", lambda request: requests.append(request.url))
    page.reload()
    page.get_by_text("end", exact=True).wait_for()
    canvas(page)
    # The component's module is a blob of the page's own origin.
    assert all(
        url.startswith(("http://127.0.0.1", "blob:http://127.0.0.1", "data:"))
        for url in requests
    ), requests
