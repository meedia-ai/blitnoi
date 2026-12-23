# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The table of Streamlit's built-in texts that the patched frontend shows
(docs/specs/speci_issue_1353.md, FR-21, step 5 of section 7.3): made once a
run's callbacks have run, from the catalogs' entries in the context
"blitnoi", sent with every run while it translates, and taken back with
`{}`."""

import json
import re
from pathlib import Path

import pytest

from blitnoi import _blitnoi, _i18n
from blitnoi.testing.v1 import AppTest
from blitnoi.testing.v1.util import patch_config_options

ROOT = Path(__file__).resolve().parents[1]
FR_PO = r"""
msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\n"

msgid "Hello"
msgstr "Bonjour"

msgctxt "blitnoi"
msgid "Rerun"
msgstr "Relancer"

msgctxt "blitnoi"
msgid "{size} per file"
msgstr "{size} par fichier"

msgctxt "blitnoi"
msgid "Upload"
msgstr ""
"""
FRENCH = {"Rerun": "Relancer", "{size} per file": "{size} par fichier"}
SCRIPT = """\
import blitnoi as bn

i18n = bn.ext.i18n
bn.button("French", on_click=i18n.set_locale, args=("fr",))
bn.button("English", on_click=i18n.set_locale, args=("en",))
bn.write(i18n.gettext("Hello"))
"""
BUILTINS = {"blitnoi.i18n.translateBuiltins": True}


@pytest.fixture(autouse=True)
def fresh_catalogs():
    _i18n.catalogs.clear()
    yield
    _i18n.catalogs.clear()


@pytest.fixture
def sent(monkeypatch):
    tables = []
    monkeypatch.setattr(
        _blitnoi, "set_builtin_texts", lambda texts: tables.append(json.loads(texts))
    )
    return tables


def app(folder: Path, locale: str) -> AppTest:
    messages = folder / "locales" / "fr" / "LC_MESSAGES"
    messages.mkdir(parents=True)
    (messages / "messages.po").write_text(FR_PO, encoding="utf-8")
    (folder / "app.py").write_text(SCRIPT, encoding="utf-8")
    at = AppTest.from_file(str(folder / "app.py"), default_timeout=30)
    at.context = {"locale": locale}
    return at


def test_without_the_option_no_table_goes(tmp_path, sent):
    at = app(tmp_path, "fr-FR").run()

    assert at.markdown[0].value == "Bonjour"
    assert sent == []


def test_a_french_session_gets_its_texts_with_every_run(tmp_path, sent):
    with patch_config_options(BUILTINS):
        at = app(tmp_path, "fr-FR").run()
        at.run()

    # Only the context "blitnoi", and only what is translated.
    assert sent == [FRENCH, FRENCH]


def test_the_language_a_callback_chooses_applies_to_its_run(tmp_path, sent):
    with patch_config_options(BUILTINS):
        at = app(tmp_path, "en-US").run()
        assert sent == []

        at.button[0].click().run()
        assert sent == [FRENCH]

        # Back to English: the browser gets its English texts back, once.
        at.button[1].click().run()
        at.run()

    assert sent == [FRENCH, {}]


def test_the_language_the_script_chooses_applies_to_its_run(tmp_path, sent):
    with patch_config_options(BUILTINS):
        at = app(tmp_path, "en-US")
        (tmp_path / "app.py").write_text(
            "import blitnoi as bn\n"
            "bn.ext.i18n.set_locale('fr')\n"
            "bn.write(bn.ext.i18n.gettext('Hello'))\n",
            encoding="utf-8",
        )
        at = AppTest.from_file(str(tmp_path / "app.py"), default_timeout=30)
        at.context = {"locale": "en-US"}
        at.run()
        # The run's start sent nothing in English; the script's choice sent
        # the French texts at once, in the same run.
        assert sent == [FRENCH]
        assert at.markdown[0].value == "Bonjour"

        # The next run sends them at its start; the same choice again sends
        # nothing more.
        at.run()

    assert sent == [FRENCH, FRENCH]


def test_the_frontend_looks_up_texts_the_template_names():
    # What the frontend's source patches look up (1353), with the names the
    # brand gives some of them (docs/specs/extensions_policy.md, P-4).
    pot = (ROOT / "docs" / "i18n" / "blitnoi-builtins.pot").read_text(encoding="utf-8")
    names = set(re.findall(r'^msgid "(.+)"$', pot, re.MULTILINE))
    added = "\n".join(
        line[1:]
        for patch in sorted((ROOT / "frontend" / "patches").glob("*.patch"))
        for line in patch.read_text(encoding="utf-8").splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )
    looked_up = {
        match[1] for match in re.findall(r"\btranslate\(\s*([\"`])([^\"`$]+?)\1", added)
    }

    assert len(looked_up) > 50
    assert "Made with Blitnoï v{version}" in looked_up
    assert looked_up <= names, looked_up - names
