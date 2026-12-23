#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Copy the emoji and Material icon names that Streamlit accepts as icons.

Usage:
    uv run scripts/sync-streamlit-icons.py

Reads them from the installed Streamlit, a development dependency, which
must be the release whose protos are vendored (crates/blitnoi-proto/proto/
SOURCE). Writes them to crates/blitnoi-py/data/, sorted, one per line: the
native module embeds them to validate `icon` arguments as Streamlit does.
"""

import re
import sys
from pathlib import Path

import streamlit
from streamlit.emojis import ALL_EMOJIS
from streamlit.material_icon_names import ALL_MATERIAL_ICONS

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "crates" / "blitnoi-py" / "data"
PROTO_SOURCE = ROOT / "crates" / "blitnoi-proto" / "proto" / "SOURCE"

SOURCE = """\
Emoji and Material icon names from Streamlit, one per line, sorted.
Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026),
licensed under the Apache License, Version 2.0.

repository: https://github.com/streamlit/streamlit
version:    {version}
files:      lib/streamlit/emojis.py, lib/streamlit/material_icon_names.py

Regenerate with: uv run scripts/sync-streamlit-icons.py
"""


def main() -> None:
    tag = re.search(
        r"^tag:\s*(\S+)", PROTO_SOURCE.read_text(encoding="utf-8"), re.MULTILINE
    )
    if tag is None:
        sys.exit(f"{PROTO_SOURCE} names no tag.")
    pinned = tag[1]
    if streamlit.__version__ != pinned:
        sys.exit(
            f"Streamlit {streamlit.__version__} is installed, but {pinned} is pinned."
        )
    DATA.mkdir(exist_ok=True)
    # Sorted by code point, which is also the byte order of UTF-8.
    (DATA / "emojis.txt").write_text(
        "".join(f"{e}\n" for e in sorted(ALL_EMOJIS)), encoding="utf-8"
    )
    (DATA / "material_icons.txt").write_text(
        "".join(f"{name}\n" for name in sorted(ALL_MATERIAL_ICONS)), encoding="utf-8"
    )
    (DATA / "SOURCE").write_text(SOURCE.format(version=pinned), encoding="utf-8")
    print(f"{len(ALL_EMOJIS)} emojis, {len(ALL_MATERIAL_ICONS)} Material icons")


if __name__ == "__main__":
    main()
