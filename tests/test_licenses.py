# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The notices the Apache License 2.0 and the licenses of the crates ask
for: THIRD-PARTY-LICENSES follows Cargo.lock, the files adapted from
Streamlit keep its copyright, and every source file names its holder."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SUFFIXES = {".py", ".pyi", ".rs", ".js", ".css", ".ts", ".sh", ".proto"}
# Streamlit's own files, as they are (NOTICE, and the NOTICE.md of the skills),
# and what protoc writes.
VENDORED = (
    "crates/blitnoi-proto/proto/streamlit/",
    "python/blitnoi/_agents/",
)
STREAMLIT = "# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)\n"


def test_third_party_licenses_follow_cargo_lock():
    script = ROOT / "scripts" / "generate-third-party-licenses.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_adapted_files_keep_streamlit_s_copyright():
    adapted = [
        path
        for folder in (ROOT / "python" / "blitnoi", ROOT / "tests")
        for path in folder.rglob("*.py")
        if re.search(
            r"(adapted|ported)\s+from\s+streamlit",
            path.read_text(encoding="utf-8")[:1500].lower(),
        )
        and path != Path(__file__).resolve()
    ]
    assert len(adapted) >= 100
    for path in adapted:
        header = path.read_text(encoding="utf-8")[:1500]
        assert header.startswith(STREAMLIT + "# Copyright (c) 2026 meeDIA\n"), path
        assert "Licensed under the Apache License, Version 2.0" in header, path


def test_every_source_file_names_its_copyright_holder():
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("needs a git checkout")
    names = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    missing = [
        name
        for name in names
        if Path(name).suffix in SUFFIXES
        and not name.startswith(VENDORED)
        and not name.endswith("_pb2.py")
        and (ROOT / name).is_file()
        and (text := (ROOT / name).read_text(encoding="utf-8")).strip()
        and "Copyright (c) 2026 meeDIA" not in text[:400]
        and STREAMLIT.removeprefix("# ").strip() not in text[:400]
    ]
    assert missing == [], "a header to add: docs/contributing.md, Copyright headers"


def test_the_files_the_patches_add_name_their_copyright_holder():
    """In the patch that adds a file, or in a later one of the series."""
    added, named = set(), set()
    for patch in (ROOT / "frontend" / "patches").glob("*.patch"):
        for old, name, body in re.findall(
            r"^--- (\S+)\n\+\+\+ b/(\S+\.tsx?)\n((?:[@ +\\-].*\n?)+?)(?=^--- |\Z)",
            patch.read_text(encoding="utf-8"),
            re.MULTILINE,
        ):
            if old == "/dev/null":
                added.add(name)
            if re.search(r"^\+.*Copyright \(c\)", body, re.MULTILINE):
                named.add(name)
    assert len(added) >= 20
    assert added - named == set()
