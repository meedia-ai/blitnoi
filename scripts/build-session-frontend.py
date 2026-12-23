#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Build the session frontend from verified Streamlit sources and typed patches.

The legacy wheel build remains available during the protocol's opt-in rollout.
The source tree is disposable, but an unmarked or differently patched tree is
never overwritten: select another --source-dir to retain local changes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATCHES = ROOT / "frontend" / "patches"
# Blitnoï's icon (scripts/render-icons.py), the page's favicon.
FAVICON = ROOT / "frontend" / "favicon.png"
# A chunk's static imports of another chunk, as rolldown writes them:
# `import{a as b}from"./x.js"`, `import"./x.js"`, `export{a}from"./x.js"`;
# not `import("./x.js")`, which loads a chunk later.
STATIC_IMPORT = re.compile(
    r'(?:import|export)\s*(?:[^"\';()]*?from\s*)?"\./([^"]+\.js)"'
)
PROTECTED = (
    "frontend/lib/src/components/elements/",
    "frontend/lib/src/components/widgets/",
)


def configuration() -> dict[str, str]:
    return dict(
        line.split("=", 1)
        for line in (ROOT / "frontend" / "SOURCE")
        .read_text(encoding="utf-8")
        .splitlines()
        if line and not line.startswith("#")
    )


def series() -> list[Path]:
    """Enforce B-3 before fetching, installing or building anything."""
    patches = []
    for line in (PATCHES / "series").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        category, name = line.split()
        if category not in {"extension", "protocol"} or Path(name).name != name:
            raise ValueError(f"invalid patch entry: {line}")
        patch = PATCHES / name
        if patch in patches:
            raise ValueError(f"duplicate patch: {name}")
        for header in patch.read_text(encoding="utf-8").splitlines():
            if not header.startswith(("--- ", "+++ ")):
                continue
            target = header[4:].split("\t", 1)[0]
            if target == "/dev/null":
                continue
            if not target.startswith(("a/", "b/")) or ".." in Path(target).parts:
                raise ValueError(f"unsafe patch path: {target}")
            if category == "protocol" and target[2:].startswith(PROTECTED):
                raise ValueError(f"B-3: protocol patch {name} changes {target}")
        patches.append(patch)
    return patches


def identity(config: dict[str, str], patches: list[Path]) -> str:
    digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode())
    for patch in patches:
        digest.update(patch.name.encode())
        digest.update(patch.read_bytes())
    digest.update(
        (ROOT / "crates/blitnoi-proto/proto/session/Session.proto").read_bytes()
    )
    digest.update(FAVICON.read_bytes())
    return digest.hexdigest()


def valid_build(output: Path) -> bool:
    """Verify every shipped file against the current pins and source patches."""
    try:
        manifest = json.loads((output / "BUILD.json").read_text(encoding="utf-8"))
        if (
            manifest["source"] != identity(configuration(), series())
            or manifest.get("snapshot_format") != 1
            or manifest.get("local_protocol") != 1
        ):
            return False
        files = manifest["files"]
        if not {"index.html", "LICENSE", "NOTICES"}.issubset(files):
            return False
        actual = {
            str(path.relative_to(output))
            for path in output.rglob("*")
            if path.is_file() and path.name != "BUILD.json"
        }
        return actual == set(files) and all(
            not Path(name).is_absolute()
            and ".." not in Path(name).parts
            and hashlib.sha256((output / name).read_bytes()).hexdigest() == digest
            for name, digest in files.items()
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def chunk_cycles(js: Path) -> list[list[str]]:
    """The groups of chunks that import each other statically, directly or not.

    The chunk of such a group that runs first reads `undefined` for what it
    imports from the others, and keeps it if it reads it at its top level:
    react-aria's ButtonContext, in the clearContexts of the selectbox and
    multiselect popovers, with the entry chunk in the cycle (patch 0021)."""
    graph = {
        chunk.name: set(STATIC_IMPORT.findall(chunk.read_text(encoding="utf-8")))
        for chunk in sorted(js.glob("*.js"))
    }
    # Tarjan's strongly connected components.
    order: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[list[str]] = []

    def visit(chunk: str) -> None:
        order[chunk] = low[chunk] = len(order)
        stack.append(chunk)
        for imported in sorted(graph[chunk] & graph.keys()):
            if imported not in order:
                visit(imported)
                low[chunk] = min(low[chunk], low[imported])
            elif imported in stack:
                low[chunk] = min(low[chunk], order[imported])
        if low[chunk] == order[chunk]:
            group = []
            while not group or group[-1] != chunk:
                group.append(stack.pop())
            if len(group) > 1 or chunk in graph[chunk]:
                cycles.append(sorted(group))

    for chunk in graph:
        if chunk not in order:
            visit(chunk)
    return cycles


def run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
    completed = subprocess.run(
        command, cwd=cwd, env=env, check=False, text=True, capture_output=True
    )
    if completed.stderr:
        print(completed.stderr, end="")
    if completed.stdout:
        print(completed.stdout, end="")
    completed.check_returncode()
    return completed.stdout.strip()


def prepare(
    source: Path, archive: Path, config: dict[str, str], patches: list[Path]
) -> str:
    fingerprint = identity(config, patches)
    marker = source / ".blitnoi-source"
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == fingerprint:
        return fingerprint
    if source.exists():
        raise ValueError(
            f"source tree already exists or has a different patch set: {source}; choose another --source-dir"
        )
    with archive.open("rb") as source_archive:
        if (
            hashlib.file_digest(source_archive, "sha256").hexdigest()
            != config["SOURCE_SHA256"]
        ):
            raise ValueError("source archive checksum mismatch")
    source.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="blitnoi-source-", dir=source.parent
    ) as temporary:
        staging = Path(temporary)
        with tarfile.open(archive) as tar:
            tar.extractall(staging, filter="data")
        children = list(staging.iterdir())
        if len(children) != 1 or not children[0].is_dir():
            raise ValueError("expected one source archive root")
        tree = children[0]
        for patch in patches:
            run(
                ["patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i", str(patch)],
                tree,
            )
        session = tree / "proto/session"
        session.mkdir()
        shutil.copy2(ROOT / "crates/blitnoi-proto/proto/session/Session.proto", session)
        (tree / ".blitnoi-source").write_text(fingerprint + "\n", encoding="utf-8")
        tree.rename(source)
    return fingerprint


def build(source: Path, output: Path, config: dict[str, str], fingerprint: str) -> None:
    if run(["node", "--version"], ROOT) != "v" + config["NODE_VERSION"]:
        raise ValueError("Node version does not match frontend/SOURCE")
    frontend = source / "frontend"
    if run(["corepack", "yarn", "--version"], frontend) != config["YARN_VERSION"]:
        raise ValueError("Yarn version does not match frontend/SOURCE")
    # Upstream workspace scripts invoke `yarn`. Make a local shim rather than
    # modifying a user's global Node installation with corepack enable.
    with tempfile.TemporaryDirectory(prefix="blitnoi-yarn-") as temporary:
        shim = Path(temporary) / "yarn"
        shim.write_text('#!/bin/sh\nexec corepack yarn "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
        env = dict(os.environ, PATH=temporary + os.pathsep + os.environ["PATH"])
        run(["corepack", "yarn", "install", "--immutable"], frontend, env)
        run(
            [
                "corepack",
                "yarn",
                "workspaces",
                "foreach",
                "--recursive",
                "--topological",
                "--parallel",
                "--from",
                "@streamlit/app",
                "--exclude",
                "@streamlit/lib",
                "run",
                "build",
            ],
            frontend,
            env,
        )
    bundle = frontend / "app/build"
    if not (bundle / "index.html").is_file():
        raise ValueError("frontend build produced no index.html")
    if cycles := chunk_cycles(bundle / "static/js"):
        raise ValueError(f"chunks import each other in a cycle: {cycles}")
    if output.exists():
        raise ValueError(f"output exists: {output}; choose a fresh --output")
    shutil.copytree(bundle, output)
    for notice in ("LICENSE", "NOTICES"):
        shutil.copy2(source / notice, output / notice)
    # The page's title until the app gives it one: Blitnoï, as the legacy
    # bundle's index.html names it (docs/specs/extensions_policy.md, P-4).
    index = output / "index.html"
    text = index.read_text(encoding="utf-8")
    if text.count("<title>Streamlit</title>") != 1:
        raise ValueError("index.html no longer has <title>Streamlit</title>")
    index.write_text(
        text.replace("<title>Streamlit</title>", "<title>Blitnoï</title>"),
        encoding="utf-8",
    )
    # Its favicon: Blitnoï's icon, as the legacy bundle's.
    if 'href="./favicon.png"' not in text:
        raise ValueError("index.html no longer links ./favicon.png")
    shutil.copyfile(FAVICON, output / "favicon.png")
    hashes = {
        str(p.relative_to(output)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(output.rglob("*"))
        if p.is_file()
    }
    (output / "BUILD.json").write_text(
        json.dumps(
            {
                "source": fingerprint,
                "snapshot_format": 1,
                "local_protocol": 1,
                "streamlit": config["VERSION"],
                "node": config["NODE_VERSION"],
                "yarn": config["YARN_VERSION"],
                "files": hashes,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--source-dir", type=Path, default=ROOT / "frontend/upstream")
    parser.add_argument("--output", type=Path, default=ROOT / "frontend/build-session")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--check-patches", action="store_true")
    args = parser.parse_args()
    config, patches = configuration(), series()
    if args.check_patches:
        print(f"{len(patches)} source patches satisfy B-3")
        return
    with tempfile.TemporaryDirectory(prefix="blitnoi-download-") as temporary:
        archive = args.archive
        if archive is None:
            archive = Path(temporary) / "streamlit.tar.gz"
            with (
                urllib.request.urlopen(config["SOURCE_URL"], timeout=120) as response,
                archive.open("wb") as target,
            ):
                shutil.copyfileobj(response, target)
        fingerprint = prepare(args.source_dir.resolve(), archive, config, patches)
    if not args.prepare_only:
        build(args.source_dir.resolve(), args.output.resolve(), config, fingerprint)


if __name__ == "__main__":
    main()
