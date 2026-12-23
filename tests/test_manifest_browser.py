# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The web app manifest as Chrome reads it (docs/specs/speci_issue_16157.md,
section 8): the page links to it, Chrome parses it without errors, and finds
nothing that keeps the app from being installed."""

import json

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_manifest import png  # noqa: E402
from test_margins_browser import browser, open_app  # noqa: E402, F401

SCRIPT = "import blitnoi as bn\nbn.text('first')\n"


def test_chrome_reads_the_manifest(open_app, tmp_path):  # noqa: F811 (test_margins_browser.open_app)
    (tmp_path / "icon.png").write_bytes(png(512, 512))
    page = open_app(
        SCRIPT,
        env={
            "STREAMLIT_BLITNOI_MANIFEST_NAME": "Sales dashboard",
            "STREAMLIT_BLITNOI_MANIFEST_SHORT_NAME": "Sales",
            "STREAMLIT_BLITNOI_MANIFEST_ICON": "icon.png",
            "STREAMLIT_BLITNOI_MANIFEST_THEME_COLOR": "#0e1117",
        },
    )
    cdp = page.context.new_cdp_session(page)

    manifest = cdp.send("Page.getAppManifest")
    installability = cdp.send("Page.getInstallabilityErrors")

    assert manifest["url"].endswith("/_blitnoi/manifest.webmanifest")
    assert manifest["errors"] == []
    parsed = json.loads(manifest["data"])
    assert parsed["name"] == "Sales dashboard"
    assert parsed["short_name"] == "Sales"
    # Nothing keeps the app from being installed: 127.0.0.1 is a secure
    # context, as HTTPS is.
    assert installability["installabilityErrors"] == []
    # The page's theme color, which the browser's frame takes.
    assert (
        page.evaluate("document.querySelector('meta[name=theme-color]').content")
        == "#0e1117"
    )


def test_without_options_chrome_finds_no_manifest(open_app):  # noqa: F811
    page = open_app(SCRIPT)
    cdp = page.context.new_cdp_session(page)

    assert cdp.send("Page.getAppManifest")["url"] == ""
