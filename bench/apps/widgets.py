# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A settings form: 17 widgets of the common kinds, and the state they keep."""

import datetime

import streamlit as st

st.title("Settings")
size = st.slider("Size", 0, 100, 50)
st.write("Size squared:", size * size)

left, middle, right = st.columns(3)
with left:
    name = st.text_input("Name", "Ada")
    email = st.text_input("Email", "ada@example.com")
    bio = st.text_area("Bio", "Mathematician and writer.")
    age = st.number_input("Age", 0, 120, 36)
with middle:
    color = st.selectbox("Color", ["Red", "Green", "Blue"])
    plan = st.radio("Plan", ["Free", "Pro", "Team"], horizontal=True)
    tags = st.multiselect("Tags", ["math", "poetry", "engines", "music"], ["math"])
    level = st.select_slider("Level", ["Low", "Medium", "High"], "Medium")
    layout = st.segmented_control("Layout", ["List", "Grid"], default="List")
with right:
    newsletter = st.checkbox("Newsletter", True)
    dark = st.toggle("Dark mode")
    day = st.date_input("Day", datetime.date(2026, 1, 1))
    time = st.time_input("Time", datetime.time(9, 30))
    accent = st.color_picker("Accent", "#FF4B4B")
    topics = st.pills("Topics", ["News", "Tips", "Events"], selection_mode="multi")

if "runs" not in st.session_state:
    st.session_state.runs = 0
st.session_state.runs += 1
st.button("Save", type="primary")
st.json(
    {
        "name": name,
        "email": email,
        "age": age,
        "color": color,
        "plan": plan,
        "tags": tags,
        "level": level,
        "newsletter": newsletter,
        "dark": dark,
        "day": str(day),
        "time": str(time),
        "accent": accent,
        "runs": st.session_state.runs,
    }
)
st.caption("bench:done")
