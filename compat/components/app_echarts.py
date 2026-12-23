# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-echarts, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_echarts import st_echarts

st.text("first")
st_echarts(
    {
        "xAxis": {"type": "category", "data": ["a", "b"]},
        "yAxis": {"type": "value"},
        "series": [{"data": [1, 2], "type": "bar"}],
    },
    height="250px",
    key="ec",
)
st.text("done")
