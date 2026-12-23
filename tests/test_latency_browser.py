# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Interaction latency changes must preserve committed values and forms."""

import test_focus_browser

browser = test_focus_browser.browser
open_app = test_focus_browser.open_app


def test_dataframe_selection_commits_on_pointer_release(open_app):
    page = open_app(
        "import blitnoi as bn\n"
        "s=bn.dataframe({'a': list(range(20))}, on_select='rerun', "
        "selection_mode='multi-row', key='table')\n"
        "bn.text(f'rows={s.selection.rows}')\n"
        "bn.text('end')\n"
    )
    canvas = page.get_by_test_id("data-grid-canvas")
    box = canvas.bounding_box()
    page.mouse.move(box["x"] + 15, box["y"] + 53)
    page.mouse.down()
    page.wait_for_timeout(200)
    assert page.get_by_text("rows=[]", exact=True).is_visible()
    page.mouse.up()
    page.get_by_text("rows=[0]", exact=True).wait_for()


def test_editor_commits_values_and_form_holds_them_until_submit(open_app):
    page = open_app(
        "import blitnoi as bn\n"
        "with bn.form('edit'):\n"
        "    data=bn.data_editor({'a': [1, 2]}, key='editor')\n"
        "    bn.form_submit_button('Save')\n"
        "bn.text(f'value={data[\"a\"][0]}')\n"
        "bn.text('end')\n"
    )
    box = page.get_by_test_id("data-grid-canvas").bounding_box()
    page.mouse.dblclick(box["x"] + 90, box["y"] + 53)
    field = page.locator(".gdg-input")
    field.fill("42")
    field.press("Enter")
    page.wait_for_timeout(200)
    assert page.get_by_text("value=1", exact=True).is_visible()
    page.get_by_role("button", name="Save", exact=True).click()
    page.get_by_text("value=42", exact=True).wait_for()


def test_slider_keyboard_commit_and_range_labels_survive_resize(open_app):
    page = open_app(
        "import blitnoi as bn\n"
        "value=bn.slider('Range', 0, 100, (49, 51))\n"
        "bn.text(f'range={value}')\n"
        "bn.text('end')\n"
    )
    slider = page.get_by_role("slider").first
    slider.focus()
    slider.press("ArrowRight")
    page.get_by_text("range=(50, 51)", exact=True).wait_for()
    for width in (480, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        page.wait_for_timeout(100)
        labels = page.get_by_test_id("stSliderThumbValue")
        first, second = (labels.nth(i).bounding_box() for i in range(2))
        assert first["x"] + first["width"] <= second["x"]


def test_blur_and_submit_share_latest_value_and_trigger_fires_once(open_app):
    page = open_app(
        "import blitnoi as bn\n"
        "if 'saved' not in bn.session_state: bn.session_state.saved=[]\n"
        "def save(): bn.session_state.saved.append(bn.session_state.name)\n"
        "with bn.form('form', clear_on_submit=True):\n"
        "    bn.text_input('Name', key='name')\n"
        "    bn.form_submit_button('Save', on_click=save)\n"
        "bn.text(f'saved={bn.session_state.saved}')\n"
        "bn.text('end')\n"
    )
    field = page.get_by_role("textbox", name="Name")
    field.fill("Alice")
    page.get_by_role("button", name="Save", exact=True).click()
    page.get_by_text("saved=['Alice']", exact=True).wait_for()
    page.wait_for_function("document.querySelector('input').value === ''")
    field.fill("Bob")
    field.press("Enter")
    page.get_by_text("saved=['Alice', 'Bob']", exact=True).wait_for()


def test_delta_bursts_keep_order_and_remove_stale_nodes(open_app):
    page = open_app(
        "import blitnoi as bn\n"
        "short=bn.checkbox('Short')\n"
        "for i in range(3 if short else 200):\n"
        "    bn.text(f'row-{i}')\n"
        "slot=bn.empty()\n"
        "slot.text('obsolete')\n"
        "slot.text('replacement')\n"
        "bn.text('end')\n"
    )
    page.get_by_text("row-199", exact=True).wait_for()
    page.get_by_text("replacement", exact=True).wait_for()
    assert page.get_by_text("obsolete", exact=True).count() == 0
    page.get_by_text("Short", exact=True).click()
    page.wait_for_function(
        "!Array.from(document.querySelectorAll('[data-testid=stText]'))"
        ".some(e=>e.textContent==='row-199')"
    )
    assert page.get_by_text("row-2", exact=True).is_visible()
    assert page.get_by_text("row-3", exact=True).count() == 0
    page.get_by_text("Short", exact=True).click()
    page.get_by_text("row-199", exact=True).wait_for()
