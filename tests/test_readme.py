# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""README.md is PyPI's page too, which resolves no relative link: its links
are whole addresses, and those to the repository name files it has."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
TARGETS = [
    *re.findall(r"\]\(([^)\s]+)\)", README),
    *re.findall(r'(?:href|src|srcset)="([^"]+)"', README),
]
REPOSITORY = re.compile(
    r"https://(?:github\.com/meedia-ai/blitnoi/blob"
    r"|raw\.githubusercontent\.com/meedia-ai/blitnoi)/main/([^#]+)(?:#(.+))?$"
)


def _anchors(page):
    headings = re.findall(r"^#+ (.+)$", page.read_text(encoding="utf-8"), re.MULTILINE)
    return {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in headings
    }


def test_every_link_is_a_whole_address():
    assert TARGETS
    assert [target for target in TARGETS if not target.startswith("https://")] == []


def test_links_to_the_repository_name_what_it_has():
    found = [match for target in TARGETS if (match := REPOSITORY.match(target))]
    assert found
    for match in found:
        path, anchor = match.groups()
        # The reports of the runs are not published with the repository.
        assert not path.startswith("bench/reports/"), path
        assert (ROOT / path).exists(), path
        if anchor:
            assert anchor in _anchors(ROOT / path), match.group(0)
