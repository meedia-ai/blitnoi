# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The page's metadata, a Blitnoï extension (docs/specs/speci_issue_7648.md):
the `blitnoi.meta.*` options, the elements of the head and the title they give
the page, and the preview image the server serves."""

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

import pytest
from server_utils import free_port, server
from test_manifest import png
from test_margins_served import FRONTEND_INDEX, served_page

import blitnoi as bn
from blitnoi import _config, _page_meta
from blitnoi.errors import StreamlitAPIException

URL = "https://apps.example.org/sales"


@pytest.fixture(autouse=True)
def config():
    yield
    _config._reset()


@pytest.fixture
def app(tmp_path: Path) -> Path:
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as bn\nbn.text('hi')\n", encoding="utf-8")
    (tmp_path / "preview.png").write_bytes(png(120, 63))
    return script


def set_options(**options):
    lines = "".join(f"{key} = {json.dumps(value)}\n" for key, value in options.items())
    _config._update_config_with_toml(f"[blitnoi.meta]\n{lines}", "c")


def test_without_options_the_page_keeps_its_own(app):
    assert _page_meta.configured(app) is None
    assert _page_meta.page_parts(app) == (None, [], None)


def test_the_head_carries_the_description_and_the_previews(app):
    set_options(
        title="Sales & margins",
        description='Weekly "sales", by region',
        url=URL,
        image="preview.png",
        siteName="Example",
        author="Finance",
        robots="noindex",
    )

    head, files, title = _page_meta.page_parts(app)

    assert title == "Sales &amp; margins"
    assert files == [
        ("_blitnoi/preview.png", (app.parent / "preview.png").read_bytes())
    ]
    image = f"{URL}/_blitnoi/preview.png"
    assert head == "".join(
        [
            (
                '<meta data-blitnoi-meta name="description" '
                'content="Weekly &quot;sales&quot;, by region">'
            ),
            '<meta data-blitnoi-meta name="author" content="Finance">',
            '<meta data-blitnoi-meta name="robots" content="noindex">',
            '<meta data-blitnoi-meta property="og:type" content="website">',
            '<meta data-blitnoi-meta property="og:title" content="Sales &amp; margins">',
            (
                '<meta data-blitnoi-meta property="og:description" '
                'content="Weekly &quot;sales&quot;, by region">'
            ),
            f'<meta data-blitnoi-meta property="og:url" content="{URL}">',
            '<meta data-blitnoi-meta property="og:site_name" content="Example">',
            f'<meta data-blitnoi-meta property="og:image" content="{image}">',
            '<meta data-blitnoi-meta name="twitter:card" content="summary_large_image">',
            '<meta data-blitnoi-meta name="twitter:title" content="Sales &amp; margins">',
            (
                '<meta data-blitnoi-meta name="twitter:description" '
                'content="Weekly &quot;sales&quot;, by region">'
            ),
            f'<meta data-blitnoi-meta name="twitter:image" content="{image}">',
            f'<link data-blitnoi-meta rel="canonical" href="{URL}">',
        ]
    )
    assert "<script" not in head


def test_one_option_gives_only_its_elements(app):
    set_options(robots="noindex, nofollow")

    head, files, title = _page_meta.page_parts(app)

    assert title is None
    assert files == []
    assert '<meta data-blitnoi-meta name="robots" content="noindex, nofollow">' in head
    assert "og:title" not in head
    assert '<meta data-blitnoi-meta name="twitter:card" content="summary">' in head


def test_an_image_address_needs_no_public_address(app):
    set_options(image="https://cdn.example.org/preview.jpg")

    head, files, _ = _page_meta.page_parts(app)

    assert files == []
    assert 'property="og:image" content="https://cdn.example.org/preview.jpg"' in head


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (
            {"url": "apps.example.org"},
            (
                "Config 'blitnoi.meta.url' expects the app's public address, "
                "starting with https:// or http://. Current value: apps.example.org"
            ),
        ),
        (
            {"image": "preview.png"},
            (
                "Config 'blitnoi.meta.image' names a file, which needs "
                "'blitnoi.meta.url': link previews fetch the image by its full "
                "address."
            ),
        ),
        (
            {"url": URL, "image": "preview.svg"},
            (
                "Config 'blitnoi.meta.image' expects a PNG, JPEG, WebP or GIF "
                "image, or its address. Current value: preview.svg"
            ),
        ),
    ],
)
def test_a_wrong_option_stops_the_server(app, options, message):
    set_options(**options)

    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        _page_meta.configured(app)


def test_a_missing_image_stops_the_server(app):
    set_options(url=URL, image="missing.png")

    with pytest.raises(ValueError, match="no file at"):
        _page_meta.configured(app)


def test_a_script_cannot_set_the_options():
    with pytest.raises(StreamlitAPIException) as info:
        bn.set_option("blitnoi.meta.description", "x")

    assert info.value.error_id == "config-option-not-scriptable"


def test_the_served_page_reads_as_the_app(app, tmp_path):
    page = served_page(
        tmp_path,
        {
            "STREAMLIT_BLITNOI_META_TITLE": "Sales",
            "STREAMLIT_BLITNOI_META_DESCRIPTION": "Weekly sales",
            "STREAMLIT_BLITNOI_META_URL": URL,
        },
    )

    start = page.index(b"<meta data-blitnoi-meta")
    end = page.index(b"</head>")
    assert b"<script" not in page[start:end]
    # But for its title and the elements added, the page is the bundle's.
    assert page[:start] + page[end:] == FRONTEND_INDEX.read_bytes().replace(
        b"<title>Blitno\xc3\xaf</title>", b"<title>Sales</title>"
    )


def test_the_server_serves_the_preview(app):
    port = free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(app),
        "--server.headless", "true",
        "--server.port", str(port),
    ]  # fmt: skip
    env = {
        **os.environ,
        "STREAMLIT_BLITNOI_META_URL": URL,
        "STREAMLIT_BLITNOI_META_IMAGE": "preview.png",
    }
    preview = f"http://127.0.0.1:{port}/_blitnoi/preview.png"
    with server(command, port, env=env), urllib.request.urlopen(preview) as r:
        image, headers = r.read(), r.headers

    assert image == (app.parent / "preview.png").read_bytes()
    assert headers["Content-Type"] == "image/png"
    assert headers["Cache-Control"] == "no-cache"
