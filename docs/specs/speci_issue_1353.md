# Functional specification: internationalization (i18n) of apps

| | |
|---|---|
| Source request | [streamlit/streamlit#1353](https://github.com/streamlit/streamlit/issues/1353), "Streamlit should have support for Internationalization (i18n)" |
| Related requests | [#10380](https://github.com/streamlit/streamlit/issues/10380) (override the default texts of the interface, closed as a duplicate of #1353), [#15726](https://github.com/streamlit/streamlit/issues/15726) (`<html lang="en">` is hard-coded), [#552](https://github.com/streamlit/streamlit/issues/552) (right-to-left languages), [PR #6339](https://github.com/streamlit/streamlit/pull/6339) (gettext support, closed without merge) |
| Status | Delivered on 2026-09-14 ([Extensions](../extensions/i18n.md)) |
| Date | 2026-09-12 |
| Baseline | Streamlit 1.69.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | The Streamlit release of that date, where the behavior this document reports and the evidence in it were checked |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |

---

## 1. Summary

People who build apps for users who do not speak English need three things
that Streamlit does not offer:

1. A standard way to **translate their own content**: message catalogs,
   plurals, choosing the viewer's language, and switching it.
2. **Streamlit's built-in interface texts** in the viewer's language. These
   include the file uploader's "Drag and drop files here", "Press Enter to
   apply", the date picker's presets and the main menu.
3. **Numbers and dates formatted** for the viewer's locale, and a page that
   declares its real language.

Today Streamlit only exposes the browser's language, as
`st.context.locale`, and leaves the rest to each app.

Blitnoï adds an optional `bn.ext.i18n` module (`blitnoi.ext.i18n`). It reads
gettext catalogs (or plain dicts), picks each session's locale from the
browser, the URL or the app, lets the app switch it, translates with
`gettext`-style functions, and formats numbers and dates for that locale.
All of this runs on the server, so it works with Streamlit's unchanged
frontend (Tier 0 of the extensions policy). On request, the page declares
its language in `<html lang>` (Tier 1).

Built-in interface texts are the hard part. Almost all of them are
hard-coded English inside the frontend bundle, which Blitnoï serves
unchanged. This specification fixes how built-in texts are named and
overridden. It delivers the few that pass through the protocol. The rest
need a Tier 3 patch set on the pinned bundle, delivered in a later phase
(§7.3). A script that does not use `bn.ext.i18n` or set a `blitnoi.i18n.*`
option behaves exactly as on Streamlit.

---

## 2. Understanding the need

### 2.1 Demand signals

- The request is one of Streamlit's oldest open enhancements. fabiommendes
  opened it on 2020-04-15 and offered to implement it. As of 2026-09-12 it
  has 158 reactions on the opening post (137 👍, 6 🎉, 6 👀, 5 ❤️, 4 🚀)
  and 14 comments. The opening post is about **built-in widgets**: "the UI
  elements such as date picker, menu, etc are always in English".
- The comments add these needs:
  - xR86 (2023-06-15) needs "dual language support" for a medical app.
  - Walker555 (2023-07-06) asks for "I18N and L10N". They point to a
    gettext-by-hand article, and note that multipage page names cannot be
    translated.
  - GuanshiyinPusa (2023-12-05) was asked "to translate all the labels in
    fileuploader, and settings".
  - Odrec (2024-02-24, 6 reactions, the most endorsed comment) wants the
    main menu in other languages.
  - a-gussa (2025-09-18) built a Japanese `date_input` as a custom
    component, because "many people in Japan want to use a calendar in
    Japanese". They report that it could not integrate with the official
    widgets because of iframe constraints.
  - dataflo-w (2026-03-13) points out that there is now **more** English
    text ("Choose a date range", "Past 6 months", "Select all"). They ask
    to translate these, "or at least disable" them.
- Maintainer statements:
  - sfc-gh-dmatthews (2024-07-09): page names can be customized with
    `st.Page` and `st.navigation`, which "doesn't solve the broader issue
    of localization".
  - jrieke (2025-02-20): "we don't have any concrete plan to work on
    internationalization", but `st.context.locale` "can help implement your
    own localization system".
  - lukasmasuch (2025-03-15) adds `st.context.timezone` and
    `st.context.timezone_offset`.
  - The issue carries the `feature:st.context` label, and the last activity
    was on 2026-03-13. Nothing more has shipped.
- A Snowflake engineer (sfc-gh-tszerszen) opened PR #6339 on 2023-03-20. It
  proposed `gettext`, a `makemessages` command, `get_app_locales` and
  locale negotiation from the browser, and its screenshots show a language
  picker. It was closed without merge on 2023-05-05.
- nidoro opened #10380 (2025-02-12). It was closed the same day as a
  duplicate, and they copied it into #1353. It proposes a table of built-in
  texts per language, `st.set_page_config(language="pt_br")`, and
  per-string overrides such as an empty text for empty dataframe cells.
- gussan-me opened #15726 (2026-06-26, labels `area:localization` and
  `area:accessibility`). A Japanese app is served as `<html lang="en">`,
  so Chrome offers to "Translate from English". They propose
  `st.set_page_config(lang="ja")`.
- #552, "Streamlit should support RTL languages", is open with 36
  reactions.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **End user who does not read English** | Use the app entirely in their language, including widget texts, and see numbers and dates written the way they read them. |
| **Developer of a multilingual app** (xR86's dual-language medical app, PR #6339's language picker) | Keep one script, translate its texts with standard tools, pick each viewer's language automatically, and let viewers switch. |
| **Developer of a single-language, non-English app** (a-gussa, gussan-me) | Make the app fully Japanese or Portuguese, with no English leftovers and no "Translate this page?" prompt. |
| **Translator** | Work on ordinary `.po` files with the usual tools (Poedit, Weblate, Crowdin) without touching Python. |

### 2.3 Needs derived from the discussion

The requests mix two different needs, which this specification keeps
apart: translating **the developer's content**, and translating
**Streamlit's own interface texts**. Locale-aware formatting serves both.

- **N1. Translate the app's own texts with standard tooling.** This covers
  message lookup, plurals (with the right number of forms per language),
  context for ambiguous words, and placeholders for values. The usual tool
  in Python is gettext (Walker555's article, PR #6339).
- **N2. Choose the viewer's locale automatically.** Negotiate the browser's
  preferences against the languages the app actually has, with a sensible
  fallback (`fr-CA` → `fr` → the app default).
- **N3. Let the viewer switch language and keep the choice.** The choice
  lasts for the session, and optionally lives in the URL so it can be
  bookmarked and shared.
- **N4. Translated navigation and titles.** Page names, the page title and
  the "About" text. Most of this is already possible through `st.Page`,
  `st.navigation`, `st.set_page_config` and `menu_items`, if every string
  goes through N1.
- **N5. Built-in interface texts in the viewer's language**, or overridable
  one by one: the file uploader, input instructions, select and multiselect
  texts, the date picker presets, the dataframe toolbar and the main menu.
  - A developer must be able to replace any built-in text (nidoro).
  - Where Streamlit already lets an affordance be turned off (for example
    `select_all=False`), the documentation must say so (dataflo-w's "at least
    disable").
- **N6. Locale-aware formatting** of numbers, percentages, currencies, dates
  and times in the developer's own text, following the same locale as the
  translations. Otherwise a French page ends up showing "1,234.5".
- **N7. A correct page language.** The page must declare its language in
  `<html lang>`, so that browsers do not offer to translate from English,
  and screen readers and hyphenation use the right language (#15726).
- **N8. Right-to-left languages.** Apps in Arabic, Hebrew or Persian need to
  know the text direction for their own content (#552).
  - Mirroring Streamlit's whole layout is **rejected** for this
    specification. It needs frontend work that Blitnoï does not own, and a
    half-mirrored layout is worse than none.

Interpretations rejected:

- **Automatic machine translation** of app content (by an LLM or a
  translation service). The need is for controlled, reviewed translations.
  Browser translation already exists, and it breaks Streamlit's interface
  (#7745).
- **A mutable, global dict of interface texts**, as in
  `st.language["pt_br"]["empty_dataframe_cell"] = ""` (#10380). It is
  shared by every session of the process, and its effect depends on the
  order in which scripts run. The same need (override one text) is met
  with catalog entries (FR-20), which are app data and not session
  state.
- **Python's `locale.setlocale`** as a basis for formatting. It changes the
  whole process, so every session would see the last session's locale, and
  it depends on the locales installed on the server.
- **`st.set_page_config(language=...)` as the only switch.** One call per
  run cannot express negotiation, fallback and a per-session choice. A
  fixed-language app is covered by `blitnoi.i18n.defaultLocale` (FR-8).

### 2.4 What Streamlit does today

Verified in the installed Streamlit sources, the vendored protobufs
and the frontend bundle Blitnoï serves (`frontend/build`):

| Topic | Streamlit | Where |
|---|---|---|
| Viewer's language | `st.context.locale` returns `navigator.language` (for example `"fr-FR"`), read-only. The browser sends it with every run in `ClientState.context_info.locale`. Only the **first** preference is sent; `navigator.languages` is not. The full `Accept-Language` header is available through `st.context.headers`. | `runtime/context.py`; `ClientState.proto` `ContextInfo.locale = 3`; bundle `index` and `utils` (`navigator.language`) |
| Time zone | `st.context.timezone` and `st.context.timezone_offset`. | `runtime/context.py` |
| Translation API | None. There is no gettext, no catalog and no locale switch. PR #6339 was not merged. | Python sources: no i18n module |
| Page language | `index.html` is `<html lang="en">`. Nothing in the bundle changes `document.documentElement.lang`. `st.set_page_config` has no language parameter (`page_title`, `page_icon`, `layout`, `initial_sidebar_state`, `menu_items`). | `frontend/build/index.html`; `commands/page_config.py` |
| Built-in texts | Hard-coded English in the bundle, as JSX text or template literals. None comes from a protobuf, except a few Python-side defaults and the placeholders the developer sets (§7.1). | Bundle chunks listed in §7.1 |
| Select placeholders | `placeholder=None` sends `""`, and the frontend then computes a contextual English text ("Choose an option", "Choose options", "Choose or add an option", "No options to select", …). `placeholder=""` sends `" "`, which shows an empty placeholder. | `selectbox.py`, `multiselect.py`; bundle `utils` |
| Turning English affordances off | `st.multiselect(select_all=False)` hides "Select all". `client.toolbarMode` hides developer menu items. `menu_items` replaces the "Get help" and "Report a bug" URLs and the "About" text. The date presets have no Python parameter. | `multiselect.py`; `config.py`; `page_config.py` |
| Formatting in the browser | "localized" number formats (`st.metric`, `st.slider`, `NumberColumn`) and datetime formats use `navigator.languages`. `st.time_input(format="localized")` and the date picker's calendar use `navigator.language`. The date and datetime fields, `st.selectbox` and `st.multiselect` pin their react-aria locale to `en-US`. `st.date_input(format=...)` only accepts `"YYYY/MM/DD"`, `"DD/MM/YYYY"` and `"MM/DD/YYYY"`. | Bundle `formatNumber`, `formatMoment`, `TimeInput`, `DateInput`, `DateTimeInput`, `Selectbox`, `Multiselect`; `time_widgets.py` |
| Multipage | `st.Page(title=...)` is evaluated on every run, so titles can be translated. `url_path` is inferred from the file or callable name, not from the title, except for external-URL pages, where it comes from the title. In a `pages/` directory, names come from file names and cannot be translated. | `navigation/page.py` |
| Widget identity | With a `key`, most widgets exclude the label and the options from their ID (`key_as_main_identity`). Without a key, the label and the options take part in it, so translating them makes a new widget and resets its state. | `elements/lib/utils.py`, `compute_and_register_element_id` and its callers |
| Right-to-left | No support. react-aria computes a direction from its locale internally, but Streamlit's layout is left-to-right only. | Bundle `Tooltip` (`react-aria.i18n.locale`) |

Blitnoï today implements `st.context.locale`, `timezone` and
`timezone_offset` exactly as Streamlit does (`python/blitnoi/_context.py`),
and has nothing else related to i18n.

---

## 3. Goals and non-goals

### Goals

- **G1.** Let developers translate every string their script produces, with
  gettext catalogs or plain dicts, plurals and contexts included.
- **G2.** Resolve one locale per session by negotiation, let the app and the
  viewer switch it, and optionally keep it in the URL.
- **G3.** Format numbers, percentages, currencies, dates and times for that
  locale on the server.
- **G4.** Declare the page language in `<html lang>` on request.
- **G5.** Define how built-in interface texts are named and overridden, and
  translate those that Blitnoï can reach without changing the frontend. The
  others follow in a later phase, with a Tier 3 patch set (§7.3).
- **G6.** Keep every valid Streamlit script behaving and rendering
  exactly as on Streamlit.

### Non-goals

- Machine translation of any kind.
- Mirroring Streamlit's layout for right-to-left languages (§2.3, N8).
- Changing how the browser formats values it formats itself: "localized"
  formats, the calendar, `st.time_input`. Those keep following the browser
  (§7.2).
- A translation editor, or hosting of translations.
- Translating messages meant for developers: exceptions,
  `StreamlitAPIException` texts, server logs and the CLI.
- Shipping Blitnoï's own translations of built-in texts in many languages.
  This is left to §9, Q7.

---

## 4. Functional requirements

### 4.1 API surface

**FR-1.** Blitnoï adds a module, `blitnoi.ext.i18n`, reached as `bn.ext.i18n`
with `import blitnoi as bn` (policy A-2). No new top-level name is added to
`st`. Streamlit has no `bn.ext`, so no valid Streamlit script uses it.
Every member's docstring marks it as a "Blitnoï extension" (policy A-6).

| Member | Kind | Purpose |
|---|---|---|
| `locale` | read-only property, `str` | The session's resolved locale (FR-7). |
| `available_locales` | read-only property, `tuple[str, ...]` | The locales the app has translations for (FR-4). |
| `direction` | read-only property, `"ltr"` or `"rtl"` | The text direction of `locale` (FR-17). |
| `set_locale(locale: str \| None) -> None` | function | Choose the session's locale; `None` returns to automatic resolution (FR-9). |
| `gettext(message, /, **values) -> str` | function | Translate a message (FR-11). `bn.ext.i18n._` is the same function. |
| `ngettext(singular, plural, n, /, **values) -> str` | function | Translate with plural forms. |
| `pgettext(context, message, /, **values) -> str` | function | Translate with a disambiguating context. |
| `npgettext(context, singular, plural, n, /, **values) -> str` | function | Context and plural forms. |
| `add_translations(locale, messages, /) -> None` | function | Add translations from a dict (FR-5). |
| `format_number`, `format_percent`, `format_currency`, `format_date`, `format_time`, `format_datetime` | functions | Locale-aware formatting (FR-15). |
| `locale_selector(label, *, locales=None, format_func=None, key=None, **kwargs) -> str` | widget | A language picker (FR-10). |

```python
import blitnoi as bn

_ = bn.ext.i18n.gettext

bn.ext.i18n.locale_selector(_("Language"), key="lang")
bn.title(_("Sales dashboard"))
n = len(files)
bn.write(bn.ext.i18n.ngettext("{n} file uploaded", "{n} files uploaded", n))
bn.metric(_("Revenue"), bn.ext.i18n.format_currency(1234.5, "EUR"))
region = bn.selectbox(
    _("Region"),
    ["north", "south"],
    format_func=lambda r: bn.ext.i18n.pgettext("region", r),
    key="region",
)
```

With `locales/fr/LC_MESSAGES/messages.po` present and a browser set to
`fr-CA`, this renders "Tableau de bord des ventes", "3 fichiers téléversés"
and "1 234,50 €", with the separators defined by CLDR for `fr-CA`.

### 4.2 Catalogs

**FR-2. File catalogs.**
- Blitnoï reads gettext catalogs from
  `<blitnoi.i18n.localeDir>/<locale>/LC_MESSAGES/<blitnoi.i18n.domain>.po` or `.mo`.
- The directory is relative to the main script's folder, and defaults to
  `locales`. The domain defaults to `messages`.
- Locale directory names may be written as in gettext (`pt_BR`) or as
  BCP 47 tags (`pt-BR`). Both mean the same locale.
- `.po` files are read directly: no compile step is needed. When both a
  `.po` and a `.mo` exist for the same locale and domain, the `.po` is
  used.
- Entries marked `#, fuzzy` and entries with an empty `msgstr` count as
  untranslated.
- The `Plural-Forms` header of each catalog gives its plural rule. When it
  is missing, the CLDR rule of the locale is used.

**FR-3. Loading and reloading.**
- Catalogs are loaded once per server process and shared by every session.
  They are read-only app data.
- They are loaded, and their files watched, only once the extension is used
  (policy P-2): the first time a script calls `bn.ext.i18n`, or at startup
  when a `blitnoi.i18n.*` option is set. A catalog directory alone loads
  nothing, watches nothing and logs nothing.
- When a catalog file changes, is added or is removed, Blitnoï reloads it,
  as it does for `secrets.toml`. The next run of each session uses the new
  version, and running sessions are not interrupted.

**FR-4. Available locales.**
- `bn.ext.i18n.available_locales` lists the locales that have a file catalog
  or dict translations, plus `blitnoi.i18n.defaultLocale`, sorted.
- When `blitnoi.i18n.locales` is set, it is exactly that list, in that order.
  Catalogs for other locales are then ignored, and logged once.

**FR-5. Dict catalogs.** `bn.ext.i18n.add_translations(locale, messages)` adds
translations without gettext tooling:

```python
bn.ext.i18n.add_translations(
    "fr",
    {
        "Sales dashboard": "Tableau de bord des ventes",
        ("region", "north"): "nord",  # (context, message)
        # One form per CLDR category, in order: for French, one, many, other.
        "{n} file uploaded": (
            "{n} fichier téléversé",
            "{n} de fichiers téléversés",
            "{n} fichiers téléversés",
        ),
    },
)
```

- A key is a message, or a `(context, message)` tuple.
- A value is a string, or a tuple of plural forms in the order of the
  locale's CLDR plural categories. For languages with plural forms, the key
  is the singular message.
- The translations are app-wide, not per session. They are merged over the
  file catalogs, and replace earlier entries with the same key. Calling
  `add_translations` with the same data on every rerun is idempotent and
  cheap.

**FR-6. Lookup and fallback.**
- A message is looked up in the catalogs of the session's locale chain, in
  order:
  1. the locale itself, for example `fr-CA`;
  2. its language, `fr`;
  3. `blitnoi.i18n.defaultLocale`.
- The first translation found wins. If there is none, the source message is
  returned, with the plural rule of `blitnoi.i18n.defaultLocale`.
- Messages (msgids) are therefore written in the default locale's language.

### 4.3 Locale resolution and switching

**FR-7. Resolution.** At the start of every run, Blitnoï resolves the
session's locale from these candidates, in order:

1. The value given to `bn.ext.i18n.set_locale` in this session, if any.
2. The query parameter named by `blitnoi.i18n.queryParam`, if the option is set and
   the parameter is present.
3. `st.context.locale` (the browser's `navigator.language`).
4. The entries of the `Accept-Language` header of the session's connection,
   by decreasing weight.
5. `blitnoi.i18n.defaultLocale`.

Rules:

- **Explicit candidates (1 and 2).**
  - Candidate 1 is used as given, even if no catalog has it: messages fall
    back as in FR-6, and formatting uses it.
  - Candidate 2 is used if it matches an available locale. Otherwise it is
    ignored, because it is input from the viewer.
- **Browser candidates (3 and 4)** are negotiated against
  `available_locales`:
  - the exact tag first, then the same language (`fr-CA` matches `fr`,
    `pt-BR` matches `pt-PT` when there is no `pt`);
  - the first candidate that matches wins;
  - `bn.ext.i18n.locale` keeps the browser's full tag (`fr-CA`) when the match
    is by language, so formatting follows the viewer's region.
- **No catalog at all** (an app that only uses formatting): the first
  browser candidate wins as is.
- **Tag normalization.** Tags are normalized to BCP 47 case and separators:
  `pt_br` and `PT-br` become `pt-BR`.
- **No trace when unused.** Resolution only reads the session's context. In
  a session that never calls `bn.ext.i18n`, it has no effect that a script,
  the protobufs or the logs could observe (policy P-2).

**FR-8. Single-language apps.** An app that sets `blitnoi.i18n.defaultLocale = "ja"`
and has no other locale always resolves to `ja`. Its messages are written in
Japanese and need no catalog. It can still use the formatting functions and
`blitnoi.i18n.setHtmlLang` (FR-18).

**FR-9. `set_locale`.**
- `bn.ext.i18n.set_locale(locale)` records the choice for the session. The
  choice lasts until the session ends, or until `set_locale(None)`
  restores automatic resolution.
- It takes effect **immediately**: calls later in the same run use the new
  locale. It does not rerun the script. Texts already sent in this run stay
  as they are.
  - The recommended pattern is to call it from a widget callback, since
    callbacks run before the script, or to follow it with `st.rerun()`.
    `locale_selector` does this for the developer.
- When `blitnoi.i18n.queryParam` is set, `set_locale("fr")` also sets that query
  parameter (as `st.query_params[name] = "fr"` would), and
  `set_locale(None)` removes it.
- Inside a fragment run, only the fragment reruns: the rest of the page
  keeps its current texts until the next full run. The documentation
  recommends `st.rerun(scope="app")` after a switch made in a fragment.

**FR-10. `locale_selector`.**
- It renders an ordinary `st.selectbox`, with no new element type, whose
  options are `locales` (default: `available_locales`).
- Its selected value is the current `bn.ext.i18n.locale`, or the matching
  available locale.
- `format_func` defaults to each locale's own name in its own language
  (CLDR autonyms: "Français", "日本語", "Português (Brasil)").
- Changing the selection calls `set_locale` in the widget's callback, so the
  whole next run is in the new language.
- It returns the selected locale, and accepts the other keyword arguments of
  `st.selectbox` (`help`, `label_visibility`, `disabled`, `width`).
- When `key` is `None`, the key defaults to `"blitnoi_i18n_locale"`, so the
  widget keeps its identity across language switches (FR-22).

### 4.4 Translation functions

**FR-11. Values.**
- When keyword `values` are given, the translated text is formatted with
  `str.format_map(values)`. In `ngettext` and `npgettext`, `n` is always
  available as `{n}`.
- Without values, the text is returned **unformatted**, so braces in it are
  kept as they are.
- Values are inserted as given. Numbers are not localized implicitly: use
  the formatting functions (FR-15) for that.

**FR-12. Plurals.** `n` selects the plural form with the catalog's rule
(FR-2) or the CLDR rule (FR-5). For example, Polish has three forms, Arabic
six and Japanese one.

**FR-13. Types.**
- `message`, `singular`, `plural` and `context` must be `str`.
- `n` must be an `int`.
- The functions return a plain `str`, which every command accepts.

**FR-14. Missing translations (opt-in feedback).**
- When `blitnoi.i18n.warnMissingTranslations` is true, each message that has no
  translation in the session's locale chain is logged in the server log.
  The line gives the locale, the context and the message.
- It is logged once per message and locale per server process.
- It never appears in the page.

### 4.5 Formatting

**FR-15.** The formatting functions use the session's `bn.ext.i18n.locale` and
CLDR data. They do not depend on the locales installed on the server.

| Function | Signature | Example for `fr-FR` |
|---|---|---|
| `format_number` | `(value, *, decimals=None, grouping=True)` | `format_number(1234.5)` → `1 234,5` |
| `format_percent` | `(value, *, decimals=0)` | `format_percent(0.256)` → `26 %` |
| `format_currency` | `(value, currency, *, decimals=None)` | `format_currency(1234.5, "EUR")` → `1 234,50 €` |
| `format_date` | `(value, *, style="medium")` | `format_date(date(2026, 9, 12))` → `12 sept. 2026` |
| `format_time` | `(value, *, style="short")` | `format_time(time(14, 5))` → `14:05` |
| `format_datetime` | `(value, *, style="medium")` | `format_datetime(...)` → `12 sept. 2026, 14:05:00` |

The exact spaces (narrow no-break spaces) and abbreviations are CLDR's.

- `style` is one of `"short"`, `"medium"`, `"long"` or `"full"`.
- `decimals=None` means the locale's default: up to 3 fraction digits for
  numbers, and the currency's minor unit for currencies.
- `value` may be `int`, `float`, `decimal.Decimal`, or a NumPy scalar of
  those kinds. Dates may be `datetime.date`, `datetime.datetime` or
  `datetime.time`, or pandas `Timestamp`.
- An aware datetime is converted to the viewer's time zone
  (`st.context.timezone`) when it is known. A naive datetime is formatted as
  given.

**FR-16. No effect on browser-side formatting.** These functions produce
strings on the server. They do not change how the frontend formats
`st.metric`, `st.dataframe`, charts or the date and time widgets, which
follow the browser (§7.2).

**FR-17. Direction.**
- `bn.ext.i18n.direction` is `"rtl"` when the locale's script is written from
  right to left (for example Arabic, Hebrew, Persian or Urdu), and `"ltr"`
  otherwise.
- It changes nothing by itself. Developers use it in their own HTML, for
  example `st.html(f'<div dir="{bn.ext.i18n.direction}">…</div>')`.

### 4.6 Page language

**FR-18. `<html lang>`.**
- When `blitnoi.i18n.setHtmlLang` is true, the `index.html` that Blitnoï serves
  declares `lang` with the locale resolved for that HTTP request. The
  candidates are those of FR-7 minus the ones a page request does not have:
  the query parameter (2), the `Accept-Language` header (4) and
  `blitnoi.i18n.defaultLocale` (5).
- When the option is false (the default), the page stays `<html lang="en">`,
  as on Streamlit, and the served `index.html` is byte-identical to the
  pinned bundle's.
- This is a Tier 1 addition (policy §5): the only change is the value of
  the `lang` attribute, present only when the option asks for it. No
  `<script>` element is added.
- Limitation: the attribute is set when the page loads. A `set_locale` in
  an open page does not change it until the page is reloaded, unless the
  query parameter is used and the viewer follows a link.
- `dir` is never set (N8).

### 4.7 Built-in interface texts

**FR-19. Opt-in.** Built-in texts are translated only when
`blitnoi.i18n.translateBuiltins` is true, and only for sessions whose locale is not
in the English language. With the option false, Blitnoï sends exactly what
Streamlit sends.

**FR-20. How a built-in text is named and overridden.**
- A built-in text is identified by its **exact English source text in
  Streamlit**, with the context `blitnoi`. For texts that contain a
  value, the value is written as a named placeholder.
- Examples: `msgctxt "blitnoi"` with `msgid "Drag and drop files here"`, or
  with `msgid "{size} per file"`.
- The developer provides or overrides translations like any other message:

```
msgctxt "blitnoi"
msgid "Choose an option"
msgstr "Choisissez une option"
```

- The same entries work in dict catalogs with the key
  `("blitnoi", "Choose an option")`.
- The full list of identifiers is the inventory of §7.1. The documentation
  publishes it, together with a `.pot` template.
- A translation is taken from the app's catalogs first, then from
  translations shipped with Blitnoï, if any (§9, Q7). Otherwise the English
  text stays.

**FR-21. Texts delivered by this specification.** When FR-19 applies,
Blitnoï translates the built-in texts that pass through the protocol:

| Text | When |
|---|---|
| `st.selectbox` and `st.multiselect` contextual placeholders ("Choose an option", "Choose options", "Choose or add an option", "Choose or add options", "Add an option", "Add options", "No options to select") | `placeholder=None`. Blitnoï computes the same contextual choice as the frontend and sends the translation in the `placeholder` field. The disabled state and the other behavior of the widget stay identical. |
| `st.chat_input` default placeholder "Your message" | The developer did not pass `placeholder`. |
| `st.spinner` default text "In progress..." | The developer did not pass `text`. |
| `st.form_submit_button` default label "Submit" | The developer did not pass `label`. |

These texts travel in existing proto fields that the stock frontend already
renders (Tier 0).

The other built-in texts of §7.1 are translated by the Tier 3 patch set of
§7.3 (option A), under the same option:
- Blitnoï sends the session's table of built-in texts, from each English text
  to its translation, in the Blitnoï field `ForwardMsg.blitnoi_texts` (1002),
  as a JSON object. The table is made once the callbacks of a run have
  run, so a language chosen by a callback, such as `locale_selector`'s,
  applies to the run it starts. The first message of the run carries it,
  whatever its type, or the run's `script_finished` if the run sends no
  other; every run sends it again, since a page loaded again forgets it,
  and a table `{}` brings the English texts back once the locale is
  English again.
- The patched frontend keeps the last table it received, and each patched
  text looks itself up in it when it renders; a text with a value looks up
  its template, such as `"{size} per file"`, and a text Streamlit builds
  from parts looks up the whole English sentence, such as `"Press Enter to
  submit form"`.
- A text a widget computes once and keeps (a `useMemo`: the multiselect's
  "Select all" and its message when full, the date range presets, the
  fullscreen button of `st.plotly_chart`) depends on the table's version,
  which changes with its content, not with each run that sends it again:
  after a change of language, it follows at the widget's next render
  (a production app, 2026-10-14). The script's own `set_locale` sends the
  new table in the same run.
- Texts shown before the first message of a session, such as "Connecting",
  are in English for that first connection.
- "Use system setting", the name of the automatic theme, stays in English:
  the frontend also uses it as the theme's key.
- `docs/i18n/blitnoi-builtins.pot` lists every text, and whether Blitnoï
  sends it or the patched frontend translates it.

### 4.8 Interaction with existing features

**FR-22. Widget identity and state.** Blitnoï keeps Streamlit's rules for
widget IDs. It does not special-case translated strings.
- **Without a `key`,** a widget whose label or options change with the
  language becomes a new widget, and its state resets, exactly as on
  Streamlit.
- **With a `key`,** most widgets keep their identity and state when the
  language changes, because their label and options are not part of their
  ID. `st.selectbox`, `st.multiselect`, `st.radio`, `st.checkbox`,
  `st.text_input`, `st.slider`, `st.date_input` and `st.file_uploader` are
  among them.
- If the **option values** themselves are translated, a selected value may
  no longer be among the options. Streamlit's usual rule then applies. The
  documented pattern is: give a `key`, keep option values stable, and
  translate them with `format_func` (see the example of FR-1).

**FR-23. Session state and query params.**
- The locale chosen with `set_locale` is not stored in `st.session_state`.
  It does not appear there, and it does not take part in its pickling
  checks.
- The only visible trace is the query parameter of FR-9, when it is
  configured. It is then read and written like any other parameter,
  including through `st.query_params`.

**FR-24. Caching.** Results of cached functions that depend on the locale
must not leak across locales.
- When a computation of an `st.cache_data` or `st.cache_resource` function
  calls a translation function, a formatting function, `bn.ext.i18n.locale` or
  `bn.ext.i18n.direction`, the resolved locale becomes part of that function's
  cache key.
- This applies from that computation on, including the entry being stored.
  Concurrent first calls must each use the locale of their own computation.
  On local disk, `f.clear(arg)` removes all language variants of that call,
  even before the first read after a restart or after a catalog is removed.
- Functions that never touch `bn.ext.i18n` are cached exactly as before.
  Their cache keys, their number of entries, their `persist="disk"` files
  and the effect of `clear()` are the same as on Streamlit (policy P-2). A
  script that does not use `bn.ext.i18n` therefore sees no change in
  caching, and this rule is not an ambient extension (policy P-3).
- Passing the locale as an explicit argument keeps working, and is
  documented as the clearest form.

**FR-25. Multipage apps and titles.**
- `st.Page(title=_("…"))`, `st.navigation` sections,
  `st.set_page_config(page_title=_("…"))`, `st.page_link(label=_("…"))`
  and `menu_items={"About": _("…")}` are translated by calling the
  functions on each run. No special support is needed.
- Page URLs do not change with the language: `url_path` is inferred from
  file or callable names. The exception is external-URL pages, where it
  comes from the title. The documentation tells developers to set
  `url_path` explicitly there.
- Page names of a `pages/` directory come from file names, and cannot be
  translated. The documentation points to `st.navigation`, as Streamlit's
  maintainers did.

**FR-26. Threads, fragments and parallel sessions.**
- Every `bn.ext.i18n` function reads the locale of the session whose script is
  running, including in fragments, in parallel fragments and in threads
  that carry the script's context.
- Outside a script run (for example at import time in a module imported by
  several sessions), `locale` is `blitnoi.i18n.defaultLocale`, and the
  documentation warns against translating at import time.

**FR-27. Testing.** `blitnoi.testing.v1.AppTest` gains a `locale` attribute
(policy A-3).
- It is the value the simulated browser sends as `st.context.locale`.
  The default is `None`, which matches today's `AppTest`.
- Setting it before `run()` makes resolution follow FR-7.
- Tests can read `bn.ext.i18n.locale` through the script, and catalogs are
  loaded as in a real run.
- **Superseded by Streamlit** (#17611): `at.context["locale"]` is the
  value the simulated browser sends, so `at.locale` was removed on
  2026-11-06, with no alias (policy A-5).

### 4.9 Validation and errors

**FR-28.** Invalid calls raise `StreamlitAPIException`, shown in the app
like Streamlit's own API errors, with stable `error_id` values:

| Condition | Message | `error_id` |
|---|---|---|
| `set_locale`, `add_translations` or `locales` given something other than a `str` (or `None` where allowed) | ``` `locale` must be a string or None, not <type>.``` | `i18n-invalid-type` |
| Malformed tag | ```'<value>' is not a valid language tag. Use a BCP 47 tag such as "fr" or "pt-BR".``` | `i18n-invalid-locale` |
| `set_locale` with a locale outside `blitnoi.i18n.locales`, when that option is set | ```'<value>' is not one of the app's locales: <list>.``` | `i18n-unavailable-locale` |
| A catalog file cannot be read or parsed | ```Could not read the translations in <path>, line <n>: <reason>.``` | `i18n-catalog-invalid` |
| A placeholder in the translated text has no value | ```The message '<msgid>' uses {<name>}, which was not given.``` | `i18n-missing-value` |
| `n` is not an `int`, or a message is not a `str` | ``` `<param>` must be <expected>, not <type>.``` | `i18n-invalid-type` |
| Invalid `style` | ``` `style` must be one of 'short', 'medium', 'long' or 'full', not '<value>'.``` | `i18n-invalid-style` |
| Unknown currency | ```'<value>' is not an ISO 4217 currency code.``` | `i18n-invalid-currency` |
| A plural tuple in `add_translations` with the wrong number of forms | ```'<locale>' has <k> plural forms, but <m> were given for '<msgid>'.``` | `i18n-plural-count-mismatch` |

- A catalog error is also logged when the file is loaded. The broken catalog
  is ignored, and other locales keep working.
- A malformed or unavailable **query parameter** is never an error
  (FR-7).

### 4.10 Configuration options

**FR-29.** New options, under `blitnoi.i18n` (policy K-1). They are set like
Streamlit's options (policy K-3):
- in `config.toml`, as a `[blitnoi.i18n]` table, for example
  `defaultLocale = "fr"`;
- as environment variables derived from the name, for example
  `STREAMLIT_BLITNOI_I18N_DEFAULT_LOCALE`;
- as command-line flags, for example `--blitnoi.i18n.defaultLocale fr`.

They are readable with `st.get_option`. They are not scriptable, like most
of Streamlit's options, so `st.set_option` rejects them as it rejects those
(policy K-4). With all of them at their defaults, and `bn.ext.i18n` unused,
nothing changes.

| Option | Type | Default | Meaning |
|---|---|---|---|
| `blitnoi.i18n.localeDir` | str | `"locales"` | Catalog directory, relative to the main script's folder (FR-2). |
| `blitnoi.i18n.domain` | str | `"messages"` | gettext domain (FR-2). |
| `blitnoi.i18n.defaultLocale` | str | `"en"` | Fallback locale, and the language of the msgids (FR-6, FR-7). |
| `blitnoi.i18n.locales` | list of str | `[]` (discover) | Restrict and order the available locales (FR-4). |
| `blitnoi.i18n.queryParam` | str | `""` (off) | Query parameter that carries the locale (FR-7, FR-9). |
| `blitnoi.i18n.setHtmlLang` | bool | `false` | Declare the resolved locale in `<html lang>` (FR-18). |
| `blitnoi.i18n.translateBuiltins` | bool | `false` | Translate the built-in texts Blitnoï can reach (FR-19). |
| `blitnoi.i18n.warnMissingTranslations` | bool | `false` | Log missing translations (FR-14). |

An invalid value (for example a malformed `defaultLocale`) is reported like
other invalid option values, with the message of FR-28.

---

## 5. Compatibility requirements

- **C-1. Streamlit scripts are unaffected.** This follows the project rule:
  new features must not change what a valid Streamlit script does.
  - A valid Streamlit script cannot reference `bn.ext.i18n`. On Streamlit,
    `st.get_option("blitnoi.i18n.…")` raises "Unrecognized config option", and
    a `[blitnoi.i18n]` table in `config.toml` is reported as "not a valid
    config option" and ignored (policy K-5).
  - With `bn.ext.i18n` unused and the options at their defaults, Blitnoï sends
    the same protobufs and serves the same `index.html` as today, and writes
    no new log line or file (policy P-2).
  - A `locales/` directory that a Streamlit app already has for its own
    gettext use changes nothing unless the script calls `bn.ext.i18n`
    (FR-3).
  - No Streamlit command gains a parameter, so the signature parity
    allowlist (policy A-6) has no entry for this specification.
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before.
- **C-2. `st.context` is unchanged.** `st.context.locale` keeps returning
  the browser's `navigator.language`, whatever `set_locale` chose. The
  resolved locale is only available as `bn.ext.i18n.locale`.
- **C-3. Widget rules are unchanged.** Blitnoï does not alter Streamlit's
  widget IDs or value validation to accommodate translation (FR-22).
- **C-4. Portability back to Streamlit.**
  - A script that uses `bn.ext.i18n` fails on Streamlit with `AttributeError`
    for `bn.ext` (policy A-7).
  - The documentation gives the policy's pattern for scripts that must run
    on both: test `hasattr(st, "ext")` and use `st.ext.i18n` only then.
    Otherwise it falls back to a small shim: gettext from the standard
    library plus `st.context.locale`. The shim gives the same translated
    content, without the Blitnoï-only features.
  - This is an accepted consequence of an opt-in extension.
- **C-5. Standard catalogs.**
  - Catalogs are ordinary gettext files, readable by `xgettext`,
    `pybabel`, Poedit and Weblate.
  - The translation functions have gettext's names and argument order, so
    the usual extractors find messages with their default keywords (`_`,
    `gettext`, `ngettext`, `pgettext`, `npgettext`).
- **C-6. Convergence with Streamlit.** If Streamlit ships an i18n API, Blitnoï
  adopts Streamlit's names and semantics where they overlap (policy A-5). It
  keeps its own names as aliases for at least one minor release, with a
  deprecation warning, when the semantics are compatible. Where Streamlit
  ships a name with different semantics, Streamlit's meaning wins.
- **C-7. Frontend tiers** (policy §5). Each part of this specification uses
  the lowest tier that meets its need:
  - Tier 0: catalogs, resolution, translation, formatting, the cache rule,
    `AppTest`, the built-in texts of FR-21 and the Vega-Lite locale of §7.2.
  - Tier 1: `<html lang>` (FR-18), only when `blitnoi.i18n.setHtmlLang` asks
    for it.
  - Tier 3, in a later phase: the other built-in texts (§7.3).
  - No script watches or edits the DOM, and no browser global
    (`navigator.language`, `navigator.languages`) is overridden. Both are
    rejected by the policy.

---

## 6. Documentation requirements

- **D-1.** A guide, "Translating an app":
  - catalog layout;
  - extracting messages with `pybabel extract -k _ -k pgettext:1c,2 ...` or
    `xgettext`, and updating `.po` files;
  - the locale resolution order;
  - `locale_selector` and the `set_locale` callback pattern;
  - the query parameter;
  - formatting;
  - `direction`;
  - a complete bilingual example.
- **D-2.** A section on widgets and translation:
  - why keys matter when labels are translated (FR-22);
  - stable option values with `format_func`;
  - translating page titles with `st.navigation` rather than a `pages/`
    directory (FR-25).
- **D-3.** A section on caching (FR-24) and on not translating at import
  time (FR-26).
- **D-4.** A reference of built-in texts:
  - the inventory of §7.1, with its identifiers;
  - which are translated today (FR-21) and which are not yet;
  - the `.pot` template;
  - how to override a text.
- **D-5.** "Reducing English leftovers with Streamlit's own options", which
  answers N5 today: `select_all=False`, explicit `placeholder`,
  `label_visibility`, `client.toolbarMode = "minimal"`, `menu_items`, and
  `format=` on the date and time widgets.
- **D-6.** The README's "Extensions" section (policy D-1) lists
  `bn.ext.i18n` with its tiers (C-7) and status, and the `blitnoi.i18n.*`
  options. It gives the portability pattern of C-4, and says that Streamlit
  ignores a `[blitnoi.i18n]` table (policy K-5).
- **D-7.** Every function of `bn.ext.i18n` has a docstring with an example,
  marked as a "Blitnoï extension" (policy A-6).

---

## 7. How it can be delivered (non-normative)

This section records the constraints that shape implementation. It does not
prescribe a design, which belongs in a separate technical design document.

Everything in §4.1 to §4.6 and §4.8 runs in Blitnoï's Python layer and its
Rust server, and needs **no change to the bundle** (C-7):
- catalogs, resolution, translation and formatting (Tier 0);
- the cache rule (Tier 0);
- `AppTest` (Tier 0);
- `<html lang>` (Tier 1): Blitnoï's server serves `index.html` from memory
  (`crates/blitnoi-server/src/assets.rs`, `static_file` in `lib.rs`), so it
  can write the attribute per request without touching the JavaScript
  bundle.

Formatting needs CLDR data. Python's `locale` module is ruled out (§2.3). The
options are ICU4X in the Rust extension or Babel as a Python dependency
(§9, Q4).

### 7.1 Built-in texts in the bundle

A scan of `frontend/build/static/js/*.js` finds the following texts. They
are hard-coded English, written as JSX text or template literals. "Proto"
means that the text reaches the browser in a protobuf field that Blitnoï
fills, so Blitnoï can translate it today. Since step 5 of §7.3, the patched
frontend translates the others, all but "Use system setting" (FR-21);
`docs/i18n/blitnoi-builtins.pot` gives their exact identifiers.

| Area | Texts (verbatim) | Chunk | Source | Reachable today |
|---|---|---|---|---|
| `st.file_uploader` | "Drag and drop a file here", "Drag and drop files here", "Drag and drop directories here", "Upload", "Upload directories", "`<size>` per file • `<types>`" | `FileUploader` | bundle | No |
| Upload errors | "File must be `<size>` or smaller.", "`<type>` files are not allowed.", "File size is too small." | `utils`, `FileUploader`, `ChatInput` | bundle | No |
| Input instructions (`st.text_input`, `st.text_area`, `st.number_input`, `st.chat_input`) | "Press Enter to apply", "Press Enter to submit form", "Press ⌘+Enter to apply", "Press Ctrl+Enter to apply" | `InputInstructions` | bundle | No |
| Select placeholders | "Choose an option", "Choose options", "Choose or add an option", "Choose or add options", "Add an option", "Add options", "No options to select" | `utils` | bundle, but replaced by the proto `placeholder` when that is non-empty | **Yes** (FR-21) |
| `st.multiselect`, `st.selectbox` dropdowns | "Select all", "No results", "You can only select up to `<n>` options. Remove an option first.", `aria-label` "Clear all" and "Open" | `Multiselect`, `Selectbox` | bundle | No ("Select all" can be hidden with `select_all=False`) |
| `st.radio` | "No options to select." | `Radio` | bundle | No |
| `st.date_input` | Presets "Past Week", "Past Month", "Past 3 Months", "Past 6 Months", "Past Year"; `aria-label` "Choose date range", "Quick select a date range"; "Use arrow keys to navigate dates. Enter to select. Escape to close." | `ReorderedSegments`, `DateInput` | bundle | No |
| `st.datetime_input` | "Choose date and time", "Use arrow keys to navigate. Enter to select. Tab to switch between calendar and time. Escape to close." | `DateTimeInput` | bundle | No |
| `st.text_input(type="password")` | `aria-label` "Show password" and "Hide password" | `TextInput` | bundle | No |
| `st.camera_input` | "Take Photo", "Switch camera", "Uploading..." | `CameraInput` | bundle | No |
| `st.chat_input` | Placeholder "Your message" | Python default | proto | **Yes** (FR-21) |
| `st.chat_input` attachments | "Upload or drag and drop `<kind>`", `aria-label` "Upload `<kind>`" | `ChatInput` | bundle | No |
| Dataframe toolbar and grid | "Download as CSV", "Search", "Show/hide columns", "Add row", "Delete row", "Select all" | `DataFrame` | bundle | No |
| Element toolbar | "Fullscreen", "Close fullscreen" | `Toolbar` | bundle | No |
| `st.pagination` | "Previous", "Next" | `Pagination` | bundle | No |
| Main menu | "Rerun", "Print", "Record a screencast", "Report a bug", "Get help", "About", "Clear cache", "Deploy" | `index` | bundle | No (items can be hidden with `client.toolbarMode`; the help and bug URLs and the About text come from `menu_items`) |
| Dialogs and settings | "Clear caches", "Made with Streamlit v`<version>`", "Use system setting", "Light", "Dark", "Always rerun" | `index`, `utils` | bundle | No |
| Connection and status | "Connecting", "Connecting to Streamlit server", "Unable to connect to Streamlit server", "Please wait...", "Running...", "Stop", "Connection lost. Please wait for the app to reconnect, then try again." | `index` | bundle | No |
| `st.spinner` | "In progress..." | Python default | proto | **Yes** (FR-21) |
| `st.form_submit_button` | "Submit" | Python default | proto | **Yes** (FR-21) |
| Page shell | `<html lang="en">`, `<title>Streamlit</title>` | `index.html` | served HTML | **Yes** (FR-18; the title is replaced by the app's title after the first run anyway) |
| Page shell | "Skip to main content", the link the first Tab shows | `index` | bundle | No |

Since the page names Blitnoï ([policy, P-4](extensions_policy.md)), the
texts that name Streamlit the framework name Blitnoï, and the catalogs know
them by those names: "Made with Blitnoï v`<version>`", "Connecting to Blitnoï
server", "Unable to connect to Blitnoï server", and the title
`<title>Blitnoï</title>`.

The chart libraries (Plotly's mode bar, Vega's actions, Mermaid, deck.gl)
also carry English texts of their own. These are out of scope.

### 7.2 Formatting done by the browser

- The frontend takes its locale from `navigator.language` or
  `navigator.languages`, read when the page loads.
- Some components ignore it and pin `en-US`: the date and datetime fields,
  `st.selectbox` and `st.multiselect`.
- The server sends no locale for this. Blitnoï therefore **cannot** make the
  calendar, `st.time_input(format="localized")` or the "localized" number
  formats follow `bn.ext.i18n.locale` when it differs from the browser's
  language. For most viewers the two agree, because the resolved locale
  comes from the browser.
- One possible exception is the Vega-Lite charts. Vega accepts number and
  time format locales in the spec's `config.locale`. So for built-in charts,
  Blitnoï could put the session's locale into the spec it sends, which would
  localize axis labels without any frontend change (Tier 0). This needs to
  be confirmed in the technical design, and would be offered only under
  `blitnoi.i18n.translateBuiltins`.
- Overriding `navigator.language` to make the browser follow the app is
  rejected by the policy (§7.3, C).

### 7.3 Options for the unreachable built-in texts

The extensions policy settles the choice: the unreachable texts use a
**Tier 3 patch set (A)**, delivered in step 5 below. B and C are rejected
approaches. D can be pursued alongside. E is the first phase.

- **A. Pinned bundle patches with a string table.** Chosen, as Tier 3
  (policy §5).
  - `scripts/fetch-streamlit-frontend.py` rewrites the literals of §7.1, in
    about 15 chunks, into lookups in a table. It applies the patches after
    verifying the bundle's checksum. The checksums of the patched chunks are
    recorded next to the bundle's, and a patch that no longer applies fails
    the fetch.
    *2026-11-24:* Blitnoï replaced the minified bundle and
    `scripts/fetch-streamlit-frontend.py` with the build from source
    (`scripts/build-session-frontend.py`), where the patch is a source
    diff of `frontend/patches/series` and one that no longer applies
    fails the build.
  - Each patch is minimal and documented: the chunk it touches and the
    texts it changes. It changes text and attributes only, never layout or
    styles.
  - Blitnoï supplies the table per session in a Blitnoï-only field of an
    existing message, declared under `crates/blitnoi-proto/proto/blitnoi/`
    with a field number in 1000–1999. The vendored `.proto` files stay
    unmodified, and no `oneof` gains a member. The stock frontend ignores
    the field.
  - When the field is absent, each patched chunk renders exactly as the
    stock chunk does. `compat/run_e2e.py` runs against the patched bundle
    to verify this.
  - Complete, typed and without flicker. Every Streamlit upgrade needs the
    patches re-ported.
- **B. Injected DOM overlay.** Rejected by the policy (scripts that watch
  and edit the DOM; no `<script>` in the served app).
  - Blitnoï adds one script to the `index.html` it serves. With a
    `MutationObserver`, the script replaces text nodes and `aria-label` or
    `placeholder` attributes that equal a known English text. It only acts
    inside Streamlit's own elements (`data-testid` scopes such as
    `stFileUploaderDropzone` and `stMainMenu`).
  - The bundle stays byte-identical. But there is visible flicker, React
    re-renders overwrite the replacements, texts with values need
    patterns, and developer text that happens to equal "Upload" must never
    be touched. Fragile.
- **C. Locale override for browser formatting.** Rejected by the policy
  (overriding browser globals).
  - An injected script redefines `navigator.language` and
    `navigator.languages`, and sets react-aria's global locale, before the
    bundle loads.
  - It is small and makes §7.2's formatting follow the app. But it
    translates no text, it needs a reload to change, pinned `en-US`
    components are unaffected, and `st.context.locale` would then report
    the override, which **breaks C-2**. It is not offered, even behind an
    option.
- **D. Upstream contribution.**
  - Contribute a string table to Streamlit's frontend.
  - This is the best long-term outcome. But the maintainers have "no
    concrete plan" (2025-02-20), and PR #6339 was closed. Its timing is not
    under Blitnoï's control. It can be pursued alongside the others.
- **E. Status quo plus documentation (D-5).**
  - Deliver FR-21, and document the options that remove English
    affordances.
  - No risk, but N5 is only partly met.

**Suggested delivery order**, by value and by how much the frontend blocks
each step:

1. Catalogs, `gettext` and related functions, `add_translations`,
   resolution, `set_locale`, `available_locales`, the query parameter, the
   cache rule, `AppTest` and the missing-translation warnings. This covers
   N1 to N4 with no frontend dependency.
2. Formatting functions, `direction` and `locale_selector` (N6, N8).
3. `blitnoi.i18n.setHtmlLang` (N7, Tier 1).

   Steps 1 to 3 are delivered: `python/blitnoi/_i18n.py`, `_cldr.py` and
   `ext/i18n.py`, the CLDR data of `crates/blitnoi-py/src/cldr.rs`, and the
   page language in `crates/blitnoi-server/src/assets.rs`. The server reads
   the catalogs for `<html lang>` at startup: a catalog added later reaches
   the page's language after a restart, and the translations at once.

   Step 4 is delivered too, without the Vega-Lite locale, which no
   technical design has confirmed: the texts of FR-21, and the template
   `docs/i18n/blitnoi-builtins.pot` of every text of §7.1. A select widget
   whose translated placeholder is "No options to select" gets the proto's
   `disabled` as well, since the frontend disables it only for its own
   placeholder.
4. `blitnoi.i18n.translateBuiltins` for the reachable texts of FR-21, plus the
   built-in text identifiers and the `.pot` template, so that translations
   can be written now. Vega-Lite `config.locale`, if confirmed.
5. The unreachable texts, with the Tier 3 patch set (A).

   Step 5 is delivered (FR-21): the field `ForwardMsg.blitnoi_texts` (1002),
   the table made after the callbacks (`python/blitnoi/_i18n.py`) and
   carried by the next message (`crates/blitnoi-server/src/script.rs`), and
   the patches `frontend/patches/1353-texts-*.toml`, one per chunk, which
   look each text up through `__blitnoiT`. The inventory of §7.1 was checked
   against the bundle then: "Delete row" is "Delete row(s)", the size limit
   is `"{size} per file"` with the types after it, the attachments of
   `st.chat_input` and the instructions of text inputs are whole sentences,
   `st.pagination` names its buttons "Previous page" and "Next page", and
   the texts next to those of §7.1 ("System", "Cancel", "Stopping...",
   "Past 2 Years", "Choose date" and others) are translated too.
   *2026-11-24:* Blitnoï removed the minified bundle with its `.toml`
   patches and `scripts/fetch-streamlit-frontend.py`; the source patches
   of `frontend/patches/series` carry this change.

---

## 8. Acceptance criteria

- **AC-1. Parity.**
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before the change.
  - With `blitnoi.i18n.translateBuiltins` and `blitnoi.i18n.setHtmlLang` false, a script
    that does not use `bn.ext.i18n` produces byte-identical protobufs and
    `index.html`, even when a `locales/` directory is present. No catalog is
    loaded or watched, and no log line appears (FR-3).
  - Parity scenarios in `tests/test_streamlit_parity.py` cover each of
    these points, and the caching point of AC-7 (policy D-3).
- **AC-2. Negotiation.**
  - The setup: catalogs `fr` and `de`, and `defaultLocale = "en"`.
  - `st.context.locale` `"fr-CA"` gives `bn.ext.i18n.locale == "fr-CA"` and
    French messages.
  - `"es-ES"`, with an `Accept-Language` of `es-ES, de;q=0.8`, gives `"de"`.
  - `"es-ES"` alone gives `"en"`.
- **AC-3. Fallback chain.**
  - With catalogs `fr` and `fr-CA`, a message missing from `fr-CA` is taken
    from `fr`.
  - A message missing everywhere returns the msgid.
- **AC-4. Plurals.**
  - With a Polish catalog whose `Plural-Forms` has three forms,
    `ngettext("{n} file", "{n} files", n)` gives the right form for n = 1,
    2, 5 and 22.
  - A two-form tuple for `pl` in `add_translations` raises
    `i18n-plural-count-mismatch`.
- **AC-5. Switching.**
  - A `locale_selector` switch from `en` to `fr` makes the whole next run
    French.
  - `st.context.locale` is unchanged.
  - A keyed `st.selectbox` with a translated label and `format_func` keeps
    its selected value.
  - The same selectbox without a key resets, exactly as on Streamlit.
- **AC-6. Query parameter.**
  - With `blitnoi.i18n.queryParam = "lang"`, opening `?lang=de` resolves to `de`.
  - `set_locale("fr")` changes the URL to `?lang=fr`.
  - `?lang=zz` (unavailable) and `?lang=%%` (malformed) are ignored
    without an error.
- **AC-7. Caching.**
  - An `st.cache_data` function that returns `_("Hello")` gives "Bonjour" to
    a French session and "Hello" to an English session.
  - A cached function that does not touch `bn.ext.i18n` gets a single cache
    entry for both.
  - In a script that does not use `bn.ext.i18n`, cache keys and entries are
    the same as on Streamlit, including with `persist="disk"`.
- **AC-8. Formatting.** For `fr-FR`:
  - `format_number(1234.5)` is `"1 234,5"`, with CLDR's narrow no-break
    space as the group separator.
  - `format_currency(1234.5, "EUR")` is `"1 234,50 €"`.
  - `format_date(date(2026, 9, 12), style="long")` is `"12 septembre 2026"`.
  - For `en-US`, the same calls give `"1,234.5"`, `"€1,234.50"` and
    `"September 12, 2026"`.
- **AC-9. Page language.**
  - With `blitnoi.i18n.setHtmlLang = true` and `Accept-Language: ja`, and a `ja`
    catalog, the served page starts with `<html lang="ja">`.
  - With the option false, it is `<html lang="en">`, and the page is
    byte-identical to the pinned bundle's `index.html`.
  - A test against the pinned bundle checks that, with the option true, the
    `lang` value is the only difference and no `<script>` is added
    (policy D-3, Tier 1).
- **AC-10. Built-in texts.**
  - With `blitnoi.i18n.translateBuiltins = true`, a French session and a catalog
    entry for `("blitnoi", "Choose an option")`, `st.selectbox("x", ["a"])`
    shows the French placeholder.
  - `st.selectbox("x", [])` still shows the widget as disabled, with the
    translation of "No options to select".
  - With the option false, the protobuf's `placeholder` is `""`.
- **AC-11. Reload.** Editing a `.po` file while the app runs makes the next
  rerun use the new translation, with no server restart.
- **AC-12. Errors.** Each row of FR-28 is covered by a test that checks the
  message and the `error_id`.
- **AC-13. No injection.**
  - A translation containing `<script>` or Markdown is treated like any
    developer string passed to the same command: shown as text by
    `st.text`, and rendered as Markdown by `st.markdown`.
  - Built-in text translations (FR-21) are always sent as plain text.
- **AC-14. Testing API.** In `AppTest`, `at.context = {"locale": "fr-FR"}`
  followed by `at.run()` makes `bn.ext.i18n.locale` resolve to French.
  Streamlit's `at.context` (#17611) replaced Blitnoï's `at.locale` on
  2026-11-06, with no alias (policy A-5).
- **AC-15. Isolation.** Two concurrent sessions, one French and one
  Japanese, in parallel fragments and on the free-threaded backend, never
  see each other's locale.
- **AC-16. Configuration.**
  - `STREAMLIT_BLITNOI_I18N_DEFAULT_LOCALE=fr` and
    `--blitnoi.i18n.defaultLocale fr` set the option, as a
    `[blitnoi.i18n]` table in `config.toml` does.
  - `st.get_option("blitnoi.i18n.defaultLocale")` returns it, and
    `st.set_option` on it raises the same error as for Streamlit's
    non-scriptable options.
- **AC-17. Later phase (Tier 3).** When the patch set of §7.3 ships, tests
  against the pinned bundle show that each patch applies, and that with the
  extension field absent `compat/run_e2e.py` gives the same results as with
  the stock bundle.

---

## 9. Open questions

- **Q1. Namespace and name.** Resolved by the extensions policy (§3, A-2):
  `bn.ext.i18n`, module `blitnoi.ext.i18n`; no top-level `st.i18n`.
  - The earlier recommendation was `st.i18n`, also importable as
    `blitnoi.i18n`, which matched the issue's vocabulary.
  - The alternative is `st.locale`, which reads well, but is too close to
    `st.context.locale`, whose meaning differs (C-2).
- **Q2. Mechanism for the unreachable built-in texts** (§7.3). Resolved by
  the extensions policy (§5, Tier 3 and rejected approaches): E now, A as a
  Tier 3 patch set in a later phase; B and C rejected.
  - Deliver FR-21 and D-5 first, and open a technical design for option A.
  - A departs from "serve the bundle unchanged". The policy is the explicit
    project decision that accepts its porting cost at each Streamlit
    upgrade.
- **Q3. Catalog formats.**
  - The recommendation is gettext `.po` and `.mo` plus Python dicts.
  - JSON or TOML files, one per locale, would suit developers who find
    gettext heavy. They can be added later without breaking anything, and
    `add_translations(json.load(...))` already covers them.
- **Q4. Formatting engine.**
  - The recommendation is ICU4X in the Rust extension, with compiled CLDR
    data for formatting, plural rules and autonyms. It adds no Python
    dependency, and is thread-safe on the free-threaded backend.
  - Babel is the alternative: pure Python and mature, but a sizeable
    dependency.
  - The binary size cost of ICU4X data must be measured first.
  - Resolved: ICU4X. Measured, its data for numbers, plurals, dates,
    currency symbols and locale names adds about 4.6 MB to the extension,
    where Babel adds a dependency of about 30 MB. Currencies, percentages
    and locale names come from `icu_experimental`, an unstable API, pinned
    to an exact version and re-ported with ICU4X.
- **Q5. Should `set_locale` rerun automatically?**
  - The recommendation is no. It stays consistent with other state changes,
    and does not surprise scripts that call it mid-run.
  - `locale_selector` covers the common case through its callback.
- **Q6. Warn about unkeyed translated widgets?**
  - An opt-in warning when a widget without a `key` has a label produced by
    `bn.ext.i18n` would prevent state resets on switch.
  - The recommendation is to include it in `blitnoi.i18n.warnMissingTranslations`'s
    family, as `blitnoi.i18n.warnUnkeyedWidgets`, in step 1. It is cheap, since
    Blitnoï knows which strings it translated.
- **Q7. Shipping translations of built-in texts.**
  - Should Blitnoï ship `.po` files for built-in texts in common languages,
    open to community contributions as nidoro suggested?
  - The recommendation is to ship the `.pot` template only until the Tier 3
    patch set of §7.3 ships. With only FR-21's handful of texts reachable,
    shipped translations would promise more than they deliver.
- **Q8. Lazy translation for import-time strings.**
  - Should there be a `gettext_lazy` whose value is translated when a
    command receives it?
  - The recommendation is to defer it. Translating on each run covers
    Streamlit's execution model, and lazy strings would require every
    command to accept a new type.
- **Q9. Config section name.** Resolved by the extensions policy (§4, K-1
  and K-2): `blitnoi.i18n.*`, written as a `[blitnoi.i18n]` table.
  - The earlier recommendation was a top-level `i18n.*` section, which is
    short but not visibly Blitnoï-only, and could collide with a later
    Streamlit section.

---

## Appendix A. Evidence

- Issue #1353:
  - opening post (fabiommendes, 2020-04-15);
  - comments by xR86 (2023-06-15), Walker555 (2023-07-06), GuanshiyinPusa
    (2023-12-05), Odrec (2024-02-24, 6 reactions), sfc-gh-dmatthews
    (2024-07-09), nidoro (2025-02-12), jrieke (2025-02-20), lukasmasuch
    (2025-03-15), a-gussa (2025-09-18) and dataflo-w (2026-03-13);
  - "same", "up" and ETA comments by ViniciusgCaetano, Biggg888, Rubensnr
    and cl-provecto.
- PR #6339 (sfc-gh-tszerszen): "Add localization i18n gettext and pybabel
  support". Opened 2023-03-20, closed unmerged 2023-05-05.
- Issue #10380 (nidoro, 2025-02-12, closed the same day). Issue #15726
  (gussan-me, 2026-06-26, open). Issue #552 (RTL, open, 36 reactions).
  Issue #7745 (browser translation breaks the UI, open; title only).
- Streamlit sources, `.venv/lib/python3.13/site-packages/streamlit`:
  - `runtime/context.py`: `locale`, `timezone`, `timezone_offset`.
  - `elements/widgets/selectbox.py` and `multiselect.py`: placeholder
    encoding, and `select_all`.
  - `elements/widgets/chat.py`: `placeholder="Your message"`.
  - `elements/spinner.py`: `text="In progress..."`.
  - `elements/form.py`: `label="Submit"`.
  - `elements/widgets/time_widgets.py`: date formats, `format="localized"`.
  - `elements/lib/utils.py`: `key_as_main_identity`, and its uses in each
    widget.
  - `navigation/page.py`: `url_path` inference.
  - `config.py`: unrecognized options.
- Vendored protobufs: `ClientState.proto`, `ContextInfo.locale = 3`;
  `Selectbox.proto`, `MultiSelect.proto`, `ChatInput.proto`,
  `TextInput.proto` and `NumberInput.proto`, `placeholder`;
  `FileUploader.proto`, `DateInput.proto` and `CameraInput.proto`, no text
  field beyond `label` and `help`.
- Frontend bundle, `frontend/build/`:
  - `index.html`: `<html lang="en">`.
  - Chunks named in §7.1, for the texts.
  - `formatNumber`, `formatMoment`, `UriUtil`, `TimeInput`, `DateInput`,
    `DateTimeInput`, `Selectbox`, `Multiselect` and `Tooltip`, for the
    locale sources and the `en-US` pins of §7.2.
- Blitnoï: `python/blitnoi/_context.py` (`st.context.locale`);
  `crates/blitnoi-server/src/lib.rs` (`static_file`) and `assets.rs` (the
  in-memory `index.html`).

## Appendix B. Glossary

- **i18n / l10n:** internationalization (making an app translatable and
  locale-aware) and localization (providing the translations and formats
  for one locale).
- **Locale:** a language, optionally with a script and a region, written as
  a BCP 47 tag: `fr`, `fr-CA`, `zh-Hant-TW`.
- **Message catalog:** the translations of an app's messages for one
  locale. In gettext, a `.po` file (text) or a `.mo` file (compiled).
- **msgid / msgctxt:** in gettext, the source text of a message and its
  optional disambiguating context.
- **CLDR:** the Unicode Common Locale Data Repository. It holds the plural
  rules, number and date patterns, and names of languages used by FR-12 and
  FR-15.
- **Built-in text:** a text shown by Streamlit's interface itself rather
  than by the app's script, such as "Drag and drop files here".
- **Autonym:** a language's name in that language ("Deutsch", "日本語").
