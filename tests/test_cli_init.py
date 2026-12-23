# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`blitnoi init`, `blitnoi hello` and `blitnoi run` without a script, as
Streamlit's `init`, `hello` and `run` answer."""

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from server_utils import free_port

from blitnoi import _cli_init
from blitnoi.testing.v1 import AppTest

HELLO = Path(_cli_init.__file__).resolve().parent / "hello"


def blitnoi(*args: str, cwd: Path, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "blitnoi", *args],
        cwd=cwd,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_init_writes_a_project_that_imports_blitnoi(tmp_path):
    result = blitnoi("init", "sales/app", cwd=tmp_path)

    project = tmp_path / "sales" / "app"
    assert result.returncode == 0, result.stderr
    assert (project / "requirements.txt").read_text(encoding="utf-8") == "blitnoi\n"
    source = (project / "streamlit_app.py").read_text(encoding="utf-8")
    assert source.startswith("import blitnoi as st\n")
    assert "Run it with: blitnoi run sales/app/streamlit_app.py" in result.stdout
    # Not a terminal: nothing asked, nothing run.
    assert "Run the app now?" not in result.stdout


def test_init_says_it_where_the_output_has_no_emoji(tmp_path):
    """A redirected output on Windows, in the ANSI code page."""
    result = subprocess.run(
        [sys.executable, "-m", "blitnoi", "init", "app"],
        cwd=tmp_path,
        # No terminal to ask: the input a test inherits is one on Windows.
        input=b"",
        capture_output=True,
        timeout=60,
        check=False,
        env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"},
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.decode("cp1252").splitlines() == [
        "? Created new Blitnoï app in app",
        "? Run it with: blitnoi run app/streamlit_app.py",
    ]


def test_init_in_the_current_folder(tmp_path):
    assert blitnoi("init", cwd=tmp_path).returncode == 0

    assert (tmp_path / "streamlit_app.py").is_file()


def test_init_never_replaces_an_existing_app(tmp_path):
    (tmp_path / "streamlit_app.py").write_text("mine = True\n", encoding="utf-8")

    result = blitnoi("init", cwd=tmp_path)

    assert result.returncode == 1
    assert "streamlit_app.py already exists in .; nothing written" in result.stderr
    assert (tmp_path / "streamlit_app.py").read_text(
        encoding="utf-8"
    ) == "mine = True\n"
    assert not (tmp_path / "requirements.txt").exists()


def test_the_new_app_runs(tmp_path):
    blitnoi("init", cwd=tmp_path)

    at = AppTest.from_file(str(tmp_path / "streamlit_app.py")).run()

    assert not at.exception
    assert at.title[0].value == "🎈 My new app"


def test_the_demo_imports_blitnoi_only():
    for path in HELLO.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "import streamlit" not in text, path
        assert "from streamlit" not in text, path


def test_the_demo_s_first_page_runs():
    at = AppTest.from_file(str(HELLO / "streamlit_app.py")).run()

    assert not at.exception
    assert at.title[0].value == "Welcome to Blitnoï! 👋"


def serve(args: list[str], cwd: Path):
    port = free_port()
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "blitnoi",
            *args,
            "--server.headless",
            "true",
            "--server.port",
            str(port),
        ],
        cwd=cwd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env={**os.environ},
    )
    deadline = time.monotonic() + 40
    while True:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health", timeout=1)
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                process.kill()
                pytest.fail(process.stderr.read().decode())
            time.sleep(0.2)
        else:
            return process


@pytest.mark.parametrize("args", [["run"], ["hello"]], ids=["run", "hello"])
def test_run_without_a_script_and_hello_serve(tmp_path, args):
    (tmp_path / "streamlit_app.py").write_text(
        "import blitnoi as st\nst.text('hi')\n", encoding="utf-8"
    )

    process = serve(args, tmp_path)

    process.terminate()
    process.wait(timeout=20)


def test_run_without_a_script_names_the_one_it_wants(tmp_path):
    result = blitnoi("run", cwd=tmp_path)

    assert result.returncode != 0
    assert "streamlit_app.py" in result.stderr
