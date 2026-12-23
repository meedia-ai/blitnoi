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
# Parts adapted from Streamlit 1.69's `starlette_app_test.py`,
# `script_runner_test.py` and `navigation_test.py` for Blitnoï.
"""`st.App` with a function in place of a script (Streamlit 1.69, #18381):
which callables it takes, how the runs of one differ from a script's, and
environment variables that set options for it (#18176)."""

from __future__ import annotations

import asyncio
import functools
import importlib
import json
import operator
import os
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from server_utils import free_port, server

import blitnoi as bn
from blitnoi import _app, _config, _navigation, _runner, cli
from blitnoi._app import App
from blitnoi.errors import StreamlitAPIException, StreamlitInvalidParameterTypeError

THIS_FILE = Path(__file__).resolve()


def _main() -> None:
    return


def _main_with_args(label: str, *, suffix: str = "!") -> None:
    _ = (label, suffix)


async def _async_main() -> None:
    return


async def _async_generator_main():
    yield 1


def _generator_main():
    yield 1


class _Callable:
    def __call__(self) -> None:
        return None


class _InheritedCallable(_Callable):
    pass


class _CallableWithArg:
    def __call__(self, required: int) -> None:
        _ = required


class _AsyncCallable:
    async def __call__(self) -> None:
        return None


class _GeneratorCallable:
    def __call__(self):
        yield 1


class _Host:
    def render(self) -> None:
        return None


class _CallablePath:
    def __init__(self, path: str) -> None:
        self._path = path

    def __fspath__(self) -> str:
        return self._path

    def __call__(self) -> None:
        raise AssertionError("a path comes first")


class _BytesPath:
    def __fspath__(self) -> bytes:
        return b"main.py"


def _decorated(function: Any) -> Any:
    @functools.wraps(function)
    def wrapper() -> None:
        function()

    return wrapper


# pylint: disable-next=keyword-arg-before-vararg
def _with_defaults(x: int = 1, *args: Any, **kwargs: Any) -> None:
    _ = (x, args, kwargs)


@pytest.mark.parametrize(
    "entrypoint",
    [
        _main,
        lambda: None,
        _Host().render,
        functools.partial(_main_with_args, "hi"),
        functools.partial(functools.partial(_main_with_args, "hi"), suffix="?"),
        functools.partial(_Callable()),
        _Callable(),
        _InheritedCallable(),
        _decorated(_main),
        _with_defaults,
    ],
)
def test_callables_without_arguments_are_taken(entrypoint):
    app = App(entrypoint)

    assert app.script_path == THIS_FILE
    assert app._script_entrypoint is entrypoint


@pytest.mark.parametrize("value", [None, 123, ["main.py"], _BytesPath()])
def test_other_types_are_refused(value):
    with pytest.raises(StreamlitInvalidParameterTypeError, match="script_path"):
        App(value)


@pytest.mark.parametrize(
    ("entrypoint", "error_id"),
    [
        (_async_main, "app-async-callable-not-supported"),
        (_async_generator_main, "app-async-callable-not-supported"),
        (functools.partial(_async_main), "app-async-callable-not-supported"),
        (_AsyncCallable(), "app-async-callable-not-supported"),
        (functools.partial(_AsyncCallable()), "app-async-callable-not-supported"),
        (_generator_main, "app-generator-callable-not-supported"),
        (functools.partial(_generator_main), "app-generator-callable-not-supported"),
        (_GeneratorCallable(), "app-generator-callable-not-supported"),
        (
            functools.partial(_GeneratorCallable()),
            "app-generator-callable-not-supported",
        ),
        (_main_with_args, "app-callable-requires-arguments"),
        (
            functools.partial(_main_with_args, suffix="?"),
            "app-callable-requires-arguments",
        ),
        (_CallableWithArg(), "app-callable-requires-arguments"),
        # A builtin has no source file.
        (dict, "app-callable-missing-source-file"),
    ],
)
def test_callables_that_cannot_run_are_refused(entrypoint, error_id):
    with pytest.raises(StreamlitAPIException) as refused:
        App(entrypoint)

    assert refused.value.error_id == error_id


def test_code_without_a_file_is_refused():
    namespace: dict[str, Any] = {}
    exec("def dynamic_main():\n    pass\n", namespace)

    with pytest.raises(StreamlitAPIException) as refused:
        App(namespace["dynamic_main"])

    assert refused.value.error_id == "app-callable-missing-source-file"


@pytest.mark.skipif(sys.version_info < (3, 14), reason="PEP 649 came in Python 3.14")
def test_annotations_only_type_checkers_know_are_taken():
    namespace: dict[str, Any] = {}
    code = "def main(scale: UndefinedType = None) -> None:\n    pass\n"
    exec(compile(code, str(THIS_FILE), "exec", dont_inherit=True), namespace)

    assert App(namespace["main"])._script_entrypoint is namespace["main"]


def test_the_source_is_the_file_of_the_wrapped_function(tmp_path, monkeypatch):
    module_file = tmp_path / "external_ui_mod.py"
    module_file.write_text("def render(prefix=''):\n    pass\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    module = importlib.import_module("external_ui_mod")
    monkeypatch.delitem(sys.modules, "external_ui_mod")

    assert App(module.render).script_path == module_file.resolve()
    # Not the standard library's functools.py.
    decorated = _decorated(functools.partial(module.render, "hi"))
    assert App(decorated).script_path == module_file.resolve()

    class BrokenWrapped:
        @property
        # pylint: disable-next=bad-dunder-name
        def __wrapped__(self) -> Any:  # noqa: PLW3201 (as functools names it)
            raise RuntimeError("broken descriptor")

        def __call__(self) -> None:
            return None

    assert App(BrokenWrapped()).script_path == THIS_FILE


def test_a_path_that_is_callable_is_a_path(tmp_path):
    script = tmp_path / "main.py"
    app = App(_CallablePath(str(script)))  # type: ignore[arg-type]

    assert app.script_path == script
    assert app._script_entrypoint is None


async def _coroutine() -> None:
    return


def _future() -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.create_future()
    finally:
        loop.close()


@pytest.mark.parametrize(
    ("make", "closed"),
    [
        (_coroutine, lambda result: result.cr_frame is None),
        (_generator_main, lambda result: result.gi_frame is None),
        (_async_generator_main, lambda _: True),
        (_future, lambda result: result.cancelled()),
    ],
)
def test_what_remains_to_be_run_is_closed_and_refused(make, closed):
    returned = []

    def entrypoint() -> Any:
        returned.append(make())
        return returned[0]

    with pytest.raises(StreamlitAPIException) as refused:
        _runner.run_entrypoint(entrypoint)

    assert refused.value.error_id == "app-callable-returns-awaitable-or-generator"
    assert closed(returned[0])


def test_other_results_are_ignored():
    _runner.run_entrypoint(lambda: 42)


def test_the_callable_is_the_app_s_own_source_s(monkeypatch):
    monkeypatch.setattr(_app, "_entrypoint", (str(THIS_FILE), _main))

    assert _app.serves_callable()
    assert _app.entrypoint_of(str(THIS_FILE)) is _main
    assert _app.entrypoint_of(str(THIS_FILE.with_name("other.py"))) is None
    # Its source is not watched: the browser offers no "Auto rerun".
    monkeypatch.setitem(_config._values, "server.allowRunOnSave", True)
    assert _config.client_config()["allow_run_on_save"] is False
    monkeypatch.setattr(_app, "_entrypoint", None)
    assert _config.client_config()["allow_run_on_save"] is True


# Pages.


def test_a_callable_has_no_pages_directory(tmp_path, monkeypatch):
    (tmp_path / "pages").mkdir()
    script = str(tmp_path / "app.py")
    monkeypatch.setattr(_navigation.PagesState, "uses_pages_directory", None)

    state = _navigation.PagesState(script, "hash", disable_pages_directory=True)
    assert state.is_pages_directory_enabled is False
    assert _navigation.PagesState.uses_pages_directory is None

    monkeypatch.setattr(_navigation.PagesState, "uses_pages_directory", True)
    assert state.is_pages_directory_enabled is False
    assert _navigation.PagesState(script, "hash").is_pages_directory_enabled is True


@pytest.mark.parametrize(
    "use",
    [
        operator.attrgetter("title"),
        operator.attrgetter("icon"),
        operator.attrgetter("url_path"),
        operator.methodcaller("run"),
    ],
)
def test_a_page_made_outside_a_run_cannot_be_used(use):
    page = bn.Page(_main, title="Overview")

    with pytest.raises(StreamlitAPIException) as refused:
        use(page)

    assert refused.value.error_id == "page-created-outside-script-run"


def test_the_default_page_made_outside_a_run_has_no_path():
    page = bn.Page(_main, title="Home", default=True)

    with pytest.raises(StreamlitAPIException) as refused:
        _ = page.url_path

    assert refused.value.error_id == "page-created-outside-script-run"


def test_navigation_without_a_run_still_does_nothing():
    page = bn.Page(_main, title="Bare")

    assert page.is_external is False
    assert page.external_url is None
    bn.navigation([page]).run()


# End to end.

# Each case is one interaction.
APP = """\
import streamlit as st

assert st.__name__ == "blitnoi"
guards = 0
module_runs = 0
early = st.Page(lambda: None, title="Early")
returned_early = st.navigation([st.Page(lambda: None, title="Bare")])


def awaitable():
    async def nothing():
        pass

    return nothing()


@st.fragment
def fragment():
    st.number_input("Fragment", key="number")
    st.session_state.fragment_runs = st.session_state.get("fragment_runs", 0) + 1
    st.text(f"fragment={st.session_state.fragment_runs}")


CASES = {
    "": lambda: None,
    "stop": st.stop,
    "error": lambda: 1 / 0,
    "awaitable": awaitable,
    "navigation": lambda: st.navigation([early]),
    "switch_page": lambda: st.switch_page(early),
    "page_link": lambda: st.page_link(early),
    "run": early.run,
    "returned": returned_early.run,
    "is_external": lambda: early.is_external,
    "external_url": lambda: early.external_url,
    "missing_switch": lambda: st.switch_page("missing.py"),
    "missing_link": lambda: st.page_link("missing.py", label="Missing"),
}


def main():
    global module_runs
    module_runs += 1
    st.session_state.runs = st.session_state.get("runs", 0) + 1
    st.text(
        f"runs={st.session_state.runs} module={module_runs} guard={guards} "
        f"upload={st.get_option('server.maxUploadSize')}"
    )
    case = st.text_input("Case", key="case")
    fragment()
    if case == "rerun" and not st.session_state.get("again"):
        st.session_state.again = True
        st.rerun()
    result = CASES.get(case, lambda: None)()
    st.text("after")
    return result


app = st.App(main)

if __name__ == "__main__":
    guards += 1
    app.run()
"""


def environment(home: Path, port: int, **variables: str) -> dict[str, str]:
    """The options, by environment variables, and a home folder apart."""
    return {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "STREAMLIT_SERVER_PORT": str(port),
        "STREAMLIT_SERVER_ADDRESS": "127.0.0.1",
        "STREAMLIT_SERVER_HEADLESS": "true",
        "STREAMLIT_SERVER_ENABLE_AGENT_API": "true",
        "STREAMLIT_SERVER_MAX_UPLOAD_SIZE": "7",
        **variables,
    }


def command(through: str, launcher: Path, port: int) -> list[str]:
    if through == "python":
        return [sys.executable, "-u", str(launcher)]
    if through == "run":
        return [sys.executable, "-m", "blitnoi", "run", str(launcher)]
    return [sys.executable, "-m", "uvicorn", "launcher:app",
            "--app-dir", str(launcher.parent), "--port", str(port)]  # fmt: skip


@pytest.fixture(scope="module", params=["python", "run", "uvicorn"])
def served(request, tmp_path_factory):
    """How the app was started, and its port."""
    folder = tmp_path_factory.mktemp(f"callable-{request.param}")
    launcher = folder / "launcher.py"
    launcher.write_text(APP, encoding="utf-8")
    # Not the pages of a callable's app.
    (folder / "pages").mkdir()
    (folder / "pages" / "other.py").write_text("", encoding="utf-8")
    (folder / "home").mkdir()
    port = free_port()
    env = environment(folder / "home", port)
    # `blitnoi run` alone aliases `streamlit` before it imports the launcher.
    if request.param != "run":
        launcher.write_text(
            APP.replace("import streamlit as st", "import blitnoi as st"),
            encoding="utf-8",
        )
    with server(command(request.param, launcher, port), port, env=env):
        yield request.param, port


def interact(port: int, **body: Any) -> dict[str, Any]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/_stcore/agent/interact",
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def test_the_function_runs_again_not_its_module(served):
    through, port = served

    first = interact(port)
    second = interact(port, session_id=first["session_id"])

    guard = 1 if through == "python" else 0
    for run, document in ((1, first), (2, second)):
        page = json.dumps(document)
        assert f"runs={run} module=" in page
        assert f" guard={guard} " in page
        assert "upload=7" in page
        assert "after" in page
        # pages/ is not read.
        assert "other" not in page


def test_a_fragment_runs_alone(served):
    _, port = served
    first = interact(port)

    second = json.dumps(
        interact(port, session_id=first["session_id"], widget_state={"number": 2})
    )

    assert "fragment=1" in json.dumps(first)
    assert "fragment=2" in second
    assert "runs=1 " in second


@pytest.mark.parametrize(
    ("case", "shown"),
    [
        ("error", "division by zero"),
        ("awaitable", "must not return an awaitable or generator"),
        ("navigation", "`st.Page` object was created outside of a"),
        ("switch_page", "`st.Page` object was created outside of a"),
        ("page_link", "`st.Page` object was created outside of a"),
        ("run", "`st.Page` object was created outside of a"),
        ("returned", "`st.Page` object was created outside of a"),
        ("is_external", "`st.Page` object was created outside of a"),
        ("external_url", "`st.Page` object was created outside of a"),
        ("missing_switch", "st.navigation"),
        ("missing_link", "st.navigation"),
    ],
)
def test_errors_show_in_the_page(served, case, shown):
    _, port = served
    session = interact(port)["session_id"]

    page = json.dumps(interact(port, session_id=session, widget_state={"case": case}))

    assert shown in page
    if case.startswith("missing"):
        assert "pages/" not in page


def test_stop_and_rerun(served):
    _, port = served
    session = interact(port)["session_id"]

    stopped = json.dumps(
        interact(port, session_id=session, widget_state={"case": "stop"})
    )
    assert "runs=2 " in stopped
    assert '"after"' not in stopped

    again = json.dumps(
        interact(port, session_id=session, widget_state={"case": "rerun"})
    )
    assert "runs=4 " in again


# Environment variables of the wrong type.


@pytest.mark.parametrize(
    ("through", "code"), [("python", 2), ("run", 2), ("uvicorn", 3)]
)
def test_a_wrong_environment_variable_stops_the_startup(tmp_path, through, code):
    launcher = tmp_path / "launcher.py"
    launcher.write_text(
        "import blitnoi as st\napp = st.App(lambda: None)\n"
        'if __name__ == "__main__":\n    app.run()\n',
        encoding="utf-8",
    )
    port = free_port()

    ended = subprocess.run(
        command(through, launcher, port),
        env=environment(tmp_path, port, STREAMLIT_SERVER_MAX_UPLOAD_SIZE="abc"),
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )

    assert ended.returncode == code, ended.stderr
    assert (
        "Invalid value for '--server.maxUploadSize' (env var: "
        "'STREAMLIT_SERVER_MAX_UPLOAD_SIZE'): 'abc' is not a valid integer."
    ) in ended.stderr


def test_an_override_wins_over_a_wrong_environment_variable(tmp_path, monkeypatch):
    served_with = []
    monkeypatch.setattr(
        cli,
        "run_app",
        lambda app, launcher, args, flags, **_: served_with.append(flags),
    )
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "launcher.py")])
    monkeypatch.setenv("STREAMLIT_SERVER_MAX_UPLOAD_SIZE", "abc")

    App(_main).run(config={"server.maxUploadSize": 300})

    assert served_with[0]["server.maxUploadSize"] == 300
