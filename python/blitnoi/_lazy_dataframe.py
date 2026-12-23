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
# Parts adapted from Streamlit 1.66's `streamlit.dataframe.lazy_df_source`,
# `streamlit.runtime.dataframe_source_manager` and
# `streamlit.dataframe.lazy_df_adapters` for Blitnoï.
"""Lazy dataframes, as Streamlit 1.66 has them: `st.dataframe` sends the
first rows of a large table, and the browser asks for the others as it
scrolls, or sorts, without a rerun.

Sources are registered by session and by the place of their element. A run
drops the references of the elements it redraws (all of them, or those of
the fragments it runs), and the sources that nothing refers to any more go
when it ends; a session's go when it ends.
"""

from __future__ import annotations

import hashlib
import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Protocol, cast, runtime_checkable

from blitnoi import _config, _json
from blitnoi import _dataframe_util as data_util
from blitnoi._state import current, current_fragment_id
from blitnoi.errors import StreamlitAPIException, StreamlitIncompatibleParametersError

if TYPE_CHECKING:
    import pyarrow as pa

    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)

# Tables with more rows load lazily when `lazy` is None.
AUTO_LAZY_ROW_THRESHOLD = 150_000
# Unevaluated sources, such as Polars LazyFrames, with more rows load lazily
# when `lazy` is None; the others show a preview of this many rows.
UNEVALUATED_AUTO_LAZY_ROW_THRESHOLD = data_util._MAX_UNEVALUATED_ROWS
# With `lazy=True`, smaller tables still load at once.
FORCED_LAZY_MIN_ROWS = 1000
DEFAULT_PAGE_SIZE = 1000
# The most rows a request gets.
MAX_CHUNK_ROWS = 10_000
# The most columns a projection names.
MAX_PROJECTED_COLUMNS = 256


@dataclass(frozen=True)
class SortSpec:
    column: str
    descending: bool = False


@dataclass(frozen=True)
class EagerDataframeFallback:
    """Data that `lazy=True` converted, but that is small enough to send at once."""

    data: Any


class AccessMode(Enum):
    RANDOM_ACCESS = "random_access"
    SEQUENTIAL = "sequential"


@runtime_checkable
class DataframeSource(Protocol):
    """Rows the browser can ask for."""

    @property
    def row_count(self) -> int | None: ...

    @property
    def schema(self) -> pa.Schema: ...

    @property
    def sortable(self) -> bool: ...

    @property
    def access_mode(self) -> AccessMode: ...

    def load_rows(
        self, offset: int, limit: int, *, sort: SortSpec | None = None
    ) -> pa.Table: ...


def _materialize_arrow_table_index(table: pa.Table) -> pa.Table:
    """An Arrow table whose pandas range index becomes a column, which
    slices keep; its name stays the index's."""
    metadata = table.schema.pandas_metadata
    if metadata is None or not any(
        isinstance(index, dict) and index.get("kind") == "range"
        for index in metadata.get("index_columns", [])
    ):
        return table
    import pyarrow as pa  # noqa: PLC0415

    # A single range index needs no conversion of the data columns. Let
    # Arrow reconstruct just the index, including its fallback for stale
    # range metadata after a table was sliced. Unusual multi-index metadata
    # keeps the general pandas conversion below.
    only_range = len(metadata.get("index_columns", [])) == 1
    dataframe = table.select([]).to_pandas() if only_range else table.to_pandas()
    logical_index_name = dataframe.index.name
    physical_index_name = "__streamlit_lazy_index__"
    while (
        physical_index_name in table.column_names
        or physical_index_name in dataframe.columns
    ):
        physical_index_name = f"_{physical_index_name}"
    dataframe.index.name = physical_index_name
    materialized = pa.Table.from_pandas(dataframe, preserve_index=True)
    schema_metadata = dict(materialized.schema.metadata or {})
    pandas_metadata = _json.loads(schema_metadata[b"pandas"])
    for column in pandas_metadata.get("columns", []):
        if column.get("field_name") == physical_index_name:
            column["name"] = logical_index_name
            break
    if only_range:
        # Retain the original schema, column buffers and custom metadata.
        # The newly materialized table contains only the index column.
        index_metadata = pandas_metadata["columns"]
        metadata["index_columns"] = pandas_metadata["index_columns"]
        metadata["columns"] = metadata.get("columns", []) + index_metadata
        schema_metadata = dict(table.schema.metadata or {})
        pandas_metadata = metadata
        materialized = table.append_column(
            materialized.schema.field(0), materialized.column(0)
        )
    schema_metadata[b"pandas"] = json.dumps(pandas_metadata).encode()
    return materialized.replace_schema_metadata(schema_metadata)


class InMemoryDataframeSource:
    """An Arrow table in memory, sorted on request."""

    def __init__(self, table: pa.Table, *, sortable: bool = True) -> None:
        self._table = table
        self._sortable = sortable
        self._lock = threading.Lock()
        # The last sort, which the next requests likely reuse. Pages are slices
        # of the sorted table, as in Streamlit: Arrow's IPC writer pads a
        # slice's string data with the bytes that follow it, so gathering only
        # a page's rows would send other bytes.
        self._sorted_cache: tuple[bytes, SortSpec, pa.Table] | None = None
        # Session HTTP chunks are compacted before serialization. Retain only
        # the row permutation and gather the requested page, so wide tables
        # need eight bytes per row instead of a second copy of every column.
        self._sorted_indices_cache: tuple[bytes, SortSpec, pa.Array] | None = None

    @property
    def row_count(self) -> int:
        return int(self._table.num_rows)

    @property
    def schema(self) -> pa.Schema:
        return self._table.schema

    @property
    def sortable(self) -> bool:
        return self._sortable

    @property
    def access_mode(self) -> AccessMode:
        return AccessMode.RANDOM_ACCESS

    def load_rows(
        self, offset: int, limit: int, *, sort: SortSpec | None = None
    ) -> pa.Table:
        table = self._resolve_sorted_table(sort)
        return table.slice(max(0, offset), max(0, limit))

    def load_rows_at(
        self,
        revision: bytes,
        offset: int,
        limit: int,
        sort: SortSpec | None,
        *,
        columns: list[str] | None = None,
    ) -> pa.Table:
        """`load_rows` for a caller that has just verified `revision`: the
        sort cache is checked against it instead of scanning the table again."""
        # Sort the source, including keys outside the requested columns, but
        # gather only the columns that will be sent to the browser.
        table = self._table if columns is None else self._table.select(columns)
        if (
            sort is None
            or not self._sortable
            or sort.column not in self._table.schema.names
        ):
            return table.slice(max(0, offset), max(0, limit))
        with self._lock:
            self._sorted_cache = None
            cached = self._sorted_indices_cache
            if cached is not None and cached[:2] == (revision, sort):
                indices = cached[2]
            else:
                self._sorted_indices_cache = None
                import pyarrow.compute as pc  # noqa: PLC0415

                order = "descending" if sort.descending else "ascending"
                indices = pc.sort_indices(self._table, sort_keys=[(sort.column, order)])
                if self.revision() != revision:
                    raise DataframeSourceError("dataframe_revision_changed")
                self._sorted_indices_cache = (revision, sort, indices)
            return table.take(indices.slice(max(0, offset), max(0, limit)))

    def _resolve_sorted_table(
        self, sort: SortSpec | None, verified: bytes | None = None
    ) -> pa.Table:
        if sort is None or not self._sortable:
            return self._table
        if sort.column not in self._table.schema.names:
            return self._table
        with self._lock:
            self._sorted_indices_cache = None
            revision = verified if verified is not None else self.revision()
            if (
                revision is not None
                and self._sorted_cache is not None
                and self._sorted_cache[:2] == (revision, sort)
            ):
                return self._sorted_cache[2]
            # A borrowed buffer may have changed since the previous sort.
            self._sorted_cache = None
            import pyarrow.compute as pc  # noqa: PLC0415

            order = "descending" if sort.descending else "ascending"
            indices = pc.sort_indices(self._table, sort_keys=[(sort.column, order)])
            sorted_table = self._table.take(indices)
            if revision is not None:
                if self.revision() != revision:
                    raise DataframeSourceError("dataframe_revision_changed")
                self._sorted_cache = (revision, sort, sorted_table)
            return sorted_table

    def revision(self) -> bytes | None:
        """Content revision, including buffers borrowed from mutable NumPy data.

        Never use object identity: even an Arrow array can borrow a buffer the
        caller changes in place. Nested children (including their dictionaries)
        participate separately; unsupported extension types stay conservative.
        """
        import pyarrow as pa

        digest = hashlib.sha256(self._table.schema.serialize())
        digest.update(bytes([self._sortable]))
        digest.update(self.row_count.to_bytes(8, "little"))

        def array(value: Any) -> bool:
            kind = value.type
            if isinstance(kind, pa.BaseExtensionType):
                return False
            children = []
            if pa.types.is_dictionary(kind):
                children = [value.dictionary]
            elif pa.types.is_struct(kind) or pa.types.is_union(kind):
                children = [value.field(i) for i in range(kind.num_fields)]
            elif (
                pa.types.is_list(kind)
                or pa.types.is_large_list(kind)
                or pa.types.is_fixed_size_list(kind)
            ):
                children = [value.values]
            elif pa.types.is_map(kind):
                children = [value.keys, value.items]
            elif pa.types.is_nested(kind):
                return False
            digest.update(len(value).to_bytes(8, "little"))
            digest.update(value.offset.to_bytes(8, "little"))
            # buffers() also flattens nested child buffers. Hash only this
            # array's buffers here, then visit children so dictionary values
            # are included without hashing every nested buffer twice.
            buffers = value.buffers()
            if children:
                buffers = buffers[: kind.num_buffers]
            digest.update(len(buffers).to_bytes(8, "little"))
            for buffer in buffers:
                digest.update(
                    (0 if buffer is None else buffer.size + 1).to_bytes(8, "little")
                )
                if buffer is not None:
                    digest.update(buffer)
            digest.update(len(children).to_bytes(8, "little"))
            return all(array(child) for child in children)

        for column in self._table.columns:
            digest.update(column.num_chunks.to_bytes(8, "little"))
            if not all(array(chunk) for chunk in column.chunks):
                return None
        return digest.digest()


def _align_to_schema(table: pa.Table, schema: pa.Schema) -> pa.Table:
    """A chunk with the columns and types of the first one, when it can."""
    if table.schema.equals(schema, check_metadata=False):
        return table
    try:
        if set(table.column_names) == set(schema.names):
            table = table.select(schema.names)
        return table.cast(schema)
    except Exception as ex:
        _LOGGER.warning(
            "Could not align lazy dataframe chunk to the canonical schema; "
            "serving the chunk as-is.",
            exc_info=ex,
        )
        return table


class PolarsLazyFrameSource:
    """A Polars LazyFrame, of which only the rows asked for are computed."""

    _ROW_INDEX_COLUMN = "__streamlit_lazy_row_index__"

    def __init__(self, lazy_frame: Any, *, revision: bytes | str | None = None) -> None:
        self._lf = lazy_frame
        self._row_count: int | None = None
        self._schema: pa.Schema | None = None
        self._lock = threading.Lock()
        self._revision = _revision_bytes(revision)

    def revision(self) -> bytes | None:
        """The revision its author declared, if any: a query plan alone cannot
        prove that the data it reads has not changed."""
        return self._revision

    @property
    def row_count(self) -> int:
        if self._row_count is None:
            import polars as pl  # noqa: PLC0415

            with self._lock:
                if self._row_count is None:
                    self._row_count = int(self._lf.select(pl.len()).collect().item())
        return self._row_count

    @property
    def schema(self) -> pa.Schema:
        if self._schema is None:
            with self._lock:
                if self._schema is None:
                    self._schema = self._lf.head(0).collect().to_arrow().schema
        return self._schema

    @property
    def sortable(self) -> bool:
        return True

    @property
    def access_mode(self) -> AccessMode:
        return AccessMode.RANDOM_ACCESS

    def load_rows(
        self, offset: int, limit: int, *, sort: SortSpec | None = None
    ) -> pa.Table:
        frame = self._lf
        if sort is not None and sort.column in self.schema.names:
            # Sorted stably: rows with equal values keep their order.
            row_index_column = self._ROW_INDEX_COLUMN
            while row_index_column in self.schema.names:
                row_index_column = f"_{row_index_column}"
            with_row_index = getattr(frame, "with_row_index", None)
            if with_row_index is not None:
                frame = with_row_index(row_index_column)
            else:
                frame = frame.with_row_count(row_index_column)
            frame = frame.sort(
                [sort.column, row_index_column], descending=[sort.descending, False]
            ).drop(row_index_column)
        chunk = frame.slice(max(0, offset), max(0, limit)).collect()
        return _align_to_schema(chunk.to_arrow(), self.schema)


def _revision_bytes(revision: bytes | str | None) -> bytes | None:
    if revision is None:
        return None
    if isinstance(revision, str):
        revision = revision.encode()
    if not isinstance(revision, (bytes, bytearray, memoryview)):
        raise StreamlitAPIException(
            "A dataframe source revision must be bytes or a string.",
            error_id="lazy-revision-type",
        )
    revision = bytes(revision)
    if not revision or len(revision) > 1024:
        raise StreamlitAPIException(
            "A dataframe source revision must be 1 to 1024 bytes long.",
            error_id="lazy-revision-length",
        )
    return revision


def source_revision(source: DataframeSource) -> bytes | None:
    """The content revision a source promises; None for a mutable query handle.

    `InMemoryDataframeSource` computes one from its buffers. Another source is
    versioned only when it defines a `revision()` method of its own: a subclass
    that inherits the in-memory computation may read its rows from elsewhere,
    so the inherited method does not count. Explicit revisions are the author's
    promise that the rows at that revision never change (docs/specs/
    session_protocol.md, S-30); the server verifies the promise before and
    after every HTTP chunk, but cannot verify the data behind it.
    """
    method = getattr(type(source), "revision", None)
    if method is None or not callable(method):
        return None
    if (
        type(source) is not InMemoryDataframeSource
        and method is InMemoryDataframeSource.revision
    ):
        return None
    # The protocol leaves `revision` out: the checks above found it.
    return _revision_bytes(cast(Any, source).revision())


def revision_source_id(
    session_id: str, coordinates: str, revision: bytes, page_size: int
) -> str:
    """A source id that names a registered content revision at a place of a
    session's page, so that the same content at the same place gets the same
    id in every run, including the rerun that rebuilds a restored runtime."""
    digest = hashlib.blake2b(digest_size=16, person=b"blitnoi-lazy-id1")
    for part in (session_id.encode(), coordinates.encode(), revision):
        digest.update(len(part).to_bytes(8, "little"))
        digest.update(part)
    digest.update(page_size.to_bytes(8, "little"))
    return digest.hexdigest()


class ExplicitRevisionSource:
    """A `DataframeSource` whose author vouches that `revision` names
    immutable rows, which lets the browser read them over HTTP."""

    def __init__(self, source: DataframeSource, revision: bytes | str) -> None:
        if not isinstance(source, DataframeSource):
            raise StreamlitAPIException(
                "A lazy source needs `row_count`, `schema`, `sortable`, "
                "`access_mode` and `load_rows`.",
                error_id="lazy-source-protocol",
            )
        self._source = source
        revision_bytes = _revision_bytes(revision)
        if revision_bytes is None:
            raise StreamlitAPIException(
                "A lazy source needs a revision.", error_id="lazy-revision-missing"
            )
        self._revision = revision_bytes

    @property
    def source(self) -> DataframeSource:
        return self._source

    @property
    def row_count(self) -> int | None:
        return self._source.row_count

    @property
    def schema(self) -> pa.Schema:
        return self._source.schema

    @property
    def sortable(self) -> bool:
        return self._source.sortable

    @property
    def access_mode(self) -> AccessMode:
        return self._source.access_mode

    def load_rows(
        self, offset: int, limit: int, *, sort: SortSpec | None = None
    ) -> pa.Table:
        return self._source.load_rows(offset, limit, sort=sort)

    def revision(self) -> bytes:
        return self._revision


def lazy_source(data: Any, *, revision: bytes | str) -> DataframeSource:
    """A lazy source of `data` at an explicit, immutable `revision`.

    `data` is a Polars LazyFrame, or an object with the `DataframeSource`
    attributes (`row_count`, `schema`, `sortable`, `access_mode`,
    `load_rows`). Pass the result to `st.dataframe(..., lazy=True)`. In-memory
    data needs no revision: its content revision is computed and verified.
    """
    if _is_type(data, data_util._POLARS_LAZYFRAME):
        return PolarsLazyFrameSource(data, revision=revision)
    if isinstance(data, (PolarsLazyFrameSource, ExplicitRevisionSource)):
        inner = data.source if isinstance(data, ExplicitRevisionSource) else data
        return ExplicitRevisionSource(inner, revision)
    if isinstance(data, DataframeSource):
        return ExplicitRevisionSource(data, revision)
    raise StreamlitAPIException(
        "`lazy_source` takes a Polars LazyFrame or a dataframe source; pass "
        "in-memory data to `st.dataframe` directly, its revision is computed.",
        error_id="lazy-source-data",
    )


def materialize(source: DataframeSource) -> pa.Table:
    """Every row of a source, for the places that cannot load them lazily."""
    row_count = source.row_count
    if row_count is None:
        raise StreamlitAPIException(
            "This lazy source has no known row count, so its rows cannot be "
            "sent at once; show it inside a script run with `lazy=True`.",
            error_id="lazy-requires-known-row-count",
        )
    return source.load_rows(0, int(row_count))


def indexless(source: DataframeSource) -> bool:
    """Whether a source's rows carry no pandas index to show."""
    metadata = source.schema.pandas_metadata
    return metadata is None or not metadata.get("index_columns")


def is_source(data: object) -> bool:
    """Whether `data` is a lazy source object rather than a dataframe."""
    return isinstance(
        data, (InMemoryDataframeSource, PolarsLazyFrameSource, ExplicitRevisionSource)
    ) or (
        isinstance(data, DataframeSource)
        and not data_util.is_dataframe_like(data)
        and not data_util.is_unevaluated(data)
    )


def _is_type(data: object, name: str) -> bool:
    return data_util._qualified_name(type(data)) == name


def _in_memory_source_from_pandas(df: Any) -> InMemoryDataframeSource:
    return InMemoryDataframeSource(
        data_util.pandas_to_arrow_table(df, preserve_index=True)
    )


def _should_lazy_load_in_memory(lazy: bool | None, num_rows: int) -> bool:
    if lazy is True:
        return num_rows > FORCED_LAZY_MIN_ROWS
    if lazy is None:
        return num_rows > AUTO_LAZY_ROW_THRESHOLD
    return False


def _has_multi_level_columns(data: object) -> bool:
    import pandas as pd  # noqa: PLC0415

    if isinstance(data, pd.DataFrame):
        return isinstance(data.columns, pd.MultiIndex)
    import pyarrow as pa  # noqa: PLC0415

    if isinstance(data, pa.Table):
        metadata = data.schema.pandas_metadata
        if metadata is not None:
            return len(metadata.get("column_indexes", [])) > 1
    return False


def _validate_lazy_columns(data: object) -> None:
    if _has_multi_level_columns(data):
        raise StreamlitAPIException(
            "`lazy=True` is not supported for dataframes with multi-level "
            "(`MultiIndex`) column headers. Flatten the column headers or set "
            "`lazy=False`.",
            error_id="lazy-multiindex-columns",
        )


def _get_native_row_count(source: DataframeSource, lazy: bool | None) -> int | None:
    try:
        row_count = source.row_count
    except Exception as ex:
        if lazy is True:
            raise StreamlitAPIException(
                "`lazy=True` is not supported for this object because Streamlit "
                "could not determine its row count for lazy loading.",
                error_id="lazy-could-not-determine-row-count",
            ) from ex
        _LOGGER.info(
            "Could not determine row count for native lazy dataframe source; "
            "falling back to the regular preview path.",
            exc_info=ex,
        )
        return None
    if row_count is None and lazy is True:
        raise StreamlitAPIException(
            "`lazy=True` is not supported for this object because the first lazy "
            "dataframe version requires a known row count.",
            error_id="lazy-requires-known-row-count",
        )
    return row_count


def resolve_lazy_source(
    data: Any, lazy: bool | None, *, is_selection_activated: bool
) -> DataframeSource | EagerDataframeFallback | None:
    """The source to load `data` from lazily; None to send it at once, or
    converted data to send at once."""
    if data is None:
        return None
    if is_source(data):
        # A source object: lazily inside a run, else all its rows at once.
        if lazy is True and is_selection_activated:
            raise StreamlitIncompatibleParametersError(
                "lazy=True",
                "on_select",
                explanation="Lazy dataframes cannot use position-based selection in "
                'this version. Set `on_select="ignore"` or remove `lazy=True`.',
            )
        if (
            lazy is False
            or is_selection_activated
            or _config.get_option("global.appTest")
        ):
            return EagerDataframeFallback(materialize(data))
        return cast("DataframeSource | EagerDataframeFallback | None", data)
    if lazy is False:
        return None
    if data_util.is_styler(data):
        if lazy is True:
            raise StreamlitAPIException(
                "`lazy=True` is not supported for `pandas.Styler` objects. Styler "
                "output is tied to the fully materialized table. Remove `lazy=True` "
                "or pass the underlying dataframe instead.",
                error_id="lazy-styler-not-supported",
            )
        return None
    if is_selection_activated:
        if lazy is True:
            raise StreamlitIncompatibleParametersError(
                "lazy=True",
                "on_select",
                explanation="Lazy dataframes cannot use position-based selection in "
                'this version. Set `on_select="ignore"` or remove `lazy=True`.',
            )
        return None
    if lazy is True:
        _validate_lazy_columns(data)
    if _config.get_option("global.appTest"):
        return None
    if _is_type(data, data_util._POLARS_LAZYFRAME):
        native = PolarsLazyFrameSource(data)
        native_row_count = _get_native_row_count(native, lazy)
        if native_row_count is None:
            return None
        if lazy is True:
            return native if native_row_count > FORCED_LAZY_MIN_ROWS else None
        return (
            native if native_row_count > UNEVALUATED_AUTO_LAZY_ROW_THRESHOLD else None
        )
    if _is_type(data, data_util._POLARS_DATAFRAME):
        if _should_lazy_load_in_memory(lazy, int(data.height)):
            return InMemoryDataframeSource(data.to_arrow())
        return None
    import pandas as pd  # noqa: PLC0415

    if isinstance(data, pd.DataFrame):
        if _has_multi_level_columns(data):
            return None
        if _should_lazy_load_in_memory(lazy, len(data)):
            return _in_memory_source_from_pandas(data)
        return None
    import pyarrow as pa  # noqa: PLC0415

    if isinstance(data, pa.Table):
        if _has_multi_level_columns(data):
            return None
        if _should_lazy_load_in_memory(lazy, data.num_rows):
            return InMemoryDataframeSource(_materialize_arrow_table_index(data))
        return None
    if data_util.is_unevaluated(data):
        if lazy is True:
            raise StreamlitAPIException(
                "`lazy=True` is not supported for this object because no lazy "
                "adapter is available for it yet. Remove `lazy=True` to use the "
                "default preview behavior, or convert it to a pandas/Polars "
                "dataframe first.",
                error_id="lazy-no-adapter-available",
            )
        return None
    if lazy is True:
        df = data_util.to_pandas(data, ensure_copy=True)
        _validate_lazy_columns(df)
        if len(df) <= FORCED_LAZY_MIN_ROWS:
            return EagerDataframeFallback(df)
        return _in_memory_source_from_pandas(df)
    return None


def lazy_fields(source: DataframeSource, dg: DeltaGenerator) -> dict[str, Any] | None:
    """Registers `source` for the element `dg` places next; returns the
    element's lazy fields, or None outside a run, which sends all the rows."""
    context = current()
    if context is None:
        return None
    # Reuse the first page only for a verified content revision. Otherwise
    # load it before registering, so a source that fails is not kept.
    page_size = DEFAULT_PAGE_SIZE
    row_count = source.row_count
    sortable = source.sortable
    source_id = source_manager.register_source(
        source,
        context.session_id or "dontcare",
        dg._get_delta_path_str(),
        page_size=page_size,
        initial_chunk_factory=lambda: data_util.arrow_table_bytes(
            source.load_rows(0, page_size)
        ),
    )
    entry = source_manager._entry(source_id)
    assert entry is not None  # noqa: S101 (just registered by this run)
    initial_chunk = entry.initial_chunk
    return {
        "lazy_source_id": source_id,
        "lazy_row_count": row_count,
        "lazy_page_size": page_size,
        "lazy_sortable": sortable,
        "lazy_initial_chunk": initial_chunk,
    }


class DataframeSourceError(Exception):
    """A request for rows the browser may not have: the message says why."""


@dataclass(frozen=True)
class _RegisteredSource:
    source: DataframeSource
    session_id: str
    fragment_id: str | None
    revision: bytes | None = None
    initial_chunk: bytes | None = None
    page_size: int = DEFAULT_PAGE_SIZE


class _SessionSources:
    """One session's lazy sources: what it registered, by id, and where its
    elements refer to them, by place. Each session's are guarded by a lock
    of its own."""

    __slots__ = ("by_coord", "by_id", "lock", "previous")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.by_id: dict[str, _RegisteredSource] = {}
        self.by_coord: dict[str, str] = {}
        self.previous: dict[str, str] = {}


class DataframeSourceManager:
    """The lazy sources of all sessions, each session's kept apart.

    No lock covers them all. A session's sources are guarded by that
    session's own lock, and the manager's lock covers only the map from a
    session to its sources and the session each source belongs to — never
    any work, and never anything a script does. So a session's teardown
    waits for that session alone, and cannot be held up by another session's
    run (docs/specs/blocking_finalizers.md, §7).
    """

    def __init__(self) -> None:
        self._sessions: dict[str, _SessionSources] = {}
        # Which session a source belongs to, so that a source can be found
        # by its id alone, and an id of another session told apart from one
        # that has expired.
        self._session_of: dict[str, str] = {}
        self._map_lock = threading.Lock()

    def _sources_of(
        self, session_id: str, *, make: bool = False
    ) -> _SessionSources | None:
        with self._map_lock:
            sources = self._sessions.get(session_id)
            if sources is None and make:
                sources = self._sessions[session_id] = _SessionSources()
            return sources

    def _entry(self, source_id: str) -> _RegisteredSource | None:
        with self._map_lock:
            session_id = self._session_of.get(source_id)
            sources = None if session_id is None else self._sessions.get(session_id)
        if sources is None:
            return None
        with sources.lock:
            return sources.by_id.get(source_id)

    def register_source(
        self,
        source: DataframeSource,
        session_id: str,
        coordinates: str,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
        initial_chunk_factory: Callable[[], bytes] | None = None,
    ) -> str:
        sources = self._sources_of(session_id, make=True)
        assert sources is not None  # noqa: S101 (make=True builds it)
        revision = source_revision(source)
        with sources.lock:
            previous_id = sources.by_coord.get(coordinates) or sources.previous.get(
                coordinates
            )
            previous = (
                sources.by_id.get(previous_id) if previous_id is not None else None
            )
        reusable = (
            revision is not None
            and previous is not None
            and revision == previous.revision
            and page_size == previous.page_size
        )
        if reusable:
            assert previous_id is not None  # noqa: S101
            assert previous is not None  # noqa: S101
            source_id, initial_chunk = previous_id, previous.initial_chunk
        elif revision is not None:
            # The id names the content: a rebuilt runtime registering the same
            # rows at the same place lets the browser's selections resolve.
            source_id, initial_chunk = (
                revision_source_id(session_id, coordinates, revision, page_size),
                None,
            )
        else:
            source_id, initial_chunk = uuid.uuid4().hex, None
        captured = initial_chunk is None and initial_chunk_factory is not None
        if captured:
            assert initial_chunk_factory is not None  # noqa: S101
            # A failed load must not register a broken source or run user code
            # under the session lock.
            initial_chunk = initial_chunk_factory()
        # Only a page captured just now can be of another content than the
        # revision read before it: a source registered again as it was reads
        # nothing here, and scanning it a second time, megabytes at each
        # rerun, would compare the revision with itself.
        if captured and revision is not None and source_revision(source) != revision:
            # Do not publish a source id whose initial page and revision were
            # captured from different contents. Leave the previous entry intact.
            raise DataframeSourceError("dataframe_revision_changed")
        entry = _RegisteredSource(
            source,
            session_id,
            current_fragment_id() or None,
            revision,
            initial_chunk,
            page_size,
        )
        with sources.lock:
            retired = sources.by_id.get(source_id)
            sources.by_id[source_id] = entry
            sources.by_coord[coordinates] = source_id
            sources.previous.pop(coordinates, None)
        with self._map_lock:
            self._session_of[source_id] = session_id
        del retired
        return source_id

    def source(self, source_id: str) -> DataframeSource | None:
        """The source of that id, if it is still kept."""
        entry = self._entry(source_id)
        return None if entry is None else entry.source

    def load_chunk(
        self,
        session_id: str,
        source_id: str,
        offset: int,
        limit: int,
        sort: SortSpec | None,
    ) -> tuple[bytes, int]:
        entry = self._entry(source_id)
        if entry is None:
            raise DataframeSourceError("Dataframe source not found or expired.")
        if entry.session_id != session_id:
            raise DataframeSourceError("Dataframe source does not belong to session.")
        if offset < 0:
            raise DataframeSourceError("Chunk offset must be non-negative.")
        capped_limit = min(max(limit, 0), MAX_CHUNK_ROWS)
        row_count = entry.source.row_count
        if row_count is not None and offset >= row_count:
            empty_table = entry.source.schema.empty_table()
            return data_util.arrow_table_bytes(empty_table), offset
        table = entry.source.load_rows(offset, capped_limit, sort=sort)
        return data_util.arrow_table_bytes(table), offset

    def clear_session_refs(
        self, session_id: str, *, fragment_ids: list[str] | None = None
    ) -> None:
        """Forgets which sources a session's elements show: all of them, or
        those of `fragment_ids`, which a fragment run redraws."""
        sources = self._sources_of(session_id)
        if sources is None:
            return
        with sources.lock:
            if fragment_ids is None:
                sources.previous.update(sources.by_coord)
                sources.by_coord.clear()
                return
            fragment_id_set = set(fragment_ids)
            if not fragment_id_set:
                return
            for coordinates, source_id in list(sources.by_coord.items()):
                entry = sources.by_id.get(source_id)
                if entry is not None and entry.fragment_id in fragment_id_set:
                    sources.previous[coordinates] = source_id
                    del sources.by_coord[coordinates]

    def remove_orphaned_sources(self, session_id: str | None = None) -> None:
        """Forgets the sources no element shows any more, one session at a
        time: a source belongs to the session that registered it, so nothing
        here needs a view over all the sessions at once."""
        with self._map_lock:
            sessions = (
                list(self._sessions.values())
                if session_id is None
                else [self._sessions[session_id]]
                if session_id in self._sessions
                else []
            )
        forgotten: list[str] = []
        retired = []
        for sources in sessions:
            with sources.lock:
                sources.previous.clear()
                referenced = set(sources.by_coord.values())
                for source_id in [
                    source_id
                    for source_id in sources.by_id
                    if source_id not in referenced
                ]:
                    retired.append(sources.by_id.pop(source_id))
                    forgotten.append(source_id)
        self._forget(forgotten)
        # Sources may own user finalizers. Never run them under a session lock.
        del retired

    def clear_all_for_session(self, session_id: str) -> None:
        """Forgets a session's sources, at its teardown. It touches nothing
        of another session's."""
        with self._map_lock:
            sources = self._sessions.pop(session_id, None)
        if sources is None:
            return
        with sources.lock:
            forgotten = list(sources.by_id)
            sources.by_id.clear()
            sources.by_coord.clear()
        self._forget(forgotten)

    def _forget(self, source_ids: list[str]) -> None:
        if not source_ids:
            return
        with self._map_lock:
            for source_id in source_ids:
                self._session_of.pop(source_id, None)

    def get_source_count(self) -> int:
        with self._map_lock:
            sessions = list(self._sessions.values())
        return sum(len(sources.by_id) for sources in sessions)


source_manager = DataframeSourceManager()


def load_revision_chunk(
    session_id: str,
    source_id: str,
    offset: int,
    limit: int,
    sort: tuple[str, bool] | None,
    columns: list[str] | None = None,
) -> tuple[bytes, int]:
    """HTTP chunks cannot silently read a changed or unversioned dataset.

    Source ids name registered content revisions, not mutable query handles.
    Verify before and after materialization, including buffers borrowed from
    NumPy. Sources without a content revision explicitly report unavailable.
    `columns` projects the chunk onto those columns, in that order; a filter
    is part of a source's identity (its revision), not of a selection.
    """
    entry = source_manager._entry(source_id)
    if entry is None or entry.session_id != session_id:
        raise DataframeSourceError("dataframe_source_unavailable")
    source = entry.source
    if entry.revision is None:
        raise DataframeSourceError("dataframe_revision_unavailable")
    if _current_revision(source) != entry.revision:
        raise DataframeSourceError("dataframe_revision_changed")
    if offset < 0 or not 0 < limit <= MAX_CHUNK_ROWS:
        raise DataframeSourceError("invalid_selection")
    names = source.schema.names
    if sort is not None and (not source.sortable or sort[0] not in names):
        raise DataframeSourceError("invalid_selection")
    if columns is not None and (
        not columns
        or len(columns) > MAX_PROJECTED_COLUMNS
        or len(set(columns)) != len(columns)
        or any(not isinstance(c, str) or c not in names for c in columns)
    ):
        raise DataframeSourceError("invalid_selection")
    sort_spec = None if sort is None else SortSpec(*sort)
    try:
        if type(source) is InMemoryDataframeSource:
            table = source.load_rows_at(
                entry.revision, offset, limit, sort_spec, columns=columns
            )
        else:
            table = source.load_rows(offset, limit, sort=sort_spec)
    except DataframeSourceError:
        raise
    except Exception:
        _LOGGER.exception(
            "Error loading dataframe chunk for source %s (offset=%s, limit=%s)",
            source_id,
            offset,
            limit,
        )
        raise DataframeSourceError("dataframe_source_unavailable") from None
    if columns is not None and type(source) is not InMemoryDataframeSource:
        table = table.select(columns)
    maximum = 8 * 1024 * 1024
    if table.nbytes > maximum:
        raise DataframeSourceError("resource_exhausted")
    # Compact a slice before IPC encoding so buffers outside the requested
    # range cannot pad the wire body with the rest of a string column.
    import numpy as np

    data = data_util.arrow_table_bytes(
        table.take(np.arange(table.num_rows, dtype=np.int64))
    )
    if len(data) > maximum:
        raise DataframeSourceError("resource_exhausted")
    if _current_revision(source) != entry.revision:
        raise DataframeSourceError("dataframe_revision_changed")
    return data, offset


def _current_revision(source: DataframeSource) -> bytes | None:
    try:
        return source_revision(source)
    except Exception:
        _LOGGER.exception("Error computing the revision of a dataframe source")
        return None


def load_chunk(
    session_id: str,
    source_id: str,
    offset: int,
    limit: int,
    sort: tuple[str, bool] | None,
) -> tuple[bytes, int]:
    """Rows the browser asked for, as an Arrow IPC stream, with the offset of
    the first. Called by the server, outside script runs; raises
    DataframeSourceError with the message for the browser."""
    sort_spec = None if sort is None else SortSpec(sort[0], sort[1])
    limit = min(max(limit, 0), MAX_CHUNK_ROWS)
    try:
        arrow_bytes, offset = source_manager.load_chunk(
            session_id, source_id, offset, limit, sort_spec
        )
    except DataframeSourceError:
        raise
    except Exception:
        _LOGGER.exception(
            "Error loading dataframe chunk for source %s (offset=%s, limit=%s)",
            source_id,
            offset,
            limit,
        )
        raise DataframeSourceError("Failed to load dataframe chunk.") from None
    max_message_size = _config.get_option("server.maxMessageSize") * int(1e6)
    if len(arrow_bytes) > max_message_size:
        _LOGGER.warning(
            "Dataframe chunk for source %s (offset=%s, limit=%s) is %.1f MB, "
            "exceeding the message size limit of %.1f MB.",
            source_id,
            offset,
            limit,
            len(arrow_bytes) / 1e6,
            max_message_size / 1e6,
        )
        raise DataframeSourceError(
            f"Dataframe chunk of size {len(arrow_bytes) / 1e6:.1f} MB exceeds the "
            f"message size limit of {max_message_size / 1e6:.1f} MB. Reduce the "
            "page size or increase the `server.maxMessageSize` config option."
        )
    return arrow_bytes, offset
