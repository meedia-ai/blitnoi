# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-extras, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_extras.stylable_container import stylable_container

st.text("first")
with stylable_container(key="box", css_styles="{border: 1px solid red;}"):
    st.text("in the box")
st.text("done")
