# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A sales dashboard in Arabic, on a page written from right to left (Blitnoï
extension, docs/specs/speci_issue_552.md).

    uv run blitnoi run examples/bn-ext/rtl_arabic.py \\
        --blitnoi.i18n.defaultLocale ar \\
        --blitnoi.i18n.setHtmlLang true \\
        --blitnoi.i18n.setHtmlDir true

With the three options, the page is served as <html lang="ar" dir="rtl">:
the browser puts the sidebar on the right, aligns the texts and the labels
to the right, and mirrors the controls it knows how to mirror. The numbers
and the dates come from bn.ext.i18n, formatted for Arabic.
"""

from datetime import date

import numpy as np
import pandas as pd

import blitnoi as bn

i18n = bn.ext.i18n

BRANCHES = ["الرياض", "جدة", "الدمام", "مكة"]

rng = np.random.default_rng(11)
days = pd.date_range("2026-01-01", periods=60, freq="D")
sales = pd.DataFrame(
    {branch: 200 + rng.normal(0.5, 4, len(days)).cumsum() for branch in BRANCHES},
    index=days,
).round(1)

with bn.sidebar:
    bn.header("الفروع")
    chosen = bn.multiselect("اختر الفروع", BRANCHES, default=BRANCHES)
    bn.caption(f"اللغة: {i18n.locale} · الاتجاه: {i18n.direction}")

bn.title("لوحة المبيعات")
bn.write(f"حتى {i18n.format_date(date(2026, 3, 1), style='full')}")

shown = sales[chosen] if chosen else sales
for column, branch in zip(
    bn.columns(max(len(shown.columns), 1)), shown.columns, strict=False
):
    last, week_ago = shown[branch].iloc[-1], shown[branch].iloc[-8]
    column.metric(
        branch,
        i18n.format_currency(float(last) * 1000, "SAR"),
        i18n.format_percent(float(last - week_ago) / float(week_ago), decimals=1),
    )

bn.line_chart(shown, height=260, alt="المبيعات اليومية لكل فرع")
bn.dataframe(
    shown.tail(7).sort_index(ascending=False),
    alt="مبيعات الأسبوع الأخير",
)

if hasattr(bn, "ext"):
    bn.caption(
        "What to look at: the sidebar is on the right and the labels are "
        "right-aligned, which the browser does from the page's "
        "`dir=\"rtl\"`. The chart's axes and the grid's columns keep their "
        "left-to-right order: chart libraries ignore the direction. Without "
        "`blitnoi.i18n.setHtmlDir`, only the text inside a "
        "`bn.html('<p dir=\"rtl\">…</p>')` would flip."
    )
