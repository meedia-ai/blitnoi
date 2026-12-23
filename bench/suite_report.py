# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The report of a run of bench/suite.py, in two benchmarks, each a page
for its own reader:

  User experience  who writes the app and who uses it: how long a user
                   waits, at a first visit and at each click, near the
                   server and through a network, as the data grows
  Scalability      who hosts the app and pays for it: how many users a
                   server holds, and what each costs in CPU, memory and
                   bytes sent

    python bench/suite_report.py bench/results/suite-<stamp>

writes user-experience.html and scalability.html into the run's
directory, and with Chrome at hand benchmark.pdf, the two in one PDF. Each page has its figures
by category, one paired chart per category in absolute values, its
limits, and the command that does it again. bench/suite.py writes them at
the end of a run.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import subprocess
import tempfile
from pathlib import Path

from brief import (
    CONTROL,
    LITTLE,
    NAMES,
    OURS,
    REFERENCE,
    SCRIPT,
    STYLE,
    App,
    _apart,
    _dumbbells,
    _e,
    _geometric_mean,
    _html_table,
    _interval,
    _kib,
    _latency_chart,
    _less,
    _mb,
    _memory_chart,
    _ms,
    _tick_ms,
    _times,
    document,
)

PAGES = {"user-experience": "User experience", "scalability": "Scalability"}
# The parts of bench/suite.py, as a sentence names them.
PARTS = {
    "near": "near the server",
    "network": "through the network",
    "data": "large data near the server",
    "data-network": "large data through the network",
    "capacity": "capacity",
    "ramp": "the ramp-up",
}
# The page prints on A4 in the light theme, without the pointer's tip.
PRINT = """
nav { display: flex; gap: 6px 18px; flex-wrap: wrap; font-size: 13px; }
nav .here { color: var(--ink); font-weight: 650; }
.tile .value.long { font-size: 22px; padding-top: 8px; }
.verdicts td, .verdicts th { text-align: left; white-space: normal; }
.panels {
  display: grid; gap: 14px 18px;
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
}
.panel { margin: 0; }
.panel figcaption { font-size: 13px; font-weight: 600; }
.panel figcaption small { display: block; font-weight: 400; color: var(--muted); }
.panel svg { width: 100%; height: auto; display: block; overflow: visible; }
.panel text { font-size: 10px; fill: var(--muted); font-family: var(--sans); }
.panel .grid { stroke: var(--grid); stroke-width: 1; }
.panel .frame { stroke: var(--axis); stroke-width: 1; }
.ways { display: flex; gap: 18px; font-size: 13px; color: var(--ink-2); }
.ways svg { vertical-align: middle; margin-right: 6px; }
h2 small { display: block; font-size: 13px; font-weight: 400; color: var(--muted); }
@media print {
  body { padding: 0; font-size: 12.5px; }
  main { gap: 26px; }
  #tip, nav { display: none; }
  .next { break-before: page; }
  .tiles { grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); }
  .scroll { overflow: visible; }
  table { font-size: 10.5px; }
  th, td { white-space: normal; padding: 5px 5px; }
  .chart, .tiles, table, .row, pre, .facts { break-inside: avoid; }
  h2 { break-after: avoid; }
  .panels { grid-template-columns: repeat(3, 1fr); }
  .panel { break-inside: avoid; }
}
@page { size: A4; margin: 14mm 12mm; }
"""


class Labelled(App):
    """An app under a title and an origin of the report's choosing: one
    size of a grown dataset, near the server or through the network."""

    def __init__(self, name: str, result: dict, title: str, origin: str) -> None:
        super().__init__(name, result)
        self._title, self._origin = title, origin

    @property
    def title(self) -> str:
        return self._title

    @property
    def origin(self) -> str:
        return self._origin


class Run:
    """A run of bench/suite.py: its record, and the results of each part
    that saved some."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.suite = json.loads((directory / "suite.json").read_text(encoding="utf-8"))
        self.parts: dict[str, dict] = {}
        for done in self.suite["parts"]:
            if done.get("results"):
                path = directory / done["results"]
                self.parts[done["part"]] = json.loads(path.read_text(encoding="utf-8"))

    def apps(self, part: str) -> list[App]:
        """The apps of a bench_apps.py part that were compared, the largest
        gain first."""
        record = self.parts.get(part)
        if not record:
            return []
        apps = [App(name, result) for name, result in record["apps"].items()]
        apps = [app for app in apps if app.against().get("latency")]
        return sorted(apps, key=lambda app: -app.ratio())

    def skipped(self) -> list[str]:
        """What a part left out when its time was up, or the parts that
        saved nothing."""
        said = []
        for done in self.suite["parts"]:
            where = PARTS.get(done["part"], done["part"])
            said += [f"{what}, {where}" for what in done.get("skipped") or []]
            if not done.get("results"):
                said.append(f"all of {where} (exit {done['exit']})")
        return said

    @property
    def environment(self) -> dict:
        return next(iter(self.parts.values()))["environment"]

    @property
    def network(self) -> str | None:
        record = self.parts.get("network") or self.parts.get("data-network")
        return record.get("network") if record else None

    def where(self) -> str:
        environment = self.environment
        if self.suite.get("cpu_mhz"):
            cores = len(self.suite["server_cpus"].split(","))
            return (
                f"{environment['cpu']}, {cores} cores fixed at "
                f"{self.suite['cpu_mhz'] / 1000:g} GHz for the servers"
            )
        return f"{environment['cpu']}, {environment['cpus']} threads"


def _range(values: list[float]) -> str:
    return f"{_times(min(values))} to {_times(max(values))}"


def _mean_ratio(apps: list[App], reference: str = REFERENCE, ours: str = OURS):
    ratios = [
        app.ratio(reference, ours)
        for app in apps
        if app.against(reference, ours).get("latency")
    ]
    return (_geometric_mean(ratios), ratios) if ratios else (None, [])


def _tiles(tiles: list[tuple[str, str, str]]) -> str:
    return (
        '<div class="tiles">'
        + "".join(
            f'<div class="tile"><div class="label">{_e(label)}</div>'
            f'<div class="value{" long" if len(value) > 8 else ""}">{_e(value)}</div>'
            f'<div class="detail">{_e(detail)}</div></div>'
            for label, value, detail in tiles
        )
        + "</div>"
    )


def _header(run: Run, page: str, title: str, lede: str) -> str:
    environment = run.environment
    links = " ".join(
        f'<span class="here">{_e(name)}</span>'
        if key == page
        else f'<a href="{key}.html">{_e(name)}</a>'
        for key, name in PAGES.items()
    )
    number = list(PAGES).index(page) + 1
    return (
        f"<header><nav>{links}</nav>"
        f'<div class="eyebrow">Benchmark {number} of 2 · {_e(PAGES[page])} · '
        "real apps</div>"
        f"<h1>{title}</h1><p class='lede'>{lede}</p>"
        f'<p class="note">Blitnoï {_e(environment["blitnoi"])} against Streamlit '
        f"{_e(environment['streamlit'])}, Python {_e(environment['python'])}, "
        f"measured on {_e(run.suite['started'][:10])} in one run of "
        f"{run.suite.get('minutes', 0):g} minutes, at commit "
        f"<code>{_e(run.suite['commit'])}</code>.</p></header>"
    )


def _how(run: Run, extra: list[tuple[str, str]]) -> str:
    facts = [
        ("Machine", run.where()),
        ("System", run.environment["platform"]),
        *extra,
        ("Interval", "95 %, by bootstrap over the interactions"),
        ("Apps", "bench/corpus.toml, each fetched at a commit and run unchanged"),
        ("Results", f"bench/results/{run.directory.name}"),
    ]
    command = "python bench/suite.py"
    if run.suite.get("server_cpus") and run.suite.get("cpu_mhz"):
        command += f" --server-cpus {run.suite['server_cpus']} --cpu-mhz {run.suite['cpu_mhz']}"
    return (
        '<section><h2>How it was measured</h2><dl class="facts">'
        + "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in facts)
        + "</dl><p>The two benchmarks come from the same run, "
        "which one command does again:</p>"
        "<pre>python scripts/fetch-corpus.py --manifest bench/corpus.toml\n"
        f"{_e(command)}</pre></section>"
    )


def _sessions(record: dict) -> str:
    return (
        f"{record['rounds']} per app, each of {record['interactions']} "
        f"interactions after {record['warmup']} that do not count; a user waits "
        f"about {record['think_seconds']:g} s between two"
    )


def _limits(items: list[str]) -> str:
    return (
        "<section><h2>Limits, and what was set aside</h2><ul>"
        + "".join(f"<li>{item}</li>" for item in items)
        + "</ul></section>"
    )


def _wrap(title: str, body: str) -> str:
    return (
        f"<title>{_e(title)}</title>\n"
        '<meta name="claude:viewport-fit-sides" content="cover">\n'
        f"<style>{STYLE}{PRINT}</style>\n<main>\n{body}\n</main>\n"
        f'<div id="tip" hidden></div>\n<script>{SCRIPT}</script>\n'
    )


# User experience


def _sizes(run: Run) -> list[App]:
    """support-tickets-template at each size, near the server and through
    the network, for one chart."""
    rows = []
    for part, where in (
        ("data", "near the server"),
        ("data-network", "through the network"),
    ):
        rows.extend(
            Labelled(app.name, app.result, f"{_rows(app.name):,} rows", where)
            for app in sorted(run.apps(part), key=lambda app: _rows(app.name))
        )
    return rows


def _size_table(run: Run) -> str:
    head = [
        "Rows",
        "Where",
        "Streamlit",
        "Blitnoï",
        "Sooner",
        "Received per interaction, Streamlit → Blitnoï",
    ]
    rows = []
    for part, where in (("data", "near"), ("data-network", "network")):
        for app in sorted(run.apps(part), key=lambda app: _rows(app.name)):
            received = " → ".join(
                _kib(app.of(name, "bytes_down_per_step")) for name in (REFERENCE, OURS)
            )
            rows.append(
                [
                    f"{_rows(app.name):,}",
                    where,
                    _ms(app.median(REFERENCE)),
                    _ms(app.median(OURS)),
                    _interval(app.against()["latency"]),
                    received,
                ]
            )
    return _html_table(head, rows)


def _rows(name: str) -> int:
    """The rows of an app of the size sweep; the template has 100."""
    _, _, rows = name.partition("@")
    return int(rows) if rows else 100


def _chain(values: list[str]) -> str:
    """Figures of one unit, which is written once: 11 → 2 → 2 KiB."""
    units = {value.rpartition(" ")[2] for value in values}
    if len(units) == 1 and all(" " in value for value in values):
        return " → ".join(value.rpartition(" ")[0] for value in values) + (
            f" {units.pop()}"
        )
    return " → ".join(values)


def _first(app: App, name: str) -> float | None:
    """The median time of a framework's first visit, when it was taken."""
    return (app.of(name, "open_seconds") or {}).get("median")


def _seconds(value: float) -> str:
    return f"{value:.2f} s"


def _network_table(apps: list[App]) -> str:
    head = [
        "App",
        "Streamlit",
        "NODELAY on",
        "Blitnoï",
        "Sooner",
        "First visit, Streamlit → Blitnoï",
        "Received per click, Streamlit → Blitnoï",
    ]
    rows = []
    for app in apps:
        firsts = [_first(app, name) for name in (REFERENCE, OURS)]
        open_times = (
            _chain([_seconds(first) for first in firsts]) if all(firsts) else "–"
        )
        rows.append(
            [
                _e(app.title),
                _ms(app.median(REFERENCE)),
                _ms(app.median(CONTROL)) if CONTROL in app.frameworks else "–",
                _ms(app.median(OURS)),
                _interval(app.against()["latency"]),
                open_times,
                _chain(
                    [
                        _kib(app.of(name, "bytes_down_per_step"))
                        for name in (REFERENCE, OURS)
                    ]
                ),
            ]
        )
    return _html_table(head, rows)


def _user_experience(run: Run) -> str:
    near, far = run.apps("near"), run.apps("network")
    network = run.network or "a network"
    sizes = run.apps("data-network") or run.apps("data")
    mean, ratios = _mean_ratio(near)
    control, _ = _mean_ratio(near, CONTROL)
    tiles = []
    if mean:
        tiles.append(
            (
                "A click is answered sooner, near the server, by",
                _times(mean),
                f"{_range(ratios)} over {len(near)} apps, geometric mean"
                + (
                    f"; {_times(control)} against Streamlit with NODELAY"
                    if control
                    else ""
                ),
            )
        )
    far_mean, far_ratios = _mean_ratio(far)
    far_control, _ = _mean_ratio(far, CONTROL)
    if far_mean:
        tiles.append(
            (
                f"Through a network of {network}, by",
                _times(far_mean),
                f"{_range(far_ratios)} over {len(far)} apps"
                + (
                    f"; {_times(far_control)} against Streamlit with NODELAY"
                    if far_control
                    else ""
                ),
            )
        )
    if sizes:
        largest = max(sizes, key=lambda app: _rows(app.name))
        tiles.append(
            (
                f"With {_rows(largest.name):,} rows"
                + (", through the network," if run.apps("data-network") else ",")
                + " Blitnoï answers sooner by",
                _times(largest.ratio()),
                (
                    f"Streamlit {_ms(largest.median(REFERENCE))}, Blitnoï "
                    f"{_ms(largest.median(OURS))}"
                ),
            )
        )
    opens = [
        theirs / ours
        for app in near
        if (theirs := _first(app, REFERENCE)) and (ours := _first(app, OURS))
    ]
    if opens:
        tiles.append(
            (
                "The first page is ready sooner by",
                _times(_geometric_mean(opens)),
                (
                    f"{_range(opens)} over {len(opens)} apps, until the app's first "
                    "run has finished"
                ),
            )
        )

    lede = (
        "How long a user waits for an app the Streamlit team wrote, served by "
        "Streamlit and by Blitnoï from the same files: at each click on the "
        "server's machine and through a network, at a first visit, and as "
        "the data grows. One simulated user per framework changes a widget or "
        "a page about every second; every user makes the same choices, and "
        "each page they get is compared."
    )
    parts = [
        _header(
            run,
            "user-experience",
            f"On Streamlit's own apps, Blitnoï answers a click {_times(mean)} sooner"
            if mean
            else "User experience",
            lede,
        ),
        _tiles(tiles),
    ]
    if near:
        parts.append(
            "<section><h2>1. Responsiveness: each click, near the server"
            "<small>Category 1, its headline figure</small></h2>"
            "<p>The distance between the dots of a row is what a user gains on "
            "that app at each click.</p>" + _latency_chart(near) + "</section>"
        )
    if far:
        received = [
            app.of(REFERENCE, "bytes_down_per_step")
            / app.of(OURS, "bytes_down_per_step")
            for app in far
            if app.of(OURS, "bytes_down_per_step")
        ]
        parts.append(
            f"<section><h2>2. Through a network of {_e(network)}"
            "<small>Category 4, as the user sees it</small></h2>"
            "<p>Each framework serves as it does for a browser on another "
            "machine: Blitnoï compresses its messages by default, Streamlit does "
            "not, and Streamlit waits for the network's acknowledgement "
            "before it sends the end of an answer (Nagle's algorithm), which "
            "the column with NODELAY on sets aside."
            + (
                f" Blitnoï receives {_times(_geometric_mean(received))} fewer bytes "
                "per interaction as a geometric mean."
                if received
                else ""
            )
            + "</p>"
            + _latency_chart(far)
            + _network_table(far)
            + "</section>"
        )
    if sizes:
        largest = max(sizes, key=lambda app: _rows(app.name))
        parts.append(
            "<section><h2>3. As the data grows"
            "<small>support-tickets-template, its table grown from 100 to "
            f"{_rows(largest.name):,} rows</small></h2>"
            "<p>An editable table and two charts. Where the time goes into the "
            "app's own work on its data, Blitnoï's lead falls towards 1; where "
            "it goes into serialising and sending the data, it does not. "
            "Through a network the bytes decide, and Blitnoï keeps large "
            "data in the browser's store.</p>"
            + "".join(
                _latency_chart([app for app in _sizes(run) if app.origin == where])
                for where in ("near the server", "through the network")
                if any(app.origin == where for app in _sizes(run))
            )
            + _size_table(run)
            + "</section>"
        )

    limits = []
    little = [app for app in near if app.ratio() < LITTLE]
    if little:
        limits.append(
            ", ".join(f"<code>{_e(app.title)}</code>" for app in little)
            + f": under {_times(LITTLE)}. There the time is the app's own, in its "
            "computation or in waits it makes itself, such as an answer streamed "
            "word by word. Blitnoï removes the framework's share of an "
            "interaction; it does not make the app's code faster."
        )
    if control and far_control:
        limits.append(
            "Streamlit serves without <code>TCP_NODELAY</code>. Near the "
            f"server, at a person's pace, it does not show ({_times(control)} "
            f"against a Streamlit with it on, {_times(mean)} as it ships); "
            f"through the network it does ({_times(far_control)} against "
            f"{_times(far_mean)}). One line of Streamlit would fix it."
        )
    limits += [
        (
            "A click is timed from its request until the run it starts has "
            "finished on the server, and for Blitnoï until the data the page "
            "refers to are fetched; a first visit until the app's first "
            "run has finished. Neither is timed until the browser has drawn the page."
        ),
        (
            f"The network is one machine's loopback slowed down to {_e(network)}, "
            "not a deployment."
        ),
        (
            "One run, a single round per app through the network and on large "
            "data: the intervals say what the interactions vary, not what another "
            "day would."
        ),
    ]
    if run.skipped():
        limits.append(
            "Out of the run's time, and left out: "
            + "; ".join(_e(what) for what in run.skipped())
            + "."
        )
    parts.append(_limits(limits))
    extra = []
    if "near" in run.parts:
        extra.append(("Near the server", _sessions(run.parts["near"])))
    if "network" in run.parts:
        extra.append(("Through the network", _sessions(run.parts["network"])))
    if "data" in run.parts:
        extra.append(("Large data", _sessions(run.parts["data"])))
    extra.append(
        (
            "Order",
            (
                "the servers of all the frameworks run at once and take each step "
                "in turn, in an order that rotates"
            ),
        )
    )
    parts.append(_how(run, extra))
    return "\n".join(parts)


# Scalability


def _capacity(run: Run) -> tuple[dict, str]:
    """The users served on each app of the capacity part: a chart, a
    table, and the figures of the first app for the tiles."""
    record = run.parts.get("capacity")
    if not record:
        return {}, ""
    rows, table, first = [], [], {}
    for name, result in record["apps"].items():
        of = result["frameworks"]
        users = {}
        for framework in (REFERENCE, OURS):
            served = of.get(framework, {}).get("users", {})
            if served.get("n"):
                users[framework] = served["median"]
        if REFERENCE not in users or OURS not in users:
            continue
        app = App(
            name, {"source": result["source"], "frameworks": {}, "comparisons": {}}
        )
        first = first or {"app": app.title, "users": users, "of": of}
        tip = f"{app.title}, users served: " + ", ".join(
            f"{NAMES[n]} {'' if of[n]['saturated'] else 'at least '}{u:,.0f}"
            for n, u in users.items()
        )
        rows.append(
            {
                "title": app.title,
                "origin": app.origin,
                "values": users,
                "tip": tip + ".",
                "cell": f"{_times(users[OURS] / users[REFERENCE])}<small>as many</small>",
            }
        )
        for framework, served in users.items():
            last = of[framework]["last"] or {}
            predicted = of[framework]["predicted_users"]
            table.append(
                [
                    _e(app.title),
                    _e(NAMES[framework]),
                    (f"{'' if of[framework]['saturated'] else '≥ '}{served:,.0f}"),
                    f"{predicted:,.0f}" if predicted else "–",
                    f"{last['interactions_per_second']:,.1f}" if last else "–",
                    f"{last['server_cpu']:.0%}" if last else "–",
                    _ms(last["median"]) if last else "–",
                    f"{last['cpu_seconds_per_interaction'] * 1000:,.1f} ms"
                    if last
                    else "–",
                ]
            )
    if not rows:
        return {}, ""
    chart = _dumbbells(
        rows,
        1,
        lambda value: f"{value:,.0f}",
        lambda value: f"{value:,.0f}",
        "Users a server holds before the median interaction takes "
        f"{record['limit_seconds']:g} s more than for one user.",
    )
    head = [
        "App",
        "Framework",
        "Users served",
        "Users one core predicts",
        "Interactions/s there",
        "Server CPU there, of a core",
        "Median there",
        "CPU per interaction there",
    ]
    if len(rows) == 1:
        # One app, which the chart names: the table needs no column for it.
        head, table = head[1:], [cells[1:] for cells in table]
    text = (
        "<section><h2>1. Capacity: users per server"
        "<small>Category 2, its headline figure</small></h2>"
        "<p>Each server, alone on its two cores, takes a crowd that grows by "
        "half again at each level. A user waits about "
        f"{record['think_seconds']:g} s between two interactions, as a person "
        "reading the page. The users served are where the median interaction "
        f"passes {record['limit_seconds']:g} s more than for one user. What one "
        "core predicts, from the CPU time of an interaction, checks the "
        "measure: a Python server runs its scripts one at a time.</p>"
        + chart
        + _html_table(head, table)
        + "</section>"
    )
    return first, text


def _cpu_chart(apps: list[App]) -> str:
    rows = []
    for app in apps:
        values = {
            name: value
            for name in (REFERENCE, OURS)
            if (value := app.of(name, "cpu_seconds_per_step")) and value > 0
        }
        if REFERENCE not in values or OURS not in values:
            continue
        rows.append(
            {
                "title": app.title,
                "origin": app.origin,
                "values": values,
                "tip": f"{app.title}, server CPU per interaction: "
                + ", ".join(f"{NAMES[n]} {_ms(v)}" for n, v in values.items())
                + ".",
                "cell": f"{_less(values[REFERENCE] / values[OURS])}"
                "<small>than Streamlit</small>",
            }
        )
    if not rows:
        return ""
    return _dumbbells(
        rows,
        0.001,
        _ms,
        _tick_ms,
        "Server CPU time per interaction, think time included.",
    )


def _bytes_chart(apps: list[App], key: str, caption: str) -> str:
    rows = []
    for app in apps:
        values = {
            name: value
            for name in (REFERENCE, OURS)
            if (value := app.of(name, key)) and value > 0
        }
        if REFERENCE not in values or OURS not in values:
            continue
        rows.append(
            {
                "title": app.title,
                "origin": app.origin,
                "values": values,
                "tip": f"{app.title}: "
                + ", ".join(f"{NAMES[n]} {_kib(v)}" for n, v in values.items())
                + ".",
                "cell": f"{_less(values[REFERENCE] / values[OURS])}"
                "<small>than Streamlit</small>",
            }
        )
    if not rows:
        return ""
    return _dumbbells(rows, 1024, _kib, _kib, caption)


def _loaded_table(apps: list[App]) -> str:
    rows = []
    for app in apps:
        if not app.of(OURS, "memory_loaded_bytes"):
            continue
        rows.append(
            [
                _e(app.title),
                *(
                    _mb(app.of(name, "memory_loaded_bytes"))
                    for name in (REFERENCE, OURS)
                ),
                *(
                    _kib(app.of(name, "memory_per_session_bytes"))
                    for name in (REFERENCE, OURS)
                ),
            ]
        )
    if not rows:
        return ""
    return _html_table(
        [
            "App",
            "App loaded, Streamlit",
            "Blitnoï",
            "Per open session, Streamlit",
            "Blitnoï",
        ],
        rows,
    )


PANEL = {"width": 260, "height": 170, "left": 46, "right": 10, "top": 8, "bottom": 26}


def _python(version: str) -> str:
    """3.13.5 as 3.13, 3.15.0t as 3.15t."""
    short = ".".join(version.removesuffix("t").split(".")[:2])
    return short + ("t" if version.endswith("t") else "")


def _ramp_server(name: str, record: dict) -> tuple[str, str, str]:
    """A server of the ramp: its name for a reader, its Python, its colour."""
    python = _python(record["pythons"].get(name, ""))
    if name.startswith("streamlit"):
        return f"Streamlit {record['environment']['streamlit']}", python, "streamlit"
    # In runs from when Blitnoï also served Streamlit's protocol, its
    # session protocol came as blitnoi-session.
    if "session" in name:
        return "Blitnoï, session protocol", python, "blitnoi"
    return "Blitnoï", python, "blitnoi"


def _wait(seconds: float | None) -> str:
    if seconds is None:
        return "–"
    return f"{seconds:,.1f} s" if seconds >= 1 else _ms(seconds)


def _linear_ticks(high: float) -> list[float]:
    """Round ticks from 0 to past `high`, five at most."""
    step = 1.0
    while high / step > 4:
        for factor in (2, 2.5, 2):
            step *= factor
            if high / step <= 4:
                break
    return [step * index for index in range(int(high / step) + 2)]


def _panel(
    title: str,
    python: str,
    kind: str,
    curve: list[dict],
    key: str,
    axis: dict,
    tip,
) -> str:
    """One server: `key` against the users, up and down, on the shared
    `axis`, from zero."""
    width, height = PANEL["width"], PANEL["height"]
    left, top = PANEL["left"], PANEL["top"]
    plot_w = width - left - PANEL["right"]
    plot_h = height - top - PANEL["bottom"]

    def x(users: float) -> float:
        return left + plot_w * users / axis["users"]

    def y(value: float) -> float:
        return top + plot_h * (1 - value / axis["high"])

    drawn = [
        f'<line class="grid" x1="{left}" x2="{left + plot_w}" '
        f'y1="{y(tick):.1f}" y2="{y(tick):.1f}"/>'
        f'<text x="{left - 4}" y="{y(tick) + 3:.1f}" text-anchor="end">'
        f"{_e(axis['label'](tick))}</text>"
        for tick in axis["ticks"]
    ]
    for users in _linear_ticks(axis["users"]):
        if users > axis["users"]:
            break
        drawn.append(
            f'<text x="{x(users):.1f}" y="{height - 10}" text-anchor="middle">'
            f"{users:,.0f}</text>"
        )
    drawn.append(
        f'<line class="frame" x1="{left}" x2="{left + plot_w}" '
        f'y1="{top + plot_h}" y2="{top + plot_h}"/>'
    )
    colour = f"var(--{kind})"
    for way, dash in (("down", ' stroke-dasharray="4 3"'), ("up", "")):
        points = sorted(
            (band for band in curve if band["way"] == way),
            key=lambda band: band["users"],
        )
        # A band without a value breaks the line.
        runs, run = [], []
        for band in points:
            if band.get(key):
                run.append(band)
            elif run:
                runs.append(run)
                run = []
        if run:
            runs.append(run)
        for run in runs:
            path = " ".join(
                f"{'M' if index == 0 else 'L'}{x(b['users']):.1f},{y(b[key]):.1f}"
                for index, b in enumerate(run)
            )
            drawn.append(
                f'<path d="{path}" fill="none" style="stroke:{colour}" '
                f'stroke-width="2"{dash}/>'
            )
            for band in run:
                fill = colour if way == "up" else "var(--surface)"
                drawn.append(
                    f'<circle cx="{x(band["users"]):.1f}" cy="{y(band[key]):.1f}" '
                    f'r="2.6" style="fill:{fill};stroke:{colour}" stroke-width="1.4">'
                    f"<title>{_e(tip(way, band))}</title></circle>"
                )
    return (
        f'<figure class="panel"><figcaption>{_e(title)} '
        f"<small>Python {_e(python)}</small></figcaption>"
        f'<svg viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{_e(title)}, Python {_e(python)}">{"".join(drawn)}</svg>'
        "</figure>"
    )


def _ramp_charts(record: dict) -> str:
    """Time to connect, and the server's memory, against the users, one
    panel per server on shared axes."""
    servers = record["frameworks"]
    curves = {name: result.get("curve") or [] for name, result in servers.items()}
    users = record["users"]
    opens = [
        band["open_p50_ms"] / 1000
        for curve in curves.values()
        for band in curve
        if band.get("open_p50_ms")
    ]
    memory = [
        band["server_rss_bytes"]
        for curve in curves.values()
        for band in curve
        if band.get("server_rss_bytes")
    ]
    if not opens or not memory:
        return ""
    time_ticks = _linear_ticks(max(opens) * 1000)
    time_axis = {
        "high": time_ticks[-1],
        "ticks": time_ticks,
        "label": lambda ms: _tick_ms(ms / 1000),
        "users": users,
    }
    memory_ticks = _linear_ticks(max(memory) / 2**20)
    memory_axis = {
        "high": memory_ticks[-1] * 2**20,
        "ticks": [tick * 2**20 for tick in memory_ticks],
        "label": lambda size: f"{size / 2**20:,.0f} MB",
        "users": users,
    }

    def time_tip(way: str, band: dict) -> str:
        failed = band.get("failed_opens") or 0
        return (
            f"{'Up' if way == 'up' else 'Down'}, {band['users']:,} users: "
            f"{_wait(band['open_p50_ms'] / 1000)} at the median of "
            f"{band['opens']:,} opens" + (f", {failed:,} failed" if failed else "")
        )

    def memory_tip(way: str, band: dict) -> str:
        return (
            f"{'Up' if way == 'up' else 'Down'}, {band['users']:,} users: "
            f"{_mb(band['server_rss_bytes'])}"
        )

    ways = (
        '<div class="ways"><span><svg width="26" height="8"><line x1="0" x2="26" '
        'y1="4" y2="4" stroke="currentColor" stroke-width="2"/></svg>users '
        'arriving</span><span><svg width="26" height="8"><line x1="0" x2="26" '
        'y1="4" y2="4" stroke="currentColor" stroke-width="2" '
        'stroke-dasharray="4 3"/></svg>users leaving</span></div>'
    )
    blocks = []
    for key, axis, tip, caption in (
        (
            "open_p50_ms",
            time_axis,
            time_tip,
            (
                "Time to connect, the page shown, at the median over each band of "
                f"{record['band']} users, from zero; an open that "
                "failed counts for the time the user waited for it."
            ),
        ),
        (
            "server_rss_bytes",
            memory_axis,
            memory_tip,
            "Server memory, resident, at the median over each band, from zero.",
        ),
    ):
        panels = "".join(
            _panel(*_ramp_server(name, record), curves[name], key, axis, tip)
            for name in servers
        )
        blocks.append(
            f'<div class="chart">{ways}<div class="panels">{panels}</div>'
            f'<div class="axis-title">{caption} Across: the users there.</div></div>'
        )
    return "".join(blocks)


def _ramp(run: Run) -> tuple[dict, str]:
    """The ramp-up and down: charts, a table, and the users served for the
    tiles."""
    record = run.parts.get("ramp")
    if not record or not record.get("frameworks"):
        return {}, ""
    servers = record["frameworks"]
    rows, served, back, slower, kept = [], {}, [], [], []
    for name, result in servers.items():
        summary = result["summary"]
        title, python, _ = _ramp_server(name, record)
        label = f"{title} on {python}"
        served[name] = summary["users_served"]
        start = summary.get("server_memory_bytes_at_the_start")
        peak = summary.get("peak_server_memory_bytes")
        bottom = summary.get("server_memory_bytes_at_the_bottom")
        down = summary.get("failures_on_the_way_down")
        # The first band of users, and the bottom, as the chart shows them;
        # and the fastest band on the way up, against which the bottom
        # tells whether the server has come back.
        fastest = min(
            (
                band["open_p50_ms"]
                for band in result.get("curve") or []
                if band["way"] == "up" and band.get("open_p50_ms")
            ),
            default=None,
        )
        first, last = (
            next(
                (
                    band.get("open_p50_ms")
                    for band in result.get("curve") or []
                    if band["way"] == way and band["users"] == 0
                ),
                None,
            )
            for way in ("up", "down")
        )
        if fastest and last:
            (back if last <= 1.5 * fastest else slower).append(
                f"{label}, {_wait(last / 1000)}"
            )
        if start and peak and bottom and peak > start:
            kept.append(
                f"{label} {(bottom - start) / 2**20:,.0f} of "
                f"{(peak - start) / 2**20:,.0f} MB"
            )
        rows.append(
            [
                _e(title),
                _e(python),
                f"{summary['users_served']:,}",
                f"{summary['failures'] - (down or 0):,} · "
                + ("–" if down is None else f"{down:,}"),
                _wait(_seconds_of(first)) + " → " + _wait(_seconds_of(last)),
                _wait(_seconds_of(summary.get("top_p95_ms"))),
                _chain([_mb(start), _mb(peak), _mb(bottom)])
                if start and peak and bottom
                else "–",
            ]
        )
    text = (
        f"<section><h2>2. Ramp-up and down: {record['users']:,} users, then none"
        "<small>Categories 2 and 5: users served, and how a server comes back"
        "</small></h2>"
        f"<p>On {_e(_app_title(record))}, "
        f"each server alone on its two cores: {record['spawn_rate']:,} users "
        f"arrive a second up to {record['users']:,}, stay "
        f"{record['hold']:,} s, then leave at the pace they came, and the "
        f"server runs {record['down']:,} s more with none. Each user waits 1 "
        "to 3 s between two interactions. A newcomer opens the app afresh "
        "every half second all along, which times connecting on the way down "
        "as well, when no user arrives: a server that has come back connects "
        "as fast on the way down as on the way up.</p>"
        + _ramp_charts(record)
        + _ramp_verdict(back, slower, kept)
        + _html_table(
            [
                "Server",
                "Python",
                "Users served",
                "Failures, up · down",
                f"Time to connect, first {record['band']} users → once all left",
                "p95 at the top",
                "Memory, start → peak → end",
            ],
            rows,
        )
        + "<p class='note'>Users served: the users there before the first "
        "second in which the server answered opens or interactions in more "
        f"than {record['saturation_ms'] / 1000:g} s at the 95th percentile, "
        "failed, or kept users waiting for a session.</p></section>"
    )
    return served, text


def _ramp_verdict(back: list[str], slower: list[str], kept: list[str]) -> str:
    """What the way down tells, in a few sentences."""
    said = []
    if back:
        said.append(
            "Once the users have left, each of these servers connects a "
            "newcomer as fast as at its fastest on the way up, or faster: "
            + "; ".join(back)
            + "."
        )
    if slower:
        said.append(
            "Slower once the users have left than at its fastest on the way up: "
            + "; ".join(slower)
            + "."
        )
    if kept:
        said.append(
            "Memory the server keeps once they have left, of what the ramp "
            "took: " + "; ".join(kept) + "."
        )
    return "".join(f"<p>{_e(sentence)}</p>" for sentence in said)


def _app_title(record: dict) -> str:
    source = {"source": record.get("source") or "", "frameworks": {}, "comparisons": {}}
    return App(record["app"], source).title


def _seconds_of(ms: float | None) -> float | None:
    return None if ms is None else ms / 1000


def _scalability(run: Run) -> str:
    near, far = run.apps("near"), run.apps("network")
    capacity, capacity_section = _capacity(run)
    ramp, ramp_section = _ramp(run)
    cpus = [app.against()["cpu"] for app in near if app.against().get("cpu")]
    memory_apps = [app for app in near if app.of(OURS, "memory_per_session_bytes")]
    tiles = []
    if capacity:
        users = capacity["users"]
        tiles.append(
            (
                f"Users one Blitnoï server holds on {capacity['app']}",
                f"{users[OURS]:,.0f}",
                (
                    f"against {users[REFERENCE]:,.0f} for Streamlit, "
                    f"{_times(users[OURS] / users[REFERENCE])} as many"
                ),
            )
        )
    if ramp.get(REFERENCE) and ramp.get(OURS):
        record = run.parts["ramp"]
        others = []
        for name, users in ramp.items():
            if name in (REFERENCE, OURS):
                continue
            title, python, _ = _ramp_server(name, record)
            others.append(f"{title} on {python}: {users:,}")
        tiles.append(
            (
                f"Users served in the ramp-up to {record['users']:,}",
                f"{ramp[OURS]:,}",
                f"against {ramp[REFERENCE]:,} for Streamlit, before the p95 "
                "passes 1 s" + (f"; {'; '.join(others)}" if others else ""),
            )
        )
    if cpus:
        tiles.append(
            (
                "Server CPU per interaction, less by",
                _times(_geometric_mean(cpus)),
                f"{_range(cpus)} over {len(cpus)} apps, geometric mean",
            )
        )
    if memory_apps:
        # The apps may part ways: each says its own.
        each = "; ".join(
            f"{app.title} "
            + _chain(
                [
                    _kib(app.of(name, "memory_per_session_bytes"))
                    for name in (REFERENCE, OURS)
                ]
            )
            for app in memory_apps
        )
        tiles.append(
            (
                "Memory per open session, Blitnoï against Streamlit",
                " · ".join(
                    _less(ratio) if (ratio := _apart(app.against())) else "same"
                    for app in memory_apps
                ),
                f"{each}, Streamlit → Blitnoï",
            )
        )
    if far:
        fewer = [
            app.of(REFERENCE, "bytes_down_per_step")
            / app.of(OURS, "bytes_down_per_step")
            for app in far
            if app.of(OURS, "bytes_down_per_step")
        ]
        tiles.append(
            (
                "Bytes sent per interaction, fewer by",
                _times(_geometric_mean(fewer)),
                f"{_range(fewer)} over {len(far)} apps, on the wire",
            )
        )

    title = (
        f"On two cores, Blitnoï holds {_times(capacity['users'][OURS] / capacity['users'][REFERENCE])}"
        " as many users as Streamlit"
        if capacity
        else "Scalability"
    )
    lede = (
        "What it takes to host an app the Streamlit team wrote, served by "
        "Streamlit and by Blitnoï from the same files: how many users a server "
        "holds before they wait, and what each user costs in CPU, in memory "
        "and in bytes sent."
    )
    parts = [_header(run, "scalability", title, lede), _tiles(tiles)]
    if capacity_section:
        parts.append(capacity_section)
    if ramp_section:
        parts.append(ramp_section)
    if near:
        loaded = _loaded_table(near)
        crowd = run.parts["near"].get("memory_crowd")
        parts.append(
            "<section><h2>3. Footprint: CPU and memory per user"
            "<small>Category 3</small></h2>"
            "<p>The CPU time a server spends on an interaction is what limits "
            "the users it holds.</p>"
            + _cpu_chart(near)
            + (
                f"<p>Each server takes a crowd of {crowd} sessions that each "
                f"open the app, take {run.parts['near']['memory_steps']} steps "
                "and stay open. What a session costs is the slope between two "
                "sizes of the crowd, so that what the app loads once does not "
                "count; the same when the two measures do not tell apart.</p>"
                + _memory_chart(near)
                + loaded
                if loaded
                else ""
            )
            + "</section>"
        )
    if far:
        parts.append(
            "<section><h2>4. What a server sends<small>Category 4, as the host "
            "pays for it</small></h2>"
            f"<p>Through a network of {_e(run.network or '')}, each framework "
            "compressing as it does for a browser on another machine: the bytes "
            "the network carried, headers of every layer included.</p>"
            + _bytes_chart(
                far,
                "bytes_down_per_step",
                "Bytes received per interaction. On the "
                "right: Blitnoï against Streamlit.",
            )
            + _bytes_chart(
                far,
                "open_bytes",
                "Bytes received at a first visit.",
            )
            + "</section>"
        )

    limits = []
    if capacity:
        names = ", ".join(run.parts["capacity"]["apps"])
        limits.append(
            f"Capacity on {_e(names)} alone, one climb per server, on two cores "
            "at a fixed frequency: other apps hold fewer users where their own "
            "code costs more CPU, as the CPU per interaction above tells."
        )
    worse = [app for app in memory_apps if (m := _apart(app.against())) and m < 1]
    if worse:
        limits.append(
            ", ".join(f"<code>{_e(app.title)}</code>" for app in worse)
            + ": an open session takes more memory with Blitnoï than with "
            "Streamlit: it keeps a replica of the page per session."
        )
    if memory_apps and len(memory_apps) < len(near):
        limits.append(
            f"Memory per session on {len(memory_apps)} of the {len(near)} apps: a "
            "crowd takes Streamlit four to five minutes per app, out of the "
            "run's time."
        )
    if ramp:
        limits.append(
            "The ramp-up on one app, once per server. On the way down, the "
            "time to connect rests on the newcomer alone, some five opens per "
            "band, against more than twenty on the way up."
        )
    limits += [
        (
            "Endurance over hours (bench_soak.py), the rest of category 5, is "
            "not in this run: it takes hours of its own."
            if ramp
            else "Robustness, category 5, is not in this run: endurance over "
            "hours (bench_soak.py) and past saturation (bench_ramp.py) take "
            "hours of their own."
        ),
        (
            "Bytes are counted on a loopback slowed down to the network's pace, "
            "not on a deployment behind a proxy, which may compress for Streamlit."
        ),
    ]
    if run.skipped():
        limits.append(
            "Out of the run's time, and left out: "
            + "; ".join(_e(what) for what in run.skipped())
            + "."
        )
    parts.append(_limits(limits))
    extra = []
    if "capacity" in run.parts:
        record = run.parts["capacity"]
        extra.append(
            (
                "Capacity",
                (
                    f"{record['runs']} climb per app and server, users arriving "
                    f"{record['arrival_rate']:g} a second, each level counted for "
                    f"{record['hold_seconds']:g} s"
                ),
            )
        )
    if "ramp" in run.parts:
        record = run.parts["ramp"]
        extra.append(
            (
                "Ramp-up",
                (
                    f"Locust on the other cores, {record['spawn_rate']:,} users "
                    f"arriving a second up to {record['users']:,}, held "
                    f"{record['hold']:,} s, leaving at that pace, then "
                    f"{record['down']:,} s with none; a newcomer every half second"
                ),
            )
        )
    if "near" in run.parts:
        extra.append(("CPU", _sessions(run.parts["near"])))
    parts.append(_how(run, extra))
    return "\n".join(parts)


def user_experience(run: Run) -> str:
    return _wrap("Blitnoï user experience", _user_experience(run))


def scalability(run: Run) -> str:
    return _wrap("Blitnoï scalability", _scalability(run))


def both(run: Run) -> str:
    """The two benchmarks one after the other, the second on a new page:
    what the PDF prints."""
    return _wrap(
        "Blitnoï benchmark",
        _user_experience(run) + '\n<div class="next"></div>\n' + _scalability(run),
    )


def pdf(page: Path, out: Path) -> Path | None:
    """The page printed by headless Chrome into `out`, when there is one."""
    import chrome  # noqa: PLC0415  # common's imports, only for the PDF

    try:
        binary = chrome.find_chrome()
    except (OSError, SystemExit):
        return None
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run(
            [
                binary,
                "--headless",
                "--disable-gpu",
                f"--user-data-dir={profile}",
                "--no-pdf-header-footer",
                f"--print-to-pdf={out}",
                page.resolve().as_uri(),
            ],
            capture_output=True,
            timeout=120,
            check=False,
        )
    return out if out.exists() else None


def write(directory: Path, *, printed: bool = True) -> list[Path]:
    """Both pages of a run, and when `printed` one PDF of the two."""
    run = Run(directory)
    written = []
    for name, make in (
        ("user-experience", user_experience),
        ("scalability", scalability),
    ):
        page = directory / f"{name}.html"
        page.write_text(document(make(run)), encoding="utf-8")
        written.append(page)
    if printed:
        with tempfile.TemporaryDirectory() as scratch:
            page = Path(scratch) / "benchmark.html"
            page.write_text(document(both(run)), encoding="utf-8")
            with contextlib.suppress(subprocess.TimeoutExpired):
                if printed_page := pdf(page, directory / "benchmark.pdf"):
                    written.append(printed_page)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, help="a bench/results/suite-<stamp>")
    parser.add_argument("--no-pdf", action="store_true", help="the pages only, no PDF")
    args = parser.parse_args()
    for path in write(args.run, printed=not args.no_pdf):
        print(f"Saved {path}")


if __name__ == "__main__":
    main()
