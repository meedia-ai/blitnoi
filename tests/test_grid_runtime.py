# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Grid collision resolution and controller lifecycle, without a browser."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_grid_runtime():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    result = subprocess.run(
        [node, str(Path(__file__).with_name("grid_runtime.mjs"))],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
