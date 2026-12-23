# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An orders desk on a single page, with at least one widget of every kind,
as a real app arranges them: filters in the sidebar, metrics, a chart and a
paginated table of cached data, controls, a form, actions, attachments and a
chat."""

import datetime

import numpy as np
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Orders desk", layout="wide")

REGIONS = ["North", "South", "East", "West"]
PRODUCTS = ["Widget", "Gadget", "Gizmo", "Doohickey"]
PAGE_SIZE = 20
FIRST_DAY, LAST_DAY = datetime.date(2026, 1, 1), datetime.date(2026, 6, 30)


@st.cache_data
def load_orders(rows: int = 600) -> pd.DataFrame:
    """Made-up orders over the first half of 2026."""
    rng = np.random.default_rng(3)
    return pd.DataFrame(
        {
            "day": pd.date_range("2026-01-01", periods=rows, freq="7h"),
            "region": rng.choice(REGIONS, rows),
            "product": rng.choice(PRODUCTS, rows),
            "amount": rng.gamma(2.0, 60.0, rows).round(2),
            "quantity": rng.integers(1, 10, rows),
        }
    )


orders = load_orders()

with st.sidebar:
    st.header("Filters")
    region = st.selectbox("Region", ["All", *REGIONS])
    products = st.multiselect("Products", PRODUCTS, PRODUCTS)
    minimum = st.slider("Minimum amount", 0, 300, 20)
    period = st.date_input("Period", (FIRST_DAY, LAST_DAY), FIRST_DAY, LAST_DAY)
    detail = st.select_slider("Detail", ["Low", "Medium", "High"], "Medium")

# A range the user is still choosing has one end.
start, end = (period[0], period[-1]) if period else (FIRST_DAY, LAST_DAY)
selected = orders[(orders["amount"] >= minimum) & orders["product"].isin(products)]
if region != "All":
    selected = selected[selected["region"] == region]
days = selected["day"].dt.date
selected = selected[(days >= start) & (days <= end)]

st.title("Orders desk")
st.caption(
    f"{len(selected):,} orders match the filters, at the {detail.lower()} detail."
)
orders_metric, revenue_metric, average_metric = st.columns(3)
orders_metric.metric("Orders", f"{len(selected):,}")
revenue_metric.metric("Revenue", f"${selected['amount'].sum():,.0f}")
average_metric.metric(
    "Average", f"${selected['amount'].mean():,.2f}" if len(selected) else "–"
)

left, middle, right = st.columns(3)
with left:
    group = st.radio("Group by", ["region", "product"], horizontal=True)
    cumulative = st.toggle("Cumulative")
    averages = st.checkbox("Show averages", True)
with middle:
    frequency = st.segmented_control("Period", ["Day", "Week", "Month"], default="Week")
    tags = st.pills("Tags", ["urgent", "wholesale", "returns"], selection_mode="multi")
    top = st.number_input("Top orders", 1, 20, 5)
with right:
    rating = st.feedback("stars")
    accent = st.color_picker("Accent", "#2a78d6")
    with st.popover("Display"):
        opacity = st.slider("Opacity", 0.0, 1.0, 0.8)

chart_tab, table_tab, notes_tab = st.tabs(["Chart", "Table", "Notes"])
with chart_tab:
    if selected.empty:
        st.info("No order matches the filters.")
    else:
        rule = {"Day": "D", "Week": "W", "Month": "MS"}[frequency or "Week"]
        series = (
            selected.set_index("day")
            .groupby(group)["amount"]
            .resample(rule)
            .sum()
            .unstack(level=0)
            .fillna(0)
        )
        st.line_chart(series.cumsum() if cumulative else series)
        if averages:
            st.write(selected.groupby(group)["amount"].mean().round(2))
with table_tab:
    pages = max(1, -(-len(selected) // PAGE_SIZE))
    page = st.pagination(pages, key="page")
    st.dataframe(
        selected.iloc[(page - 1) * PAGE_SIZE : page * PAGE_SIZE], hide_index=True
    )
    st.table(
        selected.nlargest(int(top), "amount")[["day", "region", "product", "amount"]]
    )
with notes_tab:
    notes = st.data_editor(
        pd.DataFrame({"note": ["Call back", "Ship Monday"], "done": [False, True]}),
        hide_index=True,
    )

with st.expander("Profile"):
    with st.form("profile"):
        name = st.text_input("Name", "Ada")
        bio = st.text_area("Bio", "Mathematician and writer.")
        age = st.number_input("Age", 0, 120, 36)
        birthday = st.date_input("Birthday", datetime.date(1990, 12, 10))
        call = st.time_input("Call time", datetime.time(9, 30))
        meeting = st.datetime_input(
            "Next meeting",
            datetime.datetime(2026, 9, 15, 10, 0),  # noqa: DTZ001 (local time, as users type it)
        )
        newsletter = st.checkbox("Newsletter")
        saved = st.form_submit_button("Save")
    if saved:
        # Not under the form's key, which Streamlit keeps for the form.
        st.session_state.saved_profile = {
            "name": name,
            "bio": bio,
            "age": age,
            "birthday": str(birthday),
            "call": str(call),
            "meeting": str(meeting),
            "newsletter": newsletter,
        }
        st.success("Profile saved.")

refresh_column, download_column, link_column, menu_column = st.columns(4)
if refresh_column.button("Refresh"):
    st.toast("Refreshed")
download_column.download_button(
    "Download CSV", selected.to_csv(index=False), "orders.csv", "text/csv"
)
link_column.link_button("Documentation", "https://docs.streamlit.io")
with menu_column:
    action = st.menu_button("Actions", ["Share", "Export", "Archive"])
if action:
    st.toast(f"{action}: done")

with st.expander("Attachments"):
    st.file_uploader("Attach a file", type=["csv", "txt"])
    st.camera_input("Take a picture")
    st.audio_input("Record a message")

st.subheader("Assistant")
history = st.session_state.setdefault("chat", [])
if prompt := st.chat_input("Ask about the orders"):
    history.append(("user", prompt))
    history.append(
        (
            "assistant",
            f"{len(selected):,} orders match, for ${selected['amount'].sum():,.0f}.",
        )
    )
    del history[:-10]
for role, text in history:
    with st.chat_message(role):
        st.write(text)

st.json(
    {
        "region": region,
        "products": products,
        "minimum": minimum,
        "period": [str(start), str(end)],
        "group": group,
        "tags": tags,
        "rating": rating,
        "accent": accent,
        "opacity": opacity,
        "notes": len(notes),
        "profile": st.session_state.get("saved_profile", {}),
    },
    expanded=False,
)
st.caption("bench:done")
