#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Lint the TypeScript and JavaScript Blitnoï adds to Streamlit's frontend.

Runs on a tree that `build-session-frontend.py --prepare-only` made and
`yarn install` filled, after `yarn generate-protobuf` in `protobuf/` and
`yarn build` in `utils/` and `component-v2-lib/`, and after
`build-occ-viewer.py` installed the 3D viewer's packages:

- the files the session-frontend patches change or create hold to
  Streamlit's own checks: ESLint, oxlint and oxfmt;
- the files the patches create hold, on top of them, to typescript-eslint's
  strict and stylistic type-checked rules (`frontend/lint/eslint.blitnoi.mjs`)
  and to the TypeScript checks Streamlit's tsconfig leaves off, which a
  `tsconfig.blitnoi.json` the script writes in each workspace turns on, for
  tsc and for the rules' type information alike;
- the JavaScript the package ships (the shim, Service Worker and Pyodide
  worker of `blitnoi pack`, the components of bn.ext) and the Node runtimes
  of the tests hold to `frontend/lint/eslint.assets.mjs` and are type-checked
  from their JSDoc (`frontend/lint/tsconfig.*.json`), with the prepared
  tree's tools.

Streamlit's own files are not held to the stricter checks: the patches would
have to rewrite them. Prints each finding and exits 1 when there is one.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATCHES = ROOT / "frontend" / "patches"
LINTED = (".ts", ".tsx", ".js", ".mjs")
# What Streamlit lints, as its oxlint script lists it (frontend/package.json):
# not the scripts of protobuf/, which no tsconfig covers.
SOURCES = (
    "app/src/",
    "app/vite-plugins/",
    "component-lib/src/",
    "component-v2-lib/src/",
    "connection/src/",
    "eslint-plugin-streamlit-custom/src/",
    "lib/src/",
    "utils/src/",
)
WORKSPACES = ("lib", "connection", "app")
# The JavaScript outside the Streamlit frontend; the 3D viewer's bundle,
# ext/_occ_viewer/viewer.js, is built from its src/.
ASSETS = (
    "python/blitnoi/_browser_assets/*.js",
    "python/blitnoi/ext/_annotator/*.js",
    "python/blitnoi/ext/_grid/*.js",
    "python/blitnoi/ext/_occ_viewer/src/*.js",
    "tests/*.mjs",
)
# The programs that type-check them: frontend/lint/tsconfig.<name>.json.
ENVIRONMENTS = ("page", "serviceworker", "worker", "node")
TSC_ERROR = re.compile(r"^(?P<path>[^(]+)\((?P<where>\d+,\d+)\): (?P<error>.*)$")
# What `strict` leaves off, for the files the patches create.
STRICTER = {
    "noUncheckedIndexedAccess": True,
    "exactOptionalPropertyTypes": True,
    "noPropertyAccessFromIndexSignature": True,
    "noUnusedLocals": True,
    "noUnusedParameters": True,
    "checkJs": True,
    "incremental": False,
}


def patched_files() -> tuple[list[str], list[str]]:
    """The files the series changes, and those it creates, under frontend/,
    less those it deletes. A file is created where its first diff comes from
    /dev/null, or from an empty range of a file no patch before had."""
    changed: set[str] = set()
    created: set[str] = set()
    for line in (PATCHES / "series").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        source = target = ""
        for header in (
            (PATCHES / line.split()[1]).read_text(encoding="utf-8").splitlines()
        ):
            if header.startswith("--- "):
                source = header[4:].split("\t", 1)[0]
            elif header.startswith("+++ "):
                target = header[4:].split("\t", 1)[0]
                if target == "/dev/null":
                    path = source[2:].removeprefix("frontend/")
                    changed.discard(path)
                    created.discard(path)
                    target = ""
            elif header.startswith("@@ ") and target:
                path = target[2:]
                target = ""
                if not path.startswith("frontend/") or not path.endswith(LINTED):
                    continue
                path = path.removeprefix("frontend/")
                if not path.startswith(SOURCES) or path in changed or path in created:
                    continue
                new = source == "/dev/null" or header.startswith("@@ -0,0 ")
                (created if new else changed).add(path)
    return sorted(changed), sorted(created)


def stricter_programs(frontend: Path) -> None:
    """Writes each workspace's program with the checks `strict` leaves off."""
    for workspace in WORKSPACES:
        (frontend / workspace / "tsconfig.blitnoi.json").write_text(
            json.dumps({"extends": "./tsconfig.json", "compilerOptions": STRICTER}),
            encoding="utf-8",
        )


def oxc(frontend: Path, files: list[str]) -> list[str]:
    """oxlint's and oxfmt's findings in `files`, with Streamlit's settings."""
    present = [file for file in files if (frontend / file).is_file()]
    if not present:
        return []
    tools = frontend / "node_modules/.bin"
    linted = subprocess.run(
        [
            str(tools / "oxlint"),
            "--config",
            "./.oxlintrc.json",
            "--deny-warnings",
            "--format",
            "json",
            *present,
        ],
        cwd=frontend,
        capture_output=True,
        text=True,
        check=False,
    )
    if not linted.stdout.strip():
        return [f"oxlint failed: {linted.stderr.strip()}"]
    findings = []
    for diagnostic in json.loads(linted.stdout)["diagnostics"]:
        span = (diagnostic.get("labels") or [{}])[0].get("span", {})
        findings.append(
            f"{diagnostic['filename']}:{span.get('line', 0)}:{span.get('column', 0)}:"
            f" {diagnostic['message']} ({diagnostic['code']})"
        )
    formatted = subprocess.run(
        [str(tools / "oxfmt"), "--check", "--config", ".oxfmtrc.json", *present],
        cwd=frontend,
        capture_output=True,
        text=True,
        check=False,
    )
    findings.extend(
        f"{name}: not formatted as oxfmt formats it (oxfmt)"
        for line in formatted.stdout.splitlines()
        if (name := line.rsplit(" (", 1)[0]) in present
    )
    return findings


def eslint(frontend: Path, config: Path, files: list[str], cwd: Path) -> list[str]:
    """ESLint's findings in `files`, relative to `cwd`, which is the base path
    of `config`'s globs."""
    present = [file for file in files if (cwd / file).is_file()]
    if not present:
        return []
    result = subprocess.run(
        [
            "node",
            str(frontend / "node_modules/eslint/bin/eslint.js"),
            "-c",
            str(config),
            "--format",
            "json",
            "--no-warn-ignored",
            "--report-unused-disable-directives-severity",
            "error",
            *present,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if not result.stdout.strip():
        return [f"eslint ({config.name}) failed: {result.stderr.strip()}"]
    findings = []
    for report in json.loads(result.stdout):
        name = os.path.relpath(report["filePath"], cwd)
        findings.extend(
            f"{name}:{message.get('line', 0)}:{message.get('column', 0)}:"
            f" {message['message'].splitlines()[0]} ({message.get('ruleId')})"
            for message in report["messages"]
        )
    return findings


def typescript(frontend: Path, created: list[str]) -> list[str]:
    ours = set(created)
    findings: set[str] = set()
    for workspace in WORKSPACES:
        result = subprocess.run(
            [
                "node",
                str(frontend / "node_modules/typescript/bin/tsc"),
                "-p",
                "tsconfig.blitnoi.json",
            ],
            cwd=frontend / workspace,
            capture_output=True,
            text=True,
            check=False,
        )
        for line in result.stdout.splitlines():
            match = TSC_ERROR.match(line)
            if not match:
                continue
            path = os.path.normpath(Path(workspace) / match["path"])
            if path in ours:
                findings.add(
                    f"{path}:{match['where'].replace(',', ':')}: {match['error']}"
                )
    return sorted(findings)


def assets(frontend: Path) -> list[str]:
    """ESLint and the JSDoc types of the JavaScript outside the frontend."""
    files = sorted(
        str(path.relative_to(ROOT)) for pattern in ASSETS for path in ROOT.glob(pattern)
    )
    config = frontend / "eslint.assets.mjs"
    shutil.copyfile(ROOT / "frontend/lint/eslint.assets.mjs", config)
    findings = eslint(frontend, config, files, ROOT)
    viewer = ROOT / "python/blitnoi/ext/_occ_viewer/src/node_modules/@types/three"
    if not viewer.is_dir():
        return [
            *findings,
            f"{viewer.relative_to(ROOT)} is missing: run scripts/build-occ-viewer.py",
        ]
    errors: set[str] = set()
    for environment in ENVIRONMENTS:
        # The program extends the committed one, with the tree's types.
        program = frontend / f"tsconfig.blitnoi-{environment}.json"
        program.write_text(
            json.dumps(
                {
                    "extends": str(ROOT / f"frontend/lint/tsconfig.{environment}.json"),
                    "compilerOptions": {
                        "typeRoots": [str(frontend / "node_modules/@types")]
                    },
                }
            ),
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "node",
                str(frontend / "node_modules/typescript/bin/tsc"),
                "-p",
                str(program),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        for line in result.stdout.splitlines():
            match = TSC_ERROR.match(line)
            if match:
                path = os.path.relpath(Path(match["path"]).resolve(), ROOT)
                errors.add(
                    f"{path}:{match['where'].replace(',', ':')}: {match['error']}"
                )
    return [*findings, *sorted(errors)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source-dir", type=Path, required=True)
    args = parser.parse_args()
    frontend = args.source_dir.resolve() / "frontend"
    if not (frontend / "node_modules").is_dir():
        parser.error(f"{frontend} has no node_modules: run yarn install first")
    shutil.copyfile(
        ROOT / "frontend/lint/eslint.blitnoi.mjs", frontend / "eslint.blitnoi.mjs"
    )
    stricter_programs(frontend)
    changed, created = patched_files()
    findings = [
        *eslint(frontend, frontend / "eslint.config.mjs", changed, frontend),
        *oxc(frontend, [*changed, *created]),
        *eslint(frontend, frontend / "eslint.blitnoi.mjs", created, frontend),
        *typescript(frontend, created),
        *assets(frontend),
    ]
    for finding in findings:
        print(finding)
    print(
        f"{len(findings)} findings in {len(changed)} changed and"
        f" {len(created)} created files of the frontend, and in its assets",
        file=sys.stderr,
    )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
