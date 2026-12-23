# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A data app: 10,000 cached orders, filtered by a slider, as metrics and tables."""

import numpy as np
import pandas as pd
import streamlit as st

CUSTOMERS = ["Ada", "Grace", "Alan", "Edsger", "Barbara", "Donald"]


@st.cache_data
def load_orders(rows: int = 10_000) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    return pd.DataFrame(
        {
            "order": np.arange(rows),
            "customer": rng.choice(CUSTOMERS, rows),
            "amount": rng.gamma(2.0, 50.0, rows).round(2),
            "quantity": rng.integers(1, 10, rows),
            "date": pd.date_range("2025-01-01", periods=rows, freq="h"),
        }
    )


st.title("Orders")
orders = load_orders()
minimum = st.slider("Minimum amount", 0, 300, 50)
selected = orders[orders["amount"] >= minimum]

orders_column, revenue_column, average_column = st.columns(3)
orders_column.metric("Orders", f"{len(selected):,}")
revenue_column.metric("Revenue", f"${selected['amount'].sum():,.0f}")
average_column.metric("Average", f"${selected['amount'].mean():,.2f}")

st.dataframe(
    selected,
    hide_index=True,
    column_config={
        "amount": st.column_config.NumberColumn("Amount", format="dollar"),
        "date": st.column_config.DatetimeColumn("Date", format="YYYY-MM-DD HH:mm"),
    },
)
st.table(selected.groupby("customer")[["amount", "quantity"]].sum())
st.caption("bench:done")
