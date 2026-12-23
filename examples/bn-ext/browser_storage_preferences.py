# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A page that remembers its viewer: the chart's settings and an unsent note
stay in the browser's local storage, and come back after a reload, with no
account and no database (Blitnoï extension, docs/specs/speci_issue_5105.md)."""

from datetime import timedelta

import numpy as np
import pandas as pd

import blitnoi as bn

ls = bn.ext.local_storage
DEFAULTS = {"metric": "Revenue", "window": 7, "smooth": True}

bn.title("Sales, as you left them")

if not ls.ready:
    # The first run in the life of the server, before the browser has sent
    # its keys: a placeholder rather than a flash of the defaults, which the
    # rerun with the browser's keys replaces.
    bn.caption("Loading your settings...")
    bn.stop()

if not ls.available:
    bn.warning(
        "This browser does not keep local storage (a private window, or a "
        "blocked frame): your settings last until the page is closed."
    )

# The settings are one JSON value: a dict, read with its defaults. They seed
# the widgets' keys once per session, rather than their `value`: a widget
# whose `value` changed is a new widget, which would drop the viewer's next
# change.
settings = {**DEFAULTS, **ls.get("settings", {})}
for name, value in settings.items():
    bn.session_state.setdefault(name, value)


def forget() -> None:
    ls.clear()
    for name, value in DEFAULTS.items():
        bn.session_state[name] = value


with bn.sidebar:
    metric = bn.radio("Metric", ["Revenue", "Orders"], key="metric")
    window = bn.slider("Rolling window, in days", 1, 30, key="window")
    smooth = bn.toggle("Smooth", key="smooth")
    chosen = {"metric": metric, "window": window, "smooth": smooth}
    if chosen != settings:
        # Written now, read back by this run and every later one; the
        # browser applies it once the run ends.
        ls["settings"] = chosen
    bn.button("Forget my settings", icon=":material/restart_alt:", on_click=forget)

rng = np.random.default_rng(3)
days = pd.date_range("2025-01-01", periods=120, freq="D")
sales = pd.DataFrame(
    {
        "Revenue": rng.gamma(9, 110, len(days)).round(2),
        "Orders": rng.poisson(40, len(days)),
    },
    index=days,
)
series = sales[metric]
if smooth:
    series = series.rolling(window).mean()
bn.line_chart(series, y_label=metric)

bn.subheader("A note for later")
# The draft is kept a week after it was last touched: `expires_in` makes it
# read as absent afterwards, and the browser drops it.
bn.session_state.setdefault("note", ls.get("note", ""))
note = bn.text_area("Note", key="note", placeholder="Unsent notes stay here")
if note != ls.get("note", ""):
    if note:
        ls.set("note", note, expires_in=timedelta(days=7))
    else:
        del ls["note"]
bn.caption(
    f"This browser keeps {len(ls)} value(s) for this app: {', '.join(sorted(ls))}."
    if len(ls)
    else "This browser keeps nothing for this app yet."
)
