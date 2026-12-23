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
# `lib/tests/streamlit/runtime/agent/usage_counts.py` for Blitnoï.
"""What the tests of the agent API (Streamlit 1.67) share: patching config
options as Streamlit's `patch_config_options` does, an in-memory media store
for `get_data`, the usage counters, and Streamlit's OpenAPI validation."""

from __future__ import annotations

import contextlib
import functools
import inspect
import itertools
from typing import Any, Final, get_args
from unittest.mock import patch

import pandas as pd
import pyarrow as pa

from blitnoi import _config
from blitnoi._agent import usage
from blitnoi._agent.media import MemoryFile
from blitnoi.proto.PageProfile_pb2 import PageProfile


# pylint: disable-next=invalid-name
class patch_config_options(contextlib.ContextDecorator):  # noqa: N801 (Streamlit's name)
    """Set config options for a block or a test, as Streamlit's helper does."""

    def __init__(self, options: dict[str, Any]) -> None:
        self.options = options
        self.saved: dict[str, tuple[Any, Any]] = {}

    def __enter__(self) -> patch_config_options:  # noqa: PYI034 (a ContextDecorator)
        _config._ensure_loaded()
        for key, value in self.options.items():
            self.saved[key] = (_config._values[key], _config._where.get(key))
            _config._values[key] = value
            _config._where[key] = "test"
        return self

    def __exit__(self, *exc: object) -> None:
        for key, (value, where) in self.saved.items():
            _config._values[key] = value
            if where is None:
                _config._where.pop(key, None)
            else:
                _config._where[key] = where

    def __call__(self, func: Any) -> Any:
        if inspect.isclass(func):
            return super().__call__(func)

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with patch_config_options(self.options):
                return func(*args, **kwargs)

        return wrapper


_EXTENSIONS: Final = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "audio/wav": ".wav",
    "text/plain": ".txt",
    "text/csv": ".csv",
    "application/json": ".json",
    "application/pdf": ".pdf",
    "application/vnd.apache.arrow.stream": "",
}


class MemoryMediaFileStorage:
    """Files by id, as Streamlit's in-memory media storage keeps them."""

    _ids = itertools.count()

    def __init__(self, base: str = "/media") -> None:
        self.files: dict[str, MemoryFile] = {}

    def load_and_get_id(self, content: bytes, mimetype: str, *_: Any) -> str:
        file_id = f"{next(self._ids):032x}"
        self.files[file_id] = MemoryFile(content, mimetype)
        return file_id

    def delete_file(self, file_id: str) -> None:
        self.files.pop(file_id, None)


class MediaFileManager:
    """`get_data`'s reader over a `MemoryMediaFileStorage`, or over a store
    that cannot read its files back."""

    def __init__(self, storage: Any) -> None:
        self.storage = storage
        self.can_read_files = isinstance(storage, MemoryMediaFileStorage)

    def read_file(self, file_id: str) -> MemoryFile | None:
        return self.storage.files.get(file_id)


def get_extension_for_mimetype(mimetype: str) -> str:
    return _EXTENSIONS.get(mimetype, "")


USAGE_STATS_ON: Final[dict[str, Any]] = {"browser.gatherUsageStats": True}
ZERO_COUNTS: Final[dict[str, int]] = dict.fromkeys(get_args(usage.UsageCounter), 0)


@contextlib.contextmanager
def fresh_usage() -> Any:
    """Zero the process's agent API counters, and forget its instance id."""
    with (
        patch.object(usage, "_counts", dict.fromkeys(usage._counts, 0)),
        patch.object(usage, "_instance_id", None),
    ):
        yield


def reported_usage() -> dict[str, int]:
    """The counts a page profile would carry now, or `{}` if none."""
    profile = PageProfile()
    usage.fill_page_profile(profile)
    if not profile.HasField("agent_api_usage"):
        return {}
    return {
        name: getattr(profile.agent_api_usage, name)
        for name in get_args(usage.UsageCounter)
    }


# pylint: disable-next=invalid-name
class dataframe_util:  # noqa: N801 (Streamlit's module, as the tests call it)
    """The Arrow streams Streamlit's serializer writes."""

    @staticmethod
    def convert_arrow_table_to_arrow_bytes(table: pa.Table) -> bytes:
        sink = pa.BufferOutputStream()
        with pa.RecordBatchStreamWriter(sink, table.schema) as writer:
            writer.write_table(table)
        return bytes(sink.getvalue())

    @staticmethod
    def convert_pandas_df_to_arrow_bytes(frame: pd.DataFrame) -> bytes:
        return dataframe_util.convert_arrow_table_to_arrow_bytes(
            pa.Table.from_pandas(frame)
        )
