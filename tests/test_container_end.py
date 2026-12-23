# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The end of a container, a Blitnoï extension (docs/specs/speci_issue_10126.md):
`bn.ext.end()` sends empty elements to the places the last runs took after
the current one, so that the browser drops them at once rather than showing
them faded until the run ends."""

import asyncio
import sys
from pathlib import Path

import session_socket
import websockets as _websockets
from server_utils import free_port, server

import blitnoi as bn
from blitnoi import _container_end
from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg
from blitnoi.testing.v1 import AppTest

websockets = session_socket.websockets_module(_websockets)


def script(tmp_path: Path, source: str) -> str:
    path = tmp_path / "app.py"
    path.write_text(source, encoding="utf-8")
    return str(path)


def test_the_places_the_last_run_took_are_emptied(tmp_path):
    at = AppTest.from_file(
        script(
            tmp_path,
            "import blitnoi as st\n"
            "for i in range(st.session_state.get('n', 4)):\n"
            "    st.text(f'line {i}')\n"
            "st.ext.end()\n"
            "st.session_state.n = 1\n",
        )
    ).run()
    assert [text.value for text in at.text] == [f"line {i}" for i in range(4)]

    at.run()

    assert [text.value for text in at.text] == ["line 0"]
    # One text, and three empty elements where the others were (FR-1).
    assert len(at.main.children) == 4
    assert [child.type for child in list(at.main.children.values())[1:]] == [
        "empty"
    ] * 3


def test_the_first_run_has_nothing_to_end(tmp_path):
    at = AppTest.from_file(
        script(tmp_path, "import blitnoi as st\nst.text('a')\nst.ext.end()\n")
    ).run()

    assert len(at.main.children) == 1


def test_a_run_that_shows_more_ends_nothing(tmp_path):
    at = AppTest.from_file(
        script(
            tmp_path,
            "import blitnoi as st\n"
            "n = st.session_state.n = st.session_state.get('n', 0) + 1\n"
            "for i in range(n):\n"
            "    st.text(i)\n"
            "st.ext.end()\n",
        )
    ).run()
    at.run()

    assert len(at.main.children) == 2
    assert len(at.text) == 2


def test_a_container_is_ended_by_with_and_by_name(tmp_path):
    at = AppTest.from_file(
        script(
            tmp_path,
            "import blitnoi as st\n"
            "n = st.session_state.get('n', 3)\n"
            "box = st.container()\n"
            "with box:\n"
            "    for i in range(n):\n"
            "        st.text(f'box {i}')\n"
            "    st.ext.end()\n"
            "for i in range(n):\n"
            "    st.sidebar.text(f'side {i}')\n"
            "st.ext.end(st.sidebar)\n"
            "st.text('after')\n"
            "st.session_state.n = 1\n",
        )
    ).run()
    at.run()

    box = at.main.children[0]
    assert len(box.children) == 3
    assert [child.type for child in list(box.children.values())[1:]] == ["empty"] * 2
    assert len(at.sidebar.children) == 3
    # What the script writes after the end goes after the emptied places.
    assert at.main.children[1].value == "after"


def test_a_placeholder_holds_one_element_and_is_left_alone(tmp_path):
    at = AppTest.from_file(
        script(
            tmp_path,
            "import blitnoi as st\n"
            "slot = st.empty()\n"
            "slot.text('in the slot')\n"
            "st.ext.end(slot)\n",
        )
    ).run()
    at.run()

    assert [text.value for text in at.text] == ["in the slot"]


def test_end_takes_only_a_container(tmp_path):
    at = AppTest.from_file(
        script(tmp_path, "import blitnoi as st\nst.ext.end('main')\n")
    ).run()

    assert at.exception[0].message == (
        "bn.ext.end() ends a container, such as st.sidebar or what "
        "st.container() returns, not str."
    )


def test_outside_a_run_end_does_nothing():
    bn.ext.end()


def test_a_fragment_run_only_adds_to_the_count():
    class Context:
        def __init__(self) -> None:
            self.session_id = "s"
            self.container_counts = {(0, ()): 2}

    _container_end._counts["s"] = {(0, ()): 5, (1, ()): 3}
    try:
        _container_end.finish_run(Context(), complete=False)
        assert _container_end._counts["s"] == {(0, ()): 5, (1, ()): 3}
        _container_end.finish_run(Context(), complete=True)
        assert _container_end._counts["s"] == {(0, ()): 2}
    finally:
        _container_end.forget_session("s")
    assert "s" not in _container_end._counts


# Against a server: the empty elements go before the run ends (AC-1).

SLOW = """\
import time

import blitnoi as st

for i in range(st.session_state.get("n", 5)):
    st.text(f"line {i}")
st.ext.end()
st.session_state.n = 2
time.sleep(0.3)
st.text("done")
"""


async def runs(port: int) -> list[list[tuple[list[int], str]]]:
    """Two runs of a session: the deltas of each, as (path, type), in the
    order they came, up to the end of the run."""
    async with websockets.connect(
        f"ws://127.0.0.1:{port}/_stcore/stream",
        subprotocols=["streamlit"],
        origin=f"http://127.0.0.1:{port}",
    ) as socket:
        seen = []
        for _ in range(2):
            rerun = BackMsg()
            rerun.rerun_script.widget_states.SetInParent()
            await socket.send(rerun.SerializeToString())
            deltas = []
            while True:
                message = ForwardMsg()
                message.ParseFromString(await asyncio.wait_for(socket.recv(), 30))
                kind = message.WhichOneof("type")
                if (
                    kind == "delta"
                    and message.delta.WhichOneof("type") == "new_element"
                ):
                    deltas.append(
                        (
                            list(message.metadata.delta_path),
                            message.delta.new_element.WhichOneof("type"),
                        )
                    )
                elif kind == "script_finished":
                    break
            seen.append(deltas)
        return seen


def test_the_browser_gets_the_empty_elements_before_the_run_ends(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(SLOW, encoding="utf-8")
    port = free_port()
    command = [
        sys.executable, "-m", "blitnoi", "run", str(app),
        "--server.headless", "true",
        "--server.port", str(port),
        "--server.enableXsrfProtection", "false",
    ]  # fmt: skip
    with server(command, port):
        first, second = asyncio.run(runs(port))

    assert [kind for _, kind in first] == ["text"] * 6
    # Every place the first run took after the second line is emptied, the
    # one "done" took among them: "done" goes after them.
    assert second == [
        ([0, 0], "text"),
        ([0, 1], "text"),
        ([0, 2], "empty"),
        ([0, 3], "empty"),
        ([0, 4], "empty"),
        ([0, 5], "empty"),
        ([0, 6], "text"),
    ]
