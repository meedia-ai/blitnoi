# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Focus on a widget in a browser, on the patched bundle
(docs/specs/speci_issue_3899.md, AC 1 to 4): the keyboard focus goes to the
widget that asked for it as it appears, and stays where the viewer put it
across a rerun."""

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

ACTIVE = (
    "() => document.activeElement && document.activeElement.getAttribute('aria-label')"
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")
        yield browser
        browser.close()


@pytest.fixture
def open_app(browser, tmp_path):
    processes, pages = [], []

    def open_app(script):
        app = tmp_path / "app.py"
        app.write_text(script, encoding="utf-8")
        port = free_port()
        processes.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "blitnoi",
                    "run",
                    str(app),
                    "--server.headless",
                    "true",
                    "--server.port",
                    str(port),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=dict(os.environ),
            )
        )
        deadline = time.monotonic() + 30
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        pages.append(page)
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_text("end").wait_for()
        return page

    yield open_app
    for page in pages:
        page.close()
    for process in processes:
        process.terminate()
        process.wait(timeout=10)


def active_label(page, expected: str) -> None:
    page.wait_for_function(f"{ACTIVE.replace('() =>', '() => (')}) === {expected!r}")


def test_the_widget_that_asks_takes_focus_when_the_page_loads(open_app):
    page = open_app(
        "import blitnoi as bn\n"
        "bn.text_input('first')\n"
        "bn.text_input('q', focus=True)\n"
        "bn.text('end')\n"
    )

    active_label(page, "q")


def test_a_rerun_leaves_the_focus_where_the_viewer_put_it(open_app):
    page = open_app(
        "import blitnoi as bn\n"
        "bn.text_input('q', focus=True)\n"
        "r = bn.text_input('r')\n"
        "bn.text(f'r={r}')\n"
        "bn.text('end')\n"
    )
    active_label(page, "q")

    second = page.get_by_label("r")
    second.click()
    second.fill("hi")
    second.press("Enter")
    page.get_by_text("r=hi").wait_for()

    time.sleep(0.5)
    assert page.evaluate(ACTIVE) == "r"


def test_a_widget_without_focus_leaves_the_focus_alone(open_app):
    page = open_app("import blitnoi as bn\nbn.text_input('q')\nbn.text('end')\n")

    time.sleep(1)
    assert page.evaluate(ACTIVE) is None


@pytest.mark.parametrize(
    ("command", "container"),
    [
        ("bn.selectbox('s', ['a', 'b'], focus=True)", "stSelectbox"),
        ("bn.radio('rd', ['a', 'b'], focus=True)", "stRadio"),
        ("bn.number_input('n', focus=True)", "stNumberInput"),
        ("bn.button('go', focus=True)", "stButton"),
    ],
)
def test_the_first_control_of_a_widget_takes_focus(open_app, command, container):
    page = open_app(f"import blitnoi as bn\n{command}\nbn.text('end')\n")

    page.wait_for_function(
        "container => document.activeElement && "
        'document.activeElement.closest(`[data-testid="${container}"]`) !== null',
        arg=container,
    )


def test_a_field_of_a_dialog_takes_focus_when_it_opens(open_app):
    page = open_app(
        "import blitnoi as bn\n"
        "@bn.dialog('Ask')\n"
        "def ask():\n"
        "    bn.text_input('in dialog', focus=True)\n"
        "if bn.button('open'):\n"
        "    ask()\n"
        "bn.text('end')\n"
    )

    page.get_by_role("button", name="open").click()
    active_label(page, "in dialog")
