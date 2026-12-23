# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-option-menu, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_option_menu import option_menu

st.text("first")
sel = option_menu("Main", ["Home", "Settings"], key="menu")
st.text(f"value={sel}")
st.text("done")
