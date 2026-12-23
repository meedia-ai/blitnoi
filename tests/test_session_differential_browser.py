# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The source-built session frontend renders the page and reacts to the
interactions as Streamlit's patched bundle did, extensions included
(docs/specs/session_protocol.md, C-3). Observable state is compared as text
and widget values, not pixels, with session_differential_reference.json: what
the patched bundle showed, recorded on 2026-11-24 before it was removed, when
both frontends observed the same."""

import json
import os
import re
import sys
from pathlib import Path

import pytest
from server_utils import free_port, server

from blitnoi import _blitnoi

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
sync_playwright = sync_api.sync_playwright

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = Path(__file__).with_name("session_differential_reference.json")
SESSION = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", ROOT / "frontend/build-session")
)
pytestmark = pytest.mark.skipif(
    not (SESSION / "index.html").is_file(),
    reason="build the session frontend first",
)

APP = """import datetime
import blitnoi as bn
import pandas as pd
bn.set_page_config(page_title="Differential", page_icon="🧪")
bn.ext.local_storage["seen"] = "yes"
runs = bn.session_state.get("runs", 0) + 1
bn.session_state.runs = runs
bn.text(f"RUNS={runs}")
name = bn.text_input("Name", "Ada", key="name", focus=True)
bn.text(f"NAME={name}")
def assign():
    bn.session_state.name = "Bob"
bn.button("Assign Bob", on_click=assign)
n = bn.number_input("Count", 0, 10, 3)
s = bn.slider("Level", 0, 100, 50)
c = bn.checkbox("Agree")
t = bn.toggle("Dark")
r = bn.radio("Choice", ["a", "b", "c"])
sel = bn.selectbox("Pick", ["x", "y", "z"])
ms = bn.multiselect("Many", ["p", "q", "r"], ["p"])
ta = bn.text_area("Notes", "n")
d = bn.date_input("Day", datetime.date(2026, 10, 5))
tm = bn.time_input("At", datetime.time(10, 30))
cp = bn.color_picker("Color", "#112233")
bn.text(f"VALUES={[n, s, c, t, r, sel, ms, ta, str(d), str(tm), cp]}")
with bn.form("f"):
    age = bn.text_input("Age", required=True)
    if bn.form_submit_button("Save"):
        bn.text(f"AGE={age}")
    if bn.form_submit_button("Cancel", skip_validation=True):
        bn.text("CANCELLED")
frame = pd.DataFrame({"Car": ["A", "A", "B"], "Notes": ["one", "two", "three"],
                      "Price": [1, 2, 3]})
bn.table(frame.set_index(["Car", "Notes"]), sparsify=True)
bn.dataframe(frame, column_config={"Car": bn.column_config.TextColumn(
    tooltip_field="Notes")}, hide_index=True)
bn.metric("Metric", runs)
@bn.fragment
def counter():
    bn.session_state.frag = bn.session_state.get("frag", 0) + 1
    bn.button("Frag")
    bn.text(f"FRAG={bn.session_state.frag}")
counter()
if bn.button("Toast"):
    bn.toast("Toasted!")
bn.file_uploader("Files", accept_multiple_files=True)
bn.text("END")
"""

FR_PO = r"""
msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\n"

msgctxt "blitnoi"
msgid "Upload"
msgstr "Téléverser"
"""

OBSERVE = """() => {
  const texts = selector => [...document.querySelectorAll(selector)].map(e => e.innerText.trim());
  const value = label => { const e = document.querySelector(`[aria-label="${label}"]`);
    return e ? (e.value ?? e.getAttribute("aria-valuenow") ?? e.getAttribute("aria-checked")) : null; };
  const checked = label => [...document.querySelectorAll("input[type=checkbox]")]
    .find(e => e.closest("[data-testid]")?.innerText.includes(label))?.checked ?? null;
  return {
    title: document.title,
    texts: texts("[data-testid=stText]"),
    metric: texts("[data-testid=stMetricValue]"),
    alerts: texts("[role=alert]"),
    toasts: texts("[data-testid=stToast]"),
    table: texts("[data-testid=stTable]"),
    sparse: [...document.querySelectorAll('[data-testid=stTable] th[scope="row"].level0')]
      .map(cell => getComputedStyle(cell).color === "rgba(0, 0, 0, 0)"),
    labels: texts("[data-testid=stWidgetLabel]"),
    uploader: texts("[data-testid=stFileUploader]"),
    name: value("Name"), count: value("Count"), level: value("Level"),
    agree: checked("Agree"), dark: checked("Dark"),
    notes: value("Notes"), day: value("Day"), at: value("At"),
    radio: [...document.querySelectorAll("input[type=radio]")].map(e => e.checked),
    chips: texts("[data-testid=stMultiSelect] span[title]"),
    focused: document.activeElement?.getAttribute("aria-label") ?? null,
    seen: Object.entries(localStorage).filter(([k]) => k.includes("seen")).map(([, v]) => v),
  };
}"""


def observe(frontend, tmp_path):
    folder = tmp_path / "app"
    folder.mkdir()
    script = folder / "app.py"
    script.write_text(APP, encoding="utf-8")
    messages = folder / "locales" / "fr" / "LC_MESSAGES"
    messages.mkdir(parents=True)
    (messages / "messages.po").write_text(FR_PO, encoding="utf-8")
    port = free_port()
    args = [
        "run",
        str(script),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
        "--blitnoi.i18n.translateBuiltins",
        "true",
        "--blitnoi.i18n.locales",
        "fr",
    ]
    command = [
        sys.executable,
        "-c",
        (
            f"from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(frontend)!r}); cli.main({args!r})"
        ),
    ]
    steps = []
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(locale="fr-FR")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("END", exact=True)).to_be_visible(timeout=20000)
        # Browser storage reports back and asks for a rerun: wait for it.
        expect(page.get_by_text("RUNS=2", exact=True)).to_be_visible()
        settle(page)
        steps.append(page.evaluate(OBSERVE))
        # A value typed, then an assignment from the server over a later edit.
        page.get_by_label("Name").fill("Grace")
        page.keyboard.press("Enter")
        expect(page.get_by_text("NAME=Grace", exact=True)).to_be_visible()
        page.get_by_label("Name").fill("Carl")
        page.get_by_role("button", name="Assign Bob", exact=True).click()
        expect(page.get_by_text("NAME=Bob", exact=True)).to_be_visible()
        expect(page.get_by_label("Name")).to_have_value("Bob")
        # Widgets of every kind.
        page.get_by_role("slider").focus()
        page.keyboard.press("ArrowRight")
        expect(page.get_by_role("slider")).to_have_value("51")
        # Each click is a rerun of its own: the session frontend sends a
        # change at once. Waiting for each result keeps the run count fixed.
        page.get_by_text("Agree").click()
        expect(
            page.get_by_text("VALUES=[3, 51, True, False, 'a'", exact=False)
        ).to_be_visible()
        page.get_by_text("Dark").click()
        expect(
            page.get_by_text("VALUES=[3, 51, True, True, 'a'", exact=False)
        ).to_be_visible()
        page.get_by_text("b", exact=True).click()
        expect(
            page.get_by_text("VALUES=[3, 51, True, True, 'b'", exact=False)
        ).to_be_visible()
        page.get_by_label("Count").fill("7")
        page.keyboard.press("Enter")
        expect(
            page.get_by_text("VALUES=[7, 51, True, True, 'b'", exact=False)
        ).to_be_visible()
        # A required field refused empty, then accepted (7165), and a fragment
        # rerun that leaves the page's run count alone.
        page.get_by_role("button", name="Save", exact=True).click()
        alert = page.locator('[role="alert"]', has_text="This field is required.")
        expect(alert).to_be_visible()
        expect(page.get_by_label("Age")).to_have_attribute("aria-invalid", "true")
        # A skip_validation button submits it empty all the same.
        page.get_by_role("button", name="Cancel", exact=True).click()
        expect(page.get_by_text("CANCELLED", exact=True)).to_be_visible()
        page.get_by_label("Age").fill("36")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_text("AGE=36", exact=True)).to_be_visible()
        # The fragment reruns alone: its counter moves, the page's does not.
        frag = int(page.get_by_text(re.compile(r"^FRAG=\d+$")).inner_text()[5:])
        runs_before = page.get_by_text(re_runs()).inner_text()
        page.get_by_role("button", name="Frag", exact=True).click()
        expect(page.get_by_text(f"FRAG={frag + 1}", exact=True)).to_be_visible()
        expect(page.get_by_text(runs_before, exact=True)).to_be_visible()
        page.get_by_role("button", name="Toast", exact=True).click()
        expect(page.get_by_test_id("stToast")).to_contain_text("Toasted!")
        settle(page)
        runs = page.get_by_text(re_runs(), exact=False).inner_text()
        steps.append({**page.evaluate(OBSERVE), "runs": runs})
        # The main menu names Blitnoï (brand); the grid shows its rows (7564).
        page.get_by_test_id("stMainMenuButton").click()
        menu = page.get_by_test_id("stMainMenuPopover")
        expect(menu).to_contain_text("Made with")
        made = menu.inner_text()
        page.keyboard.press("Escape")
        grid = page.get_by_test_id("stDataFrame")
        grid.click(position={"x": 60, "y": 60})
        rows = grid.locator("table")
        expect(rows).to_contain_text("three")
        steps.append({"menu": made, "grid": rows.inner_text(), "errors": errors})
        browser.close()
    return steps


def settle(page):
    """Observe a page between runs, with its widgets mounted."""
    expect(page.get_by_test_id("stStatusWidget")).to_be_hidden()
    expect(page.get_by_label("Name")).to_be_visible()
    page.wait_for_timeout(250)


def re_runs():
    return re.compile(r"^RUNS=\d+$")


def test_the_page_renders_and_behaves_as_the_patched_bundle_did(tmp_path):
    session = observe(SESSION, tmp_path)
    reference = json.loads(
        REFERENCE.read_text(encoding="utf-8").replace("{version}", _blitnoi.__version__)
    )
    assert session[-1]["errors"] == []
    for step, (before, after) in enumerate(zip(reference, session, strict=True)):
        assert after == before, f"step {step}"
    # pylint: disable-next=unbalanced-tuple-unpacking
    first, final, extras = session
    assert first["title"] == "Differential"
    assert first["focused"] == "Name", "focus= puts the keyboard in the field (3899)"
    assert first["seen"], "browser storage (5105)"
    assert "yes" in first["seen"][0], "browser storage (5105)"
    assert any("Téléverser" in text for text in first["uploader"]), "texts (1353)"
    assert any("required" in label for label in first["labels"]), "marker (7165)"
    assert first["sparse"] == [False, True, False], "repeated label hidden (5370)"
    assert final["runs"] == "RUNS=12", "ten reruns; the fragment reran alone"
    assert final["metric"] == ["12"]
    assert "Toasted!" in " ".join(final["toasts"])
    assert f"Made with Blitnoï v{_blitnoi.__version__}" in extras["menu"]
    assert "Streamlit" not in extras["menu"]
