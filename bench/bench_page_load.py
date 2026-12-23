# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Time to display an app in a browser: headless Chrome, cold and warm cache.

Both servers run at once and the frameworks alternate from one page load to
the next. A cold load clears the browser cache first, like a first visit; a
warm load reuses it, like a return visit.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import tempfile
from pathlib import Path

import common
from chrome import Chrome

MODES = ("cold", "warm")
METRICS = {
    "first_contentful_paint": "First contentful paint",
    "dom_content_loaded": "DOMContentLoaded",
    "app_displayed": "App displayed (last element)",
}


async def measure(
    servers: dict[str, common.Server], args: argparse.Namespace
) -> dict[str, dict[str, list[dict]]]:
    samples: dict[str, dict[str, list[dict]]] = {}
    async with Chrome(args.chrome) as chrome:
        for mode in args.modes:
            cold = mode == "cold"
            samples[mode] = {name: [] for name in servers}
            if not cold:
                for server in servers.values():
                    await load(chrome, server, cold=False)
            for run in range(args.runs):
                for name in common.alternate(list(servers), run):
                    samples[mode][name].append(
                        await load(chrome, servers[name], cold=cold)
                    )
    return samples


async def load(chrome: Chrome, server: common.Server, *, cold: bool) -> dict:
    """The timings of a page load; none, and `not_displayed`, for a page
    that never showed the app, as when a proxy in front of a deployed
    server failed some of its scripts. A user would reload it."""
    try:
        # Its page, at the path a deployment serves it under: Streamlit's
        # needs the final slash there.
        return await chrome.load(f"{server.url}/", clear_cache=cold)
    except TimeoutError:
        return dict.fromkeys(METRICS) | {"not_displayed": True}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app", default="hello", choices=common.app_names())
    parser.add_argument("--runs", type=int, default=10, help="page loads per mode")
    parser.add_argument(
        "--modes", type=lambda s: s.split(","), default=list(MODES), help="cold,warm"
    )
    parser.add_argument("--chrome", help="path to Chrome or Chromium")
    common.add_variant_arguments(parser)
    args = parser.parse_args()
    common.require_release_build()

    with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
        servers = {
            f.name: stack.enter_context(
                common.run_server(f, common.write_app(args.app, f, Path(directory)))
            )
            for f in common.frameworks_of(args)
        }
        samples = asyncio.run(measure(servers, args))

    summaries = {
        mode: {
            name: {
                metric: common.summarize(
                    [s[metric] / 1000 for s in runs if s[metric] is not None]
                )
                for metric in METRICS
            }
            | {"not_displayed": sum(bool(s.get("not_displayed")) for s in runs)}
            for name, runs in by_framework.items()
        }
        for mode, by_framework in samples.items()
    }
    names = list(summaries[next(iter(summaries))]) if summaries else []
    others = [n for n in names if n != "streamlit"]
    for mode, by_framework in summaries.items():
        rows = []
        for metric, label in METRICS.items():
            medians = {n: by_framework[n][metric].get("median") for n in names}
            streamlit = medians.get("streamlit")
            rows.append(
                [
                    label,
                    *(common.ms(m) if m is not None else "–" for m in medians.values()),
                    *(
                        common.times(streamlit, medians[n], "faster")
                        if streamlit is not None and medians[n] is not None
                        else "–"
                        for n in others
                    ),
                ]
            )
        failures = {n: by_framework[n]["not_displayed"] for n in names}
        if any(failures.values()):
            rows.append(
                [
                    "Not displayed within 60 s",
                    *(f"{failures[n]} of {args.runs}" for n in names),
                    *("–" for _ in others),
                ]
            )
        common.print_table(
            f"{args.app} app, {mode} cache (median of the {args.runs} loads)",
            ["", *names, *(f"{n} vs streamlit" for n in others)],
            rows,
        )
    results = {"app": args.app, "runs": args.runs, "summaries": summaries}
    print(
        f"\nResults saved to {common.save('page-load', results | {'samples': samples})}"
    )


if __name__ == "__main__":
    main()
