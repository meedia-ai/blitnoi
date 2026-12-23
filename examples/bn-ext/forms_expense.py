# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Rules written once and used by a whole form, with the cases that need
care (Blitnoï extension, docs/specs/speci_issue_7165.md).

    uv run blitnoi run examples/bn-ext/forms_expense.py

A widget's `validator` is called with its value and returns a message, or
None when the value is good; it is not called for an empty optional field,
which is what `required` is for. The form's own `validator` takes no
argument, reads st.session_state, and runs only once no widget is in error,
which is where rules across several fields belong.
"""

import datetime
import re

import blitnoi as bn

CATEGORIES = ["Travel", "Hotel", "Meals", "Hardware"]
IBAN = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z0-9]{10,26}$")
NEEDS_A_REASON = 500.0


def at_most(limit):
    """A rule made for a limit, used by as many widgets as needed."""

    def rule(value):
        return None if value <= limit else f"{limit:,.0f} € at most per line."

    return rule


def not_in_the_future(day):
    return "A receipt cannot be dated in the future." if day > TODAY else None


def an_iban(text):
    return None if IBAN.match(text.replace(" ", "").upper()) else "Not an IBAN."


def check_the_claim():
    """Rules across fields, once every widget's own rule has passed."""
    state = bn.session_state
    errors = {}
    # On pills and segmented controls, `required` keeps Streamlit's meaning,
    # "cannot deselect", and a widget's `validator` is not called for a value
    # that is not there: a mandatory choice is the form's to check.
    if state.category is None:
        errors["category"] = "Choose a category."
    if state.amount >= NEEDS_A_REASON and not state.reason.strip():
        errors["reason"] = f"A claim of {NEEDS_A_REASON:,.0f} € or more needs a reason."
    elif state.category == "Travel" and state.distance == 0:
        errors["distance"] = "Travel is claimed by the kilometre."
    return errors or None


TODAY = datetime.date.today()

bn.title("Expense claim")
if draft := bn.session_state.get("draft"):
    bn.info(f"Draft saved: {draft}")

with bn.form("claim", clear_on_submit=False, validator=check_the_claim):
    bn.pills("Category", CATEGORIES, key="category")
    bn.number_input(
        "Amount (€)",
        min_value=0.0,
        step=10.0,
        key="amount",
        validator=at_most(2_000),
    )
    bn.number_input("Distance (km)", min_value=0, step=10, key="distance")
    bn.date_input("Date", value=TODAY, key="day", validator=not_in_the_future)
    bn.text_area("Reason", key="reason", height=80)
    bn.text_input("Reimbursement account", key="iban", required=True, validator=an_iban)
    bn.file_uploader(
        "Receipt",
        type=["pdf", "png", "jpg"],
        key="receipt",
        required="Attach the receipt.",
    )
    sent = bn.form_submit_button("Send the claim", type="primary")
    # A draft takes whatever is there, rules or not.
    saved = bn.form_submit_button("Save draft", skip_validation=True)

if sent:
    bn.success(
        f"{bn.session_state.amount:,.0f} € claimed for "
        f"{bn.session_state.category.lower()} on {bn.session_state.day}."
    )
elif saved:
    bn.session_state.draft = (
        f"{bn.session_state.category or 'no category'}, "
        f"{bn.session_state.amount:,.0f} €"
    )
    bn.rerun()

bn.caption(
    "Send the claim empty: the account and the receipt say what is missing, "
    "and the rules across fields wait until every field is good on its own. "
    "Save draft skips every rule."
)
