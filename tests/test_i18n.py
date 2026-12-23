# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Internationalization of apps, bn.ext.i18n (docs/specs/speci_issue_1353.md,
steps 1 to 3): catalogs, the session's locale, translation, plurals, the
cache rule, AppTest and the options."""

import contextlib
import struct
import textwrap
import time
import types

import pytest

import blitnoi as bn
from blitnoi import _caching, _config, _i18n
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest
from blitnoi.testing.v1.util import patch_config_options

FR_PO = r"""
msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\n"
"Plural-Forms: nplurals=2; plural=(n > 1);\n"

msgid "Sales dashboard"
msgstr "Tableau de bord des ventes"

msgid "Hello, {name}"
msgstr "Bonjour, {name}"

msgctxt "region"
msgid "north"
msgstr "nord"

msgid "{n} file uploaded"
msgid_plural "{n} files uploaded"
msgstr[0] "{n} fichier téléversé"
msgstr[1] "{n} fichiers téléversés"

msgid "A long "
"message"
msgstr "Un long "
"message"

#, fuzzy
msgid "Draft"
msgstr "Brouillon"

msgid "Untranslated"
msgstr ""
"""

PL_PO = r"""
msgid ""
msgstr "Plural-Forms: nplurals=3; plural=(n==1 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2);\n"

msgid "{n} file"
msgid_plural "{n} files"
msgstr[0] "{n} plik"
msgstr[1] "{n} pliki"
msgstr[2] "{n} plików"
"""


def write_catalog(folder, locale, text, domain="messages"):
    path = folder / "locales" / locale / "LC_MESSAGES" / f"{domain}.po"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return path


def write_mo(path, messages):
    """A .mo file of `messages`, keyed by msgid, as msgfmt writes it."""
    keys = sorted(messages)
    ids = b"".join(key.encode() + b"\0" for key in keys)
    strs = b"".join(messages[key].encode() + b"\0" for key in keys)
    start = 7 * 4 + 16 * len(keys)
    offsets, position = [], 0
    for key in keys:
        offsets += [len(key.encode()), start + position]
        position += len(key.encode()) + 1
    string_offsets, position = [], 0
    for key in keys:
        string_offsets += [len(messages[key].encode()), start + len(ids) + position]
        position += len(messages[key].encode()) + 1
    header = struct.pack(
        "Iiiiiii", 0x950412DE, 0, len(keys), 7 * 4, 7 * 4 + 8 * len(keys), 0, 0
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        header
        + struct.pack(f"{2 * len(keys)}i", *offsets)
        + struct.pack(f"{2 * len(keys)}i", *string_offsets)
        + ids
        + strs
    )


@pytest.fixture(autouse=True)
def fresh_catalogs():
    _i18n.catalogs.clear()
    _i18n._warned.clear()
    _caching._LOCALE_DEPENDENT.clear()
    bn.cache_data.clear()
    yield
    _i18n.catalogs.clear()


@pytest.fixture
def app(tmp_path):
    write_catalog(tmp_path, "fr", FR_PO)
    write_catalog(
        tmp_path, "de", 'msgid "Sales dashboard"\nmsgstr "Verkaufsübersicht"\n'
    )

    with contextlib.ExitStack() as options_held:

        def app(body, *, locale=None, **options):
            """Runs `body` as the app, in a browser set to `locale`, with the
            blitnoi.i18n options given, which hold until the test ends."""
            if options:
                options_held.enter_context(
                    patch_config_options(
                        {
                            f"blitnoi.i18n.{name}": value
                            for name, value in options.items()
                        }
                    )
                )
            script = tmp_path / "app.py"
            script.write_text(
                "import blitnoi as bn\n_ = bn.ext.i18n.gettext\n" + body,
                encoding="utf-8",
            )
            at = AppTest.from_file(str(script))
            at.context = {"locale": locale}
            return at.run()

        yield app


def texts(at):
    return [element.value for element in at.text]


# Catalogs and lookup.


def test_a_po_catalog_translates(app):
    at = app(
        "bn.text(_('Sales dashboard'))\n"
        "bn.text(_('Hello, {name}', name='Ada'))\n"
        "bn.text(bn.ext.i18n.pgettext('region', 'north'))\n"
        "bn.text(_('A long message'))\n"
        "bn.text(_('Draft'))\n"
        "bn.text(_('Untranslated'))\n"
        "bn.text(_('Braces {kept}'))",
        locale="fr-FR",
    )

    assert texts(at) == [
        "Tableau de bord des ventes",
        "Bonjour, Ada",
        "nord",
        "Un long message",
        "Draft",
        "Untranslated",
        "Braces {kept}",
    ]


def test_plurals_follow_the_catalog_s_rule(app):
    at = app(
        "for n in (0, 1, 2):\n"
        "    bn.text(bn.ext.i18n.ngettext('{n} file uploaded', '{n} files uploaded', n))",
        locale="fr",
    )

    assert texts(at) == [
        "0 fichier téléversé",
        "1 fichier téléversé",
        "2 fichiers téléversés",
    ]


def test_polish_has_its_three_forms(app, tmp_path):
    write_catalog(tmp_path, "pl", PL_PO)

    at = app(
        "for n in (1, 2, 5, 22):\n"
        "    bn.text(bn.ext.i18n.ngettext('{n} file', '{n} files', n))",
        locale="pl-PL",
    )

    assert texts(at) == ["1 plik", "2 pliki", "5 plików", "22 pliki"]


def test_the_source_follows_the_default_locale_s_plural_rule(app):
    at = app(
        "for n in (1, 2):\n    bn.text(bn.ext.i18n.ngettext('{n} day', '{n} days', n))",
        locale="en",
    )

    assert texts(at) == ["1 day", "2 days"]


def test_an_mo_catalog_translates(tmp_path):
    write_mo(
        tmp_path / "locales" / "de" / "LC_MESSAGES" / "messages.mo",
        {"": "Content-Type: text/plain; charset=UTF-8\n", "Hello": "Hallo"},
    )
    script = tmp_path / "app.py"
    script.write_text(
        "import blitnoi as bn\nbn.text(bn.ext.i18n.gettext('Hello'))", encoding="utf-8"
    )
    at = AppTest.from_file(str(script))
    at.context = {"locale": "de-AT"}

    assert texts(at.run()) == ["Hallo"]


def test_dict_translations_add_to_the_catalogs(app):
    at = app(
        "bn.ext.i18n.add_translations('fr', {\n"
        "    'Sales dashboard': 'Tableau des ventes',\n"
        "    ('region', 'south'): 'sud',\n"
        "    '{n} order': ('{n} commande', '{n} commandes', '{n} commandes'),\n"
        "})\n"
        "bn.text(_('Sales dashboard'))\n"
        "bn.text(bn.ext.i18n.pgettext('region', 'south'))\n"
        "bn.text(bn.ext.i18n.ngettext('{n} order', '{n} orders', 3))",
        locale="fr",
    )

    assert texts(at) == ["Tableau des ventes", "sud", "3 commandes"]


def test_a_changed_catalog_is_read_again(app, tmp_path):
    at = app("bn.text(_('Sales dashboard'))", locale="de")
    assert texts(at) == ["Verkaufsübersicht"]

    write_catalog(tmp_path, "de", 'msgid "Sales dashboard"\nmsgstr "Umsätze"\n')
    _i18n.catalogs._checked = 0.0

    assert texts(at.run()) == ["Umsätze"]


# Resolution (AC-2, AC-3).


@pytest.mark.parametrize(
    ("browser", "expected", "text"),
    [
        ("fr-CA", "fr-CA", "Tableau de bord des ventes"),
        ("es-ES", "en", "Sales dashboard"),
    ],
)
def test_the_browser_s_locale_is_negotiated(app, browser, expected, text):
    at = app(
        "bn.text(bn.ext.i18n.locale)\nbn.text(_('Sales dashboard'))", locale=browser
    )

    assert texts(at) == [expected, text]


def test_accept_language_comes_next_by_weight(tmp_path, monkeypatch):
    write_catalog(tmp_path, "fr", FR_PO)
    write_catalog(tmp_path, "de", 'msgid "Hello"\nmsgstr "Hallo"\n')
    session = types.SimpleNamespace(
        session_state=types.SimpleNamespace(),
        context_info=("", 0, "es-ES", "", False, ""),
        client_headers=[("Accept-Language", "es-ES, fr;q=0.5, de;q=0.8")],
        main_script_path=str(tmp_path / "app.py"),
    )
    monkeypatch.setattr(_i18n, "current", lambda: session)

    assert _i18n.resolve().locale == "de"
    assert _i18n.translate(None, "Hello") == "Hallo"


def test_a_regional_catalog_falls_back_to_its_language(app, tmp_path):
    write_catalog(tmp_path, "fr-CA", 'msgid "Hello, {name}"\nmsgstr "Allô, {name}"\n')

    at = app(
        "bn.text(_('Hello, {name}', name='Ada'))\nbn.text(_('Sales dashboard'))\n"
        "bn.text(_('Nowhere'))",
        locale="fr-CA",
    )

    assert texts(at) == ["Allô, Ada", "Tableau de bord des ventes", "Nowhere"]


def test_available_locales(app):
    at = app("bn.text(', '.join(bn.ext.i18n.available_locales))")
    assert texts(at) == ["de, en, fr"]

    at = app("bn.text(', '.join(bn.ext.i18n.available_locales))", locales=["fr", "en"])
    assert texts(at) == ["fr, en"]


# Switching and the query parameter (AC-5, AC-6).


def test_set_locale_lasts_for_the_session(app):
    at = app(
        "if bn.button('fr'):\n    bn.ext.i18n.set_locale('fr')\n"
        "bn.text(bn.ext.i18n.locale)\nbn.text(bn.context.locale or '')",
        locale="de",
    )
    assert texts(at) == ["de", "de"]

    at.button[0].click().run()
    assert texts(at) == ["fr", "de"]
    assert texts(at.run()) == ["fr", "de"]
    assert "_blitnoi_i18n_locale" not in at.session_state


def test_the_query_parameter_carries_the_locale(app):
    at = app(
        "bn.text(bn.ext.i18n.locale)\n"
        "if bn.button('fr'):\n    bn.ext.i18n.set_locale('fr')\n",
        locale="en",
        queryParam="lang",
    )
    at.query_params["lang"] = "de"
    assert texts(at.run()) == ["de"]

    at.button[0].click().run()
    assert at.query_params["lang"] == "fr"

    for ignored in ("zz", "%%"):
        at = app("bn.text(bn.ext.i18n.locale)", locale="en", queryParam="lang")
        at.query_params["lang"] = ignored
        assert texts(at.run()) == ["en"]
        assert not at.exception


# Caching (AC-7).


def test_cached_translations_do_not_leak_across_locales(app):
    body = (
        "@bn.cache_data\ndef title():\n    return _('Sales dashboard')\n"
        "@bn.cache_data\ndef total():\n    return 42\n"
        "bn.text(title())\nbn.text(str(total()))"
    )

    french = app(body, locale="fr")
    german = app(body, locale="de")
    again = app(body, locale="fr")

    assert texts(french) == ["Tableau de bord des ventes", "42"]
    assert texts(german) == ["Verkaufsübersicht", "42"]
    assert texts(again) == ["Tableau de bord des ventes", "42"]
    # Only the function that translates keys its entries by locale.
    assert len(_caching._LOCALE_DEPENDENT) == 1


def test_background_refreshes_keep_the_viewers_locale(app):
    # The refresh runs on a thread with no session: it computes for the
    # locale of the call that found the value stale, whose key it writes.
    body = (
        "@bn.cache_data(ttl=1, refresh_mode='background')\n"
        "def title():\n    return _('Sales dashboard')\n"
        "bn.text(title())"
    )

    assert texts(app(body, locale="fr")) == ["Tableau de bord des ventes"]
    time.sleep(1.1)
    # Stale: served, and computed again in the background.
    assert texts(app(body, locale="fr")) == ["Tableau de bord des ventes"]
    time.sleep(0.3)
    assert texts(app(body, locale="fr")) == ["Tableau de bord des ventes"]


def test_cached_async_translations_do_not_leak_across_locales(app):
    body = (
        "import asyncio\n"
        "@bn.cache_data\nasync def title():\n    return _('Sales dashboard')\n"
        "@bn.cache_data\nasync def total():\n    return 42\n"
        "async def main():\n"
        "    bn.text(await title())\n"
        "    bn.text(str(await total()))\n"
        "asyncio.run(main())"
    )

    french = app(body, locale="fr")
    german = app(body, locale="de")
    again = app(body, locale="fr")

    assert texts(french) == ["Tableau de bord des ventes", "42"]
    assert texts(german) == ["Verkaufsübersicht", "42"]
    assert texts(again) == ["Tableau de bord des ventes", "42"]
    assert len(_caching._LOCALE_DEPENDENT) == 1


# Errors (AC-12).


@pytest.mark.parametrize(
    ("call", "message", "error_id"),
    [
        (
            "bn.ext.i18n.set_locale(3)",
            "`locale` must be a string or None, not int.",
            "i18n-invalid-type",
        ),
        (
            "bn.ext.i18n.set_locale('x y')",
            '\'x y\' is not a valid language tag. Use a BCP 47 tag such as "fr" or "pt-BR".',
            "i18n-invalid-locale",
        ),
        (
            "bn.ext.i18n.gettext('Hello, {name}', other=1)",
            "The message 'Hello, {name}' uses {name}, which was not given.",
            "i18n-missing-value",
        ),
        (
            "bn.ext.i18n.ngettext('a', 'b', 1.5)",
            "`n` must be an int, not float.",
            "i18n-invalid-type",
        ),
        (
            "bn.ext.i18n.gettext(3)",
            "`message` must be a string, not int.",
            "i18n-invalid-type",
        ),
        (
            "bn.ext.i18n.add_translations('pl', {'{n} file': ('a', 'b')})",
            "'pl' has 4 plural forms, but 2 were given for '{n} file'.",
            "i18n-plural-count-mismatch",
        ),
    ],
)
def test_invalid_calls_are_refused(app, call, message, error_id):
    at = app(
        f"try:\n    {call}\nexcept Exception as e:\n    bn.text(str(e))\n    bn.text(e.error_id)"
    )

    assert texts(at) == [message, error_id]


def test_a_locale_outside_the_app_s_is_refused(app):
    at = app(
        "try:\n    bn.ext.i18n.set_locale('it')\nexcept Exception as e:\n"
        "    bn.text(str(e))\n    bn.text(e.error_id)",
        locales=["fr", "en"],
    )

    assert texts(at) == [
        "'it' is not one of the app's locales: fr, en.",
        "i18n-unavailable-locale",
    ]


def test_a_broken_catalog_is_reported(app, tmp_path):
    write_catalog(tmp_path, "it", 'msgid "Hello"\nmsgstr oops\n')

    at = app(
        "try:\n    bn.ext.i18n.set_locale('it')\n    bn.text(_('Hello'))\n"
        "except Exception as e:\n    bn.text(str(e))\n    bn.text(e.error_id)"
    )

    message, error_id = texts(at)
    assert message.startswith("Could not read the translations in ")
    assert message.endswith("messages.po, line 2: unexpected 'msgstr'.")
    assert error_id == "i18n-catalog-invalid"


# Warnings, options, and no trace when unused (AC-1, AC-16).


def test_missing_translations_are_logged_once(app, caplog):
    body = "bn.text(_('Nowhere'))\nbn.text(_('Nowhere'))"

    app(body, locale="fr", warnMissingTranslations=True)
    app(body, locale="fr")

    warnings = [
        r.getMessage() for r in caplog.records if "No translation" in r.getMessage()
    ]
    assert warnings == ["No translation in fr for 'Nowhere'."]


def test_the_options_are_readable_but_not_scriptable():
    assert bn.get_option("blitnoi.i18n.defaultLocale") == "en"
    assert bn.get_option("blitnoi.i18n.localeDir") == "locales"
    with pytest.raises(StreamlitAPIException):
        bn.set_option("blitnoi.i18n.defaultLocale", "fr")


def test_a_locales_folder_alone_changes_nothing(app, tmp_path):
    script = tmp_path / "plain.py"
    script.write_text(
        "import blitnoi as bn\nbn.text('Sales dashboard')", encoding="utf-8"
    )

    at = AppTest.from_file(str(script))
    at.context = {"locale": "fr"}
    at.run()

    assert texts(at) == ["Sales dashboard"]
    assert _i18n.catalogs.locales() == set()


def test_outside_a_run_the_locale_is_the_default():
    assert bn.ext.i18n.locale == "en"
    assert bn.ext.i18n.gettext("Hello") == "Hello"
    with pytest.raises(AttributeError):
        bn.ext.i18n.locale = "fr"


def test_tags_are_normalized():
    assert _i18n.normalize("pt_br") == "pt-BR"
    assert _i18n.normalize("PT-br") == "pt-BR"
    assert _i18n.normalize("zh_hant_tw") == "zh-Hant-TW"
    assert _config.get_option("blitnoi.i18n.locales") == []


# Step 2: formatting, direction and the language picker (AC-5, AC-8).

FORMATS = (
    "from datetime import date, time, datetime\n"
    "i = bn.ext.i18n\n"
    "bn.text(i.format_number(1234.5))\n"
    "bn.text(i.format_currency(1234.5, 'EUR'))\n"
    "bn.text(i.format_date(date(2026, 9, 12), style='long'))\n"
    "bn.text(i.format_percent(0.256))\n"
    "bn.text(i.format_time(time(14, 5)))\n"
    "bn.text(i.format_number(1234.5678, decimals=2, grouping=False))\n"
    "bn.text(i.format_currency(1234, 'JPY'))\n"
    "bn.text(i.direction)\n"
)


def test_numbers_and_dates_follow_the_locale(app):
    french = texts(app(FORMATS, locale="fr-FR"))
    american = texts(app(FORMATS, locale="en-US"))

    assert french[:3] == ["1\u202f234,5", "1\u202f234,50\u00a0€", "12 septembre 2026"]
    assert american[:3] == ["1,234.5", "€1,234.50", "September 12, 2026"]
    assert french[3].startswith("26")
    assert french[3].endswith("%")
    assert american[3:] == ["26%", "2:05\u202fPM", "1234.57", "¥1,234", "ltr"]
    assert french[4] == "14:05"


def test_arabic_is_written_from_right_to_left(app):
    # A locale the app chooses holds, even without a catalog.
    at = app(
        "bn.ext.i18n.set_locale('ar-EG')\nbn.text(bn.ext.i18n.direction)", locale="fr"
    )
    assert texts(at) == ["rtl"]


def test_formatting_errors(app):
    at = app(
        "for call in (\n"
        "    lambda: bn.ext.i18n.format_currency(1, 'EURO'),\n"
        "    lambda: bn.ext.i18n.format_date(None),\n"
        "    lambda: bn.ext.i18n.format_time(__import__('datetime').time(1), style='tiny'),\n"
        "):\n"
        "    try:\n        call()\n"
        "    except Exception as e:\n        bn.text(e.error_id)\n",
        locale="en",
    )

    assert texts(at) == [
        "i18n-invalid-currency",
        "i18n-invalid-type",
        "i18n-invalid-style",
    ]


def test_the_picker_switches_the_next_run(app):
    at = app(
        "bn.ext.i18n.locale_selector(_('Language'))\n"
        "bn.text(_('Sales dashboard'))\n"
        "bn.selectbox('Region', ['north', 'south'], key='region',\n"
        "             format_func=lambda r: bn.ext.i18n.pgettext('region', r))\n"
        "bn.selectbox(_('Sales dashboard'), ['a', 'b'])\n"
        "bn.text(bn.context.locale or '')",
        locale="en",
    )
    picker = at.selectbox(key="blitnoi_i18n_locale")
    assert picker.options == ["Deutsch", "English", "Français"]
    assert picker.value == "en"
    at.selectbox(key="region").select("south")
    at.selectbox[2].select("b").run()

    at.selectbox(key="blitnoi_i18n_locale").select("fr").run()

    assert texts(at) == ["Tableau de bord des ventes", "en"]
    assert at.selectbox(key="region").value == "south"
    # Unkeyed, its label changed with the language: a new widget, reset.
    assert at.selectbox[2].value == "a"


# Step 4: Streamlit's own texts (FR-19 to FR-21, AC-10, AC-13).

BUILTINS_PO = r"""
msgctxt "blitnoi"
msgid "Choose an option"
msgstr "Choisissez une option"

msgctxt "blitnoi"
msgid "No options to select"
msgstr "Aucune option"

msgctxt "blitnoi"
msgid "Choose or add options"
msgstr "Choisissez ou ajoutez"

msgctxt "blitnoi"
msgid "Your message"
msgstr "Votre message"

msgctxt "blitnoi"
msgid "In progress..."
msgstr "En cours…"

msgctxt "blitnoi"
msgid "Submit"
msgstr "**Envoyer**"
"""

WIDGETS = (
    "bn.selectbox('x', ['a'], index=None)\n"
    "bn.selectbox('empty', [])\n"
    "bn.multiselect('m', ['a'], accept_new_options=True)\n"
    "bn.selectbox('own', ['a'], placeholder='Pick')\n"
    "bn.chat_input()\n"
    "with bn.form('f'):\n    bn.form_submit_button()\n"
    "with bn.spinner():\n    pass\n"
)


@pytest.fixture
def spinners(monkeypatch):
    from blitnoi import _blitnoi

    shown = []
    spinner = _blitnoi.spinner
    monkeypatch.setattr(
        _blitnoi,
        "spinner",
        lambda text, **fields: (shown.append(text), spinner(text, **fields))[1],
    )
    return shown


def shown(at):
    select, empty, multi, own = (
        at.selectbox[0],
        at.selectbox[1],
        at.multiselect[0],
        at.selectbox[2],
    )
    return {
        "select": select.proto.placeholder,
        "empty": (empty.proto.placeholder, empty.proto.disabled),
        "multi": multi.proto.placeholder,
        "own": own.proto.placeholder,
        "chat": at.chat_input[0].proto.placeholder,
        "submit": at.button[0].proto.label,
    }


def test_streamlit_s_texts_follow_the_locale(app, tmp_path, spinners):
    write_catalog(tmp_path, "fr", FR_PO + BUILTINS_PO)

    at = app(WIDGETS, locale="fr-FR", translateBuiltins=True)

    assert shown(at) == {
        "select": "Choisissez une option",
        "empty": ("Aucune option", True),
        "multi": "Choisissez ou ajoutez",
        "own": "Pick",
        "chat": "Votre message",
        # As plain text where Markdown renders.
        "submit": r"\*\*Envoyer\*\*",
    }
    assert spinners == ["En cours…"]


STREAMLIT_S = {
    "select": "",
    "empty": ("", False),
    "multi": "",
    "own": "Pick",
    "chat": "Your message",
    "submit": "Submit",
}


@pytest.mark.parametrize(
    ("locale", "options"),
    [
        ("fr-FR", {}),
        ("en-GB", {"translateBuiltins": True}),
        ("de", {"translateBuiltins": True}),
    ],
    ids=["option off", "English session", "no translation"],
)
def test_otherwise_streamlit_s_texts_are_sent_as_they_are(
    app, tmp_path, spinners, locale, options
):
    write_catalog(tmp_path, "fr", FR_PO + BUILTINS_PO)

    at = app(WIDGETS, locale=locale, **options)

    assert shown(at) == STREAMLIT_S
    assert spinners == ["In progress..."]


def test_a_translated_widget_keeps_its_identity(app, tmp_path):
    write_catalog(tmp_path, "fr", FR_PO + BUILTINS_PO)

    english = app(WIDGETS, locale="en")
    french = app(WIDGETS, locale="fr", translateBuiltins=True)

    assert french.selectbox[0].proto.id == english.selectbox[0].proto.id
    assert french.button[0].proto.id == english.button[0].proto.id
    assert french.chat_input[0].proto.id == english.chat_input[0].proto.id


def test_numpy_scalars_format_as_the_numbers_they_hold():
    """A NumPy float is a float whose repr Decimal cannot read; a NumPy
    integer is not an int at all: both format as their value."""
    np = pytest.importorskip("numpy")
    from blitnoi import _cldr  # noqa: PLC0415

    assert _cldr._number(np.float64(1234.5)) == _cldr._number(1234.5)
    assert _cldr._number(np.int64(12)) == _cldr._number(12)
    assert _cldr._number(np.float32(0.5)) == _cldr._number(0.5)
