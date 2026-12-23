# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""What each command of Blitnoï's Python costs a script, in a warm run.

    uv run python bench/bench_commands.py
    uv run python bench/bench_commands.py --only chart --samples 10

An AppTest runs a script that calls each command in a loop and times the
calls with `perf_counter`, so that the runner, the test harness and the
transport are outside the measurement; the script's own data is built
before the loop. Each command's figure is the least of its samples, the
cost of the command when nothing else runs, over several runs of the
script. Set PYTHONPATH to another checkout's `python` directory to compare
implementations; both need the same extension build.

The Rust side does its part inside some of these figures: the delta queue
takes each element, and hashes the data of a dataframe or chart.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from blitnoi.testing.v1 import AppTest

SCRIPT = """
import datetime
import json
import os
import time

import numpy as np
import pandas as pd

import blitnoi as st

K = int(os.environ["BENCH_COMMANDS_SAMPLES"])
only = os.environ.get("BENCH_COMMANDS_ONLY", "")
rng = np.random.default_rng(1)
n = 1000
steps = np.arange(n)
signals = pd.DataFrame(
    {"sine": np.sin(steps / 50), "cosine": np.cos(steps / 50), "noise": rng.normal(0, 0.3, n)}
)
scatter = pd.DataFrame(
    {"x": rng.normal(size=n), "y": rng.normal(size=n), "group": rng.choice(["A", "B", "C"], n)}
)
weeks = pd.date_range("2025-01-01", periods=52, freq="W", name="date")
weekly = pd.DataFrame({"North": rng.normal(100, 10, 52), "South": rng.normal(100, 10, 52)}, index=weeks)
by_product = pd.DataFrame(
    {"North": [1.0, 2.0, 3.0, 4.0], "South": [2.0, 3.0, 4.0, 5.0]},
    index=pd.Index(["A", "B", "C", "D"], name="product"),
)
orders = pd.DataFrame(
    {
        "order": np.arange(10_000),
        "customer": rng.choice(["Ada", "Grace", "Alan"], 10_000),
        "amount": rng.gamma(2.0, 50.0, 10_000).round(2),
        "quantity": rng.integers(1, 10, 10_000),
        "date": pd.date_range("2025-01-01", periods=10_000, freq="h"),
    }
)
orders_100 = orders.head(100)
totals = orders_100.groupby("customer")[["amount", "quantity"]].sum()
notes = pd.DataFrame({"note": ["Call back", "Ship Monday"], "done": [False, True]})


def unique(prefix):
    return prefix + str(time.perf_counter_ns())


cases = {
    "line_chart, 1,000 rows x 3 columns": lambda: st.line_chart(signals),
    "line_chart, 52 weeks x 2 columns": lambda: st.line_chart(weekly, y_label="units"),
    "area_chart, 1,000 rows x 2 columns": lambda: st.area_chart(signals[["sine", "cosine"]]),
    "bar_chart, 20 rows x 3 columns": lambda: st.bar_chart(signals.iloc[::50]),
    "bar_chart, horizontal, 4 rows x 2 columns": lambda: st.bar_chart(
        by_product, horizontal=True, x_label="units"
    ),
    "scatter_chart, x, y and color": lambda: st.scatter_chart(
        scatter, x="x", y="y", color="group"
    ),
    "dataframe, 10,000 rows x 5 columns": lambda: st.dataframe(orders, hide_index=True),
    "dataframe, 100 rows x 5 columns": lambda: st.dataframe(orders_100),
    "data_editor, 2 rows x 2 columns": lambda: st.data_editor(notes, key=unique("editor")),
    "table, 3 rows x 2 columns": lambda: st.table(totals),
    "write, a 100-row dataframe": lambda: st.write(orders_100),
    "image, 10 x 10 pixels": lambda: st.image(np.zeros((10, 10, 3), dtype=np.uint8)),
    "metric, with a sparkline": lambda: st.metric(
        "m", "1", chart_data=list(range(60)), chart_type="area"
    ),
    "json": lambda: st.json({"a": 1, "b": [1, 2, 3], "c": {"d": "e"}}),
    "markdown": lambda: st.markdown("hello **world**"),
    "text": lambda: st.text("hello"),
    "columns(4)": lambda: st.columns(4, border=True),
    "tabs(3)": lambda: st.tabs(["a", "b", "c"]),
    "slider": lambda: st.slider(unique("slider"), 0, 100, 50),
    "selectbox": lambda: st.selectbox(unique("select"), ["a", "b", "c"]),
    "multiselect": lambda: st.multiselect(unique("multi"), ["a", "b", "c"], ["a"]),
    "text_input": lambda: st.text_input(unique("text"), "x"),
    "date_input": lambda: st.date_input(unique("date")),
    "checkbox": lambda: st.checkbox(unique("check")),
    "button": lambda: st.button(unique("button")),
    "download_button": lambda: st.download_button(
        "d", "abc", file_name="x.csv", mime="text/csv", key=unique("download")
    ),
}
try:
    import altair as alt

    chart = alt.Chart(scatter).mark_circle(opacity=0.6).encode(x="x", y="y", color="group")
    cases["altair_chart, 1,000 points"] = lambda: st.altair_chart(chart)
except ImportError:
    pass
try:
    import plotly.express as px

    figure = px.histogram(scatter, x="x", color="group", nbins=40)
    cases["plotly_chart, a histogram"] = lambda: st.plotly_chart(figure, key=unique("plotly"))
except ImportError:
    pass


@st.cache_data
def cached(x):
    return orders


cached(3)
cases["cache_data, a hit on a 10,000-row frame"] = lambda: cached(3)

results = {}
for name, call in cases.items():
    if only and only not in name:
        continue
    samples = []
    for _ in range(K):
        started = time.perf_counter()
        call()
        samples.append(time.perf_counter() - started)
    results[name] = min(samples) * 1e6
with open(os.environ["BENCH_COMMANDS_OUT"], "w") as out:
    json.dump(results, out)
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", type=int, default=5, help="calls per run")
    parser.add_argument("--runs", type=int, default=4, help="runs of the script")
    parser.add_argument("--only", default="", help="commands whose name has this")
    parser.add_argument("--json", type=Path, help="where to write the results")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as directory:
        script = Path(directory) / "commands.py"
        script.write_text(SCRIPT, encoding="utf-8")
        out = Path(directory) / "results.json"
        os.environ["BENCH_COMMANDS_SAMPLES"] = str(args.samples)
        os.environ["BENCH_COMMANDS_ONLY"] = args.only
        os.environ["BENCH_COMMANDS_OUT"] = str(out)
        app = AppTest.from_file(str(script), default_timeout=300)
        best: dict[str, float] = {}
        try:
            for _ in range(args.runs + 1):  # The first run warms the caches.
                app.run()
                if app.exception:
                    raise SystemExit(f"The script failed:\n{app.exception[0].value}")
                for name, value in json.loads(out.read_text(encoding="utf-8")).items():
                    best[name] = min(best.get(name, value), value)
        finally:
            if app._session is not None:
                app._session.close()

    width = max(len(name) for name in best)
    print(f"{'command':{width}}  microseconds")
    for name, value in best.items():
        print(f"{name:{width}}  {value:12.1f}")
    if args.json:
        args.json.write_text(json.dumps(best, indent=1), encoding="utf-8")
        print(f"\nResults saved to {args.json}")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
