# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Side margins that the viewer picks, set for each run by
st.set_page_config (Blitnoï extension, docs/specs/speci_issue_6336.md).

    uv run blitnoi run examples/bn-ext/margins_presets.py

The options set margins for every run instead, and a run's
st.set_page_config overrides them for that run:

    uv run blitnoi run examples/bn-ext/margins_presets.py \
        --blitnoi.layout.marginLeft 0 --blitnoi.layout.marginRight 0
"""

import blitnoi as bn

# Pixels, a length in px or rem, or "auto" for Streamlit's own.
PRESETS = {
    "Streamlit's": {"margin_left": "auto", "margin_right": "auto"},
    "Compact": {"margin_left": 16, "margin_right": 16},
    "Roomy": {"margin_left": "6rem", "margin_right": "6rem"},
}

# The page's settings come first in a run: the choice is read from the
# session state, where the radio below keeps it.
preset = bn.session_state.get("preset", "Compact")
bn.set_page_config(page_title="Margin presets", layout="wide", **PRESETS[preset])

bn.title("Margin presets")
bn.radio("Margins", list(PRESETS), index=1, key="preset", horizontal=True)
arguments = ", ".join(f"{name}={value!r}" for name, value in PRESETS[preset].items())
bn.code(f'st.set_page_config(layout="wide", {arguments})', language="python")

columns = bn.columns(3)
for number, column in enumerate(columns, start=1):
    with column.container(border=True):
        bn.subheader(f"Card {number}")
        bn.write(
            "Change the preset: the space around the cards follows, while "
            "the cards keep their layout."
        )
