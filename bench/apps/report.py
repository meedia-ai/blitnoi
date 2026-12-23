# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A text-heavy report: 50 sections, about 200 elements."""

import streamlit as st

st.title("Quarterly report")
for section in range(1, 51):
    st.header(f"Section {section}")
    st.markdown(
        f"Paragraph with **bold** and *italic* text for section {section}. " * 3
    )
    st.code(f"def section_{section}():\n    return {section} ** 2")
    st.write("Value:", section * 1.5)
st.caption("bench:done")
