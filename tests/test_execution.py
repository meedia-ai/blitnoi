# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`st.rerun` and `st.stop`, run in-process."""

import pytest

import blitnoi as bn
from blitnoi import _blitnoi, _commands, _runner
from blitnoi._state import RerunScript, RunContext, SessionState, set_current
from blitnoi.errors import StreamlitAPIException, StreamlitInvalidLayoutContextError


@pytest.fixture
def context():
    """A script run in progress on this thread."""
    context = RunContext(SessionState(), "page")
    set_current(context)
    yield context
    set_current(None)


def test_outside_a_run_rerun_and_stop_do_nothing():
    bn.rerun()
    bn.stop()


def test_rerun_ends_the_run(context):
    with pytest.raises(RerunScript):
        bn.rerun()


def test_stop_ends_the_run(context):
    with pytest.raises(_blitnoi.StopScript):
        bn.stop()


def test_rerun_in_a_callback_stops_the_callback_with_its_rerun(context):
    """As in Streamlit, the callback stops, and its rerun waits for the
    interaction's other callbacks."""
    context.in_callback = True

    with pytest.raises(RerunScript) as stopped:
        bn.rerun()

    assert stopped.value.rerun == ([], False, None)


CALLBACK_RERUN_SCRIPT = """\
import blitnoi as bn

bn.session_state.runs = bn.session_state.get("runs", 0) + 1


def again():
    bn.session_state.callbacks = bn.session_state.get("callbacks", 0) + 1
    bn.rerun()
    bn.session_state.after_rerun = True


bn.text_input("Name", key="name", on_change=again)
"""


def test_a_rerun_from_a_callback_stops_the_run_before_the_script(run, shown):
    state = run(CALLBACK_RERUN_SCRIPT, [])
    widget_id = next(key for key in state._keys() if key.endswith("-name"))

    state = run(CALLBACK_RERUN_SCRIPT, [(widget_id, "string_value", "Ada")])

    assert shown == []
    assert state["callbacks"] == 1
    assert state["runs"] == 1
    assert state["name"] == "Ada"
    assert "after_rerun" not in state.filtered_state()


def test_fragment_reruns_need_a_fragment_run(context):
    with pytest.raises(StreamlitInvalidLayoutContextError, match="fragment reruns"):
        bn.rerun(scope="fragment")
    with pytest.raises(
        StreamlitAPIException, match="only allowed from a widget callback"
    ):
        bn.rerun(scope="charts")


@pytest.fixture
def shown(monkeypatch):
    """The exceptions the runner shows in the page."""
    exceptions = []
    monkeypatch.setattr(_commands, "show_uncaught_exception", exceptions.append)
    return exceptions


@pytest.fixture
def run(tmp_path):
    """Runs a script in one session, as the native runner does."""
    app = tmp_path / "app.py"

    def run(script, widget_states):
        app.write_text(script, encoding="utf-8")
        _runner.run_script(str(app), "session", "page", widget_states)
        return _runner._sessions["session"]

    yield run
    _runner.end_session("session")


RERUN_SCRIPT = """\
import blitnoi as bn

bn.session_state.runs = bn.session_state.get("runs", 0) + 1
bn.rerun()
bn.session_state.after_rerun = True
"""


def test_rerun_ends_the_run_without_an_error(run, shown):
    state = run(RERUN_SCRIPT, [])

    assert shown == []
    assert state["runs"] == 1
    assert "after_rerun" not in state.filtered_state()


def test_a_run_asked_for_by_the_script_keeps_the_session_state(run, shown):
    run(RERUN_SCRIPT, [])

    state = run(RERUN_SCRIPT, None)

    assert shown == []
    assert state["runs"] == 2


def test_stop_ends_the_run_without_an_error(run, shown):
    script = "import blitnoi as bn\nbn.stop()\nbn.session_state.after_stop = True\n"

    state = run(script, [])

    assert shown == []
    assert "after_stop" not in state.filtered_state()


# A script written for Streamlit, run by Blitnoï: it is refused rather than
# served as an empty page (examples/README.md; `compat/as_streamlit.py` is
# where `import streamlit` gives Blitnoï instead).


def test_a_script_that_imports_streamlit_only_is_refused():
    assert _runner.imports_streamlit_only(b"import streamlit as st\nst.text('x')\n")
    assert _runner.imports_streamlit_only(b"from streamlit import text\n")
    assert _runner.imports_streamlit_only(b"import streamlit.components.v1\n")


def test_a_script_that_reaches_blitnoi_is_left_alone():
    # The examples' copy, and every app written for Blitnoï.
    assert not _runner.imports_streamlit_only(b"import blitnoi as st\nst.text('x')\n")
    # A script that imports both knows what it is doing.
    assert not _runner.imports_streamlit_only(
        b"import streamlit\nimport blitnoi as bn\n"
    )
    assert not _runner.imports_streamlit_only(b"import pandas as pd\n")
    # A syntax error is for the compiler to report, with its line.
    assert not _runner.imports_streamlit_only(b"import streamlit as st\ndef(\n")


def test_the_refusal_names_the_script_and_the_line_to_change(tmp_path):
    pytest.importorskip("streamlit")
    script = tmp_path / "app.py"
    script.write_text("import streamlit as st\nst.text('x')\n", encoding="utf-8")

    with pytest.raises(StreamlitAPIException) as info:
        _runner.check_script_imports(str(script), script.read_bytes())

    assert "`app.py` imports the `streamlit` package itself" in str(info.value)
    assert "`import streamlit as st` to `import blitnoi as st`" in str(info.value)
    assert "`blitnoi.runner.streamlitAlias`" in str(info.value)
    assert info.value.error_id == "streamlit-imported-under-blitnoi"


def test_a_blitnoi_script_passes_the_check(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\nst.text('x')\n", encoding="utf-8")

    _runner.check_script_imports(str(script), script.read_bytes())
