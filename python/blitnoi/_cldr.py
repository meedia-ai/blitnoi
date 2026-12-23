# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""CLDR data for internationalization (docs/specs/speci_issue_1353.md),
from ICU4X's compiled data in the Rust extension (`crates/blitnoi-py/src/cldr.rs`):
it needs no locale installed on the server, and no Python dependency.

Numbers reach the extension as decimal strings, rounded here, half to even
as CLDR does, so that no float rounding shows."""

from __future__ import annotations

import decimal
import functools
import math
from typing import Any, cast

from blitnoi import _blitnoi
from blitnoi.errors import StreamlitAPIException

# ISO 4217's active codes, and the number of digits after the point of those
# whose minor unit is not a hundredth (none: the precious metals and
# testing codes).
_CURRENCIES = frozenset(
    """
    AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND
    BOB BOV BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU
    CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP
    GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES
    KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD
    MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR
    PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD
    SHP SLE SLL SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD
    TZS UAH UGX USD USN UYI UYU UYW UZS VED VES VND VUV WST XAF XAG XAU XBA
    XBB XBC XBD XCD XCG XDR XOF XPD XPF XPT XSU XTS XUA XXX YER ZAR ZMW ZWG
    ZWL
    """.split()
)
_MINOR_DIGITS = {
    **dict.fromkeys(
        "BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF".split(), 0
    ),
    **dict.fromkeys("XAG XAU XBA XBB XBC XBD XDR XPD XPT XSU XTS XUA XXX".split(), 0),
    **dict.fromkeys("BHD IQD JOD KWD LYD OMR TND".split(), 3),
    **dict.fromkeys("CLF UYW".split(), 4),
}
STYLES = ("short", "medium", "long", "full")


@functools.lru_cache(maxsize=256)
def plural_count(locale: str) -> int:
    """How many plural forms `locale` has, in CLDR's order of categories."""
    return _blitnoi.cldr_plural_count(locale)


def plural_index(locale: str, n: int) -> int:
    """The index of the plural form of `n` in `locale`."""
    return _blitnoi.cldr_plural_index(locale, n)


def _number(value: Any) -> decimal.Decimal:
    if hasattr(value, "item") and not isinstance(value, (int, float, decimal.Decimal)):
        value = value.item()  # a NumPy scalar
    if isinstance(value, decimal.Decimal) and value.is_finite():
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return decimal.Decimal(value)
    if isinstance(value, float) and math.isfinite(value):
        # `float.__repr__`: a NumPy float is a float whose own repr is
        # `np.float64(...)`, which Decimal does not read.
        return decimal.Decimal(float.__repr__(value))
    raise StreamlitAPIException(
        f"`value` must be a finite number, not {type(value).__name__}.",
        error_id="i18n-invalid-type",
    )


def _digits(value: decimal.Decimal, places: int, *, trim: bool = False) -> str:
    """`value` rounded to `places` digits after the point, half to even, as
    a plain decimal string; `trim` drops the trailing zeros."""
    with decimal.localcontext(prec=200):
        rounded = value.quantize(
            decimal.Decimal(1).scaleb(-places), rounding=decimal.ROUND_HALF_EVEN
        )
    text = format(rounded, "f")
    if trim and "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _places(decimals: Any) -> int | None:
    if decimals is None:
        return None
    if isinstance(decimals, bool) or not isinstance(decimals, int) or decimals < 0:
        raise StreamlitAPIException(
            f"`decimals` must be an int of 0 or more, not {decimals!r}.",
            error_id="i18n-invalid-type",
        )
    return decimals


def format_number(locale: str, value: Any, decimals: Any, grouping: bool) -> str:
    places = _places(decimals)
    number = _number(value)
    text = _digits(number, 3, trim=True) if places is None else _digits(number, places)
    return _blitnoi.cldr_format_number(locale, text, bool(grouping))


def format_percent(locale: str, value: Any, decimals: Any) -> str:
    places = _places(decimals) or 0
    return _blitnoi.cldr_format_percent(locale, _digits(_number(value) * 100, places))


def format_currency(locale: str, value: Any, currency: Any, decimals: Any) -> str:
    code = currency.upper() if isinstance(currency, str) else currency
    if code not in _CURRENCIES:
        raise StreamlitAPIException(
            f"'{currency}' is not an ISO 4217 currency code.",
            error_id="i18n-invalid-currency",
        )
    places = _places(decimals)
    places = _MINOR_DIGITS.get(code, 2) if places is None else places
    return _blitnoi.cldr_format_currency(locale, _digits(_number(value), places), code)


def check_style(style: Any) -> str:
    if style not in STYLES:
        raise StreamlitAPIException(
            "`style` must be one of 'short', 'medium', 'long' or 'full', not "
            f"'{style}'.",
            error_id="i18n-invalid-style",
        )
    return cast("str", style)


def format_date(locale: str, year: int, month: int, day: int, style: str) -> str:
    return _blitnoi.cldr_format_date(locale, year, month, day, check_style(style))


def format_time(locale: str, hour: int, minute: int, second: int, style: str) -> str:
    return _blitnoi.cldr_format_time(locale, hour, minute, second, check_style(style))


def format_datetime(
    locale: str, parts: tuple[int, int, int, int, int, int], style: str
) -> str:
    return _blitnoi.cldr_format_datetime(locale, *parts, check_style(style))


@functools.lru_cache(maxsize=256)
def autonym(locale: str) -> str:
    """The locale's name in its own language, capitalized as a menu item:
    "Français", "日本語", "Português (Brasil)"."""
    name = _blitnoi.cldr_autonym(locale)
    return name[:1].upper() + name[1:]


@functools.lru_cache(maxsize=256)
def is_right_to_left(locale: str) -> bool:
    return _blitnoi.cldr_is_right_to_left(locale)
