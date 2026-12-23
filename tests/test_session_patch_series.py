# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The session frontend's patch series (docs/specs/session_protocol.md, B-3):
no protocol patch touches Streamlit's element or widget components, and every
patch in the series exists, is typed, and names files under frontend/."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "frontend" / "patches"
RESERVED = (
    "frontend/lib/src/components/elements/",
    "frontend/lib/src/components/widgets/",
)


def series() -> list[tuple[str, Path]]:
    entries = []
    for line in (PATCHES / "series").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        category, name = line.split()
        entries.append((category, PATCHES / name))
    return entries


def files_of(patch: Path) -> list[str]:
    return re.findall(
        r"^\+\+\+ b/(\S+)", patch.read_text(encoding="utf-8"), re.MULTILINE
    )


def test_the_series_is_typed_and_complete():
    entries = series()
    assert entries, "an empty series"
    for category, path in entries:
        assert category in {"extension", "protocol"}, path.name
        assert path.is_file(), path.name
        assert files_of(path), f"{path.name} names no file"
        assert all(
            name.startswith(("frontend/", "proto/")) for name in files_of(path)
        ), path.name


def test_no_protocol_patch_touches_elements_or_widgets():
    offenders = [
        (path.name, name)
        for category, path in series()
        if category == "protocol"
        for name in files_of(path)
        if name.startswith(RESERVED)
    ]
    assert offenders == [], offenders
