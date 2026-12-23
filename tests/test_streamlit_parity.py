# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Runs the same scripts with Streamlit and with Blitnoï, only changing the
import, and checks that the browser receives the same elements, including
after interactions with widgets.

The reference is Streamlit whose page names Blitnoï where Streamlit names
itself, as Blitnoï's does (docs/specs/extensions_policy.md, P-4): the name is
part of what Blitnoï is to show (compat/blitnoized_streamlit.py).

The tests speak Streamlit's protocol: to Streamlit on `/_stcore/stream`, to
Blitnoï over its session protocol, which tests/session_socket.py translates,
as Blitnoï's browser speaks it. Where the session protocol replaces one of
Streamlit's mechanisms by design (docs/specs/session_protocol.md), a test
checks the equivalent that the browser sees. The pages are also compared
with Streamlit's in the browser (tests/test_session_corpus_browser.py,
compat/run_playwright.py)."""

import asyncio
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import session_socket
from server_utils import free_port, multipart, server
from server_utils import receive_run as _receive_run

websockets = session_socket.websockets_module(
    pytest.importorskip("websockets"), media_names=True
)
BackMsg = pytest.importorskip("streamlit.proto.BackMsg_pb2").BackMsg
ForwardMsg = pytest.importorskip("streamlit.proto.ForwardMsg_pb2").ForwardMsg
Delta = pytest.importorskip("streamlit.proto.Delta_pb2").Delta
text_format = pytest.importorskip("google.protobuf.text_format")
unknown_fields = pytest.importorskip("google.protobuf.unknown_fields")

# Found by `-m` on the servers' path, which the fixture below extends.
COMPAT = Path(__file__).resolve().parents[1] / "compat"
STREAMLIT = [
    "blitnoized_streamlit",
    "run",
    "--server.headless",
    "true",
    "--browser.gatherUsageStats",
    "false",
    "--server.fileWatcherType",
    "none",
]
BLITNOI = ["blitnoi", "run", "--server.headless", "true"]


@pytest.fixture(autouse=True)
def _reference_on_path(monkeypatch):
    """The servers the tests start find `blitnoized_streamlit`."""
    path = os.environ.get("PYTHONPATH")
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([str(COMPAT), *([path] if path else [])])
    )


ELEMENTS_SCRIPT = """\
import {module} as st

st.title("Title")
st.title("No anchor", anchor=False)
st.header("Header", divider=True)
st.subheader("Subheader", anchor="custom", help="Some help")
st.markdown("Some **bold** text")
st.markdown("<b>html</b>", unsafe_allow_html=True, width="content", text_alignment="center")
st.markdown('''
    Indented
    markdown
''')
st.caption("A caption")
st.text("Fixed width", width=300)
st.code("\\nprint('hi')\\n", language=None, line_numbers=True)
st.write("Written string")
st.write(42)
st.write("a", 1, "b", 2.5)
st.write("with `backticks`", "multi\\nline")
st.exception(ValueError("shown"))
1 / 0
"""

WIDGETS_SCRIPT = """\
import {module} as st

if "clicks" not in st.session_state:
    st.session_state.clicks = 0


def count(step):
    st.session_state.clicks += step


def reset_name():
    st.session_state.name = "Reset"


clicked = st.button("Click me", on_click=count, args=(1,))
st.button("Reset name", on_click=reset_name)
agree = st.checkbox("Agree", value=True)
dark = st.toggle("Dark mode")
level = st.slider("Level", 0, 10, 5)
ratio = st.slider("Ratio", 0.0, 1.0, 0.25, step=0.05)
span = st.slider("Span", 0, 100, (20, 80))
name = st.text_input("Name", "Ada", key="name")
bio = st.text_area("Bio", placeholder="Tell us")
amount = st.number_input("Count", value=3, min_value=0, max_value=10)
price = st.number_input("Price", value=1.5, step=0.5)
fruit = st.selectbox("Fruit", ["apple", "banana", "cherry"], index=1)
size = st.radio("Size", ["S", "M", "L"], horizontal=True)
tags = st.multiselect("Tags", ["a", "b", "c"], default=["b"])
st.write("clicked", clicked, "clicks", st.session_state.clicks)
st.write("values", agree, dark, level, ratio, span, name, bio, amount, price, fruit, size)
st.write("tags", ", ".join(tags))
"""


CONTROL_SCRIPT = """\
import {module} as st

if "runs" not in st.session_state:
    st.session_state.runs = 0
st.session_state.runs += 1
st.write("run", st.session_state.runs)
if st.session_state.runs < 3:
    st.rerun()
st.write("before stop")
st.stop()
st.write("after stop")
"""

SLOW_SCRIPT = """\
import time

import {module} as st

for i in range(10):
    st.write("step", i)
    time.sleep(0.2)
st.write("end")
"""

FORM_SCRIPT = """\
import {module} as st

if "sent" not in st.session_state:
    st.session_state.sent = 0


def count():
    st.session_state.sent += 1


with st.form("profile"):
    st.write("Your profile")
    level = st.slider("Level", 0, 10, 5)
    name = st.text_input("Name", "Ada")
    agree = st.checkbox("Agree")
    submitted = st.form_submit_button("Send")
st.write("submitted", submitted, "values", level, name, agree)

later = st.form("later", clear_on_submit=True, enter_to_submit=False, border=False)
st.write("between")
note = later.text_area("Note")
later.form_submit_button("Go", on_click=count, type="primary")
st.write("note", note, "sent", st.session_state.sent)

placeholder = st.text("first")
placeholder.text("replaced")


def attempt(action):
    try:
        action()
    except Exception as error:
        st.write(type(error).__name__, str(error))


with st.form("rules"):
    attempt(lambda: st.button("Inside"))
    attempt(lambda: st.checkbox("Callback", on_change=count))
    attempt(lambda: st.form("nested"))
    st.form_submit_button("Check")
attempt(lambda: st.form_submit_button("Outside"))
attempt(lambda: st.form("rules"))
attempt(lambda: st.session_state.__setitem__("rules", 1))
keys = st.session_state.to_dict()
st.write(", ".join(sorted(key for key in keys if key.startswith("FormSubmitter"))))
"""

# Forms without rules, as Blitnoï sends them next to a form with rules
# (docs/specs/speci_issue_7165.md, AC-1): only Blitnoï takes the parameters,
# which a form without rules may pass as long as they ask for nothing.
FORM_RULES_SCRIPT = """\
import {module} as st

EXT = hasattr(st, "ext")
NONE = dict(required=False, validator=None) if EXT else {{}}
SKIP = dict(skip_validation=True) if EXT else {{}}

with st.form("plain"):
    first = st.text_input("First", **NONE)
    st.form_submit_button("Keep", **SKIP)
st.write("first", first)

with st.form("cleared", clear_on_submit=True, **(dict(validator=None) if EXT else {{}})):
    second = st.text_input("Second", **NONE)
    st.form_submit_button("Clear", **SKIP)
st.write("second", second)

with st.form("ruled", clear_on_submit=True):
    st.text_input("Third", **(dict(required=True) if EXT else {{}}))
    st.form_submit_button("Check")
"""
# Where the form with rules is, whose elements differ.
RULED_FORM_PATH = (0, 4)

OPTIONS_SCRIPT = """\
from datetime import date, datetime, time, timedelta, timezone

import {module} as st

day = st.slider("Day", date(2024, 1, 1), date(2024, 12, 31), date(2024, 5, 1))
hour = st.slider("Hour", value=time(9, 30))
utc = timezone.utc
span = st.slider(
    "Span",
    value=(datetime(2024, 3, 1, 8, tzinfo=utc), datetime(2024, 3, 2, 20, tzinfo=utc)),
    step=timedelta(hours=1),
    format="MM/DD HH:mm",
)
near = st.slider("Near", value=datetime(2024, 3, 1, 12))
email = st.text_input("Email", type="email")
site = st.text_input("Website", "https://example.com", type="url", icon="")
code = st.text_input("Code", validate=(r"^[A-Z]{{3}}$", "Three capitals"))
free = st.text_input("Free", type="email", validate="")
go = st.button("Go", shortcut="Ctrl+Enter")
st.write("day", str(day), "hour", str(hour))
st.write("span", str(span[0]), str(span[1]), "near", str(near))
st.write("text", email, site, code, free, "go", go)
"""
LAYOUT_SCRIPT = """\
import {module} as st

st.sidebar.title("Sidebar")
level = st.sidebar.slider("Level", 0, 10, 5)
with st.sidebar:
    st.write("in the sidebar", level)
    st.slider("Same", 0, 10, 1)
st.slider("Same", 0, 10, 1)

left, right = st.columns(2)
left.write("left")
with right:
    st.button("Right button")
    box = st.container(border=True, key="box")
    box.text("in the box")
a, b, c = st.columns([3, 1, 1], gap="large", vertical_alignment="center", border=True)
b.checkbox("Mid")
d1, d2 = st.columns(2, divider=True, border=True)
d2.text("divided")
with st.container(horizontal=True, horizontal_alignment="distribute", gap=None, height=200):
    st.button("One")
    st.button("Two")
tall = st.container(height="stretch", width="content", vertical_alignment="bottom", autoscroll=True)
tall.write("tall")
with st.form("in columns"):
    x, y = st.columns(2, gap=12)
    x.text_input("Inside")
    y.form_submit_button()
st.write("after", level)


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("l1", lambda: st.columns(0))
attempt("l2", lambda: st.columns([1, -1]))
attempt("l3", lambda: st.columns("ab"))
attempt("l4", lambda: st.columns(2, vertical_alignment="middle"))
attempt("l5", lambda: st.columns(2, gap="huge"))
attempt("l6", lambda: st.container(wrap=False))
attempt("l7", lambda: st.container(horizontal_alignment="middle"))
attempt("l8", lambda: st.columns(2, width="content"))
attempt("l9", lambda: st.container(key="box"))
attempt("l10", lambda: st.container(gap=-1))
attempt("l11", lambda: st.columns(2, divider="red"))
attempt("l12", lambda: st.columns(2, divider=None, wrap=None))
"""
OPENABLE_SCRIPT = """\
import {module} as st

with st.expander("Details", expanded=True, icon=":material/info:"):
    st.write("inside the expander")
compact = st.expander("Compact", type="compact", key="compact")
compact.text("compact body")
tracked = st.expander("Tracked", on_change="rerun", key="tracked")
tracked.write("tracked body")
st.write("tracked open", tracked.open)
first, second, third = st.tabs(["One", "Two", "Three"], default="Two")
first.write("first tab")
with second:
    st.slider("In a tab", 0, 10, 3)
live = st.tabs(["A", "B"], on_change="rerun", key="live", height=150)
st.write("tabs open", live[0].open, live[1].open)
with st.popover("Settings", icon="⚙️", help="More"):
    st.checkbox("Advanced")
pop = st.popover("Tracked popover", on_change="rerun", type="primary", width="stretch", key="pop")
pop.write("in the popover")
st.write("popover open", pop.open)
with st.form("tabbed"):
    left, right = st.tabs(["Left", "Right"])
    left.text_input("Name")
    right.form_submit_button()


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("o1", lambda: st.expander("X", type="huge"))
attempt("o2", lambda: st.expander("X2", on_change="later"))
attempt("o3", lambda: st.tabs([]))
attempt("o4", lambda: st.tabs(["a", 1]))
attempt("o5", lambda: st.tabs(["a"], default="z"))
attempt("o6", lambda: st.popover("P", type="huge"))
attempt("o7", lambda: st.expander(None))
attempt("o8", lambda: st.popover("P2", width=0))
"""
PICKERS_SCRIPT = """\
import datetime as dt

import {module} as st

size = st.select_slider("Size", ["S", "M", "L", "XL"], value="M")
span = st.select_slider("Span", options=range(10), value=(2, 7), format_func=lambda n: f"#{{n}}")
color = st.color_picker("Color", "#00ffaa")
when = st.time_input("When", dt.time(9, 30))
exact = st.time_input("Exact", "14:05:30", step=30, format="12h")
unset = st.time_input("Unset", None)
day = st.date_input("Day", dt.date(2024, 5, 1), min_value=dt.date(2024, 1, 1), max_value=dt.date(2024, 12, 31))
trip = st.date_input("Trip", (dt.date(2024, 6, 1), dt.date(2024, 6, 10)), format="DD.MM.YYYY")
empty = st.date_input("Empty", None, min_value=dt.date(2020, 1, 1), max_value=dt.date(2030, 1, 1))
st.write("values", str(size), str(span), color, str(when), str(exact), str(unset))
st.write("dates", str(day), str(trip), str(empty))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("w1", lambda: st.select_slider("W1", []))
attempt("w2", lambda: st.select_slider("W2", ["a"], value="z"))
attempt("w3", lambda: st.color_picker("W3", "red"))
attempt("w4", lambda: st.color_picker("W4", 3))
attempt("w5", lambda: st.time_input("W5", dt.time(1), step=0))
attempt("w6", lambda: st.time_input("W6", dt.time(1), step=1.5))
attempt("w7", lambda: st.time_input("W7", dt.time(1), format="25h"))
attempt("w8", lambda: st.time_input("W8", "noon"))
attempt("w9", lambda: st.date_input("W9", dt.date(2024, 1, 1), format="YYYY"))
attempt("w10", lambda: st.date_input("W10", dt.date(2024, 1, 1), min_value=dt.date(2025, 1, 1)))
attempt("w11", lambda: st.date_input("W11", "tomorrow"))
attempt("w12", lambda: st.date_input("W12", dt.date(2024, 1, 1), min_value=dt.date(2025, 1, 1), max_value=dt.date(2024, 1, 1)))
attempt("w13", lambda: st.date_input("W13", [dt.date(2024, 1, 1)] * 3))
"""
# Streamlit 1.69's cards, button sizes, page timer and smaller changes; the
# errors are the same in both.
CARDS_SCRIPT = """\
import datetime

import numpy as np
import pandas as pd
import {module} as st

st.set_page_config(page_title="Live", run_every="90s")
st.set_page_config(page_icon="🦜")


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


with st.card(
    "Revenue",
    icon=":material/payments:",
    caption="Last 12 months",
    help="  Monthly recurring",
    key="revenue",
) as card:
    st.metric("MRR", "12k", "+0.0 pts")
    card.header_extras.button("Refresh", key="refresh")
    st.card("Inner", elevated=True, width=300, height="content").write("inside")
outside = st.card(" ", border=True, elevated=True, caption=" ", help=" ", icon="🎈")
outside.header_extras.popover("More")
outside.text("body")
st.sidebar.card("Side", border=False).caption("aside")
for size in (None, "small", "medium", "large"):
    st.button("Go", key=f"b{{size}}", size=size)
    st.link_button("Link", "https://example.com", shortcut=f"ctrl+{{len(size or 'x')}}", size=size)
    st.download_button("Get", "data", key=f"d{{size}}", size=size)
    st.menu_button("Menu", ["a", "b"], key=f"m{{size}}", size=size)
    st.popover("Pop", key=f"p{{size}}", size=size)
    st.pills("Pills", ["a", "b"], key=f"pi{{size}}", size=size)
    st.segmented_control("Seg", ["a", "b"], key=f"s{{size}}", size=size)
st.button("Unkeyed", size="small")
st.menu_button("Unkeyed", ["a"], size="large")
st.pills("Unkeyed", ["a"], size="large")
st.popover("Stateful", on_change="rerun", size="small")
with st.form("form"):
    st.form_submit_button("Send", size="medium")
for delta in ("0%", "-0.00", "$0", "0h 30m", "+0.0% vs. 2025", " 0", "none", 0, -0.0):
    st.metric("Delta", 1, delta)
for run_every in (True, 0, 0.5, "10ms", float("inf"), np.timedelta64(5, "s"), [1]):
    attempt("t", lambda: st.set_page_config(run_every=run_every))
attempt("c1", lambda: st.card(None))
attempt("c2", lambda: st.card("x", icon="spinner"))
attempt("c3", lambda: st.card("x", icon="nope"))
attempt("c4", lambda: st.card("x", border="yes"))
attempt("c5", lambda: st.card("x", elevated=None))
attempt("c6", lambda: st.card("x", width="wide"))
attempt("c7", lambda: st.card("x", height=0))
attempt("b1", lambda: st.button("x", size="tiny"))
attempt("b2", lambda: st.link_button("x", "https://example.com", size=3))
attempt("b3", lambda: st.download_button("x", "d", size="LARGE"))
attempt("b4", lambda: st.menu_button("x", ["a"], size=""))
attempt("b5", lambda: st.popover("x", size="tiny"))
attempt("b6", lambda: st.pills("x", ["a"], size="tiny"))
attempt("b7", lambda: st.segmented_control("x", ["a"], size=["small"]))
attempt("s1", lambda: st.select_slider("x", ["a", "b"], value="z"))
attempt("s2", lambda: st.select_slider("x", ["a", "b"], value=("a", "z")))
attempt("p1", lambda: st.pyplot(pd.DataFrame({{"a": [1]}})))
attempt("p2", lambda: st.pyplot("figure"))
st.select_slider("First", ["a", "b"])
st.select_slider("None", [None, "b"])
"""
DATE_FILTERS_SCRIPT = """\
import datetime as dt

import numpy as np
import pandas as pd
import {module} as st

august = dict(min_value=dt.date(2026, 8, 1), max_value=dt.date(2026, 8, 31))
weekend = ["saturday", "Sunday"]
work = st.date_input("Work", dt.date(2026, 8, 25), disabled_dates=weekend, **august)
listed = st.date_input(
    "Listed",
    "2026-08-25",
    enabled_dates=["2026-08-25", dt.datetime(2026, 8, 26, 9), "monday", dt.date(2020, 1, 1)],
    **august,
)
span = st.date_input(
    "Span",
    (dt.date(2026, 8, 24), dt.date(2026, 8, 28)),
    disabled_dates=weekend,
    quick_select_options={{"Week": ("2026-08-10", dt.date(2026, 8, 14)), "Out": ["2020-01-01", "2020-01-02"]}},
    **august,
)
days = pd.Series(pd.to_datetime(["2026-08-24", "2026-08-25"]))
series = st.date_input("Series", dt.date(2026, 8, 25), enabled_dates=days, **august)
unique = st.date_input("Unique", dt.date(2026, 8, 25), enabled_dates=days.unique(), **august)
array = st.date_input(
    "Array", dt.date(2026, 8, 25), enabled_dates=np.array(["2026-08-25"], dtype="datetime64[D]"), **august
)
none = st.date_input("None", None, enabled_dates=[], quick_select_options=False, **august)
one = st.date_input("One", dt.date(2026, 8, 25), quick_select_options={{"First": "2026-08-01"}}, key="one", **august)
snapped = st.date_input("Snapped", enabled_dates=["2026-08-03"], key="snapped", **august)
bound = st.date_input("Bound", dt.date(2026, 8, 25), disabled_dates="friday", key="bound", bind="query-params", **august)
if "kept" not in st.session_state:
    st.session_state.kept = (dt.date(2026, 8, 3), dt.date(2026, 8, 8))
kept = st.date_input("Kept", key="kept", disabled_dates=weekend, quick_select_options={{"One": "2026-08-03"}}, **august)
if "outside" not in st.session_state:
    st.session_state.outside = dt.date(2020, 1, 1)
outside = st.date_input("Outside", key="outside", min_value=dt.date(2026, 8, 1), max_value=dt.date(2026, 8, 1))
st.write("dates", repr([work, listed, span, series, unique, array, none, one, snapped, bound, kept, outside]))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


day = dt.date(2026, 8, 25)
attempt("d1", lambda: st.date_input("D1", day, enabled_dates=[], disabled_dates=[]))
attempt("d2", lambda: st.date_input("D2", day, disabled_dates=["tuesday"]))
attempt("d3", lambda: st.date_input("D3", (day, day), disabled_dates=day))
attempt("d4", lambda: st.date_input("D4", day, enabled_dates=["someday"]))
attempt("d5", lambda: st.date_input("D5", day, enabled_dates=[pd.NaT]))
attempt("d6", lambda: st.date_input("D6", day, enabled_dates=(d for d in [day])))
attempt("d7", lambda: st.date_input("D7", day, enabled_dates=pd.DataFrame({{"d": [day]}})))
attempt("d8", lambda: st.date_input("D8", day, enabled_dates=7))
attempt("q1", lambda: st.date_input("Q1", day, quick_select_options=True))
attempt("q2", lambda: st.date_input("Q2", day, quick_select_options={{" ": day}}))
attempt("q3", lambda: st.date_input("Q3", day, quick_select_options={{"a": (day, day)}}))
attempt("q4", lambda: st.date_input("Q4", (day,), quick_select_options={{"a": day}}))
attempt("q5", lambda: st.date_input("Q5", day, quick_select_options={{"a": "soon"}}))
"""
BUTTON_GROUPS_SCRIPT = """\
import {module} as st

size = st.pills("Size", ["S", "M", "L"], default="M")
tags = st.pills(
    "Tags",
    ["🔥 Hot", ":material/star: Starred", "Plain", "🍎Apple"],
    selection_mode="multi",
    default=["Plain"],
    key="tags",
)
mode = st.segmented_control("Mode", ["Day", "Night"], required=True, default="Day", help="The theme")
view = st.segmented_control(
    "View", [1, 2, 3], format_func=lambda n: f"View {{n}}", selection_mode="multi",
    width="stretch", wrap=False,
)
with st.form("choose"):
    pick = st.pills("Pick", ["a", "b"])
    st.form_submit_button()
st.write("values", str(size), str(tags), str(mode), str(view), str(pick))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("g1", lambda: st.pills("G1", ["a"], selection_mode="triple"))
attempt("g2", lambda: st.pills("G2", ["a", "b"], default=["a", "b"]))
attempt("g3", lambda: st.segmented_control("G3", ["a"], required=True, selection_mode="multi"))
attempt("g4", lambda: st.pills("G4", ["a"], default="z"))
attempt("g5", lambda: st.pills("G5", ["a"], width=0))
attempt("g6", lambda: st.pills("G6", ["a"], label_visibility="gone"))
"""
ENUMS_SCRIPT = """\
from enum import Enum

import {module} as st


class Color(Enum):
    RED = 1
    GREEN = 2


choice = st.selectbox("Choice", Color, index=1)
many = st.multiselect("Many", list(Color), default=[Color.RED])
radio = st.radio("Radio", Color)
slide = st.select_slider("Slide", options=list(Color), value=(Color.RED, Color.GREEN))
pill = st.pills("Pill", Color, default=Color.GREEN)
st.write(
    "same class", type(choice) is Color, all(type(c) is Color for c in many),
    type(radio) is Color, all(type(c) is Color for c in slide), type(pill) is Color,
)
st.write("values", str(choice), str(many), str(radio), str(slide), str(pill))
"""
DISPLAY_SCRIPT = """\
import collections
from decimal import Decimal

import {module} as st

st.error("Something failed")
st.warning("🔥 Careful", title="Heads up")
st.info("Some info", icon=":material/info:", width=300)
st.success(":material/check: Done")
st.metric("Revenue", 1234.5, delta=-12)
st.metric("Users", "1,024", delta="+5%", delta_color="inverse", help="Active", border=True, icon="👤")
st.metric(
    "Flat", None, delta=0, chart_data=[1, 3, 2], chart_type="bar", delta_arrow="up",
    format="compact", delta_description="since yesterday", width="content", height=120,
)
st.metric("Precise", Decimal("3.14"), delta="  -1\\n", label_visibility="collapsed")
st.json({{"a": 1, "b": [1, 2, {{"c": None}}], "s": {{1, 2}}}})
st.json('{{"raw": true}}', expanded=False)
st.json([1, "two", 3.0], expanded=2, width=400)
Point = collections.namedtuple("Point", "x y")
st.json(Point(1, 2))
st.json({{(1, 2): "tuple key", "k": object}})
st.write({{"written": True}}, [1, 2])
st.write(Point(3, 4))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("d1", lambda: st.metric("D1", [1]))
attempt("d2", lambda: st.metric("D2", 1, delta_color="purple"))
attempt("d3", lambda: st.metric("D3", 1, delta_arrow="left"))
attempt("d4", lambda: st.metric("D4", 1, chart_data=["x"]))
attempt("d5", lambda: st.json({{}}, expanded="yes"))
attempt("d6", lambda: st.error("E", width="content"))
attempt("d7", lambda: st.info("I", icon="nope"))
"""
DATA_SCRIPT = """\
import numpy as np
import pandas as pd
import pyarrow as pa

import {module} as st

df = pd.DataFrame(
    {{
        "name": ["a", "b", "c"],
        "value": [1.5, 2.0, None],
        "when": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-03-01"]),
    }}
)
st.dataframe(df)
st.dataframe(
    df, width=500, height=200, hide_index=True, column_order=["value", "name"],
    column_config={{"name": "Name", "when": None, 0: {{"width": "small"}}}},
    row_height=40, placeholder="—",
)
st.dataframe(pd.Series([1, 2, 3], name="numbers"), height="content", width="content")
st.dataframe(np.arange(6).reshape(2, 3))
st.dataframe({{"x": [1, 2], "y": [3, 4]}})
st.dataframe([{{"a": 1, "b": "x"}}, {{"a": 2, "b": "y"}}])
st.dataframe(pa.table({{"k": [1, 2, 3]}}))
st.dataframe(df.style.set_uuid("fixed").highlight_max(subset=["value"]).format({{"value": "{{:.1f}}"}}))
st.dataframe(pd.DataFrame({{"mixed": [1, "two", 3.0]}}))
st.dataframe(None)
st.table(df)
st.table({{"a": 1, "b": 2}}, border="horizontal")
st.table([1, 2, 3], border=False, hide_index=False, hide_header=False, width="content", height=150)
st.table(df.style.set_uuid("table").set_caption("Caption"))
st.write(df)
st.write(pd.DataFrame({{"w": [1]}}), "text")
left, right = st.columns(2)


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("t1", lambda: st.dataframe(df, on_select="never"))
attempt("t2", lambda: st.dataframe(df, selection_default={{"selection": {{"rows": []}}}}))
attempt("t3", lambda: st.dataframe(df, height="huge"))
attempt("t4", lambda: st.table(df, border="dotted"))
attempt("t5", lambda: st.dataframe(df, column_config={{"name": 3}}))
attempt("t6", lambda: left.write("a", 1))
attempt("t7", lambda: st.dataframe(df, width=0))
"""
CACHE_SCRIPT = """\
import threading
import time

import {module} as st


@st.cache_data
def load(n):
    st.write("loading", n)
    with st.expander("details"):
        st.text("inside")
    return list(range(n))


@st.cache_resource(show_spinner="Connecting...")
def connect():
    st.caption("connected")
    return {{"db": 1}}


@st.cache_data(show_spinner=False)
def quiet(x, _ignored):
    return x * 2


# Slow enough for its spinner to show on the first run.
@st.cache_data(show_time=True)
def slow():
    time.sleep(1)
    return "slow"


a = load(3)
b = load(3)
c = load(2)
st.write("results", str(a), str(b), str(c), a is b, a == b)
r1 = connect()
r2 = connect()
st.write("same resource", r1 is r2)
st.write("quiet", quiet(2, object()), quiet(2, object()))
st.write(slow())


# In a skeleton's slot, the default spinner is hidden and custom text labels
# the skeleton (Streamlit 1.68).
@st.cache_data
def slow_in_slot(x):
    time.sleep(1)
    return x


@st.cache_data(show_spinner="Loading the slot...")
def labelled_in_slot(x):
    time.sleep(1)
    return x


with st.skeleton():
    st.write(slow_in_slot(1), labelled_in_slot(2))
load.clear()
st.write("after clear", str(load(3)))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


@st.cache_data
def unhashable(x):
    return 1


@st.cache_data
def unpicklable():
    return threading.Lock()


attempt("k1", lambda: st.cache_data(persist="cloud"))
attempt("k2", lambda: st.cache_data(scope="world"))
attempt("k3", lambda: st.cache_resource(refresh_mode="later"))
attempt("k4", lambda: st.cache_data(ttl="soon"))
attempt("k5", lambda: st.cache_data(refresh_mode="background"))
attempt("k6", lambda: unhashable(threading.Lock()))
attempt("k7", lambda: unpicklable())
"""
CHARTS_SCRIPT = """\
import json

import altair as alt
import numpy as np
import pandas as pd

import {module} as st

df = pd.DataFrame(
    {{
        "a": [1, 2, 3],
        "b": [4.0, 5.5, 6.1],
        "c": ["x", "y", "x"],
        "d": pd.date_range("2024-01-01", periods=3),
        "e.f": [7, 8, 9],
    }}
)
st.line_chart(df, x="a", y="b")
st.line_chart(df[["a", "b"]])
st.line_chart(df, x="d", y=["a", "e.f"], x_label="Day", y_label="Count")
st.area_chart(df, x="d", y=["a", "b"], stack="normalize")
st.area_chart(df[["a", "b"]], color=["#ff0000", (0, 0, 255)])
st.bar_chart(df, x="c", y="b", color="c", horizontal=True, sort="-b")
st.bar_chart(df, x="c", y=["a", "b"], stack=False, height=250)
st.bar_chart(df, x="d", y="a", stack="layered", color="blue")
st.scatter_chart(df, x="a", y="b", size="a", color="c", width=300, height=200)
st.scatter_chart(df, x="a", y="b", size=50, color=(0.5, 0.2, 0.1))
st.line_chart(np.arange(6).reshape(3, 2))
st.bar_chart(pd.DataFrame())
st.line_chart(df, x="a", y="b", use_container_width=False)

chart = alt.Chart(df).mark_point().encode(x="a", y="b", color="c")
st.altair_chart(chart)
st.write(chart)
st.altair_chart(chart | chart.mark_line())
st.altair_chart((chart & chart).properties(title="Two"), width=400)
st.altair_chart(chart.facet(column="c"))
st.altair_chart(chart, theme=None, height=300)
st.vega_lite_chart(
    df,
    {{
        "mark": "bar",
        "encoding": {{
            "x": {{"field": "c"}},
            "y": {{"field": "a", "type": "quantitative"}},
            "color": {{"field": "c", "title": None}},
        }},
    }},
    use_container_width=True,
)
st.vega_lite_chart(
    {{
        "data": {{"values": [{{"a": 1}}, {{"a": 2}}]}},
        "mark": "point",
        "encoding": {{"x": {{"field": "a"}}}},
    }}
)
# Since Streamlit 1.64, geometry stays in the spec instead of going to an
# Arrow dataset.
geo = {{
    "type": "FeatureCollection",
    "features": [
        {{
            "type": "Feature",
            "properties": {{"name": "a"}},
            "geometry": {{
                "type": "Polygon",
                "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]],
            }},
        }}
    ],
}}
st.vega_lite_chart(
    {{
        "data": {{"values": geo, "format": {{"type": "json", "property": "features"}}}},
        "mark": "geoshape",
    }}
)
st.vega_lite_chart(
    {{"datasets": {{"world": geo}}, "data": {{"name": "world"}}, "mark": "geoshape"}}
)
# st.echarts_chart, new in Streamlit 1.64.
bars = {{
    "xAxis": {{"type": "category", "data": ["A", "B"]}},
    "yAxis": {{"type": "value"}},
    "series": [{{"type": "bar", "data": [1, 2]}}],
}}
st.echarts_chart(bars)
st.echarts_chart(json.dumps(bars), theme=None, renderer="svg", width=400, height=200)
st.echarts_chart(bars, key="chart", width="content")
st.echarts_chart(
    {{
        "dataset": {{"source": df}},
        "xAxis": {{"type": "category"}},
        "yAxis": {{}},
        "series": [{{"type": "bar"}}],
    }}
)

picked = st.altair_chart(
    chart.add_params(alt.selection_point(name="pick"), alt.selection_interval()),
    on_select="rerun",
    key="picker",
)
st.text(json.dumps(picked))
brushed = st.vega_lite_chart(
    df,
    {{
        "mark": "point",
        "params": [{{"name": "brush", "select": "interval"}}],
        "encoding": {{"x": {{"field": "a", "type": "quantitative"}}}},
    }},
    on_select=lambda: None,
    selection_mode="brush",
)
st.text(json.dumps(brushed))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("c1", lambda: st.bar_chart(df, stack="weird"))
attempt("c2", lambda: st.line_chart(df, x="missing"))
attempt("c3", lambda: st.line_chart(df, x=3))
attempt("c4", lambda: st.line_chart(df, y="b", color="notacolor"))
attempt("c5", lambda: st.line_chart(df, y=["a", "b"], color=["#fff"]))
attempt("c6", lambda: st.scatter_chart(df, x="a", y="b", size="big"))
attempt("c7", lambda: st.vega_lite_chart(df, {{}}))
attempt("c8", lambda: st.altair_chart(chart, theme="dark"))
attempt("c9", lambda: st.altair_chart(chart, on_select="bad"))
attempt("c10", lambda: st.altair_chart(chart, on_select="rerun"))
attempt(
    "c11",
    lambda: st.altair_chart(
        chart.add_params(alt.selection_point(name="p")),
        on_select="rerun",
        selection_mode="nope",
    ),
)
attempt("c12", lambda: st.line_chart(df, width="huge"))
attempt("c13", lambda: st.bar_chart(df, x="c", y="a", sort="zz"))
attempt("c14", lambda: st.line_chart(df, y="b", color=(1, 2)))
attempt("c15", lambda: st.area_chart(df, x="a", y="b", height=-1))
"""
PLOTLY_SCRIPT = """\
import json

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

import {module} as st

df = pd.DataFrame({{"x": [1, 2, 3], "y": [4, 1, 2], "c": ["a", "b", "a"]}})
st.plotly_chart(px.scatter(df, x="x", y="y", color="c"))
st.plotly_chart(
    go.Figure(go.Bar(x=["a", "b"], y=[1, 3])),
    theme=None,
    config={{"displayModeBar": False}},
)
st.plotly_chart(
    go.Figure(data=[go.Scatter(y=[1, 2])], layout={{"width": 500, "height": 300}}),
    width="content",
    height="content",
)
st.plotly_chart({{"data": [go.Heatmap(z=[[1, 2], [3, 4]])]}}, key="heat")
st.plotly_chart([go.Scatter(y=[3, 1])], use_container_width=False, height=250)
st.write(go.Figure(go.Pie(values=[1, 2])))
st.write({{"data": [go.Waterfall(y=[1, -2, 3])]}})
st.plotly_chart(go.Figure(go.Table(cells={{"values": [[1, 2]]}})), width=400)
with st.form("f"):
    st.plotly_chart(go.Figure(go.Scatter(y=[7])), on_select="rerun")
    st.form_submit_button()
picked = st.plotly_chart(px.scatter(df, x="x", y="y"), on_select="rerun", key="sel")
st.text(json.dumps(picked))
boxed = st.plotly_chart(
    go.Figure(go.Scatter(y=[5, 6])), on_select=lambda: None, selection_mode="box"
)
st.text(json.dumps(boxed))
twice = go.Figure(go.Bar(y=[9]))
st.plotly_chart(twice)


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("p1", lambda: st.plotly_chart(twice, theme="dark"))
attempt("p2", lambda: st.plotly_chart(twice, on_select="bad"))
attempt("p3", lambda: st.plotly_chart(twice, width="wide"))
attempt("p4", lambda: st.plotly_chart(twice, height=0))
attempt("p5", lambda: st.plotly_chart(twice))
attempt(
    "p6",
    lambda: st.plotly_chart(twice, on_select="rerun", selection_mode="circle", key="p6"),
)
attempt("p7", lambda: st.plotly_chart(3))
attempt("p8", lambda: st.plotly_chart(twice, key="sel"))
"""
MEDIA_SCRIPT = """\
import io
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image

import {module} as st

pixels = np.zeros((4, 6, 3), dtype=np.uint8)
pixels[:, :3] = [255, 0, 0]
st.image(pixels, caption="red")
st.image([pixels, pixels.astype(float) / 255], caption=["a", "b"], width=100)
st.image(pixels, channels="BGR", output_format="PNG")
st.image(np.random.default_rng(0).random((3, 3)) * 2, clamp=True, use_container_width=True)
st.image(Image.new("RGBA", (5, 5), (0, 128, 255, 128)))
wide = io.BytesIO()
Image.new("RGB", (2000, 10), "white").save(wide, format="JPEG")
st.image(wide)
st.image(wide.getvalue(), width="stretch", link="https://example.com")
st.image("https://example.com/x.png")
st.image("<svg width='1' height='1'><rect width='1' height='1'/></svg>")
picture = Path(__file__).with_name("picture.png")
Image.new("L", (3, 2), 128).save(picture)
st.image(str(picture))
st.image(picture, output_format="JPEG")

fig, ax = plt.subplots(figsize=(2, 1))
ax.plot([1, 2, 3])
st.pyplot(fig)
st.pyplot(fig, width="content")
st.pyplot(fig, dpi=50, clear_figure=True)
st.write(plt.figure(figsize=(1, 1)))

wave = np.sin(np.linspace(0, 100, 800))
st.audio(wave, sample_rate=8000)
st.audio(
    np.stack([wave, wave]),
    sample_rate=8000,
    start_time="1s",
    end_time=2,
    loop=True,
    autoplay=True,
)
st.audio(b"RIFFfake", format="audio/mpeg", width=300)
st.audio("https://example.com/a.mp3")
st.audio(None)
st.video(
    b"fakevideo",
    subtitles={{
        "English": "1\\n00:00:00,000 --> 00:00:01,000\\nHello",
        "French": "WEBVTT\\n\\n00:00.000 --> 00:01.000\\nBonjour",
    }},
    muted=True,
    autoplay=True,
)
st.video("https://www.youtube.com/watch?v=dQw4w9WgXcQ", start_time=5)
st.video(io.BytesIO(b"abc"), format="video/webm", end_time="3s", loop=True, width=320)


@st.cache_data(show_spinner=False)
def cached_picture():
    st.image(pixels, caption="cached")
    return 1


cached_picture()
cached_picture()


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("m1", lambda: st.image(pixels, caption=["a", "b"]))
attempt("m2", lambda: st.image(np.zeros((2, 2, 2))))
attempt("m3", lambda: st.image(np.full((2, 2), 300)))
attempt("m4", lambda: st.image(np.zeros((2, 2)), channels="BGR"))
attempt("m5", lambda: st.image([pixels, pixels], link="https://example.com"))
attempt("m6", lambda: st.image(pixels, width="huge"))
attempt("m7", lambda: st.image("missing.png"))
attempt("m8", lambda: st.pyplot(None))
attempt("m9", lambda: st.audio(np.zeros(3)))
attempt("m10", lambda: st.audio(b"x", start_time="soon"))
attempt("m11", lambda: st.video(b"x", start_time=5, end_time=2))
attempt("m12", lambda: st.video("https://youtu.be/dQw4w9WgXcQ", subtitles="WEBVTT"))
attempt("m13", lambda: st.video(b"x", subtitles=3))
attempt("m14", lambda: st.video(b"x", subtitles="not subtitles"))
attempt("m15", lambda: st.audio(3))
attempt("m16", lambda: st.audio(b"x", width="content"))
attempt("m17", lambda: st.audio(np.zeros((2, 2, 2)), sample_rate=10))
attempt("m18", lambda: st.video(b"x", end_time="later"))
"""

# Invalid calls, whose errors must be those of Streamlit.
ERRORS_SCRIPT = """\
import datetime as dt

import {module} as st


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))
    else:
        st.text("%s: ok" % label)


attempt("b1", lambda: st.button("B1", type="huge"))
attempt("b2", lambda: st.button("B2", icon_position="top"))
attempt("b3", lambda: st.button("B3", shortcut="Ctrl+C"))
attempt("b4", lambda: st.button("B4", shortcut="Ctrl+Shift"))
attempt("b5", lambda: st.button("B5", shortcut="A+B"))
attempt("b6", lambda: st.button("B6", shortcut=""))
attempt("b7", lambda: st.button("B7", shortcut=3))
attempt("b8", lambda: st.button("B8", shortcut="%"))
attempt("b9", lambda: st.button("B9", width=0))
attempt("b10", lambda: st.button("B10", on_click=3))
attempt("b11", lambda: st.button("B11", shortcut="cmd + shift + k"))
attempt("c1", lambda: st.checkbox("C1", label_visibility="none"))
attempt("c2", lambda: st.checkbox("C2", width="wide"))
attempt("c3", lambda: st.toggle("C3", on_change="rerun"))
attempt("s1", lambda: st.slider("S1", value="x"))
attempt("s2", lambda: st.slider("S2", value=[1, 2, 3]))
attempt("s3", lambda: st.slider("S3", value=[1, 2.5]))
attempt("s4", lambda: st.slider("S4", 0, 10, 5, step=0))
attempt("s5", lambda: st.slider("S5", 0, 10.0, 5))
attempt("s6", lambda: st.slider("S6", 0.0, 1.0, 1))
attempt("s7", lambda: st.slider("S7", 5, 5))
attempt("s8", lambda: st.slider("S8", dt.date(2024, 1, 1), dt.date(2024, 1, 1)))
attempt("s9", lambda: st.slider("S9", value=dt.time(1), step=dt.timedelta(0)))
attempt("s10", lambda: st.slider("S10", value=dt.date(1, 1, 1)))
attempt("s11", lambda: st.slider("S11", 0, 2**60))
attempt("s12", lambda: st.slider("S12", on_change="later"))
attempt("s13", lambda: st.slider("S13", value=dt.date(2024, 1, 1), step=1))
attempt("s14", lambda: st.slider("S14", 10, 0))
attempt("s15", lambda: st.slider("S15", value=dt.datetime(2024, 1, 1), min_value=dt.date(2023, 1, 1)))
attempt("s16", lambda: st.slider("S16", 0.0, 1e309))
attempt("s17", lambda: st.slider("S17", value=[dt.time(1), 3]))
attempt("s18", lambda: st.text(repr(st.slider("S18", min_value=0.0, max_value=60.0, value=25))))
attempt("s19", lambda: st.text(repr(st.slider("S19", min_value=0.0, max_value=10.0, step=1))))
attempt("s20", lambda: st.text(repr(st.slider("S20", step=1.0))))
attempt("s21", lambda: st.text(repr(st.slider("S21", min_value=0, max_value=1.5))))
attempt("s22", lambda: st.text(repr(st.slider("S22", value=[1, 2.5]))))
attempt("s23", lambda: st.slider("S23", value=dt.date(2020, 1, 1), step=1.5))
attempt("s24", lambda: st.slider("S24", value=dt.date(2020, 1, 1), min_value=0, max_value=10, step=1))
attempt("s25", lambda: st.slider("S25", value=[1, dt.date(2020, 1, 1)]))
attempt("s26", lambda: st.text(repr(st.slider("S26", 0, 10, 5, step=0.5))))
attempt("t1", lambda: st.text_input("T1", type="phone2"))
attempt("t2", lambda: st.text_input("T2", validate=3))
attempt("t3", lambda: st.text_input("T3", validate=("a",)))
attempt("t4", lambda: st.text_input("T4", width="content"))
attempt("t5", lambda: st.text_input("T5", on_change="never"))
attempt("ta1", lambda: st.text_area("TA1", height=0))
attempt("ta2", lambda: st.text_area("TA2", width="content"))
attempt("n1", lambda: st.number_input("N1", value=1, min_value=0.5))
attempt("n2", lambda: st.number_input("N2", format="abc"))
attempt("n3", lambda: st.number_input("N3", value=5, max_value=3))
attempt("n4", lambda: st.number_input("N4", value=-5, min_value=0))
attempt("n5", lambda: st.number_input("N5", step=0))
attempt("n6", lambda: st.number_input("N6", value=2**60))
attempt("n7", lambda: st.number_input("N7", value="max"))
attempt("n8", lambda: st.number_input("N8", min_value=5, max_value=1))
attempt("sb1", lambda: st.selectbox("SB1", ["a"], index=3))
attempt("sb2", lambda: st.selectbox("SB2", ["a"], index="0"))
attempt("sb3", lambda: st.selectbox("SB3", ["a"], filter_mode="exact"))
attempt("sb4", lambda: st.selectbox("SB4", ["a"], filter_mode=None, accept_new_options=True))
attempt("r1", lambda: st.radio("R1", ["a"], index=2))
attempt("r2", lambda: st.radio("R2", ["a"], captions=[3]))
attempt("r3", lambda: st.radio("R3", ["a"], index=1.5))
attempt("m1", lambda: st.multiselect("M1", ["a"], default=["z"]))
attempt("m2", lambda: st.multiselect("M2", ["a"], max_selections=0))
attempt("m3", lambda: st.multiselect("M3", ["a", "b"], default=["a", "b"], max_selections=1))
attempt("m4", lambda: st.multiselect("M4", ["a"], select_all="x"))
attempt("m5", lambda: st.multiselect("M5", ["a"], select_all=-1))
attempt("e1", lambda: st.title("E1", anchor=True))
attempt("e2", lambda: st.header("E2", divider="pink"))
attempt("e3", lambda: st.markdown("E3", width=-1))
attempt("e4", lambda: st.text("E4", text_alignment="middle"))
attempt("e5", lambda: st.markdown("E5", wrap=False, unsafe_allow_html=True))
attempt("e6", lambda: st.header("E6", anchor=3))
attempt("e7", lambda: st.code("E7", height=0))
attempt("e8", lambda: st.text("E8", wrap="yes"))
attempt("e9", lambda: st.exception(ValueError("E9"), width="content"))
attempt("k1", lambda: st.checkbox("K1", key=""))
attempt("k2", lambda: st.checkbox("K2", key="$$ID-x"))
attempt("f1", lambda: st.form("F1", width=0))
attempt("f2", lambda: st.form("F2", height="tall"))
attempt("i1", lambda: st.button("I1", icon=":material/not_an_icon:"))
attempt("i2", lambda: st.button("I2", icon="x"))
attempt("i3", lambda: st.button("I3", icon=""))
attempt("i4", lambda: st.header("I4", icon=":material/thumb_up:  "))
attempt("i5", lambda: st.expander("I5", icon="🔥"))
attempt("i6", lambda: st.popover("I6", icon=":materials/home:"))
attempt("i7", lambda: st.number_input("I7", icon=""))
attempt("i8", lambda: st.text_input("I8", icon="", type="email"))
attempt("i9", lambda: st.button("I9", icon="spinner"))
attempt("i10", lambda: st.button("I10", icon=":material/a/b:"))
attempt("i11", lambda: st.button("I11", icon=":rocket:"))
attempt("i12", lambda: st.button("I12", icon="https://example.com/i.png"))
attempt("i13", lambda: st.button("I13", icon="data:image/png;base64,AAAA"))
attempt("i14", lambda: st.button("I14", icon="   "))
attempt("i15", lambda: st.button("I15", icon=3))
attempt("i16", lambda: st.button("I16", icon=":MATERIAL/thumb_up:"))
# The on_change modes of Streamlit 1.64.
attempt("oc1", lambda: st.selectbox("OC1", ["a"], on_change="ignore"))
attempt("oc2", lambda: st.number_input("OC2", on_change="ignore"))
attempt("oc3", lambda: st.select_slider("OC3", ["a", "b"], on_change="ignore"))
attempt("oc4", lambda: st.multiselect("OC4", ["a"], on_change="ignore"))
attempt("oc5", lambda: st.radio("OC5", ["a"], on_change="rerun"))
attempt("oc6", lambda: st.date_input("OC6", on_change="ignore"))
attempt("oc7", lambda: st.color_picker("OC7", on_change=3))
attempt("oc8", lambda: st.file_uploader("OC8", on_change="ignore"))
attempt("oc9", lambda: st.chat_input(on_submit="rerun"))
attempt("oc10", lambda: st.download_button("OC10", "d", on_click="ignore"))
attempt("oc11", lambda: st.button("OC11", on_click="ignore"))
attempt("oc12", lambda: st.page_link("app.py", label="OC12", on_click="rerun"))
attempt("oc13", lambda: st.menu_button("OC13", ["a"], on_click="ignore"))
# The on_change modes of Streamlit 1.66.
attempt("oc14", lambda: st.color_picker("OC14", on_change="ignore"))
attempt("oc15", lambda: st.camera_input("OC15", on_change="ignore"))
attempt(
    "oc16",
    lambda: st.datetime_input(
        "OC16", dt.datetime(2026, 1, 1, 12, 0), on_change="ignore"
    ),
)
attempt("oc17", lambda: st.feedback("stars", on_change="ignore"))
attempt("oc18", lambda: st.pills("OC18", ["a", "b"], on_change="ignore"))
attempt("oc19", lambda: st.segmented_control("OC19", ["a"], on_change="ignore"))
attempt("oc20", lambda: st.audio_input("OC20", on_change="ignore"))
attempt("oc21", lambda: st.data_editor([1, 2], on_change="ignore"))
attempt("oc22", lambda: st.pagination(3, on_change="ignore"))
attempt("oc23", lambda: st.feedback(on_change="bogus"))
attempt("oc24", lambda: st.pagination(4, on_change="rerun"))
# st.text_input(live=...), new in Streamlit 1.64.
attempt("lv1", lambda: st.text_input("LV1", live=True))
attempt("lv2", lambda: st.text_input("LV2", live="300ms"))
attempt("lv3", lambda: st.text_input("LV3", live="0ms"))
attempt("lv4", lambda: st.text_input("LV4", live=300))
attempt("lv5", lambda: st.text_input("LV5", live=dt.timedelta(seconds=1)))
attempt("lv6", lambda: st.text_input("LV6", live="2m"))
attempt("lv7", lambda: st.text_input("LV7", live="-1s"))
attempt("lv8", lambda: st.text_input("LV8", live=None))
attempt("lv9", lambda: st.text_input("LV9", live="nonsense"))
# st.echarts_chart, new in Streamlit 1.64.
attempt("ec1", lambda: st.echarts_chart({{"series": []}}, theme="dark"))
attempt("ec2", lambda: st.echarts_chart({{"series": []}}, renderer="webgl"))
attempt("ec3", lambda: st.echarts_chart(3))
attempt("ec4", lambda: st.echarts_chart("[1, 2]"))
attempt("ec5", lambda: st.echarts_chart("{{not json"))
attempt("ec6", lambda: st.echarts_chart('{{"tooltip": {{"formatter": function (p) {{}}}}}}'))
attempt("ec7", lambda: st.echarts_chart({{"series": [{{"type": "custom"}}]}}))
attempt("ec8", lambda: st.echarts_chart({{"series": [{{"type": "scatter3D"}}]}}))
attempt("ec9", lambda: st.echarts_chart({{"series": [{{"type": "wordCloud"}}]}}))
attempt("ec10", lambda: st.echarts_chart({{"geo": {{}}, "series": []}}))
attempt("ec11", lambda: st.echarts_chart({{"globe": {{}}, "series": []}}))
attempt("ec12", lambda: st.echarts_chart({{"series": [{{"type": "map"}}]}}))
attempt("ec13", lambda: st.echarts_chart({{"series": [{{"data": [float("nan")]}}]}}))
attempt("ec14", lambda: st.echarts_chart({{"options": 3}}))
attempt("ec15", lambda: st.echarts_chart({{"series": []}}, width=0))
attempt("ec16", lambda: st.echarts_chart({{"tooltip": {{"f": "--x_x--x--x_x--"}}}}))
"""


# What the browser sends for each kind of widget.
def trigger(state):
    state.trigger_value = True


def boolean(value):
    return lambda state: setattr(state, "bool_value", value)


def number(value):
    return lambda state: setattr(state, "double_value", value)


def numbers(*values):
    return lambda state: state.double_array_value.data.extend(values)


def string(value):
    return lambda state: setattr(state, "string_value", value)


def strings(*values):
    return lambda state: state.string_array_value.data.extend(values)


FORM_RULES_INTERACTIONS = [
    {"First": string("a"), "Keep": trigger},
    {"Second": string("b"), "Clear": trigger},
    {"Check": trigger},
    {},
]

FORM_INTERACTIONS = [
    {"Level": numbers(8), "Name": string("Grace"), "Agree": boolean(True), "Send": trigger},
    {"Note": string("hello"), "Go": trigger},
    {},
]  # fmt: skip


def micros(moment: datetime) -> int:
    """A date or time as sliders send it: microseconds since the epoch, as
    the wall clock shows it."""
    return (moment - datetime(1970, 1, 1)) // timedelta(microseconds=1)


OPTION_INTERACTIONS = [
    {
        "Day": numbers(micros(datetime(2024, 6, 15))),
        "Hour": numbers(micros(datetime(2000, 1, 1, 14, 15))),
        "Span": numbers(
            micros(datetime(2024, 3, 1, 10)), micros(datetime(2024, 3, 2, 6))
        ),
        "Email": string("ada@example.com"),
        "Go": trigger,
    },
]

LAYOUT_INTERACTIONS = [
    {"Level": numbers(8), "Right button": trigger, "Mid": boolean(True)}
]

OPENABLE_INTERACTIONS = [
    {"tracked": boolean(True), "live": string("B"), "pop": boolean(True)}
]

PICKER_INTERACTIONS = [
    {
        "Size": strings("XL"),
        "Span": strings("#1", "#8"),
        "Color": string("#123456"),
        "When": string("18:45"),
        "Exact": string("07:00:15"),
        "Day": strings("2024-07-14"),
        "Trip": strings("2024-06-03", "2024-06-05"),
    },
]

CARDS_INTERACTIONS = [{"Refresh": trigger}, {"Send": trigger}]

DATE_FILTERS_INTERACTIONS = [
    {
        "Work": strings("2026-08-27"),
        "Listed": strings("2026-08-31"),
        "Span": strings("2026-08-10", "2026-08-14"),
        "Bound": strings("2026-08-27"),
    },
    # Dates that cannot be chosen: each gives way to the default.
    {
        "Work": strings("2026-08-29"),
        "Listed": strings("2026-08-27"),
        "Span": strings("2026-08-10", "2026-08-15"),
        "Bound": strings("2026-08-28"),
    },
]

BUTTON_GROUP_INTERACTIONS = [
    {
        "Size": strings("L"),
        "Tags": strings("Plain", "🔥 Hot"),
        "Mode": strings("Night"),
        "View": strings("View 1", "View 3"),
    },
    # An option that does not exist: the widget falls back to its default,
    # and the browser gets the right label back.
    {"Size": strings("XL")},
]

# Values from the session state first, then from the browser.
ENUM_INTERACTIONS = [
    {},
    {"Choice": string("Color.RED"), "Many": strings("Color.GREEN")},
]

INTERACTIONS = [
    {"Click me": trigger, "Level": numbers(7), "Name": string("Grace"), "Agree": boolean(False)},
    {"Fruit": string("cherry"), "Tags": strings("a", "c"), "Count": number(4), "Span": numbers(10, 90)},
    {"Reset name": trigger, "Size": string("L"), "Ratio": numbers(0.5)},
]  # fmt: skip


async def receive_run(ws) -> list:
    """The page once the script has finished, read with Streamlit's classes."""
    return await _receive_run(ws, ForwardMsg)


async def capture(port: int, interactions: list[dict]) -> list[list]:
    """Runs the script once, then once per interaction; returns each run's elements."""
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(url, subprotocols=["streamlit"], origin=origin) as ws:
        widget_ids: dict[str, str] = {}
        runs = []
        for widgets in ({}, *interactions):
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            for label, set_value in widgets.items():
                state = rerun.rerun_script.widget_states.widgets.add()
                state.id = widget_ids[label]
                set_value(state)
            await ws.send(rerun.SerializeToString())
            run = await receive_run(ws)
            for _, delta in run:
                if delta.WhichOneof("type") == "new_element":
                    element = delta.new_element
                    widget = getattr(element, element.WhichOneof("type"))
                    if getattr(widget, "id", ""):
                        # Charts with selections have no label.
                        widget_ids[getattr(widget, "label", widget.id)] = widget.id
                        widget_ids["key:" + widget.id.split("-", 2)[-1]] = widget.id
                    for button_id in getattr(
                        widget, "button_click_widgets", {}
                    ).values():
                        widget_ids["key:" + button_id.split("-", 2)[-1]] = button_id
                elif delta.add_block.id:
                    # Containers that are widgets too, found by their key.
                    block_id = delta.add_block.id
                    widget_ids[block_id.split("-", 2)[2]] = block_id
            runs.append(run)
        return runs


def runs(
    module: str, command: list[str], script: str, interactions, tmp_path, env=None
):
    # The same path for both frameworks, so that IDs and stack traces match.
    app = tmp_path / "app.py"
    app.write_text(script.format(module=module), encoding="utf-8")
    port = free_port()
    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
        port,
        env=env,
    ):
        return asyncio.run(capture(port, interactions))


def describe(run: list) -> str:
    """One line per delta: its path, its type, and its label or text."""
    lines = []
    for path, delta in run:
        if delta.WhichOneof("type") != "new_element":
            block = delta.add_block
            lines.append(f"  {list(path)} block: {block.WhichOneof('type')}")
            continue
        element = delta.new_element
        kind = element.WhichOneof("type")
        field = getattr(element, kind)
        detail = (
            field.body
            if kind == "markdown"
            else getattr(field, "label", "") or getattr(field, "message", "")
        )
        lines.append(f"  {list(path)} {kind}: {detail}")
    return "\n".join(lines)


def assert_same_runs(actual: list[list], expected: list[list]) -> None:
    for number, (got_run, want_run) in enumerate(zip(actual, expected, strict=True)):
        assert len(got_run) == len(want_run), (
            f"run {number} has {len(got_run)} elements instead of {len(want_run)}:\n"
            f"--- blitnoi\n{describe(got_run)}\n--- streamlit\n{describe(want_run)}"
        )
        for (got_path, got), (want_path, want) in zip(got_run, want_run, strict=True):
            assert (got_path, got) == (want_path, want), (
                f"run {number}, delta {list(want_path)} differs:\n"
                f"--- blitnoi {list(got_path)}\n{got}--- streamlit\n{want}"
            )


def test_elements_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, ELEMENTS_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, ELEMENTS_SCRIPT, [], tmp_path)

    # One element per command in the script, so that empty captures cannot pass.
    assert len(expected[0]) == 16
    assert_same_runs(actual, expected)


def test_widgets_and_interactions_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, WIDGETS_SCRIPT, INTERACTIONS, tmp_path)
    actual = runs("blitnoi", BLITNOI, WIDGETS_SCRIPT, INTERACTIONS, tmp_path)

    # 14 widgets and 3 writes in each run: no run may end in an error.
    assert [len(run) for run in expected] == [17] * (len(INTERACTIONS) + 1)
    assert_same_runs(actual, expected)


def test_widget_options_match_streamlit(tmp_path):
    expected = runs(
        "streamlit", STREAMLIT, OPTIONS_SCRIPT, OPTION_INTERACTIONS, tmp_path
    )
    actual = runs("blitnoi", BLITNOI, OPTIONS_SCRIPT, OPTION_INTERACTIONS, tmp_path)

    # 9 widgets and 3 writes in each run: no run may end in an error.
    assert [len(run) for run in expected] == [12] * (len(OPTION_INTERACTIONS) + 1)
    assert_same_runs(actual, expected)


def test_widget_errors_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, ERRORS_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, ERRORS_SCRIPT, [], tmp_path)

    # One line per attempt, the error it raised or "ok", and the widgets of
    # the attempts that succeeded.
    assert len(expected[0]) == 193
    assert_same_runs(actual, expected)


BRANDED_ERRORS_SCRIPT = """\
import functools

import {module} as st


def shown(action):
    try:
        action()
    except Exception as error:
        st.exception(error)
        st.text(str(error))


shown(lambda: st.page_link("https://example.com"))
shown(lambda: st.Page(functools.partial(print)))
st.exception(ValueError("Streamlit, as the script wrote it"))
st.text("x" * 1_100_000)
st.page_link("https://example.com")
"""


def test_the_page_names_blitnoi_as_streamlit_names_itself(tmp_path):
    # Messages too large to send, which the framework shows as errors.
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        "[server]\nmaxMessageSize = 1\n", encoding="utf-8"
    )
    expected = runs("streamlit", STREAMLIT, BRANDED_ERRORS_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, BRANDED_ERRORS_SCRIPT, [], tmp_path)

    # Uncaught, Blitnoï's errors are named after its module (compatibility.md).
    assert_same_runs(
        [runtime_errors_as_streamlit(run) for run in actual],
        [runtime_errors_as_streamlit(run) for run in expected],
    )
    exceptions = [
        delta.new_element.exception
        for _, delta in actual[0]
        if delta.new_element.HasField("exception")
    ]
    texts = [
        delta.new_element.text.body
        for _, delta in actual[0]
        if delta.new_element.HasField("text")
    ]
    label = "The `label` parameter is required. {} cannot infer a label for an external URL."
    title = (
        "The `title` parameter is required. {} cannot infer a title from this callable."
    )
    # The framework's errors name Blitnoï on the page, uncaught ones too...
    assert [exceptions[i].message for i in (0, 1, 4)] == [
        label.format("Blitnoï"),
        title.format("Blitnoï"),
        label.format("Blitnoï"),
    ]
    assert exceptions[3].type == "MessageSizeError"
    assert exceptions[3].message.endswith("the Blitnoï server._")
    # ...but a script reads Streamlit's messages, and its own stay its own.
    assert texts[:2] == [label.format("Streamlit"), title.format("Streamlit")]
    assert exceptions[2].message == "Streamlit, as the script wrote it"


HELP_SCRIPT = """\
import {module} as st

st.help(st.text)
st.help(st.write)
st.help(st.column_config.TextColumn)
st.help(st.button)
"""


def test_help_shows_streamlit_s_docstrings(tmp_path):
    expected = runs("streamlit", STREAMLIT, HELP_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, HELP_SCRIPT, [], tmp_path)

    docs = [
        [delta.new_element.help_info.doc_string for _, delta in run[0]]
        for run in (actual, expected)
    ]
    ours, theirs = docs
    assert len(ours) == len(theirs) == 4
    # Streamlit's docstrings, which name Blitnoï on the page as it does...
    assert ours[:2] == theirs[:2]
    assert "Swiss Army knife of Blitnoï commands" in ours[1]
    # ...and after them, what Blitnoï adds: `tooltip_field` on the column
    # (docs/specs/speci_issue_7564.md), and the command's own.
    for added in (2, 3):
        assert ours[added].startswith(theirs[added] + "\n\nBlitnoï extensions\n")


REPRS_SCRIPT = """\
import {module} as st

shown = [st.sidebar, st.container(border=True, height=100), *st.columns(2)]
shown += [st.expander("e"), st.expander("f", key="fk", on_change="rerun")]
shown += [st.tabs(["a", "b"], key="tk", on_change="rerun")[0], st.popover("p")]
shown += [st.chat_message("user"), st.empty(), st.text("t")]
with st.form("g"):
    shown += [st.container(), st.text("in the form")]
    st.form_submit_button("ok")
status = st.status("s", width=300)
shown.append(status)
status.update(label="s2", state="complete")
shown.append(status)


@st.fragment
def part():
    shown.append(st.container())


part()
st.session_state["k"] = 1
for value in shown:
    st.text(repr(value))
# The state's order is that of a set in Streamlit, which varies by process.
st.text(str(st.session_state) == str(st.session_state.to_dict()))
st.text(sorted(st.session_state.to_dict().items()))
st.text("SessionStateProxy object at 0x" in repr(st.session_state))
"""


def test_reprs_match_streamlit(tmp_path):
    # As `st.help` and `st.write` show them: containers, with their cursors
    # and forms, and the session state as a dict.
    expected = runs("streamlit", STREAMLIT, REPRS_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, REPRS_SCRIPT, [], tmp_path)

    assert_same_runs(actual, expected)


def test_layouts_match_streamlit(tmp_path):
    expected = runs(
        "streamlit", STREAMLIT, LAYOUT_SCRIPT, LAYOUT_INTERACTIONS, tmp_path
    )
    actual = runs("blitnoi", BLITNOI, LAYOUT_SCRIPT, LAYOUT_INTERACTIONS, tmp_path)

    # 16 blocks, 17 elements and 12 errors: no run may end in an error.
    assert [len(run) for run in expected] == [45] * (len(LAYOUT_INTERACTIONS) + 1)
    assert_same_runs(actual, expected)


def test_expanders_tabs_and_popovers_match_streamlit(tmp_path):
    expected = runs(
        "streamlit", STREAMLIT, OPENABLE_SCRIPT, OPENABLE_INTERACTIONS, tmp_path
    )
    actual = runs("blitnoi", BLITNOI, OPENABLE_SCRIPT, OPENABLE_INTERACTIONS, tmp_path)

    # 15 blocks, 13 elements and 8 errors: no run may end in an error.
    assert [len(run) for run in expected] == [36] * (len(OPENABLE_INTERACTIONS) + 1)
    assert_same_runs(actual, expected)


def test_pickers_match_streamlit(tmp_path):
    expected = runs(
        "streamlit", STREAMLIT, PICKERS_SCRIPT, PICKER_INTERACTIONS, tmp_path
    )
    actual = runs("blitnoi", BLITNOI, PICKERS_SCRIPT, PICKER_INTERACTIONS, tmp_path)

    # 9 widgets, 2 writes and 13 errors: no run may end in an error.
    assert [len(run) for run in expected] == [24] * (len(PICKER_INTERACTIONS) + 1)
    assert_same_runs(actual, expected)


def test_date_filters_match_streamlit(tmp_path):
    expected = runs(
        "streamlit", STREAMLIT, DATE_FILTERS_SCRIPT, DATE_FILTERS_INTERACTIONS, tmp_path
    )
    actual = runs(
        "blitnoi", BLITNOI, DATE_FILTERS_SCRIPT, DATE_FILTERS_INTERACTIONS, tmp_path
    )

    # 12 widgets, 1 write and 13 errors: no run may end in an error.
    assert [len(run) for run in expected] == [26] * (len(DATE_FILTERS_INTERACTIONS) + 1)
    assert_same_runs(actual, expected)


def test_cards_and_button_sizes_match_streamlit(tmp_path):
    script, interactions = CARDS_SCRIPT, CARDS_INTERACTIONS
    expected = runs("streamlit", STREAMLIT, script, interactions, tmp_path)
    actual = runs("blitnoi", BLITNOI, script, interactions, tmp_path)

    # 58 blocks and elements, 9 metrics and 21 errors: no run may end in an
    # error the script did not ask for.
    assert [len(run) for run in expected] == [88] * (len(interactions) + 1)
    assert_same_runs(actual, expected)


def test_button_groups_match_streamlit(tmp_path):
    script, interactions = BUTTON_GROUPS_SCRIPT, BUTTON_GROUP_INTERACTIONS
    expected = runs("streamlit", STREAMLIT, script, interactions, tmp_path)
    actual = runs("blitnoi", BLITNOI, script, interactions, tmp_path)

    # 5 widgets, a form, its submit button, a write and 6 errors.
    assert [len(run) for run in expected] == [14] * (len(interactions) + 1)
    assert_same_runs(actual, expected)


def test_enum_options_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, ENUMS_SCRIPT, ENUM_INTERACTIONS, tmp_path)
    actual = runs("blitnoi", BLITNOI, ENUMS_SCRIPT, ENUM_INTERACTIONS, tmp_path)

    # 5 widgets and 2 writes: no run may end in an error.
    assert [len(run) for run in expected] == [7] * (len(ENUM_INTERACTIONS) + 1)
    assert_same_runs(actual, expected)


def test_alerts_metrics_and_json_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, DISPLAY_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, DISPLAY_SCRIPT, [], tmp_path)

    # 4 alerts, 4 metrics, 8 JSON views, 1 warning and 7 errors.
    assert len(expected[0]) == 24
    assert_same_runs(actual, expected)


def test_dataframes_and_tables_match_streamlit(tmp_path):
    pytest.importorskip("pandas")
    expected = runs("streamlit", STREAMLIT, DATA_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, DATA_SCRIPT, [], tmp_path)

    # 10 dataframes, 4 tables, 3 from st.write, 3 column blocks and 7 errors.
    assert len(expected[0]) == 27
    assert_same_runs(actual, expected)


def test_caching_matches_streamlit(tmp_path):
    pytest.importorskip("pandas")
    # A second run finds everything in the caches.
    expected = runs("streamlit", STREAMLIT, CACHE_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, CACHE_SCRIPT, [{}], tmp_path)

    assert all(len(run) > 15 for run in expected)
    assert_same_runs(actual, expected)


MULTIINDEX_TABLE_SCRIPT = """\
import pandas as pd
import {module} as st

index = pd.MultiIndex.from_tuples([("a", "x"), ("a", "y"), ("b", "x")])
columns = pd.MultiIndex.from_product([["A", "B"], ["u", "v"]])
frame = pd.DataFrame([[1, 2, 3, 4]] * 3, index=index, columns=columns)
st.table(frame)
st.table(frame.style.set_uuid("table").format("{{:.1f}}"))
"""


def test_multiindex_tables_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, MULTIINDEX_TABLE_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, MULTIINDEX_TABLE_SCRIPT, [], tmp_path)

    assert len(expected[0]) == 2
    assert_same_runs(actual, expected)


ASYNC_CACHE_SCRIPT = """\
import asyncio

import {module} as st

runs = {{"n": 0}}


@st.cache_data
async def doubled(x):
    runs["n"] += 1
    st.write("computing", x)
    with st.expander("details"):
        st.text("inside")
    await asyncio.sleep(0.01)
    return x * 2


@st.cache_resource
async def connection():
    st.caption("connected")
    return {{"db": 1}}


@st.cache_data
async def with_tasks(x):
    async def part(i):
        st.text("task %d" % i)

    await asyncio.gather(part(1), part(2))
    return x


@st.cache_data
async def cleared(x):
    runs["n"] += 1
    await asyncio.sleep(0.05)
    return x


async def main():
    st.write("a", await doubled(3))
    st.write("b", await doubled(3))
    st.write("c", await doubled(4))
    r1 = await connection()
    r2 = await connection()
    st.write("same resource", r1 is r2)
    await with_tasks(1)
    await with_tasks(1)
    # Callers of one key share one computation.
    st.write("gathered", str(await asyncio.gather(*[doubled(9) for _ in range(5)])))
    st.write("runs", runs["n"])

    # A clear while the value is computed: its caller still gets it, and the
    # cache does not keep it.
    async def clear_soon():
        await asyncio.sleep(0.01)
        cleared.clear()

    before = runs["n"]
    got, _ = await asyncio.gather(cleared(5), clear_soon())
    st.write("got", got)
    st.write("again", await cleared(5), "recomputed", runs["n"] - before)


asyncio.run(main())


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))
    else:
        st.text("%s: ok" % label)


async def generator():
    yield 1


attempt("g1", lambda: st.cache_data(generator))
attempt("g2", lambda: st.cache_resource(generator))
attempt("g3", lambda: st.cache_data(ttl=10, refresh_mode="background")(cleared.__wrapped__))
attempt("g4", lambda: st.cache_resource(validate=generator)(lambda: 1))
attempt("g5", lambda: st.cache_resource(on_release=generator)(lambda: 1))
attempt("g6", lambda: st.cache_resource(validate=lambda value: True)(lambda: 1))
"""


def test_async_caches_match_streamlit(tmp_path):
    # `st.cache_data` and `st.cache_resource` on an `async def`, added in
    # Streamlit 1.64: a second run finds everything in the caches.
    expected = runs("streamlit", STREAMLIT, ASYNC_CACHE_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, ASYNC_CACHE_SCRIPT, [{}], tmp_path)

    assert all(len(run) > 20 for run in expected)
    assert_same_runs(actual, expected)


CACHE_WRITE_SCRIPT = """\
import {module} as st


@st.cache_data(persist="disk")
def value():
    return 1


try:
    value()
except Exception as error:
    st.text("%s: %s" % (type(error).__name__, error))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="chmod")
def test_cache_write_errors_match_streamlit(tmp_path):
    # A cache folder the app cannot write to.
    home = tmp_path / "home"
    cache = home / ".streamlit" / "cache"
    cache.mkdir(parents=True)
    cache.chmod(0o500)
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    try:
        expected = runs(
            "streamlit", STREAMLIT, CACHE_WRITE_SCRIPT, [], tmp_path, env=env
        )
        actual = runs("blitnoi", BLITNOI, CACHE_WRITE_SCRIPT, [], tmp_path, env=env)
    finally:
        cache.chmod(0o700)

    assert "CacheStorageError: Unable to write to cache" in str(expected[0])
    assert_same_runs(actual, expected)


SCRIPT_THREAD_SCRIPT = """\
import asyncio
import threading

import {module} as st

st.text(threading.current_thread().name)
try:
    asyncio.get_event_loop()
except RuntimeError as error:
    st.text(str(error))
"""


def test_script_thread_matches_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, SCRIPT_THREAD_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, SCRIPT_THREAD_SCRIPT, [{}], tmp_path)

    assert "ScriptRunner.scriptThread" in str(expected[0])
    assert_same_runs(actual, expected)


CHART_RERUNS_SCRIPT = """\
import numpy as np
import pandas as pd

import {module} as st

points = int(st.slider("Points", 3, 1500, 5))
rng = np.random.default_rng(points)
df = pd.DataFrame(
    {{
        "a": np.arange(points),
        "b": rng.normal(size=points),
        "c": rng.choice(["x", "y", "z"], points),
        "d": pd.date_range("2024-01-01", periods=points),
        "color": rng.choice(["#ff0000", "#00ff00"], points),
    }}
)
st.line_chart(df[["a", "b"]])
st.line_chart(df, x="a", y="b", color="c")
st.line_chart(df, x="d", y=["a", "b"], x_label="Day")
st.area_chart(df, x="a", y=["a", "b"], stack="normalize")
st.bar_chart(df, x="c", y="b", color="c", horizontal=True, sort="-b")
st.bar_chart(df.head(10), x="d", y="a", stack="layered", color="blue")
st.scatter_chart(df, x="a", y="b", size="a", color="color")
st.scatter_chart(df, x="a", y="b", color="c")
"""


def test_chart_reruns_match_streamlit(tmp_path):
    # Reruns with other data build charts of the same shapes over it; one of
    # them has too many points to hover them all.
    pytest.importorskip("altair")
    interactions = [
        {"Points": numbers(8)},
        {"Points": numbers(1200)},
        {"Points": numbers(5)},
    ]
    expected = runs("streamlit", STREAMLIT, CHART_RERUNS_SCRIPT, interactions, tmp_path)
    actual = runs("blitnoi", BLITNOI, CHART_RERUNS_SCRIPT, interactions, tmp_path)

    assert all(len(run) == 9 for run in expected)
    assert_same_runs(actual, expected)


def test_charts_match_streamlit(tmp_path):
    pytest.importorskip("altair")
    expected = runs("streamlit", STREAMLIT, CHARTS_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, CHARTS_SCRIPT, [{}], tmp_path)

    assert all(len(run) == 46 for run in expected)
    assert_same_runs(actual, expected)


def test_plotly_charts_match_streamlit(tmp_path):
    pytest.importorskip("plotly")
    expected = runs("streamlit", STREAMLIT, PLOTLY_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, PLOTLY_SCRIPT, [{}], tmp_path)

    assert all(len(run) > 20 for run in expected)
    assert_same_runs(actual, expected)


def test_graphviz_and_deck_charts_match_streamlit(tmp_path):
    # The second run shows the same charts, and the chart with selections
    # keeps its ID.
    expected = runs("streamlit", STREAMLIT, DECK_CHARTS_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, DECK_CHARTS_SCRIPT, [{}], tmp_path)

    assert all(len(run) == 28 for run in expected)
    assert_same_runs(actual, expected)


def test_media_match_streamlit(tmp_path):
    pytest.importorskip("matplotlib")
    # The second run shows the same files again, and the cached image.
    expected = runs("streamlit", STREAMLIT, MEDIA_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, MEDIA_SCRIPT, [{}], tmp_path)

    assert all(len(run) > 40 for run in expected)
    assert_same_runs(actual, expected)


SERVED_MEDIA_SCRIPT = """\
import numpy as np

import {module} as st

st.image(np.zeros((2, 3, 3), dtype=np.uint8))
st.video(b"0123456789", subtitles="WEBVTT\\n\\n00:00.000 --> 00:01.000\\nHi")
"""
_SERVED_HEADERS = (
    "Content-Type",
    "Content-Length",
    "Content-Range",
    "Accept-Ranges",
    "Access-Control-Allow-Origin",
)


def served_media(module: str, command: list[str], tmp_path) -> list:
    """The responses to requests for the media files of a run, made while the
    session is open: whole, by ranges, and missing."""
    app = tmp_path / "app.py"
    app.write_text(SERVED_MEDIA_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()

    def fetch(url: str, byte_range: str | None) -> tuple:
        request = urllib.request.Request(f"http://127.0.0.1:{port}{url}")
        if byte_range:
            request.add_header("Range", byte_range)
        try:
            with urllib.request.urlopen(request) as response:
                status, headers, body = (
                    response.status,
                    response.headers,
                    response.read(),
                )
        except urllib.error.HTTPError as error:
            status, headers, body = error.code, error.headers, error.read()
        return url, status, {name: headers.get(name) for name in _SERVED_HEADERS}, body

    async def fetch_while_connected() -> list:
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        # The URLs as the server gives them, to request them; Blitnoï's are
        # scoped to the session and carry its proof (S-28), so the results
        # name them by their order.
        async with session_socket.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            run = await receive_run(ws)
            image, video = (delta.new_element for _, delta in run)
            requests = [
                (image.imgs.imgs[0].url, None),
                (video.video.url, None),
                (video.video.subtitles[0].url, None),
                (video.video.url, "bytes=2-5"),
                (video.video.url, "bytes=-3"),
                (video.video.url, "bytes=50-60"),
                ("/media/missing.png", None),
            ]
            names = session_socket.MediaNames()
            return [
                (names.text(url), *fetch(url, byte_range)[1:])
                for url, byte_range in requests
            ]

    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(fetch_while_connected())


def test_media_files_are_served_as_in_streamlit(tmp_path):
    expected = served_media("streamlit", STREAMLIT, tmp_path)
    actual = served_media("blitnoi", BLITNOI, tmp_path)

    assert expected[0][1] == 200
    assert actual == expected


FILES_SCRIPT = """\
import io
from pathlib import Path

import {module} as st

st.download_button("Text", "hello", file_name="hello.txt")
st.download_button(
    "Bytes",
    b"\\x00\\x01",
    mime="application/x-custom",
    type="primary",
    icon=":material/download:",
    help="Get it",
    width="stretch",
    shortcut="ctrl+d",
)
st.download_button(
    "BytesIO",
    io.BytesIO(b"abc"),
    file_name="résumé.csv",
    on_click="ignore",
    icon_position="right",
    wrap=False,
)
st.download_button(
    "StringIO", io.StringIO("text"), key="sio", disabled=True, use_container_width=True
)
report = Path(__file__).with_name("report.json")
report.write_text('{{"a": 1}}')
with open(report, "rb") as file:
    st.download_button("File", file)
clicked = st.download_button("Callback", "x", on_click=lambda: None, width=200)
st.text(str(clicked))

st.file_uploader("Any file")
st.file_uploader(
    "Images", type=["png", "JPG", "image", "text/csv", ".tif"], help="Pick", key="img"
)
st.file_uploader(
    "Many", accept_multiple_files=True, max_upload_size=5, label_visibility="collapsed"
)
st.file_uploader(
    "Folder", type="txt", accept_multiple_files="directory", disabled=True, width=300
)
with st.form("f"):
    in_form = st.file_uploader("In form", accept_multiple_files=True)
    st.form_submit_button()
st.text(repr(in_form))
st.file_uploader("", key="empty")


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


def download_in_form():
    with st.form("g"):
        st.download_button("In form", "x")
        st.form_submit_button()


def uploader_callback_in_form():
    with st.form("h"):
        st.file_uploader("With callback", on_change=lambda: None)
        st.form_submit_button()


attempt("f1", lambda: st.download_button("Bad", 3))
attempt("f2", download_in_form)
attempt("f3", lambda: st.download_button("T", "x", type="big"))
attempt("f4", lambda: st.download_button("T", "x", icon_position="top"))
attempt("f5", lambda: st.download_button("W", "x", width="huge"))
attempt("f6", lambda: st.file_uploader("U", max_upload_size=0))
attempt("f7", lambda: st.file_uploader("U", max_upload_size=True))
attempt("f8", lambda: st.file_uploader("U8", width="content"))
attempt("f9", lambda: st.file_uploader("U9", label_visibility="nope"))
attempt("f10", uploader_callback_in_form)
attempt("f11", lambda: st.download_button("Text", "hello", file_name="hello.txt"))
attempt("f12", lambda: st.download_button("I", "x", icon="notanicon"))
"""


def test_file_widgets_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, FILES_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, FILES_SCRIPT, [{}], tmp_path)

    assert all(len(run) > 25 for run in expected)
    assert_same_runs(actual, expected)


UPLOAD_SCRIPT = """\
import {module} as st


def make():
    return "made on click"


def fail():
    raise ValueError("nope")


st.download_button("Later", make, file_name="later.txt")
st.download_button("Broken", fail)
files = st.file_uploader("Files", accept_multiple_files=True, type=["txt"])
for file in files:
    st.text(repr(file))
    st.text(file.read().decode())
"""
_UPLOAD_HEADERS = (
    "Content-Type",
    "Content-Disposition",
    "Set-Cookie",
    "Vary",
    "Access-Control-Allow-Methods",
    "Access-Control-Allow-Headers",
    "Access-Control-Allow-Origin",
    "Access-Control-Allow-Credentials",
)
_XSRF_TOKEN = re.compile(r"2\|[0-9a-f]{8}\|[0-9a-f]{32}\|\d+")


def _xsrf_token(value: str) -> tuple[bytes, int]:
    """The token and timestamp of a Streamlit XSRF token string."""
    _, mask, masked, timestamp = value.split("|")
    mask_bytes = bytes.fromhex(mask)
    token = bytes(
        byte ^ mask_bytes[index % 4] for index, byte in enumerate(bytes.fromhex(masked))
    )
    return token, int(timestamp)


def upload_flow(module: str, command: list[str], tmp_path) -> list:
    """What a browser sees when it gets its XSRF cookie, uploads files, then
    clicks downloads whose data a function gives; session and file IDs, XSRF
    tokens and the port are replaced by names."""
    app = tmp_path / "app.py"
    app.write_text(UPLOAD_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()
    cookie = ""
    last_headers = {}

    def http(
        method: str, url: str, parts: list | None = None, token: str = ""
    ) -> tuple:
        nonlocal last_headers
        data, content_type = multipart(parts) if parts is not None else (None, None)
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{url}", data=data, method=method
        )
        if content_type:
            request.add_header("Content-Type", content_type)
        if cookie:
            request.add_header("Cookie", f"_streamlit_xsrf={cookie}")
        if token:
            request.add_header("X-Xsrftoken", token)
        try:
            with urllib.request.urlopen(request) as response:
                status, headers, body = (
                    response.status,
                    response.headers,
                    response.read(),
                )
        except urllib.error.HTTPError as error:
            status, headers, body = error.code, error.headers, error.read()
        last_headers = headers
        described = {}
        for name in _UPLOAD_HEADERS:
            value = headers.get(name)
            if value is not None:
                value = _XSRF_TOKEN.sub("<token>", value.replace(str(port), "<port>"))
            described[name] = value
        return status, described, body

    def set_cookie() -> str:
        return last_headers["Set-Cookie"].split(";")[0].split("=", 1)[1]

    async def next_of(ws, kind: str):
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            if message.WhichOneof("type") == kind:
                return message

    async def flow() -> list:
        nonlocal cookie
        results = []
        # The cookie, then the same token masked anew when it comes back.
        results.append(http("GET", "/_stcore/health"))
        cookie = first_cookie = set_cookie()
        results.append(http("GET", "/_stcore/health"))
        cookie = set_cookie()
        results.append(
            (_xsrf_token(cookie) == _xsrf_token(first_cookie), cookie != first_cookie)
        )
        # The frontend may send the token masked differently from the cookie.
        token = first_cookie

        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            new_session = await next_of(ws, "new_session")
            session_id = new_session.new_session.initialize.session_id
            run = await receive_run(ws)
            replacements = {session_id: "<session>"}

            def described(value) -> str:
                if hasattr(value, "new_element"):
                    # A new ID each run, for downloads made on click.
                    value = type(value).FromString(value.SerializeToString())
                    value.new_element.download_button.ClearField("deferred_file_id")
                text = str(value)
                for real, name in replacements.items():
                    text = text.replace(real, name)
                return text

            request = BackMsg()
            request.file_urls_request.request_id = "urls"
            request.file_urls_request.session_id = session_id
            request.file_urls_request.file_names.extend(["a.txt", "b.txt"])
            await ws.send(request.SerializeToString())
            response = (await next_of(ws, "file_urls_response")).file_urls_response
            for index, urls in enumerate(response.file_urls):
                replacements[urls.file_id] = f"<file{index}>"
            results.append(described(response))
            first, second = response.file_urls

            hello = [("file", "a.txt", b"hello")]
            results.append(http("PUT", first.upload_url, hello))
            results.append(
                http("PUT", first.upload_url, hello, token="2|00000000|00|1")
            )
            results.append(http("PUT", first.upload_url, hello, token=token))
            results.append(
                http("PUT", "/_stcore/upload_file/nobody/x", hello, token=token)
            )
            results.append(
                http(
                    "PUT", second.upload_url, [("note", None, b"no file")], token=token
                )
            )
            results.append(http("OPTIONS", first.upload_url))

            # The uploader's value: the file uploaded, and one never uploaded.
            uploader = run[2][1].new_element.file_uploader
            rerun = BackMsg()
            state = rerun.rerun_script.widget_states.widgets.add()
            state.id = uploader.id
            for urls, name, size in ((first, "a.txt", 5), (second, "b.txt", 3)):
                info = state.file_uploader_state_value.uploaded_file_info.add()
                info.name = name
                info.size = size
                info.file_id = urls.file_id
                info.file_urls.CopyFrom(urls)
            await ws.send(rerun.SerializeToString())
            results.append([described(delta) for _, delta in await receive_run(ws)])

            results.append(http("DELETE", first.delete_url))
            results.append(http("DELETE", first.delete_url, token=token))
            await ws.send(rerun.SerializeToString())
            run = await receive_run(ws)
            results.append([described(delta) for _, delta in run])

            later, broken = (run[i][1].new_element.download_button for i in (0, 1))
            for request_id, file_id, session in (
                ("later", later.deferred_file_id, session_id),
                ("broken", broken.deferred_file_id, session_id),
                ("stranger", later.deferred_file_id, "nobody"),
            ):
                request = BackMsg()
                operation = request.backend_operation_request
                operation.request_id = request_id
                operation.session_id = session
                operation.deferred_file.file_id = file_id
                await ws.send(request.SerializeToString())
                message = await next_of(ws, "backend_operation_response")
                response = message.backend_operation_response
                results.append(str(response))
                if response.deferred_file.url:
                    results.append(http("GET", response.deferred_file.url))
        return results

    arguments = [str(app), "--server.port", str(port)]
    with server([sys.executable, "-m", *command, *arguments], port):
        return asyncio.run(flow())


def test_file_uploads_and_downloads_work_as_in_streamlit(tmp_path):
    expected = upload_flow("streamlit", STREAMLIT, tmp_path)
    actual = upload_flow("blitnoi", BLITNOI, tmp_path)

    # The same XSRF token comes back, masked anew.
    assert expected[2] == (True, True)
    assert actual == expected


RECONNECT_SCRIPT = """\
import {module} as st

st.session_state.setdefault("runs", 0)
st.session_state.runs += 1
st.text(f"runs: {{st.session_state.runs}}")
"""


def reconnections(module: str, command: list[str], tmp_path) -> list:
    """What browsers see when they come back to their session, take it over
    from another tab, or name a session that does not exist."""
    app = tmp_path / "app.py"
    app.write_text(RECONNECT_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"

    def connect(session_id: str | None = None):
        # As the frontend does: subprotocol, XSRF token, then the session.
        subprotocols = (
            ["streamlit"] if session_id is None else ["streamlit", "x", session_id]
        )
        return websockets.connect(url, subprotocols=subprotocols, origin=origin)

    async def run(ws) -> tuple[str, list[str]]:
        """The session ID and the texts of a run."""
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        await ws.send(rerun.SerializeToString())
        session_id, texts = "", {}
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            kind = message.WhichOneof("type")
            if kind == "new_session":
                session_id = message.new_session.initialize.session_id
            elif kind == "delta" and message.delta.new_element.WhichOneof("type"):
                texts[tuple(message.metadata.delta_path)] = (
                    message.delta.new_element.text.body
                )
            elif kind == "script_finished":
                return session_id, [text for _, text in sorted(texts.items())]

    async def upload_urls(ws, session_id: str) -> list[str]:
        """Two URLs the session takes uploads at, as it gives them."""
        request = BackMsg()
        request.file_urls_request.request_id = "urls"
        request.file_urls_request.session_id = session_id
        request.file_urls_request.file_names.extend(["a.txt", "b.txt"])
        await ws.send(request.SerializeToString())
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            if message.WhichOneof("type") == "file_urls_response":
                return [
                    urls.upload_url for urls in message.file_urls_response.file_urls
                ]

    def upload_status(url: str) -> int:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/_stcore/health"
        ) as response:
            cookie = response.headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
        body, content_type = multipart([("file", "a.txt", b"hi")])
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{url}",
            data=body,
            method="PUT",
        )
        request.add_header("Content-Type", content_type)
        request.add_header("Cookie", f"_streamlit_xsrf={cookie}")
        request.add_header("X-Xsrftoken", cookie)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    async def flow() -> list:
        results = []
        async with connect() as ws:
            first_id, texts = await run(ws)
            results.append(texts)
            now, later = await upload_urls(ws, first_id)
            results.append(upload_status(now))
        # Streamlit keeps the session a while once the browser is gone, but
        # takes no uploads for it.
        await asyncio.sleep(0.5)
        results.append(upload_status(later))
        async with connect(first_id) as ws:
            session_id, texts = await run(ws)
            results.append((session_id == first_id, texts))
            # What remains of the run, such as the status that follows it.
            with contextlib.suppress(TimeoutError):
                while True:
                    await asyncio.wait_for(ws.recv(), timeout=0.5)
            # Another tab with the same session takes it over.
            async with connect(first_id) as other:
                session_id, texts = await run(other)
                results.append((session_id == first_id, texts))
                try:
                    await asyncio.wait_for(ws.recv(), timeout=1)
                    results.append("the first tab still gets messages")
                # Blitnoï's session protocol closes the connection it takes
                # the session from (S-21), where Streamlit's goes silent.
                except (TimeoutError, websockets.ConnectionClosed):
                    results.append("the first tab gets nothing more")
        await asyncio.sleep(0.5)
        async with connect("no-such-session") as ws:
            session_id, texts = await run(ws)
            results.append((session_id != first_id, texts))
        return results

    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(flow())


def test_sessions_reconnect_as_in_streamlit(tmp_path):
    expected = reconnections("streamlit", STREAMLIT, tmp_path)
    actual = reconnections("blitnoi", BLITNOI, tmp_path)

    assert expected[3] == (True, ["runs: 2"])
    assert actual == expected


FRAGMENT_SCRIPT = """\
import {module} as st

st.session_state.setdefault("full_runs", 0)
st.session_state.full_runs += 1
st.text(f"full runs: {{st.session_state.full_runs}}")


@st.fragment
def counter():
    st.session_state.setdefault("clicks", 0)
    if st.button("Click"):
        st.session_state.clicks += 1
    st.text(f"clicks: {{st.session_state.clicks}}")
    if st.session_state.clicks >= 2 and st.button("Again"):
        st.session_state.clicks = 100
        st.rerun(scope="fragment")


counter()


@st.fragment(run_every="10s", key="ticker")
def ticker():
    st.text("tick")


ticker()


@st.dialog("Hello", width="large", position="right", icon=":material/info:")
def hello(name):
    st.text(f"hi {{name}}")
    if st.button("Close"):
        st.rerun()


if st.button("Open dialog"):
    hello("you")


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("r1", lambda: st.rerun(scope="fragment"))
attempt("r2", lambda: st.rerun(scope="charts"))
attempt("r3", lambda: st.rerun(scope=""))
attempt("r4", lambda: st.rerun(scope=[]))
attempt("r5", lambda: st.rerun(scope=["app"]))
attempt("r6", lambda: st.rerun(scope=b"x"))
attempt("r7", lambda: st.fragment(key="app"))
attempt("r8", lambda: st.dialog("")(lambda: None))
attempt("r9", lambda: st.dialog("Bad", on_dismiss="nope")(lambda: None)())
attempt("r10", lambda: st.dialog("Bad", position="top")(lambda: None)())


@st.fragment
def broken():
    st.text("before")
    raise ValueError("fragment error")


broken()
st.text("never shown")
"""


def fragment_flow(module: str, command: list[str], tmp_path) -> list:
    """What the browser sees when widgets in fragments rerun them alone, a
    fragment reruns on a timer, and a dialog opens and closes."""
    app = tmp_path / "app.py"
    app.write_text(FRAGMENT_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()

    async def next_run(ws) -> tuple[dict, dict]:
        """A summary of the run the browser sees, and its deltas."""
        fragment_ids, auto_reruns, stopped, deltas = [], [], [], {}
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            kind = message.WhichOneof("type")
            if kind == "new_session":
                fragment_ids = list(message.metadata.run.fragment_ids)
                deltas = {}
            elif kind == "delta":
                deltas[tuple(message.metadata.delta_path)] = message.delta
            elif kind == "auto_rerun":
                auto_reruns.append(
                    (message.auto_rerun.interval, message.auto_rerun.fragment_id)
                )
            elif kind == "stop_auto_rerun":
                stopped.append(list(message.stop_auto_rerun.fragment_ids))
            elif (
                kind == "script_finished"
                and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
            ):
                summary = {
                    "fragment_ids_this_run": fragment_ids,
                    "auto_reruns": auto_reruns,
                    "stopped_auto_reruns": stopped,
                    "status": message.script_finished,
                    "deltas": [
                        (path, str(delta)) for path, delta in sorted(deltas.items())
                    ],
                }
                return summary, deltas

    def button(deltas: dict, label: str) -> tuple[str, str]:
        """The widget ID of a button, and the fragment it is in."""
        for delta in deltas.values():
            element = delta.new_element
            if element.WhichOneof("type") == "button" and element.button.label == label:
                return element.button.id, delta.fragment_id
        raise AssertionError(f"no button {label!r}")

    async def rerun(ws, clicked: str = "", fragment_id: str = "", auto: bool = False):
        message = BackMsg()
        client_state = message.rerun_script
        client_state.SetInParent()
        if clicked:
            state = client_state.widget_states.widgets.add()
            state.id = clicked
            state.trigger_value = True
        client_state.fragment_id = fragment_id
        client_state.is_auto_rerun = auto
        await ws.send(message.SerializeToString())

    async def flow() -> list:
        results = []
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            await rerun(ws)
            summary, deltas = await next_run(ws)
            results.append(summary)
            click, counter_id = button(deltas, "Click")
            ticker_id = summary["auto_reruns"][0][1]

            # The fragment's button reruns the fragment alone, twice.
            for _ in range(2):
                await rerun(ws, click, counter_id)
                summary, fragment_deltas = await next_run(ws)
                results.append(summary)
            # Its st.rerun(scope="fragment") runs it again.
            again, _ = button(fragment_deltas, "Again")
            await rerun(ws, again, counter_id)
            results.append((await next_run(ws))[0])
            # The timer of a fragment that reruns on its own.
            await rerun(ws, fragment_id=ticker_id, auto=True)
            results.append((await next_run(ws))[0])

            # A dialog opens, then its button reruns the app, which closes it.
            open_dialog, _ = button(deltas, "Open dialog")
            await rerun(ws, open_dialog)
            summary, dialog_deltas = await next_run(ws)
            results.append(summary)
            close, dialog_id = button(dialog_deltas, "Close")
            await rerun(ws, close, dialog_id)
            results.append((await next_run(ws))[0])

            # A fragment the session does not have: the request is dropped.
            await rerun(ws, fragment_id="no-such-fragment")
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=1)
                results.append(("unexpected message", message))
            except TimeoutError:
                results.append("nothing for an unknown fragment")
        return results

    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(flow())


def test_fragments_and_dialogs_match_streamlit(tmp_path):
    expected = fragment_flow("streamlit", STREAMLIT, tmp_path)
    actual = fragment_flow("blitnoi", BLITNOI, tmp_path)

    assert expected[1]["fragment_ids_this_run"]
    assert len(actual) == len(expected)
    for number, (got, want) in enumerate(zip(actual, expected, strict=True)):
        assert got == want, f"step {number} differs"


DIALOG_FROM_FRAGMENT_SCRIPT = """\
import {module} as st

st.session_state.setdefault("log", [])


@st.dialog("Pick")
def pick():
    @st.fragment
    def inner():
        if st.button("Inner"):
            st.session_state.log.append("inner")

    inner()
    if st.button("Choose"):
        st.session_state.log.append("chosen")
    st.text(repr(st.session_state.log))


@st.fragment
def opener():
    if st.button("Open"):
        pick()
    if st.button("Refresh"):
        st.session_state.log.append("refresh")


opener()
"""


def dialog_from_fragment_flow(module: str, command: list[str], tmp_path) -> list:
    """What the browser sees when a fragment opens a dialog, reruns alone
    without opening it again, and the dialog's buttons are clicked."""
    app = tmp_path / "app.py"
    app.write_text(DIALOG_FROM_FRAGMENT_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()

    async def next_run(ws) -> tuple[list, dict]:
        deltas: dict = {}
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            kind = message.WhichOneof("type")
            if kind == "new_session":
                deltas = {}
            elif kind == "delta":
                deltas[tuple(message.metadata.delta_path)] = message.delta
            elif (
                kind == "script_finished"
                and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
            ):
                return [
                    (path, str(delta)) for path, delta in sorted(deltas.items())
                ], deltas

    def button(deltas: dict, label: str) -> tuple[str, str]:
        for delta in deltas.values():
            element = delta.new_element
            if element.WhichOneof("type") == "button" and element.button.label == label:
                return element.button.id, delta.fragment_id
        raise AssertionError(f"no button {label!r}")

    async def rerun(ws, clicked: str = "", fragment_id: str = ""):
        message = BackMsg()
        message.rerun_script.SetInParent()
        if clicked:
            state = message.rerun_script.widget_states.widgets.add()
            state.id = clicked
            state.trigger_value = True
        message.rerun_script.fragment_id = fragment_id
        await ws.send(message.SerializeToString())

    async def flow() -> list:
        results = []
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            await rerun(ws)
            summary, deltas = await next_run(ws)
            results.append(summary)
            open_id, opener_id = button(deltas, "Open")
            await rerun(ws, open_id, opener_id)
            summary, dialog_deltas = await next_run(ws)
            results.append(summary)
            choose, dialog_id = button(dialog_deltas, "Choose")
            inner, inner_id = button(dialog_deltas, "Inner")
            # The opener reruns alone, and does not open the dialog again.
            refresh, _ = button(dialog_deltas, "Refresh")
            await rerun(ws, refresh, opener_id)
            results.append((await next_run(ws))[0])
            # The dialog, and the fragment inside it, still rerun.
            await rerun(ws, choose, dialog_id)
            results.append((await next_run(ws))[0])
            await rerun(ws, inner, inner_id)
            results.append((await next_run(ws))[0])
            # A full run closes the dialog.
            await rerun(ws)
            results.append((await next_run(ws))[0])
        return results

    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(flow())


def test_dialogs_outlive_a_rerun_of_the_fragment_that_opened_them(tmp_path):
    """As in Streamlit 1.66 (#17039): the dialog's content, and the fragments
    inside it, run until a full run."""
    expected = dialog_from_fragment_flow("streamlit", STREAMLIT, tmp_path)
    actual = dialog_from_fragment_flow("blitnoi", BLITNOI, tmp_path)

    assert "chosen" in str(expected[3])
    assert 'label: "Inner"' in str(expected[4])
    assert len(actual) == len(expected)
    for number, (got, want) in enumerate(zip(actual, expected, strict=True)):
        assert got == want, f"step {number} differs"


OUTSIDE_WRITES_SCRIPT = """\
import {module} as st


def tick():
    st.session_state.n = st.session_state.get("n", 0) + 1
    return st.session_state.n


outside = st.container(key="outside")
with outside:
    st.markdown("outside header")


@st.fragment
def writer():
    n = tick()
    st.button("Writer")
    with outside:
        st.markdown(f"writer {{n}}")
        if n % 2:
            st.markdown("only on odd runs")


writer()


@st.fragment
def statuser():
    n = tick()
    st.button("Statuser")
    status = outside.status(f"status {{n}}", expanded=True)
    with status:
        st.markdown("status write")


statuser()
with outside:
    st.markdown("outside footer")

st.sidebar.markdown("sidebar header")


@st.fragment
def side():
    n = tick()
    st.button("Side")
    st.sidebar.markdown(f"sidebar direct {{n}}")
    with st.sidebar:
        st.markdown(f"sidebar with {{n}}")


side()
st.sidebar.markdown("sidebar footer")


@st.fragment
def bottom():
    n = tick()
    st.button("Bottom")
    st.bottom.markdown(f"bottom {{n}}")


bottom()

with st.container():
    placeholder = st.empty()


@st.fragment
def filler():
    n = tick()
    st.button("Filler")
    placeholder.markdown(f"placeholder {{n}}")


filler()

nested = st.container(key="nested")


@st.fragment
def nester():
    n = tick()
    st.button("Nester")
    with nested:
        with st.container():
            st.markdown(f"nested {{n}}")


nester()

late = st.container()


@st.fragment
def late_writer():
    if st.button("Late"):
        try:
            with late:
                st.markdown("late")
        except Exception as error:
            st.text(f"{{type(error).__name__}}: {{error}}")


late_writer()


@st.fragment(parallel=True)
def parallel_writer():
    try:
        with outside:
            st.markdown("parallel")
    except Exception as error:
        st.text(f"{{type(error).__name__}}: {{error}}")


parallel_writer()
st.markdown("end")
"""


def outside_writes_flow(module: str, command: list[str], tmp_path) -> list:
    """What the browser gets when fragments write into containers made
    outside them, then each reruns alone, then the app reruns."""
    app = tmp_path / "app.py"
    app.write_text(OUTSIDE_WRITES_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()

    async def flow() -> list:
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:

            async def rerun(clicked: str = "", fragment_id: str = "") -> list:
                message = BackMsg()
                message.rerun_script.SetInParent()
                if clicked:
                    state = message.rerun_script.widget_states.widgets.add()
                    state.id = clicked
                    state.trigger_value = True
                message.rerun_script.fragment_id = fragment_id
                await ws.send(message.SerializeToString())
                return await receive_run(ws)

            runs = [await rerun()]
            buttons = {
                delta.new_element.button.label: (
                    delta.new_element.button.id,
                    delta.fragment_id,
                )
                for _, delta in runs[0]
                if delta.new_element.WhichOneof("type") == "button"
            }
            runs.extend(
                [
                    await rerun(*buttons[label])
                    for label in (
                        "Writer",
                        "Writer",
                        "Statuser",
                        "Side",
                        "Bottom",
                        "Filler",
                        "Nester",
                    )
                ]
            )
            runs.append(await rerun(*buttons["Late"]))
            runs.append(await rerun())
            return runs

    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(flow())


def test_fragments_writing_outside_match_streamlit(tmp_path):
    expected = outside_writes_flow("streamlit", STREAMLIT, tmp_path)
    actual = outside_writes_flow("blitnoi", BLITNOI, tmp_path)

    # Transparent wrappers, and the errors of a fragment that runs alone and
    # of a parallel one writing outside.
    assert any("transparent" in str(delta) for _, delta in expected[0])
    assert any("outside a parallel fragment" in str(d) for _, d in expected[0])
    assert any("could not reserve" in str(delta) for _, delta in expected[8])
    assert_same_runs(actual, expected)


STATUS_SCRIPT = """\
import {module} as st

st.progress(0)
bar = st.progress(0.25, text="Loading *data*")
bar.progress(100, text="Done")
st.progress(50, width=300)
st.toast("Saved", icon=":material/check:")
st.toast("Long", duration="long")
st.toast("Stays", duration="infinite")
st.toast("Ten", duration=10)
placeholder = st.empty()
placeholder.text("filled later")
st.empty()
with st.status("Working", expanded=True) as working:
    st.text("step 1")
working.update(label="Finished", expanded=False)
with st.status("Compact", type="compact"):
    st.text("inside")
try:
    with st.status("Failing"):
        raise ValueError("boom")
except ValueError:
    pass
manual = st.status("Manual", state="complete", width=400)
manual.update(state="error")


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("s1", lambda: st.progress(101))
attempt("s2", lambda: st.progress(1.5))
attempt("s3", lambda: st.progress("x"))
attempt("s4", lambda: st.progress(10, text=3))
attempt("s5", lambda: st.progress(10, width="content"))
attempt("s6", lambda: st.toast(""))
attempt("s7", lambda: st.toast("x", duration="forever"))
attempt("s8", lambda: st.toast("x", duration=0))
attempt("s9", lambda: st.status("x", state="done"))
attempt("s10", lambda: st.status("x", type="big"))
attempt("s11", lambda: manual.update(state="nope"))
attempt("s12", lambda: st.toast("x", icon="notanicon"))
"""


def test_status_elements_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, STATUS_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, STATUS_SCRIPT, [{}], tmp_path)

    assert all(len(run) > 25 for run in expected)
    assert_same_runs(actual, expected)


CHAT_SCRIPT = """\
import numpy as np

import {module} as st

st.session_state.setdefault("history", [])
for role, text in st.session_state.history:
    with st.chat_message(role):
        st.text(text)
with st.chat_message("assistant"):
    st.text("How can I help?")
st.chat_message("🦜").text("parrot")
st.chat_message("bot", avatar=":material/smart_toy:", width="content").text("icon")
st.chat_message("pixel", avatar=np.zeros((4, 4, 3), dtype=np.uint8)).text("image")
with st.sidebar:
    st.chat_input("In the sidebar", key="side")
with st.container():
    attached = st.chat_input(
        "With files",
        key="files",
        accept_file="multiple",
        file_type=["txt"],
        max_chars=50,
        submit_mode="disable",
        height=100,
    )
    if attached:
        st.text(repr((attached.text, [(f.name, f.read()) for f in attached.files])))
        st.text(repr(dict(attached)))
if "preset" not in st.session_state:
    st.session_state.preset = True
    st.session_state.main = "preset message"


def submitted():
    st.session_state.history.append(("assistant", "callback"))


prompt = st.chat_input("Say something", key="main", on_submit=submitted)
if prompt:
    st.session_state.history.append(("user", prompt))
    st.text(f"you said {{prompt}}")


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


def chat_in_form():
    with st.form("f"):
        st.chat_input("In a form")
        st.form_submit_button()


attempt("c1", lambda: st.chat_input("x", accept_file="yes", key="c1"))
attempt("c2", lambda: st.chat_input("x", submit_mode="later", key="c2"))
attempt("c3", lambda: st.chat_input("x", max_upload_size=0, key="c3"))
attempt("c4", lambda: st.chat_input("x", audio_sample_rate=123, key="c4"))
attempt("c5", chat_in_form)
attempt("c6", lambda: st.chat_message(None))
attempt("c7", lambda: st.chat_message("x", avatar="not an image"))
attempt("c8", lambda: st.chat_message("x", avatar=":material/not_an_icon:"))
attempt("c9", lambda: st.chat_input("x", width="content", key="c9"))
"""


def chat_flow(module: str, command: list[str], tmp_path) -> list:
    """What the browser sees as messages are sent to chat inputs, one with a
    file; session and file IDs are replaced by names."""
    app = tmp_path / "app.py"
    app.write_text(CHAT_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()

    async def next_of(ws, kind: str):
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            if message.WhichOneof("type") == kind:
                return message

    def chat_input_id(run: list, placeholder: str) -> str:
        for _, delta in run:
            element = delta.new_element
            if (
                element.WhichOneof("type") == "chat_input"
                and element.chat_input.placeholder == placeholder
            ):
                return element.chat_input.id
        raise AssertionError(f"no chat input {placeholder!r}")

    async def send(ws, widget_id: str = "", text: str = "", files=()) -> None:
        message = BackMsg()
        message.rerun_script.SetInParent()
        if widget_id:
            state = message.rerun_script.widget_states.widgets.add()
            state.id = widget_id
            state.chat_input_value.data = text
            for urls, name, size in files:
                info = (
                    state.chat_input_value.file_uploader_state.uploaded_file_info.add()
                )
                info.name = name
                info.size = size
                info.file_id = urls.file_id
                info.file_urls.CopyFrom(urls)
        await ws.send(message.SerializeToString())

    async def flow() -> list:
        results = []
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/_stcore/health"
        ) as health:
            cookie = health.headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            await send(ws)
            session_id = (
                await next_of(ws, "new_session")
            ).new_session.initialize.session_id
            run = await receive_run(ws)
            replacements = {session_id: "<session>"}

            def described(run: list) -> list:
                texts = []
                for path, delta in run:
                    text = str(delta)
                    for real, name in replacements.items():
                        text = text.replace(real, name)
                    texts.append((path, text))
                return texts

            results.append(described(run))
            main = chat_input_id(run, "Say something")
            files = chat_input_id(run, "With files")
            # A message, then a run without one.
            await send(ws, main, "hello")
            results.append(described(await receive_run(ws)))
            await send(ws)
            results.append(described(await receive_run(ws)))

            # A message with a file, uploaded as the browser does.
            request = BackMsg()
            request.file_urls_request.request_id = "urls"
            request.file_urls_request.session_id = session_id
            request.file_urls_request.file_names.append("notes.txt")
            await ws.send(request.SerializeToString())
            response = (await next_of(ws, "file_urls_response")).file_urls_response
            urls = response.file_urls[0]
            replacements[urls.file_id] = "<file>"
            body, content_type = multipart([("file", "notes.txt", b"some notes")])
            upload = urllib.request.Request(
                f"http://127.0.0.1:{port}{urls.upload_url}", data=body, method="PUT"
            )
            upload.add_header("Content-Type", content_type)
            upload.add_header("Cookie", f"_streamlit_xsrf={cookie}")
            upload.add_header("X-Xsrftoken", cookie)
            with urllib.request.urlopen(upload) as uploaded:
                results.append(uploaded.status)
            await send(ws, files, "see file", [(urls, "notes.txt", 10)])
            results.append(described(await receive_run(ws)))
            # The message took the file: the same message finds none.
            await send(ws, files, "again", [(urls, "notes.txt", 10)])
            results.append(described(await receive_run(ws)))
        return results

    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(flow())


REPLAYED_EVENTS_SCRIPT = """\
import {module} as st


@st.fragment(key="charts")
def charts():
    st.session_state.chart_runs = st.session_state.get("chart_runs", 0) + 1
    st.text(f"chart runs {{st.session_state.chart_runs}}")


charts()


def refresh_charts():
    st.rerun(scope="charts")


def submitted():
    # Returns normally, so the whole app reruns with the event replayed.
    st.session_state.submits = st.session_state.get("submits", 0) + 1


st.button("Refresh", on_click=refresh_charts)
message = st.chat_input("Say", accept_file=True, on_submit=submitted)
if message is None:
    st.text("no message")
else:
    st.text(f"text={{message.text!r}} files={{[(f.name, f.size) for f in message.files]}}")
st.text(f"submits {{st.session_state.get('submits')}}")
"""


def replayed_events_flow(module: str, command: list[str], tmp_path) -> list:
    """What the browser sees when one interaction both reruns a fragment and
    has a callback that returns: the whole app reruns with the event
    replayed, and a chat message keeps the file it came with, whose record
    reading it took from the session."""
    app = tmp_path / "app.py"
    app.write_text(REPLAYED_EVENTS_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()

    async def next_of(ws, kind: str):
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            if message.WhichOneof("type") == kind:
                return message

    def widget_id(run: list, kind: str) -> str:
        for _, delta in run:
            element = delta.new_element
            if element.WhichOneof("type") == kind:
                return getattr(element, kind).id
        raise AssertionError(f"no {kind}")

    async def flow() -> list:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/_stcore/health"
        ) as health:
            cookie = health.headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=f"http://127.0.0.1:{port}"
        ) as ws:
            start = BackMsg()
            start.rerun_script.SetInParent()
            await ws.send(start.SerializeToString())
            session_id = (
                await next_of(ws, "new_session")
            ).new_session.initialize.session_id
            first = await receive_run(ws)
            button = widget_id(first, "button")
            chat = widget_id(first, "chat_input")

            # A file, uploaded as the browser uploads one.
            request = BackMsg()
            request.file_urls_request.request_id = "urls"
            request.file_urls_request.session_id = session_id
            request.file_urls_request.file_names.append("notes.txt")
            await ws.send(request.SerializeToString())
            urls = (
                await next_of(ws, "file_urls_response")
            ).file_urls_response.file_urls[0]
            body, content_type = multipart([("file", "notes.txt", b"some notes")])
            upload = urllib.request.Request(
                f"http://127.0.0.1:{port}{urls.upload_url}", data=body, method="PUT"
            )
            upload.add_header("Content-Type", content_type)
            upload.add_header("Cookie", f"_streamlit_xsrf={cookie}")
            upload.add_header("X-Xsrftoken", cookie)
            urllib.request.urlopen(upload)

            # One interaction with both: the click reruns the fragment, and
            # the message's callback returns.
            message = BackMsg()
            message.rerun_script.SetInParent()
            state = message.rerun_script.widget_states.widgets.add()
            state.id = button
            state.trigger_value = True
            state = message.rerun_script.widget_states.widgets.add()
            state.id = chat
            state.chat_input_value.data = "see file"
            info = state.chat_input_value.file_uploader_state.uploaded_file_info.add()
            info.name = "notes.txt"
            info.size = 10
            info.file_id = urls.file_id
            info.file_urls.CopyFrom(urls)
            await ws.send(message.SerializeToString())

            texts = []
            deadline = asyncio.get_running_loop().time() + 20
            while len(texts) < 3:
                left = deadline - asyncio.get_running_loop().time()
                if left <= 0:
                    break
                forward = ForwardMsg()
                forward.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=left))
                if forward.WhichOneof("type") != "delta":
                    continue
                delta = forward.delta
                if delta.WhichOneof("type") != "new_element":
                    continue
                if delta.new_element.WhichOneof("type") == "text":
                    texts.append(delta.new_element.text.body)
            return texts

    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(flow())


def test_replayed_events_match_streamlit(tmp_path):
    expected = replayed_events_flow("streamlit", STREAMLIT, tmp_path)
    actual = replayed_events_flow("blitnoi", BLITNOI, tmp_path)

    # The replayed message keeps the file it came with.
    assert "files=[('notes.txt', 10)]" in " ".join(expected)
    assert actual == expected


def test_chat_elements_match_streamlit(tmp_path):
    expected = chat_flow("streamlit", STREAMLIT, tmp_path)
    actual = chat_flow("blitnoi", BLITNOI, tmp_path)

    assert len(actual) == len(expected)
    for number, (got, want) in enumerate(zip(actual, expected, strict=True)):
        assert got == want, f"step {number} differs"


PAGE_SCRIPT = """\
import numpy as np
from PIL import Image

import {module} as st

st.text(repr(st.query_params.to_dict()))
st.text(repr(st.query_params.get_all("b")))
st.text(repr(list(st.query_params)))
st.text(str(len(st.query_params)))
st.text(repr(st.query_params.get("missing", "default")))
st.text(str(st.query_params))
if st.button("set"):
    st.query_params["x"] = "1"
    st.query_params.tags = ["a", 2]
    st.query_params.update({{"y": 2}}, z="3")
if st.button("delete"):
    del st.query_params["x"]
    del st.query_params.tags
if st.button("from dict"):
    st.query_params.from_dict([("p", "q"), ("r", ["s", "t"])])
if st.button("clear"):
    st.query_params.clear()
st.logo("🦜", size="LARGE", link="https://example.com", icon_image=":material/home:")
st.logo(
    np.zeros((4, 4, 3), dtype=np.uint8),
    icon_image=Image.new("RGB", (2, 2), "white"),
)
st.logo("🦜", size=48, icon_size="Small")
st.logo(":material/home:", size="small", icon_size=np.int64(20))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


def set_item(key, value):
    st.query_params[key] = value


attempt("q1", lambda: st.query_params["missing"])
attempt("q2", lambda: st.query_params.missing)
attempt("q3", lambda: set_item("d", {{"k": "v"}}))
attempt("q4", lambda: set_item("Embed", "true"))
attempt("q5", lambda: st.query_params["embed"])
attempt("q6", lambda: st.query_params.from_dict({{"ok": "1", "bad": {{"x": 1}}}}))
attempt("q7", lambda: delattr(st.query_params, "nothere"))
attempt("l1", lambda: st.logo("not an image"))
attempt("l2", lambda: st.logo("🦜", link="ftp://example.com"))
attempt("l3", lambda: st.logo("🦜", size="huge"))
attempt("l4", lambda: st.logo("🦜", icon_image="not an image"))
attempt("l5", lambda: st.logo(":material/not_an_icon:"))
attempt("l6", lambda: st.logo("🦜", size=0))
attempt("l7", lambda: st.logo("🦜", size=2.5))
attempt("l8", lambda: st.logo("🦜", icon_size="huge"))
attempt("l9", lambda: st.logo("🦜", size=True))
attempt("l10", lambda: st.logo("🦜", icon_size=2**32))
st.text(repr(st.query_params.to_dict()))
"""


def page_flow(module: str, command: list[str], tmp_path) -> list:
    """The page, and the query strings and logos the browser gets, as it
    clicks buttons that change the query parameters. As the browser does,
    each rerun sends the query string of its URL, which follows the
    server's changes."""
    app = tmp_path / "app.py"
    app.write_text(PAGE_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()

    async def run(ws, query_string: str, click: str = "", ids=None):
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        rerun.rerun_script.query_string = query_string
        if click:
            state = rerun.rerun_script.widget_states.widgets.add()
            state.id = ids[click]
            state.trigger_value = True
        await ws.send(rerun.SerializeToString())
        deltas, messages = {}, []
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            kind = message.WhichOneof("type")
            if kind == "new_session":
                deltas = {}
            elif kind == "delta":
                deltas[tuple(message.metadata.delta_path)] = message.delta
            elif kind in {"page_info_changed", "logo"}:
                messages.append(
                    (
                        kind,
                        str(getattr(message, kind)),
                        message.metadata.active_script_hash,
                    )
                )
            elif (
                kind == "script_finished"
                and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
            ):
                return sorted(deltas.items()), messages

    async def flow() -> list:
        results = []
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            query_string = "a=1&b=2&b=3&embed=true&e="
            ids: dict[str, str] = {}
            for step in ("", "set", "delete", "from dict", "clear", "fresh"):
                click = step
                if step == "fresh":
                    click, query_string = "", "fresh=yes&fresh=again"
                page, messages = await run(ws, query_string, click, ids)
                for _, delta in page:
                    if delta.new_element.WhichOneof("type") == "button":
                        button = delta.new_element.button
                        ids[button.label] = button.id
                for kind, text, _ in messages:
                    if kind == "page_info_changed":
                        query_string = text.split('"')[1] if '"' in text else ""
                results.append((page, messages))
        return results

    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(flow())


def test_query_params_and_logo_match_streamlit(tmp_path):
    expected = page_flow("streamlit", STREAMLIT, tmp_path)
    actual = page_flow("blitnoi", BLITNOI, tmp_path)

    # Every click changes the query string.
    assert all(messages for _, messages in expected)
    assert len(actual) == len(expected)
    for number, ((page, messages), (want_page, want_messages)) in enumerate(
        zip(actual, expected, strict=True)
    ):
        assert messages == want_messages, f"step {number}: messages differ"
        assert_same_runs([page], [want_page])


DECK_CHARTS_SCRIPT = """\
import graphviz
import pandas as pd
import pydeck as pdk

import {module} as st

st.graphviz_chart("digraph {{ a -> b }}")
graph = graphviz.Digraph(engine="neato")
graph.edge("x", "y")
st.graphviz_chart(graph, width="stretch", height=300)
st.graphviz_chart(graphviz.Source("graph {{ c -- d }}"), use_container_width=True)
st.write(graph)
df = pd.DataFrame(
    {{
        "lat": [37.76, 37.77, 37.78],
        "lon": [-122.4, -122.41, -122.42],
        "size": [10.0, 20.0, 30.0],
        "color": ["#ff0000", "#00ff0080", "#00f"],
    }}
)
st.map(df)
st.map(df, size="size", color="color", zoom=10, height=300)
st.map(df, color=(0.5, 0.2, 1.0), size=5, width=400)
st.map()
st.map(pd.DataFrame({{"LATITUDE": [1.0, 3.5], "LONGITUDE": [2.0, 2.5]}}))
st.map(df, latitude="lon", longitude="lat", use_container_width=True)


def make_deck():
    layer = pdk.Layer(
        "ScatterplotLayer",
        data=df,
        get_position="[lon, lat]",
        get_radius=100,
        pickable=True,
        id="points",
    )
    view = pdk.ViewState(latitude=37.76, longitude=-122.4, zoom=11)
    return pdk.Deck(layers=[layer], initial_view_state=view, tooltip={{"text": "{{lat}}"}})


st.pydeck_chart(make_deck())
st.pydeck_chart()
selection = st.pydeck_chart(
    make_deck(), on_select="rerun", key="deck", selection_mode="multi-object"
)
st.text(repr(selection))
st.text(repr(selection.selection.indices))
st.write(make_deck())


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("g1", lambda: st.graphviz_chart(42))
attempt("g2", lambda: st.graphviz_chart("graph {{}}", width="wide"))
attempt("m1", lambda: st.map(pd.DataFrame({{"x": [1.0]}})))
attempt("m2", lambda: st.map(pd.DataFrame({{"lat": [None, 1.0], "lon": [1.0, 2.0]}})))
attempt("m3", lambda: st.map(df, color="size"))
attempt("m4", lambda: st.map(df, width="content"))
attempt("m5", lambda: st.map(df, color="notacolor"))
attempt("m6", lambda: st.map(df, height="content"))
attempt("p1", lambda: st.pydeck_chart(make_deck(), on_select="maybe"))
attempt(
    "p2",
    lambda: st.pydeck_chart(
        make_deck(), on_select="rerun", selection_mode=["single-object"], key="p2"
    ),
)
attempt(
    "p3",
    lambda: st.pydeck_chart(make_deck(), on_select="rerun", selection_mode="all", key="p3"),
)
attempt("p4", lambda: st.pydeck_chart(make_deck(), height="content"))
"""


CONFIG_TOML = """\
[theme]
base = "dark"
primaryColor = "#ff4b4b"
font = "Inter:https://fonts.googleapis.com/css2?family=Inter"
headingFontSizes = ["2rem", "1.5rem"]
headingFontWeights = [700, 600]
baseRadius = "small"
showWidgetBorder = true
chartCategoricalColors = ["#000000", "#ffffff"]
chartSequentialColors = ["#000000", "#ffffff"]
fontFaces = [{ family = "Custom", url = "https://example.com/font.woff2", weight = 400 }]

[theme.sidebar]
backgroundColor = "#eeeeee"

[theme.dark]
primaryColor = "#00ffff"

[theme.light.sidebar]
textColor = "#111111"

[client]
toolbarMode = "viewer"
showErrorDetails = "type"
showSidebarNavigation = false
disableDataExport = true
showErrorLinks = "false"

[browser]
gatherUsageStats = false

[server]
maxUploadSize = 50
allowRunOnSave = false
notAnOption = 1
cookieSecret = "env:BLITNOI_TEST_SECRET"

[ui]
hideTopBar = true
"""

CONFIG_SCRIPT = """\
import pandas as pd

import {module} as st

st.set_page_config(
    page_title="Config test",
    page_icon="🦜",
    layout="wide",
    initial_sidebar_state=300,
    menu_items={{
        "Get Help": "https://example.com/help",
        " report a bug ": None,
        "About": "  # About\\n  text",
    }},
)
st.set_page_config(page_icon=":material/home:", initial_sidebar_state="collapsed")
st.set_page_config(menu_items={{}})
for key in [
    "client.toolbarMode",
    "client.showErrorDetails",
    "client.showSidebarNavigation",
    "server.maxUploadSize",
    "server.enableXsrfProtection",
    "theme.base",
    "theme.primaryColor",
    "theme.textColor",
    "theme.linkColor",
    "theme.sidebar.backgroundColor",
    "theme.headingFontWeights",
    "server.cookieSecret",
    "runner.magicEnabled",
]:
    st.text(f"{{key}} = {{st.get_option(key)!r}}")
st.file_uploader("Upload")
st.chat_input("Say")
st.map(pd.DataFrame({{"lat": [1.0], "lon": [2.0]}}))
if st.button("developer"):
    st.set_option("client.toolbarMode", "developer")
    st.set_option("client.showErrorDetails", "stacktrace")


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("o1", lambda: st.set_option("server.port", 1))
attempt("o2", lambda: st.set_option("not.anOption", 1))
attempt("o3", lambda: st.get_option("not.anOption"))
attempt("c1", lambda: st.set_page_config(layout="huge"))
attempt("c2", lambda: st.set_page_config(initial_sidebar_state=0))
attempt("c3", lambda: st.set_page_config(initial_sidebar_state="open"))
attempt("c4", lambda: st.set_page_config(menu_items={{"Donate": "https://x.com"}}))
attempt("c5", lambda: st.set_page_config(menu_items={{"Get help": "not a url"}}))
raise ValueError("boom")
"""


def config_flow(module: str, command: list[str], tmp_path) -> list:
    """What browsers get with an app configured by a config.toml file,
    environment variables and a flag: the client options and the theme of
    each run, the page configs, and the page; the script changes client
    options on the second run."""
    app = tmp_path / "app.py"
    app.write_text(CONFIG_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()

    async def run(ws, click: str = "", ids=None):
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        if click:
            state = rerun.rerun_script.widget_states.widgets.add()
            state.id = ids[click]
            state.trigger_value = True
        await ws.send(rerun.SerializeToString())
        settings, page_configs, deltas = None, [], {}
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            kind = message.WhichOneof("type")
            if kind == "new_session":
                new_session = message.new_session
                settings = (
                    str(new_session.config),
                    new_session.HasField("custom_theme"),
                    str(new_session.custom_theme),
                )
                deltas = {}
            elif kind == "delta":
                deltas[tuple(message.metadata.delta_path)] = message.delta
            elif kind == "page_config_changed":
                page_configs.append(
                    (message.page_config_changed, message.metadata.active_script_hash)
                )
            elif (
                kind == "script_finished"
                and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
            ):
                return settings, page_configs, sorted(deltas.items())

    async def flow() -> list:
        results = []
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            ids: dict[str, str] = {}
            # The page config the browser applies, from one run to the next:
            # Streamlit sends each st.set_page_config, Blitnoï's session
            # protocol the config they add up to when it changes (S-11).
            applied, page = None, ""
            for click in ("", "developer", ""):
                result = await run(ws, click, ids)
                for config, script_hash in result[1]:
                    applied = session_socket.applied_page_config(applied, config)
                    page = script_hash
                result = (result[0], (str(applied), page), result[2])
                for _, delta in result[2]:
                    if delta.new_element.WhichOneof("type") == "button":
                        ids[delta.new_element.button.label] = (
                            delta.new_element.button.id
                        )
                results.append(result)
        return results

    with server(
        [
            sys.executable,
            "-m",
            *command,
            str(app),
            "--server.port",
            str(port),
            "--theme.linkColor",
            "#00aa00",
        ],
        port,
    ):
        return asyncio.run(flow())


def assert_same_settings(actual: list, expected: list) -> None:
    """The client options and the theme each run of `config_flow` announces.
    Its second run sets client options: Blitnoï announces them from the next
    run, and so does Streamlit most often. But Streamlit makes a run's
    `new_session` on its event loop while the script already runs, and a
    loop that is late, on a busy machine, announces them in that very run."""
    assert expected[1][0] in (expected[0][0], expected[2][0]), (
        "run 1: Streamlit announces neither the options before nor after"
    )
    for number, got in enumerate(actual):
        # Blitnoï's second run announces what the first did.
        want = expected[0 if number == 1 else number]
        assert got[0] == want[0], f"run {number}: client options or theme differ"
    assert len(actual) == len(expected)


def test_config_and_page_config_match_streamlit(tmp_path, monkeypatch):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(CONFIG_TOML, encoding="utf-8")
    # Environment variables win over config files, flags over both.
    monkeypatch.setenv("STREAMLIT_CLIENT_TOOLBAR_MODE", "minimal")
    monkeypatch.setenv("STREAMLIT_THEME_TEXT_COLOR", "#222222")
    monkeypatch.setenv("STREAMLIT_THEME_LINK_COLOR", "#0000ff")
    # New in 1.65.
    monkeypatch.setenv("STREAMLIT_THEME_DATAFRAME_HEADER_TEXT_COLOR", "#123456")
    monkeypatch.setenv("BLITNOI_TEST_SECRET", "s3cr3t")
    expected = config_flow("streamlit", STREAMLIT, tmp_path)
    actual = config_flow("blitnoi", BLITNOI, tmp_path)

    assert expected[0][0][1], "the app has a custom theme"
    assert_same_settings(actual, expected)
    for number, (got, want) in enumerate(zip(actual, expected, strict=True)):
        assert got[1] == want[1], f"run {number}: applied page configs differ"
        assert_same_runs([got[2]], [want[2]])


PADDING_TOML = """\
[theme]
paddingTop = "1rem"
paddingBottom = "0"

[theme.sidebar]
paddingTop = "16"

[theme.dark]
paddingBottom = "2.5REM"

[theme.light]
paddingTop = 0

[theme.dark.sidebar]
paddingBottom = "-1px"
"""


def test_theme_paddings_match_streamlit(tmp_path):
    """Streamlit 1.66's theme paddings (#17350) reach browsers as Streamlit's
    do: quoted values as they are, which the frontend checks, and an
    unquoted number left out with a warning (docs/specs/speci_issue_6336.md,
    §10)."""
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(PADDING_TOML, encoding="utf-8")
    expected = config_flow("streamlit", STREAMLIT, tmp_path)
    actual = config_flow("blitnoi", BLITNOI, tmp_path)

    theme = expected[0][0][2]
    assert 'padding_top: "1rem"' in theme
    assert 'padding_bottom: "-1px"' in theme
    assert_same_settings(actual, expected)


NAVIGATION_SCRIPT = """\
import {module} as st


def home():
    st.title("Home")
    st.text_input("Name", key="name")
    st.page_link("views/b.py", label="To B", icon="➡️")
    if st.button("Go to settings"):
        st.switch_page(settings_page)


def settings():
    st.text("Settings")
    st.fragment(lambda: st.text("in a fragment"))()


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


b_page = st.Page("views/b.py", title="Page B", icon="🅱️")
settings_page = st.Page(settings, title="Settings page", url_path="settings")
home_page = st.Page(home, title="Home", default=True)
attempt("n1", lambda: st.Page("missing.py"))
attempt("n2", lambda: st.navigation([]))
attempt("n3", lambda: st.navigation([home_page], position="left"))
attempt("n4", lambda: st.Page(home, visibility="shown"))
attempt("n5", lambda: st.Page("https://example.com"))
attempt("n6", lambda: st.navigation([st.Page(home, default=True), home_page]))
pg = st.navigation(
    {{
        "Main": [home_page, b_page],
        "More": [
            settings_page,
            st.Page("https://example.com", title="Example site"),
            st.Page(settings, title="Hidden", url_path="hidden", visibility="hidden"),
        ],
    }},
    expanded=2,
)
st.sidebar.text("shared")
st.page_link(b_page)
st.page_link("https://streamlit.io", label="Streamlit", query_params={{"a": [1, 2]}})
attempt("n7", lambda: st.page_link("nope.py"))
attempt("n8", lambda: st.switch_page("nope.py"))
attempt("n9", lambda: st.page_link("https://streamlit.io"))
pg.run()
attempt("n10", lambda: pg.run())
"""

PAGE_B_SCRIPT = """\
import {module} as st

st.header("B")
st.checkbox("Check B")
st.text(repr(st.session_state.get("name")))
"""

PAGES_DIR_SCRIPT = """\
import {module} as st

st.title("Main")
st.page_link("pages/second_page.py")
if st.button("go"):
    st.switch_page("pages/1_🎈_first.py")
"""


def pages_flow(
    module: str, command: list[str], tmp_path, files: dict[str, str], steps: list
) -> list:
    """What the browser gets as it moves between pages, by page hash or URL
    path, and clicks widgets: for each step, the new session's pages, the
    navigation and page-not-found messages, and the page, with the hash
    each delta carries."""
    for name, source in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(source.format(module=module), encoding="utf-8")
    app = tmp_path / "app.py"
    port = free_port()

    async def run(
        ws, step: dict, ids: dict, fragments: dict, navigation: list
    ) -> tuple:
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        rerun.rerun_script.page_script_hash = step.get("hash", "")
        rerun.rerun_script.page_name = step.get("name", "")
        if "click" in step:
            # A widget in a fragment reruns the fragment, as in the browser.
            rerun.rerun_script.fragment_id = fragments.get(step["click"], "")
            state = rerun.rerun_script.widget_states.widgets.add()
            state.id = ids[step["click"]]
            if step.get("kind") == "checkbox":
                state.bool_value = True
            else:
                state.trigger_value = True
        await ws.send(rerun.SerializeToString())
        session, messages, deltas = None, [], {}
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            kind = message.WhichOneof("type")
            if kind == "new_session":
                new_session = message.new_session
                session = (
                    new_session.page_script_hash,
                    [str(page) for page in new_session.app_pages],
                )
                messages, deltas = [], {}
            elif kind == "delta":
                deltas[tuple(message.metadata.delta_path)] = (
                    str(message.delta),
                    message.metadata.active_script_hash,
                )
            elif kind == "navigation":
                # The navigation the browser shows: Streamlit sends it at
                # each run that calls st.navigation, Blitnoï's session
                # protocol when it changes (S-11).
                navigation[:] = [
                    (
                        kind,
                        str(message.navigation),
                        message.metadata.active_script_hash,
                    )
                ]
            elif kind == "page_not_found":
                messages.append(
                    (
                        kind,
                        str(message.page_not_found),
                        message.metadata.active_script_hash,
                    )
                )
            elif (
                kind == "script_finished"
                and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
            ):
                return session, navigation + messages, sorted(deltas.items())

    async def flow() -> list:
        results = []
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            ids: dict[str, str] = {}
            fragments: dict[str, str] = {}
            navigation: list = []
            for step in steps:
                result = await run(ws, step, ids, fragments, navigation)
                for _, (text, _) in result[2]:
                    delta = Delta()
                    text_format.Parse(text, delta)
                    element = delta.new_element
                    kind = element.WhichOneof("type")
                    if kind in {"button", "checkbox"}:
                        widget = getattr(element, kind)
                        ids[widget.label] = widget.id
                        if delta.fragment_id:
                            fragments[widget.label] = delta.fragment_id
                results.append(result)
        return results

    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(flow())


def _page_hash(url_path: str) -> str:
    return hashlib.blake2b(url_path.encode(), digest_size=16).hexdigest()


def assert_same_pages(actual: list, expected: list) -> None:
    assert len(actual) == len(expected)
    for number, (got, want) in enumerate(zip(actual, expected, strict=True)):
        assert got[0] == want[0], f"step {number}: new session pages differ"
        assert got[1] == want[1], f"step {number}: navigation messages differ"
        assert len(got[2]) == len(want[2]), f"step {number}: page sizes differ"
        for got_delta, want_delta in zip(got[2], want[2], strict=True):
            assert got_delta == want_delta, f"step {number}: deltas differ"


def test_navigation_matches_streamlit(tmp_path):
    files = {"app.py": NAVIGATION_SCRIPT, "views/b.py": PAGE_B_SCRIPT}
    steps = [
        {},
        {"hash": _page_hash("b")},
        {"hash": _page_hash("b"), "click": "Check B", "kind": "checkbox"},
        {"name": "settings"},
        {"name": "nope"},
        {"hash": _page_hash("home")},
        {"hash": _page_hash("home"), "click": "Go to settings"},
        {"hash": _page_hash("settings")},
    ]
    expected = pages_flow("streamlit", STREAMLIT, tmp_path, files, steps)
    actual = pages_flow("blitnoi", BLITNOI, tmp_path, files, steps)

    assert expected[1][2], "page B has elements"
    assert_same_pages(actual, expected)


def test_pages_directory_matches_streamlit(tmp_path):
    files = {
        "app.py": PAGES_DIR_SCRIPT,
        "pages/1_🎈_first.py": 'import {module} as st\n\nst.text("first")\n',
        "pages/second_page.py": (
            'import {module} as st\n\nst.text("second")\nst.button("again")\n'
        ),
        "pages/.hidden.py": "",
    }
    steps = [
        {},
        {"click": "go"},
        {"name": "second_page"},
        {"hash": _page_hash("app")},
        {"hash": _page_hash("first")},
    ]
    expected = pages_flow("streamlit", STREAMLIT, tmp_path, files, steps)
    actual = pages_flow("blitnoi", BLITNOI, tmp_path, files, steps)

    assert_same_pages(actual, expected)


FRAGMENT_SWITCH_SCRIPT = """\
import {module} as st

if st.checkbox("Show sidebar"):
    st.sidebar.text("Sidebar content")


def one():
    @st.fragment
    def inside():
        st.button("Switch from fragment", on_click=lambda: st.switch_page(two_page))

    inside()
    st.button("Switch from script", on_click=lambda: st.switch_page(two_page))


def two():
    st.text("Two")


one_page = st.Page(one, title="One", default=True)
two_page = st.Page(two, title="Two")
st.navigation([one_page, two_page]).run()
"""


def test_switching_pages_from_a_fragment_keeps_other_widgets(tmp_path):
    """As in Streamlit, a fragment's callback that switches pages keeps the
    values of the widgets outside the fragment, which a callback outside
    fragments does not."""
    files = {"app.py": FRAGMENT_SWITCH_SCRIPT}
    one = _page_hash("one")
    steps = [
        {},
        {"hash": one, "click": "Show sidebar", "kind": "checkbox"},
        {"hash": one, "click": "Switch from fragment"},
        {"hash": one},
        {"hash": one, "click": "Show sidebar", "kind": "checkbox"},
        {"hash": one, "click": "Switch from script"},
    ]
    expected = pages_flow("streamlit", STREAMLIT, tmp_path, files, steps)
    actual = pages_flow("blitnoi", BLITNOI, tmp_path, files, steps)

    assert "Sidebar content" in str(expected[2][2]), "the box stays checked"
    assert "Sidebar content" not in str(expected[5][2]), "the box is cleared"
    assert_same_pages(actual, expected)


SECRETS_TOML = """\
token = "abc"
number = 42
ratio = 0.5
flag = true
[db]
user = "admin"
password = "secret"
[db.options]
timeout = 3
"""

SECRETS_SCRIPT = """\
import os

import {module} as st

st.text(repr(st.secrets))
st.text(repr(st.secrets["db"]))
st.text(st.secrets.db.user)
st.text(repr(st.secrets.db.options))
st.text(repr(st.secrets.to_dict()))
st.text(repr(sorted(st.secrets.keys())))
st.text(repr(len(st.secrets)))
st.text(repr(("token" in st.secrets, st.secrets.has_key("nope"))))
st.text(repr([os.environ.get(key) for key in ("token", "number", "ratio", "flag", "db")]))
st.text(repr(st.secrets.db.to_dict()))
st.write(st.secrets)
st.write(st.secrets.db)
st.latex(r"e^{{i\\pi}} + 1 = 0")
st.latex("x^2", help="A square", width="content")
st.divider()
st.divider(width=300)
st.divider(gap="XSmall")
st.divider(gap=None, width=200)
st.divider(gap=20)
st.badge("New")
st.badge("Hot [beta]", icon="🔥", color="red", help="Hot")
st.badge("Star", icon=":material/star:", color="primary", width=100)


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


def assign():
    st.secrets["x"] = 1


def assign_attribute():
    st.secrets.db.user = "root"


attempt("s1", lambda: st.secrets["missing"])
attempt("s2", lambda: st.secrets.missing)
attempt("s3", lambda: st.secrets.db["missing"])
attempt("s4", lambda: st.secrets.db.missing)
attempt("s5", assign)
attempt("s6", assign_attribute)
attempt("t1", lambda: st.divider(width="content"))
attempt("t2", lambda: st.latex("x", width="wide"))
attempt("t3", lambda: st.badge("x", icon="not an icon"))
attempt("t4", lambda: st.divider(gap="huge"))
attempt("t5", lambda: st.divider(gap=-1))
attempt("t6", lambda: st.divider(gap=True))
attempt("t7", lambda: st.divider(gap=2**32))
"""

NO_SECRETS_SCRIPT = """\
import {module} as st


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s" % (label, type(error).__name__))


attempt("n1", lambda: st.secrets["token"])
attempt("n2", lambda: st.secrets.token)
st.text(repr("token" in st.secrets if False else None))
"""


def test_secrets_and_text_commands_match_streamlit(tmp_path):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "secrets.toml").write_text(
        SECRETS_TOML, encoding="utf-8"
    )
    expected = runs("streamlit", STREAMLIT, SECRETS_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, SECRETS_SCRIPT, [{}], tmp_path)

    assert all(len(run) == 35 for run in expected)
    assert_same_runs(actual, expected)


def test_missing_secrets_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, NO_SECRETS_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, NO_SECRETS_SCRIPT, [], tmp_path)

    assert_same_runs(actual, expected)


MORE_WIDGETS_SCRIPT = """\
import datetime as dt

import {module} as st

st.session_state.setdefault("rating", 2)
st.session_state.setdefault("page", 5)
st.link_button("Docs", "https://streamlit.io")
st.link_button(
    "Docs icon",
    "https://streamlit.io",
    icon="📚",
    type="primary",
    help="Read",
    width="stretch",
    wrap=False,
)
clicked = st.link_button("Tracked", "https://example.com", on_click="rerun", key="tracked")
st.text(f"tracked: {{clicked}}")
st.link_button("Shortcut", "https://example.com", shortcut="ctrl+k", icon_position="right")
choice = st.menu_button(
    "Actions", ["Copy", "Paste", "Delete"], icon=":material/menu:", help="Pick"
)
st.text(f"menu: {{choice!r}}")
st.text(f"stars: {{st.feedback('stars', key='rating')!r}}")
st.text(f"thumbs: {{st.feedback(default=1)!r}}")
st.text(f"faces: {{st.feedback('faces', disabled=True)!r}}")
st.text(f"page: {{st.pagination(12, default=3, max_visible_pages=5, key='page')!r}}")
st.text(f"first page: {{st.pagination(3)!r}}")
when = st.datetime_input(
    "When",
    dt.datetime(2024, 5, 17, 13, 45, 30),
    min_value=dt.datetime(2024, 1, 1),
    max_value="2024-12-31 18:00",
    step=dt.timedelta(minutes=30),
    format="DD.MM.YYYY",
    key="when",
)
st.text(f"when: {{when!r}}")
precise = st.datetime_input(
    "Precise", dt.datetime(2024, 5, 17, 13, 45, 30, 999), step=30, key="precise"
)
st.text(f"precise: {{precise!r}}")
st.text(repr(st.datetime_input("Ninety", "2024-05-17 13:45:10", step=dt.timedelta(seconds=90))))
st.text(repr(st.datetime_input("Empty", value=None)))
st.text(repr(st.datetime_input("Date only", dt.date(2020, 2, 29), help="A day")))
st.text(repr(st.datetime_input("Time only", dt.time(9, 5), label_visibility="hidden")))
st.text(repr(st.audio_input("Record", sample_rate=44100, help="Speak")))
st.text(repr(st.audio_input("", sample_rate=None, help="Hidden help")))
st.text(repr(st.camera_input("Photo", resolution="720p", label_visibility="collapsed")))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("w1", lambda: st.link_button("x", "u", type="big"))
attempt("w2", lambda: st.link_button("x", "u", icon_position="top"))
attempt("w3", lambda: st.menu_button("m", []))
attempt("w4", lambda: st.menu_button("m", [1, 2], format_func=lambda v: "same"))
attempt("w5", lambda: st.feedback("hearts"))
attempt("w6", lambda: st.feedback("thumbs", default=2))
attempt("w7", lambda: st.pagination(0))
attempt("w8", lambda: st.pagination(5, default="2"))
attempt("w9", lambda: st.pagination(5, default=9))
attempt("w10", lambda: st.pagination(5, max_visible_pages=-1))
attempt(
    "w11",
    lambda: st.datetime_input(
        "d1", dt.datetime(2024, 1, 1), min_value=dt.datetime(2024, 2, 1)
    ),
)
attempt("w12", lambda: st.datetime_input("d2", dt.datetime(2024, 1, 1), step=30))
attempt("w13", lambda: st.datetime_input("d3", dt.datetime(2024, 1, 1), step="x"))
attempt("w14", lambda: st.datetime_input("d4", dt.datetime(2024, 1, 1), format="YY"))
attempt("w15", lambda: st.datetime_input("d5", "not a date"))
attempt("w16", lambda: st.audio_input("a", sample_rate=1234))
attempt("w19", lambda: st.datetime_input("d7", dt.datetime(2024, 1, 1), step=0))
attempt("w20", lambda: st.datetime_input("d8", "not a date", step=True))
attempt("w17", lambda: st.camera_input("c", resolution="4k"))
attempt(
    "w18",
    lambda: st.datetime_input(
        "d6", None, min_value=dt.datetime(2025, 1, 1), max_value=dt.datetime(2024, 1, 1)
    ),
)
"""

MORE_WIDGETS_INTERACTIONS = [
    {
        "Tracked": lambda state: setattr(state, "trigger_value", True),
        "Actions": lambda state: setattr(state.string_trigger_value, "data", "Paste"),
        "When": lambda state: state.string_array_value.data.append("2024-06-01T08:30"),
        "Precise": lambda state: state.string_array_value.data.append(
            "2024-06-01T08:30:15"
        ),
    },
    {},
]


def test_more_widgets_match_streamlit(tmp_path):
    expected = runs(
        "streamlit", STREAMLIT, MORE_WIDGETS_SCRIPT, MORE_WIDGETS_INTERACTIONS, tmp_path
    )
    actual = runs(
        "blitnoi", BLITNOI, MORE_WIDGETS_SCRIPT, MORE_WIDGETS_INTERACTIONS, tmp_path
    )

    assert all(len(run) > 40 for run in expected)
    assert_same_runs(actual, expected)


SELECTIONS_SCRIPT = """\
import pandas as pd

import {module} as st

df = pd.DataFrame(
    {{"name": ["a", "b", "c"], "score": [1.5, 2.0, 3.25], "done": [True, False, True]}}
)
st.dataframe(
    df,
    column_config={{
        "score": st.column_config.NumberColumn("Score", format="%.1f", min_value=0),
        "done": st.column_config.CheckboxColumn(help="Done?"),
        "name": st.column_config.TextColumn(max_chars=5, pinned=True),
    }},
)
st.text(repr(st.dataframe(df, on_select="rerun", key="rows")))
st.text(
    repr(
        st.dataframe(
            df,
            on_select="rerun",
            selection_mode=["single-cell", "multi-column"],
            key="cells",
        )
    )
)
st.text(
    repr(
        st.dataframe(
            df,
            on_select="rerun",
            selection_mode="single-row-required",
            selection_default={{"selection": {{"rows": [2, 9]}}}},
            key="required",
        )
    )
)
st.dataframe(df, on_select=lambda: None, hide_index=False, key="callback")
st.dataframe(
    df,
    column_config={{"name": st.column_config.ButtonColumn("Go", key="go", type="primary")}},
    key="buttons",
)
st.text(repr(st.session_state.get("go")))
if "preset" not in st.session_state:
    st.session_state.preset = {{"selection": {{"rows": [1, 2], "columns": ["x"]}}}}
st.text(repr(st.dataframe(df, on_select="rerun", selection_mode="single-row", key="preset")))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("d1", lambda: st.dataframe(df, on_select="rerun", selection_mode="bad"))
attempt(
    "d2",
    lambda: st.dataframe(
        df, on_select="rerun", selection_mode=["single-row", "multi-row"]
    ),
)
attempt(
    "d3",
    lambda: st.dataframe(
        df, on_select="rerun", selection_mode=["single-column", "multi-column"]
    ),
)
attempt("d4", lambda: st.column_config.ButtonColumn("x", on_click=print))
attempt("d5", lambda: st.dataframe(df, selection_default={{"selection": {{}}}}))
attempt("d6", lambda: st.dataframe(df, on_select="later"))
attempt("d7", lambda: st.column_config.ProgressColumn(color="nope"))
"""

SELECTIONS_INTERACTIONS = [
    {
        "key:rows": lambda state: setattr(
            state,
            "string_value",
            '{"selection": {"rows": [0, 2], "columns": [], "cells": []}}',
        ),
        "key:cells": lambda state: setattr(
            state,
            "string_value",
            '{"selection": {"rows": [], "columns": ["score"], "cells": [[1, "name"]]}}',
        ),
        "key:go": lambda state: setattr(
            state.string_trigger_value, "data", '{"row": 1, "label": "b"}'
        ),
    },
    {},
]


def test_dataframe_selections_match_streamlit(tmp_path):
    expected = runs(
        "streamlit", STREAMLIT, SELECTIONS_SCRIPT, SELECTIONS_INTERACTIONS, tmp_path
    )
    actual = runs(
        "blitnoi", BLITNOI, SELECTIONS_SCRIPT, SELECTIONS_INTERACTIONS, tmp_path
    )

    assert all(len(run) > 15 for run in expected)
    assert_same_runs(actual, expected)


DATA_EDITOR_SCRIPT = """\
import pandas as pd

import {module} as st

df = pd.DataFrame({{"name": ["a", "b", "c"], "score": [1, 2, 3], "ok": [True, False, True]}})
edited = st.data_editor(
    df,
    key="editor",
    num_rows="dynamic",
    column_config={{"score": st.column_config.NumberColumn(min_value=0), "ok": "OK?"}},
)
st.text(repr(edited))
st.text(repr(st.data_editor(df, disabled=["name"], hide_index=True, key="fixed")))
st.text(repr(st.data_editor([1, 2, 3], key="values")))
st.text(repr(st.data_editor({{"x": [1, 2], "y": ["p", "q"]}}, key="mapping", num_rows="add")))
st.text(
    repr(
        st.data_editor(
            pd.DataFrame({{"v": [1.5]}}, index=["r1"]), key="indexed", num_rows="dynamic"
        )
    )
)
st.data_editor(df, disabled=True, column_order=["score", "name"], num_rows="delete")
st.data_editor(df.style.highlight_max(axis=0, subset=["score"]), key="styled")
st.text(repr(st.session_state.get("editor")))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


attempt("e1", lambda: st.data_editor(pd.DataFrame([[1, 2]], columns=["a", "a"])))
attempt("e2", lambda: st.data_editor(pd.DataFrame({{"_index": [1]}})))
attempt(
    "e3",
    lambda: st.data_editor(df, column_config={{"name": st.column_config.DateColumn()}}),
)
attempt(
    "e4",
    lambda: st.data_editor(
        pd.DataFrame({{"v": [1]}}, index=pd.MultiIndex.from_tuples([("a", 1)]))
    ),
)
attempt("e5", lambda: st.data_editor(object()))
"""

DATA_EDITOR_INTERACTIONS = [
    {
        "key:editor": lambda state: setattr(
            state,
            "string_value",
            '{"edited_rows": {"0": {"score": 10}}, '
            '"added_rows": [{"name": "d", "score": 4}], "deleted_rows": [1]}',
        ),
        "key:mapping": lambda state: setattr(
            state, "string_value", '{"edited_rows": {"1": {"y": "z"}}}'
        ),
        "key:indexed": lambda state: setattr(
            state, "string_value", '{"added_rows": [{"_index": "r2", "v": 2.5}]}'
        ),
    },
    {},
]


def test_data_editor_matches_streamlit(tmp_path):
    expected = runs(
        "streamlit", STREAMLIT, DATA_EDITOR_SCRIPT, DATA_EDITOR_INTERACTIONS, tmp_path
    )
    actual = runs(
        "blitnoi", BLITNOI, DATA_EDITOR_SCRIPT, DATA_EDITOR_INTERACTIONS, tmp_path
    )

    assert all(len(run) > 14 for run in expected)
    assert_same_runs(actual, expected)


@pytest.mark.parametrize("bulk_additions", [False, True])
def test_data_editor_numeric_paste_matches_streamlit(tmp_path, bulk_additions):
    script = """\
import pandas as pd
import {module} as st

frame = pd.DataFrame({{"quantity": [0] * 100, "amount": [0.0] * 100, "flag": [False] * 100}})
edited = st.data_editor(frame, key="bulk", num_rows="dynamic")
st.text(edited.to_json())
st.text(str(edited.dtypes))
"""
    edits = json.dumps(
        {
            "edited_rows": {
                str(row): {"quantity": row, "amount": row / 7, "flag": True}
                for row in range(80)
            },
            "deleted_rows": [] if bulk_additions else [1, 3],
            "added_rows": [
                {"quantity": 200 + row, "amount": row / 7, "flag": row % 2 == 0}
                for row in range(80 if bulk_additions else 1)
            ],
        }
    )
    interactions = [
        {"key:bulk": lambda state: setattr(state, "string_value", edits)},
        {},
    ]
    expected = runs("streamlit", STREAMLIT, script, interactions, tmp_path)
    actual = runs("blitnoi", BLITNOI, script, interactions, tmp_path)
    assert_same_runs(actual, expected)


BIND_SCRIPT = """\
import datetime as dt

import {module} as st

st.text(repr(st.query_params.to_dict()))


def reset():
    st.session_state.name = "reset"
    st.session_state.flag = False
    st.session_state.pick = "c"


st.button("Reset", on_click=reset)
values = [
    st.checkbox("Flag", key="flag", bind="query-params"),
    st.text_input("Name", key="name", bind="query-params"),
    st.number_input("N", min_value=0, max_value=10, key="n", bind="query-params"),
    st.selectbox("Pick", ["a", "b", "c"], key="pick", bind="query-params"),
    st.multiselect("Tags", ["x", "y", "z"], key="tags", bind="query-params"),
    st.slider("Size", 0, 10, (2, 8), key="size", bind="query-params"),
    st.select_slider("Level", ["low", "mid", "high"], key="level", bind="query-params"),
    st.color_picker("Color", key="color", bind="query-params"),
    st.time_input("When", dt.time(9, 0), key="when", bind="query-params"),
    st.date_input("Day", dt.date(2024, 1, 1), key="day", bind="query-params"),
    st.radio("Mode", ["one", "two"], key="mode", bind="query-params"),
    st.pills("Chips", ["p", "q"], selection_mode="multi", key="chips", bind="query-params"),
    st.pagination(5, key="page", bind="query-params"),
    st.datetime_input(
        "Moment", dt.datetime(2024, 1, 1, 8, 0), key="moment", bind="query-params"
    ),
    st.date_input(
        "Range", (dt.date(2024, 1, 1), dt.date(2024, 1, 10)), key="range", bind="query-params"
    ),
    st.datetime_input(
        "Exact", dt.datetime(2024, 1, 1, 8, 0, 0), step=30, key="exact", bind="query-params"
    ),
]
st.text(repr(values))
if st.toggle("Show", value=True):
    st.text_input("Kept", key="kept", persist_state="session")
    st.text_input("Lost", key="lost")
    st.text_input("Bound", key="bound", bind="query-params")
st.text(repr([st.session_state.get(k) for k in ("kept", "lost", "bound")]))


def attempt(label, action):
    try:
        action()
    except Exception as error:
        st.text("%s: %s: %s" % (label, type(error).__name__, error))


def set_param():
    st.query_params["name"] = "direct"


def delete_param():
    del st.query_params["flag"]


attempt("b1", lambda: st.checkbox("No key", bind="query-params"))
attempt("b2", lambda: st.checkbox("Wrong", key="b2", bind="url"))
attempt("b3", lambda: st.checkbox("Forever", key="b3", persist_state="forever"))
attempt("b4", lambda: st.checkbox("Keyless", persist_state="session"))
attempt("b5", set_param)
attempt("b6", delete_param)
attempt("b7", lambda: st.query_params.clear())
attempt("b8", lambda: st.checkbox("Embed", key="embed", bind="query-params"))
st.text(repr(st.query_params.to_dict()))
"""


def bind_flow(module: str, command: list[str], tmp_path, steps: list) -> list:
    """What the browser gets as it loads a URL for bound widgets, changes
    widgets, hides some and shows them again: for each step, the query
    strings the server sends and the page. As the browser does, each rerun
    sends the query string its URL has."""
    app = tmp_path / "app.py"
    app.write_text(BIND_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()

    async def run(ws, query_string: str, changes: dict, ids: dict):
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        rerun.rerun_script.query_string = query_string
        for label, set_value in changes.items():
            state = rerun.rerun_script.widget_states.widgets.add()
            state.id = ids[label]
            set_value(state)
        await ws.send(rerun.SerializeToString())
        deltas, messages = {}, []
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            kind = message.WhichOneof("type")
            if kind == "new_session":
                deltas = {}
            elif kind == "delta":
                deltas[tuple(message.metadata.delta_path)] = message.delta
            elif kind == "page_info_changed":
                messages.append(message.page_info_changed.query_string)
            elif (
                kind == "script_finished"
                and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
            ):
                return sorted(deltas.items()), messages

    async def flow() -> list:
        results = []
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            query_string = ""
            ids: dict[str, str] = {}
            for step in steps:
                if "query" in step:
                    query_string = step["query"]
                page, messages = await run(ws, query_string, step.get("set", {}), ids)
                for _, delta in page:
                    element = delta.new_element
                    kind = element.WhichOneof("type")
                    widget = getattr(element, kind) if kind else None
                    if getattr(widget, "id", "") and getattr(widget, "label", ""):
                        ids[widget.label] = widget.id
                if messages:
                    query_string = messages[-1]
                results.append((page, messages))
        return results

    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(flow())


def test_bound_and_persisted_widgets_match_streamlit(tmp_path):
    steps = [
        {
            "query": "flag=true&name=Bob&n=3&pick=b&tags=x&tags=zzz&tags=y&size=1"
            "&size=9&level=high&color=%2300ff00&when=08%3A30&day=2024-01-02&mode=two"
            "&chips=q&page=3&moment=2024-02-03T04%3A05&n=99&bad=1"
            "&range=2024-01-02&range=2024-01-05&exact=2024-02-03T04%3A05%3A06"
        },
        {
            "set": {
                "Kept": lambda state: setattr(state, "string_value", "k1"),
                "Lost": lambda state: setattr(state, "string_value", "l1"),
                "Bound": lambda state: setattr(state, "string_value", "b1"),
            },
            "query": "flag=true&name=Bob&n=3&pick=b&bound=b1",
        },
        {"set": {"Show": lambda state: setattr(state, "bool_value", False)}},
        {"set": {"Show": lambda state: setattr(state, "bool_value", True)}},
        {"set": {"Reset": lambda state: setattr(state, "trigger_value", True)}},
        {"query": "pick=zz&tags=&flag=maybe&range=2024-01-09&range=2024-01-02"},
    ]
    expected = bind_flow("streamlit", STREAMLIT, tmp_path, steps)
    actual = bind_flow("blitnoi", BLITNOI, tmp_path, steps)

    # The server corrects the URL it was given, and follows the reset.
    assert expected[0][1]
    assert expected[4][1]
    for number, ((page, messages), (want_page, want_messages)) in enumerate(
        zip(actual, expected, strict=True)
    ):
        assert messages == want_messages, f"step {number}: query strings differ"
        assert_same_runs([page], [want_page])


def test_forms_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, FORM_SCRIPT, FORM_INTERACTIONS, tmp_path)
    actual = runs("blitnoi", BLITNOI, FORM_SCRIPT, FORM_INTERACTIONS, tmp_path)

    # 3 forms, 11 elements in them and 8 outside: no run may end in an error.
    assert [len(run) for run in expected] == [22] * (len(FORM_INTERACTIONS) + 1)
    assert_same_runs(actual, expected)


def test_forms_without_rules_match_streamlit_next_to_one_with_rules(tmp_path):
    expected = runs(
        "streamlit", STREAMLIT, FORM_RULES_SCRIPT, FORM_RULES_INTERACTIONS, tmp_path
    )
    actual = runs(
        "blitnoi", BLITNOI, FORM_RULES_SCRIPT, FORM_RULES_INTERACTIONS, tmp_path
    )

    def outside(run):
        return [
            (path, delta) for path, delta in run if tuple(path)[:2] != RULED_FORM_PATH
        ]

    # A `skip_validation` button carries Blitnoï's field 1012, which has the
    # browser skip its own checks too (§11); nothing else of it differs.
    skipping = 0
    for run in actual:
        for _, delta in outside(run):
            button = delta.new_element.button
            if button.label in {"Keep", "Clear"}:
                fields = unknown_fields.UnknownFieldSet(button)
                assert [(f.field_number, f.data) for f in fields] == [(1012, 1)]
                button.DiscardUnknownFields()
                skipping += 1
    assert skipping == 2 * (len(FORM_RULES_INTERACTIONS) + 1)

    # 3 forms, 6 elements in them and 2 outside: no run may end in an error.
    assert [len(run) for run in expected] == [11] * (len(FORM_RULES_INTERACTIONS) + 1)
    assert_same_runs(
        [outside(run) for run in actual], [outside(run) for run in expected]
    )


def test_rerun_and_stop_match_streamlit(tmp_path):
    # The first request leads to three runs; the second, to one more.
    expected = runs("streamlit", STREAMLIT, CONTROL_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, CONTROL_SCRIPT, [{}], tmp_path)

    assert [len(run) for run in expected] == [2, 2]
    assert_same_runs(actual, expected)


CALLBACK_RERUN_SCRIPT = """\
import {module} as st

st.session_state.runs = st.session_state.get("runs", 0) + 1
st.session_state.setdefault("callbacks", 0)


def again():
    st.session_state.callbacks += 1
    st.rerun()
    st.session_state.after_rerun = True


def plain():
    st.session_state.plain = st.session_state.get("plain", 0) + 1


name = st.text_input("Name", on_change=again)
clicked = st.button("Again", on_click=again)
other = st.text_input("Other", on_change=plain)
st.text(f"runs {{st.session_state.runs}}, callbacks {{st.session_state.callbacks}}")
st.text(f"name {{name}}, clicked {{clicked}}, other {{other}}")
st.text(
    f"after rerun: {{'after_rerun' in st.session_state}}, "
    f"plain: {{st.session_state.get('plain')}}"
)
"""

# A callback that reruns, then two callbacks of one interaction, one of which
# returns.
CALLBACK_RERUN_INTERACTIONS = [
    {"Name": string("Ada")},
    {"Again": trigger},
    {"Other": string("x"), "Again": trigger},
]


def test_reruns_from_callbacks_match_streamlit(tmp_path):
    expected = runs(
        "streamlit",
        STREAMLIT,
        CALLBACK_RERUN_SCRIPT,
        CALLBACK_RERUN_INTERACTIONS,
        tmp_path,
    )
    actual = runs(
        "blitnoi", BLITNOI, CALLBACK_RERUN_SCRIPT, CALLBACK_RERUN_INTERACTIONS, tmp_path
    )

    assert "after rerun: False" in str(expected[1])
    assert_same_runs(actual, expected)


NUMBER_BOUNDS_SCRIPT = """\
import {module} as st

if st.checkbox("Narrow"):
    value = st.number_input(
        "Number", value=15, min_value=10, max_value=50, step=5, key="number"
    )
else:
    value = st.number_input("Number", value=5, min_value=0, max_value=100, key="number")
st.text(f"value {{value}}, state {{st.session_state.number}}")
"""

# Bounds that no longer hold the value, then that hold it, then a value the
# narrow bounds do not hold.
NUMBER_BOUNDS_INTERACTIONS = [
    {"Narrow": boolean(True)},
    {"Narrow": boolean(False)},
    {"Number": number(60)},
    {"Narrow": boolean(True)},
]


def test_number_inputs_with_new_bounds_match_streamlit(tmp_path):
    expected = runs(
        "streamlit",
        STREAMLIT,
        NUMBER_BOUNDS_SCRIPT,
        NUMBER_BOUNDS_INTERACTIONS,
        tmp_path,
    )
    actual = runs(
        "blitnoi", BLITNOI, NUMBER_BOUNDS_SCRIPT, NUMBER_BOUNDS_INTERACTIONS, tmp_path
    )

    assert "value 15" in str(expected[1])
    assert_same_runs(actual, expected)


MIXED_RERUNS_SCRIPT = """\
import {module} as st


@st.fragment(key="charts")
def charts():
    st.session_state.chart_runs = st.session_state.get("chart_runs", 0) + 1
    st.text(f"chart runs {{st.session_state.chart_runs}}")


charts()


def refresh_charts():
    st.rerun(scope="charts")


def note():
    st.session_state.notes = st.session_state.get("notes", 0) + 1


clicked = st.button("Refresh", on_click=refresh_charts)
st.text_input("Note", on_change=note)
st.text(f"clicked {{clicked}}, notes {{st.session_state.get('notes')}}")
"""

# A callback that reruns a fragment by key, alone, then with a callback of
# the same interaction that returns: the whole app reruns with the click.
MIXED_RERUNS_INTERACTIONS = [
    {"Refresh": trigger},
    {"Refresh": trigger, "Note": string("x")},
]


def test_mixed_reruns_from_callbacks_match_streamlit(tmp_path):
    expected = runs(
        "streamlit",
        STREAMLIT,
        MIXED_RERUNS_SCRIPT,
        MIXED_RERUNS_INTERACTIONS,
        tmp_path,
    )
    actual = runs(
        "blitnoi", BLITNOI, MIXED_RERUNS_SCRIPT, MIXED_RERUNS_INTERACTIONS, tmp_path
    )

    assert "clicked True" in str(expected[2])
    assert_same_runs(actual, expected)


async def capture_interrupted(port: int, delay: float) -> tuple[list, float]:
    """Asks for a run, then for another after `delay`, while the first runs.

    Returns the final page and the time until the second run, the one that
    started after the second request, started.
    """
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(url, subprotocols=["streamlit"], origin=origin) as ws:
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        start = time.monotonic()
        await ws.send(rerun.SerializeToString())
        await asyncio.sleep(delay)
        await ws.send(rerun.SerializeToString())
        deltas, started, second = {}, 0, 0.0
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            kind = message.WhichOneof("type")
            if kind == "new_session":
                deltas, started = {}, started + 1
                if started == 2:
                    second = time.monotonic() - start
            elif kind == "delta":
                deltas[tuple(message.metadata.delta_path)] = message.delta
            elif (
                kind == "script_finished"
                and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
                and started >= 2
            ):
                return sorted(deltas.items()), second


def interrupted(module: str, command: list[str], tmp_path) -> tuple[list, float]:
    app = tmp_path / "app.py"
    app.write_text(SLOW_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()
    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(capture_interrupted(port, delay=0.5))


def test_a_rerun_interrupts_a_running_script(tmp_path):
    expected, _ = interrupted("streamlit", STREAMLIT, tmp_path)
    actual, second = interrupted("blitnoi", BLITNOI, tmp_path)

    assert len(expected) == 11
    assert_same_runs([actual], [expected])
    # The script takes 2 s and the second request comes at 0.5 s: the
    # second run starts before 0.7 s when it stops the first, which is
    # stopped at its next element, and after 2 s when it waits for the first
    # to end. Its start, not its end: a slow machine makes each of the
    # script's ten sleeps longer, and the end later by all of them.
    assert second < 1.5


EXTRA_ELEMENTS_SCRIPT = """\
import dataclasses
import pathlib

import {module} as st

here = pathlib.Path(__file__).parent
page = here / "page.html"
page.write_text("<h1>From a file</h1>")
style = here / "style.css"
style.write_text(".y {{ color: blue; }}")
notes = here / "notes.txt"
notes.write_text("Some notes")

st.balloons()
st.snow()
st.html("<p>Hello <b>html</b></p>")
st.html("<!-- only styles --><style>.x {{ color: red; }}</style>")
st.html("<div>js</div>", width=300, unsafe_allow_javascript=True)
st.html(page)
st.html(style)
st.html(str(page))
st.iframe("https://example.com")
st.iframe("<p>inline</p>", width=200, height=150, tab_index=0)
st.iframe("<p>fits</p>", width="content")
st.iframe("/app/static/page.html", height="stretch", tab_index=-1)
st.iframe(page)
st.iframe(notes)
st.iframe(str(page))
st.space()
st.space("xxlarge")
st.space(40)
st.space("stretch")
st.skeleton()
replaced = st.skeleton(120, width=300)
replaced.markdown("replaced")
# Replaced within `with`: after it, when Streamlit replaces a message still
# in its queue, the order depends on when the queue is flushed.
with st.skeleton(height=80) as loading:
    loading.text("loaded")
with st.skeleton():
    pass
# A block that raises clears its skeleton (Streamlit 1.68).
try:
    with st.skeleton(height="stretch", width=200):
        st.empty()
        raise ValueError("failed")
except ValueError:
    pass
st.mermaid_chart("graph TD\\n  A-->B")
st.mermaid_chart("graph TD\\n  A[\\"````\\"]-->B", width="content")


def helped(x: int, y: str = "a") -> str:
    '''Docs of helped.

    More docs.'''
    return y


@dataclasses.dataclass
class Point:
    '''A point.'''

    x: int = 1
    y: int = 2

    @property
    def norm(self):
        '''The norm.'''
        return 0

    def move(self):
        '''Moves the point.'''


value = 42
st.help(helped)
st.help(Point)
st.help(Point(), width=400)
st.help(value)
st.help("text")
st.write(helped)
st.write(Point(3, 4))
st.write("before", Point, "after")


def words():
    yield "Hello "
    yield "**world"
    yield {{"a": 1}}
    yield ""
    yield "again"


result = st.write_stream(words, cursor="▌")
st.text(repr(result))
st.write(result)
st.text(repr(st.write_stream(["one"])))
st.text(repr(st.write_stream([])))


async def pieces():
    yield "async "
    yield "text"


st.write_stream(pieces)
st.write(word for word in ["gen ", "exp"])

for label, action in [
    ("empty html", lambda: st.html("")),
    ("html width", lambda: st.html("x", width="auto")),
    ("tab type", lambda: st.iframe("x", tab_index=True)),
    ("tab value", lambda: st.iframe("x", tab_index=-2)),
    ("iframe width", lambda: st.iframe("x", width=0)),
    ("missing file", lambda: st.iframe(here / "missing.html")),
    ("space name", lambda: st.space("huge")),
    ("space zero", lambda: st.space(0)),
    ("skeleton width", lambda: st.skeleton(width="content")),
    ("skeleton height", lambda: st.skeleton(height="content")),
    ("pdf none", lambda: st.pdf(None)),
    ("pdf bytes", lambda: st.pdf(b"%PDF-1.4")),
    ("stream text", lambda: st.write_stream("text")),
    ("stream number", lambda: st.write_stream(42)),
    ("help width", lambda: st.help(value, width="content")),
    ("mermaid width", lambda: st.mermaid_chart("x", width=0)),
]:
    try:
        action()
    except Exception as error:
        st.text(f"{{label}}: {{type(error).__name__}}: {{error}}")
"""


def test_extra_elements_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, EXTRA_ELEMENTS_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, EXTRA_ELEMENTS_SCRIPT, [{}], tmp_path)

    # Every command, and one error per invalid call: no run may end early.
    assert all(len(run) > 60 for run in expected)
    assert_same_runs(actual, expected)


CONNECTION_SECRETS_TOML = """\
[connections.pets]
type = "sql"
url = "sqlite:///{db}"

[connections.echo]
greeting = "hello"
"""

CONNECTION_SCRIPT = """\
import pathlib

# Imported first, so that no connection is slow enough to show a spinner.
import pandas
from sqlalchemy import text

import {module} as st

db = pathlib.Path(__file__).with_name("pets.db")
conn = st.connection("pets_db", type="sql", url=f"sqlite:///{{db}}")
with conn.session as session:
    session.execute(text("DROP TABLE IF EXISTS pets"))
    session.execute(text("CREATE TABLE pets (name TEXT, owner TEXT)"))
    session.execute(text("INSERT INTO pets VALUES ('Fido', 'Ann'), ('Tom', 'Bob')"))
    session.commit()
st.dataframe(conn.query("SELECT * FROM pets ORDER BY name"))
st.dataframe(
    conn.query(
        "SELECT * FROM pets WHERE owner = :owner", params={{"owner": "Bob"}}, ttl=60
    )
)
st.text(f"{{type(conn).__name__}} {{conn.driver}} {{conn.engine.url.database == str(db)}}")
st.text(str(isinstance(conn, st.connections.SQLConnection)))
from_secrets = st.connection("pets")
st.text(type(from_secrets).__name__)
st.dataframe(from_secrets.query("SELECT count(*) AS n FROM pets"))


class Echo(st.connections.BaseConnection[dict]):
    def _connect(self, **kwargs):
        return {{"kwargs": kwargs, "secrets": self._secrets.to_dict()}}


echo = st.connection("echo", type=Echo, answer=42)
st.json(echo._instance)
st.text(str(st.connection("echo", type=Echo, answer=42) is echo))
st.text(str(st.connection("echo", type="__main__.Echo", answer=42) is echo))

for label, action in [
    ("proxy", lambda: echo.keys),
    ("snowpark", lambda: st.connection("snowpark")),
    ("not base", lambda: st.connection("x", type=int)),
    ("no config", lambda: st.connection("nothing", type="sql")),
    ("no username", lambda: st.connection("part", type="sql", dialect="sqlite", host="h")),
    ("unknown", lambda: st.connection("unknown")),
    ("module", lambda: st.connection("x", type="no_such_module.Connection")),
]:
    try:
        action()
    except Exception as error:
        st.text(f"{{label}}: {{type(error).__name__}}: {{error}}")
"""


def test_connections_match_streamlit(tmp_path):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "secrets.toml").write_text(
        CONNECTION_SECRETS_TOML.format(db=(tmp_path / "pets.db").as_posix()),
        encoding="utf-8",
    )
    expected = runs("streamlit", STREAMLIT, CONNECTION_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, CONNECTION_SCRIPT, [{}], tmp_path)

    # Both runs end with the errors: the second one uses the cached connections.
    assert all(len(run) == 16 for run in expected)
    assert_same_runs(actual, expected)


MAGIC_SCRIPT = '''\
"""The module docstring, which magic does not show."""

import dataclasses

import {module} as st

"A string"
42
"text", 7, [1, 2]
{{"key": "value"}}
st.markdown("A call, not shown again")


def helper(x):
    """A docstring, not shown."""
    f"inside a function: {{x}}"
    return x


helper(3)


@dataclasses.dataclass
class Point:
    x: int = 1

    "A class body is not shown"

    def show(self):
        f"a method: {{self.x}}"


Point().show()
for i in range(2):
    f"loop {{i}}"
else:
    "loop else"
if True:
    "if branch"
else:
    "else branch"
try:
    "try body"
    raise ValueError("boom")
except ValueError as error:
    f"handled {{error}}"
else:
    "not reached"
finally:
    "finally"
with st.container():
    "in a container"
match 3:
    case 3:
        "matched"
while False:
    "never"
value = 5
value
Point
helper(9)
'''

MAGIC_SEMICOLON_SCRIPT = """\
import {module} as st

x = 1
x
len([1, 2]);
"""

MAGIC_CONFIG_TOML = """\
[magic]
displayRootDocString = true
displayLastExprIfNoSemicolon = true
"""


def test_magic_matches_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, MAGIC_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, MAGIC_SCRIPT, [], tmp_path)

    assert len(expected[0]) > 20
    assert_same_runs(actual, expected)


def test_magic_options_match_streamlit(tmp_path):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        MAGIC_CONFIG_TOML, encoding="utf-8"
    )
    for script in (MAGIC_SCRIPT, MAGIC_SEMICOLON_SCRIPT):
        expected = runs("streamlit", STREAMLIT, script, [], tmp_path)
        actual = runs("blitnoi", BLITNOI, script, [], tmp_path)
        assert_same_runs(actual, expected)


def test_disabled_magic_matches_streamlit(tmp_path):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        "[runner]\nmagicEnabled = false\n", encoding="utf-8"
    )
    expected = runs("streamlit", STREAMLIT, MAGIC_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, MAGIC_SCRIPT, [], tmp_path)

    # The markdown call and the container: no bare expression is shown.
    assert len(expected[0]) == 2
    assert_same_runs(actual, expected)


SERIALIZABLE_STATE_SCRIPT = """\
import threading

import {module} as st

st.session_state.runs = st.session_state.get("runs", 0) + 1
st.text_input("Name", key="name")
if st.button("Lock"):
    st.session_state.lock = threading.Lock()
st.write("Runs:", st.session_state.runs)
"""

SERIALIZABLE_STATE_INTERACTIONS = [{"Lock": trigger}, {"Name": string("Ann")}]


@pytest.mark.parametrize("enforced", [True, False])
def test_serializable_session_state_matches_streamlit(tmp_path, enforced):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        f"[runner]\nenforceSerializableSessionState = {str(enforced).lower()}\n",
        encoding="utf-8",
    )
    expected = runs(
        "streamlit",
        STREAMLIT,
        SERIALIZABLE_STATE_SCRIPT,
        SERIALIZABLE_STATE_INTERACTIONS,
        tmp_path,
    )
    actual = runs(
        "blitnoi",
        BLITNOI,
        SERIALIZABLE_STATE_SCRIPT,
        SERIALIZABLE_STATE_INTERACTIONS,
        tmp_path,
    )

    # Once the lock is in session state, enforced runs end with the error.
    errors = [
        "UnserializableSessionStateError" in str(delta)
        for run in expected
        for _, delta in run
    ]
    assert any(errors) is enforced
    assert_same_runs(
        [runtime_errors_as_streamlit(run) for run in actual],
        [runtime_errors_as_streamlit(run) for run in expected],
    )


PROXIES_SCRIPT = """\
import {module} as st
from {module} import config, runtime

st.session_state.count = 1
st.write(st.session_state)
st.write(st.user)
st.write(st.query_params)
st.write("Query Params:", st.query_params)
st.json(st.user)
st.json(st.query_params)
st.text(repr(runtime.exists()))
st.text(st.__version__)
st.text(repr(config.get_option("server.maxUploadSize")))
config.set_option("server.maxUploadSize", 1)
st.text(repr(config.get_option("server.maxUploadSize")))
st.text(repr(config.is_manually_set("server.maxUploadSize")))
st.text(config.get_where_defined("server.maxUploadSize"))
st.text(repr(config.get_options_for_section("runner")["magicEnabled"]))
st.file_uploader("File")
"""


def test_proxies_config_and_runtime_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, PROXIES_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, PROXIES_SCRIPT, [], tmp_path)

    assert len(expected[0]) == 15
    assert_same_runs(actual, expected)


def runtime_errors_as_streamlit(run: list) -> list:
    """The run, with the exceptions the runtime raised after the script
    without their stack traces, which only have each framework's frames, and
    with their types named as Streamlit's."""
    result = []
    for path, sent in run:
        delta = sent
        if sent.new_element.HasField("exception"):
            delta = type(sent).FromString(sent.SerializeToString())
            exception = delta.new_element.exception
            del exception.stack_trace[:]
            exception.type = exception.type.replace("blitnoi.", "streamlit.", 1)
        result.append((path, delta))
    return result


DATA_SOURCES_SCRIPT = """\
import sqlite3
import types

import pandas as pd

import {module} as st

frame = pd.DataFrame({{"a": range(5), "b": list("vwxyz")}})


def rows(count):
    return types.SimpleNamespace(
        df=lambda: frame.head(count),
        toPandas=lambda: frame.head(count),
        to_pandas=lambda: frame.head(count),
        _to_pandas=lambda: frame.head(count),
    )


def fake(module, name, **methods):
    # Streamlit recognizes these libraries by the names of their types.
    return type(name, (), {{"__module__": module, **methods}})()


sources = [
    fake(
        "dask.dataframe.dask_expr._collection",
        "DataFrame",
        head=lambda self, count, compute: frame.head(count),
    ),
    fake("dask.dataframe.core", "Series", head=lambda self, count, compute: frame["a"]),
    fake("_duckdb", "DuckDBPyRelation", limit=lambda self, count: rows(count)),
    fake("modin.pandas.dataframe", "DataFrame", head=lambda self, count: rows(count)),
    fake(
        "pyspark.sql.dataframe",
        "DataFrame",
        limit=lambda self, count: rows(count),
        toPandas=lambda self: frame,
    ),
    fake("snowflake.snowpark.table", "Table", limit=lambda self, count: rows(count)),
    fake(
        "snowflake.snowpark.modin.pandas.series",
        "Series",
        __getitem__=lambda self, key: rows(3),
    ),
    fake(
        "xarray.core.dataset",
        "Dataset",
        copy=lambda self, deep: self,
        to_dataframe=lambda self: frame.set_index("b"),
    ),
]
for source in sources:
    st.dataframe(source)
st.write(sources[0])
st.table(sources[2])

connection = sqlite3.connect(":memory:")
connection.execute("CREATE TABLE t (n INTEGER, name TEXT)")
connection.executemany("INSERT INTO t VALUES (?, ?)", [(i, str(i)) for i in range(10_001)])
st.dataframe(connection.execute("SELECT * FROM t WHERE n < 3"))
st.write(connection.execute("SELECT name FROM t WHERE n < 2"))
st.dataframe(connection.execute("SELECT * FROM t"))
st.selectbox("From a cursor", connection.execute("SELECT name FROM t WHERE n < 4"))
try:
    st.dataframe(connection.execute("SELECT * FROM t"), lazy=True)
except Exception as error:
    st.text(f"{{type(error).__name__}}: {{error}}")
"""


def test_other_data_sources_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, DATA_SOURCES_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, DATA_SOURCES_SCRIPT, [], tmp_path)

    # Nine sources, three cursors, a truncation caption, a selectbox and an error.
    assert len(expected[0]) == 16
    assert_same_runs(actual, expected)


SYNTAX_ERROR_SCRIPT = """\
import {module} as st

st.text("before")
if True
    st.text("never")
"""


def message_summary(message) -> tuple:
    """What a test compares of a message: all of a delta or a session event
    but its stack trace, which shows each framework's own frames, and only
    the kind of the others that differ between them."""
    kind = message.WhichOneof("type")
    if kind == "delta":
        return (kind, message.delta)
    if kind == "session_event":
        event = type(message.session_event).FromString(
            message.session_event.SerializeToString()
        )
        del event.script_compilation_exception.stack_trace[:]
        return (kind, event)
    if kind in {"script_finished", "session_status_changed"}:
        return (kind, getattr(message, kind))
    return (kind,)


async def capture_messages(port: int, runs_count: int) -> list[list[tuple]]:
    """The messages of each run, until the session stops running."""
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(url, subprotocols=["streamlit"], origin=origin) as ws:
        result = []
        for _ in range(runs_count):
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            messages = []
            finished = False
            while True:
                message = ForwardMsg()
                message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
                messages.append(message_summary(message))
                kind = message.WhichOneof("type")
                finished = finished or kind == "script_finished"
                if (
                    finished
                    and kind == "session_status_changed"
                    and not message.session_status_changed.script_is_running
                ):
                    break
            result.append(messages)
        return result


def test_syntax_errors_match_streamlit(tmp_path):
    def capture(module, command):
        app = tmp_path / "app.py"
        app.write_text(SYNTAX_ERROR_SCRIPT.format(module=module), encoding="utf-8")
        port = free_port()
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            return asyncio.run(capture_messages(port, 2))

    expected = capture("streamlit", STREAMLIT)
    actual = capture("blitnoi", BLITNOI)

    # No element: the run ends at once, and the dialog shows the error.
    kinds = [summary[0] for summary in expected[0]]
    assert kinds == [
        "new_session",
        "session_status_changed",
        "script_finished",
        "session_event",
        "session_status_changed",
    ]
    assert actual == expected


CONTEXT_SCRIPT = """\
import {module} as st

headers = st.context.headers
st.text(repr(headers.get_all("x-custom")))
st.text(repr(headers["X-CUSTOM"]))
st.text(repr(sorted(key for key in headers if key.startswith("X-") or key == "Cookie")))
st.text(repr(st.context.cookies.to_dict()))
st.text(
    repr(
        (
            st.context.timezone,
            st.context.timezone_offset,
            st.context.locale,
            st.context.url,
            st.context.is_embedded,
            st.context.ip_address,
        )
    )
)
st.text(repr(st.context.theme.type))
st.text(repr((st.context["locale"], "url" in st.context, "nope" in st.context)))
try:
    st.context["nope"]
except KeyError as error:
    st.text(repr(error))
if st.button("Rerun"):
    st.rerun()
"""


async def capture_context(port: int) -> list[list]:
    """Runs with headers and cookies: with the browser's context, without it,
    and after st.rerun()."""
    from streamlit.proto.ClientState_pb2 import ContextInfo

    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    headers = [
        ("Cookie", 'a=1; b="two"; lone'),
        ("X-Custom", "v1"),
        ("X-Custom", "v2"),
    ]
    info = ContextInfo(
        timezone="Europe/Paris",
        timezone_offset=-60,
        locale="fr-FR",
        url="http://localhost:8501/",
        is_embedded=False,
        color_scheme="dark",
    )
    async with websockets.connect(
        url, subprotocols=["streamlit"], origin=origin, additional_headers=headers
    ) as ws:
        runs = []
        button_id = ""
        for step in ("context", "no context", "click"):
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            if step == "context":
                rerun.rerun_script.context_info.CopyFrom(info)
            if step == "click":
                state = rerun.rerun_script.widget_states.widgets.add()
                state.id = button_id
                state.trigger_value = True
            await ws.send(rerun.SerializeToString())
            run = await receive_run(ws)
            button_id = next(
                d.new_element.button.id for _, d in run if d.new_element.button.id
            )
            runs.append(run)
        return runs


def test_context_matches_streamlit(tmp_path):
    def capture(module, command):
        app = tmp_path / "app.py"
        app.write_text(CONTEXT_SCRIPT.format(module=module), encoding="utf-8")
        port = free_port()
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            return asyncio.run(capture_context(port))

    expected = capture("streamlit", STREAMLIT)
    actual = capture("blitnoi", BLITNOI)

    # Eight texts and the button, in each run.
    assert [len(run) for run in expected] == [9, 9, 9]
    assert_same_runs(actual, expected)


BACKGROUND_CACHE_SCRIPT = """\
import {module} as st


@st.cache_data(ttl=60, refresh_mode="background")
def shown():
    st.text("inside")
    return 1


st.text(str(shown()))
"""


def script_frames_only(run: list) -> list:
    """The run, with the stack traces of its exceptions cut to the script's
    own frames: the others are each framework's. Since Streamlit 1.64 a
    trace keeps every frame outside the framework's package, which leaves
    Streamlit the threading frames of the thread it runs scripts on and
    Blitnoï none, since its script threads come from Rust."""
    result = []
    for path, sent in run:
        delta = sent
        if sent.new_element.HasField("exception"):
            delta = type(sent).FromString(sent.SerializeToString())
            trace = delta.new_element.exception.stack_trace
            kept = [row for row in trace if '/app.py"' in row]
            del trace[:]
            trace.extend(kept)
        result.append((path, delta))
    return result


def test_background_caches_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, BACKGROUND_CACHE_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, BACKGROUND_CACHE_SCRIPT, [{}], tmp_path)

    # The miss shows the function's element and a warning; the hit shows
    # neither, as background caches do not replay elements.
    assert [len(run) for run in expected] == [3, 1]
    assert_same_runs(
        [script_frames_only(run) for run in actual],
        [script_frames_only(run) for run in expected],
    )


async def capture_file_changes(port: int, app) -> list:
    """What the browser gets when the script changes on disk: a notice, then
    with "Always rerun" on, a rerun."""
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(url, subprotocols=["streamlit"], origin=origin) as ws:

        async def next_message(kind: str):
            while True:
                message = ForwardMsg()
                message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=15))
                if message.WhichOneof("type") == kind:
                    return getattr(message, kind)

        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        await ws.send(rerun.SerializeToString())
        seen = [await receive_run(ws)]
        # Each change is a new modification time.
        await asyncio.sleep(0.5)
        app.write_text(
            app.read_text(encoding="utf-8").replace("version 1", "version 2"),
            encoding="utf-8",
        )
        seen.append(await next_message("session_event"))
        always = BackMsg()
        always.set_run_on_save = True
        await ws.send(always.SerializeToString())
        seen.append(await next_message("session_status_changed"))
        await asyncio.sleep(0.5)
        app.write_text(
            app.read_text(encoding="utf-8").replace("version 2", "version 3"),
            encoding="utf-8",
        )
        seen.append(await receive_run(ws))
        return seen


def test_file_changes_match_streamlit(tmp_path):
    def capture(module, command):
        app = tmp_path / "app.py"
        app.write_text(
            f"import {module} as st\nst.text('version 1')\n", encoding="utf-8"
        )
        port = free_port()
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            return asyncio.run(capture_file_changes(port, app))

    # The other tests turn Streamlit's file watcher off: these poll, as Blitnoï does.
    assert STREAMLIT[-2:] == ["--server.fileWatcherType", "none"]
    polling = ["--server.fileWatcherType", "poll"]
    expected = capture("streamlit", [*STREAMLIT[:-2], *polling])
    actual = capture("blitnoi", [*BLITNOI, *polling])

    # The rerun on save shows the new version of the script.
    ((_, last),) = expected[-1]
    assert last.new_element.text.body == "version 3"
    assert actual == expected


ECHO_SCRIPT = """\
import {module} as st

with st.echo():
    st.text("inside, below the code")

with st.echo(code_location="below"):
    x = 1
    st.text(f"x = {{x}}")


def shown():
    with st.echo():

        @st.cache_data
        def decorated():
            return 2

        st.text(str(decorated()))


shown()
st.bottom.text("at the bottom")
"""


def test_echo_and_bottom_match_streamlit(tmp_path):
    expected = runs("streamlit", STREAMLIT, ECHO_SCRIPT, [], tmp_path)
    actual = runs("blitnoi", BLITNOI, ECHO_SCRIPT, [], tmp_path)

    # Three code blocks, three texts, and the bottom container's text.
    assert len(expected[0]) == 7
    assert_same_runs(actual, expected)


def http_exchanges(port: int, requests: list[tuple[str, str, dict]]) -> list[tuple]:
    """Each request's status, some of its headers, and its body when it
    succeeds: what the server options change."""
    import http.client

    compared = ("location", "content-type", "access-control-allow-origin")
    results = []
    for method, path, headers in requests:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        body = response.read()
        # Each framework runs on its own port.
        values = {
            name: value.replace(f":{port}", ":PORT") if value else value
            for name in compared
            for value in (response.getheader(name),)
        }
        results.append(
            (
                method,
                path,
                response.status,
                values,
                body if response.status == 200 else None,
            )
        )
        connection.close()
    return results


SERVER_OPTIONS_REQUESTS = [
    ("GET", "/myapp/_stcore/health", {}),
    ("GET", "/myapp/_stcore/health", {"Origin": "https://trusted.example"}),
    ("GET", "/myapp/_stcore/health", {"Origin": "https://other.example"}),
    ("GET", "/myapp", {}),
    ("GET", "/myapp/some/page/", {}),
    ("GET", "/myapp/app/static/hello.txt", {}),
    ("GET", "/myapp/app/static/data.json", {}),
    ("GET", "/myapp/app/static/missing.txt", {}),
    ("GET", "/myapp/app/static/nested", {}),
    ("GET", "/myapp/app/static/%2e%2e/app.py", {}),
    ("OPTIONS", "/myapp/app/static/hello.txt", {}),
    ("GET", "/_stcore/health", {}),
]


def test_server_options_match_streamlit(tmp_path):
    static = tmp_path / "static"
    (static / "nested").mkdir(parents=True)
    (static / "hello.txt").write_text("hello", encoding="utf-8")
    (static / "data.json").write_text('{"a": 1}', encoding="utf-8")
    options = [
        "--server.baseUrlPath",
        "/myapp/",
        "--server.enableStaticServing",
        "true",
        "--server.corsAllowedOrigins",
        "https://trusted.example",
    ]

    def capture(module, command):
        app = tmp_path / "app.py"
        app.write_text(
            f"import {module} as st\nst.text('under a base path')\n", encoding="utf-8"
        )
        port = free_port()
        with server(
            [
                sys.executable,
                "-m",
                *command,
                str(app),
                *options,
                "--server.port",
                str(port),
            ],
            port,
            health_path="/myapp/_stcore/health",
        ):
            exchanges = http_exchanges(port, SERVER_OPTIONS_REQUESTS)
            runs_seen = asyncio.run(capture_under_base(port))
            return exchanges, runs_seen

    expected = capture("streamlit", STREAMLIT)
    actual = capture("blitnoi", BLITNOI)

    assert [e[2] for e in expected[0]][:1] == [200]
    for got, want in zip(actual[0], expected[0], strict=True):
        assert got == want, f"{want[0]} {want[1]}:\n{got}\n---\n{want}"
    assert_same_runs(actual[1], expected[1])


async def capture_under_base(port: int) -> list[list]:
    url = f"ws://127.0.0.1:{port}/myapp/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(url, subprotocols=["streamlit"], origin=origin) as ws:
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        await ws.send(rerun.SerializeToString())
        return [await receive_run(ws)]


async def capture_over_tls(port: int, context) -> list[list]:
    url = f"wss://127.0.0.1:{port}/_stcore/stream"
    origin = f"https://127.0.0.1:{port}"
    async with websockets.connect(
        url, subprotocols=["streamlit"], origin=origin, ssl=context
    ) as ws:
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        await ws.send(rerun.SerializeToString())
        return [await receive_run(ws)]


def test_https_matches_streamlit(tmp_path):
    import shutil
    import ssl

    if shutil.which("openssl") is None:
        pytest.skip("openssl makes the test certificate")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
        ],
        check=True,
        capture_output=True,
    )
    options = ["--server.sslCertFile", str(cert), "--server.sslKeyFile", str(key)]
    context = ssl._create_unverified_context()

    def capture(module, command):
        app = tmp_path / "app.py"
        app.write_text(
            f"import {module} as st\nst.text('over TLS')\n", encoding="utf-8"
        )
        port = free_port()
        with server(
            [
                sys.executable,
                "-m",
                *command,
                str(app),
                *options,
                "--server.port",
                str(port),
            ],
            port,
            scheme="https",
        ):
            with urllib.request.urlopen(
                f"https://127.0.0.1:{port}/_stcore/health", context=context
            ) as response:
                health = (response.status, response.read())
            return health, asyncio.run(capture_over_tls(port, context))

    expected = capture("streamlit", STREAMLIT)
    actual = capture("blitnoi", BLITNOI)

    assert expected[0] == (200, b"ok")
    assert actual[0] == expected[0]
    assert_same_runs(actual[1], expected[1])


def test_half_configured_tls_fails_like_streamlit(tmp_path):
    app = tmp_path / "app.py"
    app.write_text("x = 1\n", encoding="utf-8")
    message = (
        "Options 'server.sslCertFile' and 'server.sslKeyFile' must be set together"
    )
    for command in (STREAMLIT, BLITNOI):
        result = subprocess.run(
            [sys.executable, "-m", *command, str(app), "--server.sslCertFile", "x.pem"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 1, result
        assert message in result.stderr


def test_script_health_checks_match_streamlit(tmp_path):
    requests = [
        ("GET", "/_stcore/script-health-check", {}),
        ("OPTIONS", "/_stcore/script-health-check", {}),
    ]

    def capture(module, command, body):
        app = tmp_path / "app.py"
        app.write_text(f"import {module} as st\n{body}", encoding="utf-8")
        port = free_port()
        with server(
            [
                sys.executable,
                "-m",
                *command,
                str(app),
                "--server.port",
                str(port),
                "--server.scriptHealthCheckEnabled",
                "true",
            ],
            port,
        ):
            return http_exchanges(port, requests)

    for body in ("st.text('fine')\n", "raise ValueError('broken')\n"):
        expected = capture("streamlit", STREAMLIT, body)
        actual = capture("blitnoi", BLITNOI, body)
        assert actual == expected, body
    assert expected[0][2] == 503


METRICS_SCRIPT = """\
import {module} as st


@st.cache_data
def load(n):
    return list(range(n))


@st.cache_resource
def connect():
    return object()


load(10)
load(20)
connect()
st.session_state.setdefault("visits", 0)
st.session_state.visits += 1
st.text_input("Name", key="name")
st.image(b"GIF89a\\x01\\x00\\x01\\x00\\x00\\x00\\x00;", width=10)
"""


def metrics_summary(text: str) -> list[str]:
    """The metrics, with the values that depend on timing or on how each
    framework pickles hidden."""
    hidden = (
        "session_duration_seconds_total",
        'cache_memory_bytes{cache_type="st_cache_data"',
        # How long a cached function took (Streamlit 1.67).
        "cache_compute_duration_seconds_sum",
    )
    return [
        line.rsplit(" ", 1)[0] + " VALUE" if line.startswith(hidden) else line
        for line in text.splitlines()
    ]


def without_protocol_families(results: list) -> list:
    """The captures, without the lines of the `blitnoi_protocol_` families."""
    protocol = tuple(
        prefix + "blitnoi_protocol_" for prefix in ("", "# TYPE ", "# HELP ", "# UNIT ")
    )
    return [
        (*result[:2], [line for line in result[2] if not line.startswith(protocol)])
        if isinstance(result, tuple)
        and len(result) == 3
        and isinstance(result[2], list)
        and all(isinstance(line, str) for line in result[2])
        else result
        for result in results
    ]


async def capture_metrics(port: int) -> list:
    """The metrics before any session, while one is connected, after it
    left, and for some families, as text and as a protobuf."""
    import http.client

    def get(path: str, headers: dict | None = None) -> tuple:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        body = response.read()
        connection.close()
        content_type = response.getheader("content-type")
        if content_type == "application/x-protobuf":
            from streamlit.proto.openmetrics_data_model_pb2 import MetricSet

            metric_set = MetricSet()
            metric_set.ParseFromString(body)
            return (
                response.status,
                content_type,
                [
                    (
                        family.name,
                        family.type,
                        family.unit,
                        family.help,
                        len(family.metrics),
                    )
                    for family in metric_set.metric_families
                ],
            )
        return response.status, content_type, metrics_summary(body.decode())

    loop = asyncio.get_running_loop()
    # Only cheap families: the memory of the caches would be kept 5 seconds.
    results = [
        await loop.run_in_executor(
            None, get, "/_stcore/metrics?families=session_events"
        )
    ]
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(url, subprotocols=["streamlit"], origin=origin) as ws:
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        await ws.send(rerun.SerializeToString())
        await receive_run(ws)
        results.append(await loop.run_in_executor(None, get, "/_stcore/metrics"))
        results.append(
            await loop.run_in_executor(
                None,
                get,
                "/_stcore/metrics?families=active_sessions&families=session_events",
            )
        )
        results.append(
            await loop.run_in_executor(
                None,
                get,
                "/_stcore/metrics?families=active_sessions",
                {"Accept": "application/x-protobuf"},
            )
        )
    await asyncio.sleep(1)
    # The memory of the caches is measured again after 5 seconds.
    await asyncio.sleep(5)
    results.append(await loop.run_in_executor(None, get, "/_stcore/metrics"))
    return results


def test_metrics_match_streamlit(tmp_path):
    def capture(module, command):
        app = tmp_path / "app.py"
        app.write_text(METRICS_SCRIPT.format(module=module), encoding="utf-8")
        port = free_port()
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            results = asyncio.run(capture_metrics(port))
            results.append(
                http_exchanges(
                    port,
                    [
                        ("OPTIONS", "/_stcore/metrics", {}),
                        (
                            "OPTIONS",
                            "/_stcore/metrics",
                            {"Origin": "https://x.example"},
                        ),
                    ],
                )
            )
            return results

    expected = capture("streamlit", STREAMLIT)
    actual = capture("blitnoi", BLITNOI)
    assert "active_sessions 1" in expected[1][2]
    # Blitnoï's own families, of its session protocol, which Streamlit has
    # not (docs/observability.md): present, then set aside.
    assert any(line.startswith("# TYPE blitnoi_protocol_") for line in actual[1][2])
    assert without_protocol_families(actual) == expected


USER_SCRIPT = """\
import {module} as st


def attempt(action):
    try:
        st.text(repr(action()))
    except Exception as error:
        st.text(f"{{type(error).__name__}}: {{error}}")


st.text(repr(st.user.to_dict()))
st.text(repr((len(st.user), "is_logged_in" in st.user, list(st.user))))
attempt(lambda: st.user.email)
attempt(lambda: st.user["nope"])
attempt(lambda: st.user.nope)
attempt(lambda: setattr(st.user, "email", "x"))
attempt(lambda: st.user.tokens.to_dict())
attempt(lambda: st.user.tokens.access)
if st.button("Log in"):
    attempt(st.login)
    attempt(lambda: st.login("my_provider"))
    attempt(lambda: st.login("missing"))
if st.button("Log out"):
    st.logout()
    st.text(repr(st.user.to_dict()))
"""

AUTH_COOKIE_SECRET = "a-long-enough-cookie-secret-for-the-tests"


def auth_secrets(port: int, provider_base: str = "http://127.0.0.1:9") -> str:
    return (
        "[auth]\n"
        f'redirect_uri = "http://127.0.0.1:{port}/oauth2callback"\n'
        f'cookie_secret = "{AUTH_COOKIE_SECRET}"\n'
        'client_id = "test-client"\n'
        'client_secret = "test-secret"\n'
        f'server_metadata_url = "{provider_base}/.well-known/openid-configuration"\n'
        'expose_tokens = ["id"]\n'
    )


def signed_cookie(name: str, payload: dict, secret: str = AUTH_COOKIE_SECRET) -> str:
    """An auth cookie, as Streamlit's callback signs it."""
    from itsdangerous import URLSafeTimedSerializer

    return URLSafeTimedSerializer(secret, salt=name).dumps(json.dumps(payload))


def xsrf_cookie(port: int) -> str:
    """The XSRF cookie the health endpoint sets."""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health") as response:
        cookie = response.headers["Set-Cookie"]
    return cookie.split(";")[0].split("=", 1)[1]


async def capture_user(port: int, cookies: dict, headers: dict, xsrf: bool) -> list:
    """What the script shows of the viewer, and where it sends the browser,
    for a connection with these cookies and headers: a run, then a click on
    each button."""
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    token = xsrf_cookie(port)
    cookie_header = "; ".join(
        f"{name}={value}"
        for name, value in {"_streamlit_xsrf": token, **cookies}.items()
    )
    subprotocols = ["streamlit", token.strip('"')] if xsrf else ["streamlit"]
    async with websockets.connect(
        url,
        subprotocols=subprotocols,
        origin=origin,
        additional_headers={"Cookie": cookie_header, **headers},
    ) as ws:
        buttons: dict[str, str] = {}
        runs = []
        for click in (None, "Log in", "Log out"):
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            if click:
                state = rerun.rerun_script.widget_states.widgets.add()
                state.id = buttons[click]
                state.trigger_value = True
            await ws.send(rerun.SerializeToString())
            items = []
            while True:
                message = ForwardMsg()
                message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
                kind = message.WhichOneof("type")
                if (
                    kind == "delta"
                    and message.delta.WhichOneof("type") == "new_element"
                ):
                    element = message.delta.new_element
                    if element.WhichOneof("type") == "text":
                        items.append(element.text.body)
                    elif element.WhichOneof("type") == "button":
                        buttons[element.button.label] = element.button.id
                elif kind == "auth_redirect":
                    # Provider tokens expire, and so differ.
                    redirect = re.sub(
                        r"provider=[^&]+", "provider=TOKEN", message.auth_redirect.url
                    )
                    items.append(("redirect", redirect))
                elif (
                    kind == "script_finished"
                    and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
                ):
                    break
            runs.append(items)
        return runs


def test_user_matches_streamlit(tmp_path):
    def capture(module, command, with_auth):
        app = tmp_path / "app.py"
        app.write_text(USER_SCRIPT.format(module=module), encoding="utf-8")
        port = free_port()
        streamlit_dir = tmp_path / ".streamlit"
        streamlit_dir.mkdir(exist_ok=True)
        secrets = streamlit_dir / "secrets.toml"
        config = streamlit_dir / "config.toml"
        secrets.unlink(missing_ok=True)
        config.unlink(missing_ok=True)
        if with_auth:
            secrets.write_text(auth_secrets(port), encoding="utf-8")
            config.write_text(
                '[server]\ntrustedUserHeaders = { "X-Forwarded-Name" = "name" }\n',
                encoding="utf-8",
            )
        origin = f"http://127.0.0.1:{port}"
        user = {
            "email": "ada@example.com",
            "name": "Ada",
            "origin": origin,
            "is_logged_in": True,
            "provider": "default",
        }
        cookies = {
            "_streamlit_user": signed_cookie("_streamlit_user", user),
            "_streamlit_user_tokens": signed_cookie(
                "_streamlit_user_tokens",
                {"id_token": "the-id-token", "access_token": "the-access-token"},
            ),
        }
        headers = {"X-Forwarded-Name": "Ada Lovelace"}
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            return [
                # The identity of the cookie, and of the trusted header.
                asyncio.run(capture_user(port, cookies, headers, xsrf=True)),
                # Without the XSRF token, the cookie does not count.
                asyncio.run(capture_user(port, cookies, headers, xsrf=False)),
                # A cookie signed with another secret neither.
                asyncio.run(
                    capture_user(
                        port,
                        {
                            "_streamlit_user": signed_cookie(
                                "_streamlit_user",
                                user,
                                secret="another-secret-entirely",
                            )
                        },
                        {},
                        xsrf=True,
                    )
                ),
            ]

    for with_auth in (False, True):
        expected = capture("streamlit", STREAMLIT, with_auth)
        actual = capture("blitnoi", BLITNOI, with_auth)
        assert actual == expected, with_auth
    assert "'ada@example.com'" in expected[0][0][0]


class FakeIdentityProvider:
    """An OpenID Connect provider, which signs in whoever asks."""

    def __init__(self) -> None:
        import http.server
        import threading

        from joserfc.jwk import RSAKey

        self.key = RSAKey.generate_key(2048, parameters={"kid": "test-key"})
        self.nonce: str | None = None
        provider = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def reply(self, payload: dict) -> None:
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/.well-known/openid-configuration":
                    self.reply(provider.metadata)
                elif self.path == "/jwks":
                    self.reply({"keys": [provider.key.as_dict(private=False)]})
                else:
                    self.send_error(404)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.reply(provider.token())

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.metadata = {
            "issuer": self.base,
            "authorization_endpoint": f"{self.base}/authorize",
            "token_endpoint": f"{self.base}/token",
            "jwks_uri": f"{self.base}/jwks",
            "end_session_endpoint": f"{self.base}/logout",
            "id_token_signing_alg_values_supported": ["RS256"],
            "code_challenge_methods_supported": ["S256"],
        }
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def token(self) -> dict:
        from joserfc import jwt

        now = int(time.time())
        claims = {
            "iss": self.base,
            "sub": "user-1",
            "aud": "test-client",
            "exp": now + 3600,
            "iat": now,
            "nonce": self.nonce,
            "email": "ada@example.com",
            "name": "Ada Lovelace",
        }
        id_token = jwt.encode({"alg": "RS256", "kid": "test-key"}, claims, self.key)
        return {
            "access_token": "the-access-token",
            "token_type": "Bearer",
            "id_token": id_token,
        }

    def close(self) -> None:
        self.server.shutdown()


def auth_exchange(port: int, path: str, cookies: dict | None = None) -> tuple:
    """A request to an auth endpoint: its status, redirect, cookies, and
    what the signed cookies hold, without what differs from run to run."""
    import http.client
    from base64 import b64decode
    from urllib.parse import parse_qsl, urlencode, urlsplit

    import itsdangerous

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    headers = {}
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    connection.request("GET", path, headers=headers)
    response = connection.getresponse()
    body = response.read()
    connection.close()

    location = response.getheader("location")
    if location and "?" in location:
        # Random values of the login flow, and ID tokens, differ.
        parts = urlsplit(location)
        query = [
            (
                name,
                "VALUE"
                if name in {"state", "nonce", "code_challenge", "id_token_hint"}
                else value,
            )
            for name, value in parse_qsl(parts.query)
        ]
        location = parts._replace(query=urlencode(query)).geturl()
    if location:
        location = location.replace(str(port), "PORT")

    set_cookies = []
    decoded = {}
    for name, value in response.getheaders():
        if name.lower() != "set-cookie":
            continue
        cookie_name, _, rest = value.partition("=")
        cookie_value, _, attributes = rest.partition(";")
        attributes = re.sub(r"expires=[^;]+", "expires=DATE", attributes)
        if cookie_value not in {'""', "null"}:
            if cookie_name == "_streamlit_session":
                data = itsdangerous.TimestampSigner(AUTH_COOKIE_SECRET).unsign(
                    cookie_value.encode()
                )
                session = json.loads(b64decode(data))
                decoded[cookie_name] = sorted(
                    (key.rsplit("_", 1)[0], sorted(entry["data"]))
                    for key, entry in session.items()
                )
            else:
                payload = json.loads(
                    itsdangerous.URLSafeTimedSerializer(
                        AUTH_COOKIE_SECRET, salt=cookie_name
                    ).loads(cookie_value)
                )
                payload.pop("id_token", None)
                for claim in ("exp", "iat", "nonce"):
                    payload.pop(claim, None)
                decoded[cookie_name] = json.dumps(payload, sort_keys=True).replace(
                    str(port), "PORT"
                )
            cookie_value = "VALUE"
        set_cookies.append(f"{cookie_name}={cookie_value};{attributes}")
    return (
        response.status,
        location,
        response.getheader("content-type"),
        response.getheader("vary"),
        set_cookies,
        decoded,
        body,
    ), cookies_of(response)


def cookies_of(response) -> dict:
    """The cookies a response sets, as a browser would keep them."""
    cookies = {}
    for name, value in response.getheaders():
        if name.lower() == "set-cookie":
            cookie_name, _, rest = value.partition("=")
            cookie_value = rest.partition(";")[0]
            if cookie_value not in {'""', "null"}:
                cookies[cookie_name] = cookie_value
    return cookies


def test_login_flow_matches_streamlit(tmp_path):
    from joserfc import jwt
    from joserfc.jwk import OctKey

    provider = FakeIdentityProvider()

    def capture(module, command):
        app = tmp_path / "app.py"
        app.write_text(f"import {module} as st\nst.text('hi')\n", encoding="utf-8")
        port = free_port()
        (tmp_path / ".streamlit").mkdir(exist_ok=True)
        (tmp_path / ".streamlit" / "secrets.toml").write_text(
            auth_secrets(port, provider.base), encoding="utf-8"
        )
        provider_token = jwt.encode(
            {"alg": "HS256"},
            {"provider": "default", "exp": int(time.time()) + 120},
            OctKey.import_key(AUTH_COOKIE_SECRET),
        )
        results = []
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            results.extend(
                auth_exchange(port, path)[0]
                for path in (
                    "/auth/login",
                    "/auth/login?provider=garbage",
                    "/oauth2callback",
                    "/oauth2callback?error=access_denied&state=x",
                    "/auth/logout",
                )
            )
            # Invalid auth cookies are cleared on the way.
            results.append(
                auth_exchange(
                    port,
                    "/auth/login",
                    {"_streamlit_user": "forged", "_streamlit_user_1": "chunk"},
                )[0]
            )
            # The login: to the provider, then back with the viewer's identity.
            exchange, cookies = auth_exchange(
                port, f"/auth/login?provider={provider_token}"
            )
            results.append(exchange)
            # Again, to follow the redirect with its random values.
            import http.client
            from urllib.parse import parse_qs, urlsplit

            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            connection.request(
                "GET",
                f"/auth/login?provider={provider_token}",
                headers={"Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())},
            )
            response = connection.getresponse()
            response.read()
            query = parse_qs(urlsplit(response.getheader("location")).query)
            session_cookie = cookies_of(response)
            connection.close()
            provider.nonce = query["nonce"][0]
            exchange, cookies = auth_exchange(
                port,
                f"/oauth2callback?code=the-code&state={query['state'][0]}",
                session_cookie,
            )
            results.append(exchange)
            # A replayed callback finds no login in progress.
            results.append(
                auth_exchange(
                    port,
                    f"/oauth2callback?code=the-code&state={query['state'][0]}",
                )[0]
            )
            # The logout, through the provider's.
            results.append(auth_exchange(port, "/auth/logout", cookies)[0])
        return results

    try:
        expected = capture("streamlit", STREAMLIT)
        actual = capture("blitnoi", BLITNOI)
    finally:
        provider.close()
    assert expected[7][5]["_streamlit_user"], "the login went through"
    for number, (got, want) in enumerate(zip(actual, expected, strict=True)):
        assert got == want, number


USER_METRICS_CONFIG = """\
[server]
unsafeMetricsUserAttributes = ["email", "name"]
trustedUserHeaders = { "X-Email" = "email" }
"""


async def capture_user_metrics(port: int) -> list:
    """The session events by viewer: two viewers, one of them unknown,
    connected, then each gone."""
    import http.client

    def get() -> str:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("GET", "/_stcore/metrics?families=user_session_events")
        body = connection.getresponse().read().decode()
        connection.close()
        return body

    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"

    async def connect(headers: dict):
        ws = await websockets.connect(
            url, subprotocols=["streamlit"], origin=origin, additional_headers=headers
        )
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        await ws.send(rerun.SerializeToString())
        await receive_run(ws)
        return ws

    loop = asyncio.get_running_loop()
    first = await connect({"X-Email": "ada@example.com"})
    second = await connect({})
    results = [await loop.run_in_executor(None, get)]
    await first.close()
    await asyncio.sleep(0.5)
    results.append(await loop.run_in_executor(None, get))
    await second.close()
    await asyncio.sleep(0.5)
    results.append(await loop.run_in_executor(None, get))
    return results


def test_user_session_metrics_match_streamlit(tmp_path):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        USER_METRICS_CONFIG, encoding="utf-8"
    )

    def capture(module, command):
        app = tmp_path / "app.py"
        app.write_text(f"import {module} as st\nst.text('hi')\n", encoding="utf-8")
        port = free_port()
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            return asyncio.run(capture_user_metrics(port))

    expected = capture("streamlit", STREAMLIT)
    actual = capture("blitnoi", BLITNOI)
    assert 'email="ada@example.com"' in expected[0]
    assert actual == expected


COMPONENT_SCRIPT = """\
import pandas as pd

import {module} as st
import {module}.components.v1 as components

hello = components.declare_component("hello", path={path!r})
remote = components.declare_component("remote", url="http://localhost:3001")
value = hello(
    name="Ada",
    data=b"\\x00\\x01bytes",
    frame=pd.DataFrame({{"a": [1, 2]}}),
    default="none yet",
    key="greeter",
)
st.text(repr(value))
st.text(repr(remote(count=3, tab_index=0)))
components.html("<b>hi</b>", height=100, scrolling=True)
components.iframe("https://example.com", width=300, tab_index=0)
st.text(repr(str(hello)))


def attempt(action):
    try:
        action()
    except Exception as error:
        st.text(f"{{type(error).__name__}}: {{error}}")


attempt(lambda: hello("positional"))
attempt(lambda: components.html("x", tab_index=-2))
attempt(lambda: remote(tab_index="a"))
attempt(lambda: remote(unserializable=object()))
attempt(lambda: components.declare_component("nope", path="/no/such/dir"))
attempt(lambda: components.declare_component("neither"))
"""


def test_components_match_streamlit(tmp_path):
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "index.html").write_text(
        "<html><body>component</body></html>", encoding="utf-8"
    )
    (frontend / "style.css").write_text("body { color: red; }", encoding="utf-8")
    (frontend / "main.js").write_text("console.log(1);", encoding="utf-8")

    def table(df) -> tuple:
        import pyarrow as pa

        def stream(frame):
            table = pa.Table.from_pandas(frame)
            sink = pa.BufferOutputStream()
            with pa.RecordBatchStreamWriter(sink, table.schema) as writer:
                writer.write_table(table)
            return sink.getvalue().to_pybytes()

        import pandas as pd

        return (
            stream(df),
            stream(pd.DataFrame(list(df.index))),
            stream(pd.DataFrame(list(df.columns))),
        )

    def set_arrow(state):
        import pandas as pd

        data, index, columns = table(pd.DataFrame({"x": [1.5, 2.5]}))
        state.arrow_value.data = data
        state.arrow_value.index = index
        state.arrow_value.columns = columns

    interactions = [
        {"key:greeter": lambda state: setattr(state, "json_value", '{"n": 1}')},
        {"key:greeter": lambda state: setattr(state, "bytes_value", b"\x02\x03")},
        {"key:greeter": set_arrow},
    ]
    requests = [
        ("GET", "/component/app.hello/index.html", {}),
        ("GET", "/component/app.hello/style.css", {}),
        ("GET", "/component/app.hello/main.js", {}),
        ("GET", "/component/app.hello/", {}),
        ("GET", "/component/app.hello/missing.js", {}),
        ("GET", "/component/app.hello", {}),
        ("GET", "/component/app.remote/index.html", {}),
        ("GET", "/component/nope/index.html", {}),
        ("GET", "/component/", {}),
        ("GET", "/component/app.hello/..%2Fapp.py", {}),
        ("OPTIONS", "/component/app.hello/index.html", {}),
    ]

    def capture_all(module, command):
        app = tmp_path / "app.py"
        app.write_text(
            COMPONENT_SCRIPT.format(module=module, path=str(frontend)), encoding="utf-8"
        )
        port = free_port()
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            runs = asyncio.run(capture(port, interactions))
            return runs, http_exchanges(port, requests)

    expected = capture_all("streamlit", STREAMLIT)
    actual = capture_all("blitnoi", BLITNOI)
    assert_same_runs(actual[0], expected[0])
    assert actual[1] == expected[1]


PARALLEL_SCRIPT = """\
import time

import {module} as st


@st.fragment(parallel=True)
def slow(name):
    time.sleep(1)
    st.text(f"{{name}} done")
    return name


st.text(repr(slow("a")))
st.text(repr(slow("b")))
st.text("main")


@st.fragment(parallel=True)
def unsafe():
    try:
        st.switch_page("app.py")
    except Exception as error:
        st.text(f"{{type(error).__name__}}: {{error}}")


unsafe()


@st.dialog("Hi")
def show():
    st.text("in dialog")


@st.fragment(parallel=True)
def with_dialog():
    try:
        show()
    except Exception as error:
        st.text(f"{{type(error).__name__}}: {{error}}")


with_dialog()


@st.fragment(parallel=True)
def outer():
    st.text("outer")

    @st.fragment(parallel=True)
    def inner():
        time.sleep(0.5)
        st.text("inner")

    inner()


outer()
"""


async def capture_timed(port: int) -> tuple[list, float]:
    """The page after two runs, and how long the second took."""
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(url, subprotocols=["streamlit"], origin=origin) as ws:
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        await ws.send(rerun.SerializeToString())
        await receive_run(ws)
        start = time.monotonic()
        await ws.send(rerun.SerializeToString())
        run = await receive_run(ws)
        return run, time.monotonic() - start


def test_parallel_fragments_match_streamlit(tmp_path):
    def capture_all(module, command):
        app = tmp_path / "app.py"
        app.write_text(PARALLEL_SCRIPT.format(module=module), encoding="utf-8")
        port = free_port()
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            return asyncio.run(capture_timed(port))

    expected, expected_time = capture_all("streamlit", STREAMLIT)
    actual, actual_time = capture_all("blitnoi", BLITNOI)
    assert_same_runs([actual], [expected])
    # Two fragments of a second each ran side by side.
    assert expected_time < 1.8, expected_time
    assert actual_time < 1.8, actual_time


PARALLEL_STOP_SCRIPT = """\
import time

import {module} as st


@st.fragment(parallel=True)
def first():
    st.text("first")
    st.stop()


@st.fragment(parallel=True)
def second():
    time.sleep(0.3)
    st.text("second, after the stop")


first()
second()
st.text("main")
"""


def test_a_stop_in_a_parallel_fragment_ends_the_others_like_streamlit(tmp_path):
    # Streamlit 1.66: the other fragments stop at their next element. How
    # far the main thread got when the stop came depends on the threads'
    # timing, so only what the fragments show is compared.
    expected = runs("streamlit", STREAMLIT, PARALLEL_STOP_SCRIPT, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, PARALLEL_STOP_SCRIPT, [{}], tmp_path)

    for shown in (str(expected), str(actual)):
        assert "first" in shown
        assert "second, after the stop" not in shown


APP_MAIN_SCRIPT = """\
import {module} as st

st.text(repr(st.secrets["token"]))
st.text(repr(st.secrets["files"]["kept"]))
if st.button("Fail"):
    raise ValueError("boom")
"""

APP_LAUNCHER = """\
import {module} as st


def handle(error):
    st.error(f"handled: {{error}}")
    return True


app = st.App(
    "main.py",
    secrets={{"token": "abc", "files": {{"kept": "no"}}}},
    on_script_error=handle,
)
"""

APP_ROUTES_LAUNCHER = """\
from starlette.responses import JSONResponse
from starlette.routing import Route

import {module} as st


async def ping(request):
    return JSONResponse({{"ok": True, "path": request.url.path}})


app = st.App("main.py", routes=[Route("/api/ping", ping)])
"""

APP_RUN_LAUNCHER = (
    APP_LAUNCHER
    + """
if __name__ == "__main__":
    app.run(config={{"server.port": {port}, "server.headless": True}})
"""
)

# For an ASGI server started directly, relative script paths resolve against
# the working directory.
APP_UVICORN_LAUNCHER = APP_ROUTES_LAUNCHER.replace('"main.py"', "{main!r}")


def with_pages_named(exchanges):
    """The exchanges, with the app's page, which a path no route takes gets,
    as one name: each server serves its own frontend's, built differently,
    with the same status and headers."""
    return [
        (
            *exchange[:-1],
            b"THE APP'S PAGE"
            if exchange[-1] and b'<div id="root">' in exchange[-1]
            else exchange[-1],
        )
        for exchange in exchanges
    ]


def test_app_matches_streamlit(tmp_path):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "secrets.toml").write_text(
        'token = "from file"\n[files]\nkept = "yes"\n', encoding="utf-8"
    )
    interactions = [{"Fail": lambda state: setattr(state, "trigger_value", True)}]

    def capture_all(module, command, launcher_source, launch):
        (tmp_path / "main.py").write_text(
            APP_MAIN_SCRIPT.format(module=module), encoding="utf-8"
        )
        port = free_port()
        launcher = tmp_path / "launcher.py"
        launcher.write_text(
            launcher_source.format(
                module=module,
                port=port,
                main=str(tmp_path / "main.py"),
            ),
            encoding="utf-8",
        )
        if launch == "run":
            args = [sys.executable, "-m", *command, str(launcher)]
            args += ["--server.port", str(port)]
        elif launch == "uvicorn":
            args = [sys.executable, "-m", "uvicorn", "launcher:app"]
            args += ["--app-dir", str(tmp_path), "--port", str(port)]
        else:
            args = [sys.executable, str(launcher)]
        with server(args, port):
            runs = asyncio.run(capture(port, interactions))
            exchanges = http_exchanges(
                port,
                [("GET", "/api/ping", {}), ("GET", "/_stcore/health", {})],
            )
            return runs, exchanges

    for launcher_source, launch in (
        (APP_LAUNCHER, "run"),
        (APP_ROUTES_LAUNCHER, "run"),
        (APP_RUN_LAUNCHER, "python"),
        (APP_UVICORN_LAUNCHER, "uvicorn"),
    ):
        expected = capture_all("streamlit", STREAMLIT, launcher_source, launch)
        actual = capture_all("blitnoi", BLITNOI, launcher_source, launch)
        assert_same_runs(actual[0], expected[0])
        assert with_pages_named(actual[1]) == with_pages_named(expected[1]), (
            launcher_source
        )


def test_app_errors_match_streamlit(tmp_path):
    script = tmp_path / "check.py"
    script.write_text(
        """\
import sys

from starlette.routing import Route

import {module} as st


def attempt(action):
    try:
        action()
    except Exception as error:
        print(f"{{type(error).__name__}}: {{error}}")


async def endpoint(request):
    return None


attempt(lambda: st.App("main.py", routes=[Route("/_stcore/mine", endpoint)]))
attempt(lambda: st.App("main.py", routes=[Route("/media", endpoint)]))
attempt(lambda: st.App("main.py", secrets=["not", "a", "mapping"]))
attempt(lambda: st.App("main.py").run(config={{"server.nope": 1}}))
attempt(lambda: st.App("main.py").run(config={{"server.cookieSecret": "x"}}))
attempt(lambda: st.App("main.py").run(config=[1]))
app = st.App("main.py", secrets={{"a": 1}})
print(repr((app.script_path, app.state)))
""",
        encoding="utf-8",
    )

    def run(module):
        source = script.read_text(encoding="utf-8").replace("{module}", module)
        path = tmp_path / f"check_{module}.py"
        path.write_text(source.replace("{{", "{").replace("}}", "}"), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(path)],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=tmp_path,
            check=False,
        )
        return result.stdout

    expected = run("streamlit")
    assert "conflicts with reserved Streamlit route" in expected
    assert run("blitnoi") == expected


V2_SCRIPT = """\
import pandas as pd

import {module} as st

counter = st.components.v2.component(
    "counter",
    html="<button>+1</button>",
    css="button {{ color: red; }}",
    js="export default function(component) {{ }}",
)
empty = st.components.v2.component("empty")


def changed():
    st.session_state.setdefault("log", []).append("value changed")


def clicked():
    st.session_state.setdefault("log", []).append("clicked")


result = counter(
    key="c",
    data={{"label": "Count", "frame": pd.DataFrame({{"a": [1, 2]}})}},
    default={{"value": 0}},
    on_value_change=changed,
    on_clicked_change=clicked,
)
st.text(repr(dict(result)))
st.text(repr(dict(st.session_state["c"])))
st.text(repr(st.session_state.get("log")))
st.text(repr(sorted(st.session_state.keys())))
st.text(repr(dict(empty(data=[1, 2, 3], height=200))))
st.text(repr(dict(empty(data=b"raw", key="b"))))
st.text(repr(dict(empty(data=pd.DataFrame({{"x": [1]}}), key="d"))))
st.text(repr(dict(empty(data="just text", key="e", width=300))))


def attempt(action):
    try:
        action()
    except Exception as error:
        st.text(f"{{type(error).__name__}}: {{error}}")


attempt(lambda: counter(key="x1", on__change=lambda: None))
attempt(lambda: counter(key="x2", default={{"nope": 1}}, on_value_change=lambda: None))
attempt(lambda: st._bidi_component("missing"))
attempt(lambda: empty(key="x3", data=object()))
attempt(lambda: st.components.v2.component("files", js="index.js"))
attempt(lambda: st.components.v2.component("bad", css=5))
"""


def _set_trigger(state):
    state.id = f"$$STREAMLIT_INTERNAL_KEY_{state.id}__events"
    state.json_trigger_value = '[{"event": "clicked", "value": "yes"}]'


def test_components_v2_match_streamlit(tmp_path):
    interactions = [
        {"key:c": lambda state: setattr(state, "json_value", '{"value": 5}')},
        {"key:c": _set_trigger},
        {},
    ]
    requests = [
        ("GET", "/_stcore/bidi-components/counter/index.js", {}),
        ("GET", "/_stcore/bidi-components/missing/index.js", {}),
        ("GET", "/_stcore/bidi-components/counter", {}),
        ("OPTIONS", "/_stcore/bidi-components/counter/index.js", {}),
    ]

    def capture_all(module, command):
        app = tmp_path / "app.py"
        app.write_text(V2_SCRIPT.format(module=module), encoding="utf-8")
        port = free_port()
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            return asyncio.run(capture(port, interactions)), http_exchanges(
                port, requests
            )

    expected = capture_all("streamlit", STREAMLIT)
    actual = capture_all("blitnoi", BLITNOI)
    assert_same_runs(actual[0], expected[0])
    assert actual[1] == expected[1]


INSTALLED_V2_SCRIPT = """\
import {module} as st

counter = st.components.v2.component(
    "streamlit-mypkg.counter", js="index.js", css="*.css", html="<div></div>"
)
st.text(repr(dict(counter(key="k"))))


def attempt(action):
    try:
        action()
    except Exception as error:
        st.text(f"{{type(error).__name__}}: {{error}}")


attempt(lambda: st.components.v2.component("streamlit-mypkg.counter", js="../x.js"))
attempt(lambda: st.components.v2.component("streamlit-mypkg.counter", js="no*.js"))
attempt(lambda: st.components.v2.component("streamlit-mypkg.counter", css="/abs.css"))
"""


def test_installed_components_v2_match_streamlit(tmp_path, monkeypatch):
    # An installed package that declares a component and its assets.
    site = tmp_path / "site"
    package = site / "streamlit_mypkg"
    (package / "assets").mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "assets" / "index.js").write_text(
        "export default function() {}", encoding="utf-8"
    )
    (package / "assets" / "style.css").write_text(
        "p { color: blue; }", encoding="utf-8"
    )
    (package / "assets" / "page.html").write_text("<p>hi</p>", encoding="utf-8")
    (site / "pyproject.toml").write_text(
        '[project]\nname = "streamlit-mypkg"\nversion = "0.1.0"\n\n'
        "[tool.streamlit.component]\n"
        'components = [{ name = "counter", asset_dir = "assets" }]\n',
        encoding="utf-8",
    )
    dist_info = site / "streamlit_mypkg-0.1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: streamlit-mypkg\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([str(site), os.environ["PYTHONPATH"]])
    )
    base = "/_stcore/bidi-components/streamlit-mypkg.counter"
    requests = [
        ("GET", f"{base}/index.js", {}),
        ("GET", f"{base}/style.css", {}),
        ("GET", f"{base}/page.html", {}),
        ("GET", f"{base}/missing.js", {}),
        ("GET", f"{base}/", {}),
        ("GET", "/_stcore/bidi-components/streamlit-mypkg.other/index.js", {}),
    ]

    def capture_all(module, command):
        app = tmp_path / "app.py"
        app.write_text(INSTALLED_V2_SCRIPT.format(module=module), encoding="utf-8")
        port = free_port()
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            return asyncio.run(capture(port, [])), http_exchanges(port, requests)

    expected = capture_all("streamlit", STREAMLIT)
    actual = capture_all("blitnoi", BLITNOI)
    assert expected[1][0][2] == 200, "the asset is served"
    assert_same_runs(actual[0], expected[0])
    assert actual[1] == expected[1]


PDF_SCRIPT = """\
import io
import pathlib

import {module} as st

here = pathlib.Path(__file__).parent
document = here / "doc.pdf"
st.pdf(document.read_bytes())
st.pdf(str(document), height=300)
st.pdf(document, height="stretch", key="viewer")
st.pdf(io.BytesIO(b"%PDF-1.4 buffer"))
with open(here / "other.pdf", "rb") as opened:
    st.pdf(opened)
st.pdf("  https://example.com/sample.pdf  ", height=600)
with st.container(border=True):
    st.pdf(b"%PDF-1.4 inside")
column, _ = st.columns(2)
column.pdf(b"%PDF-1.4 column")
st.sidebar.pdf(b"%PDF-1.4 sidebar")
st.text("after")


def attempt(label, action):
    try:
        st.text(f"{{label}}: {{action()!r}}")
    except Exception as error:
        st.text(f"{{label}}: {{type(error).__name__}}: {{error}}")


attempt("none", lambda: st.pdf(None))
attempt("number", lambda: st.pdf(5))
attempt("bytearray", lambda: st.pdf(bytearray(b"%PDF")))
attempt("missing", lambda: st.pdf(here / "missing.pdf"))
attempt("empty", lambda: st.pdf(""))
attempt("data uri", lambda: st.pdf("data:application/pdf;base64,JVBERg=="))
attempt("zero height", lambda: st.pdf(b"%PDF", height=0))
attempt("content height", lambda: st.pdf(b"%PDF", height="content"))
attempt("duplicate key", lambda: st.pdf(b"%PDF", key="viewer"))
"""


def test_pdf_matches_streamlit(tmp_path):
    (tmp_path / "doc.pdf").write_bytes(b"%PDF-1.4\n1 0 obj << >> endobj\n%%EOF\n")
    (tmp_path / "other.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    base = "/_stcore/bidi-components/streamlit-pdf.pdf_viewer"
    requests = [
        ("GET", f"{base}/assets/workers/pdf.worker.min.mjs", {}),
        ("GET", f"{base}/assets/cmaps/UniJIS2004-UTF8-H.bcmap", {}),
        ("GET", f"{base}/assets/standard_fonts/LiberationSans-Regular.ttf", {}),
        ("GET", f"{base}/assets/missing.js", {}),
        ("GET", f"{base}/../pyproject.toml", {}),
    ]

    def capture_all(module, command):
        app = tmp_path / "app.py"
        app.write_text(PDF_SCRIPT.format(module=module), encoding="utf-8")
        port = free_port()
        with server(
            [sys.executable, "-m", *command, str(app), "--server.port", str(port)],
            port,
        ):
            return asyncio.run(capture(port, [])), http_exchanges(port, requests)

    expected = capture_all("streamlit", STREAMLIT)
    actual = capture_all("blitnoi", BLITNOI)
    assert expected[1][0][2] == 200, "the worker is served"
    viewers = [
        delta
        for _, delta in expected[0][0]
        if delta.WhichOneof("type") == "new_element"
        and delta.new_element.WhichOneof("type") == "bidi_component"
    ]
    assert len(viewers) == 9, "every viewer is shown"
    assert_same_runs(actual[0], expected[0])
    assert actual[1] == expected[1]


def test_pdf_without_the_component_fails_like_streamlit(tmp_path, monkeypatch):
    # A module named `streamlit_pdf` that cannot be found hides the package.
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "sitecustomize.py").write_text(
        "import sys\nsys.modules['streamlit_pdf'] = None\n", encoding="utf-8"
    )
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([str(hidden), os.environ["PYTHONPATH"]])
    )
    script = """\
import {module} as st

try:
    st.pdf(b"%PDF-1.4")
except Exception as error:
    st.text(f"{{type(error).__name__}}: {{error}}")
"""
    expected = runs("streamlit", STREAMLIT, script, [{}], tmp_path)
    actual = runs("blitnoi", BLITNOI, script, [{}], tmp_path)
    assert "streamlit-pdf" in expected[0][-1][1].new_element.text.body
    assert_same_runs(actual, expected)


def test_unix_sockets_fail_like_streamlit(tmp_path):
    app = tmp_path / "app.py"
    app.write_text("x = 1\n", encoding="utf-8")
    address = f"unix://{tmp_path / 'app.sock'}"
    for command in (STREAMLIT, BLITNOI):
        result = subprocess.run(
            [sys.executable, "-m", *command, str(app), "--server.address", address],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode != 0, result
        assert "Unix sockets are not supported with Starlette currently." in (
            result.stderr
        )


LAZY_SCRIPT = """\
import numpy as np
import pandas as pd
import pyarrow as pa

import {module} as st

big = pd.DataFrame(
    {{"n": np.arange(3000), "label": [f"row {{i:04}}" for i in range(3000)]}}
)
st.dataframe(big, lazy=True)
st.dataframe(big.head(500), lazy=True)
st.dataframe(pa.Table.from_pandas(big), lazy=True)
st.dataframe(big.set_index("label"), lazy=True)
st.dataframe(big, lazy=False, height=200)
st.dataframe(big.to_dict("list"), lazy=True)
st.dataframe({{"a": [1, 2]}}, lazy=True)
st.dataframe(pd.DataFrame({{"n": np.arange(150_001)}}))

columns = pd.MultiIndex.from_tuples([("a", "b"), ("a", "c")])
for label, action in [
    ("styler", lambda: st.dataframe(big.style, lazy=True)),
    ("selection", lambda: st.dataframe(big, lazy=True, on_select="rerun")),
    ("columns", lambda: st.dataframe(pd.DataFrame([[1, 2]], columns=columns), lazy=True)),
]:
    try:
        action()
    except Exception as error:
        st.text(f"{{label}}: {{type(error).__name__}}: {{error}}")
"""

_ASCENDING, _DESCENDING = 1, 2
# (lazy dataframe, in page order, or a source id; offset; limit; sort), and a
# session of its own for the last one. A browser asks for at most 10,000 rows
# at a time, which Blitnoï's endpoint holds it to.
LAZY_REQUESTS = [
    (0, 1000, 1000, None),
    (0, 0, 50, ("n", _DESCENDING)),
    (0, 2990, 1000, None),
    (0, 5000, 10, None),
    (1, 1000, 5, None),
    (2, 0, 5, ("label", _ASCENDING)),
    (2, 0, 5, ("missing", _ASCENDING)),
    (3, 0, 5, None),
    (4, 145_000, 10_000, ("n", _DESCENDING)),
    ("nope", 0, 5, None),
]


def without_source_ids(delta):
    """The delta of a lazy dataframe, without the random id of its source."""
    if delta.new_element.dataframe.HasField("lazy_data"):
        delta = type(delta).FromString(delta.SerializeToString())
        delta.new_element.dataframe.lazy_data.source_id = ""
    return delta


def readable_chunk(chunk):
    """The rows of a chunk, as its Arrow table reads: the bytes of a sorted
    slice differ with how it was cut, not what it holds."""
    import pyarrow as pa

    table = pa.ipc.open_stream(chunk.arrow_data.data).read_all()
    chunk.arrow_data.data = b""
    return (
        chunk,
        table.schema.to_string(show_schema_metadata=True),
        table.to_pydict(),
    )


async def lazy_chunk(ws, request, session_id: str):
    """The rows a browser gets for `request`, without their source id, or
    "refused": Streamlit's browser asks on the socket, and gets an error
    for a selection it refuses; Blitnoï's resolves it over HTTP (S-30),
    which refuses it with an error status."""
    chunk = request.backend_operation_request.dataframe_chunk
    if isinstance(ws, session_socket.SessionSocket):
        status, body = await ws.dataframe_chunk(chunk, session_id)
        if status != 200:
            return "refused"
        response = type(ForwardMsg().backend_operation_response.dataframe_chunk)()
        response.ParseFromString(body)
        response.source_id = ""
        return readable_chunk(response)
    await ws.send(request.SerializeToString())
    while True:
        message = ForwardMsg()
        message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
        response = message.backend_operation_response
        if (
            message.WhichOneof("type") == "backend_operation_response"
            and response.request_id == request.backend_operation_request.request_id
        ):
            if not response.HasField("dataframe_chunk"):
                return "refused"
            response.dataframe_chunk.source_id = ""
            return readable_chunk(response.dataframe_chunk)


async def capture_lazy(port: int) -> tuple[list, list]:
    """Runs the script, then asks for rows of its lazy dataframes; returns
    the run and the responses, without source ids."""
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(url, subprotocols=["streamlit"], origin=origin) as ws:
        rerun = BackMsg()
        rerun.rerun_script.SetInParent()
        await ws.send(rerun.SerializeToString())
        session_id = ""
        deltas = {}
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
            kind = message.WhichOneof("type")
            if kind == "new_session":
                session_id = message.new_session.initialize.session_id
            elif kind == "delta":
                deltas[tuple(message.metadata.delta_path)] = message.delta
            elif kind == "script_finished":
                break
        run = sorted(deltas.items())
        sources = [
            delta.new_element.dataframe.lazy_data.source_id
            for _, delta in run
            if delta.new_element.dataframe.HasField("lazy_data")
        ]
        responses = []
        requests = [*LAZY_REQUESTS, (0, 0, 5, None)]
        for number, (source, offset, limit, sort) in enumerate(requests):
            request = BackMsg()
            operation = request.backend_operation_request
            operation.request_id = f"request-{number}"
            last = number == len(requests) - 1
            operation.session_id = "another-session" if last else session_id
            chunk = operation.dataframe_chunk
            chunk.source_id = sources[source] if isinstance(source, int) else source
            chunk.offset = offset
            chunk.limit = limit
            if sort is not None:
                chunk.sort.column, chunk.sort.direction = sort
            responses.append(await lazy_chunk(ws, request, operation.session_id))
        return [(path, without_source_ids(delta)) for path, delta in run], responses


def lazy_flow(module: str, command: list[str], tmp_path) -> tuple[list, list]:
    app = tmp_path / "app.py"
    app.write_text(LAZY_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()
    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        return asyncio.run(capture_lazy(port))


def test_lazy_dataframes_match_streamlit(tmp_path):
    expected_run, expected_responses = lazy_flow("streamlit", STREAMLIT, tmp_path)
    actual_run, actual_responses = lazy_flow("blitnoi", BLITNOI, tmp_path)

    # Five lazy dataframes, three eager ones and three errors.
    lazy = [d for _, d in expected_run if d.new_element.dataframe.HasField("lazy_data")]
    assert len(lazy) == 5
    assert len(expected_run) == 11
    assert_same_runs([actual_run], [expected_run])
    # Rows, empty tables past the end, and refusals for unknown sources and
    # other sessions.
    assert expected_responses.count("refused") == 2
    # Blitnoï's browser asks for rows over HTTP (S-30), whose selection is
    # checked: a sort on a column the table has not is refused, where
    # Streamlit leaves the rows in their order. No browser asks for one.
    sorts = [request[3] for request in LAZY_REQUESTS]
    unknown = sorts.index(("missing", _ASCENDING))
    assert actual_responses[unknown] == "refused"
    assert expected_responses[unknown] != "refused"
    for number, (got, want) in enumerate(
        zip(actual_responses, expected_responses, strict=True)
    ):
        if number != unknown:
            assert got == want, f"response {number} differs:\n{got}\n---\n{want}"


APPTEST_SCENARIOS = [
    "widgets",
    "elements",
    "control",
    "fragments",
    "from_function",
    "pages",
    "navigation",
    "upload",
    "config",
    "forms",
    "lookups",
    "bound",
    "ignored",
    "collections",
]


def apptest_output(module: str, scenario: str, tmp_path) -> str:
    """What an AppTest scenario of tests/apptest_scenarios.py shows."""
    runner = Path(__file__).with_name("apptest_scenarios.py")
    base = tmp_path / module
    base.mkdir()
    result = subprocess.run(
        [sys.executable, str(runner), module, str(base), scenario],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.parametrize("scenario", APPTEST_SCENARIOS)
def test_apptest_matches_streamlit(tmp_path, scenario):
    expected = apptest_output("streamlit", scenario, tmp_path)
    actual = apptest_output("blitnoi", scenario, tmp_path)
    assert expected.startswith("==")
    assert actual == expected


MESSAGE_CACHE_SCRIPT = """
import {module} as st

st.code("value = 1\\n" * 2000)
st.markdown("A small element, never cached.")
"""


async def capture_message_cache(port: int) -> list[list]:
    """Runs the script twice: then as a browser that cached the large
    elements of the first run. Returns each run's element messages, as
    (delta path, type, hash, reference, cacheable)."""
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(url, subprotocols=["streamlit"], origin=origin) as ws:

        async def run(cached_hashes: list[str]) -> list[tuple]:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            rerun.rerun_script.cached_message_hashes.extend(cached_hashes)
            await ws.send(rerun.SerializeToString())
            messages = []
            while True:
                message = ForwardMsg()
                message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
                kind = message.WhichOneof("type")
                if kind in {"delta", "ref_hash"}:
                    messages.append(
                        (
                            tuple(message.metadata.delta_path),
                            kind,
                            message.hash,
                            message.ref_hash,
                            message.metadata.cacheable,
                        )
                    )
                elif kind == "script_finished":
                    return messages

        first = await run([])
        second = await run([digest for *_, digest, _, cacheable in first if cacheable])
        return [first, second]


async def capture_payload_references(port: int) -> list[tuple]:
    """Runs the script twice on Blitnoï's session protocol: returns each
    run's page, and its changes as (operation, path, references)."""
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(url, subprotocols=["streamlit"], origin=origin) as ws:
        results = []
        for _ in range(2):
            ws.operations = []
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            page = await receive_run(ws)
            changes = []
            for operation in ws.operations:
                change = operation.WhichOneof("change")
                if change in {"insert", "replace"}:
                    node = getattr(operation, change)
                    changes.append(
                        (change, tuple(node.path), len(node.content.payloads))
                    )
                elif change == "keep":
                    keep = operation.keep
                    spans = sum(span.last - span.first + 1 for span in keep.ranges)
                    changes.append((change, len(keep.keys) + spans))
            results.append((page, changes))
        return results


def message_cache_runs(module: str, command: list[str], tmp_path) -> list[list]:
    app = tmp_path / "app.py"
    app.write_text(MESSAGE_CACHE_SCRIPT.format(module=module), encoding="utf-8")
    port = free_port()
    with server(
        [sys.executable, "-m", *command, str(app), "--server.port", str(port)], port
    ):
        capture = (
            capture_message_cache
            if module == "streamlit"
            else (capture_payload_references)
        )
        return asyncio.run(capture(port))


def test_cached_elements_go_as_references_as_in_streamlit(tmp_path):
    expected = message_cache_runs("streamlit", STREAMLIT, tmp_path)
    actual = message_cache_runs("blitnoi", BLITNOI, tmp_path)

    first, second = expected
    # The code element is large enough to be cached, and comes back as a
    # reference to it; the markdown is not.
    assert [kind for _, kind, *_ in first] == ["delta", "delta"]
    assert [cacheable for *_, cacheable in first] == [True, False]
    assert [kind for _, kind, *_ in second] == ["ref_hash", "delta"]
    # Blitnoï's session protocol has no RefHash (docs/specs/session_protocol.md,
    # S-8, 6.6): the large element's body goes by a reference to its hash,
    # which the browser fetches and caches, the small one in the update, and
    # the next run keeps both without sending them again.
    (first_page, first_changes), (second_page, second_changes) = actual
    assert first_changes == [("insert", (0, 0), 1), ("insert", (0, 1), 0)]
    assert second_changes == [("keep", 2)]
    assert second_page == first_page
    assert [delta.new_element.WhichOneof("type") for _, delta in first_page] == [
        "code",
        "markdown",
    ]


ASYNC_COMPATIBILITY_SCRIPT = """\
import asyncio
import {module} as st

loop = asyncio.get_event_loop()
st.text(str(loop.is_running()))
st.text(str(st.session_state.setdefault('loop', loop) is loop))

async def direct():
    await asyncio.sleep(0)
    st.text('own loop')
asyncio.run(direct())
try:
    asyncio.get_event_loop()
except RuntimeError:
    st.text('cleared by asyncio.run')

@st.fragment
async def panel():
    await asyncio.sleep(0)
    st.text('explicit fragment')
    return 7
st.write(asyncio.run(panel()))

async def pieces():
    yield 'one '
    yield 'two'
st.text(st.write_stream(pieces()))

if 'pending' not in st.session_state:
    async def leftover():
        await asyncio.sleep(0)
        st.session_state.completed = True
    st.session_state.pending = loop.create_task(leftover())
else:
    loop.run_until_complete(asyncio.sleep(0))
st.text(str(st.session_state.pending.done()))
"""


@pytest.mark.parametrize("native", ["true", "false"])
def test_plain_asyncio_patterns_keep_164_parity(tmp_path, native):
    expected = runs("streamlit", STREAMLIT, ASYNC_COMPATIBILITY_SCRIPT, [{}], tmp_path)
    actual = runs(
        "blitnoi",
        [*BLITNOI, "--blitnoi.runner.nativeAsyncio", native],
        ASYNC_COMPATIBILITY_SCRIPT,
        [{}],
        tmp_path,
    )
    assert len(expected[0]) > 6
    assert_same_runs(actual, expected)


def test_multiselect_duplicate_labels_match_streamlit(tmp_path):
    script = """
import {module} as st
options = [1, 2, 3]
chosen = st.multiselect(
    "Duplicates", options, default=[2], key="duplicates", accept_new_options=True,
    format_func=lambda value: "same" if value in (1, 2) else str(value),
)
st.text(repr(chosen))
"""
    interactions = [
        {
            "key:duplicates": lambda state: state.string_array_value.data.extend(
                ["3", "same", "new"]
            )
        },
        {"key:duplicates": lambda state: state.string_array_value.SetInParent()},
    ]
    expected = runs("streamlit", STREAMLIT, script, interactions, tmp_path)
    actual = runs("blitnoi", BLITNOI, script, interactions, tmp_path)
    assert [len(run) for run in expected] == [2, 2, 2]
    assert_same_runs(actual, expected)
