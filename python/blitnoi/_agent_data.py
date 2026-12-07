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
# Ported from Streamlit 1.67's `streamlit.elements.lib.agent_data` for Blitnoï.

"""Build the ``data`` a table, chart, or map reports to the agent API.

A data command builds its ``data`` block while recording, when it emits the
element, by passing a function to ``agent_spec.element(data_builder=...)``, such
as ``lambda: agent_data.arrow(...)``. ``agent_spec`` calls it only while
recording, so a browser session never runs it, and reports no ``data`` if it
raises. The snapshot copies the block.

``arrow`` builds the block for an element whose complete data is one Arrow IPC
stream from its payload: the schema, the row count, a preview of the first
``server.agentPreviewRows`` rows, and a ``url`` serving all of it. The stream
is registered in the same media-file storage that backs ``st.image``,
``st.audio``, and eager ``st.download_button``, and served from the same
``/media/...`` endpoint. Registration happens while the script runs, so the
file is attributed to the running session and picked up by the existing
lifecycle: ``clear_session_refs`` at the start of each full run drops the
previous run's references, and ``remove_orphaned_files`` at the end collects
whatever is no longer referenced. Every non-empty stream within
``server.maxMessageSize`` is registered, even when its preview is already
complete: completeness is a question about row count, not bytes.

Apart from the recording gate, serving is not agent-specific, so a frontend
that fetches Arrow over HTTP (https://github.com/streamlit/streamlit/issues/16378)
can reuse it.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Final, Literal, TypeAlias, cast

from blitnoi import _agent_spec as agent_spec
from blitnoi import _config
from blitnoi._agent import json_encoding

if TYPE_CHECKING:
    import pyarrow as pa
    from google.protobuf.message import Message

_LOGGER: Final = logging.getLogger(__name__)

# The registered mime type for the Arrow IPC stream format, which is what
# Streamlit's Arrow serializer produces. Media storage pins it to no
# extension, so its URL is `/media/<id>`.
ARROW_MIMETYPE: Final = "application/vnd.apache.arrow.stream"

# Why an element's `data` is incomplete and has no `url` serving the rest:
# - ``too_large_to_serve``: above `server.maxMessageSize`.
# - ``multiple_datasets``: a chart over several tables.
# - ``external_url``: a Vega-Lite chart whose specification loads data from a
#   URL, which only a browser fetches.
# - ``lazy_loading``: a lazily loaded dataframe, previewed from the chunk its
#   browser received.
# - ``undescribed``: an element replayed from a cache a browser filled, which
#   registered nothing.
UnavailableReason: TypeAlias = Literal[
    "too_large_to_serve",
    "multiple_datasets",
    "external_url",
    "lazy_loading",
    "undescribed",
]


def unavailable(reason: UnavailableReason) -> dict[str, Any]:
    """A ``data`` block with no preview and nothing serving the data.

    Parameters
    ----------
    reason
        Why nothing serves the element's data.

    Returns
    -------
    dict[str, Any]
        ``{"complete": False, "unavailable": reason}``.
    """
    return {"complete": False, "unavailable": reason}


def raw_spec(spec_json: str) -> dict[str, Any] | None:
    """The ``data`` of a chart given a specification, reported as given.

    Its values are inside the specification, so there is no separate table to
    fetch, and it is ``complete``: a client already has everything, so it does
    not go looking for a ``url``.

    Parameters
    ----------
    spec_json
        The specification's JSON text, as the chart's proto carries it.

    Returns
    -------
    dict[str, Any] | None
        ``{"spec": ..., "complete": True}``, or ``None`` for an empty or
        malformed specification.
    """
    spec = parse_spec(spec_json)
    return None if spec is None else {"spec": spec, "complete": True}


def arrow(arrow_bytes: bytes, *, coordinates: str) -> dict[str, Any] | None:
    """The ``data`` of an element whose complete data is one Arrow IPC stream.

    The stream is summarized by ``summarize_arrow`` and registered for HTTP
    fetch. Its ``url`` is reported even when the preview is complete, so every
    table has the same contract, and even when the summary failed, since the
    copy still serves the whole table.

    Parameters
    ----------
    arrow_bytes
        The Arrow IPC stream the element's payload carries, exactly as the
        browser receives it, so ``serve_replayed_arrow`` can read it back from
        a replayed ``st.cache_data`` entry.
    coordinates
        A string identifying this data's position in the app, from
        ``DeltaGenerator._get_write_delta_path_str()``. The media file manager
        keys references by it so data replaced in place does not leak.

    Returns
    -------
    dict[str, Any] | None
        The summary with a ``url``, or with ``unavailable`` when the stream is
        not served and the preview is not all of it. ``None`` for empty
        bytes, and for a stream that can be neither read nor served.
    """
    if not arrow_bytes:
        return None

    data = summarize_arrow(arrow_bytes)
    url = _serve_arrow_over_http(arrow_bytes, coordinates=coordinates)
    if url is not None:
        # A fetch-now handle. The media manager collects the file once the
        # element that produced it stops rendering.
        return {**(data or {"complete": False}), "url": url}
    if data is None:
        return None
    if data["complete"] is False:
        # A recording session always has a runtime, so the copy goes unregistered
        # only above `server.maxMessageSize`. A new early return in
        # `_serve_arrow_over_http` needs its own `unavailable` reason here.
        data.update(unavailable("too_large_to_serve"))
    return data


def summarize_arrow(arrow_bytes: bytes) -> dict[str, Any] | None:
    """Describe an Arrow IPC stream: its schema, its size, and a row preview.

    The preview holds the first ``server.agentPreviewRows`` rows, as values in
    column order, and ``complete`` is whether those rows are the whole table.
    Not gated on recording: the snapshot also summarizes an element replayed
    without a description.

    Parameters
    ----------
    arrow_bytes
        An Arrow IPC stream, such as an element payload's ``arrow_data.data``.

    Returns
    -------
    dict[str, Any] | None
        The element's ``data`` without a ``url``, or ``None`` for empty or
        unreadable bytes.
    """
    if not arrow_bytes:
        return None

    limit = _preview_row_limit()
    try:
        table = read_arrow_stream(arrow_bytes)
        columns = arrow_columns(table)
    except Exception:
        # Any failure, not just a malformed stream: an element without a
        # summary costs far less than a failed snapshot.
        _LOGGER.debug("Could not read an Arrow payload.", exc_info=True)
        return None

    rows: list[list[Any]] | None
    try:
        rows = arrow_rows(table, limit=limit)
    except Exception:
        # A column neither Python nor Arrow's text cast can represent, such as
        # a timestamp in a time zone neither knows. The schema and size still
        # describe the table, and the empty preview is incomplete.
        _LOGGER.debug("Could not preview an Arrow payload.", exc_info=True)
        rows = None

    return {
        "columns": columns,
        "row_count": table.num_rows,
        "column_count": len(columns),
        # `complete` sits at the top of `data` because it is the first question
        # a client asks, and it is the only flag: a second one inside `preview`
        # would only ever be its inverse.
        "complete": rows is not None and table.num_rows <= limit,
        "preview": {
            # Rows are values in `columns` order rather than objects, because
            # repeating the column names on every row is most of a preview's
            # size once it gets long.
            "rows": rows or [],
        },
    }


def parse_spec(value: str) -> Any:
    """Parse a chart or map specification for the response.

    `NaN` and infinities become null, as they do in table previews: the
    specifications are written with Python's lenient encoder, so a missing
    value in a layer's data arrives as `NaN`, which strict JSON cannot carry.

    Parameters
    ----------
    value
        The specification's JSON text, as the element's payload carries it.

    Returns
    -------
    Any
        The parsed specification, or ``None`` for empty or malformed text.
    """
    if not value:
        return None
    try:
        return json.loads(value, parse_constant=lambda _constant: None)
    except json.JSONDecodeError:
        return None


def element_proto(delta: Any) -> Any:
    """The protobuf of the element a native command built, which the data
    builders read as Streamlit's read the proto they fill (Blitnoï: commands
    build their protos natively, so a recording session decodes it once).

    Parameters
    ----------
    delta
        A ``_blitnoi.Delta`` holding an element, before it is enqueued.

    Returns
    -------
    Message
        The element's payload, such as a ``VegaLiteChart`` or an
        ``ArrowNamedDataSet``-carrying table; ``None`` for a block.
    """
    from blitnoi.proto.Delta_pb2 import Delta as DeltaProto  # noqa: PLC0415

    _, (encoded,) = delta.__reduce__()
    parsed = DeltaProto.FromString(encoded)
    if not parsed.HasField("new_element"):
        return None
    field = parsed.new_element.WhichOneof("type")
    return None if field is None else getattr(parsed.new_element, field)


def serve_replayed_arrow(
    message: Message, agent_props: str, *, coordinates: str
) -> None:
    """Register an element's Arrow copy again when it is replayed from a cache.

    A replayed description keeps the ``data.url`` of the run that filled the
    cache, but that run's file is collected once nothing renders it. The
    entry stores no copy of its own: the element's payload already holds the
    bytes, and identical bytes register under the same URL.

    Parameters
    ----------
    message
        The replayed element's proto.
    agent_props
        The replayed element's agent description, which only a recording
        session replays.
    coordinates
        Where this replay writes the element, from
        ``DeltaGenerator._get_write_delta_path_str()``. It may differ from
        where the run that filled the cache wrote it.
    """
    data = agent_spec.decode(agent_props).get("data")
    if isinstance(data, dict) and "url" in data:
        _serve_arrow_over_http(_arrow_in_payload(message), coordinates=coordinates)


def _serve_arrow_over_http(arrow_bytes: bytes, *, coordinates: str) -> str | None:
    """Register Arrow data for HTTP fetch and return its URL.

    Returns ``None`` when there is nothing to serve:

    - this session is not recording
    - ``arrow_bytes`` is empty
    - there is no runtime to serve from
    - the payload is larger than ``server.maxMessageSize``
    """
    if not arrow_bytes or not agent_spec.is_recording():
        return None

    # Capped at `server.maxMessageSize`, the app's WebSocket message limit, so
    # raising one raises the other. The check uses the Arrow bytes alone,
    # because the protobuf framing that limit also covers is not built yet.
    # Above it the element reports no URL and its `data` says so with
    # `unavailable`; a client that needs the data narrows the app's filters
    # instead.
    size = len(arrow_bytes)
    max_size = _max_message_size_bytes()
    if size > max_size:
        # Debug, not warning: this repeats for the element on every run, and
        # the snapshot already tells the client, through `data.unavailable`.
        _LOGGER.debug(
            "Not serving %s bytes of Arrow data over HTTP: above "
            "`server.maxMessageSize` (%s bytes). Clients will only see the "
            "inline preview.",
            size,
            max_size,
        )
        return None

    from blitnoi import _caching, _media  # noqa: PLC0415 (import cycle)

    # Media storage IDs files over 1 MiB by sampling their bytes, so two
    # equal-size tables that differ outside the samples would share an ID, and
    # the second would be served the first one's bytes. Passing the full
    # digest as the file name, which only downloads read, makes the ID cover
    # every byte.
    hasher = _caching._fast_hasher()  # noqa: SLF001
    hasher.update(arrow_bytes)
    url = _media.store_media(
        arrow_bytes, ARROW_MIMETYPE, coordinates, file_name=hasher.hexdigest()
    )
    return url or None


def _max_message_size_bytes() -> int:
    """`server.maxMessageSize`, in bytes, as Streamlit's `runtime_util` reads it."""
    return int(_config.get_option("server.maxMessageSize") * int(1e6))


def _arrow_in_payload(message: Message) -> bytes:
    """The Arrow data an element's payload carries, or empty bytes.

    A table's payload is its Arrow data. A Vega-Lite or ECharts chart returns
    its Arrow buffer only when it has exactly one, because only such a chart
    registers a copy.
    """
    kind = type(message).__name__
    if kind == "EChartsChart":
        datasets = message.datasets  # ty: ignore[missing-attribute]
        return datasets[0].data.data if len(datasets) == 1 else b""
    if kind == "VegaLiteChart":
        buffers = arrow_buffers(message)
        return buffers[0] if len(buffers) == 1 else b""
    arrow_data = getattr(message, "arrow_data", None)
    return arrow_data.data if arrow_data is not None else b""


def _preview_row_limit() -> int:
    """Rows included in a `data.preview`, from `server.agentPreviewRows`.

    The default is large enough that most filtered tables are reported complete
    and need no second request, and small enough that a page of them does not
    dominate the response. A negative setting includes no rows.
    """
    return max(0, int(_config.get_option("server.agentPreviewRows")))


def read_arrow_stream(arrow_bytes: bytes) -> pa.Table:
    """Read an Arrow IPC stream into a table.

    Streamlit's serializer writes an uncompressed stream, so the table's
    buffers point into ``arrow_bytes`` rather than copying it. The whole
    stream is still read, batch by batch; callers convert only the rows they
    need.

    Parameters
    ----------
    arrow_bytes
        An Arrow IPC stream, such as an element payload's ``arrow_data.data``.

    Returns
    -------
    pa.Table
        The stream's table.

    Raises
    ------
    Exception
        Whatever ``pyarrow`` raises for bytes that are not an Arrow stream.
    """
    import pyarrow as pa

    return pa.RecordBatchStreamReader(arrow_bytes).read_all()


def arrow_columns(table: pa.Table) -> list[dict[str, str]]:
    """An Arrow table's columns with their types, by position.

    Every column the bytes behind `data.url` carry, under the same names, so
    the reported schema is the schema of what a client fetches. That includes
    an unnamed, non-range index, which pandas stores as `__index_level_N__` and
    `st.dataframe` displays.

    Parameters
    ----------
    table
        The table to describe.

    Returns
    -------
    list[dict[str, str]]
        One ``{"name", "type"}`` per column.
    """
    return [
        {"name": name, "type": str(dtype)}
        for name, dtype in zip(table.schema.names, table.schema.types, strict=True)
    ]


def arrow_rows(table: pa.Table, *, offset: int = 0, limit: int) -> list[list[Any]]:
    """Return up to ``limit`` rows from ``offset`` on, as lists of cell values
    in column order.

    By position rather than by name, so a table with two columns of the same
    name keeps both.

    Cells are read from Arrow and encoded by ``json_encoding``, the encoding
    widget values and props use, rather than through a pandas DataFrame: pandas
    turns an integer column with nulls into floats, which loses digits past
    2**53, and its JSON writer drops a timestamp's offset and writes out bytes.

    Parameters
    ----------
    table
        The table to read.
    offset
        The first row to read. Past the last row, there are none.
    limit
        The most rows to read.

    Returns
    -------
    list[list[Any]]
        The rows, as JSON-compatible values.
    """
    if table.num_columns == 0:
        # Zipping no columns yields no rows, but the table still has them.
        return [[] for _ in range(max(0, min(table.num_rows - offset, limit)))]
    return [
        [json_encoding.to_json_value(cell) for cell in row]
        for row in zip(
            *(_cell_values(column) for column in table.slice(offset, limit).columns),
            strict=True,
        )
    ]


# pandas extension types whose Arrow storage is not their value: a period is
# stored as an ordinal of a frequency the type name omits, and an interval as
# its bounds without the side that is closed.
_PANDAS_EXTENSIONS_READ_THROUGH_PANDAS: Final = frozenset(
    {"pandas.period", "pandas.interval"}
)


def _cell_values(column: pa.ChunkedArray) -> list[Any]:
    """A column's cells as Python values.

    Periods and intervals are read through pandas, so they encode as the text
    the browser shows, such as ``2024-01`` and ``(0, 1]``. A column whose
    values Python cannot hold reads as Arrow's text for them.
    """
    if (
        getattr(column.type, "extension_name", None)
        in _PANDAS_EXTENSIONS_READ_THROUGH_PANDAS
    ):
        return cast("list[Any]", column.to_pandas().tolist())
    try:
        return cast("list[Any]", column.to_pylist())
    except Exception:  # noqa: BLE001 (as Streamlit: a failure here is reported, not raised)
        # Values Python cannot hold, such as a date past year 9999 or a
        # duration beyond a C int. Arrow's text for them still reads
        # correctly, where null would claim the cells are missing, and only
        # this column loses its encoding instead of every column its preview.
        import pyarrow as pa

        return cast("list[Any]", column.cast(pa.string()).to_pylist())


# The Vega-Lite parts of Streamlit 1.67's `streamlit.elements.vega_charts`,
# which Blitnoï's charts and the replay of a cached chart share.


def arrow_buffers(proto: Any) -> list[bytes]:
    """Every Arrow buffer a Vega-Lite chart's data is split across.

    Inline data and named datasets are both Arrow. The built-in charts and a
    single-dataframe Altair chart have one; Altair gives each dataframe in a
    layered or concatenated chart its own named dataset. The agent API serves
    and previews only a single buffer: several cannot be described as one
    table, and serving just the first would claim ``complete`` while leaving
    the rest out, so it reports several as unavailable instead.

    A buffer of at most one empty row is left out, so a reference line drawn
    beside a dataframe does not turn the chart into several tables. The agent
    API reports those rows in the specification instead.
    """
    return [
        buffer
        for _name, buffer in _arrow_datasets(proto)
        if _empty_rows(buffer) is None
    ]


def _arrow_datasets(proto: Any) -> list[tuple[str | None, bytes]]:
    """Each non-empty Arrow buffer with its dataset name, ``None`` for inline data."""
    datasets = [
        (None, proto.data.data),
        *((dataset.name, dataset.data.data) for dataset in proto.datasets),
    ]
    return [(name, buffer) for name, buffer in datasets if buffer]


def _empty_rows(arrow_bytes: bytes) -> list[dict[str, Any]] | None:
    """The rows of an Arrow stream with no columns and at most one row.

    Altair gives a layer without data, such as a rule or a text label at an
    ``alt.datum`` position, a placeholder dataset of one empty row. ``None``
    for a stream with columns or more rows, and for unreadable bytes.
    """
    import pyarrow as pa

    try:
        reader = pa.ipc.open_stream(arrow_bytes)
        if reader.schema.names:
            return None
        row_count = reader.read_all().num_rows
    except pa.ArrowException:
        return None
    return [{} for _ in range(row_count)] if row_count <= 1 else None


def _restore_empty_datasets(spec: dict[str, Any], proto: Any) -> None:
    """Put the empty rows ``arrow_buffers`` leaves out back into ``spec``.

    A mark can draw once for such a row, and a ``calculate`` transform can fill
    a value into it, so the reported specification keeps them where the
    browser's chart reads them.
    """
    for name, buffer in _arrow_datasets(proto):
        rows = _empty_rows(buffer)
        if rows is None:
            continue
        if name is None:
            spec["data"] = {"values": rows}
        else:
            spec["datasets"] = {**spec.get("datasets", {}), name: rows}


def loads_data_from_url(spec: Any) -> bool:
    """Whether a Vega-Lite specification loads any of its data from a URL.

    Checked at any depth: the top level, a layer, or a ``lookup``'s
    ``from.data``, but not inside inline rows or ``usermeta``. The browser
    fetches that data itself, so no Arrow buffer holds all of the chart's data.
    ``spec`` is the parsed specification or its JSON text; malformed text loads
    nothing.
    """
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError:
            return False
    return _loads_from_url(spec)


# Keys whose values hold inline rows or arbitrary author metadata, never a data
# source, so a nested `{"data": {"url": ...}}` there loads nothing.
_NOT_DATA_SOURCES: Final = frozenset({"datasets", "usermeta", "values"})


def _loads_from_url(value: Any) -> bool:
    """Whether ``value`` holds a ``{"data": {"url": ...}}`` at any depth, outside
    ``_NOT_DATA_SOURCES``.
    """
    if isinstance(value, dict):
        data = value.get("data")
        if isinstance(data, dict) and "url" in data:
            return True
        return any(
            _loads_from_url(item)
            for key, item in value.items()
            if key not in _NOT_DATA_SOURCES
        )
    if isinstance(value, list):
        return any(_loads_from_url(item) for item in value)
    return False


def vega_data(proto: Any, *, coordinates: str) -> dict[str, Any]:
    """A Vega-Lite chart's agent ``data``: its one table and its specification.

    Only a chart over a single Arrow buffer is summarized and served. Several
    buffers are not one table, and data the specification loads from a URL is
    fetched by the browser, which the agent API does not do; in either case
    none of it is served, rather than a part passed off as the whole.
    """
    buffers = arrow_buffers(proto)
    spec = parse_spec(proto.spec)
    data: dict[str, Any]
    if len(buffers) > 1:
        data = unavailable("multiple_datasets")
    elif loads_data_from_url(spec):
        data = unavailable("external_url")
    elif buffers:
        # No block means the buffer could be neither read nor registered, and
        # an Arrow copy is only left unregistered above the size bound.
        data = arrow(buffers[0], coordinates=coordinates) or unavailable(
            "too_large_to_serve"
        )
    else:
        # Inline values travel as Arrow, so what is left in the specification,
        # such as GeoJSON, is all of it.
        data = {"complete": True}
    if isinstance(spec, dict):
        # The built-in charts write 0 for a size the author left unset, which
        # means "fill the container", not a size.
        spec = {
            name: value
            for name, value in spec.items()
            if not (name in {"width", "height"} and value == 0)
        }
        _restore_empty_datasets(spec, proto)
    if spec is not None:
        data["spec"] = spec
    return data


# The agent-facing column configuration of Streamlit 1.67's
# `streamlit.elements.lib.column_config_utils`, which `st.dataframe` and
# `st.data_editor` share.

_INDEX_IDENTIFIER: Final = "_index"
_COLUMN_PRESENTATION_KEYS: Final = frozenset({"width", "pinned", "alignment"})


def described_column_config(column_config_mapping: Any) -> Any:
    """The agent-facing view of a resolved column configuration.

    The resolved mapping already has defaults applied, and it states "hide this
    column" as ``{"hidden": True}`` rather than the bare ``None`` the author may
    have written. Width, pinning, and alignment are presentation and are
    removed. The index entry keeps its label, type, format, and other semantic
    settings; its ``hidden`` flag is removed because ``hide_index`` reports
    whether the index is shown. A column left with nothing to say is dropped.
    """
    if not isinstance(column_config_mapping, dict):
        return column_config_mapping

    described: dict[Any, Any] = {}
    for name, config in column_config_mapping.items():
        if not isinstance(config, dict):
            described[name] = config
            continue

        dropped_keys = _COLUMN_PRESENTATION_KEYS
        if name == _INDEX_IDENTIFIER:
            dropped_keys = _COLUMN_PRESENTATION_KEYS | {"hidden"}
        kept = {key: value for key, value in config.items() if key not in dropped_keys}
        if kept:
            described[name] = kept
    return described or None


def described_hide_index(column_config_mapping: Any) -> bool | None:
    """Whether the resolved index column is hidden; None when unresolved."""
    if not isinstance(column_config_mapping, dict):
        return None
    index_config = column_config_mapping.get(_INDEX_IDENTIFIER)
    if not isinstance(index_config, dict):
        return None
    hidden = index_config.get("hidden")
    if isinstance(hidden, bool):
        return hidden
    return None


def lazy_dataframe_data(lazy_data: Any) -> dict[str, Any] | None:
    """A lazily loaded dataframe's agent ``data``, previewed from its first
    chunk, as Streamlit 1.67's ``arrow._lazy_dataframe_data``: nothing serves
    the rows past it, and the row count is the source's when it knows it."""
    data = summarize_arrow(lazy_data.initial_chunk.data)
    if data is None:
        return None
    data.update(unavailable("lazy_loading"))
    if lazy_data.HasField("row_count"):
        data["row_count"] = lazy_data.row_count
    else:
        del data["row_count"]
    return data


# The `data` of Streamlit 1.67's `st.plotly_chart` and `st.pydeck_chart`
# (`streamlit.elements.plotly_chart`, `streamlit.elements.deck_gl_json_chart`).

# Content a Plotly template can carry, which is kept when the theme is dropped.
_TEMPLATE_CONTENT: Final = ("annotations", "shapes", "images")


def plotly_data(spec_json: str) -> dict[str, Any] | None:
    """A Plotly figure's agent ``data``, whose values live inside its specification.

    The theme is dropped, because it is weight without meaning for a non-visual
    client: Plotly's `layout.template` is about nine tenths of a small figure.
    Dropping it is named in `spec_omitted`, so a client can tell a trimmed
    figure from one the app never configured. A template can also carry
    content, such as a "DRAFT" annotation, and that is kept.

    Nothing beyond the template is dropped, at any size: the specification
    holds the figure's values, so trimming further would remove the only part
    worth reading, and a large figure is large because it plots a lot of data,
    the same bytes the app already sends its own client. The figure is
    therefore `complete`, and a client has no `url` to look for.
    """
    spec = parse_spec(spec_json)
    if spec is None:
        return None

    data: dict[str, Any] = {}

    layout = spec.get("layout") if isinstance(spec, dict) else None
    if isinstance(layout, dict) and "template" in layout:
        template = layout["template"]
        template_layout = template.get("layout") if isinstance(template, dict) else None
        if not isinstance(template_layout, dict):
            template_layout = {}
        content = {
            name: template_layout[name]
            for name in _TEMPLATE_CONTENT
            if template_layout.get(name)
        }
        trimmed_layout = {
            name: value for name, value in layout.items() if name != "template"
        }
        if content:
            trimmed_layout["template"] = {"layout": content}
            data["spec_omitted"] = [
                f"layout.template.{name}" for name in template if name != "layout"
            ] + [
                f"layout.template.layout.{name}"
                for name in template_layout
                if name not in content
            ]
        else:
            data["spec_omitted"] = ["layout.template"]
        spec = {**spec, "layout": trimmed_layout}

    data["spec"] = _expand_typed_arrays(spec)
    data["complete"] = True
    return data


def _expand_typed_arrays(value: Any) -> Any:
    """Expand Plotly's base64 typed arrays into lists of numbers, at any depth.

    Plotly writes a NumPy array as `{"dtype": "f8", "bdata": "<base64>"}`,
    which a browser decodes and a language model cannot read. Those arrays are
    the values that make a figure `complete`, so they are reported as numbers,
    at the cost of a longer specification.
    """
    if isinstance(value, list):
        return [_expand_typed_arrays(item) for item in value]
    if not isinstance(value, dict):
        return value
    if (
        isinstance(value.get("bdata"), str)
        and isinstance(value.get("dtype"), str)
        and set(value) <= {"bdata", "dtype", "shape"}
    ):
        try:
            return _decode_typed_array(value)
        except Exception:
            _LOGGER.debug("Could not decode a Plotly typed array.", exc_info=True)
            return value
    return {name: _expand_typed_arrays(item) for name, item in value.items()}


def _decode_typed_array(value: dict[str, Any]) -> Any:
    """Decode a Plotly base64 typed array (``bdata``) into JSON-compatible values."""
    import base64

    import numpy as np

    # Plotly.js reads these buffers as little-endian.
    dtype = np.dtype(value["dtype"]).newbyteorder("<")
    array = np.frombuffer(base64.b64decode(value["bdata"]), dtype=dtype)
    if shape := value.get("shape"):
        dims = shape if isinstance(shape, list) else str(shape).split(",")
        array = array.reshape([int(dim) for dim in dims])
    # Through the JSON encoding, so a NaN in a float array becomes null.
    return json_encoding.to_json_value(array.tolist())


def pydeck_data(pydeck_proto: Any) -> dict[str, Any] | None:
    """A Deck.gl chart's agent ``data``: its spec, with the tooltip it shows.

    The tooltip travels beside the spec in its own proto field, so it is put
    back under the `pdk.Deck` argument's name, ``tooltip``.
    """
    data = raw_spec(pydeck_proto.json)
    if data is None or not pydeck_proto.tooltip:
        return data
    spec = data["spec"]
    if isinstance(spec, dict):
        data["spec"] = {**spec, "tooltip": json.loads(pydeck_proto.tooltip)}
    return data
