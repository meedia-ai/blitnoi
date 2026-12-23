# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-aggrid, as its documentation shows it (compat/run_components.py)."""

import pandas as pd
import streamlit as st
from st_aggrid import AgGrid

st.text("first")
AgGrid(pd.DataFrame({"a": [1, 2], "b": ["x", "y"]}), key="grid", height=150)
st.text("done")
