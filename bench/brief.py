# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""One page of a run of bench/bench_apps.py, for a reader who will not read
its tables: what was compared, the figures that sum it up, each app's
latencies on one axis, what a session costs in memory, where Blitnoï gains
little, and how to do it again.

    python bench/brief.py bench/results/apps-<stamp>.json

writes apps-<stamp>.html next to the results: one file, with its styles
and no script but the one that shows a row's figures under the pointer, in
a light and a dark theme. --fragment leaves out the document around the
page, for a host that brings its own.
"""

from __future__ import annotations

import argparse
import html
import json
import math
from pathlib import Path

# The frameworks a run compares. The results of runs from when Blitnoï
# also served Streamlit's protocol have a third, blitnoi-session, which the
# page leaves out: "blitnoi" is then that protocol.
REFERENCE = "streamlit"
CONTROL = "streamlit-nodelay"
OURS = "blitnoi"
NAMES = {REFERENCE: "Streamlit", OURS: "Blitnoï"}
# Under this, an app is listed among those where Blitnoï gains little.
LITTLE = 1.5
# Within this of each other, two memory costs are said to be the same.
SAME = 1.05

STYLE = """
/* One column, read top to bottom: the claim, four figures, the chart of
   every app, the limits, the table, the method. */
:root {
  --page: #f9f9f7; --surface: #fcfcfb; --ink: #0b0b0b; --ink-2: #52514e;
  --muted: #898781; --grid: #e1e0d9; --axis: #c3c2b7;
  --border: rgba(11, 11, 11, 0.10);
  --blitnoi: #2a78d6; --streamlit: #eb6834;
  --link: #1c5cab;
  --sans: system-ui, -apple-system, "Segoe UI", sans-serif;
  --mono: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --page: #0d0d0d; --surface: #1a1a19; --ink: #f0efec; --ink-2: #c3c2b7;
    --muted: #898781; --grid: #2c2c2a; --axis: #383835;
    --border: rgba(255, 255, 255, 0.10);
    --blitnoi: #3987e5; --streamlit: #d95926;
    --link: #86b6ef;
    color-scheme: dark;
  }
}
:root[data-theme="dark"] {
  --page: #0d0d0d; --surface: #1a1a19; --ink: #f0efec; --ink-2: #c3c2b7;
  --muted: #898781; --grid: #2c2c2a; --axis: #383835;
  --border: rgba(255, 255, 255, 0.10);
  --blitnoi: #3987e5; --streamlit: #d95926;
  --link: #86b6ef;
  color-scheme: dark;
}
body {
  background: var(--page); color: var(--ink); font: 15px/1.55 var(--sans);
  padding-block: 40px 64px;
  padding-left: max(16px, env(safe-area-inset-left, 0px));
  padding-right: max(16px, env(safe-area-inset-right, 0px));
}
main { max-width: 920px; margin: 0 auto; display: grid; gap: 40px; }
main > * { min-width: 0; }
header { display: grid; gap: 12px; }
.eyebrow {
  font-size: 12px; letter-spacing: 0.08em; text-transform: uppercase;
  color: var(--muted);
}
h1 {
  font-size: clamp(26px, 4.4vw, 38px); line-height: 1.15; font-weight: 650;
  margin: 0; text-wrap: balance; letter-spacing: -0.01em;
}
h2 {
  font-size: 19px; line-height: 1.3; font-weight: 650; margin: 0;
  text-wrap: balance;
}
p { margin: 0; max-width: 68ch; }
.lede { font-size: 17px; color: var(--ink-2); }
.note { color: var(--ink-2); font-size: 14px; }
section { display: grid; gap: 10px; }
code { font: 13px var(--mono); }
a { color: var(--link); }

.tiles {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 1px; background: var(--grid); border: 1px solid var(--border);
  border-radius: 10px; overflow: hidden;
}
.tile {
  background: var(--surface); padding: 16px 20px 18px; display: grid;
  gap: 2px; align-content: start;
}
.tile .label { font-size: 13px; color: var(--ink-2); }
.tile .value { font-size: 32px; font-weight: 650; line-height: 1.2; }
.tile .detail { font-size: 13px; color: var(--muted); }

.chart {
  margin-top: 6px; background: var(--surface); border: 1px solid var(--border);
  border-radius: 10px; padding: 20px 20px 14px; display: grid; gap: 10px;
}
.legend { display: flex; flex-wrap: wrap; gap: 6px 18px; font-size: 13px; }
.legend span { display: inline-flex; align-items: center; gap: 7px; }
.dot {
  width: 11px; height: 11px; border-radius: 50%; flex: none;
  box-shadow: 0 0 0 2px var(--surface);
}
.dot.blitnoi { background: var(--blitnoi); }
.dot.streamlit { background: var(--streamlit); }
.rows { display: grid; }
.row {
  display: grid; grid-template-columns: minmax(120px, 190px) 1fr 86px;
  align-items: center; gap: 12px; padding: 0 6px; border-radius: 6px;
}
.row:hover, .row:focus-visible {
  background: color-mix(in srgb, var(--grid) 45%, transparent); outline: none;
}
.row .name { font-size: 14px; overflow-wrap: anywhere; }
.row .name small { display: block; color: var(--muted); font-size: 12px; }
.row .ratio {
  text-align: right; font-weight: 650; font-variant-numeric: tabular-nums;
}
.row .ratio small {
  display: block; font-weight: 400; color: var(--muted); font-size: 12px;
}
.track { position: relative; height: 46px; margin: 0 58px; }
.track .tick {
  position: absolute; top: 0; bottom: 0; width: 1px; background: var(--grid);
}
.track .link {
  position: absolute; top: 22px; height: 2px; background: var(--axis);
}
.track .dot { position: absolute; top: 17.5px; margin-left: -5.5px; }
.track .at {
  position: absolute; top: 13px; font-size: 12px; color: var(--ink-2);
  font-variant-numeric: tabular-nums; white-space: nowrap;
}
.track .at.low { transform: translateX(calc(-100% - 11px)); }
.track .at.high { margin-left: 11px; }
.axis { height: 22px; }
.axis .track { height: 22px; }
.axis .label {
  position: absolute; top: 4px; transform: translateX(-50%);
  font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.axis-title { font-size: 12px; color: var(--muted); text-align: center; }
@media (max-width: 620px) {
  .row { grid-template-columns: 1fr auto; padding-top: 8px; }
  .row .track { grid-column: 1 / -1; grid-row: 2; }
  .axis.row { padding-top: 0; }
  .axis .name, .axis .ratio { display: none; }
}
#tip {
  position: fixed; z-index: 5; pointer-events: none; max-width: 300px;
  background: var(--ink); color: var(--page); border-radius: 6px;
  padding: 8px 10px; font-size: 12.5px; line-height: 1.45;
}

.scroll { overflow-x: auto; margin-top: 4px; }
table { border-collapse: collapse; width: 100%; font-size: 13.5px; }
th, td {
  padding: 7px 10px; text-align: right; white-space: nowrap;
  border-bottom: 1px solid var(--grid); font-variant-numeric: tabular-nums;
}
th {
  font-weight: 600; color: var(--ink-2); vertical-align: bottom;
  white-space: normal; min-width: 64px;
}
th:first-child, td:first-child { text-align: left; padding-left: 0; }
td small { color: var(--muted); }
td.say, th.say { white-space: normal; text-align: left; min-width: 200px; }
.facts { display: grid; grid-template-columns: max-content 1fr; gap: 6px 18px; }
.facts dt { color: var(--muted); font-size: 13.5px; }
.facts dd { margin: 0; font-size: 13.5px; overflow-wrap: anywhere; }
@media (max-width: 520px) {
  .facts { grid-template-columns: 1fr; gap: 2px; }
  .facts dd { margin-bottom: 8px; }
}
ul { margin: 0; padding-left: 20px; display: grid; gap: 6px; max-width: 68ch; }
pre {
  margin: 0; padding: 12px 14px; background: var(--surface);
  border: 1px solid var(--border); border-radius: 8px; overflow-x: auto;
  font: 13px/1.5 var(--mono);
}
"""

SCRIPT = """
(() => {
  const tip = document.getElementById("tip");
  const show = (row, x, y) => {
    tip.textContent = row.dataset.tip;
    tip.hidden = false;
    const box = tip.getBoundingClientRect();
    tip.style.left = Math.max(8, Math.min(x + 14, innerWidth - box.width - 8)) + "px";
    tip.style.top = Math.max(8, y - box.height - 12) + "px";
  };
  for (const row of document.querySelectorAll(".row[data-tip]")) {
    row.addEventListener("pointermove", (e) => show(row, e.clientX, e.clientY));
    row.addEventListener("pointerleave", () => { tip.hidden = true; });
    row.addEventListener("focus", () => {
      const box = row.getBoundingClientRect();
      show(row, box.left + 40, box.top);
    });
    row.addEventListener("blur", () => { tip.hidden = true; });
  }
})();
"""


def _ms(seconds: float) -> str:
    value = seconds * 1000
    if value >= 100:
        return f"{value:,.0f} ms"
    return f"{value:.1f} ms" if value >= 10 else f"{value:.2g} ms"


def _times(ratio: float) -> str:
    return f"×{ratio:.0f}" if ratio >= 9.95 else f"×{ratio:.1f}"


def _geometric_mean(values: list[float]) -> float:
    return math.exp(sum(math.log(value) for value in values) / len(values))


def _e(text: object) -> str:
    return html.escape(str(text))


class App:
    """What a run says of one app."""

    def __init__(self, name: str, result: dict) -> None:
        self.name = name
        self.result = result
        self.frameworks = result["frameworks"]
        self.comparisons = result["comparisons"]

    def median(self, framework: str) -> float:
        return self.frameworks[framework]["seconds"]["median"]

    def of(self, framework: str, key: str) -> float | None:
        """A figure of a framework; None when the run did not measure it."""
        return self.frameworks.get(framework, {}).get(key)

    def against(self, reference: str = REFERENCE, ours: str = OURS) -> dict:
        return self.comparisons.get(f"{ours} vs {reference}", {})

    def ratio(self, reference: str = REFERENCE, ours: str = OURS) -> float:
        return self.against(reference, ours)["latency"]["ratio"]

    @property
    def title(self) -> str:
        """The app's name, with its rows when its dataset was grown."""
        name, _, rows = self.name.rpartition("/")[2].partition("@")
        return f"{name}, {int(rows):,} rows" if rows else name

    @property
    def origin(self) -> str:
        """Where the app comes from: its repository, or the account that
        holds it when the repository has the app's own name."""
        repository = self.result["source"].split(" at ")[0]
        owner, _, name = repository.removeprefix("https://github.com/").partition("/")
        mine = self.name.rpartition("/")[2].partition("@")[0]
        return f"github.com/{owner}" if name == mine else f"{owner}/{name}"


def _kib(size: float | None) -> str:
    if size is None:
        return "–"
    kib = size / 1024
    return f"{kib / 1024:,.1f} MiB" if kib >= 1024 else f"{kib:,.0f} KiB"


def _mb(size: float | None) -> str:
    return "–" if size is None else f"{size / 2**20:,.0f} MB"


def _less(ratio: float | None) -> str:
    """×1.9 less, or ×1.3 more when it is the other way round."""
    if not ratio:
        return "–"
    return f"{_times(ratio)} less" if ratio >= 1 else f"{_times(1 / ratio)} more"


def _scale(values: list[float], unit: float) -> tuple[float, list[float]]:
    """A linear axis from zero that holds `values`: its end, and round
    ticks of `unit` from zero to it, five at most."""
    top = max(values) / unit
    step = 10 ** math.floor(math.log10(top)) if top > 0 else 1
    for factor in (0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10):
        if top / (step * factor) <= 4:
            step *= factor
            break
    ticks = [index * step * unit for index in range(math.ceil(top / step) + 1)]
    if ticks[-1] < max(values) * 1.04:
        ticks.append(ticks[-1] + step * unit)
    return ticks[-1], ticks


def _tick_ms(seconds: float) -> str:
    """An axis tick in milliseconds, or in seconds from one second."""
    if not seconds:
        return "0"
    if seconds >= 1:
        return f"{seconds:,.4g} s"
    return f"{seconds * 1000:.4g} ms"


def _dumbbells(rows: list[dict], unit: float, show, tick, caption: str) -> str:
    """One row per app, its frameworks as marks on one axis from zero.
    A row has a title, an origin, the value of each framework, what its
    right-hand cell says, and what the pointer shows."""
    marks_of = [name for name in NAMES if any(name in row["values"] for row in rows)]
    high, ticks = _scale(
        [value for row in rows for value in row["values"].values()], unit
    )

    def at(value: float) -> float:
        return 100 * value / high

    grid = "".join(f'<i class="tick" style="left:{at(t):.2f}%"></i>' for t in ticks)
    drawn = []
    for row in rows:
        values = row["values"]
        left, right = min(values.values()), max(values.values())
        marks = [
            (
                f'<i class="link" style="left:{at(left):.2f}%;'
                f'width:{at(right) - at(left):.2f}%"></i>'
            )
        ]
        for name, value in values.items():
            kind = {REFERENCE: "streamlit", OURS: "blitnoi"}[name]
            marks.append(f'<i class="dot {kind}" style="left:{at(value):.2f}%"></i>')
        # The two ends are labelled, each on its outer side, where no other
        # mark is.
        for value, side in ((left, "low"), (right, "high")):
            marks.append(
                f'<span class="at {side}" style="left:{at(value):.2f}%">'
                f"{show(value)}</span>"
            )
        drawn.append(
            f'<div class="row" tabindex="0" data-tip="{_e(row["tip"])}">'
            f'<div class="name">{_e(row["title"])}<small>{_e(row["origin"])}</small>'
            f'</div><div class="track">{grid}{"".join(marks)}</div>'
            f'<div class="ratio">{row["cell"]}</div></div>'
        )
    labels = "".join(
        f'<span class="label" style="left:{at(t):.2f}%">{tick(t)}</span>' for t in ticks
    )
    legend = "".join(
        f'<span><i class="dot {kind}"></i>{_e(NAMES[name])}</span>'
        for name, kind in ((OURS, "blitnoi"), (REFERENCE, "streamlit"))
        if name in marks_of
    )
    return (
        f'<div class="chart"><div class="legend">{legend}</div>'
        f'<div class="rows">{"".join(drawn)}'
        '<div class="row axis"><div class="name"></div>'
        f'<div class="track">{labels}</div><div class="ratio"></div></div></div>'
        f'<div class="axis-title">{caption}</div></div>'
    )


def _latency_chart(apps: list[App]) -> str:
    rows = []
    for app in apps:
        latency = app.against()["latency"]
        values = {REFERENCE: app.median(REFERENCE), OURS: app.median(OURS)}
        tip = (
            f"{app.title}: Blitnoï {_ms(values[OURS])}, Streamlit "
            f"{_ms(values[REFERENCE])} at the median of {app.result['compared']} "
            f"interactions. {_times(latency['ratio'])} sooner, 95 % interval "
            f"{latency['low']:.1f} to {latency['high']:.1f}."
        )
        rows.append(
            {
                "title": app.title,
                "origin": app.origin,
                "values": values,
                "tip": tip,
                "cell": f"{_times(latency['ratio'])}<small>{latency['low']:.1f} to "
                f"{latency['high']:.1f}</small>",
            }
        )
    return _dumbbells(
        rows,
        0.001,
        _ms,
        _tick_ms,
        "Time to answer an interaction, median. On the "
        "right: how many times sooner Blitnoï answers than Streamlit, with its "
        "95 % interval.",
    )


def _memory_chart(apps: list[App]) -> str:
    key = "memory_per_session_bytes"
    rows = []
    for app in apps:
        values = {name: app.of(name, key) for name in (REFERENCE, OURS)}
        values = {name: value for name, value in values.items() if value and value > 0}
        if REFERENCE not in values or OURS not in values:
            continue
        tip = f"{app.title}, memory per open session: " + ", ".join(
            f"{NAMES[name]} {_kib(value)}" for name, value in values.items()
        )
        ratio = values[REFERENCE] / values[OURS]
        rows.append(
            {
                "title": app.title,
                "origin": app.origin,
                "values": values,
                "tip": tip + ".",
                "cell": (
                    f"{_less(ratio)}<small>than Streamlit</small>"
                    if _apart(app.against())
                    else "same<small>as Streamlit</small>"
                ),
            }
        )
    if not rows:
        return ""
    return _dumbbells(
        rows,
        1024,
        _kib,
        _kib,
        "Memory the server holds per open session: "
        "the slope between two sizes of a crowd. On the right: Blitnoï "
        "against Streamlit, said the same when the two measures do not "
        "tell apart.",
    )


def _html_table(head: list[str], rows: list[list[str]], say: bool = False) -> str:
    """A table; with `say`, its last column is a sentence, which wraps."""

    def cells(tag: str, row: list[str]) -> str:
        last = len(row) - 1
        return "".join(
            f"<{tag} class='say'>{cell}</{tag}>"
            if say and index == last
            else f"<{tag}>{cell}</{tag}>"
            for index, cell in enumerate(row)
        )

    return (
        '<div class="scroll"><table><thead><tr>'
        + cells("th", [_e(title) for title in head])
        + "</tr></thead><tbody>"
        + "".join(f"<tr>{cells('td', row)}</tr>" for row in rows)
        + "</tbody></table></div>"
    )


def _interval(latency: dict) -> str:
    return (
        f"{_times(latency['ratio'])} <small>{latency['low']:.1f} to "
        f"{latency['high']:.1f}</small>"
    )


def _latency_table(apps: list[App], control: bool) -> str:
    head = ["App", "Streamlit"]
    head += ["Streamlit, NODELAY on"] if control else []
    head += ["Blitnoï", "Sooner", "Compared, same page"]
    rows = []
    for app in apps:
        cells = [_e(app.title), _ms(app.median(REFERENCE))]
        cells += [_ms(app.median(CONTROL))] if control else []
        cells += [_ms(app.median(OURS)), _interval(app.against()["latency"])]
        cells.append(
            f"{app.result['compared']} <small>of {app.result['steps']}</small>, "
            f"{app.result['same_page']}"
        )
        rows.append(cells)
    return _html_table(head, rows)


def _cost_table(apps: list[App]) -> str:
    """What a server spends: CPU per interaction, memory once the app is
    loaded and per open session."""
    names = [REFERENCE, OURS]
    short = {REFERENCE: "Streamlit", OURS: "Blitnoï"}
    head = ["App"]
    for title in (
        "CPU per interaction",
        "Memory per open session",
        "Memory, app loaded",
    ):
        head += [f"{title}, {short[name]}" for name in names]
    rows = []
    for app in apps:
        cells = [_e(app.title)]
        cells += [_ms(app.of(name, "cpu_seconds_per_step") or 0) for name in names]
        cells += [_kib(app.of(name, "memory_per_session_bytes")) for name in names]
        cells += [_mb(app.of(name, "memory_loaded_bytes")) for name in names]
        rows.append(cells)
    return _html_table(head, rows)


def _apart(comparison: dict) -> float | None:
    """How many times less memory a session takes, when the two measures
    tell apart: by 15 % at least, and the slopes of the one's stretches all
    on one side of the other's when the run recorded them."""
    memory = comparison.get("memory")
    if not memory or not comparison.get("memory_apart", True):
        return None
    return memory if memory >= 1.15 or memory <= 1 / 1.15 else None


def _range(values: list[float]) -> str:
    return f"{_times(min(values))} to {_times(max(values))}"


def page(record: dict, source: str) -> str:
    """The page of a bench_apps.py record, without a document around it."""
    apps = [App(name, result) for name, result in record["apps"].items()]
    apps = [app for app in apps if app.against().get("latency")]
    apps.sort(key=lambda app: -app.ratio())
    control = all(CONTROL in app.frameworks for app in apps)
    environment = record["environment"]
    network = record.get("network")
    ratios = [app.ratio() for app in apps]
    cpus = [app.against()["cpu"] for app in apps]
    memories = [m for app in apps if (m := app.against().get("memory"))]
    compared = sum(app.result["compared"] for app in apps)
    same = sum(app.result["same_page"] for app in apps)
    mean, cpu_mean = _geometric_mean(ratios), _geometric_mean(cpus)
    tiles = [
        (
            "An interaction is answered sooner by",
            _times(mean),
            f"{_range(ratios)} over the {len(apps)} apps, geometric mean",
        ),
        (
            "It takes less server CPU by",
            _times(cpu_mean),
            f"{_range(cpus)} over the apps, geometric mean",
        ),
    ]
    if memories:
        memory_mean = _geometric_mean(memories)
        if 1 / SAME < memory_mean < SAME:
            claim = "An open session takes as much memory"
        else:
            claim = "An open session takes" + (
                " less memory by" if memory_mean >= 1 else " more memory by"
            )
        tiles.append(
            (
                claim,
                _times(memory_mean if memory_mean >= 1 else 1 / memory_mean),
                (
                    f"{_less(min(memories))} to {_less(max(memories))} over "
                    f"{len(memories)} apps, geometric mean"
                ),
            )
        )
    tiles.append(
        (
            "Interactions compared",
            f"{compared:,}",
            (
                f"{same:,} gave the same page on every framework, over {len(apps)} "
                "apps by the Streamlit team"
            ),
        )
    )
    little = [app for app in apps if app.ratio() < LITTLE]
    where = (
        f"{environment['cpu']}, {len(record['server_cpus'])} cores fixed at "
        f"{record['cpu_mhz'] / 1000:g} GHz for the servers"
        if record.get("server_cpus") and record.get("cpu_mhz")
        else f"{environment['cpu']}, {environment['cpus']} threads"
    )
    parts = [
        (
            "<header>"
            '<div class="eyebrow">Benchmark · real apps at a person\'s pace</div>'
            f"<h1>On Streamlit's own apps, Blitnoï answers {_times(mean)} sooner</h1>"
            f'<p class="lede">{len(apps)} apps that the Streamlit team wrote, served '
            "by Streamlit and by Blitnoï from the same files. One simulated user "
            "per framework changes a widget or a page about every second; every "
            "user makes the same choices, and each page they get is compared.</p>"
            f'<p class="note">Blitnoï {_e(environment["blitnoi"])} against Streamlit '
            f"{_e(environment['streamlit'])}, Python {_e(environment['python'])}, "
            f"measured on {_e(environment['date'][:10])}"
            + (f", through a network of {_e(network)}" if network else "")
            + ".</p>"
            "</header>"
        ),
        '<div class="tiles">'
        + "".join(
            f'<div class="tile"><div class="label">{_e(label)}</div>'
            f'<div class="value">{_e(value)}</div>'
            f'<div class="detail">{_e(detail)}</div></div>'
            for label, value, detail in tiles
        )
        + "</div>",
        "<section><h2>Every app, in milliseconds</h2>"
        "<p>The distance between the two dots of a row is what a user gains "
        "on that app at each click.</p>" + _latency_chart(apps) + "</section>",
    ]
    memory_chart = _memory_chart(apps)
    if memory_chart:
        crowd = record.get("memory_crowd", 3 * record["memory_sessions"] + 3)
        loaded = [
            (app.of(OURS, "memory_loaded_bytes") or 0)
            - (app.of(REFERENCE, "memory_loaded_bytes") or 0)
            for app in apps
            if app.of(OURS, "memory_loaded_bytes")
        ]
        parts.append(
            "<section><h2>What an open session costs in memory</h2>"
            f"<p>Each server takes a crowd of {crowd} "
            f"sessions that each open the app, take {record['memory_steps']} steps "
            "and stay open. A session's cost is the slope between two sizes of "
            "the crowd, so that what the app loads once does not count."
            + (
                " With the app loaded and before the crowd, Blitnoï's server "
                f"holds {_mb(abs(_mean(loaded)))} "
                f"{'more' if _mean(loaded) > 0 else 'less'} than Streamlit's "
                "on average."
                if loaded
                else ""
            )
            + "</p>"
            + memory_chart
            + "</section>"
        )

    limits = [
        "<section><h2>Where Blitnoï gains little, and what was set aside</h2><ul>"
    ]
    if little:
        names = ", ".join(f"<code>{_e(app.title)}</code>" for app in little)
        limits.append(
            f"<li>{names}: under {_times(LITTLE)}. There the time is the app's "
            "own, in its computation or in waits it makes itself, such as an "
            "answer streamed word by word. Blitnoï removes the framework's "
            "share of an interaction; it does not make the app's code "
            "faster.</li>"
        )
    worse = [app for app in apps if (m := _apart(app.against())) and m < 1]
    if worse:
        names = ", ".join(f"<code>{_e(app.title)}</code>" for app in worse)
        limits.append(
            f"<li>{names}: an open session takes more memory with Blitnoï than "
            "with Streamlit.</li>"
        )
    if control:
        against_control = _geometric_mean([app.ratio(CONTROL) for app in apps])
        limits.append(
            "<li>Streamlit serves without <code>TCP_NODELAY</code>, which "
            "costs it 40 ms when a request follows an answer closely. At a "
            "person's pace it does not show: against a Streamlit with that "
            f"option on, the mean is {_times(against_control)}. Tests that "
            "send requests back to back would credit Blitnoï with it.</li>"
        )
    limits.append(
        "<li>One user at a time for the times: they say what a user waits and "
        "what a server spends for it, not how many users a server holds. The "
        "time is taken until the run has finished on the server, and for "
        "Blitnoï until the data the page refers to are fetched, not "
        "until the browser has drawn the page.</li>"
        + (
            "<li>The servers are reached through a network slowed down to "
            f"{_e(network)}, on one machine. Each framework serves as it does "
            "for a browser on another machine: Blitnoï compresses its "
            "messages by default, Streamlit does not. The bytes are those "
            "the network carried, headers of every layer included, the "
            "browser's cache of messages at work for Streamlit.</li>"
            if network
            else "<li>Everything runs on one machine: bytes cost no time here. "
            "They are counted as the browser receives them, its cache of "
            "messages at work for Streamlit, data fetched and their HTTP "
            "headers included. Neither server compresses for a browser on its "
            "own machine; over a network Blitnoï does by default and Streamlit "
            "does not, which these figures leave out.</li>"
        )
        + f"<li>{compared:,} interactions were compared. Steps where the "
        "frameworks did not take the same action, or where a page showed an "
        "exception, are left out for all.</li></ul></section>"
    )
    parts.append("".join(limits))
    parts.append(
        "<section><h2>The figures</h2><p>Median time of an interaction.</p>"
        + _latency_table(apps, control)
        + "<p>What a server spends: CPU time per interaction, think time "
        "included, and anonymous memory.</p>" + _cost_table(apps) + "</section>"
    )
    facts = [
        ("Machine", where),
        ("System", environment["platform"]),
        (
            "Sessions",
            (
                f"{record['rounds']} per app, each of {record['interactions']} "
                f"interactions after {record['warmup']} that do not count; a user "
                f"waits about {record['think_seconds']:g} s between two"
            ),
        ),
        (
            "Order",
            (
                "the servers of all the frameworks run at once and take each step "
                "in turn, in an order that rotates"
            ),
        ),
        ("Interval", "95 %, by bootstrap over the interactions"),
        ("Apps", "bench/corpus.toml, each fetched at a commit"),
        ("Results", source),
    ]
    parts.append(
        '<section><h2>How it was measured</h2><dl class="facts">'
        + "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in facts)
        + "</dl><pre>python scripts/fetch-corpus.py --manifest bench/corpus.toml\n"
        "python bench/bench_apps.py"
        + (
            f" --server-cpus {','.join(str(cpu) for cpu in record['server_cpus'])}"
            f" --cpu-mhz {record['cpu_mhz']}"
            if record.get("server_cpus") and record.get("cpu_mhz")
            else ""
        )
        + "</pre></section>"
    )
    return (
        "<title>Blitnoï real-apps benchmark</title>\n"
        '<meta name="claude:viewport-fit-sides" content="cover">\n'
        f"<style>{STYLE}</style>\n<main>\n" + "\n".join(parts) + "\n</main>\n"
        f'<div id="tip" hidden></div>\n<script>{SCRIPT}</script>\n'
    )


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def document(body: str) -> str:
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '</head>\n<body style="margin:0">\n' + body + "</body>\n</html>\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results", type=Path, help="an apps-<stamp>.json")
    parser.add_argument("--out", type=Path, help="the page; next to the results")
    parser.add_argument(
        "--fragment", action="store_true", help="without the document around it"
    )
    args = parser.parse_args()
    record = json.loads(args.results.read_text(encoding="utf-8"))
    body = page(record, args.results.name)
    out = args.out or args.results.with_suffix(".html")
    out.write_text(body if args.fragment else document(body), encoding="utf-8")
    print(f"Page saved to {out}")


if __name__ == "__main__":
    main()
