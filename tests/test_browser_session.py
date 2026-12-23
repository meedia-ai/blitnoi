# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The session of an app in the browser (docs/specs/wasm_spike.md), driven on
the host with the browser build's names in place of the server's: the
session protocol frames it sends for a run, a click, a deferred download and
an upload, read as the page reads them.
`BLITNOI_BROWSER=1` must be set before `blitnoi` is imported, so each test
runs a script in a subprocess."""

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

HELLO = """\
import blitnoi as st

st.title("Hello")
name = st.text_input("Your name", "world")
st.write(f"Hello, {name}!")
if "count" not in st.session_state:
    st.session_state.count = 0
st.button("+1", on_click=lambda: st.session_state.__setitem__("count", st.session_state.count + 1))
st.metric("Count", st.session_state.count)
st.download_button("Report", lambda: b"a,b\\n1,2\\n", file_name="report.csv", mime="text/csv")
uploaded = st.file_uploader("A file")
if uploaded is not None:
    st.write(f"Uploaded {uploaded.name}: {len(uploaded.getvalue())} bytes")
"""

# The page's side of the session protocol, as far as the tests read it: a
# Hello, commands, and acknowledgements of what the worker's session sent,
# with the page that its updates build, node by node.
PAGE = """\
import json, os, sys
os.environ["BLITNOI_BROWSER"] = "1"
from blitnoi import _browser
from blitnoi.proto import Session_pb2 as wire
from blitnoi.proto.ClientState_pb2 import ClientState
from blitnoi.proto.Element_pb2 import Element
from blitnoi.proto.ForwardMsg_pb2 import BackendOperationResponse, ForwardMsg
from blitnoi.proto.Navigation_pb2 import Navigation
from blitnoi.proto.NewSession_pb2 import NewSession
from blitnoi.proto.SessionStatus_pb2 import SessionStatus


class Page:
    def __init__(self, script, **options):
        self.out = []
        self.session = _browser.start(script, self.out.append, **options)
        self.nodes = {}
        self.events = []
        self.generation = 0
        self.client = ""
        self.seq = 0
        self.applied = None
        self.effect = 0
        self.outcome = 0
        hello = wire.ClientFrame(connection_generation=0)
        hello.hello.versions.append(1)
        hello.hello.tab_id = "tab"
        self.pump(hello)

    def pump(self, frame):
        self.session.handle(frame.SerializeToString())
        while self.out:
            batch = list(self.out)
            self.out.clear()
            if any([self.take(raw) for raw in batch]):
                ack = wire.ClientFrame(connection_generation=self.generation)
                ack.ack.applied.CopyFrom(self.applied)
                ack.ack.handled_effect = self.effect
                ack.ack.handled_outcome = self.outcome
                self.session.handle(ack.SerializeToString())

    def take(self, raw):
        frame = wire.ServerFrame.FromString(raw)
        kind = frame.WhichOneof("message")
        if kind == "welcome":
            self.generation = frame.welcome.connection_generation
            self.client = frame.welcome.client_instance_id
            self.applied = frame.welcome.current
            return False
        if kind == "update":
            self.applied = frame.update.revision
            for operation in frame.update.operations:
                self.operation(operation)
        elif kind == "effect":
            self.effect = frame.effect.seq
            self.operation(frame.effect.operation)
        elif kind == "outcome":
            self.outcome = frame.outcome.delivery_seq
            status = wire.CommandOutcome.Status.Name(frame.outcome.status)
            self.events.append("outcome=" + status + frame.outcome.code)
        else:
            raise AssertionError("unexpected " + kind)
        return True

    def operation(self, operation):
        change = operation.WhichOneof("change")
        value = getattr(operation, change)
        if change in ("insert", "replace"):
            element = None
            if value.content.kind == wire.Content.ELEMENT:
                element = Element.FromString(value.content.data)
            self.nodes[value.key] = (list(value.path), element)
        elif change == "remove":
            for key in value.keys:
                self.nodes.pop(key, None)
        elif change == "relocate":
            self.nodes[value.key] = (list(value.path), self.nodes[value.key][1])
        elif change == "run_started":
            self.events.append("run_started")
        elif change == "run_finished":
            status = ForwardMsg.ScriptFinishedStatus.Name(value.status)
            self.events.append("run_finished=" + status)
        elif change == "metadata" and value.kind == 4:
            theme = NewSession.FromString(value.data).custom_theme
            self.events.append("new_session primary=" + theme.primary_color)
        elif change == "metadata" and value.kind == 9:
            running = SessionStatus.FromString(value.data).script_is_running
            self.events.append("running" if running else "idle")
        elif change == "metadata" and value.kind == 23:
            navigation = Navigation.FromString(value.data)
            pages = [[p.page_name, p.help, p.is_default] for p in navigation.app_pages]
            self.events.append("navigation " + json.dumps(pages))
        elif change == "metadata" and value.kind == 27:
            response = BackendOperationResponse.FromString(value.data)
            self.events.append(
                "url=" + response.deferred_file.url + " error=" + response.error_msg
            )

    def command(self, name, request):
        self.seq += 1
        frame = wire.ClientFrame(connection_generation=self.generation)
        frame.command.client_instance_id = self.client
        frame.command.seq = self.seq
        getattr(frame.command, name).CopyFrom(request)
        self.pump(frame)

    def elements(self):
        \"\"\"The page's elements, in the order of their paths.\"\"\"
        return [element for _, element in sorted(self.nodes.values()) if element]

    def report(self):
        events = list(self.events)
        self.events.clear()
        kinds, ids, texts = [], {}, []
        for element in self.elements():
            kind = element.WhichOneof("type")
            kinds.append(kind)
            value = getattr(element, kind)
            if kind in ("button", "text_input", "file_uploader"):
                ids[kind] = value.id
            if kind == "download_button":
                ids["deferred"] = value.deferred_file_id
            if kind == "metric":
                texts.append("metric=" + value.body)
            if kind in ("markdown", "heading"):
                texts.append(value.body)
            if kind == "exception":
                texts.append(value.message)
        return {"events": events, "kinds": kinds, "ids": ids, "texts": texts}
"""

DRIVER = (
    PAGE
    + """
from blitnoi.proto.BackMsg_pb2 import BackendOperationRequest

media = []
page = Page(sys.argv[1], media=lambda url, data, mime, name: media.append([url, len(data), mime, name]))
report = {"runs": [], "media": media}

def rerun(widgets=()):
    state = ClientState(page_name="")
    for wid, kind, value in widgets:
        w = state.widget_states.widgets.add(id=wid)
        if kind == "file":
            w.file_uploader_state_value.uploaded_file_info.add(file_id=value, name="notes.txt", size=12)
        else:
            setattr(w, kind, value)
    page.command("rerun", state)
    report["runs"].append(page.report())

rerun()
ids = report["runs"][0]["ids"]
rerun([(ids["button"], "trigger_value", True)])
rerun([(ids["text_input"], "string_value", "tests")])
# The button's deferred file is the one the last run registered.
request = BackendOperationRequest(request_id="r1", session_id=page.session.id)
request.deferred_file.file_id = report["runs"][-1]["ids"]["deferred"]
page.command("backend_operation", request)
report["runs"].append(page.report())
page.session.upload("f1", "notes.txt", "text/plain", b"hello upload")
rerun([(ids["file_uploader"], "file", "f1")])
print("REPORT " + json.dumps(report))
"""
)


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    folder = tmp_path_factory.mktemp("browser")
    (folder / "hello.py").write_text(HELLO, encoding="utf-8")
    (folder / ".streamlit").mkdir()
    (folder / ".streamlit" / "config.toml").write_text(
        '[theme]\nprimaryColor = "#123456"\n', encoding="utf-8"
    )
    (folder / "driver.py").write_text(DRIVER, encoding="utf-8")
    run = subprocess.run(
        [sys.executable, str(folder / "driver.py"), str(folder / "hello.py")],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).parent,
    )
    lines = [line for line in run.stdout.splitlines() if line.startswith("REPORT ")]
    assert lines, run.stderr[-3000:]
    return json.loads(lines[0].removeprefix("REPORT "))


def test_a_run_sends_the_page_as_the_server_does(report):
    first = report["runs"][0]
    # The command is accepted, runs the script, and completes.
    assert first["events"] == [
        "outcome=ACCEPTED",
        "new_session primary=#123456",
        "run_started",
        "running",
        "run_finished=FINISHED_SUCCESSFULLY",
        "idle",
        "outcome=COMPLETED",
    ]
    assert "heading" in first["kinds"]
    assert "text_input" in first["kinds"]
    assert "metric=0" in first["texts"]
    assert "Hello, world!" in first["texts"]


def test_a_click_runs_the_callback_and_keeps_session_state(report):
    assert "metric=1" in report["runs"][1]["texts"]
    # The next run keeps the count: session state lives on.
    assert "metric=1" in report["runs"][2]["texts"]
    assert "Hello, tests!" in report["runs"][2]["texts"]


def test_a_deferred_download_is_made_when_asked(report):
    answer = next(
        event for event in report["runs"][3]["events"] if event.startswith("url=")
    )
    assert answer.endswith(" error=")
    url = answer.removeprefix("url=").split(" ")[0]
    assert url.startswith("/media/")
    assert url.endswith(".csv")
    assert any(entry[0] == url and entry[1] == 8 for entry in report["media"])
    assert report["runs"][3]["events"][-1] == "outcome=COMPLETED"


def test_an_upload_reaches_the_script(report):
    assert "Uploaded notes.txt: 12 bytes" in report["runs"][4]["texts"]


def test_the_theme_of_the_script_config_reaches_the_page(report):
    assert "new_session primary=#123456" in report["runs"][0]["events"]


NAVIGATION = """\
import blitnoi as st

def home():
    st.title("Home page")

def second():
    st.title("Second page")

st.navigation(
    [st.Page(home, title="Home", help="Where it starts"), st.Page(second, title="Second")]
).run()
"""

NAVIGATION_DRIVER = (
    PAGE
    + """
page = Page(sys.argv[1], media=lambda *args: None)
page.command("rerun", ClientState(page_name=""))
report = page.report()
pages = [json.loads(event.removeprefix("navigation ")) for event in report["events"]
         if event.startswith("navigation ")]
print("REPORT " + json.dumps({"pages": pages[-1] if pages else [], "texts": report["texts"]}))
"""
)


def test_a_multipage_app_sends_its_navigation(tmp_path):
    # The browser build's `navigation` takes the pages as the server's does,
    # `st.Page(help=...)` of Streamlit 1.67 included: a page it could not
    # unpack showed an exception instead of the app.
    (tmp_path / "app.py").write_text(NAVIGATION, encoding="utf-8")
    (tmp_path / "driver.py").write_text(NAVIGATION_DRIVER, encoding="utf-8")
    run = subprocess.run(
        [sys.executable, str(tmp_path / "driver.py"), str(tmp_path / "app.py")],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).parent,
    )
    lines = [line for line in run.stdout.splitlines() if line.startswith("REPORT ")]
    assert lines, run.stderr[-3000:]
    report = json.loads(lines[0].removeprefix("REPORT "))
    assert report["pages"] == [
        ["Home", "Where it starts", True],
        ["Second", "", False],
    ]
    assert report["texts"] == ["Home page"]


def _parameters(function: ast.FunctionDef) -> tuple[list[str], set[str]]:
    arguments = function.args
    positional = [arg.arg for arg in arguments.posonlyargs + arguments.args]
    return positional, {arg.arg for arg in arguments.kwonlyargs}


def test_the_browser_s_names_take_what_the_server_s_take():
    # `_browser_native` stands for the native module in the browser, name by
    # name. A parameter the server's function gained, which the package then
    # passes, must be one the browser's takes: nothing else compares them,
    # since the browser tests run the wheel as it was last built.
    package = Path(__file__).parents[1] / "python" / "blitnoi"
    server = {
        node.name: _parameters(node)
        for node in ast.parse(
            (package / "_blitnoi.pyi").read_text(encoding="utf-8")
        ).body
        if isinstance(node, ast.FunctionDef)
    }
    differing = []
    for node in ast.parse(
        (package / "_browser_native.py").read_text(encoding="utf-8")
    ).body:
        if not isinstance(node, ast.FunctionDef) or node.name not in server:
            continue
        if not any(
            isinstance(decorator, ast.Name) and decorator.id == "native"
            for decorator in node.decorator_list
        ):
            continue
        if node.args.vararg or node.args.kwarg:
            continue
        positional, keywords = _parameters(node)
        wanted_positional, wanted_keywords = server[node.name]
        # In the server's order where they go by position; by name, either
        # kind takes them.
        if (
            positional[: len(wanted_positional)] != wanted_positional
            and set(wanted_positional) - set(positional) - keywords
        ) or wanted_keywords - keywords - set(positional):
            differing.append(node.name)
    assert differing == []


def test_the_browser_runtime_sends_logo_sizes(tmp_path):
    """`st.logo`'s pixel and header sizes (Streamlit 1.68) in the browser."""
    driver = tmp_path / "logo.py"
    driver.write_text(
        """
import os
os.environ["BLITNOI_BROWSER"] = "1"
from blitnoi import _blitnoi, _browser_native as native
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

sent = []
run = native.Run(sent.append, "session", "main", None)
native.begin_run(run)
# The arguments `st.logo("🦜", size=48, icon_size="Small")` gives.
_blitnoi.logo(
    image="🦜", image_type=1, link="", icon_image="", icon_image_type=0,
    size="", size_px=48, icon_size="small", icon_size_px=0,
)
native.end_run()
[logo] = [ForwardMsg.FromString(raw).logo for raw in sent]
assert (logo.size, logo.size_px, logo.icon_size, logo.icon_size_px) == ("", 48, "small", 0)
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(driver)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
