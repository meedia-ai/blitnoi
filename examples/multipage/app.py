# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A multipage app: pages from files and from a function, in sections."""

import streamlit as st


def about() -> None:
    st.title("ℹ️ About")
    st.write("This page is a function, defined in the entry script.")
    st.page_link("home.py", label="Back home", icon="🏠")


page = st.navigation(
    {
        "Main": [
            st.Page("home.py", title="Home", icon="🏠", default=True),
            st.Page("counter.py", title="Counter", icon="🔢"),
        ],
        "Info": [st.Page(about, title="About", icon="ℹ️")],
    }
)

# Elements outside the page show on every page.
st.sidebar.caption(f"Current page: {page.title}")
page.run()
