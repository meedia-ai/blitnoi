# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A grid of 40 × 20 small widgets on a single page."""

import streamlit as st

COLUMNS = 40
ROWS = 20

st.set_page_config(page_title="Grid", layout="wide")

st.title("Grid")
st.caption(
    f"{COLUMNS} columns × {ROWS} rows: {COLUMNS * ROWS} widgets. "
    "The rows cycle through checkboxes, toggles and buttons."
)
summary = st.empty()

clicked = None
for row in range(ROWS):
    for column, cell in enumerate(st.columns(COLUMNS, gap=None)):
        key = f"cell-{row}-{column}"
        with cell:
            match row % 3:
                case 0:
                    st.checkbox(key, key=key, label_visibility="collapsed")
                case 1:
                    st.toggle(key, key=key, label_visibility="collapsed")
                case 2:
                    if st.button(str(column), key=key):
                        clicked = (row, column)

checked = sum(
    bool(st.session_state[f"cell-{row}-{column}"])
    for row in range(ROWS)
    if row % 3 != 2
    for column in range(COLUMNS)
)
summary.write(
    f"**{checked}** checkboxes and toggles on"
    + (
        f" · clicked the button at row {clicked[0]}, column {clicked[1]}"
        if clicked
        else ""
    )
)
