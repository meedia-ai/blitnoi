# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Plotly, Matplotlib, Graphviz and Vega-Lite charts."""

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st

st.title("📈 Plots")

rng = np.random.default_rng(1)
points = pd.DataFrame(
    {
        "x": rng.normal(0, 1, 300),
        "y": rng.normal(0, 1, 300),
        "group": rng.choice(["A", "B", "C"], 300),
    }
)
points["size"] = np.abs(points["x"] * points["y"]) * 10 + 2

st.header("Plotly, with selections", divider="gray")
figure = px.scatter(points, x="x", y="y", color="group", size="size")
event = st.plotly_chart(figure, on_select="rerun", selection_mode=("box", "lasso"))
selected = event.selection.point_indices
st.write(f"{len(selected)} point(s) selected with the box or lasso tools.")

st.header("Matplotlib", divider="gray")
bins = st.slider("Bins", 5, 60, 25)
fig, ax = plt.subplots(figsize=(8, 3))
ax.hist(points["x"], bins=bins, color="#FF4B4B", alpha=0.8)
ax.set_xlabel("x")
ax.set_ylabel("count")
st.pyplot(fig)

st.header("Graphviz", divider="gray")
st.graphviz_chart(
    """
    digraph {
        rankdir=LR
        browser -> "blitnoi-server" [label="WebSocket"]
        "blitnoi-server" -> session -> "script runner" -> python
        python -> session [label="deltas"]
    }
    """
)

st.header("Vega-Lite", divider="gray")
st.vega_lite_chart(
    points,
    {
        "mark": {"type": "bar", "tooltip": True},
        "encoding": {
            "x": {"field": "group", "type": "nominal"},
            "y": {"aggregate": "mean", "field": "size", "type": "quantitative"},
            "color": {"field": "group", "type": "nominal"},
        },
    },
)
