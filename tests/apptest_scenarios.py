# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Runs AppTest scenarios with the library named on the command line, and
prints what they show, normalized so that Streamlit's and Blitnoï's compare.

Usage: apptest_scenarios.py streamlit|blitnoi BASE_DIR SCENARIO...
"""

import importlib
import importlib.util
import os
import re
import sys
import tempfile
from datetime import date, time
from pathlib import Path

module = sys.argv[1]
base = Path(sys.argv[2])
AppTest = importlib.import_module(f"{module}.testing.v1").AppTest


def normalize(text: str) -> str:
    text = re.sub(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        "<uuid>",
        text,
    )
    text = re.sub(r"\$\$ID-[0-9a-f]{32}-", "$$ID-<id>-", text)
    text = re.sub(r"\b[0-9a-f]{32}\b", "<hash>", text)
    text = re.sub(r"0x[0-9a-f]+", "0x?", text)
    # The frames of the libraries themselves differ: only the script's compare.
    text = re.sub(
        r"""'File "[^"]*/(?:site-packages|python)/(?:streamlit|blitnoi)/[^']*'(, )?""",
        "",
        text,
    ).replace(", ]", "]")
    text = text.replace(str(base), "<base>")
    text = re.sub(re.escape(tempfile.gettempdir()) + r"/tmp\w+", "<tmp>", text)
    return re.sub(r"\b(streamlit|blitnoi)\b", "<module>", text)


def show(at, label: str) -> None:
    """The element tree, the value of each node, the session state and the
    query parameters."""
    print("==", label)
    print(normalize(repr(at._tree)))
    for node in at:
        try:
            value = node.value
        except Exception as error:  # noqa: BLE001
            value = f"<{type(error).__name__}>"
        print(" ", node.type, normalize(repr(value)))
    state = sorted(at.session_state.to_dict().items())
    print("state", normalize(repr(state)))
    print("query", at.query_params)


WIDGETS = """
import {module} as st
from datetime import date, time

st.title("Widgets")
if "clicks" not in st.session_state:
    st.session_state.clicks = 0


def bump():
    st.session_state.clicks += 1


st.button("Click", on_click=bump, key="b")
c = st.checkbox("Check", key="c")
t = st.toggle("Toggle", key="t")
ti = st.text_input("Text", "hi", key="ti")
ta = st.text_area("Area", key="ta")
ni = st.number_input("Num", 0, 10, 5, key="ni")
sb = st.selectbox("Sel", ["a", "b", "c"], index=1, key="sb", format_func=str.upper)
ms = st.multiselect("Multi", ["x", "y", "z"], default=["x"], key="ms")
r = st.radio("Radio", [1, 2, 3], key="r")
sl = st.slider("Slider", 0, 100, (10, 20), key="sl")
ss = st.select_slider("SS", ["lo", "mid", "hi"], value="mid", key="ss")
cp = st.color_picker("Color", "#00ff00", key="cp")
di = st.date_input("Date", date(2024, 1, 2), key="di")
tm = st.time_input("Time", time(8, 30), key="tm")
pills = st.pills("Pills", ["p1", "p2"], key="pl")
seg = st.segmented_control("Seg", ["s1", "s2"], key="sg")
st.write("values", c, t, ti, ta, ni, sb, ms, r, sl, ss, cp, di, tm, pills, seg)
st.write("clicks", st.session_state.clicks)
"""


def widgets() -> None:
    at = AppTest.from_string(WIDGETS.format(module=module)).run()
    show(at, "widgets initial")
    at.button(key="b").click()
    at.checkbox(key="c").check()
    at.toggle(key="t").set_value(True)
    at.text_input(key="ti").input("yo")
    at.text_area(key="ta").input("long")
    at.number_input(key="ni").increment()
    at.selectbox(key="sb").select("c")
    at.multiselect(key="ms").select("z").unselect("x")
    at.radio(key="r").set_value(3)
    at.slider(key="sl").set_range(30, 40)
    at.select_slider(key="ss").set_value("hi")
    at.color_picker(key="cp").pick("#123456")
    at.date_input(key="di").set_value(date(2025, 5, 6))
    at.time_input(key="tm").set_value(time(9, 15))
    at.button_group[0].set_value("p2")
    at.run()
    show(at, "widgets after")
    at.run()
    show(at, "widgets rerun")


ELEMENTS = """
import {module} as st
import pandas as pd

st.header("Header", divider=True)
st.subheader("Sub")
st.markdown("Some **md**")
st.caption("Cap")
st.latex("x^2")
st.divider()
st.code("print(1)")
st.text("plain")
st.json({{"a": [1, 2]}})
st.metric("Metric", 42, delta=-3)
st.info("info")
st.success("ok")
st.warning("warn")
st.error("err")
st.toast("toast!")
st.table(pd.DataFrame({{"a": [1, 2]}}))
st.dataframe(pd.DataFrame({{"b": [3, 4]}}))
left, right = st.columns(2)
left.write("left")
right.write("right")
tab1, tab2 = st.tabs(["One", "Two"])
tab1.write("in one")
with st.expander("More"):
    st.write("hidden")
with st.status("Working", state="complete"):
    st.write("done")
with st.chat_message("user"):
    st.write("hello")
st.sidebar.write("side")
st.exception(ValueError("shown"))
slot = st.empty()
slot.markdown("waiting")
with slot.container():
    st.write("arrived")
kept = st.empty()
kept.markdown("still waiting")
"""


def elements() -> None:
    at = AppTest.from_string(ELEMENTS.format(module=module)).run()
    show(at, "elements")
    print("tabs", [tab.label for tab in at.tabs])
    print("columns", len(at.columns))
    print("expander", [e.label for e in at.expander])
    print("status", [s.label for s in at.status])
    print("chat", [c.name for c in at.chat_message])
    print("sidebar", [m.value for m in at.sidebar.markdown])
    print("dataframe", at.dataframe[0].value.to_dict())
    print("table", at.table[0].value.to_dict())
    print("metric", at.metric[0].value, at.metric[0].delta)
    print("toast", [t.value for t in at.toast])
    print("exception", [e.message for e in at.exception])


CONTROL = """
import time

import {module} as st

if "runs" not in st.session_state:
    st.session_state.runs = 0
st.session_state.runs += 1
st.write("preset", st.session_state.get("preset"))
st.write("query", st.query_params.to_dict())
st.write("secret", st.secrets.get("token"))
if st.session_state.runs < 2:
    st.rerun()
st.query_params["page"] = "2"
msg = st.chat_input("Say")
st.write("chat", msg)
if st.session_state.get("fail"):
    raise ValueError("boom")
if st.session_state.get("slow"):
    time.sleep(1)
if st.session_state.get("halt"):
    st.stop()
st.write("end")
"""


def control() -> None:
    at = AppTest.from_string(CONTROL.format(module=module))
    at.session_state["preset"] = 7
    at.query_params["q"] = "x"
    at.secrets["token"] = "abc"
    at.run()
    show(at, "control initial")
    at.chat_input[0].set_value("hi").run()
    show(at, "control chat")
    at.session_state["halt"] = True
    at.run()
    show(at, "control stop")
    at.session_state["halt"] = False
    at.session_state["fail"] = True
    at.run()
    print("exception", [e.message for e in at.exception])
    at.session_state["fail"] = False
    at.session_state["slow"] = True
    try:
        at.run(timeout=0.2)
    except RuntimeError as error:
        print("timeout", error)


FRAGMENTS = """
import {module} as st

if "full" not in st.session_state:
    st.session_state.full = 0
st.session_state.full += 1
st.write("full runs", st.session_state.full)


@st.fragment
def part():
    if "part" not in st.session_state:
        st.session_state.part = 0
    st.session_state.part += 1
    st.button("Again", key="again")
    st.write("part runs", st.session_state.part)
    if st.button("Rerun fragment", key="scoped"):
        st.rerun(scope="fragment")


part()

with st.form("f"):
    name = st.text_input("Name", key="fn")
    submitted = st.form_submit_button("Send")
st.write("form", name, submitted)
"""


def fragments() -> None:
    at = AppTest.from_string(FRAGMENTS.format(module=module)).run()
    show(at, "fragments initial")
    at.button(key="again").click().run()
    show(at, "fragment click")
    # AppTest reruns the whole script, where a fragment-scoped rerun fails.
    at.button(key="scoped").click().run()
    show(at, "fragment scoped rerun")
    at.run()
    show(at, "after the error")
    at.text_input(key="fn").input("Zed")
    next(b for b in at.button if b.label == "Send").click().run()
    show(at, "form submitted")
    print("by key", at.get_by_key("fn").value, len(at.get("text_input")))


def from_function() -> None:
    # A function in a file of its own, whose source names the library.
    path = base / module / "functions.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "def function_app(greeting, name='nobody'):\n"
        f"    import {module} as st\n\n"
        "    st.write(greeting, name)\n",
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("functions", path)
    functions = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(functions)
    at = AppTest.from_function(
        functions.function_app, args=("hello",), kwargs={"name": "Ada"}
    )
    at.run()
    show(at, "from_function")


def pages() -> None:
    root = base / module / "pages_app"
    (root / "pages").mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text(
        f"import {module} as st\nst.write('main')\n", encoding="utf-8"
    )
    (root / "pages" / "1_Other.py").write_text(
        f"import {module} as st\nst.write('other', st.session_state.get('x'))\n",
        encoding="utf-8",
    )
    at = AppTest.from_file(str(root / "main.py")).run()
    show(at, "pages main")
    at.session_state["x"] = 1
    at.switch_page("pages/1_Other.py").run()
    show(at, "pages other")


def navigation() -> None:
    root = base / module / "nav_app"
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text(
        f"import {module} as st\n"
        "pg = st.navigation([st.Page('home.py'), "
        "st.Page('settings.py', url_path='conf')])\n"
        "pg.run()\n",
        encoding="utf-8",
    )
    (root / "home.py").write_text(
        f"import {module} as st\nst.write('home')\n", encoding="utf-8"
    )
    (root / "settings.py").write_text(
        f"import {module} as st\nst.write('settings')\n"
        "if st.button('Home'):\n    st.switch_page('home.py')\n",
        encoding="utf-8",
    )
    at = AppTest.from_file(str(root / "main.py")).run()
    show(at, "nav home")
    at.switch_page("settings.py").run()
    show(at, "nav settings")
    at.button[0].click().run()
    show(at, "nav back")


UPLOAD = """
import {module} as st

files = st.file_uploader("Upload", accept_multiple_files=True, key="up")
for f in files or []:
    st.write(f.name, f.type, f.getvalue())
"""


def upload() -> None:
    at = AppTest.from_string(UPLOAD.format(module=module)).run()
    at.file_uploader[0].upload("a.txt", b"alpha", "text/plain").run()
    show(at, "upload")
    at.run()
    show(at, "upload kept")
    at.file_uploader[0].clear().run()
    show(at, "upload cleared")


CONFIG = """
import {module} as st
from {module} import config

st.text(st.get_option("server.maxUploadSize"))
st.text(st.get_option("theme.primaryColor"))
st.text(config.get_where_defined("server.maxUploadSize"))
"""


def config() -> None:
    """The config files of the current directory, read the first time an
    option is used, as without `streamlit run`."""
    folder = base / ".streamlit"
    folder.mkdir()
    (folder / "config.toml").write_text(
        '[server]\nmaxUploadSize = 150\n\n[theme]\nprimaryColor = "#123456"\n',
        encoding="utf-8",
    )
    os.chdir(base)
    at = AppTest.from_string(CONFIG.format(module=module)).run()
    show(at, "config")


FORMS = """
import {module} as st

with st.form("plain"):
    name = st.text_input("Name", key="name")
    picked = st.pills("Pick", ["a", "b"], selection_mode="multi", key="pick")
    st.form_submit_button("Send")
with st.form("cleared", clear_on_submit=True):
    choice = st.selectbox("Choice", [1, 2], format_func=lambda x: f"#{{x}}", key="ch")
    uploaded = st.file_uploader("File", key="file")
    st.form_submit_button("Send cleared")
outside = st.text_input("Outside", key="out")
st.write("values", name, picked, choice, uploaded is not None, outside)
"""


def forms() -> None:
    """Form values apply on submit only, and a clearing form sends its
    defaults on the next submit (Streamlit 1.65, #16972)."""
    at = AppTest.from_string(FORMS.format(module=module)).run()
    at.text_input(key="name").input("Ada")
    at.pills[0].set_value(None)
    at.selectbox(key="ch").set_value(2)
    at.file_uploader(key="file").upload("a.txt", b"hi", "text/plain")
    at.text_input(key="out").input("now")
    at.run()
    show(at, "forms staged")
    at.text_input(key="name").input("Ada")
    at.pills[0].set_value(["b"])
    at.button[0].click().run()
    show(at, "forms plain submitted")
    at.selectbox(key="ch").set_value(2)
    at.file_uploader(key="file").upload("a.txt", b"hi", "text/plain")
    at.button[1].click().run()
    show(at, "forms cleared submitted")
    at.run()
    show(at, "forms rerun")
    at.button[1].click().run()
    show(at, "forms cleared again")


LOOKUPS = """
import datetime as dt

import {module} as st

st.space()
st.space("stretch")
st.space(40)
st.space("xxlarge")
# A value of its own: "now" is another minute in the other library's run.
st.datetime_input("When", dt.datetime(2026, 1, 1, 12, 0), key="when")
st.pills("Pills", ["A", "B"], key="pills")
st.segmented_control("Seg", ["X", "Y"], key="seg")
with st.container(key="box"):
    st.space("large")
left, right = st.columns(2)
one, two = st.tabs(["One", "Two"])
st.expander("Iconed", icon=":material/check:")
with st.status("Working", state="error"):
    st.write("failed")
st.query_params["from_app"] = "bar"
"""


def lookups() -> None:
    """`get()` by attribute name (#17000), `st.space` (#17208), iconed
    expanders out of `at.status` (#17162), and single-valued query
    parameters (#17191)."""
    at = AppTest.from_string(LOOKUPS.format(module=module))
    at.query_params["x"] = "1"
    at.query_params["one"] = ["solo"]
    at.query_params["tags"] = ["a", "b"]
    at.query_params["empty"] = ""
    at.run()
    show(at, "lookups")
    print("space", [(s.size, s.value) for s in at.space], repr(at.space[0]))
    for name in (
        "datetime_input",
        "pills",
        "segmented_control",
        "container",
        "columns",
        "tabs",
        "space",
        "expander",
        "status",
    ):
        print("get", name, [node.type for node in at.get(name)])
    print("expander", [(e.label, e.icon) for e in at.expander])
    print("status", [(s.label, s.state) for s in at.status])
    at.run()
    print("query again", at.query_params)


BOUND = """
import datetime as dt

import {module} as st

tabs = st.tabs(["One", "Two", "Three"], key="tab", bind="query-params", default="Two")
st.write([t.open for t in tabs])
box = st.expander("More", key="more", bind="query-params")
st.write(box.open)
for name in ("checkbox", "toggle"):
    getattr(st, name)(name, key=name, on_change="ignore")
st.radio("Radio", ["a", "b"], key="radio", on_change="ignore")
st.multiselect("Multi", ["a", "b"], key="multi", on_change="ignore")
st.text_area("Area", key="area", on_change="ignore")
# Values of their own: today and now are another day or minute in the
# other library's run.
st.date_input("Date", dt.date(2026, 1, 1), key="date", on_change="ignore")
st.time_input("Time", dt.time(12, 0), key="time", on_change="ignore")
st.file_uploader("File", key="file", on_change="ignore")
"""


def bound() -> None:
    """Tabs and expanders bound to the URL (#16988, #15462), and the widgets
    that take `on_change="ignore"` in 1.65."""
    at = AppTest.from_string(BOUND.format(module=module))
    at.query_params["tab"] = "Three"
    at.query_params["more"] = "true"
    at.run()
    show(at, "bound from the URL")
    gone = AppTest.from_string(BOUND.format(module=module))
    gone.query_params["tab"] = "Four"
    gone.run()
    show(gone, "bound to a label that is gone")
    at.session_state["tab"] = "One"
    at.session_state["more"] = False
    at.run()
    show(at, "bound from the state")
    expander = at.expander[0].proto
    print("expander", expander.query_param_key, expander.default_expanded)
    print(
        "ignore", [w.proto.ignore_rerun for w in (*at.checkbox, *at.toggle, *at.radio)]
    )


IGNORED = """
import datetime as dt

import {module} as st

st.color_picker("Color", key="color", on_change="ignore")
st.datetime_input("When", dt.datetime(2026, 1, 1, 12, 0), key="when", on_change="ignore")
st.pills("Pills", ["a", "b"], key="pills", on_change="ignore")
st.segmented_control("Segments", ["a", "b"], key="segments", on_change="ignore")
st.feedback("stars", key="stars", on_change="ignore")
st.pagination(3, key="page", on_change="ignore")
st.data_editor([1, 2], key="editor", on_change="ignore")
st.camera_input("Camera", key="camera", on_change="ignore")
st.audio_input("Audio", key="audio", on_change="ignore")
st.color_picker("Rerun", key="rerun")
st.write(st.session_state.color)
"""


def ignored() -> None:
    """The widgets that take `on_change="ignore"` in 1.66: the flag reaches
    the browser, and a value the browser sends with it is the script's."""
    at = AppTest.from_string(IGNORED.format(module=module), default_timeout=30)
    at.run()
    print("== ignored")
    for name in (
        "color_picker",
        "datetime_input",
        "pills",
        "segmented_control",
        "feedback",
        "pagination",
        "dataframe",
        "camera_input",
        "audio_input",
    ):
        print(name, [node.proto.ignore_rerun for node in at.get(name)])
    at.color_picker[0].pick("#ff0000")
    at.run()
    print("picked", at.color_picker[0].value, [m.value for m in at.markdown])


COLLECTIONS = """
import {module} as st

st.progress(0.25, text="load")
st.html("<b>hi</b>")
st.help(len)
st.link_button("Docs", "https://example.com", key="docs")
st.page_link("https://example.com", label="Example", query_params={{"x": "1"}})
page = st.pagination(5, key="pg")
st.write("page", page)
audio = st.audio_input("Rec", key="rec")
st.write("audio", audio.name if audio else None)
photo = st.camera_input("Cam", key="cam")
st.write("photo", photo.name if photo else None)
with st.form("f"):
    name = st.text_input("Name")
    st.form_submit_button("Go", key="go")
st.button("Plain")
st.write("name", name)
with st.expander("More", key="more"):
    st.write("inside")
st.tabs(["A", "B"], key="section")
if st.toggle("Show", key="show"):
    st.text_input("SKU", key="sku", persist_state="page")
"""


def collections() -> None:
    """The collections AppTest gains in 1.66: forms and their submit buttons
    (#17229), layouts by key (#17256), progress, html and help (#17280),
    link buttons and page links (#17308), pagination (#17322), audio and
    camera inputs (#17346, #17459), and page-scoped state kept on a
    same-page rerun (#17305)."""
    at = AppTest.from_string(COLLECTIONS.format(module=module))
    at.run()
    show(at, "collections")
    print("progress", [(p.value, p.text) for p in at.progress])
    print("html", [h.value for h in at.html])
    print("help", [(h.name, h.value) for h in at.help])
    print("link_button", at.link_button(key="docs").url, repr(at.link_button[0]))
    print("page_link", [(p.value, p.page, p.external) for p in at.page_link])
    print("forms", len(at.form), [b.label for b in at.form_submit_button])
    print("by key", at.expander(key="more").label, type(at.columns).__name__)
    for name in ("form", "form_submit_button", "help", "help_info", "pagination"):
        print("get", name, [node.type for node in at.get(name)])
    at.pagination[0].set_value(3)
    at.audio_input[0].set_value(("clip.wav", b"RIFF", "audio/wav"))
    at.camera_input[0].set_value(("photo.jpg", b"\xff\xd8", "image/jpeg"))
    at.run()
    at.text_input[0].set_value("Ada")
    at.form_submit_button[0].click().run()
    print("after", [m.value for m in at.markdown])
    at.toggle[0].set_value(True).run()
    at.text_input(key="sku").set_value("SKU-42").run()
    at.toggle[0].set_value(False).run()
    print("hidden", at.session_state["sku"])
    at.toggle[0].set_value(True).run()
    print("shown", at.text_input(key="sku").value)
    for method in ("set_value", "click"):
        try:
            getattr(at.link_button[0], method)()
        except Exception as error:  # noqa: BLE001
            print(method, type(error).__name__, normalize(str(error)))


for scenario in sys.argv[3:]:
    globals()[scenario]()
