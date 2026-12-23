# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The app installed on a home screen, a Blitnoï extension
(docs/specs/speci_issue_16157.md): the `blitnoi.manifest.*` options, the
manifest and the head of the page they give, and the files the server
serves below `_blitnoi/`."""

import json
import os
import re
import struct
import sys
import urllib.request
import zlib
from pathlib import Path
from typing import Any

import pytest
from server_utils import free_port, server
from test_margins_served import FRONTEND_INDEX

import blitnoi as bn
from blitnoi import _config, _manifest
from blitnoi.errors import StreamlitAPIException


def png(width: int, height: int) -> bytes:
    """A PNG of one color: the header the manifest reads its size from."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = b"".join(b"\x00" + b"\x10\x20\x30" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


@pytest.fixture(autouse=True)
def config():
    yield
    _config._reset()


@pytest.fixture
def app(tmp_path: Path) -> Path:
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as bn\nbn.text('hi')\n", encoding="utf-8")
    (tmp_path / "icon.png").write_bytes(png(192, 192))
    return script


def set_options(**options):
    lines = "".join(f"{key} = {json.dumps(value)}\n" for key, value in options.items())
    _config._update_config_with_toml(f"[blitnoi.manifest]\n{lines}", "c")


def test_without_a_name_there_is_no_manifest(app):
    assert _manifest.configured(app) is None
    assert _manifest.page_parts(app) == (None, [])


def test_the_manifest_names_the_app_and_its_icon(app):
    set_options(
        name="Sales dashboard",
        shortName="Sales",
        description="Weekly figures",
        icon="icon.png",
        themeColor="#0e1117",
        backgroundColor="white",
    )

    head, files = _manifest.page_parts(app)

    assert [path for path, _ in files] == [
        "_blitnoi/manifest.webmanifest",
        "_blitnoi/app-icon.png",
    ]
    assert json.loads(files[0][1]) == {
        "name": "Sales dashboard",
        "short_name": "Sales",
        "id": "../",
        "start_url": "../",
        "scope": "../",
        "display": "standalone",
        "description": "Weekly figures",
        "theme_color": "#0e1117",
        "background_color": "white",
        "icons": [
            {
                "src": "app-icon.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            }
        ],
    }
    assert files[1][1] == (app.parent / "icon.png").read_bytes()
    assert head == (
        '<link data-blitnoi-manifest rel="manifest" '
        'href="./_blitnoi/manifest.webmanifest" crossorigin="use-credentials">'
        '<meta data-blitnoi-manifest name="application-name" content="Sales">'
        '<meta data-blitnoi-manifest name="apple-mobile-web-app-title" content="Sales">'
        '<meta data-blitnoi-manifest name="mobile-web-app-capable" content="yes">'
        '<meta data-blitnoi-manifest name="apple-mobile-web-app-capable" content="yes">'
        '<meta data-blitnoi-manifest name="theme-color" content="#0e1117">'
        '<link data-blitnoi-manifest rel="apple-touch-icon" '
        'href="./_blitnoi/app-icon.png">'
    )
    assert "<script" not in head


def test_the_short_name_is_the_name_unless_set(app):
    set_options(name="Sales", display="browser")

    manifest = _manifest.configured(app)

    assert manifest.short_name == "Sales"
    assert "capable" not in _manifest.head_html(manifest)
    assert "icons" not in json.loads(_manifest.document(manifest))


def test_an_svg_icon_fits_any_size_and_ios_gets_none(app):
    (app.parent / "icon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8"
    )
    set_options(name="Sales", icon="icon.svg")

    head, files = _manifest.page_parts(app)

    assert files[1][0] == "_blitnoi/app-icon.svg"
    assert json.loads(files[0][1])["icons"][0]["sizes"] == "any"
    assert "apple-touch-icon" not in head


def test_the_name_is_escaped(app):
    set_options(name='A "quoted" <name>')

    head, files = _manifest.page_parts(app)

    assert 'content="A &quot;quoted&quot; &lt;name&gt;"' in head
    assert json.loads(files[0][1])["name"] == 'A "quoted" <name>'


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (
            {"icon": "icon.png"},
            (
                "Config 'blitnoi.manifest.icon' needs 'blitnoi.manifest.name': the "
                "name the app is installed under."
            ),
        ),
        (
            {"name": "A", "display": "window"},
            (
                "Config 'blitnoi.manifest.display' expects 'standalone', "
                "'fullscreen', 'minimal-ui' or 'browser'. Current value: window"
            ),
        ),
        (
            {"name": "A", "icon": "icon.gif"},
            (
                "Config 'blitnoi.manifest.icon' expects a PNG or an SVG image. "
                "Current value: icon.gif"
            ),
        ),
        (
            {"name": "A", "themeColor": 'red"><script>'},
            (
                "Config 'blitnoi.manifest.themeColor' expects a CSS color, such as "
                "'#0e1117'. Current value: red\"><script>"
            ),
        ),
    ],
)
def test_a_wrong_option_stops_the_server(app, options, message):
    set_options(**options)

    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        _manifest.configured(app)


def test_an_icon_that_is_not_there_or_not_a_png_stops_the_server(app):
    set_options(name="A", icon="missing.png")
    with pytest.raises(ValueError, match="no file at"):
        _manifest.configured(app)

    (app.parent / "fake.png").write_bytes(b"GIF89a")
    set_options(name="A", icon="fake.png")
    with pytest.raises(ValueError, match="is not a PNG image"):
        _manifest.configured(app)


def test_a_script_cannot_set_the_options():
    with pytest.raises(StreamlitAPIException) as info:
        bn.set_option("blitnoi.manifest.name", "A")

    assert info.value.error_id == "config-option-not-scriptable"


def get(url: str) -> tuple[bytes, Any]:
    with urllib.request.urlopen(url) as response:
        return response.read(), response.headers


@pytest.mark.parametrize("base", ["", "apps/sales"])
def test_the_server_serves_the_manifest_and_its_icon(app, base):
    port = free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(app),
        "--server.headless", "true",
        "--server.port", str(port),
        "--server.baseUrlPath", base,
    ]  # fmt: skip
    env = {
        **os.environ,
        "STREAMLIT_BLITNOI_MANIFEST_NAME": "Sales",
        "STREAMLIT_BLITNOI_MANIFEST_ICON": "icon.png",
    }
    root = f"http://127.0.0.1:{port}/{base + '/' if base else ''}"
    with server(
        command,
        port,
        health_path=f"/{base}/_stcore/health" if base else "/_stcore/health",
        env=env,
    ):
        page, _ = get(root)
        manifest, headers = get(root + "_blitnoi/manifest.webmanifest")
        icon, icon_headers = get(root + "_blitnoi/app-icon.png")

    assert b'rel="manifest" href="./_blitnoi/manifest.webmanifest"' in page
    assert json.loads(manifest)["name"] == "Sales"
    assert headers["Content-Type"] == "application/manifest+json"
    # Revalidated each time, as the page: its path stays when it changes.
    assert headers["Cache-Control"] == "no-cache"
    assert icon == (app.parent / "icon.png").read_bytes()
    assert icon_headers["Content-Type"] == "image/png"
    assert icon_headers["Cache-Control"] == "no-cache"


def test_without_options_the_page_and_the_paths_are_streamlit_s(app):
    port = free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(app),
        "--server.headless", "true",
        "--server.port", str(port),
    ]  # fmt: skip
    with server(command, port):
        page, _ = get(f"http://127.0.0.1:{port}/_blitnoi/manifest.webmanifest")

    # Not a file: the app's page, as for any path the app does not have.
    assert b"<title>" in page
    assert b"manifest" not in page.split(b"</head>")[0].replace(b"modulepreload", b"")
    assert FRONTEND_INDEX.read_bytes().count(b'rel="manifest"') == 0
