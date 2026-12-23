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
# Adapted from Streamlit 1.66's `streamlit.testing.v1.util` and
# `streamlit.util` for Blitnoï.
"""Helpers of `blitnoi.testing.v1`, as Streamlit's."""

from __future__ import annotations

import dataclasses
import hashlib
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from blitnoi import _config

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from pandas import DataFrame


@contextmanager
def patch_config_options(
    config_overrides: dict[str, Any],
) -> Generator[None]:
    """A context manager that overrides config options. It can
    also be used as a function decorator.

    Examples
    --------
    >>> with patch_config_options({"server.headless": True}):
    ...     assert config.get_option("server.headless") is True
    ...     # Other test code that relies on these options

    >>> @patch_config_options({"server.headless": True})
    ... def test_my_thing():
    ...     assert config.get_option("server.headless") is True
    """
    from unittest.mock import patch  # noqa: PLC0415

    mock_get_option = build_mock_config_get_option(config_overrides)
    with patch.object(_config, "get_option", new=mock_get_option):
        yield


_app_test_lock = threading.Lock()
_app_test_users = 0
_app_test_patch = None


@contextmanager
def app_test_mode() -> Generator[None]:
    """Share AppTest's process override across overlapping runs.

    Patching get_option independently on each test thread can restore another
    thread's wrapper and leave global.appTest enabled permanently. One patch
    lasts until the last overlapping run exits, including exceptional exits.
    """
    from blitnoi import runtime

    global _app_test_users, _app_test_patch
    with _app_test_lock:
        if _app_test_users == 0:
            _app_test_patch = patch_config_options({"global.appTest": True})
            _app_test_patch.__enter__()
            runtime._set_exists(True)
        _app_test_users += 1
    try:
        yield
    finally:
        with _app_test_lock:
            _app_test_users -= 1
            if _app_test_users == 0:
                # Set by the first user, whom this one follows.
                if _app_test_patch is not None:
                    _app_test_patch.__exit__(None, None, None)
                _app_test_patch = None
                runtime._set_exists(False)


def build_mock_config_get_option(
    overrides_dict: dict[str, Any],
) -> Callable[[str], Any]:
    orig_get_option = _config.get_option

    def mock_config_get_option(name: str) -> Any:
        if name in overrides_dict:
            return overrides_dict[name]
        return orig_get_option(name)

    return mock_config_get_option


def repr_(self: Any) -> str:
    """A clean repr for a class, excluding both values that are likely defaults,
    and those explicitly default for dataclasses.
    """
    classname = self.__class__.__name__
    # Most of the falsey value, but excluding 0 and 0.0, since those often have
    # semantic meaning within streamlit.
    defaults: list[Any] = [None, "", False, [], set(), {}]
    if dataclasses.is_dataclass(self):
        fields_vals = (
            (f.name, getattr(self, f.name))
            for f in dataclasses.fields(self)
            if f.repr
            and getattr(self, f.name) != f.default
            and getattr(self, f.name) not in defaults
        )
    else:
        fields_vals = ((f, v) for (f, v) in self.__dict__.items() if v not in defaults)

    field_reprs = ", ".join(f"{field}={value!r}" for field, value in fields_vals)
    return f"{classname}({field_reprs})"


def calc_hash(s: bytes | str) -> str:
    """Streamlit's fast hash of a string, which names scripts and pages."""
    b = s.encode("utf-8") if isinstance(s, str) else s
    return hashlib.blake2b(b, digest_size=16, usedforsecurity=False).hexdigest()


def convert_arrow_bytes_to_pandas_df(source: bytes) -> DataFrame:
    """A dataframe from Arrow bytes (IPC stream format)."""
    import pyarrow as pa  # noqa: PLC0415

    reader = pa.RecordBatchStreamReader(source)
    return reader.read_pandas()
