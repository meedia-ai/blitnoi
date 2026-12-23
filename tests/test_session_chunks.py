# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The session frontend's chunks never import each other in a cycle.

A chunk of such a cycle that runs first reads `undefined` for what it imports
from the others, and keeps it if it reads it at its top level. Patch 0021
merged small chunks into their neighbors, which put the entry chunk in a
cycle: react-aria's ButtonContext was `undefined` in the clearContexts of the
selectbox and multiselect popovers, which failed to open.
scripts/build-session-frontend.py refuses such a bundle."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend/build-session"

spec = importlib.util.spec_from_file_location(
    "build_session_frontend", ROOT / "scripts/build-session-frontend.py"
)
build_session_frontend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_session_frontend)
chunk_cycles = build_session_frontend.chunk_cycles


def chunks(tmp_path, **sources):
    for name, source in sources.items():
        (tmp_path / f"{name}.js").write_text(source, encoding="utf-8")
    return tmp_path


def test_a_static_import_cycle_is_found(tmp_path):
    js = chunks(
        tmp_path,
        index='import{a as b}from"./shared.A.js";import"./runtime.js";export{c as d};',
        **{
            "shared.A": 'import{d as e}from"./shared.B.js";const f=[e];export{f as a};',
            "shared.B": 'export{x as d}from"./index.js";',
            "runtime": "",
        },
    )
    assert chunk_cycles(js) == [["index.js", "shared.A.js", "shared.B.js"]]


def test_a_dynamic_import_is_not_a_cycle(tmp_path):
    js = chunks(
        tmp_path,
        index='const a=()=>import("./shared.A.js");export{a as b};',
        **{"shared.A": 'import{b as c}from"./index.js";export{c as d};'},
    )
    assert chunk_cycles(js) == []


@pytest.mark.skipif(
    not (FRONTEND / "index.html").is_file(), reason="build the session frontend first"
)
def test_the_session_frontend_has_no_chunk_cycle():
    assert chunk_cycles(FRONTEND / "static/js") == []
