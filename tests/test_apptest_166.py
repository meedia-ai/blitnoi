# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Parts adapted from Streamlit's
# `lib/tests/streamlit/testing/element_tree_test.py` for Blitnoï.
"""AppTest behaviors of Streamlit 1.66,
ported from Streamlit's own tests: forms and their submit buttons (#17229),
layout collections looked up by key (#17256), progress, html and help
(#17280), page-scoped state kept on a same-page rerun (#17305), link buttons
and page links (#17308), pagination (#17322), audio input (#17346) and
camera input (#17459)."""

from pathlib import Path
from typing import Any

import pytest

from blitnoi.testing.v1 import AppTest
from blitnoi.testing.v1.element_tree import (
    AppTestError,
    BlockList,
    Help,
    Html,
    LinkButton,
    PageLink,
    Progress,
)


@pytest.mark.parametrize(
    ("persist_clause", "kept_while_hidden", "value_after_show"),
    [
        (', persist_state="page"', True, "SKU-42"),
        (', persist_state="session"', True, "SKU-42"),
        ("", False, ""),
    ],
)
def test_page_persist_same_page_hide_show(
    persist_clause: str, kept_while_hidden: bool, value_after_show: str
) -> None:
    """A keyed text input keeps or drops its value when hidden and shown on the same page.

    The result follows persist_state.
    """
    script = (
        "import blitnoi as st\n"
        'if st.toggle("Show", key="show"):\n'
        f'    st.text_input("SKU", key="sku"{persist_clause})\n'
    )
    at = AppTest.from_string(script).run()
    at.toggle[0].set_value(True).run()
    at.text_input[0].set_value("SKU-42").run()
    at.toggle[0].set_value(False).run()
    if kept_while_hidden:
        assert at.session_state["sku"] == "SKU-42"
    else:
        assert "sku" not in at.session_state
    at.toggle[0].set_value(True).run()
    assert at.text_input[0].value == value_after_show


def test_switch_page_clears_page_persist_keeps_session(tmp_path: Path) -> None:
    """switch_page drops page persistence and keeps session persistence."""
    main_script = tmp_path / "main.py"
    other_page = tmp_path / "pages" / "other.py"
    other_page.parent.mkdir()
    main_script.write_text(
        "import blitnoi as st\n"
        'st.text_input("Page", key="page_sku", persist_state="page")\n'
        'st.text_input("Session", key="session_sku", persist_state="session")\n',
        encoding="utf-8",
    )
    other_page.write_text(
        'import blitnoi as st\nst.text("other")\n',
        encoding="utf-8",
    )

    at = AppTest.from_file(main_script).run()
    at.text_input(key="page_sku").set_value("SKU-42")
    at.text_input(key="session_sku").set_value("SESS-9")
    at.run()
    at.switch_page("pages/other.py").run()
    assert at.text[0].value == "other"
    assert "page_sku" not in at.session_state
    assert at.session_state["session_sku"] == "SESS-9"

    at.switch_page("main.py").run()
    assert at.text_input(key="page_sku").value == ""
    assert at.text_input(key="session_sku").value == "SESS-9"


def test_keyed_tabs_on_change_rerun_survives_child_run() -> None:
    """A keyed tab with on_change='rerun' stays selected after a child widget run."""
    at = AppTest.from_string(
        "import blitnoi as st\n"
        'a, b = st.tabs(["A", "B"], key="section", on_change="rerun")\n'
        "if b.open:\n"
        '    st.text_input("Note", key="note")\n'
    ).run()
    assert len(at.text_input) == 0

    at.session_state["section"] = "B"
    at.run()
    at.text_input[0].set_value("kept").run()
    assert at.session_state["section"] == "B"
    assert at.get_by_key("section").proto.tab_container.default_tab_index == 1
    assert at.text_input[0].value == "kept"


def test_page_persist_pages_directory_same_page_hide_show(tmp_path: Path) -> None:
    """A pages/ app keeps page persistence across a same-page hide and show."""
    app_script = tmp_path / "app.py"
    other_page = tmp_path / "pages" / "other.py"
    other_page.parent.mkdir()
    app_script.write_text(
        "import blitnoi as st\n"
        'if st.toggle("Show", key="show"):\n'
        '    st.text_input("SKU", key="sku", persist_state="page")\n',
        encoding="utf-8",
    )
    other_page.write_text(
        'import blitnoi as st\nst.text("other")\n',
        encoding="utf-8",
    )

    at = AppTest.from_file(app_script).run()
    at.toggle[0].set_value(True).run()
    at.text_input[0].set_value("SKU-42").run()
    at.toggle[0].set_value(False).run()
    assert at.session_state["sku"] == "SKU-42"
    at.toggle[0].set_value(True).run()
    assert at.text_input[0].value == "SKU-42"


def test_keyed_tabs_on_change_rerun_survives_child_run_in_navigation() -> None:
    """A keyed tab inside st.navigation stays selected after a child widget run."""

    def script():
        import blitnoi as st

        def home():
            b = st.tabs(["A", "B"], key="section", on_change="rerun")[1]
            if b.open:
                st.text_input("Note", key="note")

        st.navigation([st.Page(home, title="Home")]).run()

    at = AppTest.from_function(script).run()
    assert len(at.text_input) == 0

    at.session_state["section"] = "B"
    at.run()
    at.text_input[0].set_value("kept").run()
    assert at.session_state["section"] == "B"
    assert at.get_by_key("section").proto.tab_container.default_tab_index == 1
    assert at.text_input[0].value == "kept"


def test_keyed_tabs_on_change_rerun_survives_child_run_in_pages_directory(
    tmp_path: Path,
) -> None:
    """A keyed tab in a pages/ app stays selected after a child widget run."""
    app_script = tmp_path / "app.py"
    other_page = tmp_path / "pages" / "other.py"
    other_page.parent.mkdir()
    app_script.write_text(
        "import blitnoi as st\n"
        'a, b = st.tabs(["A", "B"], key="section", on_change="rerun")\n'
        "if b.open:\n"
        '    st.text_input("Note", key="note")\n',
        encoding="utf-8",
    )
    other_page.write_text(
        'import blitnoi as st\nst.text("other")\n',
        encoding="utf-8",
    )

    at = AppTest.from_file(app_script).run()
    assert len(at.text_input) == 0

    at.session_state["section"] = "B"
    at.run()
    at.text_input[0].set_value("kept").run()
    assert at.session_state["section"] == "B"
    assert at.get_by_key("section").proto.tab_container.default_tab_index == 1
    assert at.text_input[0].value == "kept"


def test_page_persist_before_navigation_same_page_hide_show() -> None:
    """A page-scoped input before st.navigation keeps its value when hidden and shown."""

    def script():
        import blitnoi as st

        def home():
            st.text("home")

        if st.toggle("Show", key="show"):
            st.text_input("SKU", key="sku", persist_state="page")

        st.navigation([st.Page(home, title="Home")]).run()

    at = AppTest.from_function(script).run()
    at.toggle[0].set_value(True).run()
    at.text_input[0].set_value("SKU-42").run()
    at.toggle[0].set_value(False).run()
    assert at.session_state["sku"] == "SKU-42"
    at.toggle[0].set_value(True).run()
    assert at.text_input[0].value == "SKU-42"


def test_progress_html_and_help() -> None:
    """``st.progress``, ``st.html``, and ``st.help`` are inspectable and not interactive.

    Help on a callable must not use the proto signature as ``.value``.
    """

    def script() -> None:
        import re

        import blitnoi as st

        @st.cache_data
        def cached_add(a, b, c, d, e, f, g, h):
            """Cached add."""
            return a

        def add(a, b, c, d, e, f, g, h):
            """Add some numbers."""
            return a

        class Dog:
            """A typical dog."""

        class Box:
            """A box."""

            def __init__(self, a, b, c, d, e, f, g, h, i, j):
                self.a = a

        item = Box(1, 2, 3, 4, 5, 6, 7, 8, 9, 10)

        st.progress(40, text="halfway")
        st.progress(0.25)
        st.sidebar.progress(10, text="side")
        st.html("<b>hi</b>")
        with st.container(key="box"):
            st.html("<i>nested</i>", unsafe_allow_javascript=True)
        st.help("Hello")
        st.help(add)
        st.help(Dog)
        st.help(len)
        st.help(st)
        st.help(re)
        st.help(item)
        st.help(cached_add)
        st.help("foo(bar)")

    at = AppTest.from_function(script).run()
    assert not at.exception

    assert at.progress.len == 3
    assert isinstance(at.progress[0], Progress)
    assert at.main.progress.len == 2
    assert at.sidebar.progress.len == 1
    assert [progress.value for progress in at.main.progress] == [40, 25]
    assert at.main.progress[0].text == "halfway"
    assert at.main.progress[1].text == ""
    assert at.sidebar.progress[0].value == 10
    assert at.sidebar.progress[0].text == "side"
    assert list(at.get("progress")) == list(at.progress)

    assert at.html.len == 2
    assert isinstance(at.html[0], Html)
    assert at.html[0].value == "<b>hi</b>"
    assert at.container("box").html[0].value == "<i>nested</i>"
    assert at.container("box").html[0].unsafe_allow_javascript is True
    assert list(at.get("html")) == list(at.html)

    assert at.help.len == 9
    assert isinstance(at.help[0], Help)
    assert list(at.get("help")) == list(at.help)
    assert list(at.get("help_info")) == list(at.help)
    assert {node.type for node in at.help} == {"help_info"}

    hello, add, dog, builtin_len, module, regex_mod, item, cached, quoted = at.help
    assert hello.value == "'Hello'"
    assert hello.name == ""
    assert hello.doc_string.startswith("str(")
    assert add.name == "add"
    assert add.value == "add"
    assert add.doc_string == "Add some numbers."
    assert "(" in add.proto.value
    assert dog.name == "Dog"
    assert dog.value == "Dog"
    assert dog.doc_string == "A typical dog."
    assert builtin_len.value == "len"
    assert builtin_len.proto.value == "builtins.len(obj, /)"
    assert module.name == "st"
    assert module.value == "blitnoi"
    # The branded docstring the app shows.
    assert module.doc_string.startswith("Blitnoï.")
    assert len(module.doc_string) > len(module.value)
    assert regex_mod.name == "re"
    assert regex_mod.value == "re"
    assert regex_mod.proto.value == ""
    assert len(regex_mod.doc_string) > len(regex_mod.value)
    assert item.name == "item"
    assert item.value == "item"
    assert item.proto.value.endswith("Box(a, b, c, d, e, f, g, h, i, j)")
    assert cached.name == "cached_add"
    assert cached.value == "cached_add"
    assert cached.proto.value.endswith("cached_add(a, b, c, d, e, f, g, h)")
    assert quoted.value == "'foo(bar)'"

    for node in (at.progress[0], at.html[0], at.help[0]):
        with pytest.raises(AppTestError, match="set_value"):
            node.set_value(1)
        with pytest.raises(AppTestError, match="click"):
            node.click()


def test_link_button_and_page_link_are_read_only() -> None:
    """``st.link_button`` and ``st.page_link`` are inspectable.

    ``.value`` stays the label, including ``on_click="rerun"`` link buttons
    and page links whose label is inferred from the page title. ``.click()``
    and ``.set_value()`` raise ``AppTestError``.
    """

    def script() -> None:
        import blitnoi as st

        def home() -> None:
            st.page_link(pages["other"])

        def other_body() -> None:
            st.write("other")

        pages = {
            "home": st.Page(home, title="Home", default=True),
            "other": st.Page(other_body, title="Other page", url_path="other"),
        }
        st.navigation(list(pages.values())).run()

        st.link_button(
            "Docs",
            "https://docs.streamlit.io",
            key="docs",
            help="Open docs",
            type="primary",
        )
        st.link_button("Home", "https://example.com")
        st.link_button(
            "Rerun",
            "https://example.com/rerun",
            key="rerun",
            on_click="rerun",
        )
        st.sidebar.link_button("Side", "https://example.com/side", key="side")
        st.page_link(
            "https://example.com",
            label="Example",
            query_params={"x": "1"},
        )
        with st.container(key="box"):
            st.page_link("https://streamlit.io", label="Streamlit", icon="🎈")

    at = AppTest.from_function(script).run()
    assert not at.exception

    assert at.link_button.len == 4
    assert isinstance(at.link_button[0], LinkButton)
    assert at.main.link_button.len == 3
    assert at.sidebar.link_button.len == 1
    docs = at.link_button(key="docs")
    assert docs.value == "Docs"
    assert docs.url == "https://docs.streamlit.io"
    assert docs.help == "Open docs"
    assert docs.key == "docs"
    assert at.link_button[1].value == "Home"
    assert at.link_button[1].key is None
    assert at.link_button[1].url == "https://example.com"
    rerun = at.link_button(key="rerun")
    assert rerun.value == "Rerun"
    assert rerun.url == "https://example.com/rerun"
    assert at.sidebar.link_button(key="side").value == "Side"
    assert list(at.get("link_button")) == list(at.link_button)
    assert {node.type for node in at.link_button} == {"link_button"}

    assert at.page_link.len == 3
    assert isinstance(at.page_link[0], PageLink)
    inferred, example, nested = at.page_link
    assert inferred.value == "Other page"
    assert inferred.page == "other"
    assert inferred.external is False
    assert inferred.key is None
    assert example.value == "Example"
    assert example.page == "https://example.com"
    assert example.external is True
    assert example.query_string == "x=1"
    assert nested.value == "Streamlit"
    assert nested.icon == "🎈"
    assert at.container("box").page_link[0].value == "Streamlit"
    assert list(at.get("page_link")) == list(at.page_link)

    assert repr(docs) == "LinkButton(key='docs')"
    assert repr(example) == "PageLink()"

    for node, click_hint in (
        (docs, "Playwright"),
        (rerun, "on_click"),
        (example, "switch_page"),
    ):
        with pytest.raises(AppTestError, match="set_value"):
            node.set_value("nope")
        with pytest.raises(AppTestError, match=click_hint):
            node.click()


def test_help_value_keeps_readable_reprs() -> None:
    """Parentheses in a readable repr stay on ``Help.value``.

    Parameter lists still use the captured name, including functions whose
    parameters all have defaults.
    """

    def script() -> None:
        import datetime
        from dataclasses import dataclass
        from decimal import Decimal

        import numpy as np

        import blitnoi as st

        class Point:
            """A point."""

            def __init__(self, x: int, y: int) -> None:
                self.x = x
                self.y = y

            def __repr__(self) -> str:
                return f"Point({self.x}, {self.y})"

        class Coordinate:
            """A coordinate whose repr looks like a parameter list."""

            def __init__(self, x: int, y: int) -> None:
                self.x = x
                self.y = y

            def __repr__(self) -> str:
                return "Coordinate(x, y)"

        class RetryBox:
            """Instance whose constructor has only unannotated defaults."""

            def __init__(self, timeout=5, retries=3):
                self.timeout = timeout
                self.retries = retries

        @dataclass
        class NamedPoint:
            """A named point."""

            x: int
            y: int

        def scale(x: int = 1, y: int = 2, z: int = 3) -> int:
            """Scale."""
            return x

        def gather(*args: int, **kwargs: str) -> None:
            """Gather."""
            return

        def slash(x: str = "\\") -> str:
            """Keep a trailing backslash default."""
            return x

        point = Point(1, 2)
        coord = Coordinate(1, 2)
        retry = RetryBox()
        named = NamedPoint(1, 2)
        moment = datetime.datetime(2020, 1, 2, 3, 4)
        day = datetime.date(2024, 1, 1)
        pair = (1, 2)
        span = range(10)
        arr = np.arange(1)
        amount = Decimal("1.5")
        unbounded = slice(None)

        st.help(point)
        st.help(coord)
        st.help(retry)
        st.help(named)
        st.help(moment)
        st.help(day)
        st.help(pair)
        st.help(span)
        st.help(arr)
        st.help(amount)
        st.help(unbounded)
        st.help(scale)
        st.help(gather)
        st.help(slash)

    at = AppTest.from_function(script).run()
    assert not at.exception
    (
        point,
        coord,
        retry,
        named,
        moment,
        day,
        pair,
        span,
        arr,
        amount,
        unbounded,
        scale,
        gather,
        slash,
    ) = at.help
    assert point.name == "point"
    assert point.value == "Point(1, 2)"
    assert coord.value == "Coordinate(x, y)"
    # Positional module-qualified signatures use the captured name (`item`).
    # An instance whose stored text is only unannotated defaults keeps it.
    assert retry.name == "retry"
    assert retry.value == retry.proto.value
    assert retry.proto.value.endswith("RetryBox(timeout=5, retries=3)")
    assert named.name == "named"
    assert named.value == "script.<locals>.NamedPoint(x=1, y=2)"
    assert moment.value == "datetime.datetime(2020, 1, 2, 3, 4)"
    assert day.value == "datetime.date(2024, 1, 1)"
    assert pair.value == "(1, 2)"
    assert span.value == "range(0, 10)"
    assert arr.name == "arr"
    assert arr.value == "array([0])"
    assert amount.value == "Decimal('1.5')"
    assert unbounded.name == "unbounded"
    assert unbounded.value == "slice(None, None, None)"
    assert scale.name == "scale"
    assert scale.value == "scale"
    assert "(x: int = 1, y: int = 2, z: int = 3)" in scale.proto.value
    assert gather.value == "gather"
    assert "*args: int" in gather.proto.value
    assert slash.value == "slash"
    assert "\\\\" in slash.proto.value


def test_audio_input_records_one_wav() -> None:
    """``st.audio_input`` accepts one WAV and keeps it across reruns."""

    def script():
        import blitnoi as st

        st.session_state.setdefault("changes", 0)

        def on_change() -> None:
            st.session_state.changes += 1

        audio = st.audio_input("Mic", key="mic", sample_rate=48000, on_change=on_change)
        st.sidebar.audio_input("Side", key="side", sample_rate=None)
        if audio is None:
            st.text("empty")
        else:
            st.text(f"name={audio.name}")
            st.text(f"type={audio.type}")
            st.text(f"bytes={audio.getvalue()!r}")

    at = AppTest.from_function(script).run()
    mic = at.audio_input(key="mic")
    assert mic.value is None
    assert mic.label == "Mic"
    assert mic.sample_rate == 48000
    assert at.sidebar.audio_input(key="side").sample_rate is None
    assert at.session_state["mic"] is None
    assert at.text[0].value == "empty"
    assert at.get("audio_input")[0] is mic

    at = mic.set_value(("clip.wav", b"RIFF", "audio/wav")).run()
    recorded = at.audio_input(key="mic").value
    assert recorded is not None
    assert recorded.name == "clip.wav"
    assert recorded.type == "audio/wav"
    assert recorded.getvalue() == b"RIFF"
    assert at.session_state["mic"].getvalue() == b"RIFF"
    assert at.session_state["changes"] == 1
    assert at.text[0].value == "name=clip.wav"
    assert at.text[2].value == "bytes=b'RIFF'"

    recorder = at.audio_input(key="mic")
    committed = recorder.value
    assert committed is not None
    assert committed.getvalue() == b"RIFF"
    recorder.upload("first.wav", b"one")
    recorder.upload("other.WAV", b"more", mime_type="Audio/WAV")
    assert recorder.value is committed
    recorder.run()
    assert at.audio_input(key="mic").value.name == "other.WAV"
    assert at.audio_input(key="mic").value.type == "audio/wav"
    assert at.audio_input(key="mic").value.getvalue() == b"more"
    assert at.session_state["changes"] == 2

    at.run()
    assert at.audio_input(key="mic").value.getvalue() == b"more"
    assert at.session_state["changes"] == 2

    recorder = at.audio_input(key="mic")
    recorder_repr = repr(recorder)
    assert recorder_repr.startswith("AudioInput(")
    assert "sample_rate=48000" in recorder_repr
    with pytest.raises(
        AppTestError, match=r"click\(\) is not supported for audio_input \(key='mic'\)"
    ):
        recorder.click()

    at.audio_input(key="mic").clear().run()
    assert at.audio_input(key="mic").value is None
    assert at.session_state["mic"] is None
    assert at.text[0].value == "empty"
    assert at.session_state["changes"] == 3


@pytest.mark.parametrize(
    ("value", "match"),
    [
        (("notes.txt", b"hi", "audio/wav"), r"\.wav"),
        (("clip.wav", b"hi", "text/plain"), "audio/wav"),
        (
            [("a.wav", b"a", "audio/wav"), ("b.wav", b"b", "audio/wav")],
            "list is not accepted",
        ),
        (("clip.wav", "RIFF", "audio/wav"), "Got tuple"),
        (b"raw-bytes", "Got bytes"),
    ],
    ids=["wrong_extension", "wrong_mime", "multiple_files", "str_content", "raw_bytes"],
)
def test_audio_input_rejects_invalid_recordings(value: Any, match: str) -> None:
    """Invalid recordings raise AppTestError and leave the widget empty."""

    def script():
        import blitnoi as st

        st.audio_input("Mic", key="mic")

    at = AppTest.from_function(script).run()
    with pytest.raises(AppTestError, match=match):
        at.audio_input(key="mic").set_value(value)
    assert at.audio_input(key="mic").value is None


def test_audio_input_disabled_rejects_update() -> None:
    """A disabled audio_input widget cannot accept a recording or be cleared."""

    at = AppTest.from_string(
        "import blitnoi as st\nst.audio_input('Mic', disabled=True, key='mic')\n"
    ).run()
    with pytest.raises(AppTestError, match="disabled"):
        at.audio_input(key="mic").upload("clip.wav", b"hi")
    with pytest.raises(AppTestError, match="disabled"):
        at.audio_input(key="mic").clear()


def test_audio_input_form_applies_only_on_submit() -> None:
    """A form recording stays uncommitted until submit.

    ``clear_on_submit`` clears it on the next submit.
    """

    def script() -> None:
        import blitnoi as st

        with st.form("rec-form", clear_on_submit=True):
            audio = st.audio_input("Mic")
            st.form_submit_button("Submit")
        st.button("Outside")
        st.text("yes" if audio is not None else "no")

    at = AppTest.from_function(script).run()
    at.audio_input[0].set_value(("a.wav", b"hi", "audio/wav")).run()
    assert at.text[0].value == "no"

    at.audio_input[0].set_value(("a.wav", b"hi", "audio/wav"))
    at.button[0].click().run()
    assert at.text[0].value == "yes"
    assert at.audio_input[0].value.getvalue() == b"hi"

    at.button[1].click().run()
    assert at.text[0].value == "yes"

    at.button[0].click().run()
    assert at.text[0].value == "no"


def test_camera_input_captures_one_jpeg() -> None:
    """One JPEG is committed on run, replaced by upload, kept across reruns, and cleared."""

    def script():
        import blitnoi as st

        st.session_state.setdefault("changes", 0)

        def on_change() -> None:
            st.session_state.changes += 1

        photo = st.camera_input(
            "Cam", key="cam", resolution="720p", on_change=on_change
        )
        st.sidebar.camera_input("Side", key="side")
        if photo is None:
            st.text("empty")
        else:
            st.text(f"name={photo.name}")
            st.text(f"type={photo.type}")
            st.text(f"bytes={photo.getvalue()!r}")

    at = AppTest.from_function(script).run()
    cam = at.camera_input(key="cam")
    assert cam.value is None
    assert cam.label == "Cam"
    assert cam.resolution == "720p"
    assert at.sidebar.camera_input(key="side").resolution is None
    assert at.session_state["cam"] is None
    assert at.text[0].value == "empty"
    assert at.get("camera_input")[0] is cam

    at = cam.set_value(("shot.jpg", b"jpeg", "image/jpeg")).run()
    captured = at.camera_input(key="cam").value
    assert captured is not None
    assert captured.name == "shot.jpg"
    assert captured.type == "image/jpeg"
    assert captured.getvalue() == b"jpeg"
    assert at.session_state["cam"].getvalue() == b"jpeg"
    assert at.session_state["changes"] == 1
    assert at.text[0].value == "name=shot.jpg"
    assert at.text[2].value == "bytes=b'jpeg'"

    camera = at.camera_input(key="cam")
    committed = camera.value
    assert committed is not None
    assert committed.getvalue() == b"jpeg"
    camera.upload("first.jpg", b"one")
    camera.upload("other.JPG", b"more", mime_type="Image/JPEG")
    assert camera.value is committed
    camera.run()
    replaced = at.camera_input(key="cam").value
    assert replaced is not None
    assert replaced.name == "other.JPG"
    assert replaced.type == "image/jpeg"
    assert replaced.getvalue() == b"more"
    assert at.session_state["changes"] == 2

    at.run()
    assert at.camera_input(key="cam").value.getvalue() == b"more"
    assert at.session_state["changes"] == 2

    camera = at.camera_input(key="cam")
    camera_repr = repr(camera)
    assert camera_repr.startswith("CameraInput(")
    assert "resolution='720p'" in camera_repr
    with pytest.raises(
        AppTestError, match=r"click\(\) is not supported for camera_input \(key='cam'\)"
    ):
        camera.click()

    at.camera_input(key="cam").clear().run()
    assert at.camera_input(key="cam").value is None
    assert at.session_state["cam"] is None
    assert at.text[0].value == "empty"
    assert at.session_state["changes"] == 3


@pytest.mark.parametrize(
    ("value", "match"),
    [
        (("shot.jpeg", b"hi", "image/jpeg"), r"\.jpg"),
        (("shot.jpg", b"hi", "image/png"), "image/jpeg"),
        (
            [("a.jpg", b"a", "image/jpeg"), ("b.jpg", b"b", "image/jpeg")],
            "list is not accepted",
        ),
        (("shot.jpg", "jpeg", "image/jpeg"), "Got tuple"),
        (b"raw-bytes", "Got bytes"),
    ],
    ids=[
        "jpeg_extension",
        "wrong_mime",
        "multiple_files",
        "str_content",
        "raw_bytes",
    ],
)
def test_camera_input_rejects_invalid_photos(value: Any, match: str) -> None:
    """Invalid photos raise AppTestError and leave the widget empty."""

    def script():
        import blitnoi as st

        st.camera_input("Cam", key="cam")

    at = AppTest.from_function(script).run()
    with pytest.raises(AppTestError, match=match):
        at.camera_input(key="cam").set_value(value)
    assert at.camera_input(key="cam").value is None


def test_camera_input_disabled_rejects_update() -> None:
    """A disabled camera_input widget cannot accept a photo or be cleared."""

    at = AppTest.from_string(
        "import blitnoi as st\nst.camera_input('Cam', disabled=True, key='cam')\n"
    ).run()
    with pytest.raises(AppTestError, match="disabled"):
        at.camera_input(key="cam").upload("shot.jpg", b"hi")
    with pytest.raises(AppTestError, match="disabled"):
        at.camera_input(key="cam").clear()


def test_camera_input_form_applies_only_on_submit() -> None:
    """A form photo stays uncommitted until submit.

    ``clear_on_submit`` clears it on the next submit.
    """

    def script() -> None:
        import blitnoi as st

        with st.form("cam-form", clear_on_submit=True):
            photo = st.camera_input("Cam")
            st.form_submit_button("Submit")
        st.button("Outside")
        st.text("yes" if photo is not None else "no")

    at = AppTest.from_function(script).run()
    at.camera_input[0].set_value(("a.jpg", b"hi", "image/jpeg")).run()
    assert at.text[0].value == "no"

    at.camera_input[0].set_value(("a.jpg", b"hi", "image/jpeg"))
    at.button[0].click().run()
    assert at.text[0].value == "yes"
    assert at.camera_input[0].value.getvalue() == b"hi"

    at.button[1].click().run()
    assert at.text[0].value == "yes"

    at.button[0].click().run()
    assert at.text[0].value == "no"


def test_pagination_set_value_selects_page() -> None:
    """``st.pagination`` is a typed widget: page changes apply on ``.run()``."""

    def script():
        import blitnoi as st

        st.session_state.setdefault("changes", 0)

        def on_change() -> None:
            st.session_state.changes += 1

        page = st.pagination(5, key="pager", on_change=on_change)
        st.pagination(3, default=2, key="other")
        st.sidebar.pagination(4, key="side")
        st.text(f"page={page}")

    at = AppTest.from_function(script).run()
    assert not at.exception
    pager = at.pagination(key="pager")
    assert pager.value == 1
    assert pager.key == "pager"
    assert at.pagination(key="other").value == 2
    assert at.sidebar.pagination(key="side").value == 1
    assert at.session_state["pager"] == 1
    assert at.get("pagination")[0].value == 1

    at = pager.select(3).run()
    assert at.pagination(key="pager").value == 3
    assert at.session_state["pager"] == 3
    assert at.session_state["changes"] == 1
    assert at.text[0].value == "page=3"

    at = at.pagination(key="pager").set_value(5).run()
    assert at.pagination(key="pager").value == 5
    assert at.session_state["changes"] == 2

    at.pagination(key="pager").set_value(5).run()
    assert at.session_state["changes"] == 2

    with pytest.raises(
        AppTestError,
        match=(
            r"click\(\) is not supported for pagination \(key='pager'\)\. "
            r"Use set_value\(\) or one of this widget's typed interaction methods\."
        ),
    ):
        at.pagination(key="pager").click()

    pager = at.pagination(key="pager")
    pager_repr = repr(pager)
    assert pager_repr.startswith("Pagination(")
    assert "num_pages=5" in pager_repr
    assert "default=1" in pager_repr
    assert pager.num_pages == 5
    assert pager.default == 1


@pytest.mark.parametrize("page", [6, 0, True, 2.0])
def test_pagination_rejects_invalid_page(page: Any) -> None:
    """Out-of-range pages, bools, and non-ints raise AppTestError."""

    def script():
        import blitnoi as st

        st.pagination(5, key="pager")

    at = AppTest.from_function(script).run()
    with pytest.raises(AppTestError, match=r"between 1 and 5"):
        at.pagination(key="pager").set_value(page)
    assert at.pagination(key="pager").value == 1


def test_pagination_invalid_session_state_restores_default() -> None:
    """A non-page in session state runs and lands on the declared default."""

    def script():
        import blitnoi as st

        page = st.pagination(5, default=2, key="pager")
        st.text(f"page={page}")

    at = AppTest.from_function(script).run()
    assert at.pagination(key="pager").value == 2

    at.session_state["pager"] = 4
    at = at.run()
    assert at.pagination(key="pager").value == 4

    at.session_state["pager"] = "nope"
    at = at.run()
    assert not at.exception
    assert at.pagination(key="pager").value == 2
    assert at.text[0].value == "page=2"

    at.session_state["pager"] = True
    at = at.run()
    assert not at.exception
    assert at.pagination(key="pager").value == 2
    assert at.session_state["pager"] == 2

    at.session_state["pager"] = 10**100
    at = at.run()
    assert not at.exception
    assert at.pagination(key="pager").value == 2

    at.session_state["pager"] = 4
    at = at.run()
    del at.session_state["pager"]
    at = at.run()
    assert not at.exception
    assert at.pagination(key="pager").value == 2
    assert at.session_state["pager"] == 2


def test_pagination_disabled_rejects_update() -> None:
    """A disabled pagination widget cannot change pages."""

    def script():
        import blitnoi as st

        st.pagination(5, disabled=True, key="pager")

    at = AppTest.from_function(script).run()
    with pytest.raises(AppTestError, match="disabled"):
        at.pagination(key="pager").set_value(2)
    with pytest.raises(AppTestError, match="disabled"):
        at.pagination(key="pager").select(2)
    at = at.run()
    assert at.pagination(key="pager").value == 1


def test_pagination_in_form_applies_on_submit() -> None:
    """Form pagination stays uncommitted until that form's submit button runs."""

    def script():
        import blitnoi as st

        with st.form("pages"):
            page = st.pagination(5, key="pager")
            st.form_submit_button("Go")
        st.text(f"page={page}")

    at = AppTest.from_function(script).run()
    at.pagination(key="pager").set_value(4)
    assert at.pagination(key="pager").value == 4
    at = at.run()
    assert at.pagination(key="pager").value == 1
    assert at.text[0].value == "page=1"

    at.pagination(key="pager").set_value(4)
    at = at.form_submit_button[0].click().run()
    assert at.pagination(key="pager").value == 4
    assert at.text[0].value == "page=4"


def test_pagination_form_clear_on_submit_resets_to_default() -> None:
    """The next submit after clear_on_submit restores the declared default page."""

    def script():
        import blitnoi as st

        with st.form("pages", clear_on_submit=True):
            page = st.pagination(5, default=2, key="pager")
            st.form_submit_button("Go")
        st.text(f"page={page}")

    at = AppTest.from_function(script).run()
    assert at.pagination(key="pager").value == 2
    at.pagination(key="pager").set_value(4)
    at = at.form_submit_button[0].click().run()
    assert at.text[0].value == "page=4"

    at = at.form_submit_button[0].click().run()
    assert at.pagination(key="pager").value == 2
    assert at.text[0].value == "page=2"


def test_layout_collections_are_callable_by_key() -> None:
    """Layout collections are BlockLists.

    A keyed expander can be selected with ``at.expander("details")``. Index
    access is unchanged. A missing key raises ``KeyError``. A block does not
    appear in its own collection.
    """

    def script() -> None:
        import blitnoi as st

        with st.container(key="wrap"):
            with st.expander("Details", key="details"):
                st.text("hidden")
                with st.expander("More", key="more"):
                    st.text("nested")
            with st.status("working", state="complete"):
                st.text("done")
            with st.chat_message("user"):
                st.write("hi")
            left, right = st.columns(2)
            left.text("L")
            right.text("R")
            # pylint: disable-next=unbalanced-tuple-unpacking
            tab_one, tab_two = st.tabs(["One", "Two"])
            tab_one.text("t1")
            tab_two.text("t2")

    at = AppTest.from_function(script).run()
    assert not at.exception
    assert isinstance(at.expander, BlockList)
    assert isinstance(at.tabs, BlockList)
    assert isinstance(at.columns, BlockList)
    assert isinstance(at.status, BlockList)
    assert isinstance(at.chat_message, BlockList)

    assert len(at.expander) == 2
    assert len(at.status) == 1
    assert at.expander("details").label == "Details"
    assert at.expander("details").text[0].value == "hidden"
    assert at.container("wrap").expander("details").key == "details"
    assert at.expander("more").label == "More"
    assert len(at.expander("details").expander) == 1
    assert at.expander("details").expander[0].key == "more"
    assert at.expander("details").get("expander")[0].key == "more"
    assert list(at.get("expander")) == list(at.expander)
    with pytest.raises(KeyError):
        at.expander("missing")

    assert len(at.columns) == 2
    assert at.columns[0].text[0].value == "L"
    assert list(at.get("columns")) == list(at.columns)
    assert list(at.get("column")) == list(at.columns)
    with pytest.raises(KeyError):
        at.columns("missing")

    assert at.tabs[0].label == "One"
    assert at.tabs[1].text[0].value == "t2"
    assert list(at.get("tabs")) == list(at.tabs)
    assert list(at.get("tab")) == list(at.tabs)
    with pytest.raises(KeyError):
        at.tabs("missing")

    assert at.status[0].label == "working"
    assert list(at.get("status")) == list(at.status)
    with pytest.raises(KeyError):
        at.status("missing")

    assert at.chat_message[0].name == "user"
    assert at.chat_message[0].markdown[0].value == "hi"
    assert list(at.get("chat_message")) == list(at.chat_message)
    with pytest.raises(KeyError):
        at.chat_message("missing")


def test_tabs_key_lives_on_tab_container() -> None:
    """``st.tabs(..., key=)`` is on the tab container, not individual panels.

    ``at.tabs`` is the tab panels (like ``at.columns`` vs the columns row),
    so ``at.tabs("sections")`` cannot find that key. ``get_by_key`` does.
    """

    def script() -> None:
        import blitnoi as st

        # pylint: disable-next=unbalanced-tuple-unpacking
        one, two = st.tabs(["One", "Two"], key="sections")
        one.text("t1")
        two.text("t2")

    at = AppTest.from_function(script).run()
    container = at.get_by_key("sections")
    assert container.type == "tab_container"
    assert container.key == "sections"
    assert list(container.tabs) == list(at.tabs)
    assert container.tabs[0].label == "One"
    assert container.tabs[1].text[0].value == "t2"
    with pytest.raises(KeyError):
        at.tabs("sections")


def test_form_collection_lookup() -> None:
    """``at.form`` is a BlockList of ``st.form`` blocks, keyed by form ID."""

    def script() -> None:
        import blitnoi as st

        with st.form("name-form"):
            st.text_input("Name")
            st.form_submit_button("Submit")
        with st.container(key="wrap"), st.form("inner-form"):
            st.text_input("Inner")
            st.form_submit_button("Go")

    at = AppTest.from_function(script).run()
    assert isinstance(at.form, type(at.container))
    assert len(at.form) == 2
    assert at.form[0].type == "form"
    assert at.form("name-form").key == "name-form"
    assert at.form("inner-form").text_input[0].label == "Inner"
    assert at.container("wrap").form[0].key == "inner-form"
    assert list(at.get("form")) == list(at.form)
    assert len(at.form("name-form").form) == 0
    assert at.form("name-form").get("form") == []
    with pytest.raises(KeyError):
        at.form("missing")


def test_form_submit_button_filters_regular_buttons() -> None:
    """``at.form_submit_button`` is the subset of ``at.button`` inside a form.

    Regular ``st.button`` stays in ``at.button`` only. Clicking a form submit
    button still commits that form.
    """

    def script() -> None:
        import blitnoi as st

        st.button("Outside")
        with st.form("name-form"):
            name = st.text_input("Name")
            st.form_submit_button("Save", key="save")
        st.text(f"submitted={name!r}")

    at = AppTest.from_function(script).run()
    assert len(at.button) == 2
    assert len(at.form_submit_button) == 1
    assert at.form_submit_button[0].label == "Save"
    assert at.form_submit_button("save").form_id == "name-form"
    assert list(at.get("form_submit_button")) == list(at.form_submit_button)

    at.text_input[0].set_value("Ada")
    at.run()
    assert at.text[0].value == "submitted=''"

    at.text_input[0].set_value("Ada")
    at.form_submit_button("save").click().run()
    assert at.text[0].value == "submitted='Ada'"


def test_form_submit_button_is_scoped_to_block() -> None:
    """A form's ``form_submit_button`` collection only includes that form."""

    def script() -> None:
        import blitnoi as st

        with st.form("form-a"):
            st.form_submit_button("A", key="save-a")
        with st.form("form-b"):
            st.form_submit_button("B", key="save-b")

    at = AppTest.from_function(script).run()
    assert len(at.form_submit_button) == 2
    scoped = at.form("form-a").form_submit_button
    assert len(scoped) == 1
    assert scoped[0].key == "save-a"


def test_form_collections_empty_without_forms() -> None:
    """Apps with only a regular button have empty form collections."""

    def script() -> None:
        import blitnoi as st

        st.button("Go")

    at = AppTest.from_function(script).run()
    assert len(at.form) == 0
    assert len(at.form_submit_button) == 0
    assert len(at.button) == 1
