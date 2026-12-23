#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Build the 3D viewer of pythonocc shapes (docs/specs/occ_viewer.md, §7.1).

The sources in python/blitnoi/ext/_occ_viewer/src/ and three.js, at the
versions package-lock.json pins, are bundled by esbuild into one ES module,
python/blitnoi/ext/_occ_viewer/viewer.js, which is committed. The module
imports nothing: components v2 loads inline JS as a blob: module, which cannot
resolve imports.

`--check` builds into a temporary folder and fails if the committed bundle
differs, which is how a reproducible build is checked.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "python" / "blitnoi" / "ext" / "_occ_viewer"
SOURCE = PACKAGE / "src"
ENTRY = SOURCE / "index.js"
OUTPUT = PACKAGE / "viewer.js"
BANNER = """\
// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// Built by scripts/build-occ-viewer.py from src/ and three.js; do not edit."""


def run(command: list[str], cwd: Path) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)


def install() -> None:
    """Install exactly what the lockfile pins. Install scripts are not run:
    esbuild finds its binary in its platform package without them."""
    if shutil.which("npm") is None:
        sys.exit("npm is needed to build the viewer: install Node.js")
    run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], SOURCE)


def bundle(output: Path) -> None:
    """Bundle the viewer into `output`, and check that it imports nothing."""
    esbuild = SOURCE / "node_modules" / ".bin" / "esbuild"
    with tempfile.TemporaryDirectory(prefix="blitnoi-occ-viewer-") as temporary:
        metafile = Path(temporary) / "meta.json"
        run(
            [
                str(esbuild),
                ENTRY.name,
                "--bundle",
                "--format=esm",
                "--platform=browser",
                "--target=es2022",
                "--minify",
                "--legal-comments=eof",
                "--charset=utf8",
                f"--banner:js={BANNER}",
                f"--metafile={metafile}",
                f"--outfile={output}",
            ],
            SOURCE,
        )
        meta = json.loads(metafile.read_text(encoding="utf-8"))
    imports = [
        entry["path"]
        for built in meta["outputs"].values()
        for entry in built.get("imports", [])
    ]
    if imports:
        sys.exit(f"the viewer must import nothing, and imports {imports}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail if the committed viewer.js differs from a fresh build",
    )
    parser.add_argument(
        "--skip-install",
        action="store_true",
        help="use the node_modules already in src/",
    )
    arguments = parser.parse_args()
    if not arguments.skip_install:
        install()
    if not arguments.check:
        bundle(OUTPUT)
        print(f"{OUTPUT.relative_to(ROOT)}: {OUTPUT.stat().st_size} bytes")
        return
    with tempfile.TemporaryDirectory(prefix="blitnoi-occ-viewer-") as temporary:
        built = Path(temporary) / "viewer.js"
        bundle(built)
        if not OUTPUT.exists() or built.read_bytes() != OUTPUT.read_bytes():
            sys.exit(
                f"{OUTPUT.relative_to(ROOT)} is not the build of its sources: "
                "run scripts/build-occ-viewer.py"
            )
    print(f"{OUTPUT.relative_to(ROOT)} is up to date")


if __name__ == "__main__":
    main()
