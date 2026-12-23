# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-cookies-controller, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_cookies_controller import CookieController

st.text("first")
c = CookieController()
st.text(f"value={c.get('probe')}")
c.set("probe", "yes")
st.text("done")
