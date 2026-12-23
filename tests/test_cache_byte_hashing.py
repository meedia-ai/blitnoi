# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Streaming byte arguments keeps existing cache keys and avoids a full copy."""

import tracemalloc

import numpy as np
import pandas as pd
import pytest

from blitnoi import _caching
from blitnoi._caching import _CacheFuncHasher, _fast_hasher, _length


class ConcatenatingHasher(_CacheFuncHasher):
    """The previous update path, including recursive values."""

    def update(self, hasher, obj):
        encoded = self.to_bytes(obj)
        hasher.update(_length(len(encoded)) + encoded)

    def _to_bytes(self, obj):
        if type(obj) is np.ndarray and "numpy.ndarray" not in self._hash_funcs:
            h = _fast_hasher()
            self.update(h, obj.shape)
            self.update(h, str(obj.dtype))
            if obj.size >= _caching._NP_SIZE_LARGE:
                state = np.random.RandomState(_caching._SAMPLE_SEED)
                obj = state.choice(obj.flat, size=_caching._NP_SAMPLE_SIZE)
            self.update(h, obj.tobytes())
            return h.digest()
        return super()._to_bytes(obj)

    def _update_array(self, hasher, array):
        self.update(hasher, array.tobytes())


def digest(value, cls=_CacheFuncHasher, hash_funcs=None):
    hasher = _fast_hasher()
    cls("data", hash_funcs).update(hasher, value)
    return hasher.digest()


class NamedBytes(bytes):
    pass


@pytest.mark.parametrize(
    "value",
    [
        b"",
        b"abc",
        bytes(range(256)) * 1000,
        bytearray(b"mutable"),
        NamedBytes(b"abc"),
        [b"repeat", b"repeat"],
        {b"key": [b"value", (b"other", None)]},
        pd.Series([1, 2, 3]),
        pd.DataFrame({"number": [1, 2], "text": ["a", "b"]}),
        np.arange(1000),
        np.arange(1000).reshape(100, 10).T,
    ],
)
def test_byte_hashes_match_previous_encoding_including_nested_values(value):
    assert digest(value) == digest(value, ConcatenatingHasher)


def test_recursive_values_keep_cycle_handling():
    value = [b"before"]
    value.append(value)
    value.append(b"after")
    assert digest(value) == digest(value, ConcatenatingHasher)


def test_custom_hash_functions_and_byte_subclass_names_are_preserved():
    class Custom:
        pass

    funcs = {Custom: lambda _: b"custom output", bytes: lambda _: b"ignored as before"}
    value = [Custom(), b"abc", NamedBytes(b"abc")]
    assert digest(value, hash_funcs=funcs) == digest(value, ConcatenatingHasher, funcs)
    assert digest(b"abc") != digest(NamedBytes(b"abc"))


def test_sequential_updates_and_mutable_inputs_still_use_current_contents():
    for cls in (_CacheFuncHasher, ConcatenatingHasher):
        value = bytearray(b"before")
        hasher = cls("data", None)
        first = _fast_hasher()
        hasher.update(first, value)
        value[:] = b"after"
        second = _fast_hasher()
        hasher.update(second, value)
        assert first.digest() != second.digest()
    first, second = _fast_hasher(), _fast_hasher()
    streamed, old = _CacheFuncHasher("data", None), ConcatenatingHasher("data", None)
    for value in (b"abc", b"abc", b"", b"def"):
        streamed.update(first, value)
        old.update(second, value)
    assert first.digest() == second.digest()


def test_hashing_large_bytes_does_not_allocate_a_second_payload():
    payload = b"x" * (1024 * 1024)
    tracemalloc.start()
    try:
        digest(payload)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < len(payload) // 8


@pytest.mark.parametrize(
    "array",
    [
        np.array(42),
        np.zeros((0, 4)),
        np.array([1, 2, 3], dtype=">i4"),
        np.array(["2026-01-01"], dtype="datetime64[D]"),
        np.array(["one", "two"]),
        np.array([b"a", b"b"]),
        np.array([(1, 2.0)], dtype=[("a", "i4"), ("b", "f8")]),
        np.arange(1000)[::-2],
        np.asfortranarray(np.arange(100).reshape(10, 10)),
        np.arange(500_000, dtype=np.float64),
        np.ndarray((500_000,), dtype="S0"),
        np.ndarray((500_000,), dtype="U0"),
    ],
)
def test_array_layouts_and_sampling_keep_existing_cache_keys(array):
    assert digest(array) == digest(array, ConcatenatingHasher)


def test_custom_array_hash_function_still_takes_precedence():
    funcs = {np.ndarray: lambda array: "custom"}
    first, second = np.arange(10), np.arange(20)
    assert digest(first, hash_funcs=funcs) == digest(second, hash_funcs=funcs)
    assert digest(first, hash_funcs=funcs) == digest(first, ConcatenatingHasher, funcs)


def test_hashing_contiguous_array_does_not_copy_its_data():
    array = np.arange(400_000, dtype=np.float64)
    tracemalloc.start()
    try:
        digest(array)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < array.nbytes // 8


@pytest.mark.parametrize(
    "value",
    [
        "",
        "été🎉",
        "a" * 65535,
        "b" * 65536,
        "é🎉" * 65537,
        [],
        (),
        [0, -128, 128, 2**512, -(2**512)],
        ("7", 7, "7"),
        ["abc", (1, True), (True, 1)],
        [False, "false"],
        [42.0],
        {"a": [1, 2]},
    ],
)
def test_cache_argument_encoding_matches_general_hasher(value):
    from blitnoi._caching import update_hash

    hasher = _fast_hasher()
    update_hash(value, hasher, "data")
    assert hasher.digest() == digest(value, ConcatenatingHasher)


def test_cache_arguments_fall_back_for_cycles_subclasses_and_custom_hashes():
    from blitnoi._caching import update_hash

    class Label(str):  # noqa: FURB189 (exercise exact-type dispatch)
        __slots__ = ()

    recursive = [42]
    recursive.append(recursive)
    for value, funcs in (
        (recursive, None),
        ([Label("hello")], None),
        ([1, "2"], {str: str.encode}),
        ("data", {str: len}),
    ):
        hasher = _fast_hasher()
        update_hash(value, hasher, "data", hash_funcs=funcs)
        assert hasher.digest() == digest(value, ConcatenatingHasher, funcs)


@pytest.mark.parametrize("dtype", ["bool", ">i4", "<f8", ">c16", "M8[ns]", "S7", ">U4"])
def test_sampling_strided_arrays_preserves_raw_bytes(monkeypatch, dtype):
    monkeypatch.setattr(_caching, "_NP_SIZE_LARGE", 1000)
    monkeypatch.setattr(_caching, "_NP_SAMPLE_SIZE", 333)
    monkeypatch.setattr(_caching, "_NP_SAMPLE_BLOCK_BYTES", 113)
    dtype = np.dtype(dtype)
    # Exercise the raw representation, including NaN payloads and byte order.
    raw = np.random.default_rng(53).integers(0, 256, 4096 * dtype.itemsize, dtype="u1")
    data = raw.view(dtype).reshape(64, 64)
    for view in (data.T, data[::-2, 1::2], np.broadcast_to(data[0], data.shape)):
        assert digest(view) == digest(view, ConcatenatingHasher)


@pytest.mark.parametrize("sampled", [False, True])
def test_strided_cache_keys_do_not_copy_the_input(sampled):
    side = 2000 if sampled else 600
    data = np.arange(side * side, dtype=np.float64).reshape(side, side).T
    tracemalloc.start()
    try:
        actual = digest(data)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert actual == digest(data, ConcatenatingHasher)
    assert peak < 512 * 1024
