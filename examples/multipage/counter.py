# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
import streamlit as st

st.title("🔢 Counter")
st.session_state.setdefault("counter", 0)
if st.button("Increment"):
    st.session_state.counter += 1
st.metric("Counter", st.session_state.counter)
