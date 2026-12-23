# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Forms with rules in a browser, on the patched bundle
(docs/specs/speci_issue_7165.md): a form with `clear_on_submit=True` keeps
what was typed when a submission is refused, and is cleared once one is
accepted (FR-17, AC-5); a required field is marked (FR-15, AC-17); and the
fields in error are marked invalid, point to their message and get focus
(option B, AC-20); a `skip_validation` button submits past Streamlit's
`required`, which the browser checks (FR-4, §11)."""

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")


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
        page.get_by_text("end", exact=True).wait_for()
        return page

    yield open_app
    for page in pages:
        page.close()
    for process in processes:
        process.terminate()
        process.wait(timeout=10)


CLEARING = """
import blitnoi as bn

with bn.form("f", clear_on_submit=True):
    # Blitnoï's `required`, which the server checks: the one of the text,
    # number, date and time inputs, the text area and the selectbox is
    # Streamlit's since 1.65 or 1.67, checked in the browser.
    agree = bn.checkbox("I agree", required=True)
    comment = bn.text_input("Comment")
    sent = bn.form_submit_button("Send")
bn.text(f"sent={sent} agree={agree} comment={comment}")
bn.text("end")
"""


def submit(page, text):
    page.get_by_role("button", name="Send").click()
    page.get_by_text(text, exact=True).wait_for()


def test_a_form_with_rules_is_cleared_only_once_accepted(open_app):
    page = open_app(CLEARING)
    agree = page.get_by_text("I agree")
    comment = page.get_by_label("Comment")

    comment.fill("Hello")
    submit(page, "sent=False agree=False comment=Hello")
    # Refused: nothing is cleared.
    page.get_by_text("This field is required.").wait_for()
    assert comment.input_value() == "Hello"

    agree.click()
    submit(page, "sent=True agree=True comment=Hello")
    # Accepted: the run saw the values, then the form was cleared.
    page.wait_for_function(
        "() => [...document.querySelectorAll('input[type=text], textarea')]"
        ".every(i => i.value === '')"
        " && !document.querySelector('input[type=checkbox]').checked"
    )
    assert page.get_by_text("This field is required.").count() == 0

    # No value of the last submission is left behind: the empty fields are
    # what goes.
    submit(page, "sent=False agree=False comment=")


def test_a_form_without_rules_is_cleared_by_the_browser(open_app):
    page = open_app(CLEARING.replace(", required=True", ""))

    page.get_by_label("Comment").fill("Hello")
    submit(page, "sent=True agree=False comment=Hello")

    assert page.get_by_label("Comment").input_value() == ""


def test_an_accepted_submission_clears_the_files_too(open_app, tmp_path):
    upload = tmp_path / "notes.txt"
    upload.write_text("hello", encoding="utf-8")
    page = open_app(
        """
import blitnoi as bn

with bn.form("f", clear_on_submit=True):
    agree = bn.checkbox("I agree", required=True)
    files = bn.file_uploader("Notes", accept_multiple_files=True)
    sent = bn.form_submit_button("Send")
bn.text(f"sent={sent} files={[f.name for f in files]}")
bn.text("end")
"""
    )

    page.locator('input[type="file"]').set_input_files(str(upload))
    page.get_by_text("notes.txt").first.wait_for()
    submit(page, "sent=False files=['notes.txt']")
    # Refused: the file stays.
    assert page.locator('[data-testid="stFileChip"]').count() == 1

    page.get_by_text("I agree").click()
    submit(page, "sent=True files=['notes.txt']")
    page.locator('[data-testid="stFileChip"]').first.wait_for(state="detached")


MARKED = """
import blitnoi as bn

with bn.form("f"):
    bn.text_input("Name", required=True)
    bn.text_input("Comment")
    bn.form_submit_button("Send")
bn.text("end")
"""


def test_a_required_field_is_marked_with_a_red_asterisk(open_app):
    # Blitnoï's `required`; st.text_input's is Streamlit's since 1.65.
    page = open_app(
        MARKED.replace('bn.text_input("Name"', 'bn.multiselect("Name", ["a", "b"]')
    )

    labels = page.locator('[data-testid="stWidgetLabel"]')
    labels.first.wait_for()
    assert [" ".join(text.split()) for text in labels.all_inner_texts()] == [
        "Name *",
        "Comment",
    ]
    star = labels.first.get_by_text("*", exact=True)
    color = star.evaluate("node => getComputedStyle(node).color")
    red, green, blue = (int(part) for part in color[4:-1].split(",")[:3])
    assert red > 150
    assert green < 100
    assert blue < 100
    # The field is named by its label, and marked required: no markup in
    # what a screen reader says.
    name = page.get_by_role("combobox", name="Name", exact=True)
    assert name.get_attribute("aria-required") == "true"
    assert page.get_by_label("Comment").get_attribute("aria-required") is None


def test_a_blank_required_text_is_refused_in_the_browser(open_app):
    """Streamlit's own `required` since 1.65, which the patch leaves alone."""
    page = open_app(
        MARKED.replace(
            'bn.text("end")',
            'bn.session_state.runs = bn.session_state.get("runs", 0) + 1\n'
            'bn.text(f"runs={bn.session_state.runs}")\nbn.text("end")',
        )
    )
    page.get_by_text("runs=1", exact=True).wait_for()
    name = page.get_by_role("textbox", name="Name", exact=True)

    name.fill("   ")
    page.get_by_role("button", name="Send").click()

    # Streamlit's own error display, in the field; nothing reached the server.
    page.get_by_test_id("stTextInputErrorIcon").wait_for()
    assert name.get_attribute("aria-invalid") == "true"
    assert page.get_by_text("runs=1", exact=True).count() == 1
    alert = page.locator('[role="alert"]', has_text="This field is required.")
    assert alert.count() == 1

    name.fill("Ada")
    page.get_by_role("button", name="Send").click()
    page.get_by_text("runs=2", exact=True).wait_for()
    assert name.get_attribute("aria-invalid") is None


CANCEL = """
import blitnoi as bn

@bn.dialog("Create", dismissible=False)
def create():
    with bn.form("create_form", border=False):
        name = bn.text_input("Name", key="name", required=True)
        size = bn.number_input("Size", value=None, required=True)
        save, cancel = bn.columns(2)
        saved = save.form_submit_button("Save", type="primary")
        cancelled = cancel.form_submit_button("Cancel", skip_validation=True)
    if cancelled:
        bn.session_state.outcome = "cancelled"
        bn.rerun()
    if saved:
        bn.session_state.outcome = f"saved {name}"
        bn.rerun()

if bn.button("Open"):
    create()
bn.text(f"outcome={bn.session_state.get('outcome')}")
bn.text("end")
"""


def test_a_skip_validation_button_submits_past_blank_required_fields(open_app):
    """Streamlit's `required`, checked in the browser, does not hold back a
    submission made with a `skip_validation=True` button (FR-4, §11)."""
    page = open_app(CANCEL)
    page.get_by_role("button", name="Open").click()
    dialog = page.get_by_role("dialog")
    name = dialog.get_by_role("textbox", name="Name", exact=True)
    name.wait_for()

    # Save is still checked in the browser.
    dialog.get_by_role("button", name="Save").click()
    page.get_by_test_id("stTextInputErrorIcon").wait_for()
    assert page.get_by_text("outcome=None", exact=True).count() == 1

    # Cancel submits with both fields blank and closes the dialog.
    dialog.get_by_role("button", name="Cancel").click()
    page.get_by_text("outcome=cancelled", exact=True).wait_for()
    dialog.wait_for(state="detached")

    page.get_by_role("button", name="Open").click()
    name.fill("Ada")
    dialog.get_by_role("spinbutton", name="Size").fill("3")
    dialog.get_by_role("button", name="Save").click()
    page.get_by_text("outcome=saved Ada", exact=True).wait_for()


FIELDS = """
import blitnoi as bn

with bn.form("f"):
    bn.text_input("Nickname")
    # The text area's and the selectbox's `required` are Streamlit's since
    # 1.67, which the browser checks: their rules here are validators.
    age = bn.text_area(
        "Age", value="?", validator=lambda v: None if v.isdigit() else "Enter your age."
    )
    size = bn.selectbox(
        "Size", ["S", "M"], validator=lambda v: "Pick a size." if v == "S" else None
    )
    terms = bn.checkbox("Terms", required=True)
    level = bn.slider("Level", 0, 10, 2, validator=lambda v: "Too low." if v < 5 else None)
    bn.form_submit_button("Send")
bn.text("end")
"""


def test_the_fields_in_error_are_marked_and_the_first_gets_focus(open_app):
    page = open_app(FIELDS)
    age = page.get_by_role("textbox", name="Age")
    assert age.get_attribute("aria-invalid") is None

    page.get_by_role("button", name="Send").click()
    page.get_by_text("Fix the 4 errors", exact=False).wait_for()

    fields = {
        "Age": age,
        "Size": page.get_by_role("combobox", name="Size"),
        "Terms": page.get_by_role("checkbox", name="Terms"),
        "Level": page.get_by_role("slider", name="Level"),
    }
    messages = {
        "Age": "Enter your age.",
        "Size": "Pick a size.",
        "Terms": "This field is required.",
        "Level": "Too low.",
    }
    for label, field in fields.items():
        assert field.get_attribute("aria-invalid") == "true", label
        described = field.get_attribute("aria-describedby").split()
        texts = [
            page.evaluate("id => document.getElementById(id)?.innerText", id_)
            for id_ in described
        ]
        assert messages[label] in texts, (label, texts)
    # The field that is fine is left alone.
    nickname = page.get_by_label("Nickname")
    assert nickname.get_attribute("aria-invalid") is None
    # Focus moves to the first field in error.
    page.wait_for_function(
        "() => document.activeElement?.getAttribute('aria-label') === 'Age'"
    )

    age.fill("30")
    page.get_by_role("button", name="Send").click()
    page.get_by_text("Fix the 3 errors", exact=False).wait_for()
    page.wait_for_function(
        "() => document.activeElement?.getAttribute('role') === 'combobox'"
    )
    assert age.get_attribute("aria-invalid") is None


def test_a_message_is_shown_as_it_is_written(open_app):
    message = "[a link](https://example.com) *stars* <b>bold</b> :smile: $x$"
    page = open_app(
        f"""
import blitnoi as bn

with bn.form("f"):
    bn.text_input("Name", value="x", validator=lambda v: {message!r})
    bn.form_submit_button("Send")
bn.text("end")
"""
    )
    page.get_by_role("button", name="Send").click()
    alert = page.locator(".stAlert", has_text="stars").first
    alert.wait_for()

    assert alert.inner_text().strip() == message
    assert alert.locator("b, em, img, .katex").count() == 0
    # A bare address becomes a link, as in any st.error; the link syntax
    # does not.
    links = alert.locator("a")
    assert links.all_inner_texts() == ["https://example.com"]
