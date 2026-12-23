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
# Parts adapted from Streamlit 1.67's `streamlit.runtime.caching.cache_utils`,
# `streamlit.runtime.caching.hashing`, `streamlit.runtime.caching.cache_errors`,
# `streamlit.runtime.caching.ttl_cache` and
# `streamlit.runtime.caching.storage.in_memory_cache_storage_wrapper` for
# Blitnoï.
"""`st.cache_data` and `st.cache_resource`, with the behavior of Streamlit 1.67.

A cached function's arguments are hashed into a key. On a miss, the function
runs, under a lock per key and with a spinner, and the elements it shows are
recorded, so that a hit shows them again. `st.cache_data` keeps a pickled
copy of the value, so that each call gets its own; `st.cache_resource` keeps
the value itself, shared by all calls. Caches live in memory, shared by the
sessions of the process, or kept per session with `scope="session"`.
"""

from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import contextlib
import contextvars
import dataclasses
import datetime
import functools
import hashlib
import inspect
import io
import linecache
import logging
import math
import os
import pickle
import re
import struct
import sys
import tempfile
import threading
import time
import types
import uuid
import weakref
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterator, MutableMapping
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Concatenate,
    Generic,
    Literal,
    ParamSpec,
    Protocol,
    TypeVar,
    cast,
    overload,
)

from blitnoi import (
    _agent_spec,
    _blitnoi,
    _byte_util,
    _cache_metrics,
    _docs,
    _global_cache_budget,
    _observability,
    _skeleton_slot,
)
from blitnoi._array_hash import update_array_bytes
from blitnoi._cache_storage import (
    CacheStorage,
    CacheStorageContext,
    CacheStorageError,
    CacheStorageKeyNotFoundError,
    CacheStorageManager,
)
from blitnoi._dataframe_util import is_pydantic_model, is_unevaluated
from blitnoi._disk_files import DiskUploadedFile
from blitnoi._state import current
from blitnoi.errors import (
    MarkdownFormattedException,
    StreamlitAPIException,
    StreamlitAPIWarning,
    StreamlitBadTimeStringError,
    StreamlitIncompatibleParametersError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi import _shared_cache

_LOGGER = logging.getLogger(__name__)
_TIMER = time.monotonic
_DATA, _RESOURCE = "cache_data", "cache_resource"
CACHE_DOCS_URL = "https://docs.streamlit.io/develop/concepts/architecture/caching"
# Large DataFrames and arrays are hashed from a sample of their rows.
_PANDAS_ROWS_LARGE = 50_000
_PANDAS_SAMPLE_SIZE = 10_000
_NP_SIZE_LARGE = 500_000
_NP_SAMPLE_SIZE = 100_000
_NP_SAMPLE_BLOCK_BYTES = 256 * 1024
_SAMPLE_SEED = 0
# What an entry is pickled with: protocol 5, which every Python since 3.8
# reads, rather than the default 4, which writes a frame or an array more
# slowly, or `HIGHEST_PROTOCOL`, which a newer interpreter could raise
# above what the replicas sharing a store read.
_PICKLE_PROTOCOL = 5
# Where a hashed object refers to itself.
_CYCLE_PLACEHOLDER = b"streamlit-57R34ML17-hesamagicalponyflyingthroughthesky-CYCLE"

# Whether a cached function is running, in which case elements are recorded.
in_cached_function: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "in_cached_function", default=False
)


# Errors, with Streamlit's messages.


def _func_name_md(func: Any) -> str:
    if hasattr(func, "__name__"):
        return f"`{func.__name__}()`"
    if hasattr(type(func), "__name__"):
        return f"`{type(func).__name__}`"
    return f"`{type(func)}`"


def _return_value_type(value: Any) -> str:
    if hasattr(value, "__module__") and hasattr(type(value), "__name__"):
        return f"`{value.__module__}.{type(value).__name__}`"
    return _func_name_md(value)


def _qualified_type_name(value: Any) -> str:
    return f"{type(value).__module__}.{type(value).__qualname__}"


class UnhashableTypeError(Exception):
    pass


class CacheKeyNotFoundError(Exception):
    pass


class CacheError(Exception):
    pass


class UnhashableParamError(StreamlitAPIException):
    def __init__(
        self,
        cache_type: str,
        func: Callable[..., Any],
        arg_name: str | None,
        arg_value: Any,
        orig_exc: BaseException,
    ) -> None:
        arg_name_str = arg_name if arg_name is not None else "(unnamed)"
        func_name = func.__name__ if hasattr(func, "__name__") else "unknown"
        replacement = f"_{arg_name}" if arg_name is not None else "_arg"
        super().__init__(
            f"\nCannot hash argument '{arg_name_str}' (of type "
            f"`{_qualified_type_name(arg_value)}`) in '{func_name}'.\n\n"
            "To address this, you can tell Streamlit not to hash this argument by "
            "adding a\nleading underscore to the argument's name in the function "
            f"signature:\n\n```\n@st.{cache_type}\ndef {func_name}({replacement}, "
            "...):\n    ...\n```\n            ".strip("\n")
        )
        self.with_traceback(orig_exc.__traceback__)


class CacheReplayClosureError(StreamlitAPIException):
    def __init__(self, cache_type: str, cached_func: Callable[..., Any]) -> None:
        name = _func_name_md(cached_func)
        super().__init__(
            f"\nWhile running {name}, a streamlit element is called on some layout "
            "block\ncreated outside the function. This is incompatible with replaying "
            "the cached\neffect of that element, because the referenced block might "
            "not exist when\nthe replay happens.\n\nHow to fix this:\n* Move the "
            f"creation of that layout block inside {name}.\n* Move the call to the streamlit "
            f"element outside of {name}.\n* Remove the `@st.{cache_type}` decorator "
            f"from {name}.\n            ".strip("\n")
        )


class CachedFunctionReturnedAwaitableError(StreamlitAPIException):
    """A synchronous cached function returned an awaitable, such as a
    coroutine it did not await, or an object with `__await__`."""

    def __init__(self, cache_type: str, func: Callable[..., Any], value: Any) -> None:
        super().__init__(
            f"{_func_name_md(func)} is a synchronous function decorated with "
            f"`st.{cache_type}`, but it returned an awaitable of type "
            f"`{_qualified_type_name(value)}`. The function may have returned an "
            "asynchronous operation without awaiting it, or the returned object may "
            "itself be awaitable.\n\n"
            "Return a non-awaitable value instead. Prefer defining the cached function "
            "with `async def` and `await` the operation; note that `async def` cached "
            'functions require `refresh_mode="foreground"`.'
        )


def _reject_awaitable(cache_type: str, func: Callable[..., Any], value: Any) -> None:
    """Raise if a synchronous cached function returned an awaitable, as
    Streamlit 1.66 does. A coroutine not yet started is closed, so that Python
    does not warn it was never awaited; whoever started any other one owns
    it."""
    if not inspect.isawaitable(value):
        return
    if (
        inspect.iscoroutine(value)
        and inspect.getcoroutinestate(value) == inspect.CORO_CREATED
    ):
        value.close()
    raise CachedFunctionReturnedAwaitableError(cache_type, func, value)


class UnserializableReturnValueError(MarkdownFormattedException):
    def __init__(self, func: Callable[..., Any], return_value: Any) -> None:
        super().__init__(
            "\n            Cannot serialize the return value (of type "
            f"{_return_value_type(return_value)})\n            in "
            f"{_func_name_md(func)}. `st.cache_data` uses\n            "
            "[pickle](https://docs.python.org/3/library/pickle.html) to serialize "
            "the\n            function's return value and safely store it in the "
            "cache\n            without mutating the original object. Please "
            "convert the return value to a\n            pickle-serializable type. If "
            "you want to cache unserializable objects such\n            as database "
            "connections or Tensorflow sessions, use `st.cache_resource`\n"
            f"            instead (see [our docs]({CACHE_DOCS_URL}) for differences)."
        )


class UnevaluatedDataFrameError(StreamlitAPIException):
    pass


class UserHashError(StreamlitAPIException):
    def __init__(
        self,
        orig_exc: BaseException,
        object_to_hash: Any,
        hash_func: Callable[[Any], Any],
        cache_type: str | None = None,
    ) -> None:
        # The error shows as the user's own, from their hash function.
        self.alternate_name = type(orig_exc).__name__
        source = _hash_stacks.current.hash_source
        if source is None:
            object_desc = "something"
        elif hasattr(source, "__name__"):
            object_desc = f"`{source.__name__}()`"
        else:
            object_desc = "a function"
        decorator = f"@st.{cache_type}" if cache_type else ""
        name = (
            f"`{hash_func.__name__}()`"
            if hasattr(hash_func, "__name__")
            else "a function"
        )
        super().__init__(
            f"\n{orig_exc}\n\nThis error is likely due to a bug in {name}, which is a\n"
            f"user-defined hash function that was passed into the `{decorator}` "
            f"decorator of\n{object_desc}.\n\n{name} failed when hashing an object "
            f"of type\n`{_qualified_type_name(object_to_hash)}`.  If you don't know "
            "where that object is coming from,\ntry looking at the hash chain below "
            "for an object that you do recognize, then\npass that to `hash_funcs` "
            f"instead:\n\n```\n{_hash_stacks.current.pretty_print()}\n```\n\nIf you "
            "think this is actually a Streamlit bug, please\n[file a bug report here]"
            "(https://github.com/streamlit/streamlit/issues/new/choose).\n".strip("\n")
        )
        self.with_traceback(orig_exc.__traceback__)


class CachedWidgetWarning(StreamlitAPIWarning):
    def __init__(self) -> None:
        super().__init__(
            "\nYour script uses a widget command in a cached function\n(function "
            "decorated with `@st.cache_data` or `@st.cache_resource`).\nThis code "
            'will only be called when we detect a cache "miss",\nwhich can lead to '
            "unexpected results.\n\nTo fix this, move all widget commands outside "
            "the cached function.\n"
        )


def check_cache_replay_rules() -> None:
    """Warns about widgets in cached functions, which only run on a miss."""
    if in_cached_function.get():
        from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)

        warning = CachedWidgetWarning()
        _LOGGER.warning("%s", warning, stack_info=True)
        main_dg.exception(warning)


# Durations.


@overload
def time_to_seconds(t: Any, *, coerce_none_to_inf: Literal[True] = ...) -> float: ...


@overload
def time_to_seconds(t: Any, *, coerce_none_to_inf: bool) -> float | None: ...


def time_to_seconds(t: Any, *, coerce_none_to_inf: bool = True) -> float | None:
    """A `ttl` in seconds: a number, a timedelta, or a string such as "1h"."""
    if coerce_none_to_inf and t is None:
        return math.inf
    if isinstance(t, datetime.timedelta):
        return t.total_seconds()
    if isinstance(t, str):
        import numpy as np
        import pandas as pd

        try:
            seconds: float = pd.Timedelta(t).total_seconds()
        except ValueError as error:
            raise StreamlitBadTimeStringError(t) from error
        if np.isnan(seconds):
            raise StreamlitBadTimeStringError(t)
        return seconds
    # A number, or None that is not coerced: as given.
    seconds_or_none: float | None = t
    return seconds_or_none


# Hashing, as Streamlit hashes arguments and functions.


class _Hasher(Protocol):
    """What the caches ask of a hashlib object."""

    def update(self, data: bytes | memoryview, /) -> None: ...
    def digest(self) -> bytes: ...
    def hexdigest(self) -> str: ...


def _fast_hasher() -> _Hasher:
    try:
        return hashlib.blake2b(digest_size=16, usedforsecurity=False)
    except (TypeError, ValueError):
        return hashlib.new("md5", usedforsecurity=False)


class _HashStack:
    def __init__(self) -> None:
        self._stack: OrderedDict[int, Any] = OrderedDict()
        self.hash_source: Callable[..., Any] | None = None

    def push(self, value: Any) -> None:
        self._stack[id(value)] = value

    def pop(self) -> None:
        self._stack.popitem()

    def __contains__(self, value: Any) -> bool:
        return id(value) in self._stack

    def __bool__(self) -> bool:
        return bool(self._stack)

    def pretty_print(self) -> str:
        def to_str(value: Any) -> str:
            try:
                return f"Object of type {_qualified_type_name(value)}: {value}"
            except Exception:  # noqa: BLE001
                return "<Unable to convert item to string>"

        return "\n".join(to_str(value) for value in reversed(self._stack.values()))


class _HashStacks(threading.local):
    def __init__(self) -> None:
        self.current = _HashStack()


_hash_stacks = _HashStacks()


# The cached functions whose results depend on the session's locale, by
# function key: those that read it through bn.ext.i18n once
# (docs/specs/speci_issue_1353.md, FR-24). The others keep Streamlit's keys.
_LOCALE_DEPENDENT: set[str] = set()
# The locales they have keyed entries by in this process, by function key,
# which `clear(...)` with arguments drops too.
_LOCALES_KEYED: dict[str, set[str]] = {}
_locales_keyed_lock = threading.Lock()


def _with_locale(function_key: str, key: str) -> str:
    """A value key, with the locale when the function depends on it."""
    if function_key not in _LOCALE_DEPENDENT:
        return key
    from blitnoi import _i18n  # noqa: PLC0415

    _i18n.touched()
    locale = _i18n.resolve().locale
    with _locales_keyed_lock:
        _LOCALES_KEYED.setdefault(function_key, set()).add(locale)
    return f"{key}-{locale}"


def _localized_keys(function_key: str, key: str, *, shared: bool) -> list[str]:
    """A value key in every locale a locale-dependent function may have
    stored it under. Other replicas may use the app's locales before
    this process has executed the function. Disk files are scanned separately."""
    if not shared and function_key not in _LOCALE_DEPENDENT:
        return []
    from blitnoi import _i18n  # noqa: PLC0415

    with _locales_keyed_lock:
        locales = set(_LOCALES_KEYED.get(function_key, ()))
    if shared:
        locales.update(_i18n.available_locales())
        locales.add(_i18n.resolve().locale)
    return [f"{key}-{locale}" for locale in sorted(locales)]


# The version of the way keys are computed (2: items delimited by length).
# Version 3 records original media URLs so native replay can rebind them.
# Version 4 retains immutable media sources instead of mutable source handles.
_KEY_VERSION = b"blitnoi-cache-key:4"


class _NoResult:
    pass


def _simple_key(obj: Any) -> Any:
    """What identifies `obj` for the hasher's memo, if anything does."""
    if obj is None:
        return None

    def is_simple(value: Any) -> bool:
        return (
            isinstance(value, (bytes, str, float, int, bool, uuid.UUID))
            or value is None
        )

    if is_simple(obj):
        return obj
    if isinstance(obj, tuple) and all(is_simple(item) for item in obj):
        return obj
    if isinstance(obj, list) and all(is_simple(item) for item in obj):
        return ("__l", tuple(obj))
    if inspect.isbuiltin(obj) or inspect.isroutine(obj) or inspect.iscode(obj):
        return id(obj)
    return _NoResult


def _length(size: int) -> bytes:
    return size.to_bytes(8, "little")


_TEXT_HASH_CHUNK = 64 * 1024


def _update_scalar(hasher: _Hasher, value: Any) -> bool:
    """Write the existing length-prefixed encoding of a plain string or integer."""
    if type(value) is int:
        encoded = b"int:" + value.to_bytes(
            (value.bit_length() + 8) // 8, "little", signed=True
        )
    elif type(value) is str:
        if len(value) >= _TEXT_HASH_CHUNK:
            if value.isascii():
                # The UTF-8 length is known without encoding the entire string.
                hasher.update(_length(4 + len(value)) + b"str:")
                for start in range(0, len(value), _TEXT_HASH_CHUNK):
                    hasher.update(value[start : start + _TEXT_HASH_CHUNK].encode())
            else:
                data = value.encode()
                hasher.update(_length(4 + len(data)) + b"str:")
                hasher.update(data)
            return True
        encoded = b"str:" + value.encode()
    else:
        return False
    hasher.update(_length(len(encoded)) + encoded)
    return True


def update_hash(
    value: Any,
    hasher: _Hasher,
    cache_type: str,
    hash_source: Callable[..., Any] | None = None,
    hash_funcs: dict[Any, Callable[[Any], Any]] | None = None,
) -> None:
    stack = _hash_stacks.current
    stack.hash_source = hash_source
    if not hash_funcs and not stack:
        if _update_scalar(hasher, value):
            return
        # Check types before hashing: a nested value late in the sequence
        # would otherwise make us hash the entire prefix a second time.
        if (type(value) is list or type(value) is tuple) and all(
            type(item) is int or type(item) is str for item in value
        ):
            inner = _fast_hasher()
            for item in value:
                if not _update_scalar(inner, item):
                    break  # A mutable list changed during the scan.
            else:
                encoded = type(value).__name__.encode() + b":" + inner.digest()
                hasher.update(_length(len(encoded)) + encoded)
                return
    _CacheFuncHasher(cache_type, hash_funcs).update(hasher, value)


class _CacheFuncHasher:
    def __init__(
        self, cache_type: str, hash_funcs: dict[Any, Callable[[Any], Any]] | None
    ) -> None:
        self._hash_funcs = {
            key
            if isinstance(key, str)
            else f"{key.__module__}.{key.__qualname__}": func
            for key, func in (hash_funcs or {}).items()
        }
        self._hashes: dict[Any, bytes] = {}
        self.cache_type = cache_type

    # Each item goes in after its length: the items of a list, or the
    # arguments of a call, cannot share their bytes another way, as
    # [b"a", b"bbytes:c"] and [b"abytes:b", b"c"] did.
    def update(self, hasher: _Hasher, obj: Any) -> None:
        if type(obj) is bytes:
            # The wire-equivalent prefix and immutable buffer can be fed
            # separately. Concatenating them copies the whole argument and
            # memoizing it also computes Python's hash of a large buffer.
            # Subclasses keep their own type name through the general path.
            hasher.update(_length(6 + len(obj)))
            hasher.update(b"bytes:")
            hasher.update(obj)
            return
        encoded = self.to_bytes(obj)
        # One call: most items are a few bytes, which copying costs less.
        hasher.update(len(encoded).to_bytes(8, "little") + encoded)

    def _update_array(self, hasher: _Hasher, array: Any) -> None:
        """Hash the same length-prefixed bytes as ndarray.tobytes()."""
        hasher.update(_length(6 + array.nbytes) + b"bytes:")
        update_array_bytes(hasher.update, array)

    def _update_array_sample(self, hasher: _Hasher, array: Any) -> None:
        import numpy as np

        state = np.random.RandomState(_SAMPLE_SEED)
        # NumPy can widen zero-width strings when it constructs the sample.
        if not array.itemsize or array.dtype.kind not in "biufcmMSU":
            self._update_array(hasher, state.choice(array.flat, size=_NP_SAMPLE_SIZE))
            return
        # choice(flatiter) copies a strided array before sampling it. Draw the
        # same positions in sequence and hash the gathered bytes as one sample.
        flat = array.reshape(-1) if array.flags.c_contiguous else array.flat
        bytes_per_draw = array.itemsize + np.dtype(np.intp).itemsize
        block_size = max(1, _NP_SAMPLE_BLOCK_BYTES // bytes_per_draw)
        hasher.update(_length(6 + _NP_SAMPLE_SIZE * array.itemsize) + b"bytes:")
        for start in range(0, _NP_SAMPLE_SIZE, block_size):
            count = min(block_size, _NP_SAMPLE_SIZE - start)
            positions = state.randint(array.size, size=count)
            update_array_bytes(hasher.update, flat[positions])

    def to_bytes(self, obj: Any) -> bytes:
        type_name = type(obj).__qualname__.encode()
        key = (type_name, _simple_key(obj))
        if key[1] is not _NoResult and key in self._hashes:
            return self._hashes[key]
        if obj in _hash_stacks.current:
            return _CYCLE_PLACEHOLDER
        _hash_stacks.current.push(obj)
        try:
            result = b"%s:%s" % (type_name, self._to_bytes(obj))
            if key[1] is not _NoResult:
                self._hashes[key] = result
        finally:
            _hash_stacks.current.pop()
        return result

    def _to_bytes(self, obj: Any) -> bytes:
        h = _fast_hasher()
        name = _qualified_type_name(obj)
        if name in {"unittest.mock.Mock", "unittest.mock.MagicMock"}:
            return self.to_bytes(id(obj))
        if isinstance(obj, bytes):
            return obj
        if isinstance(obj, bytearray):
            return bytes(obj)
        if name in self._hash_funcs:
            hash_func = self._hash_funcs[name]
            try:
                output = hash_func(obj)
            except Exception as error:
                raise UserHashError(error, obj, hash_func, self.cache_type) from error
            return self.to_bytes(output)
        if isinstance(obj, str):
            return obj.encode()
        if isinstance(obj, float):
            return struct.pack("<d", obj)
        if isinstance(obj, int):
            return obj.to_bytes((obj.bit_length() + 8) // 8, "little", signed=True)
        if isinstance(obj, uuid.UUID):
            return obj.bytes
        if isinstance(obj, datetime.datetime):
            return obj.isoformat().encode()
        if isinstance(obj, (list, tuple)):
            for item in obj:
                self.update(h, item)
            return h.digest()
        if isinstance(obj, dict):
            for item in obj.items():
                self.update(h, item)
            return h.digest()
        if obj is None:
            return b"0"
        if obj is True:
            return b"1"
        if obj is False:
            return b"0"
        if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
            return self.to_bytes(dataclasses.asdict(obj))
        if isinstance(obj, Enum):
            return str(obj).encode()
        if re.match(r"^pandas(\.core\.series)?\.Series$", name):
            from pandas.util import hash_pandas_object

            self.update(h, obj.size)
            self.update(h, obj.dtype.name)
            if len(obj) >= _PANDAS_ROWS_LARGE:
                obj = obj.sample(n=_PANDAS_SAMPLE_SIZE, random_state=_SAMPLE_SEED)
            try:
                self._update_array(h, hash_pandas_object(obj).to_numpy())  # ty: ignore[not-callable]
                return h.digest()
            except TypeError as error:
                _LOGGER.warning(
                    "Streamlit's default hashing method failed for a pandas Series, so "
                    "it is falling back to pickling the object. Original error: %s",
                    error,
                )
                return b"%s" % pickle.dumps(obj, pickle.HIGHEST_PROTOCOL)
        if re.match(r"^pandas(\.core\.frame)?\.DataFrame$", name):
            from pandas.util import hash_pandas_object

            self.update(h, obj.shape)
            if len(obj) >= _PANDAS_ROWS_LARGE:
                obj = obj.sample(n=_PANDAS_SAMPLE_SIZE, random_state=_SAMPLE_SEED)
            try:
                self.update(h, self.to_bytes(hash_pandas_object(obj.dtypes)))  # ty: ignore[not-callable]
                self.update(h, self.to_bytes(hash_pandas_object(obj)))  # ty: ignore[not-callable]
                return h.digest()
            except TypeError as error:
                _LOGGER.warning(
                    "Streamlit's default hashing method failed for a pandas DataFrame, "
                    "so it is falling back to pickling the object. Original error: %s",
                    error,
                )
                return b"%s" % pickle.dumps(obj, pickle.HIGHEST_PROTOCOL)
        if name == "polars.series.series.Series":
            self.update(h, str(obj.dtype).encode())
            self.update(h, obj.shape)
            if len(obj) >= _PANDAS_ROWS_LARGE:
                obj = obj.sample(n=_PANDAS_SAMPLE_SIZE, seed=_SAMPLE_SEED)
            try:
                self.update(h, obj.hash(seed=0).to_arrow().to_string().encode())
                return h.digest()
            except TypeError:
                return b"%s" % pickle.dumps(obj, pickle.HIGHEST_PROTOCOL)
        if name == "polars.dataframe.frame.DataFrame":
            self.update(h, obj.shape)
            if len(obj) >= _PANDAS_ROWS_LARGE:
                obj = obj.sample(n=_PANDAS_SAMPLE_SIZE, seed=_SAMPLE_SEED)
            try:
                for column, dtype in obj.schema.items():
                    self.update(h, column.encode())
                    self.update(h, str(dtype).encode())
                rows = obj.hash_rows(seed=0).hash(seed=0).to_arrow().to_string()
                self.update(h, rows.encode())
                return h.digest()
            except TypeError:
                return b"%s" % pickle.dumps(obj, pickle.HIGHEST_PROTOCOL)
        if name == "numpy.ndarray":
            self.update(h, obj.shape)
            self.update(h, str(obj.dtype))
            if obj.size >= _NP_SIZE_LARGE:
                self._update_array_sample(h, obj)
            else:
                self._update_array(h, obj)
            return h.digest()
        if name == "PIL.Image.Image":
            import numpy as np

            # Mode and size, because tobytes() is a flat pixel stream that
            # images of different modes or sizes can share (Streamlit 1.68,
            # #17921).
            self.update(h, obj.mode)
            self.update(h, obj.size)
            # The palette, since tobytes() returns only palette indices: read
            # as RGBA so palette alpha counts, and hashed on its own so the
            # sampling of large images below can't skip it.
            if obj.mode in {"P", "PA"}:
                palette = obj.getpalette("RGBA")
                if palette is not None:
                    self.update(h, bytes(palette))
            # The pixels as a uint8 array, so large images are sampled like
            # large arrays.
            self.update(h, np.frombuffer(obj.tobytes(), dtype="uint8"))
            return h.digest()
        if inspect.isbuiltin(obj):
            return bytes(obj.__name__.encode())
        if isinstance(obj, (types.MappingProxyType, collections.abc.ItemsView)):
            return self.to_bytes(dict(obj))
        if name == "builtins.getset_descriptor":
            return bytes(obj.__qualname__.encode())
        if isinstance(obj, DiskUploadedFile):
            # Its name, position and content's digest: the file is not read.
            self.update(h, obj.name)
            self.update(h, obj.tell())
            self.update(h, obj._digest)
            return h.digest()
        uploaded = sys.modules.get("blitnoi._files")
        if uploaded is not None and isinstance(obj, uploaded.UploadedFile):
            # As in Streamlit: its name, position and content. Its name is
            # the browser's, not a path, so it is not the file on disk below.
            self.update(h, obj.name)
            self.update(h, obj.tell())
            self.update(h, obj.getvalue())
            return h.digest()
        stored = sys.modules.get("blitnoi.ext.storage")
        if stored is not None and isinstance(obj, stored.StoredUploadedFile):
            # Its URL, position and content's digest: the object is not read.
            self.update(h, obj.url)
            self.update(h, obj.tell())
            self.update(h, obj._digest)
            return h.digest()
        # No temporary file exists before its module is imported.
        tempfile = sys.modules.get("tempfile")
        if hasattr(obj, "name") and isinstance(
            obj,
            (io.IOBase, tempfile._TemporaryFileWrapper) if tempfile else io.IOBase,
        ):
            file_name = getattr(obj, "name", "wonthappen")
            self.update(h, file_name)
            # The name of a file opened from a descriptor is the descriptor.
            self.update(h, os.path.getmtime(file_name))  # noqa: PTH204
            self.update(h, obj.tell())
            return h.digest()
        if isinstance(obj, re.Pattern):
            return self.to_bytes([obj.pattern, obj.flags])
        if isinstance(obj, (io.StringIO, io.BytesIO)):
            self.update(h, obj.tell())
            self.update(h, obj.getvalue())
            return h.digest()
        if name == "numpy.ufunc":
            return bytes(obj.__name__.encode())
        if inspect.ismodule(obj) or inspect.isclass(obj):
            return self.to_bytes(obj.__name__)
        if isinstance(obj, functools.partial):
            self.update(h, obj.args)
            self.update(h, obj.func)
            self.update(h, obj.keywords)
            return h.digest()
        if is_pydantic_model(obj):
            try:
                dump = (
                    obj.model_dump_json()
                    if hasattr(obj, "model_dump_json")
                    else obj.json()
                )
                self.update(h, dump)
                return h.digest()
            except Exception as error:
                raise UnhashableTypeError(
                    "\n                    Pydantic object contains unhashable members, "
                    "such as functions.\n                "
                ) from error
        try:
            reduced = obj.__reduce__()
        except Exception as error:
            raise UnhashableTypeError from error
        for item in reduced:
            self.update(h, item)
        return h.digest()


def _parameters(func: Callable[..., Any]) -> list[inspect.Parameter]:
    if sys.version_info >= (3, 14):
        from annotationlib import Format

        return list(
            # Python 3.14's signature, which the version check guards.
            # pylint: disable-next=unexpected-keyword-arg
            inspect.signature(func, annotation_format=Format.STRING).parameters.values()
        )
    return list(inspect.signature(func).parameters.values())


# The name of each positional parameter of the cached functions, None for
# the others: reading a signature on every call cost more than the key of
# a small call. Weak: a script that defines its function in its body makes
# a new one each run.
_positional_names: weakref.WeakKeyDictionary[Any, tuple[str | None, ...]] = (
    weakref.WeakKeyDictionary()
)


def _positional_arg_names(func: Callable[..., Any]) -> tuple[str | None, ...]:
    try:
        return _positional_names[func]
    except (KeyError, TypeError):
        pass
    positional = (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.POSITIONAL_ONLY,
    )
    names = tuple(
        param.name if param.kind in positional else None for param in _parameters(func)
    )
    # A callable that has no weak reference is read each time.
    with contextlib.suppress(TypeError):
        _positional_names[func] = names
    return names


def _value_key(
    cache_type: str,
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    hash_funcs: dict[Any, Callable[[Any], Any]] | None,
) -> str:
    """The key of a call: its arguments hashed, except those named with a
    leading underscore."""
    names = _positional_arg_names(func) if args else ()
    pairs = [
        (names[i] if i < len(names) else None, value) for i, value in enumerate(args)
    ]
    pairs.extend(kwargs.items())
    hasher = _fast_hasher()
    for name, value in pairs:
        if name is not None and name.startswith("_"):
            continue
        try:
            update_hash(name, hasher=hasher, cache_type=cache_type, hash_source=func)
            update_hash(
                value,
                hasher=hasher,
                cache_type=cache_type,
                hash_funcs=hash_funcs,
                hash_source=func,
            )
        except UnhashableTypeError as error:
            raise UnhashableParamError(cache_type, func, name, value, error) from None
    return hasher.hexdigest()


def _function_key(cache_type: str, func: Callable[..., Any]) -> str:
    """The key of a function: its name and source, so that the same function
    defined again on each run keeps its cache."""
    hasher = _fast_hasher()
    # Changed with the way keys are computed: the entries a cache persisted
    # under the old keys are never read for new ones.
    hasher.update(_KEY_VERSION)
    update_hash((func.__module__, func.__qualname__), hasher, cache_type, func)  # ty: ignore[missing-attribute]
    try:
        source: str | bytes = _function_source(func)
    except (OSError, TypeError):
        source = func.__code__.co_code  # ty: ignore[missing-attribute]
    update_hash(source, hasher, cache_type, func)
    return hasher.hexdigest()


# The sources of the functions of the files most recently read, kept with the
# lines `linecache` holds for each file: a script defines its cached functions
# again on each run, and `inspect.getsource` tokenizes each of them again.
_SOURCES: OrderedDict[str, tuple[list[str], dict[tuple[int, str], str]]] = OrderedDict()
_SOURCES_LOCK = threading.Lock()
_SOURCES_MAX_FILES = 256


def _function_source(func: Callable[..., Any]) -> str:
    """`inspect.getsource(func)`, reused while the file of `func` is unchanged.

    `linecache` reads a file again when its size or modification time
    changes, into a new list of lines, and `inspect.getsource` reads from
    that list. A source found while the file had a given list of lines is
    therefore still its source while `linecache` holds that same list.
    """
    code = getattr(inspect.unwrap(func), "__code__", None)
    if code is None or not code.co_filename.endswith(".py"):
        return inspect.getsource(func)
    filename = code.co_filename
    linecache.checkcache(filename)
    lines = linecache.getlines(filename)
    entry = linecache.cache.get(filename)
    # Only a file read from disk, whose entry `linecache` checks against it.
    if not lines or entry is None or len(entry) != 4 or entry[1] is None:
        return inspect.getsource(func)
    where = (code.co_firstlineno, code.co_name)
    with _SOURCES_LOCK:
        known = _SOURCES.get(filename)
        if known is not None and known[0] is lines:
            _SOURCES.move_to_end(filename)
            source = known[1].get(where)
            if source is not None:
                return source
    source = inspect.getsource(func)
    entry = linecache.cache.get(filename)
    # Kept only if read from these lines, which no other thread replaced
    # meanwhile. Holding `lines` keeps its identity from being reused.
    if entry is None or len(entry) != 4 or entry[2] is not lines:
        return source
    with _SOURCES_LOCK:
        known = _SOURCES.get(filename)
        if known is None or known[0] is not lines:
            known = (lines, {})
            _SOURCES[filename] = known
        _SOURCES.move_to_end(filename)
        known[1][where] = source
        while len(_SOURCES) > _SOURCES_MAX_FILES:
            _SOURCES.popitem(last=False)
    return source


# Recording the elements a cached function shows, to show them again.


@dataclasses.dataclass(frozen=True)
class _ElementMessage:
    delta: Any
    id_of_dg_called_on: str
    returned_dgs_id: str
    # The media files the element shows: data, mimetype, coordinates and file
    # name and original URL, to register and rebind when it is shown again.
    media: tuple[Any, ...] = ()
    # The command's agent-API description, as Streamlit 1.67 records it: a
    # replayed element is described the same way as one a live call sent.
    # It comes from the run that filled the cache, so an entry a browser
    # session filled has none.
    agent_props: str | None = None


@dataclasses.dataclass(frozen=True)
class _BlockMessage:
    delta: Any
    block_type: str
    id_of_dg_called_on: str
    returned_dgs_id: str
    # The container command's agent-API description. See _ElementMessage.
    agent_props: str | None = None


@dataclasses.dataclass
class CachedResult:
    value: Any
    messages: list[Any]
    main_id: str
    sidebar_id: str
    stored_at: float | None = None


@dataclasses.dataclass
class _Capture:
    """What one call of a cached function has shown, shared with the tasks
    that call started."""

    messages: list[Any]
    seen: set[str]
    active: bool = True


class _ReplayContext:
    """The elements each cached function running in this context has shown.

    The state is context-local rather than thread-local: a task a cached
    coroutine starts writes into the capture of the call that started it,
    while the tasks of other calls stay apart. A thread starts with the
    defaults, so runs on different threads stay apart as they did.
    """

    def __init__(self, cache_type: str) -> None:
        self._stack: contextvars.ContextVar[tuple[_Capture, ...]] = (
            contextvars.ContextVar(f"blitnoi_cached_stack_{cache_type}", default=())
        )
        self._most_recent: contextvars.ContextVar[tuple[Any, ...] | None] = (
            contextvars.ContextVar(
                f"blitnoi_cached_messages_{cache_type}", default=None
            )
        )
        # The media files of the element about to be recorded.
        self._media: contextvars.ContextVar[tuple[Any, ...]] = contextvars.ContextVar(
            f"blitnoi_cached_media_{cache_type}", default=()
        )

    @property
    def most_recent(self) -> list[Any]:
        messages = self._most_recent.get()
        # A copy, so that a CachedResult never shares a list with the context.
        return list(messages) if messages is not None else []

    def captures(self) -> tuple[_Capture, ...]:
        """The calls still running that an element belongs to."""
        return tuple(capture for capture in self._stack.get() if capture.active)

    @contextlib.contextmanager
    def calling_cached_function(self) -> Generator[None]:
        capture = _Capture(messages=[], seen=set())
        stack_token = self._stack.set((*self._stack.get(), capture))
        cached_token = in_cached_function.set(True)
        try:
            yield
        finally:
            # The tasks the call started share this capture: closing it
            # before the snapshot keeps one left running from adding to an
            # entry after the call returned.
            capture.active = False
            self._most_recent.set(tuple(capture.messages))
            self._stack.reset(stack_token)
            in_cached_function.reset(cached_token)

    def save(self, message: Any, captures: tuple[_Capture, ...]) -> None:
        for capture in captures:
            capture.messages.append(message)
            capture.seen.add(message.returned_dgs_id)

    def dg_to_save(
        self, invoked_id: str, used_id: str, captures: tuple[_Capture, ...]
    ) -> str:
        """The container a replay writes to: the one the function wrote to, if
        the function made it, else the one it called the command on."""
        if captures and used_id in captures[-1].seen:
            return used_id
        return invoked_id

    def add_media(self, media: Any) -> None:
        self._media.set((*self._media.get(), media))

    def take_media(self) -> tuple[Any, ...]:
        media = self._media.get()
        self._media.set(())
        return media


_REPLAY_CONTEXTS = {_DATA: _ReplayContext(_DATA), _RESOURCE: _ReplayContext(_RESOURCE)}


def recording() -> bool:
    """Whether elements sent now belong to a cached function."""
    return in_cached_function.get() and current() is not None


def save_element(
    delta: Any,
    invoked_id: str,
    used_id: str,
    returned_id: str,
    *,
    agent_props: str | None = None,
) -> None:
    for context in _REPLAY_CONTEXTS.values():
        captures = context.captures()
        media = context.take_media()
        if captures:
            context.save(
                _ElementMessage(
                    delta,
                    context.dg_to_save(invoked_id, used_id, captures),
                    returned_id,
                    media,
                    agent_props,
                ),
                captures,
            )


def save_media_data(
    data: Any, mimetype: str, media_id: str, file_name: str | None, url: str
) -> None:
    """Keeps a media file for the element a cached function shows next."""
    if in_cached_function.get():
        for context in _REPLAY_CONTEXTS.values():
            context.add_media((data, mimetype, media_id, file_name, url))


def save_block(
    delta: Any,
    block_type: str,
    invoked_id: str,
    used_id: str,
    returned_id: str,
    *,
    agent_props: str | None = None,
) -> None:
    for context in _REPLAY_CONTEXTS.values():
        captures = context.captures()
        if captures:
            context.save(
                _BlockMessage(
                    delta,
                    block_type,
                    context.dg_to_save(invoked_id, used_id, captures),
                    returned_id,
                    agent_props,
                ),
                captures,
            )


def _replay(result: CachedResult, cache_type: str, func: Callable[..., Any]) -> None:
    from blitnoi._delta_generator import main_dg, sidebar_dg  # noqa: PLC0415

    returned: dict[str, Any] = {result.main_id: main_dg, result.sidebar_id: sidebar_dg}
    # As in Streamlit 1.67, a recorded description reaches only a session of
    # the agent API: an agent session's must not reach a browser's.
    recording_agent = _agent_spec.is_recording()
    try:
        for message in result.messages:
            dg = returned[message.id_of_dg_called_on]
            # Entries pickled before descriptions existed have none.
            agent_props = (
                getattr(message, "agent_props", None) if recording_agent else None
            )
            if isinstance(message, _BlockMessage):
                returned[message.returned_dgs_id] = dg._block(
                    message.delta.copy(), message.block_type, agent_props=agent_props
                )
            else:
                delta = message.delta.copy()
                if message.media:
                    from blitnoi._media import add_media  # noqa: PLC0415

                    urls = {media[4]: add_media(*media[:4]) for media in message.media}
                    delta.remap_media_urls(urls)
                if agent_props is not None:
                    from blitnoi import _agent_data  # noqa: PLC0415

                    _agent_data.serve_replayed_arrow(
                        _agent_data.element_proto(delta),
                        agent_props,
                        coordinates=dg._get_delta_path_str(),
                    )
                returned[message.returned_dgs_id] = dg._enqueue(
                    delta, agent_props=agent_props
                )
    except KeyError as error:
        raise CacheReplayClosureError(cache_type, func) from error


# Caches with an expiration.


_MISSING = object()

# Why a cache removed entries on its own: "ttl" for expired entries,
# "max_entries" and "max_size" for capacity evictions on write.
TTLCacheEvictionReason = Literal["ttl", "max_entries", "max_size"]
OnEvict = Callable[[TTLCacheEvictionReason, int], None]


class TTLCache(MutableMapping[Any, Any]):
    """A mapping whose entries expire after `ttl` seconds, as Streamlit
    1.67's: the least recently used entries go until it holds at most
    `maxsize` of them and, with `max_total_size`, until their sizes, as
    `getsizeof` measures them, add up to at most that. One value larger than
    `max_total_size` is still kept. Reads and writes both refresh recency.

    Expired entries read as absent, and are only removed by a write, by
    `expire()` or by `len()`. `on_remove` is called for every entry removed;
    `on_evict`, with a reason and a count, for those the cache removes on
    its own: expired ones when they are reaped, and those evicted on write
    to stay within its limits."""

    def __init__(
        self,
        maxsize: float,
        ttl: float,
        timer: Callable[[], float] = _TIMER,
        max_total_size: float | None = None,
        getsizeof: Callable[[Any], int] | None = None,
        on_remove: Callable[[Any, Any], None] | None = None,
        on_evict: OnEvict | None = None,
    ) -> None:
        if (max_total_size is None) != (getsizeof is None):
            raise ValueError("max_total_size and getsizeof must be provided together")
        self._maxsize = maxsize
        self._max_total_size = max_total_size
        self._getsizeof = getsizeof
        self._on_remove = on_remove
        self._on_evict = on_evict
        self._curr_total_size = 0
        self._sizes: dict[Any, int] | None = (
            {} if self._max_total_size is not None else None
        )
        self._ttl = ttl
        self._timer = timer
        self._data: OrderedDict[Any, Any] = OrderedDict()
        self._expirations: OrderedDict[Any, float] = OrderedDict()

    @property
    def maxsize(self) -> float:
        return self._maxsize

    @property
    def max_total_size(self) -> float | None:
        """The maximum aggregate size of cached values, if configured."""
        return self._max_total_size

    @property
    def ttl(self) -> float:
        return self._ttl

    @property
    def currsize(self) -> int:
        """The number of non-expired entries, without reaping expired entries."""
        now = self._timer()
        return sum(now < expires for expires in self._expirations.values())

    @property
    def curr_total_size(self) -> int | None:
        """The aggregate size of non-expired entries, without reaping them."""
        if self._sizes is None:
            return None
        now = self._timer()
        return sum(
            self._sizes[key]
            for key, expires in self._expirations.items()
            if now < expires
        )

    def __repr__(self) -> str:
        # Raw stored counts: len(self) would reap entries and could fire
        # release hooks, and repr must not change the cache.
        representation = (
            f"{type(self).__name__}(maxsize={self._maxsize!r}, "
            f"ttl={self._ttl!r}, currsize={len(self._data)!r}"
        )
        if self._max_total_size is not None:
            representation += (
                f", max_total_size={self._max_total_size!r}, "
                f"curr_total_size={self._curr_total_size!r}"
            )
        return f"{representation})"

    def __contains__(self, key: object) -> bool:
        expires = self._expirations.get(key)
        return expires is not None and self._timer() < expires

    def __getitem__(self, key: Any) -> Any:
        try:
            expires = self._expirations[key]
        except KeyError:
            raise KeyError(key) from None
        self._data.move_to_end(key)
        if not self._timer() < expires:
            raise KeyError(key)
        return self._data[key]

    def __setitem__(self, key: Any, value: Any) -> None:
        if self._maxsize < 1:
            raise ValueError("value too large")
        size = self._getsizeof(value) if self._getsizeof is not None else None
        now = self._timer()
        # Expired entries go first, so that their room is used before
        # evicting live ones.
        self.expire(now)
        if key in self._data:
            self._remove(key)
        # An empty cache stops the evictions, so that one oversized value is
        # kept.
        while self._data:
            reason: TTLCacheEvictionReason
            if len(self._data) + 1 > self._maxsize:
                reason = "max_entries"
            elif (
                size is not None
                and self._max_total_size is not None
                and self._curr_total_size + size > self._max_total_size
            ):
                reason = "max_size"
            else:
                break
            self._evict_lru(reason)
        self._data[key] = value
        if self._sizes is not None and size is not None:
            self._sizes[key] = size
            self._curr_total_size += size
        self._data.move_to_end(key)
        self._expirations[key] = now + self._ttl
        self._expirations.move_to_end(key)

    def __delitem__(self, key: Any) -> None:
        try:
            expires = self._expirations[key]
        except KeyError:
            raise KeyError(key) from None
        self._remove(key)
        # Deleting an expired entry removes it, and still raises KeyError.
        if not self._timer() < expires:
            raise KeyError(key)

    def __iter__(self) -> Iterator[Any]:
        now = self._timer()
        for key, expires in list(self._expirations.items()):
            if now < expires:
                yield key

    def __len__(self) -> int:
        """The live entries, once the expired ones are reaped, which may call
        the removal or release hooks."""
        self.expire()
        return len(self._data)

    def lru_items(self) -> list[tuple[Any, Any]]:
        """The live entries, the least recently used first."""
        now = self._timer()
        return [
            (key, value)
            for key, value in self._data.items()
            if now < self._expirations[key]
        ]

    def pop(self, key: Any, default: Any = _MISSING) -> Any:
        expires = self._expirations.get(key)
        if expires is not None and self._timer() < expires:
            return self._remove(key)
        if default is _MISSING:
            raise KeyError(key)
        return default

    def popitem(self) -> tuple[Any, Any]:
        self.expire()
        try:
            key = next(iter(self._data))
        except StopIteration:
            raise KeyError(f"{type(self).__name__} is empty") from None
        return key, self._remove(key)

    def _evict_lru(self, reason: TTLCacheEvictionReason) -> Any:
        """Evicts the least recently used entry to make room for a write.

        A subclass that releases evicted values overrides this and releases
        after calling super(), so that the eviction is reported even if the
        release raises."""
        # The base popitem(), so that a subclass's does not release the value
        # before the eviction is reported.
        _, value = TTLCache.popitem(self)
        if self._on_evict is not None:
            self._on_evict(reason, 1)
        return value

    def _remove(self, key: Any) -> Any:
        value = self._data.pop(key)
        del self._expirations[key]
        if self._sizes is not None:
            self._curr_total_size -= self._sizes.pop(key)
        if self._on_remove is not None:
            self._on_remove(key, value)
        return value

    def expire(self, at_time: float | None = None) -> list[tuple[Any, Any]]:
        """Removes the expired entries, and gives them back."""
        now = self._timer() if at_time is None else at_time
        expired = []
        for key, expires in self._expirations.items():
            if now < expires:
                break
            expired.append(key)
        removed = [(key, self._remove(key)) for key in expired]
        if removed and self._on_evict is not None:
            self._on_evict("ttl", len(removed))
        return removed

    def clear(self) -> None:
        for key in list(self._data):
            self._remove(key)


class TTLCleanupCache(TTLCache):
    """A TTLCache that hands the values it drops to `on_release`."""

    def __init__(
        self,
        maxsize: float,
        ttl: float,
        timer: Callable[[], float],
        on_release: Callable[[Any], None],
        on_evict: OnEvict | None = None,
    ) -> None:
        super().__init__(maxsize, ttl, timer, on_evict=on_evict)
        self._on_release = on_release

    def popitem(self) -> tuple[Any, Any]:
        key, value = super().popitem()
        self._on_release(value)
        return key, value

    def _evict_lru(self, reason: TTLCacheEvictionReason) -> Any:
        value = super()._evict_lru(reason)
        self._on_release(value)
        return value

    def expire(self, at_time: float | None = None) -> list[tuple[Any, Any]]:
        items = super().expire(at_time)
        for _, value in items:
            try:
                self._on_release(value)
            except Exception:
                _LOGGER.warning(
                    "on_release raised while releasing an expired resource.",
                    exc_info=True,
                )
        return items

    def clear(self) -> None:
        # The base clear() bypasses popitem(), and so the release hooks.
        while True:
            try:
                self.popitem()
            except KeyError:
                break

    def safe_del(self, key: Any) -> None:
        present = key in self
        old_value = self.get(key)
        del self[key]
        if present:
            self._on_release(old_value)


@dataclasses.dataclass(frozen=True)
class CacheInvalidationToken:
    """The generations of a cache and of a key when a computation started.

    A computation that runs while the cache, or its key, is cleared must not
    put its value back: the token it took before running says so.
    """

    generation: int
    key_generation: int
    key: str


class _KeyLock:
    """The lock of one key's computation, and how many callers hold it or
    wait for it."""

    __slots__ = ("lock", "users")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.users = 0


class _ComputeLock:
    """A caller's hold on the lock of a key's computation. The cache keeps
    a key's lock only while a caller holds it or waits for it, so that keys
    that come and go leave none behind; callers that overlap share it.
    Released on another thread too, as a background refresh releases it."""

    __slots__ = ("_cache", "_entry", "_key")

    def __init__(self, cache: _Cache, key: str) -> None:
        self._cache = cache
        self._key = key
        self._entry: _KeyLock | None = None

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        cache = self._cache
        with cache._compute_locks_lock:
            entry = cache._compute_locks.get(self._key)
            if entry is None:
                entry = cache._compute_locks[self._key] = _KeyLock()
            entry.users += 1
        self._entry = entry
        if entry.lock.acquire(blocking, timeout):
            return True
        self._leave()
        return False

    def release(self) -> None:
        entry = self._entry
        if entry is None:
            raise RuntimeError("release unlocked lock")
        entry.lock.release()
        self._leave()

    def _leave(self) -> None:
        entry = self._entry
        if entry is None:
            return
        self._entry = None
        cache = self._cache
        with cache._compute_locks_lock:
            entry.users -= 1
            if entry.users == 0 and cache._compute_locks.get(self._key) is entry:
                del cache._compute_locks[self._key]

    def __enter__(self) -> None:
        self.acquire()

    def __exit__(self, *_: object) -> None:
        self.release()


# How often a run waiting for another to compute a value checks whether it
# should stop, as Streamlit 1.66 does (#17340).
_COMPUTE_LOCK_POLL_SECONDS = 0.1


@contextlib.contextmanager
def _hold_compute_lock(
    lock: _ComputeLock, call_timer: _cache_metrics.CacheCallTimer | None = None
) -> Generator[None]:
    """Holds a key's computation lock. A run that waits for it stops when a
    newer run replaces it, as at any command, instead of keeping its thread
    until the computation ends. Not inside a cached function, whose outer
    computation stopping would throw away; a thread without a run never
    stops.

    With a `call_timer`, it times how long this call is blocked on a lock
    another caller holds, including a wait that a stop or rerun ends."""
    waited = False
    if not lock.acquire(blocking=False):
        if call_timer is not None:
            call_timer.begin_wait()
        if in_cached_function.get():
            lock.acquire()
        else:
            waited = True
            while not lock.acquire(timeout=_COMPUTE_LOCK_POLL_SECONDS):
                _blitnoi.yield_point()
        if call_timer is not None:
            call_timer.end_wait()
    try:
        # A newer run may have come just as the lock was released.
        if waited:
            _blitnoi.yield_point()
        yield
    finally:
        lock.release()


class _Cache:
    """The cache of one function, with a lock per key so that a value is
    computed once, whatever the number of sessions asking for it.

    With `refresh_mode="background"`, a value older than `fresh_ttl_seconds`
    is stale: reads still get it, and a refresh computes the next one in a
    background thread. A refresh started before the cache (or its key) was
    cleared, or for a cache that was replaced, is thrown away."""

    def __init__(
        self,
        fresh_ttl_seconds: float | None = None,
        refresh_mode: str = "foreground",
        display_name: str = "",
    ) -> None:
        # The function's `module.qualname`, which `/_stcore/metrics` shows.
        self.display_name = display_name
        # The locks of the computations under way, or awaited, by key.
        self._compute_locks: dict[str, _KeyLock] = {}
        self._compute_locks_lock = threading.Lock()
        self.fresh_ttl_seconds = fresh_ttl_seconds
        self.refresh_mode = refresh_mode
        self._active = True
        # Bumped when the whole cache, or one key, is cleared.
        self._generation = 0
        self._key_generations: dict[str, int] = {}
        self._invalidation_lock = threading.Lock()
        # Until when a key whose refresh failed is not refreshed again.
        self._refresh_cooldowns: dict[str, float] = {}
        # The (trigger time, write time) of the latest background refresh of
        # each key that wrote its result, in write order. A cached entry
        # stored before the trigger time was already replaced, so a caller
        # holding it must not refresh again (Streamlit 1.68, #17878).
        self._refresh_written: OrderedDict[str, tuple[float, float]] = OrderedDict()
        # A coroutine cannot hold a lock across an await: another task of the
        # same event loop would block the thread waiting for it. A future
        # belongs to no event loop, so callers of any thread or loop can wait
        # on the one computation.
        self._async_computations: dict[str, concurrent.futures.Future[None]] = {}
        self._async_computations_lock = threading.Lock()

    @property
    def generation(self) -> int:
        with self._invalidation_lock:
            return self._generation

    def key_generation(self, key: str) -> int:
        with self._invalidation_lock:
            return self._key_generations.get(key, 0)

    def mark_detached(self) -> None:
        """The cache is replaced or gone: writes in flight are discarded."""
        with self._invalidation_lock:
            self._active = False

    def invalidation_token(self, key: str) -> CacheInvalidationToken:
        """The generations to check a computation's value against."""
        with self._invalidation_lock:
            return CacheInvalidationToken(
                generation=self._generation,
                key_generation=self._key_generations.get(key, 0),
                key=key,
            )

    def token_is_current(self, token: CacheInvalidationToken) -> bool:
        """Whether a computation that took `token` may still write its value."""
        with self._invalidation_lock:
            return (
                self._active
                and self._generation == token.generation
                and self._key_generations.get(token.key, 0) == token.key_generation
            )

    def claim_async_compute(
        self, key: str
    ) -> tuple[concurrent.futures.Future[None], bool, CacheInvalidationToken | None]:
        """The signal of the computation of `key`, whether this caller owns
        it, and, for the owner, the token it must write with."""
        with self._async_computations_lock:
            future = self._async_computations.get(key)
            if future is not None:
                return future, False, None
            future = concurrent.futures.Future()
            self._async_computations[key] = future
            # Taken while the claim is held, so that this owner is either
            # entirely before a clear, and invalidated, or entirely after it.
            return future, True, self.invalidation_token(key)

    def complete_async_compute(
        self, key: str, future: concurrent.futures.Future[None]
    ) -> None:
        """Wakes whoever waits for this computation."""
        with self._async_computations_lock:
            if self._async_computations.get(key) is not future:
                return
            del self._async_computations[key]
        with contextlib.suppress(concurrent.futures.InvalidStateError):
            future.set_result(None)

    def is_stale(self, result: CachedResult) -> bool:
        return (
            self.refresh_mode == "background"
            and result.stored_at is not None
            and self.fresh_ttl_seconds is not None
            and _TIMER() - result.stored_at >= self.fresh_ttl_seconds
        )

    def refresh_is_orphaned(
        self, key: str, expected_generation: int, expected_key_generation: int
    ) -> bool:
        return not self.token_is_current(
            CacheInvalidationToken(expected_generation, expected_key_generation, key)
        )

    def in_refresh_cooldown(self, key: str) -> bool:
        with self._invalidation_lock:
            cooldown_until = self._refresh_cooldowns.get(key)
            if cooldown_until is None:
                return False
            if _TIMER() < cooldown_until:
                return True
            del self._refresh_cooldowns[key]
            return False

    def mark_refresh_failed(self, key: str) -> None:
        with self._invalidation_lock:
            self._refresh_cooldowns[key] = _TIMER() + _REFRESH_FAILURE_COOLDOWN_SECONDS

    def clear_refresh_cooldown(self, key: str) -> None:
        with self._invalidation_lock:
            self._refresh_cooldowns.pop(key, None)

    def record_refresh_written(self, key: str, triggered_at: float) -> None:
        """Record that a background refresh triggered at `triggered_at` wrote
        its result, and drop records older than one fresh TTL."""
        lifetime = self.fresh_ttl_seconds
        with self._invalidation_lock:
            records = self._refresh_written
            now = _TIMER()
            records.pop(key, None)
            records[key] = (triggered_at, now)
            if lifetime is None:
                return
            # Kept one fresh TTL after its write: after that, the entry the
            # refresh wrote is stale too, so the record can no longer flag a
            # duplicate. Records are in write order, expired ones first.
            while records:
                oldest_key, (_, written_at) = next(iter(records.items()))
                if now - written_at < lifetime:
                    break
                del records[oldest_key]

    def refreshed_since(self, key: str, stored_at: float) -> bool:
        """Whether an entry stored at `stored_at` was already replaced by a
        background refresh: tells a lock that is free because an earlier
        refresh already finished from one where no refresh has run yet."""
        with self._invalidation_lock:
            record = self._refresh_written.get(key)
            # Strictly before the trigger: the value this refresh wrote is
            # stamped at or after it and must stay eligible for a later one.
            return record is not None and stored_at < record[0]

    def compute_value_lock(self, key: str) -> _ComputeLock:
        return _ComputeLock(self, key)

    def clear(self, key: str | None = None) -> None:
        with self._compute_locks_lock:
            if not key:
                self._compute_locks.clear()
            else:
                self._compute_locks.pop(key, None)
        # The order `claim_async_compute` takes them in, so that claiming a
        # computation and moving a generation on cannot cross.
        with self._async_computations_lock, self._invalidation_lock:
            if not key:
                self._generation += 1
                self._refresh_cooldowns.clear()
                self._key_generations.clear()
                self._refresh_written.clear()
            else:
                self._key_generations[key] = self._key_generations.get(key, 0) + 1
                self._refresh_cooldowns.pop(key, None)
                self._refresh_written.pop(key, None)
        self._clear(key)

    def read_result(self, key: str) -> CachedResult:
        raise NotImplementedError

    def write_result(self, key: str, value: Any, messages: list[Any]) -> None:
        raise NotImplementedError

    def write_result_if_current(
        self,
        key: str,
        value: Any,
        messages: list[Any],
        token: CacheInvalidationToken,
    ) -> bool:
        """Writes the value of a coroutine that has just been awaited, unless
        a clear has invalidated it; tells whether it was written.

        The check and the write are one step against a clear.
        """
        raise NotImplementedError

    def write_background_refresh_result(
        self,
        key: str,
        value: Any,
        expected_generation: int,
        expected_key_generation: int,
    ) -> bool:
        """Writes the value of a background refresh, unless the cache, or the
        key, was cleared since, or the entry is gone; tells whether it was
        written."""
        raise NotImplementedError

    def _stored_at(self) -> float | None:
        """When a value is stored, which background caches keep to tell
        stale values."""
        return _TIMER() if self.refresh_mode == "background" else None

    def _clear(self, key: str | None) -> None:
        raise NotImplementedError


# After a failed background refresh, how long a key waits for another.
_REFRESH_FAILURE_COOLDOWN_SECONDS = 60.0
# Background caches keep values this many times their ttl, unless
# runner.cacheBackgroundRefreshTTLMultiplier says otherwise.
_DEFAULT_TTL_MULTIPLIER = 2.0
_warned_ttl_multipliers: set[str] = set()


def _warn_ttl_multiplier(configured: object, reason: str) -> None:
    """Warns once per value that the configured multiplier is ignored."""
    key = repr(configured)
    if key in _warned_ttl_multipliers:
        return
    _warned_ttl_multipliers.add(key)
    _LOGGER.warning(
        "Ignoring runner.cacheBackgroundRefreshTTLMultiplier=%s: %s Falling "
        "back to the default multiplier of %s.",
        key,
        reason,
        _DEFAULT_TTL_MULTIPLIER,
    )


@overload
def _hard_ttl_seconds(refresh_mode: str, fresh_ttl_seconds: float) -> float: ...


@overload
def _hard_ttl_seconds(
    refresh_mode: str, fresh_ttl_seconds: float | None
) -> float | None: ...


def _hard_ttl_seconds(
    refresh_mode: str, fresh_ttl_seconds: float | None
) -> float | None:
    """How long a cache keeps values: their ttl, or for background caches,
    longer, so that stale values are served while a refresh runs."""
    if refresh_mode != "background" or fresh_ttl_seconds is None:
        return fresh_ttl_seconds
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    configured = _config.get_option("runner.cacheBackgroundRefreshTTLMultiplier")
    try:
        multiplier: float | None = float(configured)
    except (TypeError, ValueError, OverflowError):
        multiplier = None
    if multiplier is None or not math.isfinite(multiplier) or multiplier <= 1.0:
        _warn_ttl_multiplier(configured, "it must be a finite number greater than 1.0.")
        multiplier = _DEFAULT_TTL_MULTIPLIER
    hard_ttl_seconds = fresh_ttl_seconds * multiplier
    if math.isfinite(fresh_ttl_seconds) and not math.isfinite(hard_ttl_seconds):
        _warn_ttl_multiplier(configured, "ttl * multiplier overflows to infinity.")
        return fresh_ttl_seconds * _DEFAULT_TTL_MULTIPLIER
    return hard_ttl_seconds


class _BackgroundRefreshes:
    """The threads background refreshes run in: as many as
    `runner.cacheBackgroundRefreshMaxWorkers`. A refresh that finds none free
    is skipped: a later read of the stale value tries again."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._executor: ThreadPoolExecutor | None = None
        self._max_workers: int | None = None
        self._slots: threading.Semaphore | None = None
        # No threads in the browser (docs/specs/wasm_spike.md): a stale
        # entry is computed again in the run that reads it.
        self._threads_unavailable = sys.platform == "emscripten"

    def submit(self, task: Callable[[], None]) -> bool:
        if self._threads_unavailable:
            return False
        with self._lock:
            if self._max_workers is None:
                from blitnoi import _config  # noqa: PLC0415 (import cycle)

                try:
                    self._max_workers = int(
                        _config.get_option("runner.cacheBackgroundRefreshMaxWorkers")
                    )
                except (TypeError, ValueError):
                    self._max_workers = 4
                self._slots = (
                    threading.Semaphore(self._max_workers)
                    if self._max_workers > 0
                    else None
                )
            slots = self._slots
        if slots is None or not slots.acquire(blocking=False):
            return False
        try:
            with self._lock:
                if self._executor is None:
                    self._executor = ThreadPoolExecutor(
                        max_workers=self._max_workers,
                        thread_name_prefix="CacheBackgroundRefresh",
                    )
                executor = self._executor

            def run() -> None:
                try:
                    task()
                finally:
                    slots.release()

            # In a context of its own, as on a thread of its own: a thread the
            # free-threaded interpreter starts inherits the starter's.
            executor.submit(contextvars.Context().run, run)
        except RuntimeError:
            # The interpreter is shutting down.
            slots.release()
            self._threads_unavailable = True
            _LOGGER.warning(
                "Background cache refresh is unavailable on this runtime; falling "
                "back to a blocking foreground refresh at hard expiry."
            )
            return False
        except Exception:
            slots.release()
            _LOGGER.warning(
                "Failed to schedule background cache refresh.", exc_info=True
            )
            return False
        return True


_background_refreshes = _BackgroundRefreshes()


class CachedStFunctionInBackgroundModeWarning(StreamlitAPIWarning):
    def __init__(self, cache_type: str, cached_func: Any) -> None:
        msg = f"""
{_func_name_md(cached_func)} is decorated with `@st.{cache_type}(refresh_mode="background")`
and uses a Streamlit display command (e.g. `st.write`). In background mode, cached
display output is **not** replayed on cache hits, so these elements only appear when
the function actually runs (the initial cache miss and any later foreground recompute)
and then disappear on subsequent reruns.

To fix this, either move the display commands outside the cached function, or use
`refresh_mode="foreground"`.
""".strip("\n")
        super().__init__(msg)


def _root_ids() -> tuple[str, str]:
    from blitnoi._delta_generator import main_dg, sidebar_dg  # noqa: PLC0415

    return main_dg._id, sidebar_dg._id


# The folder `blitnoi.cache.persistDir` names, resolved once per value of the
# option (docs/specs/speci_issue_3018.md, FR-2).
_persist_dirs: dict[str, str] = {}


def _disk_cache_dir() -> str:
    """Where `persist="disk"` keeps values: Streamlit's ~/.streamlit/cache,
    unless `blitnoi.cache.persistDir` names a folder
    (docs/specs/speci_issue_3018.md, FR-1)."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    configured = _config.get_option("blitnoi.cache.persistDir")
    if not configured:
        return os.path.join(os.path.expanduser("~"), ".streamlit", "cache")
    resolved = _persist_dirs.get(configured)
    if resolved is None:
        # `~` and `~user` expanded, a relative path taken from the working
        # directory the first time, and kept for the life of the process
        # (FR-2).
        resolved = os.path.abspath(os.path.expanduser(configured))
        _persist_dirs[configured] = resolved
    return resolved


def _persist_dir_configured() -> bool:
    """Whether `blitnoi.cache.persistDir` names the folder."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    return bool(_config.get_option("blitnoi.cache.persistDir"))


def _create_on_remove_callback(
    storage: _MemoryCacheStorage,
) -> Callable[[str, bytes], None]:
    """A removal callback that does not keep its storage alive."""
    storage_ref = weakref.ref(storage)

    def on_remove(key: str, value: bytes) -> None:
        live_storage = storage_ref()
        if live_storage is not None:
            live_storage._on_mem_cache_remove(key, value)

    return on_remove


class _MemoryCacheStorage:
    """Pickled entries in memory, as Streamlit 1.67's
    `InMemoryCacheStorageWrapper` keeps them: the least recently used first
    out, within `max_entries` and within `max_size_bytes` of pickled bytes,
    each expiring `ttl_seconds` after it was written.

    A function's own storage (`budgeted`) takes part in the process-wide
    budget of `server.maxCacheDataSize`, and counts its evictions in
    `cache_evictions` unless its entries persist on disk, where the next read
    finds them again. The memory the shared store falls back on does
    neither."""

    def __init__(
        self,
        ttl_seconds: float | None,
        max_entries: int | None,
        max_size_bytes: int | None = None,
        *,
        display_name: str = "",
        persist: str | None = None,
        budgeted: bool = False,
    ) -> None:
        self.function_display_name = display_name
        self._max_size_bytes = max_size_bytes
        # The cache calls on_remove under self._mem_cache_lock: removals wait there
        # until the change is done, then go to the global budget at once.
        self._pending_removals: list[tuple[str, int]] = []
        self._generations: dict[str, int] = {}
        self._next_generation = 0
        self._oversized_warning_emitted = False
        self._eviction_metrics = (
            _cache_metrics.get_cache_metrics().get_function_metrics(_DATA, display_name)
            if budgeted and persist is None
            else None
        )
        self._mem_cache = TTLCache(
            maxsize=float(max_entries) if max_entries is not None else math.inf,
            ttl=ttl_seconds if ttl_seconds is not None else math.inf,
            timer=_TIMER,
            max_total_size=max_size_bytes,
            getsizeof=None if max_size_bytes is None else len,
            on_remove=_create_on_remove_callback(self),
            on_evict=(
                self._eviction_metrics.record_evictions
                if self._eviction_metrics is not None
                else None
            ),
        )
        self._mem_cache_lock = threading.Lock()
        self._global_budget = (
            _global_cache_budget.get_global_cache_budget() if budgeted else None
        )
        self._global_storage_id = (
            self._global_budget.register(self) if self._global_budget else -1
        )

    @property
    def max_size_bytes(self) -> int | None:
        return self._max_size_bytes

    def get(self, key: str) -> bytes:
        with self._mem_cache_lock:
            try:
                entry = bytes(self._mem_cache[key])
            except KeyError:
                raise CacheStorageKeyNotFoundError(key) from None
            budget = self._global_budget
            generation = self._generations.get(key)
            if generation is not None and budget is not None and budget.is_enabled:
                budget.record_read(self._global_storage_id, key, generation)
            return entry

    def has(self, key: str) -> bool:
        with self._mem_cache_lock:
            return key in self._mem_cache

    def set(self, key: str, value: bytes) -> None:
        should_warn = False
        exceeded_limits = []
        entry_size = len(value)
        candidates: list[Any] = []
        budget = self._global_budget
        with self._mem_cache_lock:
            if self._max_size_bytes is not None and entry_size > self._max_size_bytes:
                exceeded_limits.append(f"max_size ({self._max_size_bytes} bytes)")
            global_max_bytes = budget.max_bytes if budget is not None else None
            if global_max_bytes is not None and entry_size > global_max_bytes:
                exceeded_limits.append(
                    f"server.maxCacheDataSize ({global_max_bytes} bytes)"
                )
            if exceeded_limits and not self._oversized_warning_emitted:
                self._oversized_warning_emitted = True
                should_warn = True
            self._mem_cache[key] = value
            removals = self._take_pending_removals()
            if budget is not None and budget.is_enabled:
                self._next_generation += 1
                generation = self._next_generation
                self._generations[key] = generation
                candidates = budget.record_write_and_reserve_victims(
                    self._global_storage_id, key, entry_size, generation, removals
                )
        if budget is not None:
            budget.evict_candidates(candidates)
        if should_warn:
            _LOGGER.warning(
                "A cached result is larger than the st.cache_data size limit and "
                "was stored anyway. Function %r produced %s serialized bytes, "
                "exceeding %s.",
                self.function_display_name,
                entry_size,
                " and ".join(exceeded_limits),
            )

    def delete(self, key: str) -> None:
        with self._mem_cache_lock:
            with contextlib.suppress(KeyError):
                del self._mem_cache[key]
            self._report_removals(self._take_pending_removals())

    def clear(self) -> None:
        with self._mem_cache_lock:
            self._mem_cache.clear()
            self._report_removals(self._take_pending_removals())

    def close(self) -> None:
        """Leaves the global budget, under the lock, so that a victim the
        budget reserved cannot pass its check while the storage goes."""
        if self._global_budget is not None:
            with self._mem_cache_lock:
                self._global_budget.unregister(self._global_storage_id)

    def sizes(self) -> list[int]:
        with self._mem_cache_lock:
            return [len(value) for value in self._mem_cache.values()]

    def _on_mem_cache_remove(self, key: str, _value: bytes) -> None:
        generation = self._generations.pop(key, None)
        if generation is not None:
            self._pending_removals.append((key, generation))

    def _take_pending_removals(self) -> list[tuple[str, int]]:
        removals = self._pending_removals
        self._pending_removals = []
        return removals

    def _report_removals(self, removals: list[tuple[str, int]]) -> None:
        if removals and self._global_budget is not None:
            self._global_budget.record_removals(self._global_storage_id, removals)

    def _activate_global_budget_entries(self) -> None:
        """Publishes the live entries made before the budget was enabled,
        under the lock."""
        budget = self._global_budget
        if budget is None:
            return
        with self._mem_cache_lock:
            self._mem_cache.expire()
            self._take_pending_removals()
            entries: list[tuple[str, int, int]] = []
            for key, value in self._mem_cache.lru_items():
                self._next_generation += 1
                generation = self._next_generation
                self._generations[key] = generation
                entries.append((key, len(value), generation))
            budget.activate_storage_entries(self._global_storage_id, entries)

    def _evict_from_mem_cache(self, key: str, expected_generation: int) -> bool:
        """Removes an entry the budget chose, if it has not changed since,
        from memory only: a file of `persist="disk"` stays."""
        budget = self._global_budget
        if budget is None:
            return False
        with self._mem_cache_lock:
            if self._generations.get(key) != expected_generation:
                return False
            if not budget.can_evict_reserved(self._global_storage_id, key):
                return False
            is_live = key in self._mem_cache
            with contextlib.suppress(KeyError):
                del self._mem_cache[key]
            self._report_removals(self._take_pending_removals())
        if self._eviction_metrics is not None:
            # A matching generation means the entry was still stored, so one
            # that is not live had expired without being reaped yet.
            self._eviction_metrics.record_evictions(
                "global_budget" if is_live else "ttl"
            )
        return is_live


# Two 128-bit digests, optionally the locale, then the suffix of _path
# or of the temporary file made by mkstemp during an atomic write.
_DISK_ENTRY = re.compile(
    r"(?P<function>[a-f0-9]{32})-(?P<value>[a-f0-9]{32})"
    r"(?:-(?P<locale>[A-Za-z0-9-]+))?\.memo(?:\.[a-z0-9_]{8}\.tmp)?"
)


def _clearable_disk_folder() -> Path:
    """The folder reads and writes reach: a cache folder that is itself a
    link (a volume mounted elsewhere) is cleared where it points, as the
    entries are written there. Links inside it are never followed."""
    return Path(os.path.realpath(_disk_cache_dir()))


def _clear_disk_entries(
    function_key: str | None = None, value_key: str | None = None
) -> None:
    """Remove only recognized regular files directly in the cache directory.
    A file that cannot be removed does not stop the others: the first error
    is raised once every entry was tried."""
    folder = _clearable_disk_folder()
    try:
        entries = os.scandir(folder)
    except (FileNotFoundError, NotADirectoryError):
        return
    first_error: OSError | None = None
    with entries:
        for entry in entries:
            match = _DISK_ENTRY.fullmatch(entry.name)
            if not match or (function_key and match["function"] != function_key):
                continue
            if value_key and match["value"] != value_key:
                continue
            if locale := match["locale"]:
                from blitnoi import _i18n  # noqa: PLC0415

                if _i18n._normalized_or_none(locale) != locale:
                    continue
            try:
                if entry.is_file(follow_symlinks=False):
                    Path(entry.path).unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                if first_error is None:
                    first_error = error
    if first_error is not None:
        raise first_error


class _DiskCacheStorage:
    """Pickled entries in files that outlive the process, where Streamlit
    keeps them: ~/.streamlit/cache/<function key>-<value key>.memo."""

    def __init__(self, function_key: str) -> None:
        self._function_key = function_key

    def _path(self, key: str) -> Path:
        return Path(_disk_cache_dir()) / f"{self._function_key}-{key}.memo"

    def get(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            # A configured folder that is not there yet, or cannot be: the
            # first write says so (docs/specs/speci_issue_3018.md, FR-3).
            raise CacheStorageKeyNotFoundError(key) from None
        except OSError as error:
            _LOGGER.exception("Error reading from cache")
            raise CacheStorageError("Unable to read from cache") from error

    def has(self, key: str) -> bool:
        return self._path(key).exists()

    def set(self, key: str, value: bytes) -> None:
        path = self._path(key)
        # As in Streamlit, a folder that cannot be made fails as it is, and a
        # file that cannot be written fails with the storage's error: both
        # reach the app, rather than reading as a value that cannot be
        # serialized.
        # A configured folder that cannot be made fails with the storage's
        # error, naming it (docs/specs/speci_issue_3018.md, FR-3).
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            if not _persist_dir_configured():
                raise
            raise CacheStorageError(
                f"Unable to create the persistent cache folder {_disk_cache_dir()} "
                f"(blitnoi.cache.persistDir): {error}"
            ) from error
        # Written beside the entry, then put in its place at once: a process
        # stopped while it writes, or a reader meanwhile, never meets half
        # an entry.
        temporary = None
        try:
            descriptor, temporary = tempfile.mkstemp(
                prefix=f"{path.name}.",
                suffix=".tmp",
                dir=path.parent,
            )
            with os.fdopen(descriptor, "wb") as file:
                file.write(value)
            try:
                Path(temporary).replace(path)
            except FileNotFoundError:
                # A concurrent clear can remove the temporary entry first.
                if Path(temporary).exists():
                    raise
        except OSError as error:
            _LOGGER.debug("Unable to write to cache", exc_info=error)
            if temporary is not None:
                with contextlib.suppress(OSError):
                    Path(temporary).unlink()
            if _persist_dir_configured():
                raise CacheStorageError(
                    f"Unable to write to the persistent cache folder "
                    f"{_disk_cache_dir()} (blitnoi.cache.persistDir)"
                ) from error
            raise CacheStorageError("Unable to write to cache") from error

    def delete(self, key: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            self._path(key).unlink()

    def clear(self, key: str | None = None) -> None:
        if key is not None and "-" in key:
            # A localized write may have finished between the base scan
            # and the invalidation of this locale's in-flight computations.
            folder = _clearable_disk_folder()
            entry = folder / f"{self._function_key}-{key}.memo"
            if not entry.is_symlink() and entry.is_file():
                with contextlib.suppress(FileNotFoundError):
                    entry.unlink()
        else:
            _clear_disk_entries(self._function_key, key)


class _LocalCacheStorage(CacheStorage):
    """Blitnoï's storage, as Streamlit's local disk storage in its in-memory
    layer: entries in memory, and with `persist="disk"` in files too, which
    are read when memory does not have them."""

    def __init__(self, context: CacheStorageContext) -> None:
        self._memory = _MemoryCacheStorage(
            context.ttl_seconds,
            context.max_entries,
            context.max_size_bytes,
            display_name=context.function_display_name,
            persist=context.persist,
            budgeted=True,
        )
        self.cleared_by_manager = False
        self._disk = (
            _DiskCacheStorage(context.function_key)
            if context.persist == "disk"
            else None
        )

    def get(self, key: str) -> bytes:
        try:
            return self._memory.get(key)
        except CacheStorageKeyNotFoundError:
            if self._disk is None:
                raise
        value = self._disk.get(key)
        self._memory.set(key, value)
        return value

    def has(self, key: str) -> bool:
        return self._memory.has(key) or (self._disk is not None and self._disk.has(key))

    def set(self, key: str, value: bytes) -> None:
        self._memory.set(key, value)
        if self._disk is not None:
            self._disk.set(key, value)

    def delete(self, key: str) -> None:
        self._memory.delete(key)
        if self._disk is not None:
            self._disk.delete(key)

    def clear_value(self, key: str) -> None:
        self._memory.delete(key)
        # The base key is cleared first. Scan once for all its variants,
        # even those left by a different process or a removed catalog.
        if self._disk is not None:
            self._disk.clear(key)

    def clear(self) -> None:
        self._memory.clear()
        if self._disk is not None and not self.cleared_by_manager:
            self._disk.clear()

    def close(self) -> None:
        self._memory.close()

    def memory_stats(self, display_name: str) -> list[tuple[str, str, int]]:
        """The bytes of each entry in memory, pickled, as Streamlit measures
        them."""
        return [("st_cache_data", display_name, size) for size in self._memory.sizes()]


class _LocalCacheStorageManager(CacheStorageManager):
    """The storage Streamlit and Blitnoï use by default."""

    def create(self, context: CacheStorageContext) -> CacheStorage:
        return _LocalCacheStorage(context)

    def clear_all(self) -> None:
        _clear_disk_entries()

    def check_context(self, context: CacheStorageContext) -> None:
        if (
            context.persist == "disk"
            and context.ttl_seconds is not None
            and not math.isinf(context.ttl_seconds)
        ):
            _LOGGER.warning(
                "The cached function '%s' has a TTL that will be ignored. "
                "Persistent cached functions currently don't support TTL.",
                context.function_display_name,
            )


# Where `st.cache_data` keeps its entries (docs/specs/speci_issue_5849.md).
_storage_manager: CacheStorageManager = _LocalCacheStorageManager()
# The shared store of global caches, when one is configured; None for the
# local cache.
_shared_manager: _shared_cache.SharedCacheStorageManager | None = None
# The options the shared store was resolved from, which AppTest compares.
_resolved_from: tuple[str, ...] | None = None


def _manager_for(scope: str, display_name: str) -> CacheStorageManager:
    """The manager of a function's storage: the shared store's for the
    global caches it does not exclude, the local one otherwise (FR-4,
    FR-5)."""
    shared = _shared_manager
    if shared is not None and scope == "global" and shared.shared.shares(display_name):
        return shared
    return _storage_manager


class _DataCache(_Cache):
    """Pickled values, so that each read gets its own copy, in the storage
    the manager makes for the function: by default in memory, and with
    `persist="disk"` in files that outlive the process too."""

    def __init__(
        self,
        ttl_seconds: float | None,
        max_entries: int | None,
        persist: str | None,
        function_key: str = "",
        refresh_mode: str = "foreground",
        display_name: str = "",
        manager: CacheStorageManager | None = None,
        max_size_bytes: int | None = None,
    ) -> None:
        super().__init__(ttl_seconds, refresh_mode, display_name)
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self.max_size_bytes = max_size_bytes
        self.persist = persist
        self._function_key = function_key
        self.manager = manager if manager is not None else _storage_manager
        self._storage = self.manager.create(
            CacheStorageContext(
                function_key=function_key,
                function_display_name=display_name,
                ttl_seconds=_hard_ttl_seconds(refresh_mode, ttl_seconds),
                max_entries=max_entries,
                persist="disk" if persist == "disk" else None,
                max_size_bytes=max_size_bytes,
            )
        )
        # Entries of a shared store come with their age (FR-12).
        self._shared = hasattr(self._storage, "get_entry")
        # Orders a background refresh's write with the clears.
        self._lock = threading.Lock()

    def prepare_disk_clear(self) -> None:
        # Already detached: wait for the last writer before the manager
        # scans the directory once for all persistent functions.
        if self.persist == "disk" and isinstance(self._storage, _LocalCacheStorage):
            with self._lock:
                self._storage.cleared_by_manager = True

    def _read_shared(self, key: str) -> CachedResult:
        """An entry of the shared store: one that cannot be read is a miss,
        which the next write replaces (FR-8)."""
        try:
            # A shared store's, which self._shared tells it has.
            pickled, age = self._storage.get_entry(key)  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
        except CacheStorageKeyNotFoundError:
            raise CacheKeyNotFoundError from None
        try:
            entry = pickle.loads(pickled)  # noqa: S301 (signed, FR-19)
        except Exception as error:  # noqa: BLE001
            _LOGGER.debug(
                "Ignored an entry of the shared cache for %s that cannot be read: %s",
                self.display_name,
                error,
            )
            raise CacheKeyNotFoundError from None
        if not isinstance(entry, CachedResult):
            raise CacheKeyNotFoundError
        if entry.stored_at is not None:
            # Its age as the store tells it, on this replica's clock.
            entry.stored_at = _TIMER() - age
        return entry

    def read_result(self, key: str) -> CachedResult:
        if self._shared:
            return self._read_shared(key)
        try:
            pickled = self._storage.get(key)
        except CacheStorageKeyNotFoundError:
            raise CacheKeyNotFoundError from None
        except CacheStorageError as error:
            # A read that fails reaches the app, as in Streamlit.
            raise CacheError(str(error)) from error.__cause__
        try:
            entry = pickle.loads(pickled)  # noqa: S301 (written by write_result)
        except Exception as error:  # noqa: BLE001
            # An entry that cannot be read, as one a stopped process left on
            # disk, is a miss: it is deleted, and the value computed again
            # rather than failing every call.
            _LOGGER.warning(
                "Ignored an entry of the cache of %s that cannot be read (%s: %s).",
                self.display_name,
                type(error).__name__,
                error,
            )
            with contextlib.suppress(CacheStorageError, OSError):
                self._storage.delete(key)
            raise CacheKeyNotFoundError from None
        if not isinstance(entry, CachedResult):
            self._storage.delete(key)
            raise CacheKeyNotFoundError
        return entry

    def write_result(self, key: str, value: Any, messages: list[Any]) -> None:
        self._storage.set(key, self._pickled(key, value, messages))

    def _pickled(self, key: str, value: Any, messages: list[Any]) -> bytes:
        entry = CachedResult(value, messages, *_root_ids(), stored_at=self._stored_at())
        try:
            return pickle.dumps(entry, _PICKLE_PROTOCOL)
        except (pickle.PicklingError, TypeError) as error:
            raise CacheError(f"Failed to pickle {key}") from error

    def write_result_if_current(
        self,
        key: str,
        value: Any,
        messages: list[Any],
        token: CacheInvalidationToken,
    ) -> bool:
        if not self.token_is_current(token):
            return False
        # Pickled outside the lock. When a clear wins while it is pickled,
        # the check under the lock drops the value without touching storage.
        try:
            pickled = self._pickled(key, value, messages)
        except CacheError:
            # A value that is no longer wanted comes back to its caller
            # without being cached, so whether it pickles no longer matters.
            if not self.token_is_current(token):
                return False
            raise
        with self._lock:
            if not self.token_is_current(token):
                return False
            self._storage.set(key, pickled)
            return True

    def write_background_refresh_result(
        self,
        key: str,
        value: Any,
        expected_generation: int,
        expected_key_generation: int,
    ) -> bool:
        if self.refresh_is_orphaned(key, expected_generation, expected_key_generation):
            return False
        entry = CachedResult(value, [], *_root_ids(), stored_at=_TIMER())
        try:
            pickled = pickle.dumps(entry, _PICKLE_PROTOCOL)
        except (pickle.PicklingError, TypeError) as error:
            raise CacheError(f"Failed to pickle {key}") from error
        with self._lock:
            # Cleared or evicted meanwhile: the refresh does not bring it back.
            if self.refresh_is_orphaned(
                key, expected_generation, expected_key_generation
            ) or not self._storage.has(key):
                return False
            self._storage.set(key, pickled)
            return True

    def _clear(self, key: str | None) -> None:
        with self._lock:
            if not key:
                self._storage.clear()
            elif isinstance(self._storage, _LocalCacheStorage):
                self._storage.clear_value(key)
            else:
                self._storage.delete(key)

    def close(self) -> None:
        self._storage.close()

    def memory_stats(self, *, expensive: bool) -> list[tuple[str, str, int]]:
        """The bytes of each value held in memory, pickled, as Streamlit
        measures them."""
        stats = getattr(self._storage, "memory_stats", None)
        return stats(self.display_name) if stats is not None else []

    def entry_count(self) -> int:
        """The entries held in memory, for the run metrics (Blitnoï
        extension, docs/specs/speci_issue_9159.md, FR-5)."""
        return len(self.memory_stats(expensive=False))


class _ResourceCache(_Cache):
    """Values as they are, shared by every call."""

    def __init__(
        self,
        max_entries: float,
        ttl_seconds: float,
        validate: Callable[[Any], bool] | None,
        on_release: Callable[[Any], None],
        refresh_mode: str = "foreground",
        display_name: str = "",
    ) -> None:
        super().__init__(ttl_seconds, refresh_mode, display_name)
        self.validate = validate
        self._on_release = on_release
        self._metrics = _cache_metrics.get_cache_metrics().get_function_metrics(
            _RESOURCE, display_name
        )
        self._values = TTLCleanupCache(
            maxsize=max_entries,
            ttl=_hard_ttl_seconds(refresh_mode, ttl_seconds),
            timer=_TIMER,
            on_release=lambda result: on_release(result.value),
            on_evict=self._metrics.record_evictions,
        )
        self._lock = threading.Lock()

    @property
    def max_entries(self) -> float:
        return self._values.maxsize

    @property
    def ttl_seconds(self) -> float | None:
        return self.fresh_ttl_seconds

    def write_background_refresh_result(
        self,
        key: str,
        value: Any,
        expected_generation: int,
        expected_key_generation: int,
    ) -> bool:
        # The value a refresh does not keep, or the one it replaces, is
        # released, as in Streamlit.
        released = value
        written = False
        with self._lock:
            if (
                not self.refresh_is_orphaned(
                    key, expected_generation, expected_key_generation
                )
                and key in self._values
            ):
                written = True
                released = self._values[key].value
                self._values[key] = CachedResult(
                    value, [], *_root_ids(), stored_at=_TIMER()
                )
                if released is value:
                    return True
        try:
            self._on_release(released)
        except Exception:
            _LOGGER.warning(
                "on_release raised while releasing a resource during a background "
                "cache refresh.",
                exc_info=True,
            )
        return written

    def read_result(self, key: str) -> CachedResult:
        with self._lock:
            if key not in self._values:
                raise CacheKeyNotFoundError
            result: CachedResult = self._values[key]
            if self.validate is not None and not self.validate(result.value):
                del self._values[key]
                self._metrics.record_evictions("validate")
                raise CacheKeyNotFoundError
            return result

    def write_result(self, key: str, value: Any, messages: list[Any]) -> None:
        with self._lock:
            self._values[key] = CachedResult(
                value, messages, *_root_ids(), stored_at=self._stored_at()
            )

    def write_result_if_current(
        self,
        key: str,
        value: Any,
        messages: list[Any],
        token: CacheInvalidationToken,
    ) -> bool:
        with self._lock:
            if not self.token_is_current(token):
                # Its owner still returns this value, so it stays alive.
                return False
            self._values[key] = CachedResult(
                value, messages, *_root_ids(), stored_at=self._stored_at()
            )
            return True

    def _clear(self, key: str | None) -> None:
        with self._lock:
            if key is None:
                errors = []
                while len(self._values) > 0:
                    try:
                        self._values.popitem()
                    except Exception as error:  # noqa: BLE001
                        errors.append(error)
                for failure in errors:
                    _LOGGER.warning("Error clearing resource cache: %s", failure)
            elif key in self._values:
                self._values.safe_del(key)

    def entry_count(self) -> int:
        """The values held, for the run metrics (Blitnoï extension,
        docs/specs/speci_issue_9159.md, FR-5)."""
        with self._lock:
            return len(self._values)

    def memory_stats(self, *, expensive: bool) -> list[tuple[str, str, int]]:
        """As Streamlit measures resources: each value's size when memory
        stats are expensive, or else the number of values; nothing for an
        empty cache."""
        with self._lock:
            entries = list(self._values.values())
        if not entries:
            return []
        sizes = (
            [safe_sizeof(entry) for entry in entries] if expensive else [len(entries)]
        )
        return [("st_cache_resource", self.display_name, size) for size in sizes]


def safe_sizeof(value: Any) -> int:
    """The memory `value` takes, with what it refers to, as Streamlit's
    `safe_sizeof` measures it with pympler when it is installed; 0 when it
    cannot be measured."""
    try:
        from pympler.asizeof import asizeof  # noqa: PLC0415
    except ImportError:
        return _deep_sizeof(value)
    try:
        return int(asizeof(value))
    except (TypeError, ReferenceError):
        return 0


def _deep_sizeof(value: Any) -> int:
    """The memory of `value` and of the objects it refers to, each counted
    once, without pympler."""
    seen: set[int] = set()
    pending = [value]
    total = 0
    while pending:
        item = pending.pop()
        if id(item) in seen or isinstance(item, type):
            continue
        seen.add(id(item))
        try:
            total += sys.getsizeof(item)
        except TypeError:
            continue
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            pending.extend(item)
        elif hasattr(item, "__dict__"):
            pending.append(vars(item))
        elif hasattr(item, "__slots__"):
            pending.extend(
                getattr(item, slot) for slot in item.__slots__ if hasattr(item, slot)
            )
    return total


def _session_id() -> str:
    context = current()
    if context is None or context.session_id is None:
        raise StreamlitAPIException(
            "A session-scoped cache was accessed outside of the app execution thread. "
            "Make sure all session-scoped caches are read during rendering and not "
            "read in background threads."
        )
    return context.session_id


def _close(cache: Any) -> None:
    """Releases the storage of a cache that is replaced or forgotten."""
    close = getattr(cache, "close", None)
    if close is not None:
        close()


_CacheT = TypeVar("_CacheT", bound=_Cache)


class _Caches(Generic[_CacheT]):
    """The caches of every function, globally or per session."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._caches: dict[str | None, dict[str, _CacheT]] = {}

    def get(
        self,
        key: str,
        scope: str,
        matches: Callable[[_CacheT], bool],
        create: Callable[[], _CacheT],
    ) -> _CacheT:
        session_id = None if scope == "global" else _session_id()
        with self._lock:
            caches = self._caches.setdefault(session_id, {})
            cache = caches.get(key)
            if cache is not None and matches(cache):
                return cache
            # New parameters, new cache, as in Streamlit: refreshes of the old
            # one are thrown away.
            if cache is not None:
                cache.mark_detached()
                _close(cache)
            caches[key] = cache = create()
            return cache

    def forget_all(self) -> None:
        """Forgets every cache, whose storage is replaced, and leaves what
        the storages hold."""
        with self._lock:
            caches = [
                cache for caches in self._caches.values() for cache in caches.values()
            ]
            self._caches = {}
        for cache in caches:
            cache.mark_detached()
            _close(cache)

    def clear_session(self, session_id: str) -> None:
        """Clears and closes the caches of a session: as in Streamlit 1.67,
        an error does not stop the others, and the first is raised at the
        end."""
        with self._lock:
            caches = self._caches.pop(session_id, None)
        first_error: Exception | None = None
        for cache in (caches or {}).values():
            # Detached, so that a refresh that ends after the session is
            # thrown away.
            cache.mark_detached()
            for step in (cache.clear, functools.partial(_close, cache)):
                try:
                    step()
                except Exception as error:  # noqa: BLE001 (raised below)
                    if first_error is None:
                        first_error = error
        if first_error is not None:
            raise first_error

    def clear_all(self, clear_storage: Callable[[], None] | None = None) -> None:
        """Clears and closes every cache, after `clear_storage`, the
        manager's `clear_all()`. As in Streamlit 1.67, the registry is
        detached first, so that an error cannot leave a cache to reuse, an
        error does not stop the rest, and the first is raised at the end."""
        with self._lock:
            caches = [
                cache for caches in self._caches.values() for cache in caches.values()
            ]
            self._caches = {}
        for cache in caches:
            cache.mark_detached()
        first_error: Exception | None = None
        if clear_storage is not None:
            for cache in caches:
                if isinstance(cache, _DataCache):
                    cache.prepare_disk_clear()
            try:
                clear_storage()
            except NotImplementedError:
                pass
            except Exception as error:  # noqa: BLE001 (raised below)
                first_error = error
        steps: tuple[Callable[[], object], ...] = (
            *(cache.clear for cache in caches),
            *(functools.partial(_close, cache) for cache in caches),
        )
        for step in steps:
            try:
                step()
            except Exception as error:  # noqa: BLE001 (raised below)
                if first_error is None:
                    first_error = error
        if first_error is not None:
            raise first_error

    def all(self) -> list[_CacheT]:
        with self._lock:
            return [
                cache for caches in self._caches.values() for cache in caches.values()
            ]


_data_caches: _Caches[_DataCache] = _Caches()
_resource_caches: _Caches[_ResourceCache] = _Caches()


def memory_stats() -> tuple[list[tuple[str, str, int]], list[tuple[str, str, int]]]:
    """The memory of the entries of `st.cache_data` and `st.cache_resource`,
    for `/_stcore/metrics`."""
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    expensive = bool(_config.get_option("server.enableExpensiveMemoryStats"))
    data = [
        stat
        for cache in _data_caches.all()
        for stat in cache.memory_stats(expensive=expensive)
    ]
    resource = [
        stat
        for cache in _resource_caches.all()
        for stat in cache.memory_stats(expensive=expensive)
    ]
    return data, resource


def clear_session(session_id: str) -> None:
    """Forgets the session-scoped caches of a session that ended."""
    _data_caches.clear_session(session_id)
    _resource_caches.clear_session(session_id)


_CACHE_OPTIONS = (
    "blitnoi.cache.backend",
    "blitnoi.cache.storageManager",
    "blitnoi.cache.redisUrl",
    "blitnoi.cache.redisCaFile",
    "blitnoi.cache.objectStoreUrl",
    "blitnoi.cache.timeout",
    "blitnoi.cache.namespace",
    "blitnoi.cache.signingKey",
    "blitnoi.cache.allowUnsignedEntries",
    "blitnoi.cache.retryInterval",
    "blitnoi.cache.localTtl",
    "blitnoi.cache.exclude",
)


def _cache_options() -> tuple[str, ...]:
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    return tuple(repr(_config.get_option(key)) for key in _CACHE_OPTIONS)


def configure_storage(
    manager: Any = None, *, script_path: str | None = None, budget: bool = True
) -> None:
    """Selects where `st.cache_data` keeps its entries, when the server
    starts: the manager given to `st.App`, or else the store the
    `blitnoi.cache.*` options select (docs/specs/speci_issue_5849.md, FR-3);
    and, with `budget`, applies `server.maxCacheDataSize`, which AppTest
    leaves off, as Streamlit's does.
    Raises StreamlitAPIException for a wrong configuration (FR-23)."""
    global _shared_manager, _resolved_from  # noqa: PLW0603
    from blitnoi import _shared_cache  # noqa: PLC0415

    if budget:
        # The byte budget of `server.maxCacheDataSize`, which Streamlit reads
        # when the server starts.
        _global_cache_budget.reconfigure_global_cache_budget_from_config()
    shared = _shared_cache.resolve(manager, script_path=script_path)
    _resolved_from = _cache_options() if manager is None else None
    if shared is None and _shared_manager is None:
        return
    _shared_manager = (
        None
        if shared is None
        else _shared_cache.SharedCacheStorageManager(
            shared, _storage_manager, _MemoryCacheStorage
        )
    )
    # The caches made so far are made again, in the new storage.
    _data_caches.forget_all()


def configure_for_app_test() -> None:
    """AppTest keeps the local cache unless the test itself set
    `blitnoi.cache.backend` (FR-26): a test suite never writes to the store
    its project's config.toml selects."""
    global _shared_manager, _resolved_from  # noqa: PLW0603
    from blitnoi import _config  # noqa: PLC0415 (import cycle)

    if not _config.set_in_code("blitnoi.cache.backend"):
        if _shared_manager is not None:
            _shared_manager = _resolved_from = None
            _data_caches.forget_all()
        return
    if _shared_manager is None or _cache_options() != _resolved_from:
        configure_storage(budget=False)


# Cached functions.


class _CachedFuncInfo:
    def __init__(
        self,
        cache_type: str,
        func: Callable[..., Any],
        hash_funcs: dict[Any, Callable[[Any], Any]] | None,
        show_spinner: bool | str,
        show_time: bool,
        scope: str,
        get_cache: Callable[[str, str], _Cache],
        refresh_mode: str = "foreground",
    ) -> None:
        self.cache_type = cache_type
        self.func = func
        self.hash_funcs = hash_funcs
        self.show_spinner = show_spinner
        self.show_time = show_time
        self.scope = scope
        self.get_cache = get_cache
        self.refresh_mode = refresh_mode
        if inspect.isasyncgenfunction(func):
            raise StreamlitAPIException(
                "Async-generator functions cannot be cached. Async generators produce "
                "streams that are one-shot iterators, rather than a single cacheable "
                "result. Consume the async generator and return a materialized result "
                "from an ordinary coroutine function if appropriate.",
                error_id="async-generator-function-not-cacheable",
            )
        self.is_async = inspect.iscoroutinefunction(func)
        if self.is_async and refresh_mode == "background":
            raise StreamlitValueError(
                "refresh_mode",
                ['"foreground"'],
                detail=(
                    "Background refresh is not supported for coroutine functions "
                    '(`async def`). Use `refresh_mode="foreground"` instead.'
                ),
            )


# The parameters of a cached function, and what it returns.
_P = ParamSpec("_P")
_R = TypeVar("_R")
_MethodP = ParamSpec("_MethodP")
_MethodT = TypeVar("_MethodT")


class BoundCachedFunc(Generic[_P, _R]):
    """A cached method, bound to its instance."""

    if TYPE_CHECKING:
        # The function's own, which functools.update_wrapper copies.
        __name__: str
        __qualname__: str
        __wrapped__: Callable[..., _R]

    def __init__(self, cached_func: CachedFunc[..., _R], instance: Any) -> None:
        self._cached_func = cached_func
        self._instance = instance

    def __call__(self, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        return self._cached_func(self._instance, *args, **kwargs)

    def __repr__(self) -> str:
        return f"<BoundCachedFunc: {self._cached_func._info.func} of {self._instance}>"

    def clear(self, *args: Any, **kwargs: Any) -> None:
        if args or kwargs:
            self._cached_func.clear(self._instance, *args, **kwargs)
        else:
            self._cached_func.clear()


class CachedFunc(Generic[_P, _R]):
    """A function decorated with `st.cache_data` or `st.cache_resource`."""

    if TYPE_CHECKING:
        # The function's own, which functools.update_wrapper copies.
        __name__: str
        __qualname__: str
        __wrapped__: Callable[..., _R]

    def __init__(self, info: _CachedFuncInfo) -> None:
        self._info = info
        self._function_key = _function_key(info.cache_type, info.func)
        # As Streamlit names cached functions in its metrics.
        module = getattr(info.func, "__module__", "?")
        qualname = getattr(info.func, "__qualname__", "?")
        self._display_name = f"{module}.{qualname}"
        # Streamlit's metrics of the function, on `/_stcore/metrics`.
        self._metrics = _cache_metrics.get_cache_metrics().get_function_metrics(
            info.cache_type, self._display_name
        )
        if info.refresh_mode == "background":
            self._metrics.enable_background_refresh()

    def __repr__(self) -> str:
        return f"<CachedFunc: {self._info.func}>"

    # Any on the class, as in Streamlit: a classmethod binds it to the class.
    @overload
    def __get__(self, instance: None, owner: Any = None) -> Any: ...
    @overload
    def __get__(
        self: CachedFunc[Concatenate[Any, _MethodP], _MethodT],
        instance: Any,
        owner: Any = None,
    ) -> BoundCachedFunc[_MethodP, _MethodT]: ...
    @overload
    def __get__(self, instance: Any, owner: Any = None) -> Any: ...
    def __get__(self, instance: Any, owner: Any = None) -> Any:
        if instance is None:
            return self
        return functools.update_wrapper(BoundCachedFunc(self, instance), self)

    def __call__(self, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        spinner_message = None
        if isinstance(self._info.show_spinner, str):
            spinner_message = self._info.show_spinner
        elif (
            self._info.show_spinner is True and not _skeleton_slot.is_in_skeleton_slot()
        ):
            # Inside a skeleton's slot, the skeleton is the loading indicator;
            # custom text still shows, as its label (Streamlit 1.68).
            name = self._info.func.__qualname__  # ty: ignore[missing-attribute]
            call = f"{name}()" if not args and not kwargs else f"{name}(...)"
            spinner_message = f"Running `{call}`."
        if self._info.is_async:
            # A coroutine function gives back an awaitable: awaiting it reads
            # the cache and, on a miss, awaits the function and caches what
            # it returned. Driving the awaitable is the caller's to do.
            waiting: Any = self._call_async(args, kwargs, spinner_message)
            return cast("_R", waiting)
        info = self._info
        cache = info.get_cache(self._function_key, self._display_name)
        key = _with_locale(
            self._function_key,
            _value_key(info.cache_type, info.func, args, kwargs, info.hash_funcs),
        )
        # Only a hit is recorded here, as in Streamlit 1.68: `_miss` records a
        # miss just before it runs the function, and a hit if another caller's
        # computation filled the entry while this call waited for it.
        try:
            result = cache.read_result(key)
        except CacheKeyNotFoundError:
            pass
        else:
            # A stale value served during a background refresh is a hit too.
            self._record_hit()
            if cache.is_stale(result):
                self._maybe_refresh(cache, key, result.stored_at, args, kwargs)
            return cast("_R", self._hit(result))
        if spinner_message is not None and not in_cached_function.get():
            from blitnoi._delta_generator import main_dg  # noqa: PLC0415

            spinner: contextlib.AbstractContextManager[Any] = main_dg.spinner(
                spinner_message, _cache=True, show_time=info.show_time
            )
        else:
            spinner = contextlib.nullcontext()
        # Inline rather than in a method of its own, so that a memoized
        # recursion keeps its depth (Streamlit 1.68, #18161).
        call_timer = _cache_metrics.CacheCallTimer(self._metrics)
        try:
            with spinner:
                return cast("_R", self._miss(cache, key, args, kwargs, call_timer))
        finally:
            call_timer.finish()

    def _record_hit(self) -> None:
        """A lookup that found its value, and whether the shared store
        answered it (Blitnoï extension, docs/specs/speci_issue_5849.md)."""
        self._metrics.record_hit(shared=_observability.take_shared_hit())

    def _hit(self, result: CachedResult) -> Any:
        # The call, for the run's trace (Blitnoï extension,
        # docs/specs/speci_issue_9159.md, FR-16).
        if _observability.TRACING:
            _observability.count_hit()
        # What the shared store answered is forgotten once the value is
        # served, whoever recorded the hit.
        _observability.take_shared_hit()
        # Background caches do not show the elements of their function again.
        if self._info.refresh_mode != "background":
            _replay(result, self._info.cache_type, self._info.func)
        return result.value

    def _maybe_refresh(
        self,
        cache: _Cache,
        key: str,
        stale_stored_at: float | None,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> None:
        """Starts computing a stale value again in a background thread,
        unless it is already, failed a moment ago, or a refresh already
        replaced the stale entry (stored at `stale_stored_at`) after this
        caller read it."""
        if cache.in_refresh_cooldown(key):
            return
        lock = cache.compute_value_lock(key)
        if not lock.acquire(blocking=False):
            return
        if stale_stored_at is not None and cache.refreshed_since(key, stale_stored_at):
            lock.release()
            return
        scheduled = False
        try:
            from blitnoi import _i18n  # noqa: PLC0415

            triggered_at = _TIMER()
            # The worker has no session: it computes in the locale of the
            # caller, whose key it writes under.
            locale = _i18n.resolve()
            generation = cache.generation
            key_generation = cache.key_generation(key)
            scheduled = _background_refreshes.submit(
                lambda: self._refresh(
                    cache,
                    key,
                    args,
                    kwargs,
                    lock,
                    triggered_at,
                    generation,
                    key_generation,
                    locale,
                )
            )
        except Exception:
            _LOGGER.warning(
                "Failed to trigger background cache refresh.", exc_info=True
            )
        finally:
            if not scheduled:
                # A busy pool, no threads or a failure: the stale value is
                # served, and a later read tries again.
                lock.release()
                self._metrics.record_background_refresh("skipped")

    def _refresh(
        self,
        cache: _Cache,
        key: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        lock: _ComputeLock,
        triggered_at: float,
        generation: int,
        key_generation: int,
        locale: Any,
    ) -> None:
        from blitnoi import _i18n  # noqa: PLC0415

        _i18n.pinned.set(locale)
        try:
            with _observability.computing(self._info.cache_type, self._display_name):
                compute_start = time.perf_counter()
                try:
                    value = self._info.func(*args, **kwargs)
                finally:
                    self._metrics.record_compute_duration(
                        time.perf_counter() - compute_start, trigger="refresh"
                    )
            _reject_awaitable(self._info.cache_type, self._info.func, value)
            if cache.write_background_refresh_result(
                key, value, generation, key_generation
            ):
                # Recorded before the lock is released, so that the next
                # caller that takes it sees the record.
                cache.record_refresh_written(key, triggered_at)
            cache.clear_refresh_cooldown(key)
            self._metrics.record_background_refresh("success")
        except Exception as error:  # noqa: BLE001
            cache.mark_refresh_failed(key)
            self._metrics.record_background_refresh("error")
            _LOGGER.warning(
                "Background cache refresh failed for %s: %s",
                getattr(self._info.func, "__qualname__", "?"),
                error,
            )
        finally:
            lock.release()

    @contextlib.contextmanager
    def _reading_locale(self, read_locale: list[bool]) -> Generator[None]:
        """Tells whether the call read the viewer's locale (Blitnoï extension,
        docs/specs/speci_issue_1353.md)."""
        from blitnoi import _i18n  # noqa: PLC0415

        token = _i18n.reading.set(read_locale)
        try:
            yield
        finally:
            _i18n.reading.reset(token)

    def _locale_key(self, key: str, read_locale: list[bool]) -> str:
        """The key the value is written under: a function that read the
        locale gets an entry per locale from now on."""
        # Another first caller may have registered the function while
        # this one waited. Only the key itself tells us if it has a tag.
        if read_locale and "-" not in key:
            _LOCALE_DEPENDENT.add(self._function_key)
            return _with_locale(self._function_key, key)
        return key

    def _store(
        self,
        cache: _Cache,
        key: str,
        value: Any,
        token: CacheInvalidationToken | None = None,
    ) -> Any:
        """Writes a value that has just been computed, or awaited, and gives
        it back. With a `token`, a clear that came first drops the write, and
        the value still reaches the caller that computed it."""
        messages = _REPLAY_CONTEXTS[self._info.cache_type].most_recent
        if self._info.refresh_mode == "background":
            if messages:
                self._warn_about_elements()
            messages = []
        try:
            if token is None:
                cache.write_result(key, value, messages)
            elif not cache.write_result_if_current(key, value, messages, token):
                return value
            cache.clear_refresh_cooldown(key)
        except (CacheError, RuntimeError) as error:
            if is_unevaluated(value):
                raise UnevaluatedDataFrameError(
                    f"The function {_func_name_md(self._info.func)} is decorated "
                    "with `st.cache_data` but it returns an unevaluated data object "
                    f"of type `{_qualified_type_name(value)}`. Please convert the "
                    "object to a serializable format (e.g. Pandas DataFrame) before "
                    "returning it, so `st.cache_data` can serialize and cache it."
                ) from error
            raise UnserializableReturnValueError(self._info.func, value) from error
        return value

    def _miss(
        self,
        cache: _Cache,
        key: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        call_timer: _cache_metrics.CacheCallTimer,
    ) -> Any:
        with _hold_compute_lock(cache.compute_value_lock(key), call_timer):
            # Another session may have computed it while this one waited: a
            # hit.
            try:
                result = cache.read_result(key)
            except CacheKeyNotFoundError:
                pass
            else:
                call_timer.record_hit(shared=_observability.take_shared_hit())
                return self._hit(result)
            token = cache.invalidation_token(key)
            replay_context = _REPLAY_CONTEXTS[self._info.cache_type]
            read_locale: list[bool] = []
            with (
                self._reading_locale(read_locale),
                replay_context.calling_cached_function(),
                _observability.computing(self._info.cache_type, self._display_name),
            ):
                call_timer.begin_compute()
                try:
                    value = self._info.func(*args, **kwargs)
                finally:
                    call_timer.end_compute()
            _reject_awaitable(self._info.cache_type, self._info.func, value)
            return self._store(cache, self._locale_key(key, read_locale), value, token)

    async def _call_async(
        self, args: tuple[Any, ...], kwargs: dict[str, Any], spinner_message: str | None
    ) -> Any:
        """`__call__` of a coroutine function, awaited by its caller."""
        info = self._info
        cache = info.get_cache(self._function_key, self._display_name)
        key = _with_locale(
            self._function_key,
            _value_key(info.cache_type, info.func, args, kwargs, info.hash_funcs),
        )
        # As in the sync path, a call is a miss only once it runs the function.
        try:
            result = cache.read_result(key)
        except CacheKeyNotFoundError:
            pass
        else:
            self._record_hit()
            # A coroutine function is never a background cache, so a value
            # read here is never stale.
            return self._hit(result)
        if spinner_message is not None and not in_cached_function.get():
            from blitnoi._delta_generator import main_dg  # noqa: PLC0415

            spinner: contextlib.AbstractContextManager[Any] = main_dg.spinner(
                spinner_message, _cache=True, show_time=info.show_time
            )
        else:
            spinner = contextlib.nullcontext()
        call_timer = _cache_metrics.CacheCallTimer(self._metrics)
        try:
            with spinner:
                return await self._miss_async(cache, key, args, kwargs, call_timer)
        finally:
            call_timer.finish()

    async def _miss_async(
        self,
        cache: _Cache,
        key: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        call_timer: _cache_metrics.CacheCallTimer,
    ) -> Any:
        """Awaits the function on a miss, and caches what it returned.

        Callers of the same key share one computation without holding a
        thread of an event loop: the signal belongs to no loop, so callers
        of other script threads wait on it too. An owner that failed or was
        cancelled wakes them, and one of them computes it again.
        """
        while True:
            future, is_owner, token = cache.claim_async_compute(key)
            if not is_owner:
                # Shielded: cancelling one waiter would otherwise cancel the
                # shared signal for the owner and for every other waiter.
                call_timer.begin_wait()
                await asyncio.shield(asyncio.wrap_future(future))
                call_timer.end_wait()
                try:
                    result = cache.read_result(key)
                except CacheKeyNotFoundError:
                    # The owner failed, was cancelled, or its value was
                    # cleared: compete to own the next attempt.
                    continue
                call_timer.record_hit(shared=_observability.take_shared_hit())
                return self._hit(result)
            try:
                # A value may have been written between the read above and
                # this claim.
                try:
                    result = cache.read_result(key)
                except CacheKeyNotFoundError:
                    pass
                else:
                    call_timer.record_hit(shared=_observability.take_shared_hit())
                    return self._hit(result)
                replay_context = _REPLAY_CONTEXTS[self._info.cache_type]
                read_locale: list[bool] = []
                with (
                    self._reading_locale(read_locale),
                    replay_context.calling_cached_function(),
                    _observability.computing(self._info.cache_type, self._display_name),
                ):
                    call_timer.begin_compute()
                    try:
                        value = await self._info.func(*args, **kwargs)
                    finally:
                        call_timer.end_compute()
                stored_key = self._locale_key(key, read_locale)
                # The token keeps the original key even when this first
                # computation discovers a dependency on the locale.
                return self._store(cache, stored_key, value, token)
            finally:
                cache.complete_async_compute(key, future)

    def _warn_about_elements(self) -> None:
        """Background caches do not show their function's elements again,
        which Streamlit warns about, in the log and in the app."""
        from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)

        warning = CachedStFunctionInBackgroundModeWarning(
            self._info.cache_type, self._info.func
        )
        _LOGGER.warning("%s", warning, stack_info=True)
        main_dg.exception(warning)

    def clear(self, *args: Any, **kwargs: Any) -> None:
        """Clears the cache of this function, or only of the call with these
        arguments."""
        info = self._info
        cache = info.get_cache(self._function_key, self._display_name)
        if not (args or kwargs):
            cache.clear(None)
            return
        key = _value_key(info.cache_type, info.func, args, kwargs, info.hash_funcs)
        cache.clear(key)
        # The call's entry in each locale (docs/specs/speci_issue_1353.md,
        # FR-24).
        shared = isinstance(cache, _DataCache) and cache._shared
        for localized_key in _localized_keys(self._function_key, key, shared=shared):
            cache.clear(localized_key)


def _check_refresh_mode(refresh_mode: Any, ttl_seconds: float | None) -> None:
    if refresh_mode not in ("foreground", "background"):
        raise StreamlitValueError("refresh_mode", ["foreground", "background"])
    if refresh_mode == "background":
        if ttl_seconds is None:
            raise StreamlitMissingRequiredParameterError(
                "ttl",
                detail='Set a positive `ttl` (for example `ttl="1h"`) or use '
                '`refresh_mode="foreground"`.',
            )
        if ttl_seconds <= 0:
            raise StreamlitValueError(
                "ttl",
                ["a positive duration"],
                detail="Background refresh requires a positive `ttl` (for example "
                '`ttl="1h"`) or `refresh_mode="foreground"`.',
            )


def _is_async_callable(func: Callable[..., Any]) -> bool:
    """Whether `func` can be told to be a coroutine or async-generator
    callable."""
    if inspect.iscoroutinefunction(func) or inspect.isasyncgenfunction(func):
        return True
    # `iscoroutinefunction` looks at the object itself, so an instance whose
    # `__call__` is async is told by its type.
    call = type(func).__call__
    return inspect.iscoroutinefunction(call) or inspect.isasyncgenfunction(call)


def _check_lifecycle_callback(callback: Any, parameter: str) -> None:
    """Refuses an async `validate` or `on_release`: they are called without
    being awaited, so an async one never runs, and its awaitable is dropped,
    which reads as a successful check or a finished release."""
    if callback is not None and _is_async_callable(callback):
        raise StreamlitAPIException(
            f"The `{parameter}` callback of `st.cache_resource` must be a "
            "synchronous function. Async callbacks are never awaited; call "
            "the coroutine from a synchronous wrapper instead.",
            error_id="cache-resource-async-lifecycle-callback",
        )


def _check_scope(scope: Any) -> None:
    if scope not in ("global", "session"):
        raise StreamlitValueError("scope", ["'global'", "'session'"])


@_docs.extends(
    """
    func : callable
        May also be an async function, which caches its awaited value, as in
        Streamlit. A script that awaits at top level awaits the cached
        function directly, on its session's loop.
    """,
    """
    scope : "global" or "session"
        A session cache lives in memory. Combining scope="session" with
        persist=True or persist="disk" raises an error.
    """,
)
class CacheDataAPI:
    """`st.cache_data`: caches what a function returns, as a pickled copy.

    Async functions cache their awaited value, as in Streamlit 1.66.
    """

    @overload
    def __call__(
        self,
        func: Callable[_P, _R],
        *,
        ttl: float | datetime.timedelta | str | None = None,
        max_entries: int | None = None,
        max_size: int | str | None = None,
        show_spinner: bool | str = True,
        show_time: bool = False,
        persist: str | bool | None = None,
        hash_funcs: dict[Any, Callable[[Any], Any]] | None = None,
        scope: str = "global",
        refresh_mode: str = "foreground",
    ) -> CachedFunc[_P, _R]: ...
    @overload
    def __call__(
        self,
        func: None = None,
        *,
        ttl: float | datetime.timedelta | str | None = None,
        max_entries: int | None = None,
        max_size: int | str | None = None,
        show_spinner: bool | str = True,
        show_time: bool = False,
        persist: str | bool | None = None,
        hash_funcs: dict[Any, Callable[[Any], Any]] | None = None,
        scope: str = "global",
        refresh_mode: str = "foreground",
    ) -> Callable[[Callable[_P, _R]], CachedFunc[_P, _R]]: ...
    # Functions whose types the first cannot tell, such as one of two.
    @overload
    def __call__(
        self,
        func: Callable[..., Any] | None = None,
        *,
        ttl: float | datetime.timedelta | str | None = None,
        max_entries: int | None = None,
        max_size: int | str | None = None,
        show_spinner: bool | str = True,
        show_time: bool = False,
        persist: str | bool | None = None,
        hash_funcs: dict[Any, Callable[[Any], Any]] | None = None,
        scope: str = "global",
        refresh_mode: str = "foreground",
    ) -> Any: ...
    def __call__(
        self,
        func: Callable[..., Any] | None = None,
        *,
        ttl: float | datetime.timedelta | str | None = None,
        max_entries: int | None = None,
        max_size: int | str | None = None,
        show_spinner: bool | str = True,
        show_time: bool = False,
        persist: str | bool | None = None,
        hash_funcs: dict[Any, Callable[[Any], Any]] | None = None,
        scope: str = "global",
        refresh_mode: str = "foreground",
    ) -> Any:
        persist_string = (
            persist if persist not in (True, False) else ("disk" if persist else None)
        )
        if persist_string not in (None, "disk"):
            raise StreamlitValueError("persist", ["'disk'", "None"])
        _check_scope(scope)
        if scope == "session" and persist_string is not None:
            raise StreamlitIncompatibleParametersError(
                "scope='session'",
                f"persist={persist!r}",
                explanation="Disk entries are shared across sessions. "
                "Use persist=None to keep session data private.",
            )
        max_size_bytes = _byte_util.cache_data_max_size_to_bytes(max_size)
        _check_refresh_mode(
            refresh_mode, time_to_seconds(ttl, coerce_none_to_inf=False)
        )
        if refresh_mode == "background" and persist_string is not None:
            raise StreamlitIncompatibleParametersError(
                "refresh_mode='background'",
                f"persist={persist!r}",
                explanation="Persisted (disk) caches do not support TTL-based "
                "expiration, which background refresh requires. Use `persist=None` with "
                '`refresh_mode="background"`, or use `refresh_mode="foreground"`.',
            )
        ttl_seconds = time_to_seconds(ttl, coerce_none_to_inf=False)

        def get_cache(function_key: str, display_name: str = "") -> _Cache:
            manager = _manager_for(scope, display_name)
            return _data_caches.get(
                function_key,
                scope,
                lambda cache: (
                    cache.ttl_seconds == ttl_seconds
                    and cache.max_entries == max_entries
                    and cache.max_size_bytes == max_size_bytes
                    and cache.persist == persist_string
                    and cache.refresh_mode == refresh_mode
                    and cache.manager is manager
                ),
                lambda: _DataCache(
                    ttl_seconds,
                    max_entries,
                    persist_string,
                    function_key,
                    refresh_mode,
                    display_name,
                    manager,
                    max_size_bytes,
                ),
            )

        def wrap(f: Callable[..., Any]) -> CachedFunc[..., Any]:
            # As Streamlit does when a function is decorated: the local
            # storage warns about a ttl that files ignore.
            display_name = (
                f"{getattr(f, '__module__', '?')}.{getattr(f, '__qualname__', '?')}"
            )
            _manager_for(scope, display_name).check_context(
                CacheStorageContext(
                    function_key="DUMMY_KEY",
                    function_display_name=getattr(f, "__name__", "?"),
                    ttl_seconds=ttl_seconds,
                    max_entries=max_entries,
                    persist="disk" if persist_string == "disk" else None,
                    max_size_bytes=max_size_bytes,
                )
            )
            info = _CachedFuncInfo(
                _DATA,
                f,
                hash_funcs,
                show_spinner,
                show_time,
                scope,
                get_cache,
                refresh_mode,
            )
            cached: CachedFunc[..., Any] = CachedFunc(info)
            functools.update_wrapper(cached, f)
            return cached

        return wrap if func is None else wrap(func)

    def clear(self) -> None:
        """Clears every `st.cache_data` cache, on disk too, as Streamlit does."""
        _data_caches.clear_all((_shared_manager or _storage_manager).clear_all)


@_docs.extends(
    """
    func : callable
        May also be an async function, which caches its awaited value, as in
        Streamlit. For a resource bound to an event loop, which a script that
        awaits at top level uses, take scope="session": the session's loop
        survives its reruns.
    """
)
class CacheResourceAPI:
    """`st.cache_resource`: caches what a function returns, shared as it is.

    Async functions cache their awaited value, as in Streamlit 1.66.
    """

    @overload
    def __call__(
        self,
        func: Callable[_P, _R],
        *,
        ttl: float | datetime.timedelta | str | None = None,
        max_entries: int | None = None,
        show_spinner: bool | str = True,
        show_time: bool = False,
        validate: Callable[[Any], bool] | None = None,
        hash_funcs: dict[Any, Callable[[Any], Any]] | None = None,
        on_release: Callable[[Any], None] | None = None,
        scope: str = "global",
        refresh_mode: str = "foreground",
    ) -> CachedFunc[_P, _R]: ...
    @overload
    def __call__(
        self,
        func: None = None,
        *,
        ttl: float | datetime.timedelta | str | None = None,
        max_entries: int | None = None,
        show_spinner: bool | str = True,
        show_time: bool = False,
        validate: Callable[[Any], bool] | None = None,
        hash_funcs: dict[Any, Callable[[Any], Any]] | None = None,
        on_release: Callable[[Any], None] | None = None,
        scope: str = "global",
        refresh_mode: str = "foreground",
    ) -> Callable[[Callable[_P, _R]], CachedFunc[_P, _R]]: ...
    # Functions whose types the first cannot tell, such as one of two.
    @overload
    def __call__(
        self,
        func: Callable[..., Any] | None = None,
        *,
        ttl: float | datetime.timedelta | str | None = None,
        max_entries: int | None = None,
        show_spinner: bool | str = True,
        show_time: bool = False,
        validate: Callable[[Any], bool] | None = None,
        hash_funcs: dict[Any, Callable[[Any], Any]] | None = None,
        on_release: Callable[[Any], None] | None = None,
        scope: str = "global",
        refresh_mode: str = "foreground",
    ) -> Any: ...
    def __call__(
        self,
        func: Callable[..., Any] | None = None,
        *,
        ttl: float | datetime.timedelta | str | None = None,
        max_entries: int | None = None,
        show_spinner: bool | str = True,
        show_time: bool = False,
        validate: Callable[[Any], bool] | None = None,
        hash_funcs: dict[Any, Callable[[Any], Any]] | None = None,
        on_release: Callable[[Any], None] | None = None,
        scope: str = "global",
        refresh_mode: str = "foreground",
    ) -> Any:
        _check_scope(scope)
        _check_refresh_mode(
            refresh_mode, time_to_seconds(ttl, coerce_none_to_inf=False)
        )
        _check_lifecycle_callback(validate, "validate")
        _check_lifecycle_callback(on_release, "on_release")
        entries = math.inf if max_entries is None else max_entries
        release = on_release or (lambda _value: None)

        def get_cache(function_key: str, display_name: str = "") -> _Cache:
            ttl_seconds = time_to_seconds(ttl)
            return _resource_caches.get(
                function_key,
                scope,
                lambda cache: (
                    cache.ttl_seconds == ttl_seconds
                    and cache.max_entries == entries
                    and (cache.validate is None) == (validate is None)
                    and cache.refresh_mode == refresh_mode
                ),
                lambda: _ResourceCache(
                    entries, ttl_seconds, validate, release, refresh_mode, display_name
                ),
            )

        def wrap(f: Callable[..., Any]) -> CachedFunc[..., Any]:
            info = _CachedFuncInfo(
                _RESOURCE,
                f,
                hash_funcs,
                show_spinner,
                show_time,
                scope,
                get_cache,
                refresh_mode,
            )
            cached: CachedFunc[..., Any] = CachedFunc(info)
            functools.update_wrapper(cached, f)
            return cached

        return wrap if func is None else wrap(func)

    def clear(self) -> None:
        """Clears every `st.cache_resource` cache."""
        _resource_caches.clear_all()


cache_data = CacheDataAPI()
cache_resource = CacheResourceAPI()
