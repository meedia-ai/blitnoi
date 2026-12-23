# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Three figures that sum up a campaign: speed, capacity and reliability of
each Blitnoï against Streamlit.

- Speed: the geometric mean, over every time a user waits that every
  system measured under the same conditions, of Streamlit's time over
  Blitnoï's (Fleming and Wallace, 1986), with a 95 % bootstrap interval.
  A measure that a system failed (a blank page, an error) is left out,
  which favours that system.
- Capacity: the users that each served on the same deployment during a
  ramp-up, before its p95 passed 1 s (bench/bench_ramp.py).
- Reliability: the scenarios of the deployment that each passed without an
  error, a failed open or a page left blank.

Writes them as Markdown, for bench/campaign.py to include:

    python bench/campaign_score.py bench/reports/<campaign>/score.md \\
        --remote bench/reports/<run> \\
        --network bench/reports/<run>/data/network-<stamp>.json[:app,...]

`:app,...` leaves out those apps of a network run, measured again in
another.
"""

from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path
from typing import Any

REFERENCE = "streamlit"
# Blitnoï, and in campaigns from when it also served Streamlit's protocol,
# which "blitnoi" then names, Blitnoï with its session protocol.
OURS = ("blitnoi", "blitnoi-session")
LABELS = {"blitnoi": "Blitnoï", "blitnoi-session": "Blitnoï, session protocol"}
FAMILIES = {
    "network interactions": "Interactions, simulated network and small server",
    "network display": "Page display, empty cache, simulated network and small server",
    "cloud display": "Page display, both cache states, Scalingo",
    "cloud load": "Interactions at 1, 10 and 50 users, Scalingo",
}
RESAMPLES = 10_000

# One measure: its family, and the seconds of each system, None if it failed.
Measure = tuple[str, dict[str, float | None]]


def _median(summary: Any) -> float | None:
    """A summary's median, or the value itself, or None if it failed."""
    value = summary.get("median") if isinstance(summary, dict) else summary
    return None if value is None else float(value)


def frameworks_of(data: Path) -> tuple[str, ...]:
    """The systems a campaign measured: Streamlit, then those of OURS its
    ramp-up served."""
    (path,) = data.glob("ramp-*.json")
    runs = json.loads(path.read_text(encoding="utf-8"))["frameworks"]
    return (REFERENCE, *(n for n in OURS if n in runs))


def network_measures(
    path: Path, skip: set[str], frameworks: tuple[str, ...]
) -> list[Measure]:
    """bench/bench_network.py: interactions and empty-cache display, by
    app and network."""
    record = json.loads(path.read_text(encoding="utf-8"))
    measures: list[Measure] = []
    for app, entries in record["apps"].items():
        if app in skip:
            continue
        for entry in entries:
            runs = entry["frameworks"]
            if not all(name in runs for name in frameworks):
                continue
            for family, key in (
                ("network interactions", "interaction_seconds"),
                ("network display", "cold_displayed_seconds"),
            ):
                measures.append(
                    (family, {n: _median(runs[n][key]) for n in frameworks})
                )
    return measures


def _failed_level(level: dict[str, Any]) -> bool:
    return bool(level["errors"]) or level["sessions"] < level["users"]


def remote_measures(data: Path, frameworks: tuple[str, ...]) -> list[Measure]:
    """bench/bench_page_load.py and bench/bench_load.py on a deployment."""
    measures: list[Measure] = []
    for path in sorted(data.glob("page-load-*.json")):
        summaries = json.loads(path.read_text(encoding="utf-8"))["summaries"]
        measures.extend(
            (
                "cloud display",
                {n: _median(summaries[cache][n]["app_displayed"]) for n in frameworks},
            )
            for cache in ("cold", "warm")
        )
    for path in sorted(data.glob("load-*.json")):
        levels = json.loads(path.read_text(encoding="utf-8"))["levels"]
        measures.extend(
            (
                "cloud load",
                {
                    n: None
                    if _failed_level(levels[n][index])
                    else _median(levels[n][index]["rerun_seconds"])
                    for n in frameworks
                },
            )
            for index in range(len(levels["streamlit"]))
        )
    return measures


def _geometric_mean(values: list[float]) -> float:
    return math.exp(sum(math.log(value) for value in values) / len(values))


def speedup(measures: list[Measure], name: str) -> dict[str, Any]:
    """Streamlit's time over `name`'s, as a geometric mean with its 95 %
    percentile bootstrap interval, and how many measures `name` won."""
    ratios = [
        theirs / ours
        for _, seconds in measures
        if (theirs := seconds["streamlit"]) and (ours := seconds[name])
    ]
    rng = random.Random(1)  # The same interval at every build.
    means = sorted(
        _geometric_mean(rng.choices(ratios, k=len(ratios))) for _ in range(RESAMPLES)
    )
    return {
        "mean": _geometric_mean(ratios),
        "low": means[int(RESAMPLES * 0.025)],
        "high": means[int(RESAMPLES * 0.975) - 1],
        "n": len(ratios),
        "wins": sum(ratio > 1 for ratio in ratios),
    }


def capacity(data: Path, frameworks: tuple[str, ...]) -> dict[str, int]:
    """The users each served during the ramp-up, before saturating."""
    (path,) = data.glob("ramp-*.json")
    runs = json.loads(path.read_text(encoding="utf-8"))["frameworks"]
    return {n: runs[n]["summary"]["users_served"] for n in frameworks}


def reliability(data: Path, frameworks: tuple[str, ...]) -> tuple[int, dict[str, int]]:
    """How many scenarios of the deployment there were, and how many each
    system passed without a failure: page loads by app and cache state,
    load levels by app, and the ramp-up."""
    passed = dict.fromkeys(frameworks, 0)
    total = 0
    for path in sorted(data.glob("page-load-*.json")):
        summaries = json.loads(path.read_text(encoding="utf-8"))["summaries"]
        for cache in ("cold", "warm"):
            total += 1
            for n in frameworks:
                passed[n] += not summaries[cache][n].get("not_displayed")
    for path in sorted(data.glob("load-*.json")):
        levels = json.loads(path.read_text(encoding="utf-8"))["levels"]
        for index in range(len(levels["streamlit"])):
            total += 1
            for n in frameworks:
                passed[n] += not _failed_level(levels[n][index])
    for path in sorted(data.glob("ramp-*.json")):
        runs = json.loads(path.read_text(encoding="utf-8"))["frameworks"]
        total += 1
        for n in frameworks:
            passed[n] += not runs[n]["summary"]["failures"]
    return total, passed


def _times(value: float) -> str:
    return f"×{value:.1f}"


def markdown(measures: list[Measure], data: Path, frameworks: tuple[str, ...]) -> str:
    ours = frameworks[1:]
    speeds = {n: speedup(measures, n) for n in ours}
    users = capacity(data, frameworks)
    total, passed = reliability(data, frameworks)
    wins = f"Blitnoï was faster in {speeds['blitnoi']['wins']} of them" + (
        f", and in {speeds['blitnoi-session']['wins']} with the session protocol"
        if "blitnoi-session" in speeds
        else ""
    )
    lines = [
        "| | " + " | ".join(LABELS[n] for n in ours) + " |",
        "|----------------------------------------"
        + "|------------------------" * len(ours)
        + "|",
        "| **Speed**: how many times faster than Streamlit, "
        f"over {speeds['blitnoi']['n']} measures | "
        + " | ".join(f"**{_times(speeds[n]['mean'])}**" for n in ours)
        + " |",
        "| **Capacity**: how many times more users served than Streamlit, "
        "same container | "
        + " | ".join(
            f"**{_times(users[n] / users['streamlit'])}** "
            f"({users[n]} against {users['streamlit']})"
            for n in ours
        )
        + " |",
        f"| **Reliability**: deployment scenarios without an error, of {total} | "
        + " | ".join(
            f"**{passed[n]}** (Streamlit: {passed['streamlit']})" for n in ours
        )
        + " |",
        "",
        (
            "- **Speed**: the geometric mean, over every time a user waits "
            "that every system measured under the same conditions "
            "(interactions and page displays, simulated networks, small "
            "server, Scalingo), of Streamlit's time over Blitnoï's; 95 % "
            "bootstrap interval "
            + " and ".join(
                f"{speeds[n]['low']:.1f} to {speeds[n]['high']:.1f}" for n in ours
            )
            + f". {wins}. A measure that Streamlit failed is left out, which "
            "favours it."
        ),
        (
            "- **Capacity**: the users each system served on a 1 GB Scalingo "
            "container while 10 users arrived per second, before its p95 "
            "passed 1 s (part 2, *Ramp-up*); one run."
        ),
        (
            "- **Reliability**: page loads of each app with an empty and a "
            "warm cache, each load level of each app, and the ramp-up, on "
            "Scalingo; a scenario fails on any error, failed open or page "
            "left blank. Most of Streamlit's failures are first visits that "
            "Scalingo's router cut short, which Blitnoï recovers from by "
            "reloading the page (part 2, *Why Streamlit's first visits "
            "stayed blank*)."
        ),
        "",
        "Speed by family of measures, each a geometric mean:",
        "",
        "| Measures | Count | " + " | ".join(LABELS[n] for n in ours) + " |",
        "|----------------------------------------|------"
        + "|----------" * len(ours)
        + "|",
    ]
    for family, label in FAMILIES.items():
        of_family = [m for m in measures if m[0] == family]
        cells = [speedup(of_family, n) for n in ours]
        lines.append(
            f"| {label} | {cells[0]['n']} | "
            + " | ".join(_times(c["mean"]) for c in cells)
            + " |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", type=Path, help="the Markdown to write")
    parser.add_argument(
        "--remote", type=Path, required=True, help="the run on a deployment"
    )
    parser.add_argument(
        "--network",
        action="append",
        default=[],
        help="a result of bench/bench_network.py, and the apps to leave out",
    )
    args = parser.parse_args()
    data = args.remote / "data"
    frameworks = frameworks_of(data)
    measures: list[Measure] = []
    for spec in args.network:
        path, _, skip = spec.partition(":")
        skipped = {name for name in skip.split(",") if name}
        measures += network_measures(Path(path), skipped, frameworks)
    measures += remote_measures(data, frameworks)
    args.output.write_text(markdown(measures, data, frameworks), encoding="utf-8")
    print(f"Written in {args.output}")


if __name__ == "__main__":
    main()
