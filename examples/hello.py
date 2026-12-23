# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Text, the common widgets, session state and callbacks."""

import datetime

import streamlit as st

st.title("Hello 👋")
st.markdown(
    "The same script runs on **Streamlit** and on **Blitnoï**: only the import changes."
)

name = st.text_input("Your name", "world")
st.write(f"Hello, {name}!")

left, right = st.columns(2)
with left:
    number = st.slider("Pick a number", 0, 100, 42)
    st.write("Its square is", number * number)
    birthday = st.date_input("Your birthday", datetime.date(2000, 1, 1))
    st.write("You are", (datetime.date.today() - birthday).days, "days old.")
with right:
    color = st.color_picker("Favorite color", "#FF4B4B")
    flavor = st.radio(
        "Ice cream", ["Vanilla", "Chocolate", "Strawberry"], horizontal=True
    )
    st.markdown(f"{flavor} ice cream, in `{color}`.")
    toppings = st.multiselect(
        "Toppings", ["Nuts", "Sprinkles", "Caramel", "Fruit"], ["Caramel"]
    )
    st.write("With", ", ".join(toppings) or "nothing on top")

st.divider()
st.subheader("A counter in session state")

if "count" not in st.session_state:
    st.session_state.count = 0


def add(step: int) -> None:
    st.session_state.count += step


def reset() -> None:
    st.session_state.count = 0


buttons = st.container(horizontal=True)
buttons.button("+1", on_click=add, args=(1,))
buttons.button("+10", on_click=add, args=(10,))
buttons.button("Reset", on_click=reset, type="primary")
st.metric("Count", st.session_state.count)

st.divider()
size = st.pills("Size", ["S", "M", "L", "XL"], default="M")
mood = st.feedback("faces")
if st.toggle("Show my choices"):
    st.json({"name": name, "number": number, "size": size, "mood": mood})
