# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Cases common to the Redis, object and custom cache managers."""

import asyncio

import blitnoi as bn
from blitnoi import _caching, _i18n


def check_localized_clear(replica, monkeypatch):
    """Clear one call on a fresh replica, before it has seen any locale."""
    calls = []
    options = {"blitnoi.i18n.locales": ["fr", "de"]}
    replica(**options)
    monkeypatch.setattr(_caching, "_LOCALE_DEPENDENT", set())
    monkeypatch.setattr(_caching, "_LOCALES_KEYED", {})

    @bn.cache_data(show_spinner=False)
    async def title(n):
        calls.append(n)
        return bn.ext.i18n.locale, n

    def read(locale, n):
        token = _i18n.pinned.set(_i18n.Resolution(locale, (locale,)))
        try:
            assert asyncio.run(title(n)) == (locale, n)
        finally:
            _i18n.pinned.reset(token)

    for locale in ("fr", "de"):
        read(locale, 1)
        read(locale, 2)
    replica(**options)
    _caching._LOCALE_DEPENDENT.clear()
    _caching._LOCALES_KEYED.clear()
    title.clear(2)
    replica(**options)
    # A third call discovers the dependency again before reading 1 and 2.
    read("fr", 3)
    calls.clear()
    for locale in ("fr", "de"):
        read(locale, 1)
        read(locale, 2)
    assert calls == [2, 2]
