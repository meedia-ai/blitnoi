# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The hashes the native module computes as Streamlit computes them."""

import hashlib
import os

from blitnoi import _blitnoi


def streamlits_dataset_name(data: bytes) -> str:
    # Streamlit 1.67's `calc_hash(data_bytes)`; 1.66 hashed `str(data_bytes)`.
    return hashlib.blake2b(data, digest_size=16).hexdigest()


def test_dataset_names_hash_the_bytes():
    samples = [
        b"",
        b"plain ascii",
        b"it's quoted",
        b'say "hi"',
        b"both ' and \"",
        b"tabs\tnew\nlines\rand\\slashes",
        bytes(range(256)),
        os.urandom(100_000),
        b"\x00" * 9000 + b"'",
    ]
    for data in samples:
        assert _blitnoi.dataset_name(data) == streamlits_dataset_name(data), data[:20]


def test_element_id_hashes_match_streamlits():
    identity = [("label", "Size"), ("min", "0"), ("emoji", "\U0001f600")]

    def streamlits(element_type, user_key, identity=tuple(identity)):
        hasher = hashlib.blake2b(digest_size=16)
        hasher.update(element_type.encode())
        if user_key:
            hasher.update(user_key.encode())
        for name, value in identity:
            hasher.update(name.encode())
            hasher.update(value.encode())
        return hasher.hexdigest()

    for user_key in (None, "", "key"):
        assert _blitnoi.element_id_hash("slider", user_key, identity) == streamlits(
            "slider", user_key
        )
    assert _blitnoi.element_id_hash("slider", None, []) == streamlits(
        "slider", None, []
    )


def test_binary_identity_preserves_python_repr_and_all_other_fields():
    for data in (bytes(range(256)), b"'", b'"', b"'\"", os.urandom(100_000)):
        for label in ("first", "second", "first"):
            for key in (None, "", "key"):
                fields = [("label", label), ("data", data), ("after", "end")]
                hasher = hashlib.blake2b(digest_size=16)
                hasher.update(b"dataframe")
                if key:
                    hasher.update(key.encode())
                for name, value in fields:
                    hasher.update(name.encode())
                    hasher.update(str(value).encode())
                assert (
                    _blitnoi.element_id_hash("dataframe", key, fields)
                    == hasher.hexdigest()
                )
