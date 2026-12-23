# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-mic-recorder, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_mic_recorder import mic_recorder

st.text("first")
mic_recorder(key="mic")
st.text("done")
