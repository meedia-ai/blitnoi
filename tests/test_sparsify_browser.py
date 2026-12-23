# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Sparsified tables in a browser, on the pinned bundle: what shows, the
borders inside groups, the full labels, and the id and class scheme the
rules rely on (docs/specs/speci_issue_5370.md, AC-2, AC-4, AC-8, AC-10)."""

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

SCRIPT = """\
import pandas as pd
import blitnoi as bn

index = pd.MultiIndex.from_tuples(
    [("one", "a"), ("one", "b"), ("two", "a"), ("two", "b")], names=["A", "B"]
)
columns = pd.MultiIndex.from_product(
    [["Decision Tree", "Regression"], ["Tumour", "Non-Tumour"]]
)
frame = pd.DataFrame([[1.5, 2, 3, 4]] * 4, index=index, columns=columns)
bn.table(frame, sparsify=True)
bn.table(frame)
outer = list(range(20))
outer[1] = outer[0]
outer[-1] = outer[-2]
isolated = pd.DataFrame(
    {"value": range(20)}, index=pd.MultiIndex.from_arrays([outer, range(20)])
)
bn.table(isolated, sparsify=True)
bn.text("end")
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    app = tmp_path_factory.mktemp("sparsify") / "app.py"
    app.write_text(SCRIPT, encoding="utf-8")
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
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.goto(f"http://127.0.0.1:{port}/")
            page.get_by_text("end").wait_for()
            # The tables draw some 60 ms after the text that follows them.
            page.locator("table").nth(2).wait_for()
            yield page
            browser.close()
    finally:
        process.terminate()
        process.wait(timeout=10)


def cells(page, table, selector):
    return page.evaluate(
        """([table, selector]) => [...document.querySelectorAll('table')[table]
            .querySelectorAll(selector)].map(cell => {
                const style = getComputedStyle(cell);
                return {
                    id: cell.id,
                    text: cell.textContent.trim(),
                    color: style.color,
                    bottom: style.borderBottomStyle,
                    right: style.borderRightStyle,
                    align: style.textAlign,
                };
            })""",
        [table, selector],
    )


TRANSPARENT = "rgba(0, 0, 0, 0)"


def test_repeated_row_labels_are_hidden_but_kept(page):
    outer = cells(page, 0, 'th[scope="row"].level0')

    assert [cell["text"] for cell in outer] == ["one", "one", "two", "two"]
    assert [cell["color"] == TRANSPARENT for cell in outer] == [
        False,
        True,
        False,
        True,
    ]
    assert [cell["bottom"] for cell in outer][:3] == ["none", "solid", "none"]
    assert all(
        cell["id"].endswith(f"_level0_row{row}") for row, cell in enumerate(outer)
    )
    inner = cells(page, 0, 'th[scope="row"].level1')
    assert all(cell["color"] != TRANSPARENT for cell in inner)


def test_repeated_header_labels_are_hidden_but_kept(page):
    top = cells(page, 0, "th.col_heading.level0")

    assert [cell["text"] for cell in top] == [
        "Decision Tree",
        "Decision Tree",
        "Regression",
        "Regression",
    ]
    assert [cell["color"] == TRANSPARENT for cell in top] == [False, True, False, True]
    assert [cell["right"] for cell in top][:3] == ["none", "solid", "none"]
    assert top[0]["align"] == "left"


def test_data_cells_are_unchanged(page):
    sparse = [cell["text"] for cell in cells(page, 0, "td")]
    plain = [cell["text"] for cell in cells(page, 1, "td")]

    assert sparse == plain
    assert sparse[0] == "1.5000"


def test_isolated_groups_keep_their_labels_and_borders(page):
    outer = cells(page, 2, 'th[scope="row"].level0')
    assert [i for i, cell in enumerate(outer) if cell["color"] == TRANSPARENT] == [
        1,
        19,
    ]
    # The frontend also removes the table's final bottom border.
    assert [i for i, cell in enumerate(outer[:-1]) if cell["bottom"] == "none"] == [
        0,
        18,
    ]
    assert outer[0]["text"] == outer[1]["text"] == "0"
    assert outer[18]["text"] == outer[19]["text"] == "18"
    assert all(
        cell["color"] != TRANSPARENT
        for cell in cells(page, 2, 'th[scope="row"].level1')
    )
    assert [cell["text"] for cell in cells(page, 2, "td")] == [
        str(i) for i in range(20)
    ]
