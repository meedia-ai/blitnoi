# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A wizard whose steps do not overlap: each step shows a different number of
widgets, the next one appears while a slow check runs, and the widgets of the
step before go at once instead of lingering, greyed out, below it (Blitnoï
extension, docs/specs/speci_issue_10126.md).

    uv run blitnoi run examples/bn-ext/stale_wizard.py \\
        --blitnoi.ui.staleOpacity 1 --blitnoi.ui.runningIndicator spinner

`staleOpacity = 1` keeps what is still to come back at full opacity, so the
page does not flicker grey at each step; `bn.ext.end()` removes what will not
come back. Together they are the two halves of #10126: no fading for what
stays, no ghosts for what goes.
"""

import time

import blitnoi as bn

STEPS = ["Account", "Address", "Review"]

bn.session_state.setdefault("step", 0)


def go(step: int) -> None:
    bn.session_state.step = step


step = bn.session_state.step
bn.title("Open an account")
bn.progress(
    (step + 1) / len(STEPS), text=f"Step {step + 1} of {len(STEPS)}: {STEPS[step]}"
)

body = bn.container(border=True)
with body:
    if step == 0:
        bn.text_input("Company", key="company")
        bn.text_input("VAT number", key="vat")
        bn.text_input("Contact email", key="email")
        bn.selectbox("Plan", ["Starter", "Team", "Enterprise"], key="plan")
        bn.checkbox("I accept the terms", key="terms")
    elif step == 1:
        bn.text_input("Street", key="street")
        bn.text_input("City", key="city")
    else:
        bn.markdown(
            f"**{bn.session_state.get('company') or 'Your company'}**, "
            f"{bn.session_state.get('city') or 'no city yet'}, "
            f"plan {bn.session_state.get('plan', 'Starter')}."
        )
    # The step has all its widgets: the extra ones of a longer step go now,
    # before the slow check below.
    bn.ext.end()

left, right = bn.columns(2)
if step > 0:
    left.button("Back", on_click=go, args=(step - 1,))
if step < len(STEPS) - 1:
    right.button("Next", on_click=go, args=(step + 1,), type="primary")
else:
    right.button("Open the account", type="primary")

with bn.spinner("Checking the VAT number..."):
    # A slow service, as a real check would call.
    time.sleep(1.5)
bn.caption("VAT number checked against the registry.")
