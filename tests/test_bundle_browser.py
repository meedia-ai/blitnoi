# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A bundle of `blitnoi bundle` (docs/specs/speci_issue_1370.md) opened in
Chromium: a multipage app, a data file read by a relative path and a custom
component v1 from an installed package all work, and the launcher exits
within 30 seconds of the page's WebSocket closing (acceptance criteria 1
and 2). Needs `BLITNOI_TEST_WHEEL`, as tests/test_bundle.py does."""

import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
from blitnoi import _bundle  # noqa: E402

MAIN = """\
from pathlib import Path
import blitnoi as bn
import mycomp

bn.write("The home page")
bn.write("Read " + Path("data/rows.csv").read_text().splitlines()[1])
mycomp.show()
"""
SECOND = """\
import blitnoi as bn

bn.write("The second page")
"""
COMPONENT = """\
from pathlib import Path
import blitnoi.components.v1 as components

_component = components.declare_component("mycomp", path=str(Path(__file__).parent / "frontend"))


def show():
    return _component(default=None)
"""


def _component_wheel(folder: Path) -> Path:
    """A package with a custom component v1, as a wheel."""
    wheel = folder / "mycomp-1.0-py3-none-any.whl"
    files = {
        "mycomp/__init__.py": COMPONENT,
        "mycomp/frontend/index.html": "<html><body><p>From the component</p></body></html>",
        "mycomp-1.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: mycomp\nVersion: 1.0\n",
        "mycomp-1.0.dist-info/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = (
        "".join(f"{name},,\n" for name in files) + "mycomp-1.0.dist-info/RECORD,,\n"
    )
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        archive.writestr("mycomp-1.0.dist-info/RECORD", record)
    return wheel


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    if _bundle.host_target() != "x86_64-unknown-linux-gnu":
        pytest.skip("built and run on x86_64 Linux")
    wheel = os.environ.get("BLITNOI_TEST_WHEEL")
    if not wheel or not Path(wheel).is_file():
        pytest.skip("BLITNOI_TEST_WHEEL names no wheel of this checkout's Blitnoï")
    root = tmp_path_factory.mktemp("bundle")
    app = root / "app"
    (app / "pages").mkdir(parents=True)
    (app / "data").mkdir()
    (app / "main.py").write_text(MAIN, encoding="utf-8")
    (app / "pages" / "second.py").write_text(SECOND, encoding="utf-8")
    (app / "data" / "rows.csv").write_text("value\n42\n", encoding="utf-8")
    output = root / "multipage"
    run = subprocess.run(
        [sys.executable, "-m", "blitnoi", "bundle", str(app / "main.py"),
         "--app-dir", str(app), "-o", str(output), "--name", "multipage",
         "--wheel", wheel, "--wheel", str(_component_wheel(root)),
         "--python", f"{sys.version_info.major}.{sys.version_info.minor}"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if run.returncode != 0:
        pytest.fail(run.stderr)
    return output


def test_the_app_works_and_the_launcher_ends_with_the_page(bundle, tmp_path):
    home = tmp_path / "home"
    env = {
        "HOME": str(home),
        "XDG_DATA_HOME": str(home / "data"),
        "PATH": "/usr/bin:/bin",
    }
    launcher = subprocess.Popen(
        [str(bundle / "multipage")], cwd=tmp_path, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        url = next(
            line.split()[1]
            for line in launcher.stderr
            if line.startswith("BLITNOI-URL ")
        )
        with sync_api.sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no chromium: {error}")
            page = browser.new_page()
            page.goto(url)
            page.get_by_text("The home page").wait_for(timeout=60000)
            page.get_by_text("Read 42").wait_for(timeout=10000)
            frame = page.frame_locator("iframe[title='mycomp.mycomp']")
            # Served from the installed package; with no height of its own.
            frame.get_by_text("From the component").wait_for(
                state="attached", timeout=30000
            )
            page.goto(f"{url}/second")
            page.get_by_text("The second page").wait_for(timeout=30000)
            browser.close()
        closed = time.monotonic()
        launcher.wait(timeout=60)
        assert launcher.returncode == 0
        assert time.monotonic() - closed < 35
    finally:
        if launcher.poll() is None:
            launcher.kill()
