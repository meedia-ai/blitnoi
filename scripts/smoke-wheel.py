#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Checks an installed Blitnoï wheel, as the release workflow does before
publishing it: a release build, with the frontend, the launchers of
`blitnoi bundle` and the browser wheel of `blitnoi pack` in it; and an app
that starts, answers its health check and serves the frontend's page.

Run it from outside the checkout, so that `import blitnoi` finds the
installed package and not python/blitnoi:

    cd /tmp && python /path/to/scripts/smoke-wheel.py
"""

import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import blitnoi
from blitnoi import _blitnoi

APP = 'import blitnoi as bn\nbn.title("Smoke test")\n'


def check_package() -> None:
    package = Path(blitnoi.__file__).resolve().parent
    if "site-packages" not in package.parts:
        sys.exit(f"blitnoi is imported from {package}, not from an installed wheel")
    if _blitnoi.DEBUG_BUILD:
        sys.exit("the native module is a debug build")
    for path in ("_frontend_session/index.html", "_frontend_session/BUILD.json"):
        if not (package / path).is_file():
            sys.exit(f"the wheel has no {path}")
    launchers = sorted(p.name for p in (package / "_bundle_assets/launch").glob("*"))
    if launchers != ["x86_64-pc-windows-msvc", "x86_64-unknown-linux-gnu"]:
        sys.exit(f"the wheel's launchers are {launchers}")
    if not list((package / "_browser_assets/wheels").glob("blitnoi-*wasm32.whl")):
        sys.exit("the wheel has no browser wheel")
    print(f"blitnoi {_blitnoi.__version__} from {package}")


def get(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.read().decode()


def check_app(port: int, *options: str) -> None:
    with tempfile.TemporaryDirectory() as directory:
        script = Path(directory) / "app.py"
        script.write_text(APP, encoding="utf-8")
        command = [
            sys.executable,
            "-m",
            "blitnoi",
            "run",
            str(script),
            "--server.headless",
            "true",
            "--server.port",
            str(port),
            *options,
        ]
        server = subprocess.Popen(command)
        try:
            deadline = time.monotonic() + 60
            while True:
                try:
                    if get(f"http://127.0.0.1:{port}/_stcore/health").strip() == "ok":
                        break
                except (urllib.error.URLError, ConnectionError):
                    pass
                if server.poll() is not None or time.monotonic() > deadline:
                    sys.exit(f"the server did not start: {' '.join(command)}")
                time.sleep(0.5)
            if 'name="blitnoi-session-build"' not in get(f"http://127.0.0.1:{port}/"):
                sys.exit("the server's page is not the frontend")
            print("served", " ".join(options) or "with the default options")
        finally:
            server.terminate()
            server.wait(timeout=30)


def main() -> None:
    check_package()
    check_app(8765)


if __name__ == "__main__":
    main()
