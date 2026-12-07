"""streamlit-webrtc, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
from streamlit_webrtc import webrtc_streamer

st.text("first")
webrtc_streamer(key="cam")
st.text("done")
