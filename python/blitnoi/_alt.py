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
# Parts adapted from Streamlit 1.66's `streamlit.elements.lib.utils` and
# `streamlit.elements.mermaid_chart` for Blitnoï.
"""Text alternatives: Streamlit's `normalize_alt`, for the `alt` parameter
of the commands that show media, charts and data, and the marker that
names a Mermaid diagram."""

from __future__ import annotations

import logging
import re
from typing import Final

_LOGGER = logging.getLogger(__name__)

_EMPTY_ALT_WARNING: Final = (
    "`alt` was empty or whitespace-only and will be ignored. "
    "Pass a non-empty description, or omit `alt`."
)


def normalize_alt(alt: object | None, *, allow_empty: bool = False) -> str | None:
    """The `alt` a command sends: None when omitted, empty (unless
    `allow_empty`, for st.image and st.pyplot, where "" is decorative) or
    whitespace-only, with a warning for the last two; otherwise the text,
    stripped. A value that is not a string is converted with `str`."""
    if alt is None:
        return None
    coerced = alt if isinstance(alt, str) else str(alt)
    # Whitespace is never decorative, even where "" is.
    if coerced == "":
        if allow_empty:
            return ""
        _LOGGER.warning("%s", _EMPTY_ALT_WARNING, stack_info=True)
        return None
    stripped = coerced.strip()
    if not stripped:
        _LOGGER.warning("%s", _EMPTY_ALT_WARNING, stack_info=True)
        return None
    return stripped


# Mermaid: Streamlit names a diagram after a `%% stAlt:` comment its
# frontend reads, which every diagram type renders, rather than `accTitle`.

_ST_ALT_LINE: Final = re.compile(r"^\s*%%\s*stAlt\s*:[^\n]*\n?", re.MULTILINE)
_ACC_TITLE_DIRECTIVE: Final = re.compile(r"^accTitle\s*:.*")
_ACC_DESCR_LINE_DIRECTIVE: Final = re.compile(r"^accDescr\s*:.*")
_ACC_DESCR_BLOCK_START: Final = re.compile(r"^accDescr\s*\{")
_ST_ALT_PREFIX: Final = "%% stAlt: "


def _line_indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _skip_mermaid_preamble(lines: list[str]) -> int:
    """The index of the line that declares the diagram's type, past the
    comments, `%%{init}%%` directives and YAML front matter before it."""
    i, n = 0, len(lines)
    while i < n:
        stripped = lines[i].strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("%%{"):
            if "}%%" not in stripped:
                i += 1
                while i < n and "}%%" not in lines[i]:
                    i += 1
            if i < n:
                i += 1
            continue
        if stripped.startswith("%%"):
            i += 1
            continue
        if stripped == "---":
            i += 1
            while i < n and lines[i].strip() != "---":
                i += 1
            if i < n:
                i += 1
            continue
        break
    return i


def _author_accessibility_directives(body: str) -> list[str]:
    """The diagram's own top-level `accTitle` and `accDescr`: indented lines,
    such as a mindmap's nodes, are content, not directives."""
    lines = body.splitlines(keepends=True)
    type_index = _skip_mermaid_preamble(lines)
    if type_index >= len(lines):
        return []
    type_indent = _line_indent(lines[type_index])
    found: list[str] = []
    i, n = type_index + 1, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip() or _line_indent(line) > type_indent:
            i += 1
            continue
        stripped = line.strip()
        if _ACC_TITLE_DIRECTIVE.match(stripped) or _ACC_DESCR_LINE_DIRECTIVE.match(
            stripped
        ):
            found.append(stripped)
        elif _ACC_DESCR_BLOCK_START.match(stripped):
            block = [stripped]
            if "}" not in stripped:
                i += 1
                while i < n:
                    block.append(lines[i].rstrip("\r\n"))
                    if "}" in lines[i]:
                        break
                    i += 1
            found.append("\n".join(block))
        i += 1
    return found


def with_mermaid_alt(body: str, alt: str) -> str:
    """The diagram with `%% stAlt:` and the text, on one line, right before
    the line that declares its type, instead of any it had. The diagram's
    own `accTitle` and `accDescr` stay, with a warning: the text wins."""
    directives = _author_accessibility_directives(body)
    single_line = " ".join(alt.split())
    if directives:
        _LOGGER.warning(
            "The Mermaid diagram already sets accessibility directives %r. "
            "The alt=%r parameter overrides them for the accessible name.",
            directives,
            single_line,
            stack_info=True,
        )
    lines = _ST_ALT_LINE.sub("", body).splitlines(keepends=True)
    at = _skip_mermaid_preamble(lines)
    if at > 0 and not lines[at - 1].endswith("\n"):
        lines[at - 1] += "\n"
    lines.insert(at, f"{_ST_ALT_PREFIX}{single_line}\n")
    return "".join(lines)
