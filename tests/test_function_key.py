# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The key of a cached function, found again without tokenizing its source
on each run while its file is unchanged."""

import inspect
import os
from pathlib import Path

import pytest

from blitnoi import _caching
from blitnoi._caching import _function_key, _function_source

SCRIPT = """\
import functools


def load(n):
    total = 0
    for i in range(n):
        total += i
    return total


@functools.lru_cache
def decorated(n):
    return n + 1


class Holder:
    def method(self):
        return "method"
"""


@pytest.fixture(autouse=True)
def empty_sources():
    _caching._SOURCES.clear()
    yield
    _caching._SOURCES.clear()


@pytest.fixture
def getsource_calls(monkeypatch):
    calls = []
    getsource = inspect.getsource

    def counting(obj):
        calls.append(obj)
        return getsource(obj)

    monkeypatch.setattr(_caching.inspect, "getsource", counting)
    return calls


def run(path):
    """One run of the script at `path`, as the runner does it."""
    code = compile(Path(path).read_text(encoding="utf-8"), str(path), "exec")
    namespace = {"__name__": "__main__"}
    exec(code, namespace)
    return namespace


def write(path, text, mtime=None):
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def test_the_source_is_the_one_inspect_finds(tmp_path):
    path = tmp_path / "app.py"
    write(path, SCRIPT)
    namespace = run(path)
    for func in (
        namespace["load"],
        namespace["decorated"],
        namespace["Holder"].method,
    ):
        assert _function_source(func) == inspect.getsource(func)
        # Found again from what is kept.
        assert _function_source(func) == inspect.getsource(func)


def test_a_function_defined_again_is_not_tokenized_again(tmp_path, getsource_calls):
    path = tmp_path / "app.py"
    write(path, SCRIPT)
    keys = {_function_key("cache_data", run(path)["load"]) for _ in range(5)}
    assert len(keys) == 1
    assert len(getsource_calls) == 1


def test_each_function_of_a_file_keeps_its_own_source(tmp_path, getsource_calls):
    path = tmp_path / "app.py"
    write(path, SCRIPT)
    for _ in range(3):
        namespace = run(path)
        load = _function_key("cache_data", namespace["load"])
        method = _function_key("cache_data", namespace["Holder"].method)
        assert load != method
    assert len(getsource_calls) == 2


def test_an_edit_that_keeps_the_modification_time_changes_the_key(tmp_path):
    path = tmp_path / "app.py"
    write(path, SCRIPT, mtime=1_700_000_000)
    before = _function_key("cache_data", run(path)["load"])
    write(path, SCRIPT.replace("total += i", "total += 2 * i"), mtime=1_700_000_000)
    after = _function_key("cache_data", run(path)["load"])
    assert before != after
    assert after == _function_key("cache_data", run(path)["load"])


def test_an_edit_that_keeps_the_size_changes_the_key(tmp_path):
    path = tmp_path / "app.py"
    write(path, SCRIPT, mtime=1_700_000_000)
    before = _function_key("cache_data", run(path)["load"])
    write(path, SCRIPT.replace("total += i", "total -= i"), mtime=1_700_000_100)
    after = _function_key("cache_data", run(path)["load"])
    assert before != after


def test_a_function_moved_in_its_file_keeps_its_key(tmp_path):
    path = tmp_path / "app.py"
    write(path, SCRIPT)
    before = _function_key("cache_data", run(path)["load"])
    write(path, "# A comment.\n\nVALUE = 1\n" + SCRIPT)
    moved = run(path)["load"]
    assert moved.__code__.co_firstlineno > 4
    assert _function_key("cache_data", moved) == before


def test_a_function_without_a_file_keeps_its_key():
    namespace = {}
    exec(compile("def f():\n    return 1\n", "<string>", "exec"), namespace)
    first = _function_key("cache_data", namespace["f"])
    exec(compile("def f():\n    return 1\n", "<string>", "exec"), namespace)
    assert _function_key("cache_data", namespace["f"]) == first
    assert "<string>" not in _caching._SOURCES


def test_the_sources_kept_are_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(_caching, "_SOURCES_MAX_FILES", 3)
    for i in range(5):
        path = tmp_path / f"app{i}.py"
        write(path, SCRIPT)
        _function_key("cache_data", run(path)["load"])
    assert list(_caching._SOURCES) == [
        str(tmp_path / f"app{i}.py") for i in range(2, 5)
    ]
