# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An incident console that shows each container the compact density trims
(Blitnoï extension, docs/specs/speci_issue_6867.md): expanders, tabs, a form,
a chat thread and columns.

    uv run blitnoi run examples/bn-ext/density_console.py --blitnoi.layout.density compact

Run it twice, with and without the flag, side by side: the same page, its
paddings and gaps halved. A container given a `gap` of its own is compacted
like the others, since the bundle does not mark an explicit gap.
"""

import datetime

import pandas as pd

import blitnoi as bn

bn.set_page_config(page_title="Incidents", page_icon="🚨")

INCIDENTS = pd.DataFrame(
    {
        "Id": ["INC-2041", "INC-2042", "INC-2043"],
        "Service": ["Checkout", "Search", "Images"],
        "Severity": ["High", "Medium", "Low"],
        "Opened": ["08:12", "09:40", "11:05"],
        "Owner": ["Nadia", "Tom", "—"],
    }
)
THREAD = [
    ("user", "Checkout errors up since 08:10, 5xx on /pay."),
    ("assistant", "Deploy 4.12.0 landed at 08:07. Rolling back."),
    ("user", "Rollback done at 08:19. Errors gone?"),
    ("assistant", "Error rate back to 0.1%. Watching for 30 minutes."),
]

bn.title("Incident console")
bn.dataframe(INCIDENTS, hide_index=True, width="stretch")

with bn.expander("INC-2041 · Checkout · High", expanded=True):
    bn.markdown("5xx on `/pay` after deploy 4.12.0; rolled back at 08:19.")
    bn.progress(0.8, text="Mitigated, monitoring")
with bn.expander("INC-2042 · Search · Medium"):
    bn.markdown("Latency p95 above 800 ms on the EU cluster.")
    bn.progress(0.3, text="Investigating")

tabs = bn.tabs(["Timeline", "Thread", "Update"])
timeline, thread, update = tabs[0], tabs[1], tabs[2]
with timeline:
    for time, event in (
        ("08:07", "Deploy 4.12.0"),
        ("08:12", "Alert: 5xx on /pay"),
        ("08:19", "Rollback complete"),
    ):
        bn.markdown(f"**{time}** — {event}")
with thread:
    for role, text in THREAD:
        with bn.chat_message(role):
            bn.write(text)
with update, bn.form("update"):
    bn.selectbox("Incident", INCIDENTS["Id"])
    bn.selectbox("Status", ["Investigating", "Mitigated", "Resolved"])
    bn.text_input("Owner")
    bn.time_input("At", datetime.time(8, 30))
    bn.text_area("Note")
    bn.form_submit_button("Post update")

wide, narrow = bn.columns([2, 1], gap="large")
wide.markdown("**Services**: checkout, search, images, payments, mail.")
narrow.markdown("**On call**: Nadia, then Tom.")

bn.caption(
    "Every container above has half its usual padding on the compact "
    "density: the expanders' bodies, the tabs' panels, the form, the chat "
    'messages, and the gaps between the columns, the `gap="large"` ones too.'
)
