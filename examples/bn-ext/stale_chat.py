# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A chat whose answers have no ghosts: each answer is a list of paragraphs
streamed one by one, and the next prompt's shorter answer clears the longer
one's extra paragraphs at once, rather than leaving them faded under it while
the sources are looked up (Blitnoï extension,
docs/specs/speci_issue_10126.md).

    uv run blitnoi run examples/bn-ext/stale_chat.py --blitnoi.ui.runningIndicator spinner

Ask "long", then "short": without `bn.ext.end()`, the long answer's last
paragraphs stay on the page, greyed out, for the two seconds the sources
take. Tick "Without end()" in the sidebar to see them.
"""

import time

import blitnoi as bn

ANSWERS = {
    "long": [
        "Rolling back is the quickest way out.",
        "Deploy 4.12.0 changed the payment client's timeout.",
        "The rollback to 4.11.3 took four minutes.",
        "Error rates were back to normal at 08:19.",
        "A test for the timeout is in review.",
    ],
    "short": ["The rollback is done.", "Errors are back to normal."],
}

with bn.sidebar:
    without_end = bn.checkbox("Without end()")
    bn.caption(
        f"Stale opacity: {bn.get_option('blitnoi.ui.staleOpacity'):g}, after "
        f"{bn.get_option('blitnoi.ui.staleDelay'):g} s. Indicator: "
        f"{bn.get_option('blitnoi.ui.runningIndicator')}."
    )

bn.title("Incident assistant")
prompt = bn.chat_input("Ask 'long' or 'short'")
if prompt:
    bn.session_state.question = prompt.strip().lower()
question = bn.session_state.get("question", "long")

with bn.chat_message("user"):
    bn.write(question)
with bn.chat_message("assistant"):
    for paragraph in ANSWERS.get(question, ["Ask 'long' or 'short'."]):
        bn.write(paragraph)
        time.sleep(0.2)
    if not without_end:
        # Every paragraph this answer has is on the page: what a longer one
        # left after them goes now.
        bn.ext.end()

with bn.spinner("Looking up the sources..."):
    time.sleep(2)
bn.caption("Sources: deploy log, payment dashboard, on-call notes.")
