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
# Parts adapted from Streamlit's
# `streamlit.runtime.caching.storage.cache_storage_protocol` for Blitnoï.
"""The storage of `st.cache_data`'s entries, in the form of Streamlit 1.67's
`runtime/caching/storage` (docs/specs/speci_issue_5849.md, H1): a manager
makes one storage per cached function, which keeps its pickled entries as
bytes. Blitnoï's own storage, in memory and in files with `persist="disk"`,
is in `_caching`."""

from __future__ import annotations

import dataclasses
from typing import Literal


class CacheStorageError(Exception):
    """Base exception raised by the cache storage."""


class CacheStorageKeyNotFoundError(CacheStorageError):
    """Raised when the key is not found in the cache storage."""


class InvalidCacheStorageContextError(CacheStorageError):
    """Raised when a cache storage manager cannot work with a context."""


@dataclasses.dataclass(frozen=True)
class CacheStorageContext:
    """What a storage is made for: the function's key and name, how long its
    entries live, how many it keeps, whether they persist, and the pickled
    bytes it keeps in memory at most (`max_size_bytes`, None for no limit).
    As in Streamlit, a custom storage honors `max_size_bytes` only if it
    evicts by size itself."""

    function_key: str
    function_display_name: str
    ttl_seconds: float | None = None
    max_entries: int | None = None
    persist: Literal["disk"] | None = None
    max_size_bytes: int | None = None


class CacheStorage:
    """The entries of one cached function, as bytes. Several threads may
    call a storage at once."""

    def has(self, key: str) -> bool:
        try:
            self.get(key)
        except CacheStorageKeyNotFoundError:
            return False
        return True

    def get(self, key: str) -> bytes:
        """The entry, or `CacheStorageKeyNotFoundError`."""
        raise NotImplementedError

    def set(self, key: str, value: bytes) -> None:
        raise NotImplementedError

    def delete(self, key: str) -> None:
        raise NotImplementedError

    def clear(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        """Releases what the storage holds, once it is replaced."""


class CacheStorageManager:
    """Makes the storages of cached functions."""

    def create(self, context: CacheStorageContext) -> CacheStorage:
        raise NotImplementedError

    def clear_all(self) -> None:
        raise NotImplementedError

    def check_context(self, context: CacheStorageContext) -> None:
        """Checks a function's parameters when it is decorated."""
