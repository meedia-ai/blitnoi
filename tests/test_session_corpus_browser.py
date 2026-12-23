# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Apps of the compatibility corpus (docs/specs/session_protocol.md, C-2 and
C-3): Blitnoï's source-built frontend with the session protocol renders the
same observable page as Streamlit itself, by DOM and by screenshot, for
Streamlit's documentation examples; and an export renders the run (C-6)."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from server_utils import free_port, server

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
sync_playwright = sync_api.sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SESSION = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", ROOT / "frontend/build-session")
)
EXAMPLES = ROOT / "compat" / "corpus" / "docs" / "python" / "api-examples-source"
APPS = [
    "widget.button.py",
    "widget.slider.py",
    "widget.checkbox.py",
    "widget.selectbox.py",
    "text.markdown.py",
    "text.title.py",
    "layout.columns1.py",
    "layout.tabs1.py",
]
pytestmark = pytest.mark.skipif(
    not (SESSION / "index.html").is_file() or not EXAMPLES.is_dir(),
    reason="build the session frontend and fetch the corpus first",
)

OBSERVE = """() => {
  const texts = s => [...document.querySelectorAll(s)].map(e => e.innerText.trim());
  const main = document.querySelector('[data-testid=stMainBlockContainer]');
  return {
    title: document.title,
    texts: texts('[data-testid=stMainBlockContainer] [data-testid=stText], [data-testid=stMainBlockContainer] [data-testid=stMarkdown], [data-testid=stMainBlockContainer] [data-testid=stHeading]'),
    labels: texts('[data-testid=stWidgetLabel]'),
    buttons: texts('[data-testid=stMainBlockContainer] button'),
    inputs: [...document.querySelectorAll('[data-testid=stMainBlockContainer] input')]
      .map(e => [e.type, e.value, e.checked, e.getAttribute('aria-valuenow')]),
    tabs: texts('[role=tab]'),
    elements: main ? main.querySelectorAll('[data-testid]').length : -1,
    exceptions: texts('[data-testid=stException]'),
  };
}"""


def observe(app: Path, framework: str, shot: Path) -> dict:
    """The page of `app` served by Streamlit (the pinned dev dependency) or by
    Blitnoï."""
    port = free_port()
    options = [
        "--server.port", str(port), "--server.headless", "true",
        "--browser.gatherUsageStats", "false",
    ]  # fmt: skip
    if framework == "streamlit":
        command = [sys.executable, "-m", "streamlit", "run", str(app), *options]
    else:
        args = ["run", str(app), *options, "--blitnoi.runner.streamlitAlias", "true"]
        command = [
            sys.executable,
            "-c",
            (
                "from pathlib import Path; from blitnoi import cli; "
                f"cli._SESSION_FRONTEND_DIR = Path({str(SESSION)!r}); "
                f"cli.main({args!r})"
            ),
        ]
    with (
        server(command, port, env={**os.environ, "PYTHONPATH": str(EXAMPLES)}),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1000, "height": 1400})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_test_id("stStatusWidget")).to_be_hidden(timeout=30000)
        expect(page.get_by_test_id("stMainBlockContainer")).to_be_visible()
        # Settled: the same page twice, half a second apart, as a server
        # under load may be slow to send the run.
        observed, deadline = None, time.monotonic() + 15
        while time.monotonic() < deadline:
            page.wait_for_timeout(500)
            current = page.evaluate(OBSERVE)
            if current == observed and current["elements"] > 0:
                break
            observed = current
        page.wait_for_timeout(500)
        page.screenshot(path=str(shot), full_page=False)
        browser.close()
    return {**observed, "errors": errors}


def difference(first: Path, second: Path) -> float:
    """The share of pixels that differ by more than a little, both images
    cropped to their common size."""
    from PIL import Image, ImageChops

    a, b = Image.open(first).convert("RGB"), Image.open(second).convert("RGB")
    width, height = min(a.width, b.width), min(a.height, b.height)
    a, b = a.crop((0, 0, width, height)), b.crop((0, 0, width, height))
    diff = (
        ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 32 else 0)
    )
    changed = diff.histogram()[255]
    return changed / (width * height)


@pytest.mark.parametrize("name", APPS)
def test_the_corpus_app_renders_as_on_streamlit(tmp_path, name):
    app = EXAMPLES / name
    streamlit = observe(app, "streamlit", tmp_path / "streamlit.png")
    session = observe(app, "blitnoi", tmp_path / "session.png")
    assert session["errors"] == []
    assert session["exceptions"] == []
    # The tab names the brand (docs/specs/extensions_policy.md).
    assert session["title"] == streamlit["title"].replace("Streamlit", "Blitnoï")
    for key in ("texts", "labels", "buttons", "inputs", "tabs", "elements"):
        assert session[key] == streamlit[key], key
    # The same page, pixel for pixel but for antialiasing and the status
    # area: under two percent of pixels differ.
    share = difference(tmp_path / "streamlit.png", tmp_path / "session.png")
    assert share < 0.02, f"{share:.2%} of pixels differ"


def test_an_export_renders_the_recorded_run(tmp_path):
    """An export is one format from the recorded run (C-6, S-33)."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
st.title("Report")
st.slider("Level", 0, 10, 4)
st.dataframe({"a": [1, 2, 3], "b": ["x", "y", "z"]})
st.text("END")
""",
        encoding="utf-8",
    )
    output = tmp_path / "export.html"
    done = subprocess.run(
        [sys.executable, "-m", "blitnoi", "export", str(script), "-o", str(output),
         "--format", "html", "--browser.gatherUsageStats", "false"],
        capture_output=True, text=True, timeout=300, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1000, "height": 1400})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(output.as_uri())
        expect(page.get_by_text("END", exact=True)).to_be_visible(timeout=30000)
        expect(page.get_by_test_id("stDataFrame")).to_be_visible()
        observed = page.evaluate(OBSERVE)
        browser.close()
    assert errors == []
    assert observed["exceptions"] == []
    assert observed["texts"] == ["Report", "END"]
    assert observed["labels"] == ["Level"]
    assert observed["inputs"] == [["range", "4", False, None]]
