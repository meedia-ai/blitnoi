# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Custom-component buffers stay alive across delta copies and serialization."""

import gc
import pickle
import sys

import pytest

from blitnoi import _blitnoi
from blitnoi.proto.Delta_pb2 import Delta


def component(special_args):
    return _blitnoi.component_instance(
        id="id",
        component_name="test.component",
        url="http://localhost:3001",
        form_id="form",
        json_args='{"label": "value"}',
        special_args=special_args,
        tab_index=0,
    )


def decode(delta):
    return Delta.FromString(delta.__reduce__()[1][0]).new_element.component_instance


@pytest.mark.parametrize("arrow", [False, True])
def test_component_buffers_are_shared_and_released_after_last_copy(arrow):
    payloads = [bytes([i]) * 4096 for i in range(4)]
    references = [sys.getrefcount(value) for value in payloads]
    args = (
        [("value", None, (*payloads[:3], ("uuid", "caption", "css", payloads[3])))]
        if arrow
        else [("value", payloads[0], None)]
    )
    delta = component(args)
    del args
    assert [sys.getrefcount(value) for value in payloads] == [
        count + int(arrow or i == 0) for i, count in enumerate(references)
    ]
    copied = delta.copy()
    expected = decode(delta)
    del delta
    gc.collect()
    assert decode(copied) == expected
    assert [sys.getrefcount(value) for value in payloads] == [
        count + int(arrow or i == 0) for i, count in enumerate(references)
    ]
    restored = pickle.loads(pickle.dumps(copied))
    assert decode(restored) == expected
    if arrow:
        table = expected.special_args[0].arrow_dataframe.data
        assert [
            table.data,
            table.index,
            table.columns,
            table.styler.display_values,
        ] == payloads
        assert (table.styler.uuid, table.styler.caption, table.styler.styles) == (
            "uuid",
            "caption",
            "css",
        )
    else:
        assert expected.special_args[0].bytes == payloads[0]
    del copied
    gc.collect()
    assert [sys.getrefcount(value) for value in payloads] == references
    del payloads
    gc.collect()
    assert decode(restored) == expected


def test_component_delta_keeps_buffers_after_python_releases_them():
    delta = component(
        [
            ("binary", bytes(range(256)) * 128, None),
            (
                "table",
                None,
                (b"data", b"index", b"columns", ("uuid", "", "", b"display")),
            ),
        ]
    )
    gc.collect()
    value = decode(delta)
    assert value.special_args[0].bytes == bytes(range(256)) * 128
    assert (
        value.special_args[1].arrow_dataframe.data.styler.display_values == b"display"
    )


def test_component_wire_format_preserves_empty_values_order_and_metadata():
    result = decode(
        component(
            [
                ("duplicate", b"", None),
                ("duplicate", None, (b"", b"", b"", None)),
                ("absent", None, None),
                ("precedence", b"binary", (b"ignored", b"", b"", None)),
            ]
        )
    )
    expected = Delta().new_element.component_instance
    expected.id = "id"
    expected.component_name = "test.component"
    expected.url = "http://localhost:3001"
    expected.form_id = "form"
    expected.json_args = '{"label": "value"}'
    expected.tab_index = 0
    expected.special_args.add(key="duplicate", bytes=b"")
    expected.special_args.add(key="duplicate").arrow_dataframe.data.SetInParent()
    expected.special_args.add(key="absent")
    expected.special_args.add(key="precedence", bytes=b"binary")
    assert result == expected


def bidi(data):
    return _blitnoi.bidi_component(
        id="v2",
        component_name="test.v2",
        js_content="console.log(1)",
        js_source_path="",
        html_content="<div></div>",
        css_content="",
        css_source_path="",
        form_id="form",
        isolate_styles=True,
        data=data,
        width="stretch",
        height="content",
    )


def decode_bidi(delta):
    return Delta.FromString(delta.__reduce__()[1][0]).new_element.bidi_component


@pytest.mark.parametrize("kind", ["bytes", "arrow_data", "mixed"])
def test_v2_buffer_variants_share_ownership_and_survive_cached_copies(kind):
    payload = bytes(range(256)) * 128
    references = sys.getrefcount(payload)
    if kind == "bytes":
        data = payload
    elif kind == "arrow_data":
        data = (payload, True)
    else:
        data = ('{"table": "ref"}', [("ref", payload)])
    delta = bidi(data)
    del data
    assert sys.getrefcount(payload) == references + 1
    copied = delta.copy()
    del delta
    gc.collect()
    assert sys.getrefcount(payload) == references + 1
    expected = decode_bidi(copied)
    assert expected.WhichOneof("data") == kind
    if kind == "bytes":
        actual = expected.bytes
    elif kind == "arrow_data":
        actual = expected.arrow_data.data
    else:
        assert expected.mixed.json == '{"table": "ref"}'
        actual = expected.mixed.arrow_blobs["ref"].data
    assert actual == payload
    restored = pickle.loads(pickle.dumps(copied))
    assert decode_bidi(restored) == expected
    del copied
    gc.collect()
    assert sys.getrefcount(payload) == references
    del payload
    gc.collect()
    assert decode_bidi(restored) == expected


@pytest.mark.parametrize(
    ("data", "kind"), [(None, None), (b"", "bytes"), ("", "json"), ('{"n": 1}', "json")]
)
def test_v2_data_variant_and_metadata_survive_serialization(data, kind):
    result = decode_bidi(bidi(data))
    assert result.WhichOneof("data") == kind
    if kind is not None:
        assert getattr(result, kind) == data
    assert result.id == "v2"
    assert result.component_name == "test.v2"
    assert result.js_content == "console.log(1)"
    assert result.html_content == "<div></div>"
    assert result.form_id == "form"
    assert result.isolate_styles
