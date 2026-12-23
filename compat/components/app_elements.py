# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-elements, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_elements import elements, mui

st.text("first")
with elements("el"):
    mui.Button("Hello elements")
st.text("done")
