# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A large table: up to 200,000 cached sensor readings, shown whole in
st.dataframe and charted point by point. A slider sets how many rows."""

import numpy as np
import pandas as pd
import streamlit as st

SENSORS = ["north", "south", "east", "west"]


@st.cache_data
def load_readings(rows: int = 200_000) -> pd.DataFrame:
    """Made-up readings, one a minute."""
    rng = np.random.default_rng(4)
    return pd.DataFrame(
        {
            "time": pd.date_range("2026-01-01", periods=rows, freq="min"),
            "sensor": rng.choice(SENSORS, rows),
            "temperature": 15 + rng.normal(0, 0.05, rows).cumsum(),
            "pressure": 1013 + rng.normal(0, 0.02, rows).cumsum(),
            "humidity": rng.uniform(30, 90, rows).round(1),
            "ok": rng.random(rows) > 0.01,
        }
    )


st.title("Sensors")
rows = st.slider("Rows", 10_000, 200_000, 100_000, step=10_000)
readings = load_readings().tail(rows)

st.dataframe(readings, hide_index=True)
st.line_chart(readings, x="time", y=["temperature", "pressure"])
st.caption("bench:done")
