# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï extension: the interface of `st.cache_data`'s storage, as
Streamlit 1.66 defines it, which custom backends of the shared cache
implement (docs/specs/speci_issue_5849.md, FR-24).

A manager's `create(context)` makes one storage per cached function. A
storage keeps opaque bytes: Blitnoï gives it keys whose function key holds
the app's namespace and the entry format (`context.function_key` is
`blitnoi:<namespace>:<format>:<function key>`), and values it signed. It is
selected with `blitnoi.cache.backend = "custom"` and
`blitnoi.cache.storageManager = "package.module:factory"`, or with
`st.App(..., cache_storage_manager=...)`. Objects are checked by their
methods, not their class: an adapter written for Streamlit works as it is.

`RedisCacheStorageManager` and `ObjectStoreCacheStorageManager` are the
built-in backends, which `blitnoi.cache.backend = "redis"` and
`"objectstore"` select, and which `st.App` takes too.
"""

from blitnoi._cache_storage import (
    CacheStorage,
    CacheStorageContext,
    CacheStorageError,
    CacheStorageKeyNotFoundError,
    CacheStorageManager,
    InvalidCacheStorageContextError,
)
from blitnoi._shared_cache import (
    ObjectStoreCacheStorageManager,
    RedisCacheStorageManager,
)

__all__ = [
    "CacheStorage",
    "CacheStorageContext",
    "CacheStorageError",
    "CacheStorageKeyNotFoundError",
    "CacheStorageManager",
    "InvalidCacheStorageContextError",
    "ObjectStoreCacheStorageManager",
    "RedisCacheStorageManager",
]
