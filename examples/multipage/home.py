# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
import streamlit as st

st.title("🏠 Home")
st.write("Pages share the session state: the counter keeps its value.")
st.metric("Counter", st.session_state.get("counter", 0))
if st.button("Go to the counter"):
    st.switch_page("counter.py")
