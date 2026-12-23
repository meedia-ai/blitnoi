# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A sales dashboard: sidebar filters, cached data, metrics, tabs, charts,
a table and a download."""

import numpy as np
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Sales dashboard", layout="wide")

REGIONS = ["North", "South", "East", "West"]
PRODUCTS = ["Widget", "Gadget", "Gizmo", "Doohickey"]


@st.cache_data
def load_sales(days: int = 365) -> pd.DataFrame:
    """One year of made-up daily sales, per region and product."""
    rng = np.random.default_rng(42)
    dates = pd.date_range("2025-01-01", periods=days, freq="D")
    frames = []
    for region_index, region in enumerate(REGIONS):
        for product_index, product in enumerate(PRODUCTS):
            trend = np.linspace(100, 100 + 40 * (region_index + 1), days)
            season = 20 * np.sin(np.arange(days) / 58 + product_index)
            units = np.maximum(trend + season + rng.normal(0, 12, days), 0).round()
            frames.append(
                pd.DataFrame(
                    {
                        "date": dates,
                        "region": region,
                        "product": product,
                        "units": units.astype(int),
                        "revenue": units * (10 + 5 * product_index),
                    }
                )
            )
    return pd.concat(frames, ignore_index=True)


sales = load_sales()
with st.sidebar:
    st.header("Filters")
    days = st.slider("Last days", 30, 365, 180)
    regions = st.multiselect("Regions", REGIONS, REGIONS)
    measure = st.radio("Measure", ["revenue", "units"], horizontal=True)

end = sales["date"].max()
selected = sales[
    (sales["date"] > end - pd.Timedelta(days=days)) & sales["region"].isin(regions)
]
last = selected[selected["date"] > end - pd.Timedelta(days=30)]
daily = selected.groupby("date")[measure].sum()

st.title("Sales dashboard")
columns = st.columns(4, border=True)
columns[0].metric("Revenue, last 30 days", f"${last['revenue'].sum():,.0f}")
columns[1].metric("Units, last 30 days", f"{last['units'].sum():,}")
columns[2].metric(
    f"Daily {measure}",
    f"{daily.mean():,.0f}",
    chart_data=daily.tail(60).tolist(),
    chart_type="area",
)
columns[3].metric("Best region", selected.groupby("region")["revenue"].sum().idxmax())

trend, breakdown, data = st.tabs(["Trend", "Breakdown", "Data"])
with trend:
    weekly = (
        selected.set_index("date")
        .groupby("region")[measure]
        .resample("W")
        .sum()
        .unstack(level=0)
    )
    st.line_chart(weekly, y_label=measure)
with breakdown:
    by_product = selected.pivot_table(
        index="product", columns="region", values=measure, aggfunc="sum"
    )
    st.bar_chart(by_product, horizontal=True, x_label=measure)
with data:
    summary = (
        selected.groupby(["region", "product"])
        .agg(units=("units", "sum"), revenue=("revenue", "sum"))
        .reset_index()
    )
    summary["share"] = summary["revenue"] / summary["revenue"].sum()
    st.dataframe(
        summary,
        hide_index=True,
        column_config={
            "revenue": st.column_config.NumberColumn("Revenue", format="dollar"),
            "share": st.column_config.ProgressColumn(
                "Share of revenue", format="percent", min_value=0, max_value=1
            ),
        },
    )
    st.download_button(
        "Download as CSV",
        summary.to_csv(index=False),
        file_name="sales.csv",
        mime="text/csv",
    )
st.caption("bench:done")
