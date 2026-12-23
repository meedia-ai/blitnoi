# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The dropdown and the options of st.multiselect in the session's language
(docs/specs/speci_issue_1353.md, FR-21): "Select all", "Select {n} matches"
and the name of an option's remove button, which a production app read in English
under the session protocol."""

import os
import sys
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
pytestmark = pytest.mark.skipif(
    not (SESSION / "index.html").is_file(),
    reason="build the session frontend first",
)

APP = """import blitnoi as bn
bn.multiselect("Days", ["Monday", "Tuesday", "Wednesday"], default=["Monday"])
bn.text("end")
"""
FR_PO = r"""
msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\n"

msgctxt "blitnoi"
msgid "Select all"
msgstr "Tout sélectionner"

msgctxt "blitnoi"
msgid "Select {n} matches"
msgstr "Sélectionner les {n} résultats"

msgctxt "blitnoi"
msgid "Remove {name}"
msgstr "Retirer {name}"
"""


def test_the_multiselect_speaks_the_session_s_language(tmp_path):
    script = tmp_path / "app.py"
    script.write_text(APP, encoding="utf-8")
    messages = tmp_path / "locales" / "fr" / "LC_MESSAGES"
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
    ]
    command = [
        sys.executable,
        "-c",
        (
            f"from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(SESSION)!r}); cli.main({args!r})"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_context(locale="fr-FR").new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("end", exact=True)).to_be_visible(timeout=20000)
        expect(page.get_by_role("button", name="Retirer Monday")).to_be_attached()
        page.get_by_test_id("stMultiSelect").get_by_role("combobox").click()
        expect(page.get_by_role("option", name="Tout sélectionner")).to_be_visible()
        page.keyboard.type("day")
        expect(
            page.get_by_role("option", name="Sélectionner les 2 résultats")
        ).to_be_visible()
        browser.close()
    assert errors == []


SWITCH_APP = """import blitnoi as bn
bn.button("Deutsch", on_click=bn.ext.i18n.set_locale, args=("de",))
bn.multiselect("Days", ["Monday", "Tuesday", "Wednesday"])
bn.text(f"locale={bn.ext.i18n.locale}")
"""
DE_PO = r"""
msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\n"

msgctxt "blitnoi"
msgid "Select all"
msgstr "Alle auswählen"
"""


def test_the_dropdown_follows_a_change_of_language(tmp_path):
    # A production app's defect: "Select all" is computed in a useMemo, which the
    # multiselect, whose element did not change, kept in the first language.
    script = tmp_path / "app.py"
    script.write_text(SWITCH_APP, encoding="utf-8")
    for locale, po in (("fr", FR_PO), ("de", DE_PO)):
        messages = tmp_path / "locales" / locale / "LC_MESSAGES"
        messages.mkdir(parents=True)
        (messages / "messages.po").write_text(po, encoding="utf-8")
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
    ]
    command = [
        sys.executable,
        "-c",
        (
            f"from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(SESSION)!r}); cli.main({args!r})"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_context(locale="fr-FR").new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("locale=fr", exact=False)).to_be_visible(timeout=20000)
        combobox = page.get_by_test_id("stMultiSelect").get_by_role("combobox")
        combobox.click()
        expect(page.get_by_role("option", name="Tout sélectionner")).to_be_visible()
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Deutsch").click()
        expect(page.get_by_text("locale=de", exact=False)).to_be_visible()
        combobox.click()
        expect(page.get_by_role("option", name="Alle auswählen")).to_be_visible()
        expect(page.get_by_role("option", name="Tout sélectionner")).to_have_count(0)
        browser.close()
