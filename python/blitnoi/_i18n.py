# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Internationalization of apps, a Blitnoï extension
(docs/specs/speci_issue_1353.md): the catalogs, the session's locale, and the
translation behind `bn.ext.i18n`.

Catalogs are gettext `.po` or `.mo` files under the app's `locales` folder,
and the dicts given to `add_translations`. They are read, and their files
checked for changes, only once a script uses `bn.ext.i18n` (FR-3): a
`locales` folder alone does nothing. Each call resolves the running
session's locale from the one the app chose, the query parameter, the
browser, its Accept-Language header and the default (FR-7). Plural rules
and the other locale data come from CLDR (see `_cldr`).
"""

from __future__ import annotations

import ast
import contextvars
import gettext as _gettext
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from blitnoi import _config, _json
from blitnoi._state import current
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)

# The attribute of a session's SessionState that holds the locale its app
# chose: not a key, so st.session_state neither shows nor pickles it (FR-23).
_CHOSEN = "_blitnoi_i18n_locale"
# How often catalog files are checked for changes, as the watcher does.
_POLLING_SECS = 0.2
# BCP 47: a language, then an optional script, region and variants.
_TAG = re.compile(
    r"(?P<language>[A-Za-z]{2,3}|[A-Za-z]{5,8})"
    r"(?:[-_](?P<script>[A-Za-z]{4}))?"
    r"(?:[-_](?P<region>[A-Za-z]{2}|[0-9]{3}))?"
    r"(?P<variants>(?:[-_](?:[A-Za-z0-9]{5,8}|[0-9][A-Za-z0-9]{3}))*)"
)
_PO_KEYWORD = re.compile(
    r"(msgctxt|msgid_plural|msgid|msgstr(?:\[(\d+)\])?)\s+(\".*\")\s*$"
)

Key = tuple[str | None, str]


# Tags.


def normalize(tag: Any) -> str:
    """The BCP 47 form of a language tag: `pt_br` and `PT-br` are `pt-BR`."""
    if not isinstance(tag, str):
        raise StreamlitAPIException(
            f"`locale` must be a string or None, not {type(tag).__name__}.",
            error_id="i18n-invalid-type",
        )
    match = _TAG.fullmatch(tag.strip())
    if match is None:
        raise StreamlitAPIException(
            f"'{tag}' is not a valid language tag. Use a BCP 47 tag such as "
            '"fr" or "pt-BR".',
            error_id="i18n-invalid-locale",
        )
    parts = [match["language"].lower()]
    if match["script"]:
        parts.append(match["script"].title())
    if match["region"]:
        parts.append(match["region"].upper())
    parts += [
        variant.lower() for variant in re.split(r"[-_]", match["variants"]) if variant
    ]
    return "-".join(parts)


def _normalized_or_none(tag: str) -> str | None:
    try:
        return normalize(tag)
    except StreamlitAPIException:
        return None


def language(tag: str) -> str:
    return tag.split("-", 1)[0]


# Catalogs.


@dataclass
class Catalog:
    """The translations of one locale: by (context, message), a text, or a
    tuple of plural forms; and the plural rule its file gives, if any."""

    entries: dict[Key, str | tuple[str, ...]] = field(default_factory=dict)
    plural: Any = None


def _catalog_error(path: Path, line: int, reason: str) -> StreamlitAPIException:
    return StreamlitAPIException(
        f"Could not read the translations in {path}, line {line}: {reason}.",
        error_id="i18n-catalog-invalid",
    )


def _plural_rule(header: str) -> Any:
    """The plural function of a catalog's Plural-Forms header, if any."""
    for line in header.splitlines():
        name, _, value = line.partition(":")
        if name.strip().lower() == "plural-forms":
            expression = re.search(r"plural\s*=\s*([^;]+)", value)
            if expression:
                return _gettext.c2py(expression[1].strip())
    return None


def read_po(path: Path) -> Catalog:
    """A `.po` file's translations; fuzzy and empty entries count as
    untranslated (FR-2)."""
    catalog = Catalog()
    entry: dict[str, Any] = {}
    fuzzy = False
    last: str | None = None

    def finish() -> None:
        nonlocal entry, fuzzy, last
        if "msgid" in entry:
            forms = [entry[name] for name in sorted(entry) if name.startswith("msgstr")]
            if entry["msgid"] == "" and entry.get("msgctxt") is None:
                catalog.plural = _plural_rule(forms[0] if forms else "")
            elif not fuzzy and forms and all(forms):
                key = (entry.get("msgctxt"), entry["msgid"])
                catalog.entries[key] = (
                    tuple(forms) if "msgid_plural" in entry else forms[0]
                )
        entry, fuzzy, last = {}, False, None

    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#~"):
            if not line:
                finish()
            continue
        if line.startswith("#"):
            if line.startswith("#,") and "fuzzy" in line:
                if "msgid" in entry:
                    finish()
                fuzzy = True
            continue
        try:
            if line.startswith('"'):
                if last is None:
                    raise _catalog_error(path, number, "a string follows no keyword")
                entry[last] += ast.literal_eval(line)
                continue
            match = _PO_KEYWORD.match(line)
            if match is None:
                raise _catalog_error(path, number, f"unexpected {line.split()[0]!r}")
            keyword = match[1]
            if keyword in {"msgctxt", "msgid"} and (
                "msgstr" in entry or any(name.startswith("msgstr[") for name in entry)
            ):
                was_fuzzy = fuzzy
                finish()
                fuzzy = was_fuzzy
            name = f"msgstr[{int(match[2]):04d}]" if match[2] is not None else keyword
            entry[name] = ast.literal_eval(match[3])
            last = name
        except (SyntaxError, ValueError) as error:
            raise _catalog_error(path, number, f"invalid string ({error})") from None
    finish()
    return catalog


def read_mo(path: Path) -> Catalog:
    """A compiled `.mo` file's translations."""
    try:
        with path.open("rb") as file:
            translations = _gettext.GNUTranslations(file)
    except (OSError, ValueError) as error:
        raise _catalog_error(path, 0, str(error)) from None
    # GNUTranslations._parse sets plural and _catalog, which typeshed omits.
    catalog = Catalog(plural=translations.plural)  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    plurals: dict[Key, dict[int, str]] = {}
    for raw_key, text in translations._catalog.items():  # type: ignore[attr-defined]  # noqa: SLF001  # ty: ignore[missing-attribute]
        message, index = raw_key if isinstance(raw_key, tuple) else (raw_key, None)
        if message == "" or not text:
            continue
        context, _, msgid = message.rpartition("\x04")
        key = (context or None, msgid)
        if index is None:
            catalog.entries[key] = text
        else:
            plurals.setdefault(key, {})[index] = text
    for key, forms in plurals.items():
        catalog.entries[key] = tuple(forms[i] for i in sorted(forms))
    return catalog


class _Catalogs:
    """The app's catalogs, shared by every session (FR-3): the files, read
    again when they change, and the dicts given to add_translations."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._folder: Path | None = None
        self._checked = 0.0
        self._stamps: dict[Path, tuple[int, int]] = {}
        self._files: dict[str, Catalog] = {}
        self._errors: dict[str, StreamlitAPIException] = {}
        self._added: dict[str, dict[Key, str | tuple[str, ...]]] = {}
        # The main script's folder, for the server, which reads the catalogs
        # outside any run (see page_langs).
        self.base: Path | None = None

    def folder(self) -> Path:
        context = current()
        script = getattr(context, "main_script_path", None) if context else None
        base = Path(script).parent if script else (self.base or Path.cwd())
        return cast("Path", base / _config.get_option("blitnoi.i18n.localeDir"))

    def _catalog_files(self, folder: Path) -> dict[str, Path]:
        domain = _config.get_option("blitnoi.i18n.domain")
        found: dict[str, Path] = {}
        if not folder.is_dir():
            return found
        for directory in sorted(folder.iterdir()):
            tag = _normalized_or_none(directory.name)
            messages = directory / "LC_MESSAGES"
            if tag is None or not messages.is_dir():
                continue
            for suffix in (".po", ".mo"):
                path = messages / f"{domain}{suffix}"
                if path.is_file():
                    found.setdefault(tag, path)
        return found

    def refresh(self) -> None:
        """Reads the files that changed since the last check, at most every
        0.2 seconds; the next call of each session sees them."""
        now = time.monotonic()
        folder = self.folder()
        with self._lock:
            if folder == self._folder and now - self._checked < _POLLING_SECS:
                return
            self._folder, self._checked = folder, now
            files = self._catalog_files(folder)
            stamps = {}
            for path in files.values():
                try:
                    status = path.stat()
                except OSError:
                    continue
                stamps[path] = (status.st_mtime_ns, status.st_size)
            if stamps == self._stamps:
                return
            self._stamps = stamps
            self._files, self._errors = {}, {}
            for tag, path in files.items():
                try:
                    self._files[tag] = (
                        read_po(path) if path.suffix == ".po" else read_mo(path)
                    )
                except StreamlitAPIException as error:
                    _LOGGER.error("%s", error)  # noqa: TRY400 (the message says it; no trace)
                    self._errors[tag] = error

    def add(self, tag: str, messages: dict[Key, str | tuple[str, ...]]) -> None:
        with self._lock:
            self._added.setdefault(tag, {}).update(messages)

    def locales(self) -> set[str]:
        with self._lock:
            return set(self._files) | set(self._errors) | set(self._added)

    def lookup(self, tag: str, key: Key) -> tuple[Any, Catalog | None] | None:
        """The translation of `key` in `tag`'s catalogs, dicts first, and the
        file catalog whose plural rule applies to it."""
        with self._lock:
            if tag in self._errors:
                raise self._errors[tag]
            added = self._added.get(tag, {})
            if key in added:
                return added[key], None
            catalog = self._files.get(tag)
            if catalog is not None and key in catalog.entries:
                return catalog.entries[key], catalog
        return None

    def context_entries(self, tag: str, context: str) -> dict[str, str]:
        """The translations of `context`'s messages in `tag`'s catalogs,
        dicts first, without plural forms."""
        with self._lock:
            if tag in self._errors:
                raise self._errors[tag]
            catalog = self._files.get(tag)
            found: dict[str, str] = {}
            for entries in (
                self._added.get(tag, {}),
                catalog.entries if catalog else {},
            ):
                for key, value in entries.items():
                    if key[0] == context and isinstance(value, str) and value:
                        found.setdefault(key[1], value)
            return found

    def clear(self) -> None:
        """Forgets everything, for tests."""
        with self._lock:
            self.__init__()  # type: ignore[misc]


catalogs = _Catalogs()


# Locales.


def available_locales() -> tuple[str, ...]:
    """The locales the app has translations for, and the default (FR-4)."""
    catalogs.refresh()
    configured = _config.get_option("blitnoi.i18n.locales") or []
    if configured:
        return tuple(normalize(tag) for tag in configured)
    return tuple(sorted(catalogs.locales() | {default_locale()}))


def default_locale() -> str:
    return normalize(_config.get_option("blitnoi.i18n.defaultLocale"))


def _accept_language(headers: list[tuple[str, str]]) -> list[str]:
    """The tags of an Accept-Language header, by decreasing weight."""
    weighted = []
    for name, value in headers:
        if name.lower() != "accept-language":
            continue
        for position, item in enumerate(value.split(",")):
            tag, _, parameters = item.strip().partition(";")
            weight = 1.0
            match = re.search(r"q\s*=\s*([0-9.]+)", parameters)
            if match:
                try:
                    weight = float(match[1])
                except ValueError:
                    weight = 0.0
            normalized = (
                _normalized_or_none(tag.strip()) if tag.strip() != "*" else None
            )
            if normalized and weight > 0:
                weighted.append((-weight, position, normalized))
        break
    return [tag for _, _, tag in sorted(weighted)]


def _match(tag: str, available: tuple[str, ...]) -> str | None:
    """The available locale a tag matches: itself, else one of its
    language, preferring the bare language (FR-7)."""
    if tag in available:
        return tag
    same = [locale for locale in available if language(locale) == language(tag)]
    if language(tag) in same:
        return language(tag)
    return same[0] if same else None


@dataclass(frozen=True)
class Resolution:
    """A session's locale, and the locales its messages are looked up in."""

    locale: str
    chain: tuple[str, ...]


def _chain(locale: str, matched: str | None) -> tuple[str, ...]:
    candidates = [locale, matched, language(locale), default_locale()]
    return tuple(dict.fromkeys(tag for tag in candidates if tag))


# The locale of the session a computation runs for, off its thread: a cache
# refreshed in the background computes for the viewer whose call found the
# value stale (FR-24); None elsewhere.
pinned: contextvars.ContextVar[Resolution | None] = contextvars.ContextVar(
    "blitnoi_i18n_pinned", default=None
)


def resolve() -> Resolution:
    """The running session's locale (FR-7), or the default outside a run."""
    resolution = pinned.get()
    if resolution is not None:
        return resolution
    context = current()
    available = available_locales()
    default = default_locale()
    if context is None:
        return Resolution(default, _chain(default, None))
    chosen = getattr(context.session_state, _CHOSEN, None)
    if chosen is not None:
        return Resolution(chosen, _chain(chosen, _match(chosen, available)))
    name = _config.get_option("blitnoi.i18n.queryParam")
    if name:
        value = _query_param(context, name)
        tag = _normalized_or_none(value) if value else None
        if tag:
            matched = _match(tag, available)
            if matched:
                return Resolution(tag, _chain(tag, matched))
    browser = []
    if context.context_info is not None and context.context_info[2]:
        browser.append(context.context_info[2])
    browser += _accept_language(context.client_headers or [])
    browser = [tag for tag in (_normalized_or_none(item) for item in browser) if tag]
    # An app with no catalog, which only formats: the browser's own.
    if (
        browser
        and not catalogs.locales()
        and not _config.get_option("blitnoi.i18n.locales")
    ):
        return Resolution(browser[0], _chain(browser[0], None))
    for tag in browser:
        matched = _match(tag, available)
        if matched:
            return Resolution(tag, _chain(tag, matched))
    return Resolution(default, _chain(default, None))


def _query_param(context: Any, name: str) -> str | None:
    params = context.session_state.query_params
    try:
        value = params[name]
    except KeyError:
        return None
    return value if isinstance(value, str) else None


def set_locale(tag: str | None) -> None:
    """Chooses the session's locale, or goes back to resolving it (FR-9)."""
    locale = None if tag is None else normalize(tag)
    configured = _config.get_option("blitnoi.i18n.locales") or []
    if locale is not None and configured:
        allowed = [normalize(item) for item in configured]
        if locale not in allowed:
            raise StreamlitAPIException(
                f"'{locale}' is not one of the app's locales: {', '.join(allowed)}.",
                error_id="i18n-unavailable-locale",
            )
    context = current()
    if context is None:
        return
    changed = getattr(context.session_state, _CHOSEN, None) != locale
    setattr(context.session_state, _CHOSEN, locale)
    if changed and not context.in_callback:
        # The run sent the built-in texts before its script chose another
        # locale: the frontend gets them again, in this run. A callback runs
        # before they go.
        send_builtin_texts(context.session_state)
    name = _config.get_option("blitnoi.i18n.queryParam")
    if name:
        from blitnoi import query_params  # noqa: PLC0415 (import cycle)

        if locale is None:
            if name in query_params:
                del query_params[name]
        else:
            query_params[name] = locale


# Messages.

_warned: set[tuple[str, str | None, str]] = set()
_warned_lock = threading.Lock()
# The cached computation running on this thread, which records whether it
# read the locale (FR-24); None outside one.
reading: contextvars.ContextVar[list[bool] | None] = contextvars.ContextVar(
    "blitnoi_i18n_reading", default=None
)


def touched() -> None:
    """The running code read the locale: a cached computation's result then
    depends on it."""
    watch = reading.get()
    if watch is not None:
        watch.append(True)


def _check_text(name: str, value: Any) -> None:
    if not isinstance(value, str):
        raise StreamlitAPIException(
            f"`{name}` must be a string, not {type(value).__name__}.",
            error_id="i18n-invalid-type",
        )


def _check_count(n: Any) -> None:
    if isinstance(n, bool) or not isinstance(n, int):
        raise StreamlitAPIException(
            f"`n` must be an int, not {type(n).__name__}.",
            error_id="i18n-invalid-type",
        )


def _warn_missing(locale: str, context: str | None, message: str) -> None:
    if not _config.get_option("blitnoi.i18n.warnMissingTranslations"):
        return
    key = (locale, context, message)
    with _warned_lock:
        if key in _warned:
            return
        _warned.add(key)
    where = f" (context {context!r})" if context is not None else ""
    _LOGGER.warning("No translation in %s for %r%s.", locale, message, where)


def _format(text: str, message: str, values: dict[str, Any]) -> str:
    if not values:
        return text
    try:
        return text.format_map(values)
    except KeyError as error:
        raise StreamlitAPIException(
            f"The message '{message}' uses {{{error.args[0]}}}, which was not given.",
            error_id="i18n-missing-value",
        ) from None


def translate(
    context: str | None,
    singular: str,
    plural: str | None = None,
    n: int | None = None,
    values: dict[str, Any] | None = None,
) -> str:
    """A message in the session's locale, or the message itself (FR-6)."""
    from blitnoi import _cldr  # noqa: PLC0415 (only once plurals are needed)

    touched()
    resolution = resolve()
    values = dict(values or {})
    if n is not None:
        values.setdefault("n", n)
    for tag in resolution.chain:
        found = catalogs.lookup(tag, (context, singular))
        if found is None:
            continue
        text, catalog = found
        if isinstance(text, str):
            chosen = text
        elif n is None:
            chosen = text[0]
        elif catalog is not None and catalog.plural is not None:
            chosen = text[min(catalog.plural(n), len(text) - 1)]
        else:
            chosen = text[min(_cldr.plural_index(tag, n), len(text) - 1)]
        return _format(chosen, singular, values)
    _warn_missing(resolution.locale, context, singular)
    if plural is None or n is None:
        return _format(singular, singular, values)
    # The source messages follow the default locale's rule.
    source = singular if _cldr.plural_index(default_locale(), n) == 0 else plural
    return _format(source, singular, values)


def add_translations(tag: Any, messages: Any) -> None:
    """Adds translations to the app's, for every session (FR-5)."""
    from blitnoi import _cldr  # noqa: PLC0415

    locale = normalize(tag)
    if not isinstance(messages, dict):
        raise StreamlitAPIException(
            f"`messages` must be a dict, not {type(messages).__name__}.",
            error_id="i18n-invalid-type",
        )
    entries: dict[Key, str | tuple[str, ...]] = {}
    forms = None
    for key, value in messages.items():
        if isinstance(key, tuple) and len(key) == 2:
            context, message = key
            _check_text("context", context)
        else:
            context, message = None, key
        _check_text("message", message)
        if isinstance(value, tuple):
            for form in value:
                _check_text("translation", form)
            forms = forms if forms is not None else _cldr.plural_count(locale)
            if len(value) != forms:
                raise StreamlitAPIException(
                    f"'{locale}' has {forms} plural forms, but {len(value)} were "
                    f"given for '{message}'.",
                    error_id="i18n-plural-count-mismatch",
                )
        else:
            _check_text("translation", value)
        entries[context, message] = value
    catalogs.add(locale, entries)


def page_langs(script: str) -> tuple[list[str], str, str, bool] | None:
    """What the server needs to declare each page's language in `<html lang>`
    (FR-18): the app's locales, the default, the query parameter, and
    whether a right-to-left locale's page declares `dir="rtl"` too
    (docs/specs/speci_issue_552.md, FR-1); None unless
    `blitnoi.i18n.setHtmlLang` asks for it, which then reads the catalogs at
    startup (FR-3). `setHtmlDir` alone is a configuration error."""
    set_dir = bool(_config.get_option("blitnoi.i18n.setHtmlDir"))
    if not _config.get_option("blitnoi.i18n.setHtmlLang"):
        if set_dir:
            raise StreamlitAPIException(
                "blitnoi.i18n.setHtmlDir needs blitnoi.i18n.setHtmlLang: the page's "
                "direction goes with its language.",
                error_id="i18n-set-html-dir-without-lang",
            )
        return None
    catalogs.base = Path(script).resolve().parent
    return (
        list(available_locales()),
        default_locale(),
        _config.get_option("blitnoi.i18n.queryParam") or "",
        set_dir,
    )


# Streamlit's built-in texts (FR-19 to FR-21): their exact English, in the
# context "blitnoi". docs/i18n/blitnoi-builtins.pot lists them all.
BUILTIN_CONTEXT = "blitnoi"
# What Markdown would read in a translation that goes where Markdown renders.
_MARKDOWN = re.compile(r"([\\`*_{}\[\]<>()#+\-.!|~$])")


def builtin(text: str) -> str | None:
    """The translation of one of Streamlit's built-in texts, when
    `blitnoi.i18n.translateBuiltins` asks for it and the session's locale is
    not English; None otherwise, and without a translation, so that Blitnoï
    sends exactly what Streamlit sends."""
    if not _config.get_option("blitnoi.i18n.translateBuiltins"):
        return None
    touched()
    resolution = resolve()
    if language(resolution.locale) == "en":
        return None
    for tag in resolution.chain:
        if language(tag) == "en":
            break
        found = catalogs.lookup(tag, (BUILTIN_CONTEXT, text))
        if found is not None and isinstance(found[0], str):
            return found[0]
    _warn_missing(resolution.locale, BUILTIN_CONTEXT, text)
    return None


def builtin_texts() -> dict[str, str] | None:
    """Streamlit's built-in texts in the session's language, from each English
    text to its translation, for the patched frontend (FR-21): none when the
    locale is English; None when `blitnoi.i18n.translateBuiltins` is off, which
    leaves the page as Streamlit's."""
    if not _config.get_option("blitnoi.i18n.translateBuiltins"):
        return None
    resolution = resolve()
    texts: dict[str, str] = {}
    for tag in resolution.chain:
        if language(tag) == "en":
            break
        for text, translation in catalogs.context_entries(tag, BUILTIN_CONTEXT).items():
            texts.setdefault(text, translation)
    return texts


# The attribute of a session's SessionState that tells whether its browser
# was given built-in texts, which an English page then takes back.
_TEXTS_SENT = "_blitnoi_i18n_texts_sent"


def send_builtin_texts(session_state: Any) -> None:
    """Gives the patched frontend the built-in texts in the language of the
    run starting, once its callbacks may have chosen it (FR-21): with every
    run, since a page loaded again has forgotten them, and `{}` once they no
    longer apply."""
    from blitnoi import _blitnoi

    try:
        texts = builtin_texts()
    except StreamlitAPIException:
        # A catalog that does not read: the app's own texts show the error.
        return
    if texts is None or not (texts or getattr(session_state, _TEXTS_SENT, False)):
        return
    setattr(session_state, _TEXTS_SENT, bool(texts))
    _blitnoi.set_builtin_texts(_json.dumps(texts, sort_keys=True))


def plain(text: str) -> str:
    """A translation as plain text where Markdown renders (AC-13)."""
    return _MARKDOWN.sub(r"\\\1", text)


def contextual_placeholder(
    options: int, accept_new: bool, *, multiple: bool
) -> tuple[str, bool]:
    """The placeholder Streamlit's frontend shows in a select widget given
    none, and whether it then disables the widget, as its `utils` chunk
    decides: Blitnoï sends the translation instead (FR-21)."""
    if options == 0:
        if accept_new:
            return ("Add options" if multiple else "Add an option"), False
        return "No options to select", True
    if accept_new:
        return (
            "Choose or add options" if multiple else "Choose or add an option"
        ), False
    return ("Choose options" if multiple else "Choose an option"), False


def builtin_default(text: str, default: str, *, markdown: bool = False) -> str:
    """`text`, translated when it is Streamlit's default `default`; as plain
    text where Markdown renders."""
    if text != default:
        return text
    translated = builtin(default)
    if translated is None:
        return text
    return plain(translated) if markdown else translated


def select_placeholder(
    placeholder: str, disabled: bool, *, options: int, accept_new: bool, multiple: bool
) -> tuple[str, bool]:
    """A select widget's placeholder and disabled state, translated when the
    app gave no placeholder; as they were without a translation."""
    if placeholder != "":
        return placeholder, disabled
    text, disables = contextual_placeholder(options, accept_new, multiple=multiple)
    translated = builtin(text)
    if translated is None:
        return placeholder, disabled
    # A placeholder of its own does not disable the widget: Blitnoï does.
    return translated, disabled or disables
