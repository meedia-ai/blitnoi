# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A long form that survives a reload and a lost connection (Blitnoï
extension, docs/specs/speci_issue_6602.md): a reloaded page takes its
session back, on the step it was on, with every field showing what was
typed. No store is needed: the session waits in memory for the time
`blitnoi.sessions.disconnectedTtl` gives it.

    uv run blitnoi run examples/bn-ext/sessions_form.py \\
        --blitnoi.sessions.disconnectedTtl 7200
"""

import blitnoi as bn

STEPS = ("Applicant", "Project", "Budget", "Review")
COUNTRIES = ("France", "Germany", "Italy", "Spain", "Other")
THEMES = ("Climate", "Health", "Education", "Culture", "Digital")
DEFAULTS = {
    "name": "",
    "organisation": "",
    "country": "France",
    "title": "",
    "summary": "",
    "themes": [],
    "amount": 50_000,
    "months": 24,
}

# A widget that is not drawn loses its value: the fields of the other steps
# keep theirs as values of the session's own, as Streamlit's idiom has it.
# The defaults are the session's too, so that no widget has one of its own.
for field, default in DEFAULTS.items():
    bn.session_state[field] = bn.session_state.get(field, default)
bn.session_state.setdefault("step", 0)


def move(by: int) -> None:
    bn.session_state.step = min(max(bn.session_state.step + by, 0), len(STEPS) - 1)


bn.title("Grant application")
step = bn.session_state.step
bn.progress(
    (step + 1) / len(STEPS), text=f"Step {step + 1} of {len(STEPS)}: {STEPS[step]}"
)

if step == 0:
    bn.text_input("Full name", key="name")
    bn.text_input("Organisation", key="organisation")
    bn.selectbox("Country", COUNTRIES, key="country")
elif step == 1:
    bn.text_input("Project title", key="title")
    bn.text_area("Summary", key="summary", height=200, max_chars=2000)
    bn.multiselect("Themes", THEMES, key="themes")
elif step == 2:
    bn.number_input("Amount requested (€)", 0, 500_000, step=5_000, key="amount")
    bn.slider("Duration (months)", 6, 48, key="months")
else:
    answers = {field: bn.session_state[field] for field in DEFAULTS}
    missing = [field for field in ("name", "title", "summary") if not answers[field]]
    bn.json(answers)
    if missing:
        bn.warning(f"Still to fill: {', '.join(missing)}.")
    elif bn.button("Submit", type="primary"):
        bn.success("Submitted. Thank you!")

back, _, forward = bn.columns([1, 4, 1])
back.button("Back", on_click=move, args=(-1,), disabled=step == 0)
forward.button("Next", on_click=move, args=(1,), disabled=step == len(STEPS) - 1)

if hasattr(bn, "ext"):
    bn.caption("Reload the page: you are back on this step, with what you typed.")
