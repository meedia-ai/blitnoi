"""The notices the Apache License 2.0 and the licenses of the crates ask
for: THIRD-PARTY-LICENSES follows Cargo.lock, and the files adapted from
Streamlit keep its copyright."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STREAMLIT = "# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)\n"


def test_third_party_licenses_follow_cargo_lock():
    script = ROOT / "scripts" / "generate-third-party-licenses.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_adapted_files_keep_streamlit_s_copyright():
    adapted = [
        path
        for path in (ROOT / "python" / "blitnoi").rglob("*.py")
        if "adapted from streamlit" in path.read_text(encoding="utf-8")[:1500].lower()
    ]
    assert len(adapted) >= 50
    for path in adapted:
        header = path.read_text(encoding="utf-8")[:1500]
        assert header.startswith(STREAMLIT + "# Copyright (c) 2026 meeDIA\n"), path
        assert "Licensed under the Apache License, Version 2.0" in header, path
