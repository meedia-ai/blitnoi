"""streamlit-calendar, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_calendar import calendar

st.text("first")
calendar(events=[{"title": "Meeting", "start": "2026-10-02"}], key="cal")
st.text("done")
