# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Sparsified row labels in st.dataframe, on the patched bundle
(docs/specs/speci_issue_5370.md, second step): glide draws a repeated label
without its text, in the order the grid shows, and the data keeps every
label."""

import os
import socket
import subprocess
import sys
import time
import urllib.request
from io import BytesIO

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
Image = pytest.importorskip("PIL.Image")

SCRIPT = """\
import pandas as pd
import blitnoi as bn

df = pd.DataFrame(
    {"v": [4, 1, 3, 2]},
    index=pd.MultiIndex.from_tuples([("a", "x"), ("a", "y"), ("b", "x"), ("b", "y")]),
)
bn.dataframe(df, sparsify="index")
bn.dataframe(df)
bn.text("end")
"""
# Where glide draws, in the canvas: rows of 35 pixels under a header row as
# tall, the outer level's labels from x=0, the inner level's from x=60, and
# the data column's header near x=110.
ROW = 35
OUTER, INNER, HEADER = 0, 60, 110


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    app = tmp_path_factory.mktemp("sparse") / "app.py"
    app.write_text(SCRIPT, encoding="utf-8")
    port = free_port()
    server = subprocess.Popen(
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
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no browser: {error}")
            page = browser.new_page(viewport={"width": 1000, "height": 900})
            page.goto(f"http://127.0.0.1:{port}/")
            page.get_by_text("end").wait_for()
            page.locator('[data-testid="data-grid-canvas"]').nth(1).wait_for()
            page.wait_for_timeout(500)
            yield page
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)


def inked(page, grid, left):
    """Whether each of the four data rows has text at `left` in the grid."""
    canvas = page.locator('[data-testid="data-grid-canvas"]').nth(grid)
    image = Image.open(BytesIO(canvas.screenshot())).convert("L")
    return [
        any(
            image.getpixel((x, y)) < 225
            for x in range(left, left + 20)
            for y in range(row * ROW + 8, row * ROW + 27)
        )
        for row in range(1, 5)
    ]


def test_a_repeated_label_is_drawn_without_its_text(page):
    assert inked(page, 0, OUTER) == [True, False, True, False]
    assert inked(page, 0, INNER) == [True, True, True, True]
    assert inked(page, 1, OUTER) == [True, True, True, True]


def test_the_data_keeps_every_label(page):
    cells = page.locator('[data-testid="stDataFrame"]').first.locator(
        'table[role="grid"] tbody tr'
    )
    cells.first.wait_for(state="attached")

    rows = [row.locator("td").all_text_contents() for row in cells.all()]
    assert [row[:2] for row in rows] == [["a", "x"], ["a", "y"], ["b", "x"], ["b", "y"]]


def test_sorting_regroups_the_labels(page):
    canvas = page.locator('[data-testid="data-grid-canvas"]').first
    box = canvas.bounding_box()
    page.mouse.click(box["x"] + HEADER, box["y"] + ROW / 2)

    # Sorted by v: (a, y), (b, y), (b, x), (a, x).
    deadline = time.monotonic() + 10
    while inked(page, 0, OUTER) != [True, True, False, True]:
        assert time.monotonic() < deadline, inked(page, 0, OUTER)
        page.wait_for_timeout(200)
    assert inked(page, 0, INNER) == [True, True, True, True]


def test_a_search_match_shows_its_label(page):
    grid = page.locator('[data-testid="stDataFrame"]').first
    labels = [
        row.locator("td").first.text_content()
        for row in grid.locator('table[role="grid"] tbody tr').all()
    ]
    before = inked(page, 0, OUTER)
    matched = [
        shown or label == "b" for shown, label in zip(before, labels, strict=True)
    ]
    assert matched != before

    grid.hover()
    grid.get_by_role("button", name="Search").click()
    page.keyboard.type("b")
    deadline = time.monotonic() + 10
    while inked(page, 0, OUTER) != matched:
        assert time.monotonic() < deadline, inked(page, 0, OUTER)
        page.wait_for_timeout(200)

    page.keyboard.press("Escape")
    deadline = time.monotonic() + 10
    while inked(page, 0, OUTER) != before:
        assert time.monotonic() < deadline, inked(page, 0, OUTER)
        page.wait_for_timeout(200)


# The data column, well inside it.
DATA = 150


def lined(page, grid, left, boundary):
    """Whether a horizontal grid line crosses the column at `left`, on the
    boundary above the data row `boundary`."""
    canvas = page.locator('[data-testid="data-grid-canvas"]').nth(grid)
    image = Image.open(BytesIO(canvas.screenshot())).convert("L")
    y = ROW * (boundary + 1)
    xs = range(left + 5, left + 30)
    line = min(image.getpixel((x, row)) for x in xs for row in (y - 1, y, y + 1))
    ground = min(image.getpixel((x, y + 8)) for x in xs)
    return line < ground - 3


def test_a_run_has_no_grid_line_in_its_index_column(page):
    rows = page.locator('[data-testid="stDataFrame"]').first.locator(
        'table[role="grid"] tbody tr'
    )
    outer = [row.locator("td").first.text_content() for row in rows.all()]
    # Whatever the order the grid shows: the line above a row goes when its
    # outer label continues the run above.
    joined = [outer[row] == outer[row - 1] for row in (1, 2, 3)]
    assert any(joined)
    assert not all(joined)

    assert [lined(page, 0, OUTER, row) for row in (1, 2, 3)] == [not j for j in joined]
    assert [lined(page, 0, INNER, row) for row in (1, 2, 3)] == [True, True, True]
    assert [lined(page, 0, DATA, row) for row in (1, 2, 3)] == [True, True, True]
    assert [lined(page, 1, OUTER, row) for row in (1, 2, 3)] == [True, True, True]
