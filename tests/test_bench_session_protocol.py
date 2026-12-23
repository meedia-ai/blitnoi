# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The benchmarks' simulated users of the session protocol (bench/protocol.py)
build the frames the server reads and read the elements the server sends
(docs/specs/session_protocol.md), through the Python bindings of
`blitnoi.proto.Session_pb2` that scripts/generate-python-proto.py makes."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
protocol = pytest.importorskip("protocol")

from streamlit.proto.Element_pb2 import Element  # noqa: E402
from streamlit.proto.Slider_pb2 import Slider  # noqa: E402
from streamlit.proto.WidgetStates_pb2 import WidgetState  # noqa: E402

from blitnoi.proto import Session_pb2 as session  # noqa: E402


def test_hello_offers_the_frontend_s_version_capabilities_and_limits():
    frame = session.ClientFrame.FromString(protocol.session_hello())
    assert frame.connection_generation == 0
    assert list(frame.hello.versions) == [1]
    assert set(frame.hello.capabilities) == set(protocol.SESSION_CAPABILITIES)
    assert frame.hello.limits.credit_bytes == 256 * 1024
    assert frame.hello.limits.frame_bytes == 64 * 1024
    assert len(frame.hello.tab_id) == 32
    assert (
        frame.hello.tab_id
        != session.ClientFrame.FromString(protocol.session_hello()).hello.tab_id
    )


def test_a_command_carries_the_widget_values_as_a_rerun():
    state = WidgetState(id="$$ID-slider")
    state.double_array_value.data.append(42.0)
    frame = session.ClientFrame.FromString(
        protocol.session_command(7, "client-1", 3, [state])
    )
    assert frame.connection_generation == 7
    assert frame.command.client_instance_id == "client-1"
    assert frame.command.seq == 3
    widgets = frame.command.rerun.widget_states.widgets
    assert len(widgets) == 1
    assert widgets[0].id == "$$ID-slider"
    assert list(widgets[0].double_array_value.data) == [42.0]


def test_acks_name_the_applied_revision_and_the_handled_cursors():
    revision = session.Revision(epoch="epoch", version=12)
    frame = session.ClientFrame.FromString(protocol.session_ack(2, revision, 5, 9))
    assert frame.connection_generation == 2
    assert (frame.ack.applied.epoch, frame.ack.applied.version) == ("epoch", 12)
    assert (frame.ack.handled_effect, frame.ack.handled_outcome) == (5, 9)


def test_elements_are_read_from_inserted_and_replaced_nodes_until_the_run_ends():
    slider = Element()
    slider.slider.id = "$$ID-s"
    slider.slider.type = Slider.SLIDER
    slider.slider.data_type = Slider.INT
    slider.slider.default.append(3)
    slider.slider.min = 0
    slider.slider.max = 10
    text = Element()
    text.text.body = "hello"
    update = session.Update()
    update.revision.epoch = "epoch"
    update.revision.version = 4
    inserted = update.operations.add().insert
    inserted.key = 1
    inserted.content.kind = session.Content.ELEMENT
    inserted.content.data = slider.SerializeToString()
    replaced = update.operations.add().replace
    replaced.key = 2
    replaced.content.kind = session.Content.ELEMENT
    replaced.content.data = text.SerializeToString()
    # A body sent by reference, and a block, are not elements a user moves.
    referenced = update.operations.add().insert
    referenced.key = 3
    referenced.content.kind = session.Content.ELEMENT
    referenced.content.payloads.add().hash = "0" * 64
    block = update.operations.add().insert
    block.key = 4
    block.content.kind = session.Content.BLOCK
    update.operations.add().keep.keys.append(5)
    assert not protocol.session_frame_ended_run(update)
    elements = protocol.session_elements(update)
    assert [e.WhichOneof("type") for e in elements] == ["slider", "text"]
    assert protocol.first_slider(elements).id == "$$ID-s"
    assert [w.kind for w in protocol.widgets_of(elements)] == ["slider"]
    update.operations.add().run_finished.SetInParent()
    assert protocol.session_frame_ended_run(update)


def test_referenced_payloads_are_fetched_once_with_the_session_s_credentials():
    payloads = protocol.Payloads("https://bench.example/hello")
    welcome = session.Welcome(session_id="s", ticket="t")
    payloads.authorize(welcome, "tab")
    assert payloads.headers == {
        "x-blitnoi-session": "s",
        "x-blitnoi-ticket": "t",
        "x-blitnoi-tab": "tab",
    }
    first = session.PayloadReference(hash="a" * 64, url="_blitnoi/blob/e/" + "a" * 64)
    second = session.PayloadReference(hash="b" * 64, url="_blitnoi/blob/e/" + "b" * 64)
    assert payloads.new([first, second]) == [first, second]
    # The browser's cache keeps them by content hash.
    assert payloads.new([first]) == []
    assert (
        payloads.url(first) == "https://bench.example/hello/_blitnoi/blob/e/" + "a" * 64
    )


def test_the_payloads_of_inserted_and_replaced_nodes_are_found():
    update = session.Update()
    inserted = update.operations.add().insert
    inserted.content.payloads.add(hash="a" * 64)
    replaced = update.operations.add().replace
    replaced.content.payloads.add(hash="b" * 64)
    update.operations.add().run_finished.SetInParent()
    hashes = [
        r.hash for r in protocol.payload_references(protocol.update_nodes(update))
    ]
    assert hashes == ["a" * 64, "b" * 64]
