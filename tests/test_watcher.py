# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Watching the app's sources, in-process."""

import os
import sys

import pytest

from blitnoi import _watcher
from blitnoi._watcher import _SourcesWatcher


class _Pages:
    """The pages of a session, as `PagesState` gives them."""

    def __init__(self, script_path: str) -> None:
        self._script_path = script_path

    def get_pages(self) -> dict[str, dict[str, str]]:
        return {"page-hash": {"script_path": self._script_path}}


def test_pages_already_watched_cost_no_system_call(tmp_path, monkeypatch):
    # Each run updates the watcher: with many sessions, a page must not be
    # looked at on disk again and again.
    page = tmp_path / "page.py"
    page.write_text("", encoding="utf-8")
    watcher = _SourcesWatcher()
    watcher._enabled = True
    # The modules the scripts imported are not under test.
    watcher._cached_sys_modules = set(sys.modules)
    watched = []
    monkeypatch.setattr(
        watcher,
        "_watch",
        lambda path, module_name, is_directory=False: watched.append(path),
    )
    looked_at = []
    isfile = os.path.isfile
    monkeypatch.setattr(
        os.path, "isfile", lambda path: looked_at.append(path) or isfile(path)
    )

    for _ in range(3):
        watcher.update([_Pages(str(page))])

    assert watched == [os.path.realpath(page)]
    assert looked_at.count(str(page)) == 1


def test_module_membership_changes_are_detected_even_at_the_same_size(monkeypatch):
    watcher = _SourcesWatcher()
    watcher._enabled = True
    modules = {"before": object()}
    watcher._cached_sys_modules = set(modules)
    monkeypatch.setattr(sys, "modules", modules)
    inspected = []
    monkeypatch.setattr(
        _watcher, "_module_paths", lambda module: inspected.append(module) or []
    )
    watcher.update([])
    assert inspected == []
    modules["after"] = modules.pop("before")
    watcher.update([])
    assert inspected == list(modules.values())
    assert watcher._cached_sys_modules == {"after"}
    watcher.update([])
    assert inspected == list(modules.values())


def test_pages_whose_file_is_missing_are_looked_at_again(tmp_path, monkeypatch):
    page = tmp_path / "later.py"
    watcher = _SourcesWatcher()
    watcher._enabled = True
    watcher._cached_sys_modules = set(sys.modules)
    watched = []
    monkeypatch.setattr(
        watcher,
        "_watch",
        lambda path, module_name, is_directory=False: watched.append(path),
    )

    watcher.update([_Pages(str(page))])
    page.write_text("", encoding="utf-8")
    watcher.update([_Pages(str(page))])

    assert watched == [os.path.realpath(page)]


@pytest.mark.parametrize("type_name", ["_NamespacePath", "NamespacePath"])
def test_namespace_packages_are_watched_on_every_python(tmp_path, type_name):
    """Streamlit 1.66 (#17426): Python 3.15 names the path of a namespace
    package `NamespacePath`, where earlier ones name it `_NamespacePath`."""
    import types

    path_type = type(type_name, (), {"_path": [str(tmp_path)]})
    module = types.ModuleType("ns")
    module.__path__ = path_type()  # type: ignore[assignment]

    assert _watcher._module_paths(module) == {os.path.realpath(tmp_path)}


def test_watched_folders_see_their_files_written_in_place(tmp_path):
    # Writing a file in place leaves its folder's time as it was: a folder of
    # `server.folderWatchList` is watched through its files.
    data = tmp_path / "sub" / "data.csv"
    data.parent.mkdir()
    data.write_text("a\n1\n", encoding="utf-8")
    changed = []
    watch = _watcher._Watch(str(tmp_path), changed.append, "**/*")
    folder_time = tmp_path.stat().st_mtime_ns

    watch.check()
    assert changed == []

    data.write_text("a\n2\n", encoding="utf-8")
    stat = data.stat()
    os.utime(data, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert tmp_path.stat().st_mtime_ns == folder_time
    watch.check()
    assert changed == [str(tmp_path)]

    watch.check()
    assert changed == [str(tmp_path)]


# The modules' paths, found once per module object (Streamlit 1.68, #18162).


def _module(name, path):
    import types

    module = types.ModuleType(name)
    module.__file__ = str(path)
    return module


@pytest.fixture
def scanned(tmp_path, monkeypatch):
    """A watcher of the app in `tmp_path`, with its own `sys.modules`; the
    modules it looks at, and the paths it watches."""
    watcher = _SourcesWatcher()
    watcher._enabled = True
    watcher._script_folder = str(tmp_path)
    watcher._blacklist = list(_watcher._DEFAULT_FOLDER_BLACKLIST)
    # A copy of the process's: pytest needs its modules.
    modules = dict(sys.modules)
    monkeypatch.setattr(sys, "modules", modules)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    inspected = []
    module_paths = _watcher._module_paths

    def looked_at(module):
        if module.__name__ in {"helpers", "json_like", "ns", "lib"}:
            inspected.append(module.__name__)
        return module_paths(module)

    monkeypatch.setattr(_watcher, "_module_paths", looked_at)
    watched = []
    monkeypatch.setattr(
        watcher,
        "_watch",
        lambda path, module_name, is_directory=False: (
            watched.append((path, module_name)),
            watcher._watched.setdefault(path, module_name),
        ),
    )
    return watcher, modules, inspected, watched


def test_a_module_is_looked_at_once(tmp_path, scanned):
    watcher, modules, inspected, watched = scanned
    (tmp_path / "helpers.py").write_text("", encoding="utf-8")
    modules["helpers"] = _module("helpers", tmp_path / "helpers.py")

    watcher.update([])
    modules["json_like"] = _module("json_like", tmp_path / "json_like.py")
    (tmp_path / "json_like.py").write_text("", encoding="utf-8")
    watcher.update([])

    assert inspected == ["helpers", "json_like"]
    assert watched == [
        (str(tmp_path / "helpers.py"), "helpers"),
        (str(tmp_path / "json_like.py"), "json_like"),
    ]


def test_a_module_imported_again_is_looked_at_again(tmp_path, scanned):
    watcher, modules, inspected, _ = scanned
    (tmp_path / "helpers.py").write_text("", encoding="utf-8")
    modules["helpers"] = _module("helpers", tmp_path / "helpers.py")
    watcher.update([])

    modules["helpers"] = _module("helpers", tmp_path / "helpers.py")
    # A new name: a run whose modules have the same names looks at none.
    modules["other"] = _module("other", tmp_path / "missing.py")
    watcher.update([])

    assert inspected == ["helpers", "helpers"]


def test_an_evicted_module_is_forgotten(tmp_path, scanned):
    watcher, modules, _, _ = scanned
    (tmp_path / "helpers.py").write_text("", encoding="utf-8")
    modules["helpers"] = _module("helpers", tmp_path / "helpers.py")
    watcher.update([])
    assert "helpers" in watcher._module_paths

    del modules["helpers"]
    watcher.update([])

    assert "helpers" not in watcher._module_paths


def test_a_path_found_earlier_and_gone_since_is_not_watched(tmp_path, scanned):
    watcher, modules, _, watched = scanned
    (tmp_path / "helpers.py").write_text("", encoding="utf-8")
    (tmp_path / "other.py").write_text("", encoding="utf-8")
    modules["helpers"] = _module("helpers", tmp_path / "helpers.py")
    # Found, then not watched: as when another session found it.
    watcher._watchable_module_paths(dict(modules))
    (tmp_path / "helpers.py").unlink()
    modules["other"] = _module("other", tmp_path / "other.py")

    watcher.update([])

    assert watched == [(str(tmp_path / "other.py"), "other")]


def test_a_module_whose_file_is_missing_is_looked_at_again(tmp_path, scanned):
    """Its file may be mid-save: once back, it is watched."""
    watcher, modules, inspected, watched = scanned
    modules["helpers"] = _module("helpers", tmp_path / "helpers.py")
    watcher.update([])
    assert watched == []

    (tmp_path / "helpers.py").write_text("", encoding="utf-8")
    modules["other"] = _module("other", tmp_path / "missing.py")
    watcher.update([])

    assert inspected.count("helpers") == 2
    assert watched == [(str(tmp_path / "helpers.py"), "helpers")]


def test_namespace_packages_are_looked_at_each_time(tmp_path, scanned):
    import types

    watcher, modules, inspected, _ = scanned
    path_type = type("_NamespacePath", (), {"_path": [str(tmp_path)]})
    package = types.ModuleType("ns")
    package.__path__ = path_type()  # type: ignore[assignment]
    modules["ns"] = package
    watcher.update([])
    modules["other"] = _module("other", tmp_path / "missing.py")
    watcher.update([])

    assert inspected.count("ns") == 2


def test_a_changed_pythonpath_looks_at_every_module_again(
    tmp_path, scanned, monkeypatch
):
    watcher, modules, inspected, watched = scanned
    elsewhere = tmp_path.parent / f"{tmp_path.name}-lib"
    elsewhere.mkdir()
    (elsewhere / "lib.py").write_text("", encoding="utf-8")
    modules["lib"] = _module("lib", elsewhere / "lib.py")
    watcher.update([])
    assert watched == []

    monkeypatch.setenv("PYTHONPATH", str(elsewhere))
    modules["other"] = _module("other", tmp_path / "missing.py")
    watcher.update([])

    assert inspected.count("lib") == 2
    assert watched == [(str(elsewhere / "lib.py"), "lib")]


def test_a_flush_holds_the_lock_until_the_modules_are_gone(monkeypatch):
    """Streamlit 1.68 (#17981): a run that starts while another drops the
    modules, and finds nothing left to drop, waits until they are gone
    rather than import the old module."""
    import threading

    watcher = _SourcesWatcher()
    popping = threading.Event()
    release = threading.Event()

    class _Modules(dict):  # noqa: FURB189 (sys.modules is a dict)
        def pop(self, *args):
            popping.set()
            release.wait(5)
            return super().pop(*args)

    modules = _Modules(sys.modules, helpers=object())
    monkeypatch.setattr(sys, "modules", modules)
    monkeypatch.setattr(_watcher._post_run_gc, "ask_whole", lambda: None)
    watcher._pending_evictions = {"helpers"}
    first = threading.Thread(target=watcher.flush_pending_evictions)
    first.start()
    assert popping.wait(5)
    second_done = threading.Event()
    second = threading.Thread(
        target=lambda: (watcher.flush_pending_evictions(), second_done.set())
    )
    second.start()

    assert not second_done.wait(0.2)
    release.set()
    first.join(5)
    second.join(5)
    assert second_done.is_set()
    assert "helpers" not in modules
