# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Charts and reports of a benchmark run.

Reads the directory bench/run_all.py writes for a run: run.json, which
describes the run, its conditions and the tables of each benchmark, and
data/, which holds their JSON results. Writes into it:

- charts/: charts that compare the frameworks at a glance, as SVG and PNG;
- report.md: the conditions, the charts and the tables, for git and its
  web pages;
- report.pdf: the same, for reading and sharing.

    uv run --group bench python bench/report.py bench/reports/<run>
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import re
import textwrap
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import matplotlib as mpl

mpl.use("Agg")

import matplotlib.pyplot as plt
from matplotlib import ticker
from matplotlib.patches import Patch
from matplotlib.path import Path as MplPath
from matplotlib.transforms import IdentityTransform, offset_copy

FRAMEWORKS = ("streamlit", "blitnoi")
LABELS = {
    "streamlit": "Streamlit",
    "blitnoi": "Blitnoï",
    # Runs from when Blitnoï also served Streamlit's protocol: "blitnoi" is
    # then that one, and this its session protocol.
    "blitnoi-session": "Blitnoï (session protocol)",
}
APP_ORDER = (
    "hello",
    "report",
    "compute",
    "widgets",
    "dataframe",
    "charts",
    "dashboard",
    "elements",
    "bigdata",
)

# The colors, from the validated categorical palette: Blitnoï in slot 1,
# Streamlit in slot 2, on the light chart surface, with its ink and chrome.
COLORS = {"blitnoi": "#2a78d6", "streamlit": "#eb6834", "blitnoi-session": "#7a4fd6"}
# Blitnoï on a free-threaded interpreter, as blitnoi-3.15t: slot 3; on an
# interpreter with its JIT compiler on, as blitnoi-3.14+JIT: slot 4. Below
# 3:1 on the surface, both always come with their legend and the tables.
FREE_THREADED_COLOR = "#1baf7a"
JIT_COLOR = "#eda100"


def _color(name: str) -> str:
    """The color of `name`: its own slot, and for Blitnoï on another
    interpreter the slot of what that interpreter is, so that one of them
    joining the chart never repaints the other."""
    if name in COLORS:
        return COLORS[name]
    return JIT_COLOR if name.endswith("+JIT") else FREE_THREADED_COLOR


def _label(name: str) -> str:
    """ "Blitnoï (Python 3.15t)" for blitnoi-3.15t, "Blitnoï (Python 3.14, JIT)"
    for blitnoi-3.14+JIT."""
    if name in LABELS:
        return LABELS[name]
    package, _, python = name.partition("-")
    python = python.replace("+JIT", ", JIT")
    return f"{LABELS.get(package, package)} (Python {python})" if python else name


def _configs(names: Any) -> list[str]:
    """The frameworks in the order the charts show them: Streamlit, Blitnoï,
    Blitnoï with the session protocol in older runs, then Blitnoï on other
    interpreters."""
    return sorted(
        names,
        key=lambda n: (n != "streamlit", n != "blitnoi", n != "blitnoi-session", n),
    )


SURFACE = "#ffffff"
INK = "#0b0b0b"
INK_2 = "#52514e"
MUTED = "#898781"
GRID = "#e1e0d9"
AXIS = "#c3c2b7"
HEADER_FILL = "#f0efec"
# The status color of a warning, which always comes with its label.
WARNING = "#fab219"

# The benchmarks of the suite, the section each gets, and its charts.
KINDS = {
    "bench_import.py": ("Load time", ["load-time"]),
    "bench_page_load.py": ("Page display", ["page-load"]),
    "bench_load.py": (
        "Interactions under load",
        ["interactions-latency", "interactions-throughput", "interactions-memory"],
    ),
    "bench_sessions.py": ("Idle sessions", ["sessions"]),
    "bench_assets.py": ("Static files", ["assets"]),
    "bench_ramp.py": ("Ramp-up", ["ramp"]),
}

_WORSE = {"faster": "slower", "smaller": "larger", "more": "fewer"}
# Which way of a panel's value axis is better, written on its right.
_BETTER = {"faster": "lower", "smaller": "lower", "more": "higher"}

# The width of the charts, in inches: the text of an A4 portrait page, so
# that the PDF shows them at their size.
FIGURE_WIDTH = 7.2
# The height of a line of a chart's subtitle, in inches.
_SUBTITLE_LINE = 0.16

plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        # The same SVG for the same results, so that git diffs stay small.
        "svg.hashsalt": "blitnoi-bench",
        "axes.edgecolor": AXIS,
        "axes.labelcolor": MUTED,
        "axes.labelsize": 7.5,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
    }
)


# Results.


def read_record(path: Path) -> Any:
    """A JSON file of a run. Runs recorded before the rename to Blitnoï name
    it bitnae."""
    return json.loads(path.read_text(encoding="utf-8").replace('"bitnae', '"blitnoi'))


def load_results(data: Path) -> dict[str, Any]:
    """The results of a run, by benchmark; those of the page display and
    load benchmarks by app."""
    results: dict[str, Any] = {"import": None, "page-load": {}, "load": {}}
    results |= {"sessions": None, "assets": None, "ramp": None}
    for path in sorted(data.glob("*.json")):
        record = read_record(path)
        bench = record.get("bench")
        if bench in {"page-load", "load"}:
            results[bench][record["app"]] = record
        elif bench in results:
            results[bench] = record
    return results


def _apps(records: dict[str, Any]) -> list[str]:
    def rank(app: str) -> tuple[int, str]:
        return (APP_ORDER.index(app) if app in APP_ORDER else len(APP_ORDER), app)

    return sorted(records, key=rank)


def _by_framework(
    record: dict, key: Callable[[dict], Any], metric: Callable[[dict], Any]
) -> tuple[list[Any], dict[str, list[Any]]]:
    """The keys the Streamlit and Blitnoï levels share, and `metric` of each
    framework's level at those keys, None where a variant has none."""
    levels = {
        name: {key(level): level for level in of_name}
        for name, of_name in record.get("levels", {}).items()
    }
    keys = [k for k in levels.get("streamlit", {}) if k in levels.get("blitnoi", {})]
    values = {
        name: [metric(of_name[k]) if k in of_name else None for k in keys]
        for name, of_name in levels.items()
        if name in FRAMEWORKS or any(k in of_name for k in keys)
    }
    return keys, values


def _paired(record: dict, key: Callable[[dict], Any]) -> list[tuple[Any, dict, dict]]:
    """The levels both frameworks reached, by `key`, in order."""
    levels = record.get("levels", {})
    streamlit = {key(level): level for level in levels.get("streamlit", [])}
    blitnoi = {key(level): level for level in levels.get("blitnoi", [])}
    shared = [k for k in streamlit if k in blitnoi]
    return [(k, streamlit[k], blitnoi[k]) for k in shared]


def advantage(
    streamlit: float | None, blitnoi: float | None, better: str
) -> float | None:
    """How many times better Blitnoï does than Streamlit: above 1 when it is
    better, below 1 when it is worse."""
    if not streamlit or not blitnoi:
        return None
    return blitnoi / streamlit if better == "more" else streamlit / blitnoi


def _factor(ratio: float) -> str:
    """How many times better, whichever framework is: "×3.9"."""
    value = ratio if ratio >= 1 else 1 / ratio
    return f"×{value:,.0f}" if value >= 100 else f"×{value:,.1f}"


def _factor_label(ratio: float, better: str) -> str:
    """Blitnoï's advantage, as the charts write it above a group of bars;
    within 5 %, both do as well."""
    if ratio >= 1 or 1 / ratio < 1.05:
        return _factor(max(ratio, 1.0))
    return f"{_factor(ratio)} {_WORSE[better]}"


def _compact_factor(value: float) -> str:
    """A tick of the overview's axis: "×10", "×1k", on either side of ×1."""
    value = value if value >= 1 else 1 / value
    return f"×{value / 1000:,.0f}k" if value >= 1000 else f"×{value:,.0f}"


def _number(value: float) -> str:
    if value >= 10:
        return f"{value:,.0f}"
    return f"{value:g}"


def _users(count: int) -> str:
    return "1 user" if count == 1 else f"{count:,} users"


def _median(summary: dict) -> float | None:
    return summary.get("median")


# Marks.


class _Bar(Patch):
    """One bar of a group: bar `index` of `count` around the category at
    `position`, from `base` to `value` on the value axis.

    Its thickness is in points, capped by the room its category has, with a
    2-point gap between the bars of a group, a rounded data end and a square
    base. Its shape is computed in display space when it is drawn, so that
    it holds on a log scale and at any size.
    """

    _GAP = 2.0
    _RADIUS = 3.0

    def __init__(
        self,
        position: float,
        index: int,
        count: int,
        base: float,
        value: float,
        *,
        horizontal: bool = False,
        span: float = 1.0,
        thickness: float = 16.0,
        **kwargs: Any,
    ) -> None:
        super().__init__(edgecolor="none", linewidth=0, **kwargs)
        self._position, self._index, self._count = position, index, count
        self._base, self._value = base, value
        self._horizontal, self._span, self._thickness = horizontal, span, thickness

    def get_transform(self) -> IdentityTransform:
        return IdentityTransform()

    def _to_display(self, value: float, category: float) -> tuple[float, float]:
        """(value, category) in pixels, whichever way the bar goes."""
        point = (value, category) if self._horizontal else (category, value)
        x, y = self.axes.transData.transform(point)
        return (x, y) if self._horizontal else (y, x)

    def get_path(self) -> MplPath:
        points = self.figure.dpi / 72
        base, center = self._to_display(self._base, self._position)
        tip, _ = self._to_display(self._value, self._position)
        _, next_center = self._to_display(self._base, self._position + self._span)
        room = abs(next_center - center) * 0.78
        gap = self._GAP * points
        thickness = min(
            self._thickness * points, (room - gap * (self._count - 1)) / self._count
        )
        width = thickness * self._count + gap * (self._count - 1)
        start = center - width / 2 + self._index * (thickness + gap)
        end = start + thickness
        direction = 1 if tip >= base else -1
        radius = min(self._RADIUS * points, thickness / 2, abs(tip - base))
        shoulder = tip - direction * radius
        vertices = [
            (base, start),
            (shoulder, start),
            (tip, start),
            (tip, start + radius),
            (tip, end - radius),
            (tip, end),
            (shoulder, end),
            (base, end),
            (base, start),
        ]
        codes = [
            MplPath.MOVETO,
            MplPath.LINETO,
            MplPath.CURVE3,
            MplPath.CURVE3,
            MplPath.LINETO,
            MplPath.CURVE3,
            MplPath.CURVE3,
            MplPath.LINETO,
            MplPath.CLOSEPOLY,
        ]
        if not self._horizontal:
            vertices = [(category, value) for value, category in vertices]
        return MplPath(vertices, codes)


def _limits(values: Sequence[float | None], log: bool) -> tuple[float, float]:
    """The value axis of bars: from zero, or from the decade below the
    smallest on a log scale, with room above the largest for its label."""
    shown = [value for value in values if value]
    if not shown:
        return (1, 10) if log else (0, 1)
    if log:
        base = 10 ** math.floor(math.log10(min(shown) * 0.9))
        return base, 10 ** math.ceil(math.log10(max(shown) * 4))
    return 0, max(shown) * 1.22


def _style(ax: Any, *, log: bool) -> None:
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(AXIS)
    ax.spines["bottom"].set_linewidth(0.8)
    ax.tick_params(axis="both", length=0, labelsize=7.5, labelcolor=INK_2, pad=4)
    ax.grid(axis="y", color=GRID, linewidth=0.6, linestyle="-")
    ax.set_axisbelow(True)
    if log:
        ax.yaxis.set_major_locator(ticker.LogLocator(base=10, numticks=12))
    ax.yaxis.set_minor_locator(ticker.NullLocator())
    ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda v, _: _number(v)))


def _grouped(
    ax: Any,
    categories: Sequence[str],
    values: dict[str, list[float | None]],
    *,
    better: str,
    log: bool,
    limits: tuple[float, float] | None = None,
) -> None:
    """A bar per framework for each category (Streamlit, Blitnoï, then its
    variants), with Blitnoï's advantage over Streamlit written above."""
    if log:
        ax.set_yscale("log")
    names = _configs(values)
    base, top = limits or _limits([v for f in names for v in values[f]], log)
    for position in range(len(categories)):
        for index, framework in enumerate(names):
            value = values[framework][position]
            if value:
                ax.add_patch(
                    _Bar(
                        position,
                        index,
                        len(names),
                        base,
                        value,
                        facecolor=_color(framework),
                    )
                )
        pair = [values[f][position] for f in FRAMEWORKS if f in values]
        ratio = advantage(*pair, better) if len(pair) == 2 else None
        if ratio is not None:
            ax.annotate(
                _factor_label(ratio, better),
                (position, max(values[f][position] or 0 for f in names)),
                xytext=(0, 3),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=7,
                color=INK_2,
            )
    ax.set_xlim(-0.6, len(categories) - 0.4)
    ax.set_ylim(base, top)
    ax.set_xticks(range(len(categories)), categories)
    _style(ax, log=log)


def _figure(
    title: str,
    subtitle: str,
    *,
    rows: int = 1,
    columns: int = 1,
    width: float = FIGURE_WIDTH,
    panel_height: float = 2.3,
    sharey: bool = False,
    gap: float = 0.8,
    names: Sequence[str] = FRAMEWORKS,
    labels: dict[str, str] | None = None,
) -> tuple[Any, Any]:
    """A figure of panels, with its title, what it shows, and the legend of
    the frameworks; `gap` is the room between rows of panels, in inches."""
    # Room for the panels' titles and what is better, below the header.
    header = _header_height(subtitle, width) + 0.47
    footer = 0.5
    height = header + footer + rows * panel_height + (rows - 1) * gap
    fig, axes = plt.subplots(
        rows, columns, figsize=(width, height), sharey=sharey, squeeze=False
    )
    fig.patch.set_facecolor(SURFACE)
    fig.subplots_adjust(
        left=0.75 / width,
        right=1 - 0.2 / width,
        top=1 - header / height,
        bottom=footer / height,
        wspace=0.35,
        hspace=gap / panel_height,
    )
    labels = labels or {}
    handles = [
        Patch(facecolor=_color(n), edgecolor="none", label=labels.get(n, _label(n)))
        for n in names
    ]
    _header(fig, title, subtitle, width, height, handles)
    return fig, axes


def _subtitle_lines(subtitle: str, width: float) -> list[str]:
    # About 0.068 inch per character of the subtitle's size.
    return textwrap.wrap(subtitle, int((width - 0.4) / 0.068))


def _header_height(subtitle: str, width: float) -> float:
    """The height of a figure's header, in inches: its title, its subtitle,
    and the legend below them."""
    return 0.46 + _SUBTITLE_LINE * len(_subtitle_lines(subtitle, width)) + 0.4


def _header(
    fig: Any,
    title: str,
    subtitle: str,
    width: float,
    height: float,
    handles: list[Any] | None = None,
) -> None:
    """The figure's title, its subtitle, and the legend below them, on the
    left: the frameworks' unless `handles` says otherwise."""
    left = 0.2 / width
    fig.text(
        left, 1 - 0.16 / height, title, ha="left", va="top",
        fontsize=12, fontweight="bold", color=INK,
    )  # fmt: skip
    lines = _subtitle_lines(subtitle, width)
    fig.text(
        left, 1 - 0.46 / height, "\n".join(lines), ha="left", va="top",
        fontsize=8.5, color=INK_2, linespacing=1.3,
    )  # fmt: skip
    legend_top = 0.46 + _SUBTITLE_LINE * len(lines) + 0.08
    fig.legend(
        handles=handles
        or [
            Patch(facecolor=COLORS[f], edgecolor="none", label=LABELS[f])
            for f in FRAMEWORKS
        ],
        loc="upper left",
        bbox_to_anchor=(left, 1 - legend_top / height),
        ncol=len(handles or FRAMEWORKS),
        frameon=False,
        fontsize=8.5,
        labelcolor=INK_2,
        handlelength=1.0,
        handleheight=0.9,
        handletextpad=0.5,
        columnspacing=1.4,
        borderpad=0,
        borderaxespad=0,
    )


def _panel_title(ax: Any, title: str, better: str) -> None:
    """The panel's title, and below it whether lower or higher values are
    better."""
    ax.set_title(title, loc="left", fontsize=9, color=INK, pad=18)
    ax.annotate(
        f"{_BETTER[better]} is better", (0, 1), xycoords="axes fraction",
        xytext=(0, 6), textcoords="offset points", ha="left", va="bottom",
        fontsize=7, color=INK_2,
    )  # fmt: skip


# Charts.


def load_time_chart(record: dict | None) -> Any:
    if record is None:
        return None
    names = _configs(record["import_seconds"])
    fig, axes = _figure(
        "Load time",
        "Median of the imports and server starts. Above each pair: how many "
        "times faster or smaller Blitnoï is.",
        columns=2,
        names=names,
    )
    time_ax, memory_ax = axes[0]

    def medians(key: str, scale: float) -> dict[str, list[float | None]]:
        return {f: [_median(record[k][f]) * scale for k in key.split()] for f in names}

    _grouped(
        time_ax,
        ["Import", "Server ready"],
        medians("import_seconds server_startup_seconds", 1000),
        better="faster",
        log=False,
    )
    _panel_title(time_ax, "Time", "faster")
    time_ax.set_ylabel("ms")
    _grouped(
        memory_ax,
        ["After import", "Server ready"],
        medians("import_peak_bytes server_rss_bytes", 1 / 2**20),
        better="smaller",
        log=False,
    )
    _panel_title(memory_ax, "Memory of the process", "smaller")
    memory_ax.set_ylabel("MB")
    return fig


def page_load_chart(records: dict[str, dict]) -> Any:
    apps = [app for app in _apps(records) if records[app].get("summaries")]
    if not apps:
        return None
    names = _configs(
        set.intersection(
            *(set(records[app]["summaries"].get("cold", {})) for app in apps)
        )
        or FRAMEWORKS
    )
    fig, axes = _figure(
        "Page display",
        "Median time until the app's last element is in the page, in headless "
        "Chrome. Above each pair: how many times faster Blitnoï is.",
        rows=2,
        sharey=True,
        panel_height=2.0,
        names=names,
    )
    panels = []
    for cache in ("cold", "warm"):
        values = {
            f: [
                None
                if (
                    median := _median(
                        records[app]["summaries"][cache][f]["app_displayed"]
                    )
                )
                is None
                else median * 1000
                for app in apps
            ]
            for f in names
        }
        panels.append((cache, values))
    limits = _limits([v for _, vs in panels for f in names for v in vs[f]], False)
    for row, (cache, values) in zip(axes, panels, strict=True):
        _grouped(row[0], apps, values, better="faster", log=False, limits=limits)
        _panel_title(row[0], f"{cache.capitalize()} cache", "faster")
        row[0].set_ylabel("ms")
    return fig


def _small_multiples(
    panels: list[tuple[str, list[str], dict[str, list[float | None]]]],
    *,
    title: str,
    subtitle: str,
    better: str,
    log: bool,
    unit: str,
    xlabel: str,
    columns: int = 3,
    gap: float = 0.8,
) -> Any:
    if not panels:
        return None
    columns = min(columns, len(panels))
    rows = math.ceil(len(panels) / columns)
    names = _configs({f for _, _, values in panels for f in values})
    fig, axes = _figure(
        title,
        subtitle,
        rows=rows,
        columns=columns,
        sharey=True,
        panel_height=1.9,
        gap=gap,
        names=names,
    )
    limits = _limits(
        [v for _, _, values in panels for f in values for v in values[f]], log
    )
    for ax, (name, categories, values) in zip(axes.flat, panels, strict=False):
        _grouped(ax, categories, values, better=better, log=log, limits=limits)
        _panel_title(ax, name, better)
        if xlabel:
            ax.set_xlabel(xlabel)
    for ax in axes.flat[len(panels) :]:
        ax.set_visible(False)
    for row in axes:
        row[0].set_ylabel(unit)
    return fig


def interactions_chart(
    records: dict[str, dict],
    *,
    metric: Callable[[dict], float | None],
    title: str,
    subtitle: str,
    better: str,
    log: bool,
    unit: str,
) -> Any:
    panels = []
    for app in _apps(records):
        users, values = _by_framework(
            records[app], lambda level: level["users"], metric
        )
        if users:
            panels.append((app, [f"{u:,}" for u in users], values))
    return _small_multiples(
        panels,
        title=title,
        subtitle=subtitle,
        better=better,
        log=log,
        unit=unit,
        xlabel="users at once",
    )


def sessions_chart(record: dict | None) -> Any:
    if record is None:
        return None
    targets, _ = _by_framework(record, lambda level: level["target"], lambda level: 0)
    if not targets:
        return None
    categories = [f"{target:,}" for target in targets]
    fig, axes = _figure(
        "Idle sessions",
        f"With every session of the {record.get('app', 'hello')} app open and idle. "
        "Above each pair: how many times better Blitnoï does.",
        columns=3,
        panel_height=2.1,
        names=_configs(record.get("levels", {})),
    )
    specs = [
        ("Memory per session", "KiB", "smaller", False,
         lambda level: level["memory_per_session_bytes"] / 1024),
        ("Opened per second", "per second", "more", True,
         lambda level: level["opens_per_second"]),
        ("One more user, median", "ms", "faster", True,
         lambda level: (_median(level["probe_seconds"]) or 0) * 1000),
    ]  # fmt: skip
    for ax, (name, unit, better, log, metric) in zip(axes[0], specs, strict=True):
        _, values = _by_framework(record, lambda level: level["target"], metric)
        _grouped(ax, categories, values, better=better, log=log)
        _panel_title(ax, name, better)
        ax.set_ylabel(unit)
        ax.set_xlabel("open sessions")
    return fig


def assets_chart(record: dict | None) -> Any:
    if record is None:
        return None
    by_key = lambda level: (level["file"], level["connections"])  # noqa: E731
    keys, _ = _by_framework(record, by_key, lambda level: 0)
    panels = []
    for file in dict.fromkeys(key[0] for key in keys):
        connections = [key[1] for key in keys if key[0] == file]
        panels.append((file, [f"{c:,}" for c in connections]))
    if not panels:
        return None
    fig, axes = _figure(
        "Static files",
        "The same file downloaded again and again, compressed as Chrome asks. "
        "Above each pair: how many times better Blitnoï does.",
        rows=len(panels),
        columns=2,
        panel_height=2.0,
        names=_configs(record.get("levels", {})),
    )
    specs = [
        ("requests per second", "per second", "more",
         lambda level: level["requests_per_second"]),
        ("latency, p95", "ms", "faster",
         lambda level: (level["latency_seconds"].get("p95") or 0) * 1000),
    ]  # fmt: skip
    for row, (file, categories) in zip(axes, panels, strict=True):
        for ax, (name, unit, better, metric) in zip(row, specs, strict=True):
            of_file, values = _by_framework(record, by_key, metric)
            values = {
                f: [v for key, v in zip(of_file, vs, strict=True) if key[0] == file]
                for f, vs in values.items()
            }
            _grouped(ax, categories, values, better=better, log=True)
            _panel_title(ax, f"{file}: {name}", better)
            ax.set_ylabel(unit)
            ax.set_xlabel("connections")
    return fig


def _python_labels(names: Sequence[str], pythons: dict[str, str]) -> dict[str, str]:
    """With Blitnoï on several interpreters, the label of each says which:
    "Blitnoï (Python 3.13)" beside "Blitnoï (Python 3.15t)"."""
    if (
        not any(name.startswith("blitnoi-") for name in names)
        or "blitnoi" not in pythons
    ):
        return {}
    version = pythons["blitnoi"]
    short = ".".join(version.removesuffix("t").split(".")[:2])
    return {
        "blitnoi": f"Blitnoï (Python {short}{'t' if version.endswith('t') else ''})"
    }


def ramp_chart(record: dict | None) -> Any:
    """The ramp-up, second by second: one line per framework in each panel,
    over the same time."""
    if record is None:
        return None
    frameworks = record.get("frameworks", {})
    shown = [f for f in _configs(frameworks) if frameworks[f].get("series")]
    if not shown:
        return None
    ramp_end = math.ceil(record["users"] / record["spawn_rate"])
    fig, axes = _figure(
        "Ramp-up",
        f"{record['spawn_rate']:,} more users per second on the {record['app']} "
        f"app, up to {record['users']:,} at {ramp_end} s (the vertical line), "
        f"then {record['hold']} s with all of them. Each user interacts every "
        f"{record['think'].replace(',', ' to ')} seconds.",
        rows=5,
        panel_height=1.25,
        gap=0.62,
        names=shown,
        labels=_python_labels(shown, record.get("pythons", {})),
    )
    panels = [
        ("Users waiting for a session", "users", "smaller", False,
         lambda point: point["waiting"]),
        ("Interactions per second", "per second", "more", False,
         lambda point: point["interactions_per_second"]),
        ("Interaction latency, p95", "ms", "faster", True,
         lambda point: point["interaction_p95_ms"]),
        ("Failures per second", "per second", "smaller", False,
         lambda point: point["failures_per_second"]),
        ("Server memory", "MB", "smaller", False,
         lambda point: point.get("server_rss_bytes", 0) / 2**20 or None),
    ]  # fmt: skip
    end = max(frameworks[f]["series"][-1]["seconds"] for f in shown)
    for ax, (title, unit, better, log, metric) in zip(axes[:, 0], panels, strict=True):
        values = []
        for framework in shown:
            series = frameworks[framework]["series"]
            ys = [metric(point) for point in series]
            values += [y for y in ys if y]
            xs = [point["seconds"] for point in series]
            ax.plot(
                xs,
                [math.nan if y is None else y for y in ys],
                color=_color(framework),
                linewidth=1.5,
                solid_joinstyle="round",
                solid_capstyle="round",
            )
            # A value between two gaps draws no line: it gets a dot, with a
            # ring of the surface's color.
            alone = [
                (x, y)
                for i, (x, y) in enumerate(zip(xs, ys, strict=True))
                if y is not None
                and (i == 0 or ys[i - 1] is None)
                and (i == len(ys) - 1 or ys[i + 1] is None)
            ]
            if alone:
                ax.scatter(
                    *zip(*alone, strict=True),
                    s=22,
                    color=_color(framework),
                    edgecolors=SURFACE,
                    linewidths=1.2,
                    zorder=3,
                )
        if log:
            ax.set_yscale("log")
            ax.set_ylim(*_limits(values, log=True))
        else:
            ax.set_ylim(0, max(values, default=1) * 1.15 or 1)
        ax.set_xlim(0, end)
        ax.axvline(ramp_end, color=AXIS, linewidth=0.8, zorder=1)
        _style(ax, log=log)
        _panel_title(ax, title, better)
        ax.set_ylabel(unit)
    for ax in axes[:-1, 0]:
        ax.tick_params(labelbottom=False)
    axes[-1][0].set_xlabel("seconds since the first user arrived")
    return fig


def network_charts(record: dict, stem: Path) -> list[Path]:
    """The charts of bench/bench_network.py, as `stem`-name.svg and .png:
    interactions and page display, by network, for each app."""
    apps = [app for app in _apps(record["apps"]) if record["apps"][app]]
    machine = ""
    if record.get("server_cpus"):
        cores = len(record["server_cpus"])
        machine = f" The servers run on {cores} core{'s' if cores > 1 else ''}"
        machine += (
            f" fixed at {record['cpu_mhz']:,} MHz." if record.get("cpu_mhz") else "."
        )
    charts = []
    for name, key, title, subtitle, log in (
        ("interactions", "interaction_seconds", "Interactions by network",
         ("Median time from a user's interaction until the run finished, log "
          "scale, for each network: its round trip, and its rates down and up."),
         True),
        ("display", "cold_displayed_seconds", "Page display by network",
         ("Median time until the app's last element is in the page, in headless "
          "Chrome with an empty cache, for each network."), False),
    ):  # fmt: skip
        panels = []
        for app in apps:
            entries = record["apps"][app]
            names = _configs(entries[0]["frameworks"])
            values = {
                f: [
                    None
                    if (v := _median(entry["frameworks"][f][key])) is None
                    else v * 1000
                    for entry in entries
                ]
                for f in names
            }
            # Round trip, rates, unit: one line each, or the rates of
            # neighbouring networks overlap.
            categories = [
                entry["label"].replace(", ", "\n").replace(" Mbit/s", "\nMbit/s")
                for entry in entries
            ]
            panels.append((app, categories, values))
        fig = _small_multiples(
            panels,
            title=title,
            subtitle=subtitle + machine + " Above each pair: how many times "
            "faster Blitnoï is.",
            better="faster",
            log=log,
            unit="ms",
            # The labels say what they are, on three lines.
            xlabel="",
            columns=2,
            gap=1.0,
        )
        if fig is None:
            continue
        for suffix, options in (
            (".svg", {"metadata": {"Date": None}}),
            (".png", {"dpi": 160}),
        ):
            path = stem.with_name(f"{stem.name}-{name}{suffix}")
            fig.savefig(path, facecolor=SURFACE, **options)
            charts.append(path)
        plt.close(fig)
    return charts


# The overview: Blitnoï's advantage on every headline measure.


def overview_sections(results: dict[str, Any]) -> list[tuple[str, list]]:
    """The sections of the overview, each a list of (measure, ratio)."""
    sections: list[tuple[str, list]] = []
    record = results["import"]
    if record:
        rows = []
        for label, key, better in (
            ("Import time", "import_seconds", "faster"),
            ("Memory after import", "import_peak_bytes", "smaller"),
            ("Server ready", "server_startup_seconds", "faster"),
            ("Server memory, ready", "server_rss_bytes", "smaller"),
        ):
            pair = [_median(record[key][f]) for f in FRAMEWORKS]
            rows.append((label, advantage(*pair, better)))
        sections.append(("Load time", rows))
    pages = results["page-load"]
    for cache in ("cold", "warm"):
        rows = []
        for app in _apps(pages):
            summaries = pages[app].get("summaries", {}).get(cache)
            if summaries:
                pair = [_median(summaries[f]["app_displayed"]) for f in FRAMEWORKS]
                rows.append((app, advantage(*pair, "faster")))
        sections.append((f"Page display, {cache} cache", rows))
    latency, throughput = [], []
    for app in _apps(results["load"]):
        levels = _paired(results["load"][app], lambda level: level["users"])
        if not levels:
            continue
        for users, s, b in [levels[0], levels[-1]][: len(levels)]:
            pair = [s["rerun_seconds"].get("p95"), b["rerun_seconds"].get("p95")]
            latency.append((f"{app}, {_users(users)}", advantage(*pair, "faster")))
        users, s, b = levels[-1]
        pair = [s["reruns_per_second"], b["reruns_per_second"]]
        throughput.append((f"{app}, {_users(users)}", advantage(*pair, "more")))
    sections.append(("Interaction latency, p95", latency))
    sections.append(("Interactions per second", throughput))
    record = results["sessions"]
    if record and (levels := _paired(record, lambda level: level["target"])):
        target, s, b = levels[-1]
        sections.append(
            (
                f"{target:,} idle sessions",
                [
                    ("Memory per session", advantage(
                        s["memory_per_session_bytes"],
                        b["memory_per_session_bytes"], "smaller")),
                    ("One more user", advantage(
                        _median(s["probe_seconds"]),
                        _median(b["probe_seconds"]), "faster")),
                    ("Sessions opened per s", advantage(
                        s["opens_per_second"], b["opens_per_second"], "more")),
                ],
            )
        )  # fmt: skip
    record = results["assets"]
    if record:
        rows = []
        levels = _paired(record, lambda level: (level["file"], level["connections"]))
        for file in dict.fromkeys(key[0] for key, _, _ in levels):
            of_file = [(key[1], s, b) for key, s, b in levels if key[0] == file]
            for connections, s, b in [of_file[0], of_file[-1]][: len(of_file)]:
                pair = [s["requests_per_second"], b["requests_per_second"]]
                rows.append(
                    (f"{file}, {connections:,} conn.", advantage(*pair, "more"))
                )
        sections.append(("Static files, requests per s", rows))
    record = results["ramp"]
    frameworks = (record or {}).get("frameworks", {})
    if "streamlit" in frameworks:
        s = frameworks["streamlit"]["summary"]
        rows = []
        for name in _configs(frameworks):
            if name == "streamlit":
                continue
            b = frameworks[name]["summary"]
            # The rows of Blitnoï on another interpreter say which.
            suffix = "" if name == "blitnoi" else f", {name.partition('-')[2]}"
            rows += [
                (f"Peak interactions per s{suffix}", advantage(
                    s["peak_interactions_per_second"],
                    b["peak_interactions_per_second"], "more")),
                (f"Users served{suffix}", advantage(
                    s["users_served"], b["users_served"], "more")),
                (f"With a session at the top{suffix}", advantage(
                    s["users_with_a_session_at_the_top"],
                    b["users_with_a_session_at_the_top"], "more")),
            ]  # fmt: skip
        sections.append((f"Ramp-up to {record['users']:,} users", rows))
    return [
        (title, [(label, ratio) for label, ratio in rows if ratio])
        for title, rows in sections
        if any(ratio for _, ratio in rows)
    ]


_ROW, _SECTION_HEADER, _SECTION_GAP = 0.19, 0.3, 0.14


def _section_height(rows: list) -> float:
    return _SECTION_HEADER + len(rows) * _ROW


def _balance(sections: list, columns: int) -> list[list]:
    """The sections in `columns` columns, in order, as even as can be."""
    columns = min(columns, len(sections))
    best, best_height = None, math.inf
    for cuts in itertools.combinations(range(1, len(sections)), columns - 1):
        bounds = [0, *cuts, len(sections)]
        split = [sections[a:b] for a, b in itertools.pairwise(bounds)]
        height = max(_column_height(column) for column in split)
        if height < best_height:
            best, best_height = split, height
    return best or [sections]


def _column_height(sections: list) -> float:
    heights = [_section_height(rows) for _, rows in sections]
    return sum(heights) + _SECTION_GAP * (len(heights) - 1)


def overview_chart(results: dict[str, Any]) -> Any:
    sections = overview_sections(results)
    if not sections:
        return None
    columns = _balance(sections, 2)
    ratios = [ratio for _, rows in sections for _, ratio in rows]
    right = 10 ** max(1, math.ceil(math.log10(max(*ratios, 1) * 3)))
    left = 10 ** -max(1, math.ceil(math.log10(max(1 / min(ratios), 1) * 3)))
    width = FIGURE_WIDTH
    subtitle = (
        "One bar per measure, on a log scale from ×1, where both do as well: "
        "blue when Blitnoï does better, orange when Streamlit does."
    )
    header, bottom_margin = _header_height(subtitle, width) + 0.1, 0.45
    plot_height = max(_column_height(column) for column in columns)
    height = header + bottom_margin + plot_height
    fig = plt.figure(figsize=(width, height))
    fig.patch.set_facecolor(SURFACE)
    _header(
        fig,
        "At a glance: how many times better Blitnoï does than Streamlit",
        subtitle,
        width,
        height,
        handles=[
            Patch(facecolor=COLORS["blitnoi"], label="Blitnoï better"),
            Patch(facecolor=COLORS["streamlit"], label="Streamlit better"),
        ],
    )
    label_width = 1.55
    column_width = (width - 0.4) / len(columns)
    for number, column in enumerate(columns):
        column_height = _column_height(column)
        x0 = 0.2 + number * column_width + label_width
        ax = fig.add_axes(
            [
                x0 / width,
                (bottom_margin + plot_height - column_height) / height,
                (column_width - label_width - 0.35) / width,
                column_height / height,
            ]
        )
        _overview_column(ax, fig, column, left, right, label_width)
    return fig


def _overview_column(
    ax: Any, fig: Any, sections: list, left: float, right: float, label_width: float
) -> None:
    height = _column_height(sections)
    ax.set_xscale("log")
    ax.set_xlim(left, right)
    ax.set_ylim(height, 0)
    labels = offset_copy(
        ax.get_yaxis_transform(), fig=fig, x=-label_width * 72 + 2, units="points"
    )
    y = 0.0
    for title, rows in sections:
        ax.text(
            0, y + _SECTION_HEADER / 2 + 0.03, title, transform=labels,
            ha="left", va="center", fontsize=8, fontweight="bold", color=INK,
            clip_on=False,
        )  # fmt: skip
        y += _SECTION_HEADER
        for label, ratio in rows:
            center = y + _ROW / 2
            ax.text(
                0, center, label, transform=labels, ha="left", va="center",
                fontsize=7.5, color=INK_2, clip_on=False,
            )  # fmt: skip
            winner = "blitnoi" if ratio >= 1 else "streamlit"
            ax.add_patch(
                _Bar(
                    center, 0, 1, 1.0, ratio,
                    horizontal=True, span=_ROW, thickness=9, facecolor=COLORS[winner],
                )
            )  # fmt: skip
            ax.annotate(
                _factor(ratio),
                (ratio, center),
                xytext=(3 if ratio >= 1 else -3, 0),
                textcoords="offset points",
                ha="left" if ratio >= 1 else "right",
                va="center",
                fontsize=7,
                color=INK_2,
            )
            y += _ROW
        y += _SECTION_GAP
    ax.axvline(1, color=AXIS, linewidth=0.8, zorder=1)
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(AXIS)
    ax.spines["bottom"].set_linewidth(0.8)
    ax.set_yticks([])
    ax.grid(axis="x", color=GRID, linewidth=0.6, linestyle="-")
    ax.set_axisbelow(True)
    ax.xaxis.set_major_locator(ticker.LogLocator(base=10, numticks=12))
    ax.xaxis.set_minor_locator(ticker.NullLocator())
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda v, _: _compact_factor(v)))
    ax.tick_params(axis="x", length=0, labelsize=7, labelcolor=INK_2, pad=4)


# All the charts of a run.

CHART_TITLES = {
    "overview": "At a glance",
    "load-time": "Load time",
    "page-load": "Page display",
    "interactions-latency": "Interaction latency",
    "interactions-throughput": "Interactions per second",
    "interactions-memory": "Server memory under load",
    "sessions": "Idle sessions",
    "assets": "Static files",
    "ramp": "Ramp-up",
}


def _measured_memory(records: dict[str, dict]) -> bool:
    """Whether the load test read the servers' memory, which it cannot of a
    deployed server."""
    return any(
        level.get("memory_peak_bytes") is not None
        for record in records.values()
        for levels in record.get("levels", {}).values()
        for level in levels
    )


def make_charts(results: dict[str, Any], directory: Path) -> dict[str, dict]:
    """Draws the charts the results allow; returns their files by name."""
    load = results["load"]
    makers: dict[str, Callable[[], Any]] = {
        "overview": lambda: overview_chart(results),
        "load-time": lambda: load_time_chart(results["import"]),
        "page-load": lambda: page_load_chart(results["page-load"]),
        "interactions-latency": lambda: interactions_chart(
            load,
            metric=lambda level: (level["rerun_seconds"].get("p95") or 0) * 1000,
            title="Interaction latency",
            subtitle=(
                "p95 time from a user's interaction until the run finished, "
                "log scale. Above each pair: how many times faster Blitnoï is."
            ),
            better="faster",
            log=True,
            unit="ms",
        ),
        "interactions-throughput": lambda: interactions_chart(
            load,
            metric=lambda level: level["reruns_per_second"],
            title="Interactions per second",
            subtitle=(
                "Interactions the server answered per second, all users together, "
                "log scale. Above each pair: how many times more Blitnoï answers."
            ),
            better="more",
            log=True,
            unit="per second",
        ),
        "interactions-memory": lambda: (
            _measured_memory(load)
            and interactions_chart(
                load,
                metric=lambda level: level["memory_peak_bytes"] / 2**20,
                title="Server memory under load",
                subtitle=(
                    "Peak memory of the server while the users interacted. "
                    "Above each pair: how many times smaller Blitnoï's is."
                ),
                better="smaller",
                log=False,
                unit="MB",
            )
        ),
        "sessions": lambda: sessions_chart(results["sessions"]),
        "assets": lambda: assets_chart(results["assets"]),
        "ramp": lambda: ramp_chart(results["ramp"]),
    }
    directory.mkdir(exist_ok=True)
    charts = {}
    for name, make in makers.items():
        fig = make()
        if not fig:
            continue
        svg, png = directory / f"{name}.svg", directory / f"{name}.png"
        fig.savefig(svg, facecolor=SURFACE, metadata={"Date": None})
        fig.savefig(png, facecolor=SURFACE, dpi=160)
        plt.close(fig)
        charts[name] = {"svg": svg, "png": png, "title": CHART_TITLES[name]}
    return charts


# Conditions, as text.


def _date(text: str) -> str:
    return datetime.fromisoformat(text).strftime("%Y-%m-%d %H:%M UTC")


def _cores(summary: dict) -> str:
    return (
        f"{summary['mean_cores']:.2f} cores on average, "
        f"{summary['peak_cores']:.2f} at peak"
    )


def _cores_count(cores: float) -> str:
    """ "1 core", "0.5 core", "2 cores"."""
    return f"{cores:g} core" + ("s" if cores > 1 else "")


def _busiest(summary: dict) -> str:
    return ", ".join(f"{name} {cores:.2f}" for name, cores in summary["busiest"][:3])


def warnings(run: dict) -> list[str]:
    """What makes the results less than representative."""
    notes = []
    if run.get("quick"):
        notes.append(
            "Trial run with tiny parameters (--quick): its results are not "
            "representative."
        )
    git = run.get("git") or {}
    if git.get("changes"):
        notes.append(
            f"The working tree had uncommitted changes over {git['short']} "
            f"({len(git['changes'])} files): the results do not describe that "
            "commit alone."
        )
    if run.get("before", {}).get("disturbed"):
        notes.append(
            "The machine was not idle before the run: other processes used "
            f"{_cores(run['before'])}."
        )
    disturbed = [step for step in run["steps"] if step["others"].get("disturbed")]
    if disturbed:
        notes.append(
            f"Other processes competed with {len(disturbed)} of the "
            f"{len(run['steps'])} benchmarks for the CPU (see Benchmarks): "
            "their results are skewed. Run them again on an idle machine."
        )
    servers = run.get("servers") or {}
    if servers.get("config_files"):
        notes.append(
            "Config files set options besides those of Server settings: "
            + ", ".join(f"`{path}`" for path in servers["config_files"])
            + "."
        )
    if servers.get("variables"):
        notes.append(
            "Variables of the environment set options besides those of Server "
            "settings: " + ", ".join(f"`{name}`" for name in servers["variables"]) + "."
        )
    defaults = servers.get("defaults") or {}
    if defaults and defaults["blitnoi"] != defaults["streamlit"]:
        notes.append(
            f"Blitnoï's defaults are those of Streamlit {defaults['blitnoi']}, "
            f"and Streamlit is {defaults['streamlit']}: they may differ."
        )
    if run.get("failed"):
        notes.append(f"{run['failed']}: the report is incomplete.")
    return notes


def conditions_rows(run: dict) -> list[tuple[str, str]]:
    """The conditions of the run, as (name, value) with Markdown code."""
    environment, extra = run["environment"], run.get("conditions", {})
    git = run.get("git") or {}
    rows = [
        (
            "Date",
            (
                f"{_date(run['started'])} to {_date(run['finished'])} "
                f"({run['seconds'] / 60:,.0f} min)"
            ),
        ),
    ]
    if git:
        rows.append(
            (
                "Commit",
                (
                    f"`{git['commit']}` on `{git['branch']}`, of "
                    f"{_date(git['date'])}: {git['subject']}"
                ),
            )
        )
        rows.append(
            (
                "Working tree",
                "clean"
                if not git["changes"]
                else "uncommitted changes to "
                + ", ".join(f"`{line[3:]}`" for line in git["changes"]),
            )
        )
    libraries = extra.get("libraries", {})
    rows += [
        ("blitnoi", f"{environment['blitnoi']}, release build"),
        ("Streamlit", environment["streamlit"]),
        (
            "Python",
            (
                f"{environment['python']} for the clients, "
                f"{environment['server_python']} for the servers"
            ),
        ),
        ("Libraries", ", ".join(f"{k} {v}" for k, v in libraries.items())),
        (
            "Machine",
            (
                f"{environment['cpu']} ({environment['cpus']} threads), "
                f"{environment['memory_bytes'] / 2**30:,.1f} GiB of memory"
            ),
        ),
        ("System", environment["platform"]),
        ("CPU governor", extra.get("cpu_governor", "unknown")),
        *network_rows(run),
        ("Browser", extra.get("chrome", "unknown")),
        (
            "JIT Python",
            (
                f"{extra['jit']['version']} at `{extra['jit']['python']}`, which "
                "also serves Blitnoï in the ramp-up test with its JIT compiler on"
            )
            if extra.get("jit")
            else "none",
        ),
        (
            "Free-threaded Python",
            (
                f"{extra['free_threaded']['version']} at "
                f"`{extra['free_threaded']['python']}`, which also serves Blitnoï "
                "in the ramp-up test"
            )
            if extra.get("free_threaded")
            else "none",
        ),
        (
            "Load average at start",
            ", ".join(f"{load:.2f}" for load in environment["load_average"])
            + " (1, 5 and 15 min)",
        ),
    ]
    if before := run.get("before"):
        rows.append(
            (
                "Other processes, before",
                f"{_cores(before)}, over {before['seconds']:.0f} s",
            )
        )
    rows.append(("Command", f"`{run['command']}`"))
    return rows


def network_rows(run: dict) -> list[tuple[str, str]]:
    """Where the servers ran, as conditions rows: on this machine, on a few
    of its cores, behind a slowed-down network, or deployed elsewhere."""
    environment, extra = run["environment"], run.get("conditions", {})
    rows = []
    if deployments := extra.get("remote"):
        for name, d in deployments.items():
            text = d["url"]
            if d.get("scalingo"):
                text += (
                    f", Scalingo app `{d['scalingo']}` in {d.get('region', '?')}, "
                    f"container {d.get('container', '?')}"
                )
            if trip := d.get("round_trip_seconds"):
                text += (
                    f"; a health request takes {trip['median'] * 1000:,.1f} ms "
                    f"(median of {trip['n']}, min {trip['min'] * 1000:,.1f} ms)"
                )
            rows.append((f"Deployment of {name}", text))
        if client := extra.get("client"):
            rows.append(
                (
                    "Simulated users",
                    (
                        "page display from this machine; load and ramp-up from "
                        f"one-off {client['size']} containers of the Scalingo "
                        f"app `{client['scalingo']}` in {client['region']}, "
                        "near the deployments"
                    ),
                )
            )
        return rows
    if cpus := environment.get("server_cpus"):
        text = "cores " + ", ".join(str(cpu) for cpu in cpus)
        if mhz := extra.get("server_cpu_mhz"):
            text += f", fixed at {mhz:,} MHz"
        rows.append(("Server cores", text))
    if shaping := extra.get("network"):
        rows.append(("Network", shaping))
    return rows


def settings_rows(run: dict) -> list[tuple[str, str]]:
    """How the servers were configured, as (name, value) with Markdown code;
    none for a run from before the report said so."""
    servers = run.get("servers")
    if not servers:
        return []
    defaults = servers["defaults"]
    rows = [
        (
            "Options of every server",
            ", ".join(f"`{option}`" for option in servers["options"]),
        ),
        (
            "Other options",
            f"their defaults: those of Streamlit {defaults['streamlit']}, for both"
            if defaults["blitnoi"] == defaults["streamlit"]
            else (
                f"their defaults: those of Streamlit {defaults['streamlit']} for "
                f"Streamlit, of Streamlit {defaults['blitnoi']} for Blitnoï"
            ),
        ),
        (
            "Config files",
            ", ".join(f"`{path}`" for path in servers["config_files"]) or "none",
        ),
        (
            "Variables",
            ", ".join(f"`{name}`" for name in servers["variables"]) or "none",
        ),
    ]
    for framework in servers["frameworks"]:
        command = f"`{framework['command']}`"
        if framework["environment"]:
            command += ", with " + ", ".join(
                f"`{variable}`" for variable in framework["environment"]
            )
        rows.append((framework["name"], command))
    return rows


def settings_note(run: dict) -> str:
    """Where the servers ran, and what they ran."""
    same = (
        "the same app, whose `import streamlit as st` becomes "
        "`import blitnoi as st` for Blitnoï."
    )
    if deployments := run.get("conditions", {}).get("remote"):
        where = ", ".join(f"{name} at {d['url']}" for name, d in deployments.items())
        return (
            f"Every server is deployed, and reached over the Internet: {where}. "
            "Each serves one app at a time, under a path of its name, with the "
            f"options below (bench/scalingo/web.sh), and runs {same}"
        )
    address = run["environment"].get("server_address") or "127.0.0.1"
    return f"Every server listens on {address} and runs {same}"


def steps_rows(run: dict) -> list[list[str]]:
    rows = [
        ["Benchmark", "Duration", "Others, mean", "Others, peak", "Busiest", "Result"]
    ]
    for step in run["steps"]:
        others = step["others"]
        result = "failed" if step["exit_code"] else "ok"
        if others.get("disturbed"):
            result = "disturbed" if result == "ok" else f"{result}, disturbed"
        rows.append(
            [
                f"`{step['command'].removeprefix('python bench/')}`",
                f"{step['seconds']:,.0f} s",
                f"{others['mean_cores']:.2f} cores",
                f"{others['peak_cores']:.2f} cores",
                _busiest(others),
                result,
            ]
        )
    return rows


def _markdown_table(rows: Sequence[Sequence[str]]) -> list[str]:
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * len(rows[0])]
    lines += ["| " + " | ".join(row) + " |" for row in rows[1:]]
    return lines


def _kinds(run: dict) -> list[tuple[str, list[str], list[dict]]]:
    """The run's benchmarks by kind, in order: its title, its charts, and
    its steps."""
    kinds: dict[str, tuple[str, list[str], list[dict]]] = {}
    for step in run["steps"]:
        title, charts = KINDS.get(step["bench"], (step["bench"], []))
        kinds.setdefault(title, (title, charts, []))[2].append(step)
    return list(kinds.values())


def write_markdown(run: dict, charts: dict[str, dict], path: Path) -> None:
    git = run.get("git") or {}
    commit = f" on commit `{git['short']}`" if git else ""
    lines = [
        "# Benchmark report: Blitnoï vs Streamlit",
        "",
        f"Run of {_date(run['started'])}{commit}.",
        "",
    ]
    for note in warnings(run):
        lines += [f"> **Warning:** {note}", ""]
    lines += ["## Conditions", "", *_markdown_table([("", ""), *conditions_rows(run)])]
    if settings := settings_rows(run):
        lines += ["", "## Server settings", "", settings_note(run), ""]
        lines += _markdown_table([("", ""), *settings])
    lines += ["", "## Benchmarks", "", *_markdown_table(steps_rows(run)), ""]
    if "overview" in charts:
        lines += ["## At a glance", "", "![At a glance](charts/overview.svg)", ""]
    lines += ["The charts also exist as PNG, and the whole report as `report.pdf`.", ""]
    for title, names, steps in _kinds(run):
        lines += [f"## {title}", ""]
        for name in names:
            if name in charts:
                lines += [f"![{charts[name]['title']}](charts/{name}.svg)", ""]
        for step in steps:
            lines += [
                f"### `{step['command']}`",
                "",
                (
                    f"_{step['seconds']:,.0f} s; other processes: "
                    f"{_cores(step['others'])}_"
                ),
            ]
            # The benchmark's own headings go one level down.
            lines += [
                "#" + line if line.startswith("### ") else line
                for line in step["output"].splitlines()
            ]
            lines.append("")
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


# The PDF.


def _inline(text: str) -> str:
    """Markdown code, bold and italics as ReportLab's markup."""
    parts = text.split("`")
    out = []
    for index, part in enumerate(parts):
        escaped = escape(part)
        if index % 2:
            out.append(f'<font name="Mono">{escaped}</font>')
        else:
            bold = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", escaped)
            out.append(re.sub(r"(?<!\w)_([^_]+)_(?!\w)", r"<i>\1</i>", bold))
    return "".join(out)


def _plain(text: str) -> str:
    return re.sub(r"[`*]", "", text)


# A value that goes right in its column: a number, with its unit, or how many
# times better, as "1,862.6 ms", "100 %", "10/10" or "×3.9 faster".
_NUMERIC = re.compile(
    r"^[×\-–]?\d[\d,.]*(?:\s?[^\s\d]\S*)?"
    r"(?:\s(?:faster|slower|smaller|larger|more|fewer)(?:\sper request)?)?$"
)


def _column_widths(
    natural: list[float], minimum: list[float], width: float
) -> list[float]:
    """The widths of a table's columns: as wide as their text when the
    table fits, or else each at least its longest word, the wide columns
    sharing what is left in proportion to what they would need."""
    if sum(natural) <= width:
        return natural
    spare = width - sum(minimum)
    if spare <= 0:
        return [w * width / sum(minimum) for w in minimum]
    wanted = [n - m for n, m in zip(natural, minimum, strict=True)]
    total = sum(wanted) or 1.0
    return [m + spare * w / total for m, w in zip(minimum, wanted, strict=True)]


class _Pdf:
    """The PDF of a run, with ReportLab: A4 portrait, in the same sans as
    the charts."""

    def __init__(self, run: dict, charts: dict[str, dict]) -> None:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_RIGHT
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont

        self.run, self.charts = run, charts
        self.colors = colors
        fonts = Path(mpl.get_data_path()) / "fonts" / "ttf"
        for name, file in (
            ("Sans", "DejaVuSans.ttf"),
            ("Sans-Bold", "DejaVuSans-Bold.ttf"),
            ("Sans-Oblique", "DejaVuSans-Oblique.ttf"),
            ("Mono", "DejaVuSansMono.ttf"),
        ):
            pdfmetrics.registerFont(TTFont(name, str(fonts / file)))
        pdfmetrics.registerFontFamily(
            "Sans", normal="Sans", bold="Sans-Bold", italic="Sans-Oblique",
            boldItalic="Sans-Bold",
        )  # fmt: skip

        def style(name: str, **kwargs: Any) -> ParagraphStyle:
            base = {
                "fontName": "Sans",
                "fontSize": 8.5,
                "leading": 11.5,
                "textColor": INK,
            }
            return ParagraphStyle(name, **(base | kwargs))

        self.styles = {
            "title": style("title", fontName="Sans-Bold", fontSize=18, leading=22),
            "subtitle": style("subtitle", fontSize=10, leading=14, textColor=INK_2),
            "h1": style(
                "h1", fontName="Sans-Bold", fontSize=13, leading=17,
                spaceBefore=4, spaceAfter=6,
            ),
            "h2": style("h2", fontName="Sans-Bold", fontSize=9.5, leading=13, spaceBefore=8),
            "h3": style("h3", fontName="Sans-Bold", fontSize=8.5, textColor=INK_2,
                        spaceBefore=6, spaceAfter=3),
            "body": style("body"),
            "small": style("small", fontSize=7.5, leading=10, textColor=INK_2),
            "cell": style("cell", fontSize=7.5, leading=9.5),
            # For the wide tables of the load and static files benchmarks.
            "cell-small": style("cell-small", fontSize=6.5, leading=8.5),
            "cell-right-small": style(
                "cell-right-small", fontSize=6.5, leading=8.5, alignment=TA_RIGHT
            ),
            "header-cell-small": style(
                "header-cell-small", fontName="Sans-Bold", fontSize=6.5, leading=8.5
            ),
            "cell-right": style("cell-right", fontSize=7.5, leading=9.5, alignment=TA_RIGHT),
            "header-cell": style("header-cell", fontName="Sans-Bold", fontSize=7.5,
                                 leading=9.5),
            "warning": style(
                "warning", backColor=colors.HexColor("#fdf0d5"), borderPadding=(5, 6, 5, 6),
                borderColor=colors.HexColor(WARNING), borderWidth=0.8, spaceBefore=4,
                spaceAfter=8,
            ),
        }  # fmt: skip

    def paragraph(self, text: str, style: str = "body") -> Any:
        from reportlab.platypus import Paragraph

        return Paragraph(_inline(text), self.styles[style])

    def table(self, rows: Sequence[Sequence[str]], width: float, *, header=True) -> Any:
        from reportlab.pdfbase.pdfmetrics import stringWidth
        from reportlab.platypus import Table, TableStyle

        columns = max(len(row) for row in rows)
        # A table of many columns gets a smaller font and less padding, to
        # fit a portrait page.
        small = columns >= 9
        size, padding, suffix = (6.5, 3, "-small") if small else (7.5, 4, "")
        # Each column's width on one line, and its longest word: a cell wraps
        # between words, never inside one.
        natural, minimum = [0.0] * columns, [0.0] * columns
        for number, row in enumerate(rows):
            font = "Sans-Bold" if header and number == 0 else "Sans"
            for index, content in enumerate(row):
                text = _plain(content)
                room = 2 * padding + 2
                natural[index] = max(
                    natural[index], stringWidth(text, font, size) + room
                )
                # A value and its unit stay on one line, as cell() sets them.
                value = header and number > 0 and index > 0 and _NUMERIC.match(text)
                words = [text] if value else text.split()
                longest = max((stringWidth(w, font, size) for w in words), default=0)
                minimum[index] = max(minimum[index], longest + room)
        widths = _column_widths(natural, minimum, width)

        def cell(text: str, index: int, row_index: int) -> Any:
            if header and row_index == 0:
                return self.paragraph(text, f"header-cell{suffix}")
            numeric = header and index > 0 and _NUMERIC.match(_plain(text))
            if numeric:
                # Unbreakable spaces: the value and its unit, on one line.
                return self.paragraph(
                    text.replace(" ", "\u00a0"), f"cell-right{suffix}"
                )
            return self.paragraph(text, f"cell{suffix}")

        data = [
            [cell(text, index, number) for index, text in enumerate(row)]
            for number, row in enumerate(rows)
        ]
        table = Table(
            data, colWidths=widths, repeatRows=1 if header else 0, hAlign="LEFT"
        )
        commands = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, self.colors.HexColor(GRID)),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ("LEFTPADDING", (0, 0), (-1, -1), padding),
            ("RIGHTPADDING", (0, 0), (-1, -1), padding),
        ]
        if header:
            commands.append(
                ("BACKGROUND", (0, 0), (-1, 0), self.colors.HexColor(HEADER_FILL))
            )
        table.setStyle(TableStyle(commands))
        return table

    def image(self, name: str, width: float, height: float) -> Any:
        from reportlab.lib.utils import ImageReader
        from reportlab.platypus import Image

        png = self.charts[name]["png"]
        pixels_wide, pixels_high = ImageReader(str(png)).getSize()
        # Within the frame, which pads the page's text area by 6 points on
        # each side.
        width, height = width - 12, height - 12
        scale = min(width / pixels_wide, height / pixels_high)
        return Image(str(png), width=pixels_wide * scale, height=pixels_high * scale)

    def blocks(self, output: str, width: float) -> list[Any]:
        """The flowables of a benchmark's Markdown: its headings, tables and
        paragraphs."""
        from reportlab.platypus import KeepTogether

        flowables: list[Any] = []
        table: list[list[str]] = []
        text: list[str] = []
        heading = None

        def flush() -> None:
            nonlocal heading
            if text:
                flowables.append(self.paragraph(" ".join(text), "small"))
                text.clear()
            if table:
                rows = [
                    row for row in table if not all(re.fullmatch(r"-+", c) for c in row)
                ]
                parts = [heading] if heading is not None else []
                flowables.append(KeepTogether([*parts, self.table(rows, width)]))
                heading = None
                table.clear()

        for line in output.splitlines():
            if line.startswith("|"):
                if text:
                    flush()
                table.append(
                    [cell.strip() for cell in line.strip().strip("|").split("|")]
                )
                continue
            flush()
            if line.startswith("#"):
                if heading is not None:
                    flowables.append(heading)
                heading = self.paragraph(line.lstrip("#").strip(), "h3")
            elif line.strip():
                text.append(line.strip())
        flush()
        if heading is not None:
            flowables.append(heading)
        return flowables

    def build(self, path: Path) -> None:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.platypus import (
            CondPageBreak,
            PageBreak,
            SimpleDocTemplate,
            Spacer,
        )

        run, git = self.run, self.run.get("git") or {}
        doc = SimpleDocTemplate(
            str(path),
            pagesize=A4,
            leftMargin=14 * mm,
            rightMargin=14 * mm,
            topMargin=12 * mm,
            bottomMargin=14 * mm,
            title="Benchmark report: Blitnoï vs Streamlit",
            author="Blitnoï benchmarks",
            subject=f"Run of {_date(run['started'])}",
            creator="bench/report.py",
            invariant=1,
        )
        width, height = doc.width, doc.height
        limits = run.get("disturbed_past", {"mean_cores": 1.0, "peak_cores": 4.0})
        commit = f"commit {git['short']}" if git else "no commit"
        if git.get("changes"):
            commit += " with uncommitted changes"
        footer = f"Blitnoï vs Streamlit, run of {_date(run['started'])}, {commit}"

        def decorate(canvas: Any, document: Any) -> None:
            canvas.saveState()
            canvas.setFont("Sans", 7)
            canvas.setFillColor(self.colors.HexColor(MUTED))
            left = doc.leftMargin  # pylint: disable=no-member
            canvas.drawString(left, 8 * mm, footer)
            canvas.drawRightString(left + width, 8 * mm, f"page {document.page}")
            canvas.restoreState()

        story: list[Any] = [
            self.paragraph("Benchmark report: Blitnoï vs Streamlit", "title"),
            self.paragraph(
                f"Run of {_date(run['started'])}"
                + (f", commit `{git['short']}` on `{git['branch']}`" if git else ""),
                "subtitle",
            ),
            Spacer(1, 8),
        ]
        story += [
            self.paragraph(f"**Warning:** {note}", "warning") for note in warnings(run)
        ]
        story += [
            self.paragraph("Conditions", "h1"),
            self.table(conditions_rows(run), width, header=False),
        ]
        if settings := settings_rows(run):
            story += [
                CondPageBreak(40 * mm),
                self.paragraph("Server settings", "h1"),
                self.paragraph(settings_note(run), "small"),
                Spacer(1, 4),
                self.table(settings, width, header=False),
            ]
        story += [
            CondPageBreak(60 * mm),
            self.paragraph("Benchmarks", "h1"),
            self.paragraph(
                "Other processes: the CPU that processes other than the "
                "benchmark's used while it ran, in cores (1.00 is one core busy "
                "all along), read every 2 s. A benchmark is disturbed past "
                f"{_cores_count(limits['mean_cores'])} on average or "
                f"{limits['peak_cores']:g} at peak.",
                "small",
            ),
            Spacer(1, 4),
            self.table(steps_rows(run), width),
        ]
        if "overview" in self.charts:
            story += [PageBreak(), self.image("overview", width, height - 4 * mm)]
        for title, names, steps in _kinds(run):
            story.append(PageBreak())
            first = next((n for n in names if n in self.charts), None)
            if first is None or self.charts[first]["title"] != title:
                story.append(self.paragraph(title, "h1"))
            for name in names:
                if name in self.charts:
                    # A chart goes whole on the page, or on the next one.
                    image = self.image(name, width, height - 10 * mm)
                    story += [CondPageBreak(image.drawHeight + 8), image, Spacer(1, 6)]
            for step in steps:
                story += [
                    # A heading and its first table stay together.
                    CondPageBreak(35 * mm),
                    self.paragraph(f"`{step['command']}`", "h2"),
                    self.paragraph(
                        f"{step['seconds']:,.0f} s; other processes: "
                        f"{_cores(step['others'])}"
                        + (
                            "; **disturbed**" if step["others"].get("disturbed") else ""
                        ),
                        "small",
                    ),
                    *self.blocks(step["output"], width),
                ]
        doc.build(story, onFirstPage=decorate, onLaterPages=decorate)


def build(directory: Path) -> None:
    """Writes the charts and reports of the run in `directory`."""
    run = read_record(directory / "run.json")
    results = load_results(directory / "data")
    charts = make_charts(results, directory / "charts")
    write_markdown(run, charts, directory / "report.md")
    _Pdf(run, charts).build(directory / "report.pdf")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, help="the run's directory")
    args = parser.parse_args()
    build(args.run)
    print(f"Charts and reports written in {args.run}")


if __name__ == "__main__":
    main()
