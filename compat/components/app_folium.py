# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-folium, as its documentation shows it (compat/run_components.py)."""

import folium
import streamlit as st
from streamlit_folium import st_folium

st.text("first")
st_folium(folium.Map(location=[48.85, 2.35], zoom_start=12), height=250, key="map")
st.text("done")
