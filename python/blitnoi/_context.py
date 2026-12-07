# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Parts adapted from Streamlit 1.66's `streamlit.runtime.context` and
# `streamlit.util` for Blitnoï.
"""`st.context`: what the browser tells of the viewer, as Streamlit 1.66
shows it: the headers and cookies of the request that opened its
connection, its address, and what it sends with each run (time zone,
locale, URL, theme, whether the app is embedded)."""

from __future__ import annotations

import functools
from collections.abc import Iterable, Iterator, Mapping
from http import cookies as http_cookies
from types import MappingProxyType
from typing import Any, Literal, cast

from blitnoi._state import current

_CONTEXT_KEYS = frozenset(
    {
        "headers",
        "cookies",
        "theme",
        "timezone",
        "timezone_offset",
        "locale",
        "url",
        "ip_address",
        "is_embedded",
    }
)
# The fields of RunContext.context_info, in order.
_TIMEZONE, _TIMEZONE_OFFSET, _LOCALE, _URL, _IS_EMBEDDED, _COLOR_SCHEME = range(6)


@functools.lru_cache
def _normalize_header(name: str) -> str:
    """A header name as HTTP writes it, such as `Content-Type`."""
    return "-".join(w.capitalize() for w in name.split("-"))


class AttributeDictionary(dict[Any, Any]):  # noqa: FURB189 (Streamlit's: a dict with attributes)
    """A dict whose items are its attributes too."""

    def __getattr__(self, key: str) -> Any:
        try:
            item = self.__getitem__(key)
            return AttributeDictionary(item) if isinstance(item, dict) else item
        except KeyError as err:
            raise AttributeError(
                f"'{type(self).__name__}' object has no attribute '{key}'"
            ) from err

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


class StreamlitTheme(AttributeDictionary):
    """The theme of the viewer's browser: its `type` is "dark" or "light"."""

    type: Literal["dark", "light"] | None

    def __init__(self, theme_info: dict[str, str | None]) -> None:
        super().__init__(theme_info)

    @classmethod
    def from_context_info(cls, context_dict: dict[str, str | None]) -> StreamlitTheme:
        return cls(context_dict)


class StreamlitHeaders(Mapping[str, str]):
    """Headers by name, in any case; `get_all` has all the values of one."""

    def __init__(self, headers: Iterable[tuple[str, str]]) -> None:
        dict_like_headers: dict[str, list[str]] = {}
        for key, value in headers:
            dict_like_headers.setdefault(_normalize_header(key), []).append(value)
        self._headers = dict_like_headers

    def get_all(self, key: str) -> list[str]:
        return list(self._headers.get(_normalize_header(key), []))

    def __getitem__(self, key: str) -> str:
        try:
            return self._headers[_normalize_header(key)][0]
        except LookupError:
            raise KeyError(key) from None

    def __len__(self) -> int:
        return len(self._headers)

    def __iter__(self) -> Iterator[str]:
        return iter(self._headers)

    def to_dict(self) -> dict[str, str]:
        return {key: self[key] for key in self}


class StreamlitCookies(Mapping[str, str]):
    """Cookies by name."""

    def __init__(self, cookies: Mapping[str, str]) -> None:
        self._cookies = MappingProxyType(cookies)

    def __getitem__(self, key: str) -> str:
        return self._cookies[key]

    def __len__(self) -> int:
        return len(self._cookies)

    def __iter__(self) -> Iterator[str]:
        return iter(self._cookies)

    def to_dict(self) -> dict[str, str]:
        return dict(self._cookies)


def _parse_cookies(cookie_string: str) -> dict[str, str]:
    """The cookies of a `Cookie` header, as Starlette reads them, which
    Streamlit's server uses: as browsers do, not as RFC 6265 says."""
    cookie_dict: dict[str, str] = {}
    for chunk in cookie_string.split(";"):
        if "=" in chunk:
            key, val = chunk.split("=", 1)
        else:
            # An empty name, as browsers take it.
            key, val = "", chunk
        key, val = key.strip(), val.strip()
        if key or val:
            cookie_dict[key] = http_cookies._unquote(val)  # noqa: SLF001
    return cookie_dict


def _context_info(field: int) -> Any:
    context = current()
    if context is None or context.context_info is None:
        return None
    return context.context_info[field]


def _trim_page_path(url: str, pages: Any) -> str:
    """The app's URL, without the path of the page it shows."""
    url = url.removesuffix("/")
    for page in pages.get_pages().values():
        page_url = page.get("url_pathname", "")
        if page_url and url.endswith(page_url):
            return url.removesuffix(page_url)
    return url


def _add_page_path(url: str, pages: Any) -> str:
    """The URL of the page the app shows now."""
    url = url.removesuffix("/")
    page = pages.get_pages().get(pages.current_page_script_hash)
    if page is not None and page.get("url_pathname", ""):
        return f"{url}/{page['url_pathname']}"
    return url


class ContextProxy:
    """`st.context`: read-only; empty outside a script run."""

    # Not iterable, though it has __getitem__.
    __iter__ = None

    @property
    def headers(self) -> StreamlitHeaders:
        context = current()
        return StreamlitHeaders(context.client_headers if context is not None else [])

    @property
    def cookies(self) -> StreamlitCookies:
        context = current()
        if context is None:
            return StreamlitCookies({})
        # The first Cookie header, as Starlette reads it.
        cookie_header = next(
            (v for k, v in context.client_headers if k.lower() == "cookie"), None
        )
        return StreamlitCookies(_parse_cookies(cookie_header) if cookie_header else {})

    @property
    def theme(self) -> StreamlitTheme:
        context = current()
        if context is None or context.context_info is None:
            return StreamlitTheme({"type": None})
        return StreamlitTheme.from_context_info(
            {"type": context.context_info[_COLOR_SCHEME]}
        )

    @property
    def timezone(self) -> str | None:
        return cast("str | None", _context_info(_TIMEZONE))

    @property
    def timezone_offset(self) -> int | None:
        return cast("int | None", _context_info(_TIMEZONE_OFFSET))

    @property
    def locale(self) -> str | None:
        return cast("str | None", _context_info(_LOCALE))

    @property
    def url(self) -> str | None:
        context = current()
        if context is None or context.context_info is None:
            return None
        url = context.context_info[_URL]
        if url is None:
            # A client that did not send it (AppTest.context).
            return None
        if context.pages is None:
            return cast("str | None", url.removesuffix("/"))
        return _add_page_path(_trim_page_path(url, context.pages), context.pages)

    @property
    def ip_address(self) -> str | None:
        context = current()
        if context is None or context.remote_ip in {"::1", "127.0.0.1"}:
            # As in Streamlit, the app's own machine has no address to show.
            return None
        return context.remote_ip

    @property
    def is_embedded(self) -> bool | None:
        return cast("bool | None", _context_info(_IS_EMBEDDED))

    def __getitem__(self, key: str) -> Any:
        if key not in _CONTEXT_KEYS:
            raise KeyError(
                f'st.context has no key "{key}". '
                f"Valid keys are: {', '.join(sorted(_CONTEXT_KEYS))}."
            )
        return getattr(self, key)

    def __contains__(self, key: object) -> bool:
        return key in _CONTEXT_KEYS
