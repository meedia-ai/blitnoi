# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-autorefresh, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_autorefresh import st_autorefresh

st.text("first")
count = st_autorefresh(interval=1500, key="r")
st.text(f"value={count}")
st.text("done")
