# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Compiling the scripts, with magic, in-process."""

import pytest

from blitnoi import _config, _magic


@pytest.fixture(autouse=True)
def empty_cache(monkeypatch):
    monkeypatch.setattr(_magic, "_compiled", {})


def test_a_script_is_compiled_once(tmp_path):
    path = str(tmp_path / "app.py")
    source = b"x = 1\nx\n"

    assert _magic.compile_script(source, path) is _magic.compile_script(source, path)


def test_a_changed_script_is_compiled_again(tmp_path):
    path = str(tmp_path / "app.py")
    first = _magic.compile_script(b"value = 1\n", path)
    second = _magic.compile_script(b"value = 2\n", path)
    namespace: dict = {}
    exec(second, namespace)

    assert second is not first
    assert namespace["value"] == 2


def test_turning_magic_off_compiles_again(tmp_path, monkeypatch):
    path = str(tmp_path / "app.py")
    source = b"'shown by magic'\n"
    monkeypatch.setitem(_config._values, "runner.magicEnabled", True)
    with_magic = _magic.compile_script(source, path)
    monkeypatch.setitem(_config._values, "runner.magicEnabled", False)
    without_magic = _magic.compile_script(source, path)

    assert _magic.MAGIC_MODULE_NAME in with_magic.co_names
    assert _magic.MAGIC_MODULE_NAME not in without_magic.co_names


@pytest.mark.parametrize("end", ["\n", "\r\n"])
def test_a_last_semicolon_is_seen_whatever_the_ends_of_line(monkeypatch, end):
    """A script saved on Windows ends its lines with "\\r\\n"."""
    monkeypatch.setitem(_config._values, "magic.displayLastExprIfNoSemicolon", True)
    silent = f"x = 1{end}x;{end}".encode()
    shown = f"x = 1{end}x{end}".encode()

    def ends_in_semicolon(source):
        return _magic._does_file_end_in_semicolon(
            _magic.ast.parse(source), source.decode()
        )

    assert ends_in_semicolon(silent)
    assert not ends_in_semicolon(shown)


def test_scripts_that_do_not_compile_are_not_kept(tmp_path):
    path = str(tmp_path / "app.py")
    with pytest.raises(SyntaxError):
        _magic.compile_script(b"x = (\n", path)

    assert path not in _magic._compiled
