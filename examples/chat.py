# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A chat that streams its answers, with its history in session state."""

import random
import time

import streamlit as st

st.title("💬 Echo chat")
st.caption("A bot that answers by repeating you, one word at a time.")

if "messages" not in st.session_state:
    st.session_state.messages = [
        {"role": "assistant", "content": "Hello! Say something and I will echo it."}
    ]

with st.sidebar:
    delay = st.slider("Seconds per word", 0.0, 0.3, 0.05)
    if st.button("Clear the conversation"):
        st.session_state.messages = st.session_state.messages[:1]

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])


def answer(prompt: str):
    opening = random.choice(["You said:", "I heard:", "Echo:"])
    for word in f"{opening} *{prompt}*".split():
        yield word + " "
        time.sleep(delay)


if prompt := st.chat_input("Your message"):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)
    with st.chat_message("assistant"):
        response = st.write_stream(answer(prompt))
    st.session_state.messages.append({"role": "assistant", "content": response})
