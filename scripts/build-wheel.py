#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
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

On Linux the wheels are tagged for glibc 2.34 and later. maturin would ask
for 2.39: the extension names two functions of it (`pidfd_spawnp`), which it
does without where they are missing, and maturin does not tell them apart.
"""

import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SESSION_BUILD = ROOT / "frontend" / "build-session"
SESSION_PACKAGED = ROOT / "python" / "blitnoi" / "_frontend_session"
SESSION_BUILDER = ROOT / "scripts" / "build-session-frontend.py"
LAUNCHER = ROOT / "scripts" / "build-launcher.sh"
GLIBC = (2, 34)
# What every glibc system has: a wheel that is not audited carries no other.
SYSTEM_LIBRARIES = re.compile(r"(ld-linux.*|lib(c|m|dl|rt|pthread|gcc_s))\.so\.\d+")


def check_glibc(wheel: Path) -> None:
    """Stops when the extension needs a later glibc than the tag says, or
    another library than the system's."""
    with tempfile.TemporaryDirectory(prefix="blitnoi-wheel-check-") as temporary:
        with zipfile.ZipFile(wheel) as archive:
            [name] = [
                n for n in archive.namelist() if re.search(r"/_blitnoi\..*so$", n)
            ]
            extension = archive.extract(name, temporary)
        needs = subprocess.run(
            ["readelf", "--wide", "--version-info", "--dynamic", extension],
            env={**os.environ, "LC_ALL": "C"},
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    # The loader accepts that a version flagged WEAK is missing.
    versions = re.findall(r"Name: GLIBC_(\d+)\.(\d+)\S*\s+Flags: (\w+)", needs)
    libraries = re.findall(r"\(NEEDED\).*\[(.+)\]", needs)
    if not versions or not libraries:
        sys.exit(f"readelf tells nothing of what {wheel.name} needs")
    late = [v for v in versions if v[2] != "WEAK" and (int(v[0]), int(v[1])) > GLIBC]
    others = [name for name in libraries if not SYSTEM_LIBRARIES.fullmatch(name)]
    if late or others:
        sys.exit(f"{wheel.name} needs glibc {late} and the libraries {others}")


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
    glibc = platform.libc_ver()[0] == "glibc" and not {
        "--target",
        "--compatibility",
        "--auditwheel",
    }.intersection(args)
    if glibc:
        tag = f"manylinux_{GLIBC[0]}_{GLIBC[1]}"
        args += ["--compatibility", tag, "--auditwheel", "skip"]
    shutil.rmtree(SESSION_PACKAGED, ignore_errors=True)
    try:
        with tempfile.TemporaryDirectory(prefix="blitnoi-wheel-frontend-") as temporary:
            built = Path(temporary) / "wheels"
            spec = importlib.util.spec_from_file_location(
                "session_frontend", SESSION_BUILDER
            )
            assert spec is not None
            assert spec.loader is not None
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
                    str(built),
                    *args,
                ],
                cwd=ROOT,
                env=env,
                check=True,
            )
            (ROOT / out).mkdir(parents=True, exist_ok=True)
            for wheel in built.glob("*.whl"):
                if glibc:
                    check_glibc(wheel)
                shutil.move(wheel, ROOT / out / wheel.name)
                print(f"{out}/{wheel.name}")
    finally:
        shutil.rmtree(SESSION_PACKAGED, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
