# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The names loaded when first used keep their types for the type checkers,
and are still loaded only when used."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

APP = """
from typing_extensions import assert_type
import blitnoi as bn

assert_type(bn.ext.i18n.locale, str)
assert_type(bn.ext.i18n.direction, str)
bn.ext.sessions
bn.ext.auth.require
bn.connections.SQLConnection
bn.App("app.py")
bn.connection("db", type="sql")
bn.ext.missing_name
"""


# What the commands return, by their arguments: Streamlit's overloads
# (python/blitnoi/_overloads.pyi), with Blitnoï's parameters.
WIDGETS = """
from datetime import date, datetime, time
from typing import Any
import pandas as pd
from typing_extensions import assert_type
import blitnoi as bn
from blitnoi.connections import SQLConnection
from blitnoi._chat import ChatInputValue
from blitnoi._data import DataframeState
from blitnoi._delta_generator import DeltaGenerator
from blitnoi._files import UploadedFile

def app(anything: Any, index: int | None, count: int, mode: str) -> None:
    assert_type(bn.number_input("n", value=500), int)
    assert_type(bn.sidebar.number_input("n", 1, 20, 1, focus=True), int)
    assert_type(bn.number_input("n", value=1.5), float)
    assert_type(bn.number_input("n", value=None, step=1), int | None)
    assert_type(bn.text_input("t"), str)
    assert_type(bn.text_input("t", value=None), str | None)
    assert_type(bn.text_area("t", height=200), str)
    assert_type(bn.selectbox("s", ["a", "b"]), str)
    assert_type(bn.selectbox("s", ["a"], index), str | None)
    assert_type(bn.selectbox("s", [1], accept_new_options=True), int | str)
    assert_type(bn.radio("r", ["a"], index=None), str | None)
    assert_type(bn.multiselect("m", ["a"]), list[str])
    assert_type(bn.pills("p", ["a"]), str | None)
    assert_type(bn.pills("p", ["a"], selection_mode="multi"), list[str])
    assert_type(bn.segmented_control("p", ["a"], default="a", required=True), str)
    assert_type(bn.slider("s", 0, 10), int)
    assert_type(bn.slider("s", 0, 10, (2, 5)), tuple[int, int])
    assert_type(bn.slider("s", value=date(2026, 1, 1)), date)
    assert_type(bn.select_slider("s", ["a", "b"]), str)
    assert_type(bn.date_input("d"), date)
    assert_type(bn.date_input("d", None), date | None)
    assert_type(bn.time_input("d"), time)
    assert_type(bn.datetime_input("d"), datetime)
    assert_type(bn.file_uploader("f"), UploadedFile | None)
    assert_type(bn.file_uploader("f", accept_multiple_files=True), list[UploadedFile])
    assert_type(bn.chat_input("c"), str | None)
    assert_type(bn.chat_input("c", accept_file=True), ChatInputValue | None)
    assert_type(bn.dataframe([1]), DeltaGenerator)
    assert_type(bn.dataframe([1], on_select="rerun"), DataframeState)
    assert_type(bn.data_editor(pd.DataFrame()), pd.DataFrame)
    assert_type(bn.columns(count), list[DeltaGenerator])
    left, right = bn.columns(2)
    assert_type(bn.link_button("l", "/", on_click="rerun"), bool)
    assert_type(bn.connection("db", type="sql"), SQLConnection)
    # Not foreseen by the overloads, and not errors.
    bn.selectbox("s", anything).upper()
    bn.file_uploader("f", destination="disk").path
    bn.dataframe([1], on_select=mode)
    bn.connection("reports").query("select 1")
"""


# The functions `st.cache_data` and `st.cache_resource` decorate keep their
# types. The calls marked "wrong" are the only errors.
CACHES = """
from typing import Any
from typing_extensions import assert_type
import blitnoi as bn

@bn.cache_data
def bare(x: int, y: str = "") -> str:
    return y

@bn.cache_data(ttl=60, max_entries=3)
def with_arguments(x: int) -> list[int]:
    return [x]

@bn.cache_resource
def resource() -> dict[str, int]:
    return {}

@bn.cache_resource(scope="session")
async def awaited(x: int) -> str:
    return ""

class Model:
    @bn.cache_data
    def method(self, x: int) -> str:
        return ""

    @classmethod
    @bn.cache_data
    def of_class(cls, x: int) -> str:
        return ""

    @staticmethod
    @bn.cache_data
    def static(x: int) -> str:
        return ""

async def app(either: bool) -> None:
    assert_type(bare(1), str)
    assert_type(with_arguments(1), list[int])
    assert_type(resource(), dict[str, int])
    assert_type(await awaited(1), str)
    Model.static(1).upper()
    assert_type(bn.cache_data(len, ttl=3)([1]), int)
    Model().method(1).upper()
    Model().method.clear(1)
    Model.of_class(1)
    bare.clear()
    bare.clear(1)
    bare.__name__.upper()
    bn.cache_data.clear()
    bn.cache_data(lambda x: x + 1)(1)
    bn.cache_data(bare if either else resource)
    bare("x")  # wrong
    bare()  # wrong
    bare(1).missing  # wrong
"""


def wrong_lines(errors: str) -> list[int]:
    return sorted({int(line.split(":")[1]) for line in errors.splitlines()})


EXPECTED = [n for n, line in enumerate(CACHES.splitlines(), 1) if "# wrong" in line]


def check(app: str, folder: Path) -> str:
    """The errors ty finds in `app`."""
    pytest.importorskip("ty")
    (folder / "app.py").write_text(app, encoding="utf-8")
    config = folder / "ty.toml"
    config.write_text(
        f"[environment]\npython = {sys.prefix!r}\n"
        f"extra-paths = [{str(ROOT / 'python')!r}]\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable, "-m", "ty", "check", "--config-file", config,
            "--output-format", "concise", "--color", "never", "app.py",
        ],
        cwd=folder, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert result.returncode in {0, 1}, result.stdout + result.stderr
    return "\n".join(line for line in result.stdout.splitlines() if "error[" in line)


def test_a_type_checker_sees_the_lazy_names(tmp_path):
    errors = check(APP, tmp_path).splitlines()
    assert len(errors) == 1, errors
    assert "missing_name" in errors[0]


def test_a_type_checker_sees_what_the_commands_return(tmp_path):
    assert check(WIDGETS, tmp_path) == ""
    wrong = WIDGETS.replace(
        "left, right = bn.columns(2)", "left, right = bn.columns(3)"
    )
    assert "app.py" in check(wrong, tmp_path)


def test_a_type_checker_sees_the_types_of_the_cached_functions(tmp_path):
    assert wrong_lines(check(CACHES, tmp_path)) == EXPECTED


def test_mypy_sees_the_types_of_the_cached_functions(tmp_path):
    pytest.importorskip("mypy")
    # ty leaves the cached methods untyped; mypy sees them.
    typed = (
        CACHES + '    assert_type(Model().method(1), str)\n    Model().method("x")\n'
    )
    (tmp_path / "app.py").write_text(typed, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "--cache-dir", "cache", "app.py"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
        env={**os.environ, "MYPYPATH": str(ROOT / "python")},
    )  # fmt: skip
    errors = "\n".join(x for x in result.stdout.splitlines() if " error: " in x)
    expected = [*EXPECTED, len(typed.splitlines())]
    assert wrong_lines(errors) == expected, result.stdout + result.stderr


def test_mypy_sees_what_the_commands_return(tmp_path):
    pytest.importorskip("mypy")
    app = tmp_path / "app.py"
    app.write_text(WIDGETS, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "--cache-dir", tmp_path / "cache", app],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )  # fmt: skip
    # Without pandas' stubs, a dataframe is Any to mypy.
    errors = [
        line
        for line in result.stdout.splitlines()
        if " error: " in line and "DataFrame" not in line
    ]
    assert errors == [], result.stdout + result.stderr


def test_the_overloads_are_streamlit_s_release():
    script = ROOT / "scripts" / "generate-overloads.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_lazy_names_load_only_when_used():
    code = (
        "import sys, blitnoi as bn\n"
        "assert not {'blitnoi._app', 'blitnoi.connections', 'blitnoi.ext.auth'}"
        " & set(sys.modules)\n"
        "bn.ext\n"
        "assert 'blitnoi.ext.auth' not in sys.modules\n"
        "assert 'TYPE_CHECKING' not in dir(bn) + dir(bn.ext)\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
