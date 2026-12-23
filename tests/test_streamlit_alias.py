# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`import streamlit` as Blitnoï under `blitnoi run`
(docs/specs/streamlit_imports.md): the finder, the option that turns it off,
the modules of Streamlit's that packages of components import, and a
component that renders and answers."""

import asyncio
import logging
import subprocess
import sys
from pathlib import Path

import pytest
from server_utils import free_port, server
from test_session_expiry import connect, run

from blitnoi import _config
from blitnoi.testing.v1 import AppTest

BLITNOI = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true"]


@pytest.fixture(autouse=True)
def config():
    yield
    _config._reset()


def python(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )


def test_the_finder_gives_blitnoi_for_streamlit_and_its_modules():
    result = python(
        "from blitnoi import _streamlit_alias\n"
        "assert _streamlit_alias.install()\n"
        "import blitnoi, streamlit, streamlit.components.v1 as components\n"
        "import blitnoi.components.v1\n"
        "assert streamlit is blitnoi\n"
        "assert components is blitnoi.components.v1\n"
        "from streamlit.runtime.metrics_util import gather_metrics\n"
        "from streamlit.elements.lib.form_utils import is_in_form\n"
        "from streamlit.delta_generator import DeltaGenerator\n"
        "from streamlit.config import get_config_options\n"
        "try:\n"
        "    import streamlit.runtime.app_session\n"
        "except ModuleNotFoundError as error:\n"
        "    print('missing', error.name)\n"
    )

    assert result.returncode == 0, result.stderr
    # What Blitnoï does not have is not found, under Streamlit's name.
    assert result.stdout.strip() == "missing streamlit.runtime.app_session"


def test_a_streamlit_imported_before_is_left_alone():
    pytest.importorskip("streamlit")
    result = python(
        "import streamlit\n"
        "from blitnoi import _streamlit_alias\n"
        "assert not _streamlit_alias.install()\n"
        "import blitnoi\n"
        "assert streamlit is not blitnoi\n"
    )

    assert result.returncode == 0, result.stderr


APP = """\
import streamlit as st

st.text(f"ext={hasattr(st, 'ext')}")
"""


def test_blitnoi_run_serves_a_script_that_imports_streamlit(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(APP, encoding="utf-8")
    port = free_port()
    command = [
        *BLITNOI,
        str(app),
        "--server.port",
        str(port),
        "--server.enableXsrfProtection",
        "false",
    ]

    async def visit():
        async with connect(port) as socket:
            return await run(socket)

    with server(command, port):
        _, texts, _ = asyncio.run(visit())

    # Blitnoï's own namespace is there: the script runs on Blitnoï.
    assert texts == ["ext=True"]


def test_without_the_alias_a_streamlit_script_is_refused(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(APP, encoding="utf-8")
    port = free_port()
    command = [
        *BLITNOI, str(app), "--server.port", str(port),
        "--server.enableXsrfProtection", "false",
        "--blitnoi.runner.streamlitAlias", "false",
    ]  # fmt: skip

    async def visit():
        async with connect(port) as socket:
            return await run(socket)

    with server(command, port):
        _, texts, _ = asyncio.run(visit())

    # The real Streamlit got the commands: the page shows nothing of them.
    assert texts == []


# The modules packages of components import.


def test_gather_metrics_gives_the_function_back():
    from blitnoi.runtime.metrics_util import gather_metrics

    def command():
        return 1

    assert gather_metrics("command", command) is command
    assert gather_metrics("command")(command) is command


def script(tmp_path: Path, source: str) -> str:
    path = tmp_path / "app.py"
    path.write_text(source, encoding="utf-8")
    return str(path)


def test_is_in_form_and_the_run_s_context(tmp_path):
    at = AppTest.from_file(
        script(
            tmp_path,
            "import blitnoi as st\n"
            "from blitnoi.elements.lib.form_utils import is_in_form\n"
            "from blitnoi.runtime.scriptrunner import get_script_run_ctx\n"
            "st.text(f'main={is_in_form(st.container())}')\n"
            "form = st.form('f')\n"
            "with form:\n"
            "    st.text(f'form={is_in_form(form)}')\n"
            "    st.form_submit_button('Go')\n"
            "ctx = get_script_run_ctx()\n"
            "st.text(f'session={bool(ctx.session_id)}')\n",
        )
    ).run()

    assert [text.value for text in at.text] == [
        "main=False",
        "form=True",
        "session=True",
    ]


def test_outside_a_run_there_is_no_context():
    from blitnoi.runtime.scriptrunner import add_script_run_ctx, get_script_run_ctx

    assert get_script_run_ctx() is None
    import threading

    thread = threading.Thread(target=lambda: None)
    assert add_script_run_ctx(thread) is thread


def test_a_deprecation_warning_is_logged(caplog):
    from blitnoi.deprecation_util import show_deprecation_warning

    with caplog.at_level(logging.WARNING, logger="streamlit"):
        show_deprecation_warning("old", show_in_browser=False, show_once=True)
        show_deprecation_warning("old", show_in_browser=False, show_once=True)

    assert [record.message for record in caplog.records] == ["old"]


def test_get_config_options_gives_values_and_defaults():
    from blitnoi.config import get_config_options

    _config._set_option("server.port", 9002, "flag")
    options = get_config_options()

    assert options["server.port"].value == 9002
    assert options["server.port"].default_val == 8501
    assert options["server.port"].where_defined == "flag"
    assert options["theme.base"].section == "theme"
    assert options["blitnoi.runner.streamlitAlias"].value is True


# A component of a package, in a browser.

sync_api = pytest.importorskip("playwright.sync_api")


def test_data_formats_are_streamlit_s():
    import numpy as np
    import pandas as pd

    theirs = pytest.importorskip("streamlit.dataframe_util")

    from blitnoi import dataframe_util as ours

    assert [f.name for f in ours.DataFormat] == [f.name for f in theirs.DataFormat]
    for data in (
        None,
        [],
        (),
        {},
        set(),
        np.zeros(2),
        np.zeros((2, 2)),
        pd.DataFrame({"a": [1]}),
        pd.Series([1]),
        [{"a": 1}],
        {"a": [1]},
    ):
        assert (
            ours.determine_data_format(data).name
            == theirs.determine_data_format(data).name
        )
    # What component packages turn their data into a frame with.
    for data in (
        pd.DataFrame({"a": [1, 2]}),
        pd.Series([1, 2], name="s"),
        [{"a": 1}, {"a": 2}],
        {"a": [1, 2]},
    ):
        pd.testing.assert_frame_equal(
            ours.convert_anything_to_pandas_df(data),
            theirs.convert_anything_to_pandas_df(data),
        )
    frame = pd.DataFrame({"a": [1]})
    assert ours.convert_anything_to_pandas_df(frame) is frame
    assert ours.convert_anything_to_pandas_df(frame, ensure_copy=True) is not frame


def test_a_component_of_a_package_renders_and_answers(tmp_path):
    pytest.importorskip("streamlit_option_menu")
    app = tmp_path / "app.py"
    app.write_text(
        "import streamlit as st\n"
        "from streamlit_option_menu import option_menu\n"
        "st.text(f\"selected={option_menu('Main', ['Home', 'Settings'], key='m')}\")\n",
        encoding="utf-8",
    )
    port = free_port()
    with (
        server([*BLITNOI, str(app), "--server.port", str(port)], port),
        sync_api.sync_playwright() as playwright,
    ):
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_text("selected=Home").wait_for()
        # The default selection can be visible before Chromium attaches
        # the component frame. Resolve it when the button is ready.
        page.frame_locator("iframe").get_by_text("Settings").click()
        page.get_by_text("selected=Settings").wait_for()
        browser.close()
