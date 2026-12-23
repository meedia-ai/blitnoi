# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The page names Blitnoï where Streamlit names itself
(docs/specs/extensions_policy.md, P-4), while scripts keep Streamlit's API,
messages included. The parity tests compare the rest with Streamlit, held to
the same rule (compat/blitnoized_streamlit.py)."""

import asyncio
import sys
import urllib.request
from pathlib import Path

import pytest
import session_socket
from server_utils import free_port, server

from blitnoi import _blitnoi, _blitnoi_fields
from blitnoi._branding import blitnoized
from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg
from blitnoi.testing.v1 import AppTest

websockets = session_socket.websockets_module(pytest.importorskip("websockets"))

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    ("streamlit", "blitnoi"),
    [
        ("Streamlit cannot infer a title.", "Blitnoï cannot infer a title."),
        ("tell Streamlit not to hash", "tell Blitnoï not to hash"),
        ("Streamlit's default colors", "Blitnoï's default colors"),
        ("Streamlit’s embed functionality", "Blitnoï’s embed functionality"),
        ("so Streamlit could not reserve", "so Blitnoï could not reserve"),
        # What Streamlit's company provides keeps its name.
        (
            "the app settings on Streamlit Cloud?",
            "the app settings on Streamlit Cloud?",
        ),
        ("on Streamlit Community Cloud", "on Streamlit Community Cloud"),
        ("see the Streamlit PDF documentation", "see the Streamlit PDF documentation"),
        ("a Streamlit bug, please", "a Streamlit bug, please"),
        # Names, imports and links are not the framework's name.
        ("StreamlitAPIException", "StreamlitAPIException"),
        ("`import streamlit as st`", "`import streamlit as st`"),
        ("https://docs.streamlit.io/", "https://docs.streamlit.io/"),
        # The commands to run, and the extras to install, are Blitnoï's.
        (
            "e.g. streamlit run script.py --server.port",
            "e.g. blitnoi run script.py --server.port",
        ),
        ("`python -m streamlit run app.py`", "`python -m blitnoi run app.py`"),
        ("run `streamlit cache clear`", "run `blitnoi cache clear`"),
        ("as `streamlit config show` prints", "as `blitnoi config show` prints"),
        ("`pip install streamlit[pdf]`", "`pip install blitnoi[pdf]`"),
        (
            "Install it via `pip install streamlit[auth]`.",
            "Install it via `pip install blitnoi[auth]`.",
        ),
        ("pip install streamlit[charts]", "pip install blitnoi[charts]"),
        # What Blitnoï's command line or package lack keeps Streamlit's name.
        ("pip install streamlit[snowflake]", "pip install streamlit[snowflake]"),
        ("`pip install streamlit-pdf`", "`pip install streamlit-pdf`"),
        ("streamlit runtime", "streamlit runtime"),
    ],
)
def test_the_rule_names_blitnoi_where_streamlit_names_the_framework(streamlit, blitnoi):
    assert blitnoized(streamlit) == blitnoi


def test_the_page_names_blitnoi_and_the_script_reads_streamlit_s_message():
    def app():
        import blitnoi as st

        try:
            st.page_link("https://example.com")
        except Exception as error:  # noqa: BLE001
            st.exception(error)
            st.text(str(error))
        st.exception(ValueError("Streamlit, as the script wrote it"))

    at = AppTest.from_function(app).run()

    shown, own = at.exception
    assert shown.message == (
        "The `label` parameter is required. Blitnoï cannot infer a label for an "
        "external URL."
    )
    assert at.text[0].value == (
        "The `label` parameter is required. Streamlit cannot infer a label for an "
        "external URL."
    )
    assert own.message == "Streamlit, as the script wrote it"


def test_the_page_tells_to_run_blitnoi_and_the_script_reads_streamlit_s_command():
    def app():
        import blitnoi as st

        try:
            st.set_option("server.port", 8502)
        except Exception as error:  # noqa: BLE001
            st.exception(error)
            st.text(str(error))

    at = AppTest.from_function(app).run()

    assert "e.g. blitnoi run script.py --server.port" in at.exception[0].message
    assert "e.g. streamlit run script.py --server.port" in at.text[0].value


def test_the_page_is_titled_blitnoi_with_its_icon_and_its_session_tells_blitnoi_s_version(
    tmp_path,
):
    app = tmp_path / "app.py"
    app.write_text("import blitnoi as st\nst.text('x')\n", encoding="utf-8")
    port = free_port()
    command = [sys.executable, "-m", "blitnoi", "run", str(app)]

    async def environment():
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            while True:
                message = ForwardMsg.FromString(await ws.recv())
                if message.WhichOneof("type") == "new_session":
                    return message.new_session.initialize.environment_info

    with server(
        [*command, "--server.headless", "true", "--server.port", str(port)], port
    ):
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as response:
            page = response.read().decode()
        favicon = f"http://127.0.0.1:{port}/favicon.png"
        with urllib.request.urlopen(favicon) as response:
            icon = response.read()
        info = asyncio.run(environment())

    assert "<title>Blitnoï</title>" in page
    # The favicon the page links is Blitnoï's icon (scripts/render-icons.py).
    assert 'href="./favicon.png"' in page
    assert icon == (ROOT / "frontend" / "favicon.png").read_bytes()
    # Streamlit's API version stays where Streamlit sends it; the page shows
    # Blitnoï's, from its own field.
    assert info.streamlit_version == "1.69.0"
    assert _blitnoi_fields.string(info, 1009) == _blitnoi.__version__
