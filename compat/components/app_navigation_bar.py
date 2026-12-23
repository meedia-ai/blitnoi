# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-navigation-bar, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_navigation_bar import st_navbar

st.text("first")
st.text(f"value={st_navbar(['Home', 'Docs'])}")
st.text("done")
