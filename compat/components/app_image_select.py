# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-image-select, as its documentation shows it (compat/run_components.py)."""

import numpy as np
import streamlit as st
from streamlit_image_select import image_select

st.text("first")
v = image_select(
    "Pick", [np.full((20, 20, 3), i * 80, dtype=np.uint8) for i in range(3)], key="img"
)
st.text(f"value={None if v is None else int(v.mean())}")
st.text("done")
