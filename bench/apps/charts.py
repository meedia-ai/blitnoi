# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A chart app: built-in charts, Altair and Plotly, over up to 2,000 points."""

import altair as alt
import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st

st.title("Signals")
points = st.slider("Points", 100, 2000, 1000, step=100)

rng = np.random.default_rng(1)
steps = np.arange(points)
signals = pd.DataFrame(
    {
        "sine": np.sin(steps / 50),
        "cosine": np.cos(steps / 50),
        "noise": rng.normal(0, 0.3, points),
    }
)
st.line_chart(signals)
st.area_chart(signals[["sine", "cosine"]])
st.bar_chart(signals.iloc[::50])

scatter = pd.DataFrame(
    {
        "x": rng.normal(size=points),
        "y": rng.normal(size=points),
        "group": rng.choice(["A", "B", "C"], points),
    }
)
st.scatter_chart(scatter, x="x", y="y", color="group")
st.altair_chart(
    alt.Chart(scatter).mark_circle(opacity=0.6).encode(x="x", y="y", color="group")
)
st.plotly_chart(px.histogram(scatter, x="x", color="group", nbins=40))
st.caption("bench:done")
