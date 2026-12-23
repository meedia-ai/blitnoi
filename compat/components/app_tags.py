# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-tags, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_tags import st_tags

st.text("first")
st.text(f"value={st_tags(label='Tags', text='Press enter', value=['a'], key='tags')}")
st.text("done")
