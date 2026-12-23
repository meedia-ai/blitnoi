# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A deployment timeline whose dates read "3 days ago" and show the exact
time on hover, in an editor where the comments can be changed (Blitnoï
extension, docs/specs/speci_issue_7564.md).

    uv run blitnoi run examples/bn-ext/tooltips_timeline.py

The relative date is Streamlit's own `format="distance"`; the exact one is a
column the script builds with pandas, which `column_order` keeps out of the
grid and the tooltip reads. The comment column shows its author on hover; a
comment the viewer has just edited shows none, its cell being the editor's
own.
"""

import pandas as pd

import blitnoi as bn

bn.title("Deployments")

deployed = pd.to_datetime(
    ["2026-09-28 08:07", "2026-09-24 17:42", "2026-09-17 09:15", "2026-09-02 14:30"]
)
deployments = pd.DataFrame(
    {
        "Version": ["4.12.0", "4.11.3", "4.11.2", "4.11.0"],
        "Deployed": deployed,
        "Exact": deployed.strftime("%A %d %B %Y, %H:%M UTC"),
        "Comment": ["Rolled back", "", "Hotfix for search", "Quarterly release"],
        "Author": ["Nadia", "Tom", "Ines", "Tom"],
    }
).set_index("Version")

edited = bn.data_editor(
    deployments,
    column_order=["Deployed", "Comment"],
    disabled=["Deployed"],
    column_config={
        "Deployed": bn.column_config.DatetimeColumn(
            format="distance", tooltip_field="Exact"
        ),
        "Comment": bn.column_config.TextColumn(tooltip_field="Author"),
    },
)
changed = edited["Comment"].ne(deployments["Comment"])
if changed.any():
    bn.info(f"Comments changed for {', '.join(edited.index[changed])}.")
