#!/usr/bin/env python3
"""Builds Blitnoï's wheels into dist/, with the frontend built from
Streamlit's sources in them, for local installs.

The frontend is frontend/build-session as scripts/build-session-frontend.py
built it, checked against the current pins and source patches, and built
again in a temporary folder when it is missing or differs. For the time of
the build, it is copied into the package as blitnoi/_frontend_session, from
where blitnoi.cli serves it once the wheel is installed. The launcher of
`blitnoi bundle`, for this machine, is built first with
scripts/build-launcher.sh, and goes in the wheel with the others that script
built (python/blitnoi/_bundle_assets/launch/).

Usage:
    uv run scripts/build-wheel.py                          # for .venv's Python
    uv run scripts/build-wheel.py -i .venv315t/bin/python  # for another one
Other arguments go to `maturin build`; `--out DIR` replaces dist/.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SESSION_BUILD = ROOT / "frontend" / "build-session"
SESSION_PACKAGED = ROOT / "python" / "blitnoi" / "_frontend_session"
SESSION_BUILDER = ROOT / "scripts" / "build-session-frontend.py"
LAUNCHER = ROOT / "scripts" / "build-launcher.sh"


def main() -> int:
    # maturin refuses to build when both a virtualenv and conda are active.
    env = {k: v for k, v in os.environ.items() if k != "CONDA_PREFIX"}
    args = sys.argv[1:]
    out = "dist"
    if "--out" in args:
        at = args.index("--out")
        out = args[at + 1]
        del args[at : at + 2]
    if sys.platform.startswith("linux") and "--target" not in args:
        subprocess.run([str(LAUNCHER), "linux"], cwd=ROOT, check=True)
    shutil.rmtree(SESSION_PACKAGED, ignore_errors=True)
    try:
        with tempfile.TemporaryDirectory(prefix="blitnoi-wheel-frontend-") as temporary:
            spec = importlib.util.spec_from_file_location(
                "session_frontend", SESSION_BUILDER
            )
            builder = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(builder)
            bundle = SESSION_BUILD
            if not builder.valid_build(bundle):
                bundle = Path(temporary) / "build"
                subprocess.run(
                    [
                        sys.executable,
                        str(SESSION_BUILDER),
                        "--source-dir",
                        str(Path(temporary) / "upstream"),
                        "--output",
                        str(bundle),
                    ],
                    cwd=ROOT,
                    env=env,
                    check=True,
                )
            if not builder.valid_build(bundle):
                sys.exit(
                    "session frontend source identity or file checksums do not match"
                )
            shutil.rmtree(SESSION_PACKAGED, ignore_errors=True)
            shutil.copytree(bundle, SESSION_PACKAGED)
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "maturin",
                    "build",
                    "--release",
                    # Without the symbols: 4 MB less of the extension's 29,
                    # which installs and bundles carry for nothing.
                    "--strip",
                    "--out",
                    out,
                    *args,
                ],
                cwd=ROOT,
                env=env,
                check=True,
            )
    finally:
        shutil.rmtree(SESSION_PACKAGED, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
