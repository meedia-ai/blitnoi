#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Fetch the popular open-source apps of compat/corpus.toml into
compat/corpus/, for `compat/run_e2e.py --corpus apps`.

Usage: scripts/fetch-corpus.py [--manifest FILE] [name ...]

Each repository is fetched at its commit, without its history, into
compat/corpus/<name>/, with a SOURCE file that says where it comes from and
under which license.

With --manifest, the repositories of that file instead, into the `corpus`
directory next to it: `--manifest bench/corpus.toml` fetches the apps of
bench/bench_apps.py into bench/corpus/.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "compat" / "corpus.toml"
DEST = ROOT / "compat" / "corpus"


def git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", "-c", "advice.detachedHead=false", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def fetch(repo: dict, dest_root: Path = DEST, manifest: Path = MANIFEST) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        checkout = Path(tmp)
        git("init", "--quiet", cwd=checkout)
        git("remote", "add", "origin", repo["url"] + ".git", cwd=checkout)
        if "sparse" in repo:
            patterns = ["/LICENSE*", *repo["sparse"]]
            git("sparse-checkout", "set", "--no-cone", *patterns, cwd=checkout)
        git(
            "fetch", "--quiet", "--depth", "1", "--filter=blob:none",
            "origin", repo["commit"], cwd=checkout,
        )  # fmt: skip
        git("checkout", "--quiet", "FETCH_HEAD", cwd=checkout)
        commit = git("rev-parse", "HEAD", cwd=checkout)
        if commit != repo["commit"]:
            raise SystemExit(f"{repo['name']}: fetched {commit}, not {repo['commit']}")
        shutil.rmtree(checkout / ".git")
        dest = dest_root / repo["name"]
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(checkout, dest, symlinks=True)
    again = "" if manifest == MANIFEST else f"--manifest {manifest.relative_to(ROOT)} "
    (dest / "SOURCE").write_text(
        f"""Unmodified copy of {repo["url"]}{", in part" if "sparse" in repo else ""},
{license_line(repo["license"])}

repository: {repo["url"]}
commit:     {repo["commit"]}

Fetch again with: scripts/fetch-corpus.py {again}{repo["name"]}
""",
        encoding="utf-8",
    )


def license_line(name: str) -> str:
    """What SOURCE says of the license; a repository that states none is
    fetched to be run, and is not to be copied elsewhere."""
    if name == "none":
        return "which states no license: run it, do not redistribute it."
    return f"licensed under {name} (see its license file)."


def main() -> int:
    names = sys.argv[1:]
    manifest = MANIFEST
    if names[:1] == ["--manifest"]:
        if len(names) < 2:
            print("--manifest needs a file", file=sys.stderr)
            return 1
        manifest, names = Path(names[1]).resolve(), names[2:]
    dest = DEST if manifest == MANIFEST else manifest.parent / "corpus"
    repos = tomllib.loads(manifest.read_text(encoding="utf-8"))["repo"]
    unknown = set(names) - {repo["name"] for repo in repos}
    if unknown:
        print(f"Not in {manifest.name}: {', '.join(sorted(unknown))}", file=sys.stderr)
        return 1
    for repo in repos:
        if names and repo["name"] not in names:
            continue
        fetch(repo, dest, manifest)
        print(f"Fetched {repo['name']} ({repo['commit'][:12]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
