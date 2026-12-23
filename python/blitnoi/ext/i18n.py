# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï extension: internationalization of apps
(docs/specs/speci_issue_1353.md), as `bn.ext.i18n`: gettext catalogs, or
dicts, translate the app's own texts into each session's locale, which
comes from the app's choice, the query parameter, the browser or the
default.

    import blitnoi as bn

    _ = bn.ext.i18n.gettext
    bn.title(_("Sales dashboard"))
    bn.write(bn.ext.i18n.ngettext("{n} file uploaded", "{n} files uploaded", n))

Catalogs are `locales/<locale>/LC_MESSAGES/messages.po` (or `.mo`) next to
the main script, read as they are, with no compile step, and read again when
they change. A script that does not use `bn.ext.i18n` behaves as on
Streamlit.
"""

from __future__ import annotations

import sys
import types
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any

from blitnoi import _cldr, _i18n

__all__ = [
    "_",
    "add_translations",
    "format_currency",
    "format_date",
    "format_datetime",
    "format_number",
    "format_percent",
    "format_time",
    "gettext",
    "locale_selector",
    "ngettext",
    "npgettext",
    "pgettext",
    "set_locale",
]


def set_locale(locale: str | None) -> None:
    """Blitnoï extension: chooses the session's locale, until the session ends;
    None goes back to the one the browser asks for.

    It takes effect at once, for the rest of the run, without a rerun: call
    it from a widget's callback, or follow it with `st.rerun()`, so that the
    whole page is in the new language. With `blitnoi.i18n.queryParam`, it also
    sets that query parameter, or removes it for None.

        st.button("Français", on_click=bn.ext.i18n.set_locale, args=("fr",))
    """
    _i18n.set_locale(locale)


def gettext(message: str, /, **values: Any) -> str:
    """Blitnoï extension: `message` in the session's locale, or `message`
    itself without a translation. With keyword values, the text is formatted
    with them: `gettext("Hello, {name}", name=user)`.

        _ = bn.ext.i18n.gettext
        st.title(_("Sales dashboard"))
    """
    _i18n._check_text("message", message)  # noqa: SLF001
    return _i18n.translate(None, message, values=values)


_ = gettext


def ngettext(singular: str, plural: str, n: int, /, **values: Any) -> str:
    """Blitnoï extension: the form of a message for `n`, in the session's
    locale, with the locale's plural rule; `{n}` is always available.

        st.write(bn.ext.i18n.ngettext("{n} file", "{n} files", len(files)))
    """
    _i18n._check_text("singular", singular)  # noqa: SLF001
    _i18n._check_text("plural", plural)  # noqa: SLF001
    _i18n._check_count(n)  # noqa: SLF001
    return _i18n.translate(None, singular, plural, n, values)


def pgettext(context: str, message: str, /, **values: Any) -> str:
    """Blitnoï extension: `message` in the session's locale, told apart from
    the same message in another context.

        st.selectbox(_("Region"), ["north", "south"],
                     format_func=lambda r: bn.ext.i18n.pgettext("region", r))
    """
    _i18n._check_text("context", context)  # noqa: SLF001
    _i18n._check_text("message", message)  # noqa: SLF001
    return _i18n.translate(context, message, values=values)


def npgettext(
    context: str, singular: str, plural: str, n: int, /, **values: Any
) -> str:
    """Blitnoï extension: `ngettext` in a context.

    bn.ext.i18n.npgettext("cart", "{n} item", "{n} items", count)
    """
    _i18n._check_text("context", context)  # noqa: SLF001
    _i18n._check_text("singular", singular)  # noqa: SLF001
    _i18n._check_text("plural", plural)  # noqa: SLF001
    _i18n._check_count(n)  # noqa: SLF001
    return _i18n.translate(context, singular, plural, n, values)


def add_translations(locale: str, messages: dict[Any, Any], /) -> None:
    """Blitnoï extension: adds translations for every session, over the
    catalogs' and replacing earlier ones. A key is a message, or a
    (context, message) tuple; a value is a text, or a tuple of the plural
    forms, in the order of the locale's CLDR plural categories: for French,
    "one", "many" (for millions) and "other". Adding the same translations
    on each run is cheap.

        bn.ext.i18n.add_translations("fr", {
            "Sales dashboard": "Tableau de bord des ventes",
            ("region", "north"): "nord",
            "{n} file": ("{n} fichier", "{n} de fichiers", "{n} fichiers"),
        })
    """
    _i18n.add_translations(locale, messages)


if TYPE_CHECKING:
    # The properties of _Module, below, for the type checkers and the editors.
    locale: str
    direction: str
    available_locales: tuple[str, ...]


def _locale() -> str:
    _i18n.touched()
    return _i18n.resolve().locale


def format_number(
    value: Any, *, decimals: int | None = None, grouping: bool = True
) -> str:
    """Blitnoï extension: a number as the session's locale writes it, from
    CLDR: `format_number(1234.5)` is "1 234,5" in French. `decimals` fixes
    the digits after the point (None: up to 3), rounded half to even.
    Unlike the browser's own formatting, this string is made on the server.
    """
    return _cldr.format_number(_locale(), value, decimals, grouping)


def format_percent(value: Any, *, decimals: int = 0) -> str:
    """Blitnoï extension: a ratio as a percentage in the session's locale:
    `format_percent(0.256)` is "26 %" in French."""
    return _cldr.format_percent(_locale(), value, decimals)


def format_currency(value: Any, currency: str, *, decimals: int | None = None) -> str:
    """Blitnoï extension: an amount of `currency`, an ISO 4217 code, in the
    session's locale: `format_currency(1234.5, "EUR")` is "1 234,50 €" in
    French and "€1,234.50" in American English. `decimals` defaults to the
    currency's minor unit."""
    return _cldr.format_currency(_locale(), value, currency, decimals)


def _viewer_time(value: datetime) -> datetime:
    """An aware datetime, in the viewer's time zone when the browser told it."""
    if value.tzinfo is None:
        return value
    from blitnoi import context  # noqa: PLC0415 (import cycle)

    zone = context.timezone
    if zone:
        try:
            from zoneinfo import ZoneInfo  # noqa: PLC0415

            return value.astimezone(ZoneInfo(zone))
        except (KeyError, ValueError):
            pass
    return value


def _moment(value: Any, name: str) -> Any:
    if hasattr(value, "to_pydatetime"):
        value = value.to_pydatetime()  # a pandas Timestamp
    if isinstance(value, datetime):
        return _viewer_time(value)
    if isinstance(value, (date, time)):
        return value
    from blitnoi.errors import StreamlitAPIException  # noqa: PLC0415

    raise StreamlitAPIException(
        f"`value` must be a date, a time or a datetime for {name}, not "
        f"{type(value).__name__}.",
        error_id="i18n-invalid-type",
    )


def format_date(value: Any, *, style: str = "medium") -> str:
    """Blitnoï extension: a date in the session's locale, in the style
    "short", "medium", "long" or "full" (with the weekday):
    `format_date(date(2026, 9, 12), style="long")` is "12 septembre 2026" in
    French. A datetime gives its date, in the viewer's time zone if aware."""
    moment = _moment(value, "format_date")
    if isinstance(moment, time):
        moment = _moment(object(), "format_date")
    return _cldr.format_date(_locale(), moment.year, moment.month, moment.day, style)


def format_time(value: Any, *, style: str = "short") -> str:
    """Blitnoï extension: a time of day in the session's locale, in the style
    "short", "medium", "long" or "full"; seconds show from "medium" on:
    `format_time(time(14, 5))` is "14:05" in French and "2:05 PM" in
    American English."""
    moment = _moment(value, "format_time")
    if isinstance(moment, datetime):
        moment = moment.time()
    elif isinstance(moment, date):
        moment = _moment(object(), "format_time")
    return _cldr.format_time(
        _locale(), moment.hour, moment.minute, moment.second, style
    )


def format_datetime(value: Any, *, style: str = "medium") -> str:
    """Blitnoï extension: a date and time of day in the session's locale, in
    the viewer's time zone when the datetime is aware and the browser told
    it; a date alone stands for its midnight."""
    moment = _moment(value, "format_datetime")
    if isinstance(moment, time):
        moment = _moment(object(), "format_datetime")
    stamp = (
        moment
        if isinstance(moment, datetime)
        else datetime(moment.year, moment.month, moment.day)
    )
    parts = (
        stamp.year,
        stamp.month,
        stamp.day,
        stamp.hour,
        stamp.minute,
        stamp.second,
    )
    return _cldr.format_datetime(_locale(), parts, style)


def locale_selector(
    label: str,
    *,
    locales: Any = None,
    format_func: Any = None,
    key: str | None = None,
    **kwargs: Any,
) -> str:
    """Blitnoï extension: a language picker, an ordinary `st.selectbox` of
    `locales` (the app's available locales by default), each named in its
    own language, whose value is the session's locale. Choosing one calls
    `set_locale` in the widget's callback, so that the whole next run is in
    the new language. The key defaults to "blitnoi_i18n_locale", which keeps
    the widget across the switch. The other keyword arguments are
    `st.selectbox`'s.

        bn.ext.i18n.locale_selector(_("Language"), key="lang")
    """
    import blitnoi as bn  # noqa: PLC0415 (import cycle)

    options = [
        _i18n.normalize(tag)
        for tag in (_i18n.available_locales() if locales is None else locales)
    ]
    key = "blitnoi_i18n_locale" if key is None else key
    current = _locale()
    matched = _i18n._match(current, tuple(options))  # noqa: SLF001
    callback = kwargs.pop("on_change", None)
    args = kwargs.pop("args", None) or ()
    callback_kwargs = kwargs.pop("kwargs", None) or {}

    def switch() -> None:
        _i18n.set_locale(bn.session_state[key])
        if callback is not None:
            callback(*args, **callback_kwargs)

    chosen: str = bn.selectbox(
        label,
        options,
        index=options.index(matched) if matched in options else 0,
        format_func=format_func or _cldr.autonym,
        key=key,
        on_change=switch,
        **kwargs,
    )
    return chosen


class _Module(types.ModuleType):
    """The module, with its read-only properties."""

    @property
    def locale(self) -> str:
        """Blitnoï extension: the session's locale, as a BCP 47 tag such as
        "fr-CA". Unlike `st.context.locale`, it follows `set_locale`."""
        _i18n.touched()
        return _i18n.resolve().locale

    @property
    def direction(self) -> str:
        """Blitnoï extension: "rtl" when the session's locale is written from
        right to left, as Arabic or Hebrew, "ltr" otherwise. It changes
        nothing by itself: use it in your own HTML,
        `st.html(f'<div dir="{bn.ext.i18n.direction}">...</div>')`."""
        return "rtl" if _cldr.is_right_to_left(_locale()) else "ltr"

    @property
    def available_locales(self) -> tuple[str, ...]:
        """Blitnoï extension: the locales the app has translations for, and
        `blitnoi.i18n.defaultLocale`; or `blitnoi.i18n.locales` when set."""
        return _i18n.available_locales()

    def __setattr__(self, name: str, value: Any) -> None:
        if name in {"locale", "direction", "available_locales"}:
            raise AttributeError(f"bn.ext.i18n.{name} is read-only")
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _Module
