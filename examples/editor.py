# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An editable table, and a table whose selected rows filter a chart."""

import numpy as np
import pandas as pd
import streamlit as st

st.title("✏️ Data editor")

if "tasks" not in st.session_state:
    st.session_state.tasks = pd.DataFrame(
        {
            "task": ["Write the spec", "Build the server", "Test the protocol"],
            "owner": ["Alice", "Bob", "Alice"],
            "hours": [4, 16, 8],
            "done": [True, False, False],
        }
    )

st.write("Edit the cells, or add and delete rows:")
tasks = st.data_editor(
    st.session_state.tasks,
    num_rows="dynamic",
    hide_index=True,
    column_config={
        "task": st.column_config.TextColumn("Task", required=True),
        "owner": st.column_config.SelectboxColumn(
            "Owner", options=["Alice", "Bob", "Carol"], required=True
        ),
        "hours": st.column_config.NumberColumn("Hours", min_value=0, step=1),
        "done": st.column_config.CheckboxColumn("Done?"),
    },
    key="editor",
)
remaining = tasks.loc[~tasks["done"].fillna(False).astype(bool), "hours"].sum()
st.metric("Hours left", int(remaining))
st.bar_chart(tasks.groupby("owner")["hours"].sum())

st.header("Row selections", divider="gray")
rng = np.random.default_rng(0)
cities = pd.DataFrame(
    {
        "city": ["Paris", "Lyon", "Marseille", "Toulouse", "Nice", "Nantes"],
        "population": [2_103_000, 522_000, 873_000, 504_000, 342_000, 320_000],
    }
)
event = st.dataframe(
    cities,
    hide_index=True,
    on_select="rerun",
    selection_mode="multi-row",
    key="cities",
)
rows = event.selection.rows
if rows:
    chosen = cities.iloc[rows]
    temperatures = pd.DataFrame(
        rng.normal(15, 4, (12, len(chosen))).cumsum(axis=0) / 4 + 12,
        columns=chosen["city"],
    )
    st.write("Monthly temperatures of the selected cities (made up):")
    st.line_chart(temperatures)
else:
    st.info("Select rows in the table to plot them.")
