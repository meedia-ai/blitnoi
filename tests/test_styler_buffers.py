# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Native styled tables retain immutable Python buffers through cache copies."""

import gc
import pickle
import sys

import pandas as pd
import pytest

from blitnoi import _blitnoi
from blitnoi._dataframe_util import to_arrow_bytes
from blitnoi.proto.Delta_pb2 import Delta
from blitnoi.testing.v1 import AppTest


def native_table(display_values, uuid="style"):
    return _blitnoi.table(
        b"",
        styler_uuid=uuid,
        styler_caption="caption",
        styler_styles="css",
        styler_display_values=display_values,
        border_mode=0,
        hide_index=False,
        hide_header=False,
        width="stretch",
        height="content",
    )


def decode(delta):
    return Delta.FromString(delta.__reduce__()[1][0]).new_element.table.arrow_data


def test_styled_table_and_cache_copy_share_and_release_python_buffer():
    payload = to_arrow_bytes(pd.DataFrame({"text": ["one", "two"]}))
    references = sys.getrefcount(payload)
    delta = native_table(payload)
    assert sys.getrefcount(payload) == references + 1
    cached = delta.copy()
    del delta
    gc.collect()
    assert sys.getrefcount(payload) == references + 1
    style = decode(cached).styler
    assert style.display_values == payload
    assert (style.uuid, style.caption, style.styles) == ("style", "caption", "css")
    restored = pickle.loads(pickle.dumps(cached))
    assert decode(restored) == decode(cached)
    del cached
    gc.collect()
    assert sys.getrefcount(payload) == references
    assert decode(restored).styler.display_values == payload


def test_styled_table_outlives_callers_buffer():
    payload = bytes(range(256)) * 256
    delta = native_table(payload)
    del payload
    gc.collect()
    assert decode(delta).styler.display_values == bytes(range(256)) * 256


@pytest.mark.parametrize("payload", [None, b""])
def test_missing_display_values_are_empty(payload):
    assert decode(native_table(payload)).styler.display_values == b""


def test_absent_styler_does_not_retain_display_buffer():
    payload = bytes(range(256))
    references = sys.getrefcount(payload)
    delta = native_table(payload, uuid=None)
    assert sys.getrefcount(payload) == references
    assert not decode(delta).HasField("styler")


def test_styled_dataframes_and_tables_survive_cached_replay():
    at = AppTest.from_string("""
import blitnoi as st
import pandas as pd

@st.cache_data
def show():
    styled = pd.DataFrame({"n": [1.25, 2.5]}).style.format("{:.1f}")
    st.table(styled)
    st.dataframe(styled)

show()
""").run()
    assert not at.exception
    first = [
        at.table[0].proto.arrow_data.styler,
        at.dataframe[0].proto.arrow_data.styler,
    ]
    at.run()
    assert not at.exception
    assert first == [
        at.table[0].proto.arrow_data.styler,
        at.dataframe[0].proto.arrow_data.styler,
    ]
    assert all(style.display_values for style in first)
