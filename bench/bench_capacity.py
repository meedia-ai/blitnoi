# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Capacity on real apps: how many users a server holds before they wait.

On each app of bench/corpus.toml, each server, alone, takes a crowd that
grows by levels: 1 user, 2, 3, 4, 6, 9, and so on, half as many again each
time. A user is the simulated user of bench_apps.py: it opens the app,
then again and again waits (--think, about 2 s, as a person reading the
page) and changes a widget the page shows or goes to another page. User
number n makes the same choices on every server.

At each level the new users arrive a few per second (--arrival-rate), the
benchmark waits until all have their page, then counts for --hold seconds:
the interactions that ended, how long each took, and the server's CPU time.
An interaction still under way at the end, and already longer than the
limit, counts with the time it has taken so far.

A server keeps up at a level when no user failed, every user has its page,
and the median interaction took at most --limit (1 s) more than at the
quietest level before it. The crowd stops at the first level where the
server does not. The users a server serves is where the median crosses
that limit, between the last level it kept up at and the first it did not.
The limit is on what load adds, not on the time itself: an app that takes
2 s for one user is not saturated by one user.

Next to the users served comes what one core predicts: the time between
two interactions of a user, over the CPU time of an interaction. A Python
server runs its scripts one at a time, under the interpreter's lock: it
serves about what one core allows, however many it has, and the share of
a core it used at its last level says so. Where the two differ widely,
something other than CPU limits the server, or the measure is wrong.

The client is one process; its own CPU is read at each level, and a level
where it passes 70 % of a core is flagged: the client then limits the
measure, not the server.

    python bench/bench_capacity.py --apps gdp-dashboard-template
    python bench/bench_capacity.py --server-cpus 16,17 --cpu-mhz 2000 --runs 3
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import math
import os
import random
import sys
import time
from collections import Counter

import bench_apps
import common
import httpx
import psutil
import shaping
import websockets

# Each level has this many times the users of the one before.
GROWTH = 1.5
# The client's share of a core past which it may limit the measure.
CLIENT_BOUND = 0.7
# What a user's page or interaction fails with when a server gives up.
FAILURES = (
    OSError,
    TimeoutError,
    RuntimeError,
    websockets.WebSocketException,
    httpx.HTTPError,
)


def levels(maximum: int, growth: float = GROWTH) -> list[int]:
    """The sizes of the crowd, up to `maximum`."""
    sizes, users = [], 1
    while users < maximum:
        sizes.append(users)
        users = max(users + 1, round(users * growth))
    return [*sizes, maximum]


def kept_up(level: dict, base: float, limit: float) -> bool:
    """Whether the server kept up at `level`: nobody failed, everybody had
    a page, and the median interaction took at most `limit` more than
    `base`, the median of the quietest level."""
    return (
        not level["failures"]
        and not level["opening"]
        and level["interactions"] > 0
        and level["median"] <= base + limit
    )


def served(done: list[dict], limit: float) -> dict:
    """The users a server serves, from the levels of one climb: where the
    median crosses the limit, between the last level it kept up at and the
    first it did not; the last level when it kept up to the end."""
    base, last = math.inf, None
    for level in done:
        if level["interactions"]:
            base = min(base, level["median"])
        if kept_up(level, base, limit):
            last = level
            continue
        users = float(last["users"]) if last else 0.0
        crossed = (
            last
            and not level["failures"]
            and not level["opening"]
            and level["interactions"]
        )
        if crossed:
            share = (base + limit - last["median"]) / (level["median"] - last["median"])
            users += (level["users"] - last["users"]) * share
        return {"users": math.floor(users), "saturated": True, "last": last}
    return {"users": last["users"] if last else 0, "saturated": False, "last": last}


def predicted(level: dict | None, think: float) -> float | None:
    """The users one core allows: what a user leaves between two of its
    interactions, over the CPU time of one."""
    if not level or not level.get("cpu_seconds_per_interaction"):
        return None
    return (think + level["median"]) / level["cpu_seconds_per_interaction"]


class Crowd:
    """Users of one server, who each stay and keep using the app."""

    def __init__(self, server: common.Server, args: argparse.Namespace) -> None:
        self.server = server
        self.args = args
        self.tasks: list[asyncio.Task] = []
        # When each interaction ended, and how long it took.
        self.events: list[tuple[float, float]] = []
        self.failures: list[float] = []
        self.errors: Counter[str] = Counter()
        self.opening = 0
        # Set while no user is waiting for its first page.
        self.all_open = asyncio.Event()
        # When the interaction each user is waiting for started.
        self.started: dict[int, float] = {}

    async def user(self, index: int) -> None:
        waits = random.Random(self.args.seed * 100_003 + index)
        visitor = None
        self.opening += 1
        self.all_open.clear()
        try:
            try:
                visitor = await bench_apps.Visitor.open(
                    self.server, self.args.seed + index, self.args.timeout
                )
            finally:
                self.opening -= 1
                if not self.opening:
                    self.all_open.set()
            while True:
                await asyncio.sleep(self.args.think * waits.uniform(0.5, 1.5))
                self.started[index] = time.perf_counter()
                await visitor.step()
                now = time.perf_counter()
                self.events.append((now, now - self.started.pop(index)))
        except FAILURES as error:
            # A user whose page or interaction failed leaves.
            self.started.pop(index, None)
            self.failures.append(time.perf_counter())
            self.errors[type(error).__name__] += 1
        finally:
            if visitor is not None:
                with contextlib.suppress(*FAILURES):
                    await asyncio.wait_for(visitor.close(), 5)

    async def grow(self, users: int) -> None:
        """Lets users arrive up to `users`, and waits for their pages."""
        while len(self.tasks) < users:
            self.tasks.append(asyncio.create_task(self.user(len(self.tasks))))
            await asyncio.sleep(1 / self.args.arrival_rate)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.all_open.wait(), self.args.settle)

    async def hold(self, users: int) -> dict:
        """Counts what the crowd does for --hold seconds."""
        monitor = common.monitor_of(self.server)
        client = psutil.Process()

        def spent() -> tuple[float, float]:
            mine = client.cpu_times()
            return monitor.cpu_seconds(), mine.user + mine.system

        start, (cpu, mine) = time.perf_counter(), spent()
        await asyncio.sleep(self.args.hold)
        end, (cpu_after, mine_after) = time.perf_counter(), spent()
        took = [seconds for when, seconds in self.events if start <= when < end]
        late = [
            end - began
            for began in self.started.values()
            if end - began > self.args.limit
        ]
        return level_of(
            users,
            took,
            late,
            failures=sum(when >= start for when in self.failures),
            errors=dict(self.errors),
            opening=self.opening,
            seconds=end - start,
            cpu_seconds=cpu_after - cpu,
            client_cpu_seconds=mine_after - mine,
        )

    async def leave(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


def level_of(
    users: int,
    took: list[float],
    late: list[float],
    *,
    failures: int,
    errors: dict[str, int] | None = None,
    opening: int,
    seconds: float,
    cpu_seconds: float,
    client_cpu_seconds: float,
) -> dict:
    """What one level measured: `took`, the interactions that ended, and
    `late`, those still under way past the limit, with the time so far."""
    summary = common.summarize(took + late)
    return {
        "users": users,
        "interactions": len(took),
        "late": len(late),
        "median": summary.get("median", 0.0),
        "p95": summary.get("p95", 0.0),
        "failures": failures,
        "errors": errors or {},
        "opening": opening,
        "interactions_per_second": len(took) / seconds,
        "cpu_seconds_per_interaction": cpu_seconds / len(took) if took else None,
        "server_cpu": cpu_seconds / seconds,
        "client_cpu": client_cpu_seconds / seconds,
    }


async def climb(server: common.Server, args: argparse.Namespace) -> list[dict]:
    """One crowd on one server, level after level until it does not keep
    up."""
    crowd, done, base = Crowd(server, args), [], math.inf
    try:
        for users in levels(args.users):
            await crowd.grow(users)
            level = await crowd.hold(users)
            done.append(level)
            if level["interactions"]:
                base = min(base, level["median"])
            if not kept_up(level, base, args.limit):
                break
    finally:
        await crowd.leave()
    return done


def _why(level: dict) -> str:
    """Why a server did not keep up at `level`, in a few words."""
    if level["failures"]:
        errors = ", ".join(sorted(level.get("errors", {})))
        return f"{level['failures']} users failed" + (f": {errors}" if errors else "")
    if level["opening"]:
        return f"{level['opening']} users without a page"
    return f"median {common.ms(level['median'])}"


def measure(app: bench_apps.App, frameworks: list[common.Framework], args) -> dict:
    runs: dict[str, list[list[dict]]] = {f.name: [] for f in frameworks}
    # How long each climb took, for sizing a run.
    minutes: dict[str, list[float]] = {f.name: [] for f in frameworks}
    for run in range(args.runs):
        for framework in common.alternate(frameworks, run):
            if args.budget.spent(f"{app.name}, run {run + 1}, {framework.name}"):
                continue
            start = time.monotonic()
            with common.run_server(
                framework, app.script, cwd=app.script.parent
            ) as server:
                done = asyncio.run(climb(server, args))
            minutes[framework.name].append(round((time.monotonic() - start) / 60, 2))
            runs[framework.name].append(done)
            result = served(done, args.limit)
            print(
                f"{app.name}, run {run + 1}, {framework.name}: "
                f"{'' if result['saturated'] else 'at least '}"
                f"{result['users']} users"
                + (f" ({_why(done[-1])} at {done[-1]['users']})" if done else ""),
                file=sys.stderr,
                flush=True,
            )
    return {
        "source": app.source,
        "runs": runs,
        "minutes": minutes,
        **summarize(runs, args),
    }


def summarize(runs: dict[str, list[list[dict]]], args) -> dict:
    """Per framework: the users served over the runs, and the last level
    the server kept up at in the run that gave the median; then every
    other framework against Streamlit, run by run."""
    frameworks, users_by_run = {}, {}
    for name, climbs in runs.items():
        results = [served(done, args.limit) for done in climbs]
        users_by_run[name] = [result["users"] for result in results]
        ordered = sorted(results, key=lambda result: result["users"])
        middle = ordered[len(ordered) // 2] if ordered else None
        last = middle["last"] if middle else None
        alone = [done[0]["median"] for done in climbs if done]
        frameworks[name] = {
            "users": common.summarize(users_by_run[name]),
            # A server that climbed no crowd, its time being up, is not.
            "saturated": bool(results)
            and all(result["saturated"] for result in results),
            "alone_seconds": common.summarize(alone).get("median"),
            "last": last,
            "predicted_users": predicted(last, args.think),
            "client_cpu": max(
                (level["client_cpu"] for done in climbs for level in done),
                default=0.0,
            ),
        }
    comparisons = {}
    reference = users_by_run.get("streamlit")
    for name, mine in users_by_run.items():
        if name == "streamlit" or not reference or len(mine) != len(reference):
            continue
        ratios = [
            ours / theirs
            for ours, theirs in zip(mine, reference, strict=True)
            if theirs
        ]
        # A ratio is a figure when both saturated, a floor when only
        # Streamlit did, and nothing when Streamlit did not.
        if ratios and frameworks["streamlit"]["saturated"]:
            comparisons[f"{name} vs streamlit"] = {
                **common.summarize(ratios),
                "at_least": not frameworks[name]["saturated"],
            }
    return {"frameworks": frameworks, "comparisons": comparisons}


def _users(of: dict) -> str:
    users = of["users"]
    if not users.get("n"):
        return "–"
    text = f"{'' if of['saturated'] else '≥ '}{users['median']:,.0f}"
    if users["n"] > 1:
        text += f" ({users['min']:,.0f} to {users['max']:,.0f})"
    return text


def _client(share: float) -> str:
    return f"{share:.0%}" + (" ⚠" if share > CLIENT_BOUND else "")


def print_tables(results: dict[str, dict], names: list[str], args) -> None:
    for app, result in results.items():
        rows = []
        for name in names:
            of = result["frameworks"][name]
            last = of["last"] or {}
            cpu = last.get("cpu_seconds_per_interaction")
            rows.append(
                [
                    name,
                    _users(of),
                    f"{of['predicted_users']:,.0f}" if of["predicted_users"] else "–",
                    f"{last['interactions_per_second']:,.1f}" if last else "–",
                    f"{last['server_cpu']:.0%}" if last else "–",
                    common.ms(of["alone_seconds"]) if of["alone_seconds"] else "–",
                    common.ms(last["median"]) if last else "–",
                    common.ms(last["p95"]) if last else "–",
                    f"{cpu * 1000:,.1f} ms" if cpu else "–",
                    _client(of["client_cpu"]),
                ]
            )
        common.print_table(
            f"`{app}`: users served before the median interaction takes "
            f"{args.limit:g} s more than at rest",
            [
                "Framework",
                "Users served",
                "Users one core predicts",
                "Interactions/s there",
                "Server CPU there, of a core",
                "Median, one user",
                "Median there",
                "p95 there",
                "Server CPU per interaction",
                "Client CPU, most",
            ],
            rows,
        )
    others = [name for name in names if name != "streamlit"]
    if "streamlit" in names and others:
        rows = []
        for app, result in results.items():
            row = [f"`{app}`"]
            for name in others:
                ratio = result["comparisons"].get(f"{name} vs streamlit")
                if not ratio:
                    row.append("–")
                    continue
                cell = f"{'≥ ' if ratio['at_least'] else ''}×{ratio['median']:.1f}"
                if ratio["n"] > 1:
                    cell += f" ({ratio['min']:.1f} to {ratio['max']:.1f})"
                row.append(cell)
            rows.append(row)
        common.print_table(
            "Users served, against Streamlit: the median of the runs, and "
            "the least and the most",
            ["App", *others],
            rows,
        )
    print(
        f"\n{args.runs} runs per app and server. Users wait about "
        f"{args.think:g} s between two interactions, arrive {args.arrival_rate:g} "
        f"a second, and each level counts for {args.hold:g} s. There: the last "
        "level the server kept up at, in the run that gave the median. A ≥: the "
        "server kept up to the last level asked for (--users). A ⚠: the client "
        f"took more than {CLIENT_BOUND:.0%} of a core, and may limit the measure."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apps", nargs="+", help="apps of bench/corpus.toml; all")
    parser.add_argument("--runs", type=int, default=3, help="climbs per server")
    parser.add_argument("--users", type=int, default=400, help="users at the most")
    parser.add_argument(
        "--think", type=float, default=2.0, help="seconds a user waits, about"
    )
    parser.add_argument(
        "--hold", type=float, default=20.0, help="seconds each level counts for"
    )
    parser.add_argument(
        "--limit",
        type=float,
        default=1.0,
        help="seconds the median interaction may take more than at rest",
    )
    parser.add_argument(
        "--arrival-rate", type=float, default=5.0, help="users arriving per second"
    )
    parser.add_argument(
        "--settle",
        type=float,
        default=30.0,
        help="seconds a level waits for its new users to have their page",
    )
    parser.add_argument("--seed", type=int, default=2026, help="of the first user")
    parser.add_argument("--timeout", type=float, default=60, help="seconds per step")
    parser.add_argument(
        "--server-cpus",
        help="cores the servers run on, as 16,17; the clients get the others",
    )
    parser.add_argument(
        "--cpu-mhz", type=int, help="frequency those cores are fixed at, e.g. 2000"
    )
    parser.add_argument(
        "--no-control",
        action="store_true",
        help="leave out streamlit-nodelay, Streamlit with TCP_NODELAY on",
    )
    parser.add_argument(
        "--only",
        choices=[f.name for f in (*common.FRAMEWORKS, *common.VARIANTS)],
        help="run a single framework, e.g. while working on it",
    )
    common.add_budget_argument(parser)
    args = parser.parse_args()
    args.budget = common.Budget(args.budget)
    if args.cpu_mhz and not args.server_cpus:
        parser.error("--cpu-mhz needs --server-cpus")
    if common.remote():
        parser.error(f"{common.REMOTE_VARIABLE} is set: this benchmark runs locally")
    common.require_release_build()
    common.raise_open_file_limit()
    apps = bench_apps.corpus(args.apps)
    args.control = not args.no_control
    frameworks = common.frameworks_of(args)

    if args.server_cpus:
        os.environ[common.SERVER_CPUS_VARIABLE] = args.server_cpus
    cpus = common.server_cpus()
    shaping.keep_clients_off(cpus)
    results = {}
    try:
        if args.cpu_mhz:
            shaping.fix_cpus(cpus, args.cpu_mhz)
        for app in apps:
            if args.budget.spent(app.name):
                continue
            results[app.name] = measure(app, frameworks, args)
    finally:
        if args.cpu_mhz:
            shaping.undo()

    if results:
        print_tables(results, [f.name for f in frameworks], args)
    record = {
        "apps": results,
        "runs": args.runs,
        "users": args.users,
        "think_seconds": args.think,
        "hold_seconds": args.hold,
        "limit_seconds": args.limit,
        "arrival_rate": args.arrival_rate,
        "seed": args.seed,
        "server_cpus": sorted(cpus) if cpus else None,
        "cpu_mhz": args.cpu_mhz,
        "minutes": round(args.budget.elapsed() / 60, 2),
        "budget_minutes": args.budget.minutes,
        "skipped": args.budget.skipped,
    }
    print(f"\nResults saved to {common.save('capacity', record)}")


if __name__ == "__main__":
    main()
