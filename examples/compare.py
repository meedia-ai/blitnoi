# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Runs an example on Streamlit, on Blitnoï, or on both side by side.

Every example is written for Streamlit. For Blitnoï, this script runs a copy of
the examples where `import streamlit as st` becomes `import blitnoi as st`, and
nothing else changes, as the benchmarks do.

    uv run python examples/compare.py dashboard.py
    uv run python examples/compare.py multipage/app.py --only blitnoi
"""

from __future__ import annotations

import argparse
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

EXAMPLES_DIR = Path(__file__).resolve().parent
STREAMLIT_IMPORT = "import streamlit as st"
BLITNOI_IMPORT = "import blitnoi as st"


def blitnoi_copy(destination: Path) -> None:
    """Copies the examples to `destination`, importing Blitnoï instead of Streamlit."""
    shutil.copytree(
        EXAMPLES_DIR,
        destination,
        ignore=shutil.ignore_patterns("__pycache__", Path(__file__).name),
        dirs_exist_ok=True,
    )
    for script in destination.rglob("*.py"):
        text = script.read_text(encoding="utf-8")
        script.write_text(
            text.replace(STREAMLIT_IMPORT, BLITNOI_IMPORT), encoding="utf-8"
        )


def server_command(framework: str, script: Path, port: int) -> list[str]:
    return [
        sys.executable,
        "-m",
        framework,
        "run",
        str(script),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("example", help="script path, relative to examples/")
    parser.add_argument("--only", choices=["streamlit", "blitnoi"])
    parser.add_argument("--streamlit-port", type=int, default=8501)
    parser.add_argument("--blitnoi-port", type=int, default=8502)
    args = parser.parse_args()

    example = (EXAMPLES_DIR / args.example).resolve()
    if not example.is_file() or EXAMPLES_DIR not in example.parents:
        parser.error(f"no such example: {args.example}")
    relative = example.relative_to(EXAMPLES_DIR)

    with tempfile.TemporaryDirectory(prefix="blitnoi-examples-") as tmp:
        servers = []
        if args.only != "blitnoi":
            command = server_command("streamlit", example, args.streamlit_port)
            servers.append(("Streamlit", args.streamlit_port, command))
        if args.only != "streamlit":
            blitnoi_copy(Path(tmp))
            command = server_command("blitnoi", Path(tmp) / relative, args.blitnoi_port)
            servers.append(("blitnoi", args.blitnoi_port, command))

        processes = [subprocess.Popen(command) for _, _, command in servers]
        for name, port, _ in servers:
            print(f"{name:>9}: http://localhost:{port}", flush=True)
        print("Press Ctrl+C to stop.", flush=True)
        try:
            for process in processes:
                process.wait()
        except KeyboardInterrupt:
            pass
        finally:
            # The terminal, and `uv run`, also send Ctrl+C to the servers:
            # a second one must not cut the cleanup short.
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            for process in processes:
                process.terminate()
            for process in processes:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


if __name__ == "__main__":
    main()
