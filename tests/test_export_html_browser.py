# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A single-file snapshot, opened from disk in Chromium and Firefox: it shows
the page, with its charts, image and dataframe, which stay interactive, and
frozen widgets, and asks nothing of any server
(docs/specs/speci_issue_611.md, AC-18 with AC-4 and AC-5)."""

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
pytest.importorskip("plotly")

from blitnoi.testing.v1 import AppTest  # noqa: E402

SCRIPT = """\
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import blitnoi as bn

bn.title("Quarterly report")
first, second = bn.tabs(["Summary", "Details"])
first.write("Revenue grew")
first.line_chart(pd.DataFrame({"revenue": [3, 5, 4, 7]}))
second.write("Hidden until clicked")
bn.plotly_chart(go.Figure(go.Scatter(x=list(range(10)), y=list(range(10)))))
bn.dataframe(pd.DataFrame({"n": [2, 3, 1]}), hide_index=True)
bn.image(np.full((8, 8, 3), 200, dtype=np.uint8))
bn.slider("Level", 0, 10, 5)
bn.button("Refresh")
"""


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory):
    folder = tmp_path_factory.mktemp("html")
    script = folder / "report.py"
    script.write_text(SCRIPT, encoding="utf-8")
    return AppTest.from_file(str(script)).run().export(folder / "report.html")


def x_range(plot):
    return plot.evaluate("plot => plot.layout.xaxis.range.slice()")


@pytest.mark.parametrize("engine", ["chromium", "firefox"])
def test_the_single_file_opens_from_disk(snapshot, engine):
    with sync_api.sync_playwright() as playwright:
        try:
            browser = getattr(playwright, engine).launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no {engine}: {error}")
        page = browser.new_page()
        requests, sockets = [], []
        page.on("request", lambda request: requests.append(request.url))
        page.on("websocket", lambda socket: sockets.append(socket.url))
        page.goto(snapshot.as_uri())

        page.get_by_text("Quarterly report").wait_for(timeout=30000)
        page.locator('[role="graphics-document"]').first.wait_for()
        image = page.locator('[data-testid="stImage"] img').first
        image.wait_for()
        assert image.evaluate("img => img.complete && img.naturalWidth") == 8

        # AC-4: the second tab, a Plotly zoom, a dataframe sort.
        page.get_by_role("tab", name="Details").click()
        page.get_by_text("Hidden until clicked").wait_for()
        plot = page.locator(".js-plotly-plot").first
        plot.locator(".nsewdrag").first.wait_for()
        plot.scroll_into_view_if_needed()
        before = x_range(plot)
        box = plot.locator(".nsewdrag").first.bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + box["height"] / 2)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] * 0.6, box["y"] + box["height"] / 2)
        page.mouse.up()
        page.wait_for_function(
            "([plot, before]) => plot.layout.xaxis.range[0] !== before[0]",
            arg=[plot.element_handle(), before],
        )
        grid = page.locator('[data-testid="stDataFrame"]').first
        cells = grid.locator('table[role="grid"] tbody td')
        cells.first.wait_for(state="attached")
        assert cells.all_text_contents() == ["2", "3", "1"]
        grid.scroll_into_view_if_needed()
        header = grid.locator('[data-testid="stDataFrameResizable"]').bounding_box()
        page.mouse.click(header["x"] + 20, header["y"] + 17)
        page.wait_for_function(
            "grid => [...grid.querySelectorAll('table[role=grid] tbody td')]"
            ".map(td => td.textContent).join() === '1,2,3'",
            arg=grid.element_handle(),
        )

        # AC-5: frozen widgets, no error.
        value = page.locator('[data-testid="stSliderThumbValue"]').first
        assert value.inner_text() == "5"
        assert page.locator('[data-testid="stSlider"] input').first.is_disabled()
        value.scroll_into_view_if_needed()
        slider = page.locator('[data-testid="stSlider"]').first.bounding_box()
        page.mouse.click(
            slider["x"] + slider["width"] - 5, slider["y"] + slider["height"] - 10
        )
        assert page.get_by_role("button", name="Refresh").is_disabled()
        page.get_by_role("button", name="Refresh").click(force=True)
        page.wait_for_timeout(300)
        assert value.inner_text() == "5"
        assert page.locator('[role="dialog"]').count() == 0
        browser.close()

    assert not sockets
    assert all(url.split(":", 1)[0] in {"file", "blob", "data"} for url in requests)
