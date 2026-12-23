# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Progress, status, toasts, and a fragment that refreshes on its own."""

import time

import numpy as np
import pandas as pd
import streamlit as st

st.title("⏱️ Live updates")

st.header("A fragment that reruns every second", divider="gray")
st.caption("Only the fragment reruns: the rest of the page stays as it is.")

if "walk" not in st.session_state:
    st.session_state.walk = [0.0]


@st.fragment(run_every="1s")
def random_walk() -> None:
    walk = st.session_state.walk
    walk.append(walk[-1] + float(np.random.normal()))  # noqa: NPY002 (as Streamlit's docs)
    del walk[:-120]
    left, right = st.columns([1, 3])
    left.metric("Value", f"{walk[-1]:.2f}", f"{walk[-1] - walk[-2]:+.2f}")
    left.write(time.strftime("%H:%M:%S"))
    right.line_chart(pd.DataFrame({"value": walk}), height=220)


random_walk()

st.header("Long tasks", divider="gray")
left, right = st.columns(2)

with left:
    if st.button("Run with a progress bar"):
        bar = st.progress(0, text="Starting…")
        for percent in range(0, 101, 5):
            time.sleep(0.05)
            bar.progress(percent, text=f"{percent}% done")
        st.toast("The task is done!", icon="🎉")

with right:
    if st.button("Run with a status"):
        with st.status("Downloading data…", expanded=True) as status:
            st.write("Looking for the data…")
            time.sleep(0.7)
            st.write("Found the URL.")
            time.sleep(0.7)
            st.write("Downloading…")
            time.sleep(0.7)
            status.update(label="Download complete!", state="complete", expanded=False)

if st.button("Run with a spinner"):
    with st.spinner("Thinking…", show_time=True):
        time.sleep(2)
    st.success("Done thinking.")
    st.balloons()
