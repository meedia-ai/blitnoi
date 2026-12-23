# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`bn.ext.occ_viewer` in a browser, in a running app
(docs/specs/occ_viewer.md, §7.3 step 3): a click picks a face that
`item.resolve()` turns into the sub-shape, Shift + click adds, a rerun keeps
the camera and the selection, and session state highlights."""

import contextlib
import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

pytest.importorskip("OCC.Core.BRepPrimAPI")
sync_api = pytest.importorskip("playwright.sync_api")

APP = """
import blitnoi as bn
from OCC.Core.BRepGProp import brepgprop
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCC.Core.GProp import GProp_GProps


@bn.cache_resource
def model():
    return BRepPrimAPI_MakeBox(10, 20, 30).Shape()


bn.session_state.setdefault("runs", 0)
bn.session_state.runs += 1
if bn.button("Highlight"):
    bn.session_state.v = [{"shape": 0, "kind": "face", "index": i} for i in (0, 2)]
state = bn.ext.occ_viewer("Box", bn.ext.OccShape(model(), name="Block"), key="v")
for item in state.items:
    props = GProp_GProps()
    brepgprop.SurfaceProperties(item.resolve(), props)
    center = props.CentreOfMass()
    bn.text(
        f"{item.kind} {item.index} of {item.name}: "
        f"({center.X():.0f}, {center.Y():.0f}, {center.Z():.0f})"
    )
event = state.event
bn.text(f"runs={bn.session_state.runs} event={event.action if event else None}")
bn.button("Rerun")
bn.text("end")
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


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


# The frontend (C-2), and with crossOriginIsolation on (AC-8).
FRONTENDS = {
    "session": [],
    "isolated": [
        "--blitnoi.protocol.crossOriginIsolation",
        "true",
    ],
}


@contextlib.contextmanager
def running(browser, tmp_path, script, flags=()):
    """A page of the app `script`, served by `blitnoi run`, once the viewer
    has drawn its model; the page's errors fail the test."""
    app = tmp_path / "app.py"
    app.write_text(script, encoding="utf-8")
    port = free_port()
    process = subprocess.Popen(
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
            *flags,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ),
    )
    page = None
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        # The toolbar's views jump, as for a user who prefers reduced motion,
        # so that a click right after one lands on the view.
        page = browser.new_page(
            viewport={"width": 1000, "height": 900}, reduced_motion="reduce"
        )
        errors = []
        # Playwright marks its handlers, which a builtin method cannot be.
        # pylint: disable-next=unnecessary-lambda
        page.on("pageerror", lambda error: errors.append(error))  # noqa: PLW0108
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_text("end", exact=True).wait_for()
        # The viewer is busy until the model is drawn.
        page.locator(".bn-occ-body[aria-busy='false']").wait_for()
        yield page
        assert not errors
    finally:
        if page is not None:
            page.close()
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture(params=list(FRONTENDS))
def page(request, browser, tmp_path):
    with running(browser, tmp_path, APP, FRONTENDS[request.param]) as page:
        if request.param == "isolated":
            assert page.evaluate("() => crossOriginIsolated")
        yield page


def canvas_center(page):
    box = page.locator("canvas.ocv-canvas").bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def shift_click(page):
    page.keyboard.down("Shift")
    page.mouse.click(*canvas_center(page))
    page.keyboard.up("Shift")


def lines(page, runs):
    page.get_by_text(f"runs={runs} ", exact=False).wait_for()
    return page.locator("[data-testid='stText']").all_inner_texts()


def test_a_click_picks_a_face_that_resolves_and_a_rerun_keeps_it(page):
    page.get_by_role("button", name="Top view").click()
    page.mouse.click(*canvas_center(page))
    assert lines(page, 2)[:2] == [
        "face 5 of Block: (5, 10, 30)",
        "runs=2 event=replace",
    ]

    # A rerun keeps the selection, and the camera: the center is still the
    # top face.
    page.get_by_role("button", name="Rerun").click()
    assert lines(page, 3)[:2] == ["face 5 of Block: (5, 10, 30)", "runs=3 event=None"]
    shift_click(page)
    assert lines(page, 4)[0] == "runs=4 event=remove"

    page.get_by_role("button", name="Front view").click()
    page.mouse.click(*canvas_center(page))
    page.get_by_role("button", name="Top view").click()
    shift_click(page)
    assert lines(page, 6)[:3] == [
        "face 2 of Block: (5, 0, 15)",
        "face 5 of Block: (5, 10, 30)",
        "runs=6 event=add",
    ]
    assert page.locator(".ocv-live").text_content() == (
        "Face 5 of Block selected, 2 items"
    )


def test_session_state_highlights_and_a_click_replaces(page):
    page.get_by_role("button", name="Highlight").click()
    assert lines(page, 2)[:3] == [
        "face 0 of Block: (0, 10, 15)",
        "face 2 of Block: (5, 0, 15)",
        "runs=2 event=None",
    ]
    # The viewer announces the selection the app set once it shows it.
    page.locator(".ocv-live").get_by_text("2 items selected").wait_for()
    page.get_by_role("button", name="Left view").click()
    shift_click(page)
    # Face 0 was highlighted by the script: Shift + click removes it.
    assert lines(page, 3)[:2] == ["face 2 of Block: (5, 0, 15)", "runs=3 event=remove"]


def test_the_view_takes_the_theme_s_colors(page):
    """FR-23: the viewer's colors are the theme's variables."""
    colors = page.locator("div.ocv").evaluate(
        """(viewer) => {
        const style = getComputedStyle(viewer);
        const theme = getComputedStyle(viewer.getRootNode().host);
        return [style.getPropertyValue('--ocv-primary').trim(),
                theme.getPropertyValue('--st-primary-color').trim()];
    }"""
    )
    assert colors[0]
    assert colors[0] == colors[1]


MANY = """
import blitnoi as bn
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCC.Core.gp import gp_Pnt


@bn.cache_resource
def blocks():
    return [
        BRepPrimAPI_MakeBox(gp_Pnt(2 * (n % 60), 2 * (n // 60), 0), 1, 1, 1).Shape()
        for n in range(3000)
    ]


bn.ext.occ_viewer("Blocks", blocks(), key="v")
bn.text("end")
"""


def test_an_assembly_of_thousands_of_parts_loads(browser, tmp_path):
    """The meshes are fetched a few at a time: thousands of requests at once
    exhaust the browser (net::ERR_INSUFFICIENT_RESOURCES)."""
    with running(browser, tmp_path, MANY) as page:
        assert page.locator(".bn-occ-status").text_content() == (
            "Loading the model… 3000 of 3000 shapes"
        )
        page.get_by_role("button", name="Top view").click()
        page.mouse.click(*canvas_center(page))
        page.locator(".ocv-live").get_by_text("selected, 1 item").wait_for()
