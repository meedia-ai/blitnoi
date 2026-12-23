# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The page Blitnoï serves: its frontend's, byte for byte, until a
`blitnoi.layout.marginLeft` or `marginRight` option asks for a style
(docs/specs/speci_issue_6336.md).
What the server adds at the start of the head, the served build's identity
and the script that reloads a page left blank by a refused chunk
(RELOAD_ON_CHUNK_ERROR, crates/blitnoi-server/src/assets.rs), is
checked and taken out first."""

import os
import re
import socket
import subprocess
import sys
import time
import urllib.request

from blitnoi import cli

FRONTEND_INDEX = cli._SESSION_FRONTEND_DIR / "index.html"
RELOAD = re.compile(
    rb"(?<=<head>)<meta name=\"blitnoi-session-build\" content=\"[0-9a-f]+\">"
    rb"<script>\(function\(\)\{var k=\"blitnoi-chunk-reloads\".*?</script>",
    re.DOTALL,
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def served_page(tmp_path, env=None) -> bytes:
    app = tmp_path / "app.py"
    app.write_text("import blitnoi as bn\nbn.text('hi')\n", encoding="utf-8")
    port = free_port()
    command = [
        sys.executable,
        "-m",
        "blitnoi",
        "run",
        str(app),
        "--server.headless",
        "true",
        "--server.port",
        str(port),
    ]
    process = subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, **(env or {})},
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as response:
                    page = response.read()
                assert len(RELOAD.findall(page)) == 1, (
                    "the reload script is in the page"
                )
                return RELOAD.sub(b"", page, count=1)
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_the_page_is_streamlit_s_without_options(tmp_path):
    assert served_page(tmp_path) == FRONTEND_INDEX.read_bytes()


def test_an_option_adds_one_style_to_the_page(tmp_path):
    page = served_page(tmp_path, {"STREAMLIT_BLITNOI_LAYOUT_MARGIN_LEFT": "20"})

    original = FRONTEND_INDEX.read_bytes()
    start = page.index(b"<style data-blitnoi-layout>")
    end = page.index(b"</style>", start) + len(b"</style>")
    assert page[:start] + page[end:] == original
    assert page[end:].startswith(b"</head>")
    assert page.count(b"<script") == original.count(b"<script")
    assert b"padding-left:20px" in page[start:end]
