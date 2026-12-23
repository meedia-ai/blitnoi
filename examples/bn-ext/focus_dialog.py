# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A dialog and a form whose first field takes the cursor as they appear
(Blitnoï extension, docs/specs/speci_issue_3899.md), and the two moves of the
focus on a form with rules (docs/specs/speci_issue_7165.md).

    uv run blitnoi run examples/bn-ext/focus_dialog.py

"New customer" opens a dialog: its name field has `focus=True`, so the
cursor is there as the dialog opens, and Enter is enough. Below, the note
form's first field has `focus=True` and `required=True`: submitted empty,
the server refuses it, an error follows the field, and the patched bundle
moves the focus to that field, the first in error. The two moves do not
compete: the widget's own happens when it appears, the form's when a
submission is refused.
"""

import datetime

import pandas as pd

import blitnoi as bn

bn.session_state.setdefault(
    "customers",
    [
        {"Name": "Ada Lovelace", "City": "London", "Since": datetime.date(2024, 3, 2)},
        {
            "Name": "Grace Hopper",
            "City": "New York",
            "Since": datetime.date(2025, 1, 15),
        },
    ],
)
bn.session_state.setdefault("notes", [])


@bn.dialog("New customer")
def new_customer() -> None:
    """The name takes the cursor as the dialog opens: type, then Enter."""
    name = bn.text_input("Name", focus=True)
    city = bn.text_input("City")
    if bn.button("Add", type="primary", disabled=not name):
        bn.session_state.customers.append(
            {"Name": name, "City": city, "Since": datetime.date.today()}
        )
        bn.rerun()


bn.title("Customers")
if bn.button("New customer"):
    new_customer()
bn.dataframe(pd.DataFrame(bn.session_state.customers), hide_index=True)

bn.subheader("Add a note")


def a_note_is_written():
    """The form's rule: Streamlit checks the customer in the browser, its
    own `required`; the note's message is the form's."""
    if not bn.session_state.note_text.strip():
        return {"note_text": "Write the note first."}
    return None


with bn.form("note", clear_on_submit=True, validator=a_note_is_written):
    customer = bn.selectbox(
        "Customer",
        [c["Name"] for c in bn.session_state.customers],
        index=None,
        placeholder="Choose a customer",
        required=True,
        focus=True,
    )
    text = bn.text_area("Note", key="note_text")
    if bn.form_submit_button("Save"):
        bn.session_state.notes.append({"Customer": customer, "Note": text})

if bn.session_state.notes:
    bn.dataframe(pd.DataFrame(bn.session_state.notes), hide_index=True)
bn.caption(
    "When the page opens, the form's customer field has the cursor. Press "
    "Save with it empty: the field in error gets the cursor back, the "
    "form's move; open the dialog: its name field takes it, the widget's own."
)
