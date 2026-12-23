# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""MkDocs hooks for the documentation site (mkdocs.yml).

The pages link to the rest of the repository, such as `../examples/` or
`../crates/`, with relative paths that work on the forge. The site holds
only `docs/`, so those links, and those to the files of `docs/` the site
leaves out, are rewritten to the repository's files on GitHub.

A page may also include a file of the repository's root, such as the
changelog, with a line `<!-- include: CHANGELOG.md -->`: its first heading
is dropped, and its links are made relative to `docs/`.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mkdocs.config.defaults import MkDocsConfig
    from mkdocs.structure.files import Files
    from mkdocs.structure.pages import Page

# A Markdown link or image target, outside code: `](target)` or `](target "title")`.
_LINK = re.compile(r"(\]\()([^)\s]+)((?:\s+\"[^\"]*\")?\))")
_FENCE = re.compile(r"^(```|~~~)")
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_INCLUDE = re.compile(r"^<!-- include: (\S+) -->$", re.MULTILINE)


def _blob_base(config: MkDocsConfig) -> str:
    repo = str(config.repo_url or "").rstrip("/")
    branch = config.extra.get("source_branch", "main")
    return f"{repo}/blob/{branch}/"


def _include(name: str, config: MkDocsConfig) -> str:
    """A root file's text, below its title, with links relative to docs/."""
    root = Path(str(config.config_file_path)).parent
    lines = (root / name).read_text(encoding="utf-8").split("\n")
    if lines and lines[0].startswith("# "):
        lines = lines[1:]

    def relink(match: re.Match[str]) -> str:
        target = match.group(2)
        if target.startswith(("#", "/")) or _SCHEME.match(target):
            return match.group(0)
        target = (
            target.removeprefix("docs/")
            if target.startswith("docs/")
            else "../" + target
        )
        return f"{match.group(1)}{target}{match.group(3)}"

    return "\n".join(_LINK.sub(relink, line) for line in lines)


def on_page_markdown(
    markdown: str, page: Page, config: MkDocsConfig, files: Files
) -> str:
    """Point the links that leave the site at the repository on GitHub."""
    markdown = _INCLUDE.sub(lambda m: _include(m.group(1), config), markdown)
    base = _blob_base(config)
    docs_dir = "docs"
    page_dir = posixpath.dirname(page.file.src_uri)

    def rewrite(match: re.Match[str]) -> str:
        target = match.group(2)
        if target.startswith(("#", "/")) or _SCHEME.match(target):
            return match.group(0)
        path, sep, fragment = target.partition("#")
        if not path:
            return match.group(0)
        # The target, relative to the repository's root.
        in_repo = posixpath.normpath(posixpath.join(docs_dir, page_dir, path))
        if in_repo.startswith(docs_dir + "/"):
            src_uri = in_repo[len(docs_dir) + 1 :]
            if files.get_file_from_path(src_uri) is not None:
                return match.group(0)
            if path.endswith("/") and files.get_file_from_path(src_uri + "/README.md"):
                return f"{match.group(1)}{path}README.md{sep}{fragment}{match.group(3)}"
        url = base + in_repo + (sep + fragment if sep else "")
        if path.endswith("/"):
            url = url.replace("/blob/", "/tree/", 1)
        return f"{match.group(1)}{url}{match.group(3)}"

    out: list[str] = []
    fenced = False
    for line in markdown.split("\n"):
        if _FENCE.match(line.lstrip()):
            fenced = not fenced
        out.append(line if fenced else _LINK.sub(rewrite, line))
    return "\n".join(out)
