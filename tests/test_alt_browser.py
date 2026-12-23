# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Text alternatives in a browser, on the pinned bundle: what Streamlit's
frontend makes of the `alt` Blitnoï sends, the accessible names of charts,
diagrams, grids and tables and the `alt` of images."""

import os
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
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        pages.append(page)
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_text("end").wait_for()
        return page

    yield open_app
    for page in pages:
        page.close()
    for process in processes:
        process.terminate()
        process.wait(timeout=10)


HEADER = (
    "import blitnoi as bn\nimport pandas as pd\ndf = pd.DataFrame({'a': [1, 3, 2]})\n"
)


def test_a_chart_s_accessible_name_is_its_text(open_app):
    page = open_app(HEADER + "bn.line_chart(df, alt='Sales by month')\nbn.text('end')")

    chart = page.locator('[role="graphics-document"][aria-label="Sales by month"]')
    chart.wait_for()
    assert chart.count() == 1


def test_markup_in_the_text_stays_text(open_app):
    text = '"><img src=x onerror=alert(1)>'
    page = open_app(HEADER + f"bn.line_chart(df, alt={text!r})\nbn.text('end')")

    page.locator('[role="graphics-document"]').first.wait_for()
    labels = page.eval_on_selector_all(
        '[role="graphics-document"]',
        "nodes => nodes.map(n => n.getAttribute('aria-label'))",
    )
    assert text in labels
    assert page.locator('img[src="x"]').count() == 0


ECHARTS = (
    "import blitnoi as bn\n"
    "option = {'xAxis': {'type': 'category', 'data': ['a', 'b']},\n"
    "          'yAxis': {'type': 'value'},\n"
    "          'series': [{'type': 'bar', 'data': [1, 3]}]}\n"
)


def test_an_echarts_chart_s_accessible_name_is_its_text(open_app):
    page = open_app(
        ECHARTS + "bn.echarts_chart(option, alt='Bar chart of two values')\n"
        "bn.echarts_chart(option)\n"
        "bn.text('end')"
    )

    page.locator('[role="img"][aria-label="Bar chart of two values"]').wait_for()
    labels = page.eval_on_selector_all(
        '[data-testid="stEChartsChart"]',
        "nodes => nodes.map(n => n.getAttribute('aria-label'))",
    )

    # The text replaces the description ECharts builds out of the data, which
    # the chart without a text keeps, as on Streamlit.
    assert labels[0] == "Bar chart of two values"
    assert labels[1].startswith("This is a chart")


def test_a_diagram_s_title_is_its_text(open_app):
    page = open_app(
        "import blitnoi as bn\n"
        "bn.mermaid_chart('graph TD\\nA-->B', alt='Orders flow')\n"
        "bn.mermaid_chart('graph TD\\nC-->D')\n"
        "bn.text('end')"
    )

    # Streamlit shows a diagram as an image, named after its accTitle.
    page.locator('img[alt="Orders flow"]').wait_for()
    names = page.eval_on_selector_all(
        'img[src^="blob:"]', "nodes => nodes.map(n => n.getAttribute('alt'))"
    )
    assert names == ["Orders flow", "Mermaid flowchart"]


IMAGES = (
    "import blitnoi as bn\nimport numpy as np\n"
    "img = np.zeros((4, 4, 3), dtype=np.uint8)\n"
)


def alts(page):
    page.locator('[data-testid="stImage"] img').first.wait_for()
    return page.eval_on_selector_all(
        '[data-testid="stImage"] img', "nodes => nodes.map(n => n.getAttribute('alt'))"
    )


def test_an_image_s_alt_is_its_text(open_app):
    page = open_app(
        IMAGES + "bn.image(img, caption='C', alt='A black square')\n"
        "bn.image(img)\nbn.text('end')"
    )

    # Without `alt`, an image has none, as on Streamlit.
    assert alts(page) == ["A black square", None]
    assert page.get_by_text("C", exact=True).is_visible()


def test_each_image_of_a_list_has_its_own_text(open_app):
    page = open_app(IMAGES + "bn.image([img, img], alt=['A', None])\nbn.text('end')")

    assert alts(page) == ["A", None]


def test_a_decorative_image_has_an_empty_alt(open_app):
    page = open_app(IMAGES + "bn.image(img, alt='')\nbn.text('end')")

    assert alts(page) == [""]


def test_a_figure_s_alt_is_its_text(open_app):
    page = open_app(
        "import blitnoi as bn\nimport matplotlib\nmatplotlib.use('Agg')\n"
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\n"
        "ax.plot([1, 2])\nbn.pyplot(fig, alt='A rising line')\nbn.text('end')"
    )

    assert alts(page) == ["A rising line"]


def test_markup_in_an_image_s_text_stays_text(open_app):
    text = '"><img src=x onerror=alert(1)>'
    page = open_app(IMAGES + f"bn.image(img, alt={text!r})\nbn.text('end')")

    assert alts(page) == [text]
    assert page.locator('img[src="x"]').count() == 0


def grid_names(page):
    grids = '[data-testid="stDataFrameResizable"]'
    page.locator(grids).first.wait_for(state="attached")
    return page.eval_on_selector_all(
        grids, "nodes => nodes.map(n => n.getAttribute('aria-label'))"
    )


def test_a_grid_s_name_is_its_text(open_app):
    page = open_app(
        HEADER + "bn.dataframe(df, alt='Sales by region')\n"
        "bn.data_editor(df, alt='Targets')\nbn.dataframe(df)\nbn.text('end')"
    )

    assert grid_names(page) == ["Sales by region", "Targets", None]


def test_a_grid_s_name_follows_its_text(open_app):
    page = open_app(
        HEADER + "later = bn.checkbox('Later')\n"
        "bn.dataframe(df, alt='Later' if later else 'Sooner')\nbn.text('end')"
    )

    assert grid_names(page) == ["Sooner"]
    page.get_by_text("Later").click()
    page.locator('[role="region"][aria-label="Later"]').wait_for(state="attached")


def test_a_table_s_name_is_its_text(open_app):
    page = open_app(HEADER + "bn.table(df, alt='Totals')\nbn.table(df)\nbn.text('end')")

    tables = page.locator('[data-testid="stTableStyledTable"]')
    tables.first.wait_for()
    assert [tables.nth(i).get_attribute("aria-label") for i in range(2)] == [
        "Totals",
        None,
    ]
    assert page.get_by_role("table", name="Totals").count() == 1


CHARTS = (
    "import blitnoi as bn\nimport pandas as pd\nimport plotly.graph_objects as go\n"
    "bn.plotly_chart(go.Figure(go.Bar(y=[1, 2])), alt='Two bars, the second taller')\n"
    "bn.plotly_chart(go.Figure(go.Bar(y=[3])))\n"
    "bn.graphviz_chart('digraph { a -> b }', alt='a leads to b')\n"
    "bn.graphviz_chart('digraph { c -> d }')\n"
    "bn.map(pd.DataFrame({'lat': [48.85], 'lon': [2.35]}), alt='A point in Paris')\n"
    "bn.map(pd.DataFrame({'lat': [45.76], 'lon': [4.83]}))\n"
    "bn.text('end')\n"
)


def names(page, selector, attribute="aria-label"):
    return page.eval_on_selector_all(
        selector,
        f"nodes => nodes.map(n => [n.getAttribute('role'), n.getAttribute('{attribute}')])",
    )


def test_charts_are_named_after_their_text(open_app):
    page = open_app(CHARTS)
    page.locator('[data-testid="stGraphVizChart"] svg').nth(1).wait_for()
    page.locator('[data-testid="stDeckGlJsonChart"]').nth(1).wait_for()

    assert names(page, '[data-testid="stPlotlyChart"]') == [
        ["figure", "Two bars, the second taller"],
        [None, None],
    ]
    assert names(page, '[data-testid="stGraphVizChart"]') == [
        ["figure", "a leads to b"],
        [None, None],
    ]
    assert names(page, '[data-testid="stDeckGlJsonChart"]') == [
        ["figure", "A point in Paris"],
        [None, None],
    ]


def test_markup_in_a_chart_s_text_stays_text(open_app):
    text = '"><img src=x onerror=alert(1)>'
    page = open_app(
        "import blitnoi as bn\nimport plotly.graph_objects as go\n"
        f"bn.plotly_chart(go.Figure(go.Bar(y=[1])), alt={text!r})\nbn.text('end')"
    )

    page.locator('[data-testid="stPlotlyChart"]').wait_for()
    assert names(page, '[data-testid="stPlotlyChart"]') == [["figure", text]]
    assert page.locator('img[src="x"]').count() == 0
