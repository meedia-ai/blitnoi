# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A sales dashboard: sidebar filters, caching, metrics, charts and a table."""

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Sales dashboard", page_icon="📊", layout="wide")

REGIONS = ["North", "South", "East", "West"]
PRODUCTS = ["Widget", "Gadget", "Gizmo", "Doohickey"]


@st.cache_data
def load_sales(days: int = 365) -> pd.DataFrame:
    """One year of made-up daily sales, per region and product."""
    rng = np.random.default_rng(42)
    dates = pd.date_range("2025-01-01", periods=days, freq="D")
    rows = []
    for region_index, region in enumerate(REGIONS):
        for product_index, product in enumerate(PRODUCTS):
            trend = np.linspace(100, 100 + 40 * (region_index + 1), days)
            season = 20 * np.sin(np.arange(days) / 58 + product_index)
            units = np.maximum(trend + season + rng.normal(0, 12, days), 0).round()
            price = 10 + 5 * product_index
            rows.append(
                pd.DataFrame(
                    {
                        "date": dates,
                        "region": region,
                        "product": product,
                        "units": units.astype(int),
                        "revenue": units * price,
                    }
                )
            )
    return pd.concat(rows, ignore_index=True)


sales = load_sales()

with st.sidebar:
    st.header("Filters")
    regions = st.multiselect("Regions", REGIONS, REGIONS)
    products = st.pills("Products", PRODUCTS, default=PRODUCTS, selection_mode="multi")
    start, end = st.slider(
        "Period",
        min_value=sales["date"].min().date(),
        max_value=sales["date"].max().date(),
        value=(sales["date"].min().date(), sales["date"].max().date()),
        format="MMM D",
    )
    measure = st.segmented_control("Measure", ["revenue", "units"], default="revenue")

measure = measure or "revenue"
selected = sales[
    sales["region"].isin(regions)
    & sales["product"].isin(products)
    & sales["date"].between(pd.Timestamp(start), pd.Timestamp(end))
]

st.title("📊 Sales dashboard")
if selected.empty:
    st.warning("No sales match these filters.")
    st.stop()

# Compare the last 30 days of the period with the 30 days before.
last = selected[selected["date"] > pd.Timestamp(end) - pd.Timedelta(days=30)]
previous = selected[
    selected["date"].between(
        pd.Timestamp(end) - pd.Timedelta(days=60),
        pd.Timestamp(end) - pd.Timedelta(days=30),
        inclusive="right",
    )
]
daily = selected.groupby("date")[measure].sum()
columns = st.columns(4, border=True)
columns[0].metric(
    "Revenue, last 30 days",
    f"${last['revenue'].sum():,.0f}",
    f"{last['revenue'].sum() - previous['revenue'].sum():,.0f}",
)
columns[1].metric(
    "Units, last 30 days",
    f"{last['units'].sum():,}",
    int(last["units"].sum() - previous["units"].sum()),
)
columns[2].metric(
    f"Daily {measure}",
    f"{daily.mean():,.0f}",
    chart_data=daily.tail(60).tolist(),
    chart_type="area",
)
columns[3].metric("Best region", selected.groupby("region")["revenue"].sum().idxmax())

trend, breakdown, correlation, data = st.tabs(
    ["Trend", "Breakdown", "Correlation", "Data"]
)
with trend:
    weekly = (
        selected.set_index("date")
        .groupby("region")[measure]
        .resample("W")
        .sum()
        .unstack(level=0)
    )
    st.line_chart(weekly, y_label=measure)
    st.area_chart(weekly, stack=True, y_label=measure)
with breakdown:
    by_product = selected.pivot_table(
        index="product", columns="region", values=measure, aggfunc="sum"
    )
    st.bar_chart(by_product, horizontal=True, x_label=measure)
with correlation:
    per_day = (
        selected.groupby(["date", "region"])[["units", "revenue"]].sum().reset_index()
    )
    chart = (
        alt.Chart(per_day)
        .mark_circle(opacity=0.6)
        .encode(
            x="units:Q",
            y="revenue:Q",
            color="region:N",
            tooltip=["date:T", "region:N", "units:Q", "revenue:Q"],
        )
        .interactive()
    )
    st.altair_chart(chart)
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
            "units": st.column_config.NumberColumn("Units", format="localized"),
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
        icon=":material/download:",
    )
