# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Lazy dataframes: which data loads lazily, and the sources the browser reads."""

import functools

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

import blitnoi as bn
from blitnoi import _blitnoi
from blitnoi import _lazy_dataframe as lazy
from blitnoi.errors import StreamlitAPIException, StreamlitIncompatibleParametersError


def frame(rows):
    return pd.DataFrame({"n": np.arange(rows)})


def rows(arrow_bytes):
    return pa.ipc.open_stream(arrow_bytes).read_all()["n"].to_pylist()


def test_http_chunk_revision_rejects_mutation_and_wrong_session(monkeypatch):
    manager = lazy.DataframeSourceManager()
    monkeypatch.setattr(lazy, "source_manager", manager)
    values = np.arange(3000)
    source = lazy.InMemoryDataframeSource(pa.table({"n": values}))
    source_id = manager.register_source(source, "session", "0.0")
    data, offset = lazy.load_revision_chunk("session", source_id, 1000, 3, None)
    assert (rows(data), offset) == ([1000, 1001, 1002], 1000)
    data, _ = lazy.load_revision_chunk("session", source_id, 0, 3, ("n", True))
    assert rows(data) == [2999, 2998, 2997]
    with pytest.raises(lazy.DataframeSourceError, match="source_unavailable"):
        lazy.load_revision_chunk("other", source_id, 0, 3, None)
    values[1000] = 9999
    with pytest.raises(lazy.DataframeSourceError, match="revision_changed"):
        lazy.load_revision_chunk("session", source_id, 1000, 3, None)
    manager.clear_all_for_session("session")
    with pytest.raises(lazy.DataframeSourceError, match="source_unavailable"):
        lazy.load_revision_chunk("session", source_id, 0, 3, None)


def test_http_chunk_is_compact_and_selection_is_bounded(monkeypatch):
    manager = lazy.DataframeSourceManager()
    monkeypatch.setattr(lazy, "source_manager", manager)
    source = lazy.InMemoryDataframeSource(pa.table({"text": ["x" * 2000] * 3000}))
    source_id = manager.register_source(source, "session", "0.0")
    data, _ = lazy.load_revision_chunk("session", source_id, 1000, 3, None)
    assert len(data) < 10000
    assert pa.ipc.open_stream(data).read_all().num_rows == 3
    for offset, limit, sort in (
        (-1, 1, None),
        (0, 0, None),
        (0, 10001, None),
        (0, 1, ("absent", False)),
    ):
        with pytest.raises(lazy.DataframeSourceError, match="invalid_selection"):
            lazy.load_revision_chunk("session", source_id, offset, limit, sort)


def test_http_chunk_rejects_an_unversioned_source(monkeypatch):
    manager = lazy.DataframeSourceManager()
    monkeypatch.setattr(lazy, "source_manager", manager)

    # External lazy sources do not promise a frozen content revision.
    class ExternalSource(lazy.InMemoryDataframeSource):
        pass

    source = ExternalSource(pa.table({"n": [1, 2]}))
    source_id = manager.register_source(source, "session", "0.0")
    with pytest.raises(lazy.DataframeSourceError, match="revision_unavailable"):
        lazy.load_revision_chunk("session", source_id, 0, 1, None)


@pytest.mark.parametrize(
    ("data", "flag", "kind"),
    [
        (frame(2000), True, lazy.InMemoryDataframeSource),
        (frame(1000), True, type(None)),
        (frame(2000), None, type(None)),
        (frame(150_001), None, lazy.InMemoryDataframeSource),
        (frame(200_000), False, type(None)),
        (pa.Table.from_pandas(frame(2000)), True, lazy.InMemoryDataframeSource),
        ({"a": list(range(2000))}, True, lazy.InMemoryDataframeSource),
        ({"a": [1]}, True, lazy.EagerDataframeFallback),
    ],
)
def test_which_data_loads_lazily(data, flag, kind):
    resolved = lazy.resolve_lazy_source(data, flag, is_selection_activated=False)
    assert type(resolved) is kind


def test_incompatible_uses_are_rejected():
    with pytest.raises(StreamlitAPIException, match=r"pandas\.Styler"):
        lazy.resolve_lazy_source(frame(5).style, True, is_selection_activated=False)
    with pytest.raises(StreamlitIncompatibleParametersError):
        lazy.resolve_lazy_source(frame(5), True, is_selection_activated=True)
    columns = pd.MultiIndex.from_tuples([("a", "b"), ("a", "c")])
    with pytest.raises(StreamlitAPIException, match="multi-level"):
        lazy.resolve_lazy_source(
            pd.DataFrame([[1, 2]], columns=columns), True, is_selection_activated=False
        )


def test_dataframes_outside_a_run_send_all_rows(monkeypatch):
    calls = []
    build = _blitnoi.dataframe

    def record(data, **fields):
        calls.append((data, fields))
        return build(data, **fields)

    monkeypatch.setattr(_blitnoi, "dataframe", record)

    bn.dataframe(frame(2000), lazy=True)

    # pylint: disable-next=unbalanced-tuple-unpacking
    ((data, fields),) = calls
    assert data
    assert "lazy_source_id" not in fields


def test_sources_serve_sorted_rows_to_their_session_only():
    manager = lazy.DataframeSourceManager()
    source = lazy.InMemoryDataframeSource(pa.table({"n": [3, 1, 2]}))
    source_id = manager.register_source(source, "s1", "[0, 0]")

    data, offset = manager.load_chunk(
        "s1", source_id, 0, 2, lazy.SortSpec("n", descending=True)
    )
    assert (rows(data), offset) == ([3, 2], 0)
    assert rows(manager.load_chunk("s1", source_id, 1, 5, None)[0]) == [1, 2]
    # Past the end: no rows, but the schema.
    assert rows(manager.load_chunk("s1", source_id, 10, 5, None)[0]) == []
    with pytest.raises(lazy.DataframeSourceError, match="does not belong"):
        manager.load_chunk("s2", source_id, 0, 1, None)
    with pytest.raises(lazy.DataframeSourceError, match="non-negative"):
        manager.load_chunk("s1", source_id, -1, 1, None)


def test_runs_forget_the_sources_they_no_longer_show(monkeypatch):
    manager = lazy.DataframeSourceManager()
    source = lazy.InMemoryDataframeSource(pa.table({"n": [1]}))
    manager.register_source(source, "s1", "[0, 0]")
    monkeypatch.setattr(lazy, "current_fragment_id", lambda: "fragment")
    manager.register_source(source, "s1", "[0, 1]")
    manager.register_source(source, "s2", "[0, 0]")

    # A fragment run redraws its own elements only.
    manager.clear_session_refs("s1", fragment_ids=["fragment"])
    manager.remove_orphaned_sources()
    assert manager.get_source_count() == 2

    manager.clear_all_for_session("s1")
    assert manager.get_source_count() == 1


def test_unknown_sources_are_reported():
    with pytest.raises(lazy.DataframeSourceError, match="not found or expired"):
        lazy.load_chunk("session", "nope", 0, 5, None)


def test_lazy_reruns_reuse_content_revision_and_initial_chunk():
    manager = lazy.DataframeSourceManager()
    loads = []

    def register(values, **kwargs):
        source = lazy.InMemoryDataframeSource(pa.table({"n": values}))
        return manager.register_source(
            source,
            "s",
            "0",
            initial_chunk_factory=lambda: loads.append(1) or b"chunk",
            **kwargs,
        )

    first = register([1, 2, 3])
    manager.clear_session_refs("s")
    assert register([1, 2, 3]) == first
    assert loads == [1]
    manager.remove_orphaned_sources("s")
    manager.clear_session_refs("s")
    changed = register([1, 2, 4])
    assert changed != first
    manager.remove_orphaned_sources("s")
    assert manager.source(first) is None
    assert manager.source(changed) is not None


def test_lazy_revision_detects_mutated_borrowed_buffers_and_uses_the_new_source():
    manager = lazy.DataframeSourceManager()
    values = np.array([1, 2, 3])
    source = lazy.InMemoryDataframeSource(pa.table({"n": values}))
    first = manager.register_source(source, "s", "0")
    manager.clear_session_refs("s")
    values[0] = 9
    # A fresh source with the original contents may reuse the ID, but must
    # never keep serving the old source whose borrowed buffer changed.
    fresh = lazy.InMemoryDataframeSource(pa.table({"n": [1, 2, 3]}))
    assert manager.register_source(fresh, "s", "0") == first
    assert rows(manager.load_chunk("s", first, 0, 3, None)[0]) == [1, 2, 3]
    manager.clear_session_refs("s")
    assert manager.register_source(source, "s", "0") != first


def test_lazy_revisions_include_dictionary_values_and_metadata():
    a = pa.table({"n": pa.array(["a", "b"]).dictionary_encode()})
    b = pa.table({"n": pa.array(["c", "d"]).dictionary_encode()})

    def revision(table):
        return lazy.InMemoryDataframeSource(table).revision()

    assert revision(a) != revision(b)
    assert revision(a) != revision(a.replace_schema_metadata({b"label": b"different"}))
    assert revision(pa.table({"nested": [[1, 2]]})) is not None


@pytest.mark.parametrize("http", [False, True])
def test_sorted_cache_follows_the_registered_content_revision(monkeypatch, http):
    manager = lazy.DataframeSourceManager()
    monkeypatch.setattr(lazy, "source_manager", manager)
    values = np.array([1, 2, 3])
    source = lazy.InMemoryDataframeSource(pa.table({"n": values}))

    def read(source_id):
        if http:
            return lazy.load_revision_chunk("s", source_id, 0, 3, ("n", False))[0]
        return manager.load_chunk("s", source_id, 0, 3, lazy.SortSpec("n"))[0]

    first = manager.register_source(source, "s", "0")
    assert rows(read(first)) == [1, 2, 3]
    values[0] = 9
    second = manager.register_source(source, "s", "0")
    assert second != first
    assert rows(read(second)) == [2, 3, 9]
    if http:
        with pytest.raises(lazy.DataframeSourceError, match="revision_changed"):
            read(first)


def test_initial_chunk_mutation_does_not_publish_a_mixed_revision():
    manager = lazy.DataframeSourceManager()
    previous = lazy.InMemoryDataframeSource(pa.table({"n": [1, 2]}))
    first = manager.register_source(previous, "s", "0")
    values = np.array([3, 4])
    source = lazy.InMemoryDataframeSource(pa.table({"n": values}))

    def capture():
        chunk = lazy.data_util.arrow_table_bytes(source.load_rows(0, 2))
        values[0] = 99
        return chunk

    with pytest.raises(lazy.DataframeSourceError, match="revision_changed"):
        manager.register_source(source, "s", "0", initial_chunk_factory=capture)
    assert manager.get_source_count() == 1
    assert manager._sources_of("s").by_coord["0"] == first
    assert rows(manager.load_chunk("s", first, 0, 2, None)[0]) == [1, 2]


@pytest.mark.parametrize(
    "kind",
    ["list", "large_list", "fixed_list", "struct", "map", "dictionary_list", "union"],
)
def test_nested_revisions_cover_borrowed_children_and_http_chunks(monkeypatch, kind):
    values = np.array([10, 20, 30, 40])
    child = pa.array(values)
    arrays = {
        "list": lambda: pa.ListArray.from_arrays([0, 2, 4], child),
        "large_list": lambda: pa.LargeListArray.from_arrays([0, 2, 4], child),
        "fixed_list": lambda: pa.FixedSizeListArray.from_arrays(child, 2),
        "struct": lambda: pa.StructArray.from_arrays([child], names=["value"]),
        "map": lambda: pa.MapArray.from_arrays([0, 2, 4], ["a", "b", "a", "b"], child),
        "dictionary_list": lambda: pa.ListArray.from_arrays(
            [0, 2, 4], pa.DictionaryArray.from_arrays([0, 1, 2, 3], child)
        ),
        "union": lambda: pa.UnionArray.from_dense(
            pa.array([0, 0, 0, 0], type=pa.int8()),
            pa.array([0, 1, 2, 3], type=pa.int32()),
            [child],
        ),
    }
    table = pa.table({"nested": arrays[kind]()})
    source = lazy.InMemoryDataframeSource(table)
    revision = source.revision()
    assert revision is not None
    assert lazy.InMemoryDataframeSource(table).revision() == revision
    manager = lazy.DataframeSourceManager()
    monkeypatch.setattr(lazy, "source_manager", manager)
    source_id = manager.register_source(source, "s", "0")
    data, _ = lazy.load_revision_chunk("s", source_id, 1, 1, None)
    assert (
        pa.ipc.open_stream(data).read_all().to_pylist() == table.slice(1, 1).to_pylist()
    )
    values[2] = 99
    assert source.revision() != revision
    with pytest.raises(lazy.DataframeSourceError, match="revision_changed"):
        lazy.load_revision_chunk("s", source_id, 1, 1, None)


@pytest.mark.parametrize("http", [False, True])
def test_mutation_during_sort_is_rejected_without_caching(monkeypatch, http):
    import pyarrow.compute as pc

    values = np.array([3, 1, 2])
    source = lazy.InMemoryDataframeSource(pa.table({"n": values}))
    revision = source.revision()
    original = pc.sort_indices

    def changing_sort(*args, **kwargs):
        indices = original(*args, **kwargs)
        values[1] = 9
        return indices

    monkeypatch.setattr(pc, "sort_indices", changing_sort)
    load = (
        functools.partial(source.load_rows_at, revision, 0, 3, lazy.SortSpec("n"))
        if http
        else functools.partial(source.load_rows, 0, 3, sort=lazy.SortSpec("n"))
    )
    with pytest.raises(lazy.DataframeSourceError, match="revision_changed"):
        load()
    assert source._sorted_cache is None
    assert source._sorted_indices_cache is None
    monkeypatch.setattr(pc, "sort_indices", original)
    assert source.load_rows(0, 3, sort=lazy.SortSpec("n"))["n"].to_pylist() == [2, 3, 9]


@pytest.mark.parametrize("descending", [False, True])
def test_session_sort_retains_only_indices_and_gathers_exact_pages(
    monkeypatch, descending
):
    import pyarrow.compute as pc

    table = pa.table(
        {
            "n": [3, None, 1, 3, 2],
            "text": ["long" * 1000, "null", "one", "three", "two"],
            "nested": [[3], None, [], [3, 4], [2]],
        }
    ).replace_schema_metadata({b"custom": b"preserved"})
    source = lazy.InMemoryDataframeSource(table)
    revision = source.revision()
    sort = lazy.SortSpec("n", descending)
    order = "descending" if descending else "ascending"
    expected = table.take(pc.sort_indices(table, sort_keys=[("n", order)]))
    original = pc.sort_indices
    calls = []

    def tracked(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(pc, "sort_indices", tracked)
    for offset, limit in ((0, 2), (2, 2), (4, 10), (8, 2), (-1, 1), (0, -1)):
        page = source.load_rows_at(revision, offset, limit, sort)
        assert page.equals(
            expected.slice(max(0, offset), max(0, limit)), check_metadata=True
        )
    assert len(calls) == 1
    assert source._sorted_cache is None
    assert source._sorted_indices_cache[2].nbytes == 8 * table.num_rows
    # Alternating transports never retains both a permutation and a full copy.
    assert source.load_rows(0, 2, sort=sort).equals(expected.slice(0, 2))
    assert source._sorted_indices_cache is None
    source.load_rows_at(revision, 0, 2, sort)
    assert source._sorted_cache is None


@pytest.mark.parametrize("change", ["offset", "validity"])
def test_nested_revision_includes_parent_offsets_and_validity(change):
    offsets = np.array([0, 1, 4], dtype=np.int32)
    validity = np.array([3], dtype=np.uint8)
    array = pa.Array.from_buffers(
        pa.list_(pa.int64()),
        2,
        [pa.py_buffer(validity), pa.py_buffer(offsets)],
        children=[pa.array([1, 2, 3, 4])],
    )
    source = lazy.InMemoryDataframeSource(pa.table({"nested": array}))
    previous = source.revision()
    if change == "offset":
        offsets[1] = 2
    else:
        validity[0] = 1
    assert source.revision() != previous


def test_nested_extension_arrays_remain_unversioned():
    class CustomType(pa.ExtensionType):
        def __init__(self):
            super().__init__(pa.int64(), "blitnoi.test")

        # pyarrow's name for the hook, which pylint does not know.
        # pylint: disable-next=bad-dunder-name
        def __arrow_ext_serialize__(self):  # noqa: PLW3201
            return b""

    values = pa.ExtensionArray.from_storage(CustomType(), pa.array([1, 2]))
    table = pa.table({"nested": pa.ListArray.from_arrays([0, 2], values)})
    assert lazy.InMemoryDataframeSource(table).revision() is None


def test_run_cleanup_does_not_wait_on_or_remove_another_sessions_sources():
    import threading

    manager = lazy.DataframeSourceManager()
    source = lazy.InMemoryDataframeSource(pa.table({"n": [1]}))
    other = manager.register_source(source, "other", "0")
    own = manager.register_source(source, "own", "0")
    manager.clear_session_refs("other")  # another run has not redrawn it yet
    manager.clear_session_refs("own")
    done = threading.Event()
    with manager._sources_of("other").lock:
        thread = threading.Thread(
            target=lambda: (manager.remove_orphaned_sources("own"), done.set())
        )
        thread.start()
        assert done.wait(2)
    thread.join()
    assert manager.source(own) is None
    assert manager.source(other) is source


def test_chunks_larger_than_a_message_are_refused(monkeypatch):
    get_option = lazy._config.get_option
    monkeypatch.setattr(
        lazy._config,
        "get_option",
        lambda name: 0 if name == "server.maxMessageSize" else get_option(name),
    )
    source = lazy.InMemoryDataframeSource(pa.table({"n": [1, 2]}))
    source_id = lazy.source_manager.register_source(source, "big", "[0, 0]")
    try:
        with pytest.raises(lazy.DataframeSourceError, match="message size limit"):
            lazy.load_chunk("big", source_id, 0, 2, None)
    finally:
        lazy.source_manager.clear_all_for_session("big")


def test_a_session_s_teardown_waits_for_no_other_session():
    """Each session's sources have a lock of their own, so a teardown is
    never held up by another session's run
    (docs/specs/blocking_finalizers.md, §7)."""
    import threading

    manager = lazy.DataframeSourceManager()
    source = lazy.InMemoryDataframeSource(pa.table({"n": [1]}))
    manager.register_source(source, "busy", "[0, 0]")
    manager.register_source(source, "ending", "[0, 0]")
    torn_down = threading.Event()

    busy = manager._sources_of("busy")
    with busy.lock:  # as a run of that session holds it
        thread = threading.Thread(
            target=lambda: (manager.clear_all_for_session("ending"), torn_down.set())
        )
        thread.start()
        assert torn_down.wait(5), "a teardown waited for another session's run"
    thread.join()

    assert manager.get_source_count() == 1
    assert manager.source(next(iter(busy.by_id))) is source


@pytest.mark.parametrize("descending", [False, True])
@pytest.mark.parametrize(
    ("offset", "limit"), [(0, 3), (2, 10), (20, 2), (-1, 2), (1, 0)]
)
def test_sorted_pages_preserve_values_types_and_metadata(descending, offset, limit):
    import pyarrow.compute as pc

    table = pa.table(
        {
            "n": pa.chunked_array([[3, None, 1], [1, 2, None]]),
            "label": ["a", "b", "c", "d", "e", "f"],
            "category": pa.array(["x", "y", "x", "z", "y", "z"]).dictionary_encode(),
        }
    ).replace_schema_metadata({b"source": b"test"})
    source = lazy.InMemoryDataframeSource(table)
    order = "descending" if descending else "ascending"
    expected = table.take(pc.sort_indices(table, sort_keys=[("n", order)]))
    for _ in range(2):
        result = source.load_rows(offset, limit, sort=lazy.SortSpec("n", descending))
        assert result.equals(expected.slice(max(0, offset), max(0, limit)))
        assert result.schema.equals(table.schema, check_metadata=True)
    assert source.load_rows(0, 10).equals(table)
    assert source.load_rows(0, 10, sort=lazy.SortSpec("absent")).equals(table)


def test_sorted_pages_serialize_as_slices_of_the_sorted_table():
    import pyarrow.compute as pc

    from blitnoi import _dataframe_util as data_util

    # Arrow's IPC writer pads a slice's string data with the bytes after it.
    table = pa.table({"n": range(300), "label": [f"row {i:04d}" for i in range(300)]})
    source = lazy.InMemoryDataframeSource(table)
    sort = lazy.SortSpec("n", descending=True)
    ordered = table.take(pc.sort_indices(table, sort_keys=[("n", "descending")]))
    for offset, limit in ((0, 50), (123, 7), (290, 50)):
        page = source.load_rows(offset, limit, sort=sort)
        assert data_util.arrow_table_bytes(page) == data_util.arrow_table_bytes(
            ordered.slice(offset, limit)
        )


def test_sort_cache_reuses_the_sorted_table(monkeypatch):
    import pyarrow.compute as pc

    table = pa.table({f"c{i}": np.arange(10_000, 0, -1) for i in range(32)})
    source = lazy.InMemoryDataframeSource(table)
    calls = []
    original = pc.sort_indices

    def tracked(*args, **kwargs):
        calls.append(kwargs["sort_keys"])
        return original(*args, **kwargs)

    monkeypatch.setattr(pc, "sort_indices", tracked)
    page = source.load_rows(0, 10, sort=lazy.SortSpec("c0"))
    assert page["c0"].to_pylist() == list(range(1, 11))
    assert source.load_rows(10, 2, sort=lazy.SortSpec("c0"))["c0"].to_pylist() == [
        11,
        12,
    ]
    assert len(calls) == 1
    assert source.load_rows(0, 2, sort=lazy.SortSpec("c0", True))["c0"].to_pylist() == [
        10_000,
        9999,
    ]
    assert len(calls) == 2
    disabled = lazy.InMemoryDataframeSource(table, sortable=False)
    assert disabled.load_rows(0, 2, sort=lazy.SortSpec("c0")).equals(table.slice(0, 2))


@pytest.mark.parametrize(
    "index",
    [
        pd.RangeIndex(6),
        pd.RangeIndex(10, 22, 2, name="row"),
        pd.RangeIndex(20, 2, -3, name="descending"),
        pd.RangeIndex(6, name="__streamlit_lazy_index__"),
    ],
)
@pytest.mark.parametrize("sliced", [False, True])
def test_materialized_range_index_preserves_data_and_shares_column_buffers(
    index, sliced
):
    frame = pd.DataFrame(
        {
            "number": np.arange(6),
            "text": ["a", None, "c", "d", "e", "f"],
            "category": pd.Categorical(["x", "y", "x", "x", "y", "x"]),
            "date": pd.date_range("2026-01-01", periods=6, tz="UTC"),
            "__streamlit_lazy_index__": np.arange(6),
            "___streamlit_lazy_index__": np.arange(6),
        },
        index=index,
    )
    table = pa.Table.from_pandas(frame)
    table = table.replace_schema_metadata({**table.schema.metadata, b"custom": b"keep"})
    if sliced:
        table = table.slice(2, 3)
    original_metadata = table.schema.metadata
    expected = table.to_pandas()
    result = lazy._materialize_arrow_table_index(table)
    pd.testing.assert_frame_equal(result.to_pandas(), expected, check_index_type=False)
    # Slicing the materialized index preserves the actual row labels.
    pd.testing.assert_frame_equal(
        result.slice(1, 2).to_pandas(), expected.iloc[1:3], check_index_type=False
    )
    assert result.schema.metadata[b"custom"] == b"keep"
    assert table.schema.metadata == original_metadata
    for name in table.column_names:
        assert result[name].equals(table[name])
        for original, kept in zip(table[name].chunks, result[name].chunks, strict=True):
            assert [b.address if b else None for b in original.buffers()] == [
                b.address if b else None for b in kept.buffers()
            ]


@pytest.mark.parametrize(
    "frame",
    [
        pd.DataFrame({"a": []}),
        pd.DataFrame(index=pd.RangeIndex(10, 16, 2, name="row")),
    ],
)
def test_materialized_range_index_handles_empty_axes(frame):
    result = lazy._materialize_arrow_table_index(pa.Table.from_pandas(frame))
    pd.testing.assert_frame_equal(result.to_pandas(), frame, check_index_type=False)


def test_tables_without_range_metadata_are_unchanged():
    for table in (
        pa.table({"a": [1, 2]}),
        pa.Table.from_pandas(pd.DataFrame({"a": [1, 2]}, index=["x", "y"])),
    ):
        assert lazy._materialize_arrow_table_index(table) is table


class _Rows:
    """An external source: rows computed on request, versioned by its author."""

    def __init__(self, values):
        self._table = pa.table({"n": values, "label": [str(v) for v in values]})

    row_count = property(lambda self: self._table.num_rows)
    schema = property(lambda self: self._table.schema)
    sortable = True
    access_mode = lazy.AccessMode.RANDOM_ACCESS

    def load_rows(self, offset, limit, *, sort=None):
        table = self._table
        if sort is not None:
            import pyarrow.compute as pc

            order = "descending" if sort.descending else "ascending"
            table = table.take(pc.sort_indices(table, sort_keys=[(sort.column, order)]))
        return table.slice(offset, limit)


def test_explicit_revisions_let_external_sources_serve_http_chunks(monkeypatch):
    manager = lazy.DataframeSourceManager()
    monkeypatch.setattr(lazy, "source_manager", manager)
    # Without a promise, an external source is a mutable query handle.
    plain = manager.register_source(_Rows(range(3000)), "session", "0.0")
    assert lazy.source_revision(_Rows(range(3))) is None
    with pytest.raises(lazy.DataframeSourceError, match="revision_unavailable"):
        lazy.load_revision_chunk("session", plain, 0, 2, None)

    source = lazy.lazy_source(_Rows(range(3000)), revision="2026-10-05")
    assert isinstance(source, lazy.ExplicitRevisionSource)
    assert lazy.source_revision(source) == b"2026-10-05"
    source_id = manager.register_source(source, "session", "0.1")
    assert source_id == lazy.revision_source_id("session", "0.1", b"2026-10-05", 1000)
    data, offset = lazy.load_revision_chunk("session", source_id, 1000, 3, None)
    assert (rows(data), offset) == ([1000, 1001, 1002], 1000)
    data, _ = lazy.load_revision_chunk("session", source_id, 0, 2, ("n", True))
    assert rows(data) == [2999, 2998]
    # A source whose own revision() answers differently is refused, before
    # and after loading; a failing revision() is not a verified revision.
    source.revision = lambda: b"2026-10-06"
    with pytest.raises(lazy.DataframeSourceError, match="revision_changed"):
        lazy.load_revision_chunk("session", source_id, 0, 2, None)

    def broken():
        raise RuntimeError("storage offline")

    source.revision = broken
    with pytest.raises(lazy.DataframeSourceError, match="revision_changed"):
        lazy.load_revision_chunk("session", source_id, 0, 2, None)

    # A source may declare its revision itself, as a method of its class; an
    # instance attribute, or a subclass inheriting the in-memory computation,
    # is no such declaration.
    class Declared(_Rows):
        def revision(self):
            return b"v1"

    declared = Declared(range(10))
    assert lazy.source_revision(declared) == b"v1"
    undeclared = _Rows(range(10))
    undeclared.revision = lambda: b"v1"
    assert lazy.source_revision(undeclared) is None
    source_id = manager.register_source(declared, "session", "0.2")
    assert rows(lazy.load_revision_chunk("session", source_id, 8, 5, None)[0]) == [8, 9]
    for bad in ("", "x" * 1025, 7):
        with pytest.raises(StreamlitAPIException):
            lazy.lazy_source(_Rows(range(3)), revision=bad)
    with pytest.raises(StreamlitAPIException, match="in-memory"):
        lazy.lazy_source(pd.DataFrame({"n": [1]}), revision="v1")
    with pytest.raises(StreamlitAPIException, match="takes"):
        lazy.lazy_source(object(), revision="v1")


def test_source_ids_name_the_registered_content_at_its_place():
    """A rebuilt runtime, in another process, registers the same rows at the
    same place under the same id: the browser's selections still resolve."""
    table = pa.table({"n": np.arange(3000)})
    first, second = lazy.DataframeSourceManager(), lazy.DataframeSourceManager()
    same = [
        manager.register_source(lazy.InMemoryDataframeSource(table), "s1", "[0, 0]")
        for manager in (first, second)
    ]
    assert same[0] == same[1]
    assert len(same[0]) == 32
    other_place = second.register_source(
        lazy.InMemoryDataframeSource(table), "s1", "[0, 1]"
    )
    other_session = second.register_source(
        lazy.InMemoryDataframeSource(table), "s2", "[0, 0]"
    )
    other_rows = second.register_source(
        lazy.InMemoryDataframeSource(pa.table({"n": np.arange(1, 3001)})),
        "s1",
        "[0, 2]",
    )
    other_page = second.register_source(
        lazy.InMemoryDataframeSource(table), "s1", "[0, 3]", page_size=500
    )
    assert len({same[0], other_place, other_session, other_rows, other_page}) == 5
    # Unversioned sources keep random ids: nothing promises their content.
    assert first.register_source(
        _Rows(range(3)), "s1", "[1]"
    ) != second.register_source(_Rows(range(3)), "s1", "[1]")


def test_http_chunk_projects_columns_in_the_requested_order(monkeypatch):
    manager = lazy.DataframeSourceManager()
    monkeypatch.setattr(lazy, "source_manager", manager)
    table = pa.table({"a": [1, 2, 3], "b": ["x", "y", "z"], "c": [1.0, 2.0, 3.0]})
    source_id = manager.register_source(lazy.InMemoryDataframeSource(table), "s", "0")
    data, _ = lazy.load_revision_chunk("s", source_id, 0, 2, None, ["c", "a"])
    chunk = pa.ipc.open_stream(data).read_all()
    assert chunk.column_names == ["c", "a"]
    assert chunk.to_pydict() == {"c": [1.0, 2.0], "a": [1, 2]}
    data, _ = lazy.load_revision_chunk("s", source_id, 0, 2, ("a", True), ["b"])
    assert pa.ipc.open_stream(data).read_all().to_pydict() == {"b": ["z", "y"]}
    for columns in ([], ["absent"], ["a", "a"], [1], ["a"] * 257):
        with pytest.raises(lazy.DataframeSourceError, match="invalid_selection"):
            lazy.load_revision_chunk("s", source_id, 0, 2, None, columns)


def test_source_objects_render_in_a_run_and_at_once_elsewhere():
    from blitnoi.testing.v1 import AppTest

    at = AppTest.from_string(
        """import blitnoi as bn
from test_lazy_dataframe import _Rows
bn.dataframe(bn.ext.lazy_source(_Rows(range(5)), revision="v1"), lazy=True)
"""
    ).run()
    assert not at.exception
    assert len(at.dataframe[0].value) == 5
    assert at.dataframe[0].value["label"].tolist() == ["0", "1", "2", "3", "4"]
    at = AppTest.from_string(
        """import blitnoi as bn
from test_lazy_dataframe import _Rows
bn.dataframe(bn.ext.lazy_source(_Rows(range(5)), revision="v1"), lazy=False)
"""
    ).run()
    assert not at.exception
    assert len(at.dataframe[0].value) == 5
