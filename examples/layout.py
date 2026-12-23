# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Layout containers, a form and a dialog."""

import streamlit as st

st.title("Layouts")

st.header("Columns", divider="gray")
for column, (label, value) in zip(
    st.columns(3, border=True),
    [("Cats", "🐈 12"), ("Dogs", "🐕 8"), ("Birds", "🐦 23")],
    strict=True,
):
    column.subheader(label)
    column.write(value)

st.header("Tabs", divider="gray")
first, second, third = st.tabs(["📈 Numbers", "📝 Notes", "⚙️ Options"])
first.write("The first tab shows numbers:")
first.table({"x": [1, 2, 3], "x²": [1, 4, 9]})
second.text_area("Notes", "Write something here.")
third.checkbox("Enable the option")

st.header("Expander and popover", divider="gray")
with st.expander("Click to expand"):
    st.write("Content that stays hidden until the expander opens.")
    st.code("print('hello from the expander')", language="python")
with st.popover("Open the popover", icon=":material/tune:"):
    st.slider("Volume", 0, 11, 7)
    st.caption("A popover holds any element.")

st.header("Horizontal container", divider="gray")
row = st.container(horizontal=True, horizontal_alignment="distribute", border=True)
for label in ("One", "Two", "Three", "Four"):
    row.button(label)

st.header("Form", divider="gray")
with st.form("signup", clear_on_submit=True):
    st.write("The script reruns only when the form is submitted.")
    email = st.text_input("Email", placeholder="you@example.com")
    plan = st.selectbox("Plan", ["Free", "Pro", "Team"])
    seats = st.number_input("Seats", min_value=1, max_value=100, value=1)
    submitted = st.form_submit_button("Sign up", type="primary")
if submitted:
    st.success(f"Signed up {email or 'nobody'} for {plan}, with {seats} seat(s).")


@st.dialog("Confirm the order")
def confirm(item: str) -> None:
    st.write(f"Do you want to order a **{item}**?")
    reason = st.text_input("Why?")
    if st.button("Order", type="primary"):
        st.session_state.order = f"{item} ({reason or 'no reason given'})"
        st.rerun()


st.header("Dialog", divider="gray")
if "order" in st.session_state:
    st.info(f"You ordered: {st.session_state.order}")
item = st.radio("Item", ["pizza", "burger", "salad"], horizontal=True)
if st.button("Order…"):
    confirm(item)

with st.sidebar:
    st.header("Sidebar")
    st.write("The sidebar takes elements too.")
    st.link_button("Streamlit docs", "https://docs.streamlit.io")
