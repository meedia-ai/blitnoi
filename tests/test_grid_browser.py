# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Grids measured and arranged in a browser, on the pinned bundle
(docs/specs/speci_issue_11101.md, section 8). They also check that every
selector of the grids' CSS still matches Streamlit's frontend (AC-12)."""

import os
import re
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")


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
def open_app(browser, tmp_path):
    """Serves a script, and opens it in a page of the given width, once its
    last line, "end", shows."""
    processes, pages = [], []

    def open_app(script, *, width=1280):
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
        page = browser.new_page(viewport={"width": width, "height": 900})
        pages.append(page)
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_text("end").wait_for()
        page.wait_for_timeout(500)
        return page

    yield open_app
    for page in pages:
        page.close()
    for process in processes:
        process.terminate()
        process.wait(timeout=10)


HEADER = "import blitnoi as bn\n"
DASHBOARD = (
    HEADER
    + """
changes = bn.session_state.setdefault("changes", 0)
def changed():
    bn.session_state.changes += 1
grid = bn.ext.grid(columns=12, row_height=80, key="dash", draggable=True,
                   resizable=True, on_change=changed)
with grid.item("sales", x=0, y=0, w=8, h=4):
    bn.text("sales tile")
with grid.item("orders", x=8, y=0, w=4, h=4):
    bn.text("orders tile")
with grid.item("kpi", x=0, y=4, w=12, h=2, static=STATIC):
    bn.text("kpi tile")
bn.text("layout " + repr(bn.session_state["dash"]))
bn.text(f"changes {bn.session_state.changes}")
bn.text("end")
"""
)


def dashboard(static=False):
    return DASHBOARD.replace("STATIC", str(static))


def boxes(page, grid_key):
    """Each tile's box, relative to the grid, by the text it shows; and the
    grid's column and row gaps."""
    return page.evaluate(
        """(key) => {
            const grid = document.querySelector(`.stVerticalBlock.st-key-${key}`);
            const g = grid.getBoundingClientRect();
            const style = getComputedStyle(grid);
            const tiles = {};
            for (const w of grid.querySelectorAll(
                    ':scope > [data-testid="stLayoutWrapper"] > .stVerticalBlock')) {
                const b = w.getBoundingClientRect();
                const text = w.querySelector('[data-testid="stText"]');
                tiles[text ? text.innerText : "?"] = [
                    Math.round(b.left - g.left), Math.round(b.top - g.top),
                    Math.round(b.width), Math.round(b.height)];
            }
            return {width: g.width, display: style.display,
                    gap: parseFloat(style.columnGap), tiles};
        }""",
        grid_key,
    )


def grid_key(page):
    return page.evaluate(
        """() => [...document.querySelector('[class*="st-key-bngrid_"]').classList]
            .find(c => c.startsWith('st-key-bngrid_')).slice(7)"""
    )


def matches(page, selector):
    return page.evaluate("(s) => document.querySelectorAll(s).length", selector)


def selectors(page):
    """The selectors of every grid rule on the page, media queries opened."""
    return page.evaluate(
        """() => {
            const out = [];
            const walk = (rules) => {
                for (const rule of rules) {
                    if (rule.cssRules && !rule.selectorText) walk(rule.cssRules);
                    else if (rule.selectorText) out.push(rule.selectorText);
                }
            };
            for (const sheet of document.styleSheets) {
                const owner = sheet.ownerNode;
                if (owner && (owner.hasAttribute('data-blitnoi-grid')
                              || owner.hasAttribute('data-blitnoi-grid-tile'))) {
                    walk(sheet.cssRules);
                }
            }
            return out;
        }"""
    )


def layout_text(page):
    return page.get_by_text(re.compile(r"^layout ")).inner_text()


def wait_for_layout(page, expected):
    page.wait_for_function(
        "(t) => [...document.querySelectorAll('[data-testid=\"stText\"]')]"
        ".some(e => e.innerText === t)",
        arg=f"layout {expected!r}",
        timeout=10000,
    )


def test_tiles_are_where_the_script_puts_them(open_app):
    """AC-2: coordinates, spans, the gap and the row height, measured."""
    page = open_app(dashboard())
    key = grid_key(page)
    measured = boxes(page, key)
    gap = measured["gap"]
    column = (measured["width"] - 11 * gap) / 12

    assert measured["display"] == "grid"
    assert gap == 16
    sales, orders, kpi = (
        measured["tiles"][f"{n} tile"] for n in ("sales", "orders", "kpi")
    )
    assert sales == [0, 0, round(8 * column + 7 * gap), 4 * 80 + 3 * 16]
    assert orders[:2] == [round(8 * (column + gap)), 0]
    assert orders[2] == round(4 * column + 3 * gap)
    assert kpi == [0, 4 * (80 + 16), round(measured["width"]), 2 * 80 + 16]


def test_every_selector_matches_the_pinned_bundle(open_app):
    """AC-12: each rule of the grid's and the tiles' styles finds what it
    styles, and the styles themselves are hidden."""
    page = open_app(dashboard())
    found = selectors(page)

    assert found
    for selector in found:
        if ".bn-grid-" in selector:
            continue  # the handles, which only the component adds
        assert matches(page, selector) >= 1, selector
    assert page.evaluate(
        """() => [...document.querySelectorAll('style[data-blitnoi-grid], style[data-blitnoi-grid-tile]')]
            .every(s => s.closest('[data-testid="stElementContainer"]').offsetParent === null)"""
    )


def test_a_gallery_fills_four_columns_in_order(open_app):
    """AC-3: twenty items without coordinates fill four columns and wrap."""
    page = open_app(
        HEADER
        + """
grid = bn.ext.grid(columns=4, row_height="auto")
for n in range(20):
    with grid.item(f"card{n}"):
        bn.text(f"card {n}")
bn.text("end")
"""
    )
    tiles = boxes(page, grid_key(page))["tiles"]
    lefts = sorted({box[0] for box in tiles.values()})
    tops = sorted({box[1] for box in tiles.values()})

    assert len(lefts) == 4
    assert len(tops) == 5
    for n in range(20):
        assert tiles[f"card {n}"][:2] == [lefts[n % 4], tops[n // 4]]


def test_below_the_breakpoint_the_tiles_stack_without_handles(open_app):
    """AC-8: one column, in the order the tiles were declared, no handle."""
    page = open_app(dashboard(), width=600)
    measured = boxes(page, grid_key(page))
    tiles = measured["tiles"]

    assert measured["display"] != "grid"
    assert (
        tiles["sales tile"][0] == tiles["orders tile"][0] == tiles["kpi tile"][0] == 0
    )
    assert tiles["sales tile"][1] < tiles["orders tile"][1] < tiles["kpi tile"][1]
    assert page.evaluate(
        "() => [...document.querySelectorAll('.bn-grid-handle')]"
        ".every(h => h.offsetParent === null)"
    )


def drag(page, handle, dx, dy):
    handle.scroll_into_view_if_needed()
    page.mouse.move(0, 0)
    handle.locator("xpath=../div[contains(@class, 'stVerticalBlock')]").hover()
    box = handle.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 11):
        page.mouse.move(x + dx * step / 10, y + dy * step / 10)
    page.mouse.up()


def test_dragging_and_resizing_report_the_layout(open_app):
    """AC-5: a drag and a resize each leave the layout in session state,
    after one rerun each, and call on_change once each."""
    page = open_app(dashboard())
    column = (boxes(page, grid_key(page))["width"] + 16) / 12

    drag(page, page.get_by_role("button", name="Move orders"), -8 * column, 0)
    expected = [
        {"i": "sales", "x": 0, "y": 4, "w": 8, "h": 4},
        {"i": "orders", "x": 0, "y": 0, "w": 4, "h": 4},
        {"i": "kpi", "x": 0, "y": 8, "w": 12, "h": 2},
    ]
    wait_for_layout(page, expected)
    page.get_by_text("changes 1").wait_for()

    drag(page, page.get_by_role("button", name="Resize orders"), 2 * column, 96)
    expected[1] = {"i": "orders", "x": 0, "y": 0, "w": 6, "h": 5}
    expected[0] = {"i": "sales", "x": 0, "y": 5, "w": 8, "h": 4}
    expected[2] = {"i": "kpi", "x": 0, "y": 9, "w": 12, "h": 2}
    wait_for_layout(page, expected)
    page.get_by_text("changes 2").wait_for()
    tiles = boxes(page, grid_key(page))["tiles"]
    assert tiles["orders tile"][3] == 5 * 80 + 4 * 16


def test_a_static_tile_stays_and_the_others_go_around_it(open_app):
    """AC-7: no handle on a static tile, and a tile moved onto it is
    refused."""
    page = open_app(dashboard(static=True))

    assert page.get_by_role("button", name="Move kpi").count() == 0
    assert page.get_by_role("button", name="Resize kpi").count() == 0
    before = layout_text(page)
    drag(page, page.get_by_role("button", name="Move sales"), 0, 4 * 96)
    page.wait_for_timeout(1500)
    assert layout_text(page) == before
    assert page.get_by_text("changes 0").count() == 1


def test_the_handles_work_with_the_keyboard(open_app):
    """AC-9: Tab reaches the handles, the arrows move and resize, the
    change is announced, and reported once the keys rest."""
    page = open_app(dashboard())
    page.get_by_role("button", name="Move sales").focus()
    names = ["Move sales"]
    for _ in range(3):
        page.keyboard.press("Tab")
        names.append(
            page.evaluate("() => document.activeElement.getAttribute('aria-label')")
        )
    assert names == ["Move sales", "Resize sales", "Move orders", "Resize orders"]

    page.get_by_role("button", name="Move orders").focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    page.wait_for_function(
        "() => document.getElementById('blitnoi-grid-live')?.textContent"
        " === 'orders moved to column 9, row 3'"
    )
    wait_for_layout(
        page,
        [
            {"i": "sales", "x": 0, "y": 0, "w": 8, "h": 4},
            {"i": "orders", "x": 8, "y": 2, "w": 4, "h": 4},
            {"i": "kpi", "x": 0, "y": 6, "w": 12, "h": 2},
        ],
    )

    page.get_by_role("button", name="Resize sales").focus()
    page.keyboard.press("ArrowLeft")
    page.wait_for_function(
        "() => document.getElementById('blitnoi-grid-live')?.textContent"
        " === 'sales resized to 7 by 4'"
    )
    page.keyboard.press("Escape")
    page.wait_for_timeout(1200)
    assert "'w': 8" in layout_text(page)


def test_losing_pointer_capture_cancels_and_allows_another_drag(open_app):
    page = open_app(dashboard())
    handle = page.get_by_role("button", name="Move orders")
    box = handle.bounding_box()
    before = layout_text(page)
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"], box["y"] + 100, steps=5)
    page.wait_for_function(
        "() => document.querySelector('.bn-grid-active')?.style.gridArea"
    )
    handle.evaluate(
        "e => e.dispatchEvent(new PointerEvent('lostpointercapture', {pointerId: 1}))"
    )
    page.mouse.up()
    assert page.locator(".bn-grid-active").count() == 0
    assert page.evaluate(
        "() => [...document.querySelectorAll('style[data-blitnoi-grid-tile]')]"
        ".every(s => !s.closest('.stVerticalBlock').style.gridArea)"
    )
    assert layout_text(page) == before
    assert page.get_by_text("changes 0", exact=True).count() == 1

    drag(page, handle, 0, 100)
    page.get_by_text("changes 1", exact=True).wait_for()
    assert layout_text(page) != before


def test_a_layout_set_by_the_script_replaces_the_viewer_s(open_app):
    """AC-6, and the revision: a reset from a button wins over the
    arrangement the browser still holds."""
    page = open_app(
        dashboard().replace(
            'bn.text("end")',
            'bn.button("Reset", on_click=grid.reset)\nbn.text("end")',
        )
    )
    column = (boxes(page, grid_key(page))["width"] + 16) / 12
    drag(page, page.get_by_role("button", name="Move orders"), -8 * column, 0)
    page.get_by_text("changes 1").wait_for()

    page.get_by_role("button", name="Reset").click()
    wait_for_layout(
        page,
        [
            {"i": "sales", "x": 0, "y": 0, "w": 8, "h": 4},
            {"i": "orders", "x": 8, "y": 0, "w": 4, "h": 4},
            {"i": "kpi", "x": 0, "y": 4, "w": 12, "h": 2},
        ],
    )
    tiles = boxes(page, grid_key(page))["tiles"]
    assert tiles["orders tile"][1] == 0
    assert tiles["orders tile"][0] > 0


def test_a_tile_keeps_what_its_elements_do(open_app):
    """AC-4: a dataframe's row selection reruns the page, and a fragment in
    a tile reruns alone, without moving a tile."""
    page = open_app(
        HEADER
        + """
runs = bn.session_state.setdefault("runs", {"page": 0, "fragment": 0})
runs["page"] += 1
grid = bn.ext.grid(columns=2, row_height=240)
with grid.item("table"):
    event = bn.dataframe({"x": [1, 2, 3]}, on_select="rerun", key="table",
                         hide_index=True)
    bn.text(f"selected {list(event.selection.rows)}")
with grid.item("fragment"):
    @bn.fragment
    def counter():
        runs["fragment"] += 1
        bn.button("Count")
        bn.text(f"runs {runs['page']} {runs['fragment']}")
    counter()
bn.text("end")
"""
    )
    key = grid_key(page)
    before = boxes(page, key)["tiles"]
    canvas = page.locator('[data-testid="data-grid-canvas"]').first
    box = canvas.bounding_box()
    page.mouse.click(box["x"] + 15, box["y"] + 35 + 35 + 17)
    page.get_by_text("selected [1]").wait_for()
    page.get_by_text("runs 2 2").wait_for()

    page.get_by_role("button", name="Count").click()
    page.get_by_text("runs 2 3").wait_for()
    assert page.get_by_text("selected [1]").count() == 1
    assert sorted(boxes(page, key)["tiles"].values()) == sorted(before.values())
