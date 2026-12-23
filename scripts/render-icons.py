#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Render Blitnoï's icon, docs/assets/blitnoi-icon.svg, into the files that
carry it (docs/specs/extensions_policy.md, P-4).

Usage:
    scripts/render-icons.py

- frontend/favicon.png, 64 pixels: the page's favicon, which
  scripts/build-session-frontend.py puts in place of Streamlit's;
- python/blitnoi/_icons/app-256.png: the icon `blitnoi bundle` gives a
  launcher, and the bundle's icon.png, when `--icon` names none;
- python/blitnoi/_icons/window-64.rgba: the same, as the RGBA pixels of the
  bundle's window, row by row, which the launcher reads without decoding.

The files are committed: rendering needs Inkscape and Pillow, which neither a
build nor a user does. Run this script again when the SVG changes.
"""

import io
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SVG = ROOT / "docs" / "assets" / "blitnoi-icon.svg"
FAVICON = ROOT / "frontend" / "favicon.png"
ICONS = ROOT / "python" / "blitnoi" / "_icons"


def render(side: int) -> Image.Image:
    with tempfile.TemporaryDirectory() as folder:
        png = Path(folder) / "icon.png"
        subprocess.run(
            ["inkscape", str(SVG), "-w", str(side), "-h", str(side), "-o", str(png)],
            check=True,
            capture_output=True,
        )
        with Image.open(png) as image:
            return image.convert("RGBA")


def png_bytes(image: Image.Image) -> bytes:
    """The image as a PNG without the renderer's metadata, so that the same
    SVG always gives the same bytes."""
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def main() -> None:
    ICONS.mkdir(exist_ok=True)
    FAVICON.write_bytes(png_bytes(render(64)))
    (ICONS / "app-256.png").write_bytes(png_bytes(render(256)))
    (ICONS / "window-64.rgba").write_bytes(render(64).tobytes())
    for path in (FAVICON, ICONS / "app-256.png", ICONS / "window-64.rgba"):
        print(f"wrote {path.relative_to(ROOT)} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
