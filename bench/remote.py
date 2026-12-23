# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Servers deployed elsewhere, which the benchmarks reach over a real network
instead of starting their own.

common.REMOTE_VARIABLE names a JSON file that gives, for each framework, the
URL of its deployment, and for a Scalingo app its name and region, as
bench/scalingo/deploy.py writes it:

    {"frameworks": {"streamlit": {"url": "https://bench-st.osc-fr1.scalingo.io",
                                  "scalingo": "bench-st", "region": "osc-fr1"}}}

A deployment serves one app at a time, under a path of its name: the
`hello` app at https://host/hello. Its BENCH_APP variable says which; to
serve another, the app's variable is changed and its containers restarted,
and the app is ready once its health endpoint answers under the new path.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import common

# How long a deployment may take to serve another app.
SWITCH_TIMEOUT = 600.0
# How long a page or a run may take over the Internet, from a container that
# just started: the first run fills the app's caches.
TIMEOUT = 300.0


def targets() -> dict[str, dict]:
    path = Path(os.environ[common.REMOTE_VARIABLE])
    return json.loads(path.read_text(encoding="utf-8"))["frameworks"]


def client() -> dict | None:
    """The Scalingo app whose one-off containers run the load and ramp-up
    tests near the deployments, if bench/scalingo/deploy.py --client made
    one: {"scalingo": name, "region": ..., "size": ...}."""
    path = Path(os.environ[common.REMOTE_VARIABLE])
    return json.loads(path.read_text(encoding="utf-8")).get("client")


def target(name: str) -> dict:
    found = targets().get(name)
    if found is None:
        raise SystemExit(
            f"{os.environ[common.REMOTE_VARIABLE]} has no deployment of {name}"
        )
    return found


def scalingo(deployment: dict, *args: str) -> str:
    command = ["scalingo", "--app", deployment["scalingo"]]
    if region := deployment.get("region"):
        command += ["--region", region]
    return subprocess.run(
        [*command, *args], capture_output=True, text=True, check=True
    ).stdout


def healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/_stcore/health", timeout=10) as response:
            return response.status == 200
    except OSError:  # an HTTPError too
        return False


def serve(framework: common.Framework, app: str) -> common.Server:
    """The deployment of `framework`, serving `app`: switched to it first
    when it served another."""
    deployment = target(framework.name)
    url = f"{deployment['url'].rstrip('/')}/{app}"
    if "scalingo" in deployment and not healthy(url):
        print(
            f"{framework.name}: switching {deployment['scalingo']} to {app}",
            file=sys.stderr,
            flush=True,
        )
        scalingo(deployment, "env-set", f"BENCH_APP={app}")
        scalingo(deployment, "restart")
        switched = True
    else:
        switched = False
    start = time.monotonic()
    restarted_again = False
    while not healthy(url):
        waited = time.monotonic() - start
        if waited > SWITCH_TIMEOUT:
            raise SystemExit(f"{url} did not answer within {SWITCH_TIMEOUT:.0f} s")
        if switched and not restarted_again and waited > SWITCH_TIMEOUT / 2:
            # Scalingo once started the new container without stopping the
            # old one, which kept serving the previous app: ask again.
            print(f"{framework.name}: restarting again", file=sys.stderr, flush=True)
            scalingo(deployment, "restart")
            restarted_again = True
        time.sleep(2)
    server = common.Server(framework, None, url, None)
    if switched:
        # As a local server is warmed up: the app run once, its caches full.
        import protocol  # noqa: PLC0415

        asyncio.run(protocol.warm_up(server, TIMEOUT))
    return server


def round_trip(url: str, samples: int = 10) -> dict[str, float]:
    """Times of a health request on a connection already open: the network's
    round trip to the deployment, and its proxy's."""
    import http.client  # noqa: PLC0415
    from urllib.parse import urlsplit  # noqa: PLC0415

    parts = urlsplit(url)
    kind = (
        http.client.HTTPSConnection
        if parts.scheme == "https"
        else http.client.HTTPConnection
    )
    connection = kind(parts.netloc, timeout=10)
    times = []
    try:
        for index in range(samples + 1):
            start = time.perf_counter()
            connection.request("GET", f"{parts.path}/_stcore/health")
            connection.getresponse().read()
            if index:  # The first one opens the connection.
                times.append(time.perf_counter() - start)
    finally:
        connection.close()
    return common.summarize(times)


def describe() -> dict:
    """The deployments, for the report: their URLs and Scalingo apps, and
    the round trip to each, measured now."""
    described = {}
    for name, deployment in targets().items():
        entry = dict(deployment)
        try:
            app = (
                deployment.get("scalingo")
                and scalingo(deployment, "env-get", "BENCH_APP").strip()
            )
            if app:
                entry["round_trip_seconds"] = round_trip(
                    f"{deployment['url'].rstrip('/')}/{app}"
                )
        except (OSError, subprocess.CalledProcessError) as error:
            entry["round_trip_error"] = str(error)
        described[name] = entry
    return described
