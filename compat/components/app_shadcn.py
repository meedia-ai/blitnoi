# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-shadcn-ui, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
import streamlit_shadcn_ui as ui

st.text("first")
clicked = ui.button("Click me", key="btn")
st.text(f"value={clicked}")
st.text("done")
