# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A widget whose large field arrives apart, under the session protocol, a
component of `st.components.v2`, a dataframe or a data editor: it stays
mounted when an element is inserted after it
(frontend/patches/0022-session-stable-slot-keys.patch).

The session protocol sends a field larger than `blitnoi.protocol.inlineBytes`
apart from its element, which shows first as a placeholder without an ID.
Its position's React key was computed again when its block was rebuilt, and
changed from the placeholder's to the widget's ID: React mounted the widget
again. A component showed its previous data until the new element arrived;
a dataframe scrolled back to its top, and a data editor too, so that the
next edit at the same place of the screen changed another row."""

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

COMPONENT = '''
import blitnoi as bn

JS = """
let mounts = 0;
export default function (component) {
  const root = component.parentElement;
  if (!root.__mounted) {
    root.__mounted = ++mounts;
    const button = document.createElement("button");
    button.textContent = "Add";
    root.append(button);
  }
  const data = component.data || {};
  root.querySelector("button").onclick = () =>
    component.setStateValue("count", (data.count || 0) + 1);
  window.__calls = window.__calls || [];
  window.__calls.push([root.__mounted, data.count || 0]);
}
""" + "/*" + "x" * 40_000 + "*/"
counter = bn.components.v2.component("blitnoi_remount_probe", js=JS)
count = (bn.session_state.get("probe") or {}).get("count", 0)
counter(key="probe", data={"count": count}, on_count_change=lambda: None)
for n in range(count):
    bn.text(f"inserted {n}")
bn.text(f"count={count}")
'''

DATAFRAME = """
import numpy as np
import pandas as pd
import blitnoi as bn

rows = np.arange(3000)
frame = pd.DataFrame({"a": rows, "b": rows * 0.5, "c": rows % 7})
state = bn.dataframe(
    frame, on_select="rerun", selection_mode="multi-row", key="table", height=300
)
for row in state.selection.rows:
    bn.text(f"selected {row}")
bn.text(f"rows={state.selection.rows}")
"""


EDITOR = """
import numpy as np
import pandas as pd
import blitnoi as bn

rows = np.arange(3000)
frame = pd.DataFrame({"a": rows, "b": rows * 0.5, "c": rows % 7})
bn.data_editor(frame, key="editor", hide_index=True, height=300)
changes = bn.session_state.editor["edited_rows"]
for row in sorted(changes):
    bn.text(f"edited {row}")
bn.text(f"edited={sorted(changes)}")
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def open_app(tmp_path):
    """Opens a page of an app under the session protocol, once `ready`
    shows."""
    processes = []

    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no browser: {error}")

        def open_app(script, ready):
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
            page = browser.new_page(viewport={"width": 1200, "height": 900})
            page.goto(f"http://127.0.0.1:{port}/")
            page.get_by_text(ready, exact=True).wait_for()
            return page

        try:
            yield open_app
        finally:
            browser.close()
            for process in processes:
                process.terminate()
                process.wait(timeout=10)


def test_a_component_stays_mounted_when_an_element_is_inserted_after_it(open_app):
    page = open_app(COMPONENT, "count=0")
    for count in (1, 2, 3):
        page.get_by_role("button", name="Add").click()
        page.get_by_text(f"count={count}").wait_for()
        page.wait_for_function(f"() => window.__calls.at(-1)[1] === {count}")
    calls = page.evaluate("() => window.__calls")
    # One mount, and the data of each run in order: no mount again, and no
    # earlier run's data once a later one was shown.
    assert {mount for mount, _ in calls} == {1}, calls
    counts = [count for _, count in calls]
    assert counts == sorted(counts), calls


def test_a_dataframe_keeps_its_scroll_when_a_selection_inserts_elements(open_app):
    page = open_app(DATAFRAME, "rows=[]")
    canvas = page.get_by_test_id("data-grid-canvas")
    canvas.wait_for()
    page.wait_for_timeout(300)
    box = canvas.bounding_box()
    page.mouse.move(box["x"] + 200, box["y"] + 150)
    page.mouse.wheel(0, 1400)
    scroll = "() => document.querySelector('.dvn-scroller').scrollTop"
    page.wait_for_function(f"() => ({scroll})() > 1000")
    before = page.evaluate(scroll)
    # The third row in view: well below the first rows.
    page.mouse.click(box["x"] + 15, box["y"] + 53 + 35 * 2)
    page.get_by_text("selected", exact=False).first.wait_for()
    page.wait_for_timeout(500)
    assert page.evaluate(scroll) == before
    assert page.get_by_text("rows=[", exact=False).inner_text() != "rows=[]"


def test_a_data_editor_edits_the_rows_in_view_after_an_edit(open_app):
    page = open_app(EDITOR, "edited=[]")
    canvas = page.get_by_test_id("data-grid-canvas")
    canvas.wait_for()
    page.wait_for_timeout(300)
    box = canvas.bounding_box()
    page.mouse.move(box["x"] + 200, box["y"] + 150)
    page.mouse.wheel(0, 1400)
    scroll = "() => document.querySelector('.dvn-scroller').scrollTop"
    page.wait_for_function(f"() => ({scroll})() > 1000")
    for count, row in ((1, 1), (2, 3)):
        page.mouse.dblclick(box["x"] + 40, box["y"] + 53 + 35 * row)
        field = page.locator(".gdg-input")
        field.fill("-1")
        field.press("Enter")
        page.get_by_text("edited ", exact=False).nth(count - 1).wait_for()
        page.wait_for_timeout(300)
    edited = page.get_by_text("edited=", exact=False).inner_text()
    rows = [int(row) for row in edited.removeprefix("edited=").strip("[]").split(",")]
    # Both rows were in view, far below the first rows, two apart.
    assert len(rows) == 2, edited
    assert rows[0] > 30, edited
    assert rows[1] - rows[0] == 2, edited
