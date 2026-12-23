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
"""AppTest behaviors of Streamlit 1.67,
ported from Streamlit's own tests (`app_test_test.py`,
`element_tree_test.py`): `AppTest.user` and `AppTest.context` (#17611),
`at.data_editor` and `Dataframe.editing_mode` (#17476), files attached to
`st.chat_input` (#17464), `st.grid` (#17800), and the coverage tests 1.67
added over existing behavior.

Not ported, with the reason:
- `test_non_dict_seed_raises` and `test_invalid_context_raises` keep their
  cases, without the `Runtime._instance is None` check: Blitnoï's AppTest
  mocks no Streamlit `Runtime`.
- The `run_descriptor` argument of `_on_script_finished` (app_test_test.py)
  is about Streamlit's `LocalScriptRunner`, which Blitnoï does not have.
"""

import io
from datetime import datetime
from typing import Any

import pandas as pd
import pyarrow as pa
import pytest

from blitnoi.proto.Block_pb2 import Block as BlockProto
from blitnoi.proto.Dataframe_pb2 import Dataframe as DataframeProto
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg
from blitnoi.proto.Slider_pb2 import Slider as SliderProto
from blitnoi.testing.v1 import AppTest, AppTestError
from blitnoi.testing.v1.element_tree import (
    _DATAFRAME_EDITING_MODE_NAMES,
    AudioInput,
    BlockList,
    CameraInput,
    DateTimeInput,
    ElementList,
    ElementTree,
    FileUploader,
    Help,
    SpecialBlock,
    UnknownElement,
    _has_pending_value,
    get_widget_state,
    parse_tree_from_messages,
)
from blitnoi.typing import ChatInputValue

# AppTest.user and AppTest.context (#17611).


def test_user_and_context_defaults() -> None:
    """Without seeding, st.user has the default test email and st.context is unset."""

    def script() -> None:
        import blitnoi as st

        st.text(repr(st.user.to_dict()))
        st.text(type(st.user.to_dict()).__name__)
        st.text(repr(st.context.timezone))
        st.text(repr(st.context.url))
        st.text(repr(st.context.theme.type))

    at = AppTest.from_function(script).run()
    assert at.user == {"email": "test@example.com"}
    assert at.context == {}
    assert [t.value for t in at.text] == [
        "{'email': 'test@example.com'}",
        "dict",
        "None",
        "None",
        "None",
    ]


def test_seeded_user() -> None:
    """st.user reflects ``AppTest.user``, including edits made to it between runs."""

    def script() -> None:
        import blitnoi as st

        if st.user.is_logged_in:
            st.text(f"Hello, {st.user.name} <{st.user.email}>")
            st.text(st.user.tokens["id"])

    at = AppTest.from_function(script)
    at.user = {
        "is_logged_in": True,
        "name": "Ada",
        "email": "ada@example.com",
        "tokens": {"id": "id-token"},
    }
    at.run()
    assert not at.exception
    assert [t.value for t in at.text] == ["Hello, Ada <ada@example.com>", "id-token"]

    at.user["name"] = "Grace"
    at.run()
    assert at.text[0].value == "Hello, Grace <ada@example.com>"


def test_logout_leaves_seeded_user_logged_out() -> None:
    """After st.logout(), later runs read st.user as logged out."""

    def script() -> None:
        import blitnoi as st

        if st.user.is_logged_in:
            st.text(f"Hello, {st.user.email}")
            if st.button("Log out"):
                st.logout()
        else:
            st.text("Logged out")

    seeded = {"is_logged_in": True, "email": "ada@example.com"}
    at = AppTest.from_function(script)
    at.user = seeded
    at.run()
    at.button[0].click().run()
    assert at.user == {"is_logged_in": False}
    assert seeded == {"is_logged_in": True, "email": "ada@example.com"}

    at.run()
    assert not at.exception
    assert [t.value for t in at.text] == ["Logged out"]


def test_logout_then_rerun_takes_logged_out_branch() -> None:
    """The run that calls st.logout() reads st.user as logged out, including after st.rerun()."""

    def script() -> None:
        import blitnoi as st

        if st.user.is_logged_in:
            st.text(f"Hello, {st.user.email}")
            if st.button("Log out"):
                st.logout()
                st.rerun()
        else:
            st.text("Logged out")

    at = AppTest.from_function(script)
    at.user = {"is_logged_in": True, "email": "ada@example.com"}
    at.run()
    at.button[0].click().run()
    assert not at.exception
    assert [t.value for t in at.text] == ["Logged out"]
    assert at.user == {"is_logged_in": False}
    assert type(at.user) is dict


def test_logout_with_default_user_leaves_user_empty() -> None:
    """st.logout() without a seeded ``is_logged_in`` leaves ``AppTest.user`` empty."""
    at = AppTest.from_string("import blitnoi as st\nst.logout()").run()
    assert at.user == {}


@pytest.mark.parametrize("attribute", ["user", "context"])
@pytest.mark.parametrize(
    ("value", "type_name"),
    [
        pytest.param(None, "NoneType", id="none"),
        pytest.param([("timezone", "UTC")], "list", id="list"),
    ],
)
def test_non_dict_seed_raises(attribute: str, value: object, type_name: str) -> None:
    """A non-dict ``AppTest.user`` or ``AppTest.context`` raises AppTestError before the script runs."""
    at = AppTest.from_string("import blitnoi as st\nst.text('ran')")
    setattr(at, attribute, value)
    with pytest.raises(
        AppTestError, match=rf"AppTest.{attribute} must be a dict, not {type_name}"
    ):
        at.run()
    assert len(at.text) == 0


def test_seeded_context_survives_internal_rerun() -> None:
    """The script reads ``AppTest.context`` from st.context, even after st.rerun()."""

    def script() -> None:
        import blitnoi as st

        if "reran" not in st.session_state:
            st.session_state.reran = True
            st.rerun()
        st.text(repr(st.context.timezone))
        st.text(repr(st.context.timezone_offset))
        st.text(repr(st.context.locale))
        st.text(repr(st.context.url))
        st.text(repr(st.context.is_embedded))
        st.text(repr(st.context.theme.type))

    at = AppTest.from_function(script)
    at.context = {
        "timezone": "Europe/Berlin",
        "timezone_offset": -60,
        "locale": "de-DE",
        "url": "https://example.com/app",
        "is_embedded": True,
        "theme": "dark",
    }
    at.run()
    assert not at.exception
    assert [t.value for t in at.text] == [
        "'Europe/Berlin'",
        "-60",
        "'de-DE'",
        "'https://example.com/app'",
        "True",
        "'dark'",
    ]


def test_seeded_context_none_unsets_and_falsy_values_stay_set() -> None:
    """``None`` leaves an ``AppTest.context`` field unset; ``0`` and ``False`` stay set."""

    def script() -> None:
        import blitnoi as st

        st.text(repr(st.context.timezone))
        st.text(repr(st.context.timezone_offset))
        st.text(repr(st.context.is_embedded))

    at = AppTest.from_function(script)
    at.context = {"timezone": None, "timezone_offset": 0, "is_embedded": False}
    at.run()
    assert [t.value for t in at.text] == ["None", "0", "False"]


@pytest.mark.parametrize(
    ("context", "match"),
    [
        pytest.param(
            {"headers": {"X-Test": "1"}},
            r"AppTest.context does not support 'headers'.*Supported keys: "
            r"'is_embedded', 'locale', 'theme', 'timezone', 'timezone_offset', 'url'",
            id="unknown_key",
        ),
        pytest.param(
            {"timezone_offset": "-60"},
            r"AppTest.context\['timezone_offset'\] must be int, not str",
            id="wrong_type",
        ),
        pytest.param(
            {"timezone_offset": True},
            r"AppTest.context\['timezone_offset'\] must be int, not bool",
            id="bool_for_int",
        ),
        pytest.param(
            {"timezone_offset": 2**31},
            r"AppTest.context\['timezone_offset'\] has an invalid value 2147483648",
            id="int32_overflow",
        ),
        pytest.param(
            {"theme": "Dark"},
            r"AppTest.context\['theme'\] must be 'light' or 'dark', not 'Dark'",
            id="unknown_theme",
        ),
    ],
)
def test_invalid_context_raises(context: dict[str, object], match: str) -> None:
    """Invalid ``AppTest.context`` entries raise AppTestError before the script runs."""
    at = AppTest.from_string("import blitnoi as st\nst.text('ran')")
    at.context = context
    with pytest.raises(AppTestError, match=match):
        at.run()
    assert len(at.text) == 0


# at.data_editor and Dataframe.editing_mode (#17476).


def test_data_editor_filters_read_only_dataframes() -> None:
    """``at.data_editor`` lists dataframes whose editing mode is not ``"read_only"``.

    Selection dataframes stay on ``at.dataframe`` only. Disabled editors stay
    in this collection because ``editing_mode``, not ``disabled``, selects them.
    """

    def script() -> None:
        import pandas as pd  # pylint: disable=reimported

        import blitnoi as st

        df = pd.DataFrame({"a": [1, 2]})
        st.dataframe(df)
        st.dataframe(df, key="selectable", on_select="rerun")
        st.data_editor(df, key="fixed-editor")
        st.data_editor(df, key="dynamic-editor", num_rows="dynamic")
        st.data_editor(df, key="add-editor", num_rows="add")
        st.data_editor(df, key="delete-editor", num_rows="delete")
        st.data_editor(df, key="disabled-editor", disabled=True)

    at = AppTest.from_function(script).run()
    assert [(frame.key, frame.editing_mode) for frame in at.dataframe] == [
        (None, "read_only"),
        ("selectable", "read_only"),
        ("fixed-editor", "fixed"),
        ("dynamic-editor", "dynamic"),
        ("add-editor", "add"),
        ("delete-editor", "delete"),
        ("disabled-editor", "fixed"),
    ]
    assert [(editor.key, editor.editing_mode) for editor in at.data_editor] == [
        ("fixed-editor", "fixed"),
        ("dynamic-editor", "dynamic"),
        ("add-editor", "add"),
        ("delete-editor", "delete"),
        ("disabled-editor", "fixed"),
    ]
    assert at.data_editor("dynamic-editor").value["a"].tolist() == [1, 2]
    assert list(at.get("data_editor")) == list(at.data_editor)


def test_data_editor_set_value_is_unsupported() -> None:
    """Cell edits are not an AppTest interaction and do not change the table."""

    def script() -> None:
        import pandas as pd  # pylint: disable=reimported

        import blitnoi as st

        st.data_editor(pd.DataFrame({"a": [1, 2]}), key="editor")
        st.data_editor(pd.DataFrame({"a": [3]}))

    at = AppTest.from_function(script).run()
    with pytest.raises(AppTestError, match="edited_rows") as exc_info:
        at.data_editor[0].set_value(pd.DataFrame({"a": [9]}))
    message = str(exc_info.value)
    assert "set_value() is not supported for data_editor" in message
    assert "at.session_state" in message
    assert at.data_editor[0].value["a"].tolist() == [1, 2]

    with pytest.raises(AppTestError, match="Playwright") as keyless_info:
        at.data_editor[1].set_value(pd.DataFrame({"a": [9]}))
    assert "session state key" not in str(keyless_info.value)
    assert at.data_editor[1].value["a"].tolist() == [3]


def test_selectable_dataframe_set_value_points_at_session_state() -> None:
    """A selection dataframe keeps the generic interaction error.

    That message points at ``at.session_state``. Editors point at the
    edit-state payload instead of ``set_value()``.
    """

    def script() -> None:
        import pandas as pd  # pylint: disable=reimported

        import blitnoi as st

        st.dataframe(pd.DataFrame({"a": [1]}), key="selectable", on_select="rerun")

    at = AppTest.from_function(script).run()
    with pytest.raises(AppTestError, match=r"at\.session_state") as exc_info:
        at.dataframe[0].set_value({"rows": [0]})
    message = str(exc_info.value)
    assert "set_value() is not supported for dataframe" in message
    assert at.dataframe[0].editing_mode == "read_only"


def test_data_editor_session_state_is_edit_state() -> None:
    """A keyed editor's session state is the edit payload, not ``.value``.

    Assigning that payload before ``.run()`` changes the table the script
    receives. ``.value`` stays the input table.
    """

    def script() -> None:
        import pandas as pd  # pylint: disable=reimported

        import blitnoi as st

        edited = st.data_editor(pd.DataFrame({"a": [1, 2]}), key="editor")
        st.text(str(edited["a"].tolist()))

    at = AppTest.from_function(script).run()
    state = at.session_state["editor"]
    assert state["edited_rows"] == {}
    assert state["added_rows"] == []
    assert state["deleted_rows"] == []
    assert at.text[0].value == "[1, 2]"

    at.session_state["editor"] = {
        "edited_rows": {0: {"a": 9}},
        "added_rows": [],
        "deleted_rows": [],
    }
    at = at.run()
    assert not at.exception
    assert at.text[0].value == "[9, 2]"
    assert at.data_editor[0].value["a"].tolist() == [1, 2]


def test_data_editor_rejects_session_state_write_in_script() -> None:
    """``st.data_editor`` rejects a session-state write made earlier in the run."""

    def script() -> None:
        import pandas as pd  # pylint: disable=reimported

        import blitnoi as st

        if st.session_state.get("armed"):
            st.session_state["editor"] = {
                "edited_rows": {0: {"a": 9}},
                "added_rows": [],
                "deleted_rows": [],
            }
        st.data_editor(pd.DataFrame({"a": [1, 2]}), key="editor")
        st.session_state["armed"] = True

    at = AppTest.from_function(script).run().run()
    assert "StreamlitValueAssignmentNotAllowedError" in at.exception[0].proto.type
    assert "read-only" in at.exception[0].value


def test_dataframe_editing_mode_names_match_proto_enum() -> None:
    """Every proto editing mode has a public AppTest name."""
    assert set(_DATAFRAME_EDITING_MODE_NAMES) == set(
        DataframeProto.EditingMode.values()
    )


def test_data_editor_is_scoped_to_container() -> None:
    """A container's ``data_editor`` collection only includes editors inside it."""

    def script() -> None:
        import pandas as pd  # pylint: disable=reimported

        import blitnoi as st

        df = pd.DataFrame({"a": [1]})
        with st.container(key="box"):
            st.data_editor(df, key="inside")
        st.data_editor(df, key="outside")

    at = AppTest.from_function(script).run()
    assert [editor.key for editor in at.data_editor] == ["inside", "outside"]
    scoped = at.container("box").data_editor
    assert [editor.key for editor in scoped] == ["inside"]


def test_data_editor_empty_without_editors() -> None:
    """Read-only dataframes do not populate ``at.data_editor``."""

    def script() -> None:
        import pandas as pd  # pylint: disable=reimported

        import blitnoi as st

        st.dataframe(pd.DataFrame({"a": [1]}))

    at = AppTest.from_function(script).run()
    assert len(at.dataframe) == 1
    assert at.dataframe[0].editing_mode == "read_only"
    assert len(at.data_editor) == 0
    assert at.get("data_editor") == []


def test_dataframe_unknown_editing_mode_stays_inspectable() -> None:
    """AppTest returns an unrecognized editing mode as text and lists that dataframe on ``at.data_editor``."""

    def script() -> None:
        import pandas as pd  # pylint: disable=reimported

        import blitnoi as st

        st.dataframe(pd.DataFrame({"a": [1]}))

    at = AppTest.from_function(script).run()
    at.dataframe[0].proto.editing_mode = 99
    assert at.dataframe[0].editing_mode == "99"
    assert list(at.data_editor) == [at.dataframe[0]]


# Files attached to st.chat_input (#17464).


def test_chat_input_uploads_files_with_text() -> None:
    """Files staged with upload() arrive once, together with the message text."""

    def script():
        import blitnoi as st

        st.session_state.setdefault("submits", 0)

        def on_submit() -> None:
            st.session_state.submits += 1

        prompt = st.chat_input(
            "Say something",
            key="chat",
            accept_file=True,
            file_type=["txt"],
            on_submit=on_submit,
        )
        if prompt is None:
            st.text("empty")
        else:
            st.text(f"text={prompt.text}")
            st.text(f"nfiles={len(prompt.files)}")
            uploaded = prompt.files[0]
            st.text(f"file={uploaded.name}:{uploaded.type}:{uploaded.getvalue()!r}")

    at = AppTest.from_function(script).run()
    assert at.text[0].value == "empty"
    chat = at.chat_input(key="chat")
    assert chat.value is None

    # Pending text stays a string. The file is not visible until run().
    chat.set_value("hello").upload("notes.txt", b"hello", "text/plain")
    assert chat.value == "hello"

    at = chat.run()
    value = at.chat_input(key="chat").value
    assert isinstance(value, ChatInputValue)
    assert value.text == "hello"
    assert len(value.files) == 1
    assert value.files[0].name == "notes.txt"
    assert value.files[0].type == "text/plain"
    assert value.files[0].getvalue() == b"hello"
    assert "audio=" not in repr(value)
    assert at.session_state["submits"] == 1
    assert at.text[0].value == "text=hello"
    assert at.text[2].value == "file=notes.txt:text/plain:b'hello'"

    # A trigger submit is not replayed on the next run.
    at = at.run()
    assert at.chat_input(key="chat").value is None
    assert at.session_state["submits"] == 1
    assert at.text[0].value == "empty"


def test_chat_input_file_only_submit_uses_empty_text() -> None:
    """A file without text still submits, with data set to an empty string."""

    def script():
        import blitnoi as st

        prompt = st.chat_input("Say something", accept_file=True)
        if prompt is None:
            st.text("empty")
        else:
            st.text(f"text={prompt.text!r}")
            st.text(f"name={prompt.files[0].name}")

    at = AppTest.from_function(script).run()
    at.chat_input[0].upload("pic.bin", b"\x00\x01").run()
    value = at.chat_input[0].value
    assert isinstance(value, ChatInputValue)
    assert value.text == ""
    assert value.files[0].name == "pic.bin"
    assert value.files[0].type == "application/octet-stream"
    assert value.files[0].getvalue() == b"\x00\x01"
    assert at.text[0].value == "text=''"
    assert at.text[1].value == "name=pic.bin"


def test_chat_input_single_file_upload_replaces() -> None:
    """accept_file=True keeps only the latest staged file."""

    def script():
        import blitnoi as st

        prompt = st.chat_input("Say something", accept_file=True)
        if prompt and prompt.files:
            st.text(prompt.files[0].name)

    at = AppTest.from_function(script).run()
    at.chat_input[0].upload("first.txt", b"a").upload("second.txt", b"b").run()
    value = at.chat_input[0].value
    assert isinstance(value, ChatInputValue)
    assert [f.name for f in value.files] == ["second.txt"]
    assert value.files[0].getvalue() == b"b"
    assert at.text[0].value == "second.txt"


def test_chat_input_multiple_and_directory_uploads_accumulate() -> None:
    """multiple and directory chat inputs keep every staged file."""

    def script():
        import blitnoi as st

        many = st.chat_input("Many", accept_file="multiple", key="many")
        folder = st.chat_input("Folder", accept_file="directory", key="folder")
        if many and many.files:
            st.text("many=" + ",".join(f.name for f in many.files))
        if folder and folder.files:
            st.text("folder=" + folder.files[0].name)
            st.text(f"folder_bytes={folder.files[0].getvalue()!r}")

    at = AppTest.from_function(script).run()
    at.chat_input(key="many").upload("a.txt", b"a").upload("b.txt", b"b")
    at.chat_input(key="folder").upload("docs/notes.txt", b"nested", "text/plain")
    at.run()

    many = at.chat_input(key="many").value
    folder = at.chat_input(key="folder").value
    assert isinstance(many, ChatInputValue)
    assert isinstance(folder, ChatInputValue)
    assert [f.name for f in many.files] == ["a.txt", "b.txt"]
    assert folder.files[0].name == "docs/notes.txt"
    assert folder.files[0].getvalue() == b"nested"
    assert at.text[0].value == "many=a.txt,b.txt"
    assert at.text[1].value == "folder=docs/notes.txt"


def test_chat_input_clear_drops_staged_files_only() -> None:
    """clear() removes staged files and leaves pending text in place."""

    def script():
        import blitnoi as st

        prompt = st.chat_input("Say something", accept_file=True)
        if prompt is None:
            st.text("empty")
        else:
            st.text(f"text={prompt.text}")
            st.text(f"nfiles={len(prompt.files)}")

    at = AppTest.from_function(script).run()
    chat = at.chat_input[0]
    chat.set_value("keep me").upload("gone.txt", b"x").clear()
    assert chat.value == "keep me"
    at = chat.run()
    value = at.chat_input[0].value
    assert isinstance(value, ChatInputValue)
    assert value.text == "keep me"
    assert value.files == []
    assert at.text[0].value == "text=keep me"
    assert at.text[1].value == "nfiles=0"

    # Clearing the only staged file, with no text, does not submit.
    at.chat_input[0].upload("gone.txt", b"x").clear().run()
    assert at.chat_input[0].value is None
    assert at.text[0].value == "empty"


@pytest.mark.parametrize(
    ("script_kwargs", "upload_args", "match"),
    [
        (
            {},
            ("notes.txt", b"hi"),
            r"does not accept files",
        ),
        (
            {"accept_file": True, "file_type": ["png"]},
            ("notes.txt", b"hi"),
            r"Invalid file extension",
        ),
        (
            {"accept_file": True, "disabled": True},
            ("notes.txt", b"hi"),
            r"Cannot update a disabled chat_input",
        ),
        (
            {"accept_file": True},
            ("", b"hi"),
            r"file names must be a non-empty string",
        ),
        (
            {"accept_file": True},
            ("notes.txt", "hi"),
            r"file content must be bytes",
        ),
        (
            {"accept_file": True},
            ("notes.txt", b"hi", ""),
            r"file MIME types must be a non-empty string",
        ),
    ],
)
def test_chat_input_upload_rejects_invalid_files(
    script_kwargs: dict[str, Any],
    upload_args: tuple[Any, ...],
    match: str,
) -> None:
    """upload() fails before run() when the widget cannot accept that file."""
    kwargs_src = ", ".join(f"{key}={value!r}" for key, value in script_kwargs.items())
    call = "st.chat_input('Say something', key='chat'"
    if kwargs_src:
        call += f", {kwargs_src}"
    script = f"import blitnoi as st\n{call})\n"
    at = AppTest.from_string(script).run()
    with pytest.raises(AppTestError, match=match):
        at.chat_input(key="chat").upload(*upload_args)
    assert at.chat_input(key="chat").value is None


def test_chat_input_disabled_clear_rejects_update() -> None:
    """A disabled chat input cannot clear staged files."""

    def script():
        import blitnoi as st

        st.chat_input("Say something", accept_file=True, disabled=True, key="chat")

    at = AppTest.from_function(script).run()
    with pytest.raises(AppTestError, match=r"Cannot update a disabled chat_input"):
        at.chat_input(key="chat").clear()


# st.grid (#17800).


def test_container_excludes_grid_cells() -> None:
    """``grid.cell()`` is a flex container and must not appear in ``at.container``."""

    def script() -> None:
        import blitnoi as st

        grid = st.grid(2, key="cards")
        with grid.cell():
            st.text("grouped")
        grid.container(key="panel").text("panel")
        with st.container(key="filters"):
            st.text("inside")

    at = AppTest.from_function(script).run()
    assert {node.key for node in at.container} == {"panel", "filters"}
    assert len(at.grid) == 1
    assert at.grid[0].text[0].value == "grouped"


def test_get_grid_accepts_public_name() -> None:
    """``AppTest.get("grid")`` is the public name for a grid_container node."""

    def script() -> None:
        import blitnoi as st

        st.grid(
            2,
            min_column_width=180,
            wrap=False,
            gap=(None, 12),
            vertical_alignment="center",
            border=True,
            row_height=120,
            width=400,
            height=300,
            dense=True,
            key="cards",
        )
        st.grid(key="auto")

    at = AppTest.from_function(script).run()
    assert len(at.grid) == 2
    assert list(at.grid) == list(at.get("grid"))
    assert list(at.get("grid")) == list(at.get("grid_container"))
    cards = at.grid[0]
    assert cards.key == "cards"
    assert cards.column_count == 2
    assert cards.min_column_width == 180
    assert cards.wrap is False
    assert cards.gap == (None, 12)
    assert cards.vertical_alignment == "center"
    assert cards.border is True
    assert cards.row_height == 120
    assert cards.width == 400
    assert cards.height == 300
    assert cards.dense is True
    assert len(cards.grid) == 0
    auto = at.grid(key="auto")
    assert auto.column_count == "auto"
    assert auto.min_column_width == "auto"
    assert auto.wrap is True
    assert auto.gap == "small"
    assert auto.vertical_alignment == "top"
    assert auto.border is False
    assert auto.row_height == "content"
    assert auto.width == "stretch"
    assert auto.height == "content"
    assert auto.dense is False


def test_ext_grid_is_not_st_grid() -> None:
    """Blitnoï's ``bn.ext.grid`` is ``at.ext_grid``, of type ``"ext_grid"``;
    ``at.grid`` and ``get("grid")`` are Streamlit's ``st.grid`` only."""

    def script() -> None:
        import blitnoi as st

        board = st.ext.grid(key="board")
        with board.item("a"):
            st.text("a")
        st.grid(2, key="cards")

    at = AppTest.from_function(script).run()
    assert not at.exception
    assert [grid.key for grid in at.grid] == ["cards"]
    assert [grid.type for grid in at.ext_grid] == ["ext_grid"]
    assert at.ext_grid[0].item("a").text[0].value == "a"
    assert list(at.get("ext_grid")) == list(at.ext_grid)
    assert not hasattr(at, "login")
    assert not hasattr(at, "logout")


# Coverage tests 1.67 added over existing behavior.


def _element_msg(index: int) -> ForwardMsg:
    """Return a ``new_element`` ForwardMsg addressed to ``main[index]``."""
    msg = ForwardMsg()
    msg.metadata.delta_path.extend([0, index])
    return msg


@pytest.mark.parametrize(
    ("stored", "proto_type", "expected"),
    [
        # The ``(...)`` fallback signature is replaced by the captured name.
        pytest.param("mod.fn(...)", "function", "fn", id="fallback_signature"),
        # Unbalanced, suffixed, or non-dotted-name prefixes are reprs, not
        # signatures, so the stored text stays the value.
        pytest.param("Point(1, 2", "Point", "Point(1, 2", id="unbalanced"),
        pytest.param("Box(a, b) extra", "Box", "Box(a, b) extra", id="suffixed"),
        pytest.param("a-b(x, y)", "function", "a-b(x, y)", id="non_dotted_name"),
    ],
)
def test_help_value_signature_detection_edge_cases(
    stored: str, proto_type: str, expected: str
) -> None:
    """``Help.value`` swaps in the name only for well-formed signatures."""
    msg = _element_msg(0)
    msg.delta.new_element.help_info.name = "fn"
    msg.delta.new_element.help_info.value = stored
    msg.delta.new_element.help_info.type = proto_type

    node = parse_tree_from_messages([msg]).main[0]

    assert isinstance(node, Help)
    assert node.value == expected


def test_unknown_element_without_content_fields_has_none_value() -> None:
    """An unimplemented element with no value-like proto field reads as None."""

    def script() -> None:
        import blitnoi as st

        st.empty()

    at = AppTest.from_function(script).run()
    empty = at.get("empty")[0]

    assert isinstance(empty, UnknownElement)
    assert empty.value is None


def test_unknown_element_value_falls_back_when_id_not_in_session_state() -> None:
    """An unknown element whose id is not in session state reads its proto."""
    at = AppTest.from_string("import blitnoi as st").run()
    msg = _element_msg(0)
    slider = msg.delta.new_element.slider
    slider.id = "$$ID-not-registered-None"
    slider.type = SliderProto.Type.UNSPECIFIED
    slider.value[:] = [3.0]
    tree = parse_tree_from_messages([msg])
    tree._runner = at

    node = tree.main[0]

    assert isinstance(node, UnknownElement)
    assert slider.id not in at.session_state
    assert list(node.value) == [3.0]


def test_element_and_block_list_hash_is_consistent_with_equality() -> None:
    """Equal element and block collections hash equally, including empty ones."""

    def script() -> None:
        import blitnoi as st

        with st.container(key="one"):
            st.text("a")
        with st.container(key="two"):
            st.text("b")

    at = AppTest.from_function(script).run()

    assert at.container[0:1] == at.container[0:1]
    assert at.container[0:1] != at.container[1:2]
    empty_blocks = BlockList([])
    assert empty_blocks == BlockList([])
    assert hash(empty_blocks) == hash(BlockList([]))
    empty_elements = ElementList([])
    assert empty_elements == at.button
    assert hash(empty_elements) == hash(at.button)


def _arrow_bytes(df: pd.DataFrame) -> bytes:
    table = pa.Table.from_pandas(df)
    sink = io.BytesIO()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    return sink.getvalue()


def test_dataframe_value_reads_lazy_initial_chunk() -> None:
    """Without eager Arrow data, ``Dataframe.value`` uses the lazy initial chunk."""
    df = pd.DataFrame({"a": [1, 2, 3]})
    msg = _element_msg(0)
    msg.delta.new_element.dataframe.lazy_data.initial_chunk.data = _arrow_bytes(df)

    dataframe = parse_tree_from_messages([msg]).main[0]

    assert not dataframe.proto.arrow_data.data
    assert dataframe.value["a"].tolist() == [1, 2, 3]


@pytest.mark.parametrize(
    ("field_name", "widget_cls"),
    [
        ("audio_input", AudioInput),
        ("camera_input", CameraInput),
        ("file_uploader", FileUploader),
    ],
)
def test_file_widgets_without_session_state_entry_register_no_files(
    field_name: str, widget_cls: type[AudioInput | CameraInput | FileUploader]
) -> None:
    """File widgets with no stored value register nothing and send empty state."""
    at = AppTest.from_string("import blitnoi as st").run()
    msg = _element_msg(0)
    widget_id = f"$$ID-{field_name}-None"
    getattr(msg.delta.new_element, field_name).id = widget_id
    tree = parse_tree_from_messages([msg])
    tree._runner = at

    widget = tree.main[0]

    assert isinstance(widget, widget_cls)
    assert widget._get_files_to_register() == []
    widget_state = widget._widget_state
    assert widget_state.id == widget_id
    assert widget_state.WhichOneof("value") is None


def test_menu_button_click_accepts_label_when_format_func_rejects_it() -> None:
    """Clicking a formatted label works even if ``format_func`` rejects labels."""

    def script() -> None:
        import blitnoi as st

        labels = {"a": "Apple", "b": "Banana"}
        choice = st.menu_button("Fruit", ["a", "b"], format_func=lambda o: labels[o])
        st.text(f"choice={choice}")

    at = AppTest.from_function(script).run()
    at = at.menu_button[0].click("Banana").run()

    assert not at.exception
    assert at.text[0].value == "choice=b"


def test_select_slider_rejects_unserializable_value() -> None:
    """A value ``format_func`` cannot format fails before the script reruns."""

    def script() -> None:
        import blitnoi as st

        st.select_slider("Pick", options=[1, 2, 3], format_func=lambda n: f"{n:03d}")

    at = AppTest.from_function(script).run()
    assert at.select_slider[0].value == 1

    with pytest.raises(ValueError, match="Could not serialize value x"):
        at.select_slider[0].set_value("x").run()


def _datetime_input_with_bounds(min_value: str, max_value: str) -> DateTimeInput:
    """Return a parsed ``DateTimeInput`` with the given proto ``min`` and ``max``."""
    msg = _element_msg(0)
    proto = msg.delta.new_element.date_time_input
    proto.id = "$$ID-when-None"
    proto.min = min_value
    proto.max = max_value
    widget = parse_tree_from_messages([msg]).main[0]
    assert isinstance(widget, DateTimeInput)
    widget.set_value(datetime(2024, 6, 1, 12, 30))
    return widget


def test_datetime_input_widget_state_accepts_legacy_min_max_format() -> None:
    """``min`` and ``max`` in the legacy ``%Y/%m/%d, %H:%M`` format still parse."""
    widget = _datetime_input_with_bounds("2024/01/01, 00:00", "2024/12/31, 23:59")

    assert list(widget._widget_state.string_array_value.data) == ["2024-06-01T12:30"]


def test_datetime_input_widget_state_rejects_unknown_min_format() -> None:
    """A ``min`` in no supported wire format raises when serializing (as
    Streamlit 1.68's AppTest reads it)."""
    widget = _datetime_input_with_bounds("June 1st", "2024/12/31, 23:59")

    with pytest.raises(ValueError, match="Unrecognized datetime wire format"):
        _ = widget._widget_state


def test_parse_tree_untyped_block_and_delta() -> None:
    """An untyped block is a container, and an untyped delta is skipped."""
    block_msg = _element_msg(0)
    block_msg.delta.add_block.SetInParent()
    untyped_msg = _element_msg(1)
    untyped_msg.delta.fragment_id = "fragment"
    text_msg = _element_msg(2)
    text_msg.delta.new_element.text.body = "after"

    tree = parse_tree_from_messages([block_msg, untyped_msg, text_msg])

    assert tree.main[0].type == "container"
    assert 1 not in tree.main.children
    assert tree.main[2].value == "after"


def test_get_by_key_missing_key_raises_key_error() -> None:
    """``get_by_key`` raises ``KeyError`` when no node has the key."""

    def script() -> None:
        import blitnoi as st

        st.text_input("Name", key="name")

    at = AppTest.from_function(script).run()

    assert at.get_by_key("name").key == "name"
    with pytest.raises(KeyError, match="missing"):
        at.get_by_key("missing")


@pytest.mark.parametrize(
    ("proto", "expected_type"),
    [
        (BlockProto(vertical=BlockProto.Vertical()), "vertical"),
        (BlockProto(), "unknown"),
        (None, "unknown"),
    ],
)
def test_special_block_type_without_explicit_type(
    proto: BlockProto | None, expected_type: str
) -> None:
    """``SpecialBlock`` falls back to the proto's block type, then ``unknown``."""
    block = SpecialBlock(proto=proto, root=ElementTree())

    assert block.type == expected_type
    assert block.children == {}


def test_checkbox_reports_pending_value_and_display_element_has_no_widget_state() -> (
    None
):
    """A checked checkbox reports a staged value; display elements have no state."""

    def script() -> None:
        import blitnoi as st

        st.checkbox("Agree", key="agree")
        st.text("plain")

    at = AppTest.from_function(script).run()
    checkbox = at.checkbox(key="agree")

    assert not _has_pending_value(checkbox)
    checkbox.check()
    assert _has_pending_value(checkbox)
    assert get_widget_state(checkbox).bool_value is True
    assert get_widget_state(at.text[0]) is None
