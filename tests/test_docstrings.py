# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The documentation of Streamlit's API as Blitnoï has it (blitnoi/_docs.py):
Streamlit's docstrings, followed by a "Blitnoï extensions" section for every
parameter Blitnoï adds (docs/specs/extensions_policy.md, A-6)."""

import importlib
import inspect
import subprocess
import sys
from pathlib import Path

import pytest

import blitnoi
from blitnoi import _docs
from blitnoi._streamlit_docstrings import DOCSTRINGS

streamlit = pytest.importorskip("streamlit")

ROOT = Path(__file__).resolve().parents[1]
HEADING = "\n\nBlitnoï extensions\n-----------------\n"
DOCUMENTED = [(module, path) for module, paths in DOCSTRINGS.items() for path in paths]
IDS = [f"{module}:{path}" for module, path in DOCUMENTED]


def _ours(module: str, path: str):
    root = importlib.import_module(module)
    if not path:
        return root
    head = path.partition(".")[0]
    getattr(root, head)  # Loads what loads when first used.
    return _docs._resolve(root, path)


def _theirs(module: str, path: str):
    obj = importlib.import_module("streamlit" + module.removeprefix("blitnoi"))
    for part in (piece for piece in path.split(".") if piece):
        obj = getattr(obj, part)
    return obj


def _extensions(doc: str) -> dict[str, str]:
    """The entries of the "Blitnoï extensions" section, by parameter name."""
    _, found, section = doc.partition(HEADING)
    if not found:
        return {}
    entries = {}
    for line in section.splitlines():
        if line and not line.startswith(" "):
            names, _, _ = line.partition(" : ")
            for name in names.split(", "):
                entries[name] = line
    return entries


def test_the_docstrings_are_streamlit_s_release():
    script = ROOT / "scripts" / "generate-streamlit-docstrings.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert sum(len(paths) for paths in DOCSTRINGS.values()) > 300


@pytest.mark.parametrize(("module", "path"), DOCUMENTED, ids=IDS)
def test_each_object_has_streamlit_s_docstring(module, path):
    target = _ours(module, path)
    doc = DOCSTRINGS[module][path]

    assert target is not None
    shown = inspect.getdoc(target)
    # Streamlit's text, then the section, if any.
    assert shown.startswith(doc)
    assert shown[len(doc) :] == "" or shown[len(doc) :].startswith(HEADING)


def _parameters(obj) -> set[str]:
    try:
        return set(inspect.signature(obj).parameters)
    except (TypeError, ValueError):
        return set()


@pytest.mark.parametrize(("module", "path"), DOCUMENTED, ids=IDS)
def test_each_parameter_blitnoi_adds_is_documented(module, path):
    ours = _ours(module, path)
    theirs = _theirs(module, path)
    if not callable(theirs) or isinstance(ours, property):
        return
    added = _parameters(ours) - _parameters(theirs) - {"self", "cls"}
    documented = _extensions(inspect.getdoc(ours))

    assert added <= set(documented), added - set(documented)


def test_the_extensions_follow_streamlit_s_text():
    doc = inspect.getdoc(blitnoi.text_input)

    assert doc.startswith(inspect.getdoc(streamlit.text_input))
    assert set(_extensions(doc)) == {"on_change", "required", "validator", "focus"}
    # Without an extension, the docstring is Streamlit's.
    assert inspect.getdoc(blitnoi.text) == inspect.getdoc(streamlit.text)
    assert inspect.getdoc(blitnoi.session_state) == inspect.getdoc(
        streamlit.session_state
    )


def test_an_extension_added_later_joins_the_section():
    def command():
        """Blitnoï's own text, which gives way to Streamlit's."""

    command.__module__ = "blitnoi.fake"
    _docs.extend(command, "first : int\n    The first one.")
    command.__blitnoi_streamlit_doc__ = "Streamlit's text."
    _docs.extend(command, "second : str\n    The second one.")

    assert command.__doc__ == (
        "Streamlit's text." + HEADING + "first : int\n    The first one.\n"
        "second : str\n    The second one."
    )
