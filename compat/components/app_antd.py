# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-antd-components, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
import streamlit_antd_components as sac

st.text("first")
v = sac.buttons([sac.ButtonsItem(label="A"), sac.ButtonsItem(label="B")], key="sac")
st.text(f"value={v}")
st.text("done")
