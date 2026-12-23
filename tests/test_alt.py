# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Text alternatives: Streamlit's `alt` since 1.65, and what each element
carries."""

import json
import logging
import re

import pytest

from blitnoi import _alt
from blitnoi.testing.v1 import AppTest

HEADER = "import blitnoi as bn\nimport numpy as np\nimport pandas as pd\n"


@pytest.fixture
def warnings(monkeypatch):
    logged = []
    monkeypatch.setattr(
        _alt._LOGGER,
        "warning",
        lambda message, *args, **_: logged.append(message % args),
    )
    return logged


def run(body):
    return AppTest.from_string(HEADER + body).run()


def alt(element):
    """The `alt` an element was sent with, None without one."""
    proto = element.proto
    if element.type == "markdown":
        match = re.search(r"^\s*%%\s*stAlt\s*:\s?(.*)$", proto.body, re.MULTILINE)
        return match.group(1).strip() if match else None
    if hasattr(proto, "imgs"):
        alts = [image.alt if image.HasField("alt") else None for image in proto.imgs]
        return None if all(a is None for a in alts) else alts
    return proto.alt if proto.HasField("alt") else None


@pytest.mark.parametrize(
    ("value", "allow_empty", "expected"),
    [
        (None, False, None),
        ("  Sales \n by\tmonth ", False, "Sales \n by\tmonth"),
        (3, False, "3"),
        ("", True, ""),
        ("", False, None),
        ("  ", True, None),
    ],
)
def test_normalize_alt_is_streamlit_s(value, allow_empty, expected):
    assert _alt.normalize_alt(value, allow_empty=allow_empty) == expected


def test_a_blank_alt_is_ignored_with_a_warning(warnings):
    assert _alt.normalize_alt("   ") is None
    assert warnings == [
        (
            "`alt` was empty or whitespace-only and will be ignored. "
            "Pass a non-empty description, or omit `alt`."
        )
    ]


@pytest.mark.parametrize(
    ("images", "alt", "message", "error_id"),
    [
        (
            "[img, img]",
            "'A'",
            (
                "A single `alt` string can only be used with a single image. You "
                "passed 2 images; provide a sequence of 2 alt values (use None to "
                "skip an image)."
            ),
            "image-alt-count-mismatch",
        ),
        (
            "[img, img]",
            "['A']",
            "Cannot pair 1 alt values with 2 images.",
            "image-alt-count-mismatch",
        ),
        (
            "{1, 2}",
            "['A', 'B']",
            (
                "A sequence-valued `alt` cannot be paired with a set of images "
                "because set order is undefined. Pass a list or tuple of images."
            ),
            "image-alt-with-set",
        ),
    ],
)
def test_images_pair_with_their_alt(images, alt, message, error_id):
    at = run(
        f"img = np.zeros((2, 2, 3), dtype=np.uint8)\nbn.image({images}, alt={alt})"
    )

    assert at.exception[0].value == message
    assert at.exception[0].proto.message == message


def test_each_element_carries_its_alt():
    at = run(
        """
img = np.zeros((4, 4, 3), dtype=np.uint8)
df = pd.DataFrame({"a": [1, 2]})
bn.image([img, img], alt=["Red square", None])
bn.image(img, alt="")
bn.image(img)
bn.line_chart(df, alt="  Sales by month ")
bn.bar_chart(df)
bn.dataframe(df, alt="Sales table")
bn.table(df, alt="Small table")
bn.mermaid_chart("graph TD\\nA-->B", alt="Flow")
bn.mermaid_chart("graph TD\\nA-->B")
"""
    )

    assert [alt(image) for image in at.image] == [["Red square", None], [""], None]
    charts = at.get("vega_lite_chart")
    assert [alt(chart) for chart in charts] == ["Sales by month", None]
    assert alt(at.dataframe[0]) == "Sales table"
    assert alt(at.table[0]) == "Small table"
    assert [alt(markdown) for markdown in at.markdown] == ["Flow", None]


def test_elements_carry_alt_in_streamlit_s_field():
    pytest.importorskip("pydeck")
    at = run(
        """
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import plotly.graph_objects as go
import pydeck as pdk
df = pd.DataFrame({"a": [1, 2]})
fig, ax = plt.subplots()
bn.pyplot(fig, alt="Figure")
bn.data_editor(df, alt="Edits")
bn.plotly_chart(go.Figure(go.Bar(y=[1, 2])), alt="Two bars")
bn.graphviz_chart("digraph { a -> b }", alt="a leads to b")
bn.pydeck_chart(pdk.Deck(), alt="A map")
bn.map(pd.DataFrame({"lat": [48.85], "lon": [2.35]}), alt="Paris")
bn.echarts_chart({"series": [{"type": "bar", "data": [1, 2]}]}, alt="Bars")
bn.audio(b"RIFF", format="audio/wav", alt="A chime")
bn.video(b"\\x00", format="video/mp4", alt="A clip")
bn.iframe("https://example.com", alt="Example")
"""
    )

    assert alt(at.image[0]) == ["Figure"]
    assert alt(at.dataframe[0]) == "Edits"
    alts = {
        name: [alt(element) for element in at.get(name)]
        for name in (
            "plotly_chart",
            "graphviz_chart",
            "deck_gl_json_chart",
            "echarts_chart",
            "audio",
            "video",
            "iframe",
        )
    }
    assert alts == {
        "plotly_chart": ["Two bars"],
        "graphviz_chart": ["a leads to b"],
        "deck_gl_json_chart": ["A map", "Paris"],
        "echarts_chart": ["Bars"],
        "audio": ["A chime"],
        "video": ["A clip"],
        "iframe": ["Example"],
    }


def test_specs_stay_the_app_s():
    at = run(
        "df = pd.DataFrame({'a': [1, 2]})\n"
        "bn.line_chart(df, alt='Sales by month')\n"
        "bn.line_chart(df)\n"
        "option = {'series': [{'type': 'bar', 'data': [1, 2]}]}\n"
        "bn.echarts_chart(option, alt='Two bars')\n"
        "bn.echarts_chart(option)\n"
    )

    described, plain = (c.proto.spec for c in at.get("vega_lite_chart"))
    assert described == plain
    assert "description" not in json.loads(plain)
    described, plain = (c.proto.spec for c in at.get("echarts_chart"))
    assert described == plain
    assert "aria" not in json.loads(plain)


def test_alt_enters_the_id_of_a_chart_with_selections():
    at = AppTest.from_string(
        HEADER
        + """
spec = {
    "mark": "point",
    "params": [{"name": "picked", "select": "point"}],
    "encoding": {"x": {"field": "a", "type": "quantitative"}},
}
runs = bn.session_state.get("runs", 0)
bn.session_state.runs = runs + 1
bn.vega_lite_chart(
    pd.DataFrame({"a": [1, 2]}), spec, on_select="rerun",
    alt="Points" if runs else None,
)
"""
    )
    first = at.run().get("vega_lite_chart")[0]
    second = at.run().get("vega_lite_chart")[0]

    assert (alt(first), alt(second)) == (None, "Points")
    assert "" != first.proto.id != second.proto.id != ""


def test_the_overrides_are_logged(caplog):
    with caplog.at_level(logging.WARNING):
        run(
            """
import altair as alt
chart = alt.Chart(pd.DataFrame({"a": [1]}), description="D").mark_bar().encode(x="a")
bn.altair_chart(chart, alt="A")
bn.echarts_chart(
    {"series": [{"type": "bar", "data": [1]}], "aria": {"label": {"description": "E"}}},
    alt="B",
)
"""
        )

    messages = [record.getMessage() for record in caplog.records]
    assert (
        "The Vega-Lite / Altair chart already sets description='D'. "
        "The alt='A' parameter overrides it for the accessible name." in messages
    )
    assert (
        "The ECharts option already sets aria.label.description='E'. "
        "The alt='B' parameter overrides it for the accessible name." in messages
    )


def test_mermaid_diagrams_get_streamlit_s_marker(warnings):
    at = run(
        'bn.mermaid_chart("---\\ntitle: x\\n---\\n%% note\\n%% stAlt: Old\\n'
        'graph TD\\naccTitle: Mine\\nA-->B", alt="Orders\\n flow")'
    )

    body = at.markdown[0].value
    assert "---\ntitle: x\n---\n%% note\n%% stAlt: Orders flow\ngraph TD\n" in body
    assert "accTitle: Mine" in body
    assert "Old" not in body
    assert warnings == [
        (
            "The Mermaid diagram already sets accessibility directives "
            "['accTitle: Mine']. The alt='Orders flow' parameter overrides them "
            "for the accessible name."
        )
    ]


def test_without_alt_the_elements_are_streamlit_s():
    at = run(
        "bn.mermaid_chart('graph TD\\nA-->B')\nbn.line_chart(pd.DataFrame({'a': [1]}))"
    )

    assert "stAlt" not in at.markdown[0].value
    assert not at.get("vega_lite_chart")[0].proto.HasField("alt")
