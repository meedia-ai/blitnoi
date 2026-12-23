# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Local media authorization and Service Worker admission without Pyodide."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_browser_media_runtime():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    subprocess.run(
        [node, str(Path(__file__).with_name("browser_media_runtime.mjs"))],
        check=True,
        timeout=30,
    )
