#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Measures `blitnoi bundle --slim` against a corpus of apps
(docs/specs/speci_issue_1370.md, FR-21): each app runs once, with the
packages of this environment, and every file of site-packages it loads is
recorded: modules, files it opens, and shared libraries the process maps.
A file `--slim` would leave out is a kind that breaks the app, and must
stay out of the list.

The apps are those of compat/corpus.toml, which scripts/fetch-corpus.py
fetches, run from their repository as compat/run_e2e.py runs them, with
`streamlit` imported as Blitnoï; and Blitnoï's examples.

Usage:
    uv run scripts/measure-slim.py                 # every app
    uv run scripts/measure-slim.py docs/python/api-examples-source/charts.area_chart.py
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import sysconfig
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from blitnoi._bundle import keeps_parquet, slimmed  # noqa: E402

CORPUS = ROOT / "compat" / "corpus"
MANIFEST = ROOT / "compat" / "corpus.toml"
SITE_PACKAGES = Path(sysconfig.get_paths()["purelib"]).resolve()

# Runs one app with AppTest, then prints what the process loaded.
_CHILD = """\
import importlib, importlib.abc, importlib.util, json, sys

loaded = set()
def audit(event, args):
    if event == "open" and args and isinstance(args[0], str):
        loaded.add(args[0])
sys.addaudithook(audit)

class StreamlitAsBlitnoi(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path=None, target=None):
        if name != "streamlit" and not name.startswith("streamlit."):
            return None
        try:
            found = importlib.util.find_spec("blitnoi" + name.removeprefix("streamlit"))
        except ModuleNotFoundError:
            found = None
        return None if found is None else importlib.util.spec_from_loader(name, self)
    def create_module(self, spec):
        return importlib.import_module("blitnoi" + spec.name.removeprefix("streamlit"))
    def exec_module(self, module):
        pass
sys.meta_path.insert(0, StreamlitAsBlitnoi())

from blitnoi.testing.v1 import AppTest
error = None
try:
    app = AppTest.from_file(sys.argv[1], default_timeout=60)
    app.run()
    if app.exception:
        error = app.exception[0].message
except Exception as caught:
    error = f"{type(caught).__name__}: {caught}"
for module in list(sys.modules.values()):
    path = getattr(module, "__file__", None)
    if path:
        loaded.add(path)
with open("/proc/self/maps") as maps:
    for line in maps:
        fields = line.split()
        if len(fields) >= 6 and fields[5].startswith("/"):
            loaded.add(fields[5])
print("MEASURE " + json.dumps({"error": error, "loaded": sorted(loaded)}))
"""


def corpus_apps() -> list[tuple[str, Path, Path]]:
    """The apps: a name, the folder they run from, and the script."""
    apps = []
    if CORPUS.is_dir():
        for repository in tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["repo"]:
            root = CORPUS / repository["name"]
            scripts = {
                path for pattern in repository["apps"] for path in root.glob(pattern)
            }
            apps += [
                (
                    f"{repository['name']}/{script.relative_to(root).as_posix()}",
                    root,
                    script,
                )
                for script in sorted(scripts)
            ]
    for script in sorted((ROOT / "examples").rglob("*.py")):
        apps.append(
            (
                f"examples/{script.relative_to(ROOT / 'examples').as_posix()}",
                script.parent,
                script,
            )
        )
    return apps


def measure(name: str, root: Path, script: Path) -> dict:
    """The files of site-packages the app loads that `--slim` removes."""
    try:
        run = subprocess.run(
            [sys.executable, "-c", _CHILD, str(script)],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"app": name, "status": "timeout", "removed": []}
    line = next(
        (out for out in run.stdout.splitlines() if out.startswith("MEASURE ")), None
    )
    if line is None:
        return {
            "app": name,
            "status": "did not run",
            "removed": [],
            "stderr": run.stderr[-500:],
        }
    result = json.loads(line.removeprefix("MEASURE "))
    texts = [
        path.read_text(encoding="utf-8", errors="replace")
        for path in (
            script,
            *root.glob("requirements*.txt"),
            *root.glob(".streamlit/config.toml"),
        )
        if path.is_file()
    ]
    keep_parquet = keeps_parquet(texts)
    removed = []
    for path in result["loaded"]:
        try:
            relative = Path(path).resolve().relative_to(SITE_PACKAGES).as_posix()
        except (ValueError, OSError):
            continue
        if slimmed(relative, keep_parquet):
            removed.append(relative)
    status = "error" if result["error"] else "ran"
    return {"app": name, "status": status, "error": result["error"], "removed": removed}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("apps", nargs="*", help="apps, as <repository>/<script>")
    parser.add_argument("-j", "--jobs", type=int, default=8)
    args = parser.parse_args()
    apps = corpus_apps()
    if args.apps:
        apps = [app for app in apps if app[0] in args.apps]
    with ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(lambda app: measure(*app), apps))
    broken = [result for result in results if result["removed"]]
    counts: dict[str, int] = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    print(
        f"{len(results)} apps: "
        + ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
    )
    for result in broken:
        print(f"{result['app']} loads what --slim removes:")
        for path in result["removed"]:
            print(f"    {path}")
    if not broken:
        print("No app loads a file --slim removes.")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
