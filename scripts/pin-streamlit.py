#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Pin the Streamlit release Blitnoï follows, in frontend/SOURCE.

Usage:
    scripts/pin-streamlit.py <version>

frontend/SOURCE records, for that release, the source archive the session
frontend is built from (scripts/build-session-frontend.py) and Streamlit's
wheel, from which scripts/sync-streamlit-hello.py and
scripts/sync-streamlit-skills.py take the hello app and the skills, each with
its SHA-256 digest. The toolchain's versions, NODE_VERSION and YARN_VERSION,
are kept as they are. VERSION must match the tag of the vendored protos in
crates/blitnoi-proto/proto/SOURCE.

The other scripts import this one for `read_entries` and `download_verified`.
"""

import hashlib
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "frontend" / "SOURCE"

SOURCE_HEADER = """\
# The Streamlit release Blitnoï follows, pinned by scripts/pin-streamlit.py:
# the source archive scripts/build-session-frontend.py builds the frontend
# from, and the wheel the hello app and the skills are synced from. VERSION
# must match the tag of the vendored protos in crates/blitnoi-proto/proto/SOURCE.
"""
# Entries of the bundle Blitnoï no longer fetches, dropped at the next pin.
RETIRED = ("NOTICES_SHA256", "LICENSE_SHA256")


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_entries(path: Path) -> dict[str, str]:
    entries = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            entries[key] = value
    return entries


def download_verified(url: str, expected_sha256: str) -> bytes:
    data = fetch(url)
    actual = sha256(data)
    if actual != expected_sha256:
        sys.exit(
            f"checksum mismatch for {url}\n  expected {expected_sha256}\n  got      {actual}"
        )
    return data


def pin(version: str) -> None:
    info = json.loads(fetch(f"https://pypi.org/pypi/streamlit/{version}/json"))
    wheels = [f for f in info["urls"] if f["packagetype"] == "bdist_wheel"]
    if len(wheels) != 1:
        sys.exit(f"expected one wheel for streamlit {version}, found {len(wheels)}")
    source_url = (
        f"https://codeload.github.com/streamlit/streamlit/tar.gz/refs/tags/{version}"
    )
    entries = read_entries(SOURCE) if SOURCE.exists() else {}
    for key in RETIRED:
        entries.pop(key, None)
    entries.update(
        VERSION=version,
        SOURCE_URL=source_url,
        SOURCE_SHA256=sha256(fetch(source_url)),
        WHEEL_URL=wheels[0]["url"],
        WHEEL_SHA256=wheels[0]["digests"]["sha256"],
    )
    SOURCE.write_text(
        SOURCE_HEADER + "".join(f"{key}={value}\n" for key, value in entries.items()),
        encoding="utf-8",
    )
    print(f"Pinned Streamlit {version} in {SOURCE.relative_to(ROOT)}")


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    pin(sys.argv[1])


if __name__ == "__main__":
    main()
