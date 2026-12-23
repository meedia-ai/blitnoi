# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A report draft that an expired session gives back: the text is kept in the
browser's local storage as it is typed, and the first run after an expiry
offers to restore it (Blitnoï extensions, docs/specs/speci_issue_1628.md and
docs/specs/speci_issue_5105.md).

    uv run blitnoi run examples/bn-ext/expiry_draft.py \\
        --blitnoi.sessions.disconnectedTtl 20

Type a few lines, cut the network for more than 20 seconds, and come back:
the session is new, `st.session_state` is empty, but the browser kept the
draft. A first visit, which lost nothing, restores nothing by itself.
"""

import blitnoi as bn

ls = bn.ext.local_storage

bn.title("Incident report")

if not ls.ready:
    # The browser has not sent its keys yet: the rerun that brings them
    # comes at once.
    bn.caption("Loading...")
    bn.stop()

saved = ls.get("draft", "")
if bn.ext.sessions.expired and saved:
    # Kept until the viewer answers: `expired` is true in this run only.
    bn.session_state.offer = saved


def restore() -> None:
    bn.session_state.draft = bn.session_state.pop("offer")


def discard() -> None:
    bn.session_state.pop("offer")
    del ls["draft"]


if "offer" in bn.session_state:
    with bn.container(border=True):
        bn.markdown(
            "**Your session expired.** The browser kept the draft you were "
            f"writing ({len(bn.session_state.offer)} characters)."
        )
        left, right = bn.columns(2)
        left.button("Restore it", on_click=restore, type="primary")
        right.button("Start over", on_click=discard)

draft = bn.text_area("What happened?", key="draft", height=200)
# While the offer waits, the empty field of the new session must not
# overwrite the draft it offers.
if "offer" not in bn.session_state and draft != saved:
    if draft:
        ls["draft"] = draft
    else:
        del ls["draft"]
bn.caption(f"{len(draft)} characters, kept in this browser as you type.")
