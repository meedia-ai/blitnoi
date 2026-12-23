# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A form that refuses a submission its rules turn down (Blitnoï extension,
docs/specs/speci_issue_7165.md).

    uv run blitnoi run examples/bn-ext/forms_signup.py

The rules run on the server, in the run the submission triggers: an error
alert follows each widget in error, a summary comes before the first submit
button, every submit button returns False and no callback runs. The page
keeps what the person entered: with `clear_on_submit=True`, the form is
cleared only once a submission is accepted.

The name, the email and the age use Streamlit's own `required` (1.65), which
the browser checks before anything reaches the server. The other required
fields use Blitnoï's: their labels end with a red asterisk, and a message of
their own says what is missing. On the patched bundle, a field in error is
marked invalid and points to its message, and focus moves to the first one.
"""

import datetime

import blitnoi as bn

WORKSHOPS = ["Arrow internals", "Free-threaded Python", "Rust for Pythonistas"]
TODAY = datetime.date.today()


def old_enough(age):
    """A widget's validator: the value, and a message or None."""
    return "Participants must be 18 or older." if age < 18 else None


def check_the_dates():
    """The form's validator: no argument, st.session_state, and a message
    for each widget key. It runs only once no widget is in error."""
    state = bn.session_state
    errors = {}
    if state.end < state.start:
        errors["end"] = "The last day cannot come before the first."
    elif (state.end - state.start).days >= 5 and not state.remote:
        errors["remote"] = "A stay of five days or more is remote only."
    return errors or None


bn.title("Workshop registration")
message = bn.empty()

# With rules, clear_on_submit=True clears the form once a submission is
# accepted, never when one is refused: the run still sees the values.
with bn.form("signup", clear_on_submit=True, validator=check_the_dates):
    bn.text_input("Name", key="name", required=True)
    bn.text_input(
        "Email",
        key="email",
        type="email",
        required=True,
    )
    bn.number_input(
        "Age", value=None, step=1, key="age", required=True, validator=old_enough
    )
    bn.multiselect(
        "Workshops",
        WORKSHOPS,
        key="workshops",
        required="Pick at least one workshop.",
    )
    first, last = bn.columns(2)
    first.date_input("First day", value=TODAY, key="start")
    last.date_input("Last day", value=TODAY, key="end")
    bn.checkbox("Attending remotely", key="remote")
    bn.checkbox(
        "I accept the code of conduct",
        key="terms",
        required="You must accept the code of conduct.",
    )
    registered = bn.form_submit_button("Register", type="primary")
    # "Cancel", "Reset" and "Save draft" submit without checking anything.
    cancelled = bn.form_submit_button("Start over", skip_validation=True)

if registered:  # True for a valid submission only
    message.success(f"{bn.session_state.name} is registered. See you there!")
elif cancelled:  # Skipping the rules, it is accepted, and clears the form too.
    message.info("The form was cleared.")

bn.caption(
    "Submit the form empty: each rule says what is missing, the values stay, "
    "and `st.form_submit_button` returns False. Editing a field does not "
    "remove its message; the next submission does."
)
