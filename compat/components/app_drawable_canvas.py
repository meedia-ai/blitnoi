# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-drawable-canvas, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_drawable_canvas import st_canvas

st.text("first")
st_canvas(height=150, width=300, key="canvas")
st.text("done")
