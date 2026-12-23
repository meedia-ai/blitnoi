# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Image identities remain stable when hashing buffers and files directly."""

import hashlib
import io
import tracemalloc

import numpy as np
import pytest
from PIL import Image

from blitnoi.ext.image_annotator import _image_hash


def expected_array(image):
    return hashlib.sha256(
        f"{image.shape}{image.dtype}".encode() + image.tobytes()
    ).hexdigest()


@pytest.mark.parametrize(
    "image",
    [
        np.arange(120, dtype=np.uint8).reshape(5, 8, 3),
        np.arange(120, dtype=np.uint8).reshape(5, 8, 3)[:, ::-1],
        np.asfortranarray(np.arange(24).reshape(4, 6)),
        np.arange(24).reshape(4, 6).T,
        np.array(42),
        np.zeros((0, 4, 3), dtype=np.uint8),
        np.array(["2026-01-01"], dtype="datetime64[D]"),
        np.array([1, 2, 3], dtype=">i4"),
    ],
)
def test_numpy_hash_matches_original_c_order_encoding(image):
    assert _image_hash(image) == expected_array(image)


def test_numpy_subclasses_keep_their_tobytes_override():
    class Custom(np.ndarray):
        def tobytes(self, order="C"):
            return b"custom pixels"

    image = np.zeros((2, 3), dtype=np.uint8).view(Custom)
    assert _image_hash(image) == expected_array(image)


def test_array_duck_types_keep_their_tobytes_contract():
    class Custom:
        shape = (2, 3)
        dtype = "custom"

        def tobytes(self):
            return b"duck pixels"

    assert _image_hash(Custom()) == expected_array(Custom())


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "L", "P"])
def test_pil_hashes_keep_size_mode_and_pixels(mode):
    image = Image.new(mode, (4, 3))
    expected = f"{image.size}{image.mode}".encode() + image.tobytes()
    assert _image_hash(image) == hashlib.sha256(expected).hexdigest()


@pytest.mark.parametrize("size", [0, 7, 1024 * 1024, 1024 * 1024 + 17])
def test_file_hashes_include_every_byte_without_modifying_file(tmp_path, size):
    content = (bytes(range(256)) * ((size + 255) // 256))[:size]
    path = tmp_path / "image.bin"
    path.write_bytes(content)
    expected = hashlib.sha256(content).hexdigest()
    assert _image_hash(path) == expected
    assert _image_hash(str(path)) == expected
    assert path.read_bytes() == content


def test_urls_bytes_and_streams_preserve_existing_identity_and_position():
    for value in ("https://example.org/image.png", "//example.org/image.png"):
        assert _image_hash(value) == hashlib.sha256(value.encode()).hexdigest()
    for value in (b"pixels", bytearray(b"pixels"), io.BytesIO(b"pixels")):
        if isinstance(value, io.BytesIO):
            value.seek(3)
        assert _image_hash(value) == hashlib.sha256(b"pixels").hexdigest()
        if isinstance(value, io.BytesIO):
            assert value.tell() == 3
    assert _image_hash(None) == hashlib.sha256(b"None").hexdigest()


def test_contiguous_images_do_not_allocate_a_second_pixel_buffer():
    image = np.zeros((1024, 1024, 3), dtype=np.uint8)
    tracemalloc.start()
    try:
        _image_hash(image)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < image.nbytes // 8


def test_file_hashing_memory_is_bounded_by_chunk_size(tmp_path):
    path = tmp_path / "large.bin"
    path.write_bytes(b"x" * (8 * 1024 * 1024))
    tracemalloc.start()
    try:
        _image_hash(path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 2 * 1024 * 1024


@pytest.mark.parametrize("dtype", [">i2", "m8[ns]", "U4", "f8"])
def test_strided_image_identity_spans_multiple_buffers(dtype):
    data = np.arange(300_000).astype(dtype).reshape(500, 600)
    image = data.T[:, ::-1]
    tracemalloc.start()
    try:
        result = _image_hash(image)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result == expected_array(image)
    assert peak < image.nbytes // 2


@pytest.mark.parametrize(
    "mode", ["1", "P", "L", "LA", "RGB", "RGBA", "CMYK", "I;16", "I", "F"]
)
def test_large_pillow_image_hash_matches_packed_scanlines(mode):
    ramp = np.arange(379 * 387, dtype="uint8").reshape(379, 387)
    image = Image.fromarray(ramp).convert(mode)
    expected = hashlib.sha256(
        f"{image.size}{mode}".encode() + image.tobytes()
    ).hexdigest()
    assert _image_hash(image) == expected


def test_large_pillow_subclass_keeps_its_raw_representation():
    class Custom(Image.Image):
        def tobytes(self):  # pylint: disable=arguments-differ
            return b"custom pixels"

    image = Custom()
    image._size = (1000, 1000)
    expected = hashlib.sha256(
        f"{image.size}{image.mode}".encode() + b"custom pixels"
    ).hexdigest()
    assert _image_hash(image) == expected
