# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-lottie, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_lottie import st_lottie

st.text("first")
st_lottie(
    {"v": "5.5.7", "fr": 30, "ip": 0, "op": 60, "w": 100, "h": 100, "layers": []},
    key="lot",
    height=100,
)
st.text("done")
