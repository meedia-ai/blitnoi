# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Deploys the benchmark apps to Scalingo, one Scalingo app per framework,
and writes the file bench/run_all.py --remote reads.

Each deployment holds every app of bench/apps, as the local benchmarks
write them for its framework, the libraries they use at the versions
installed here, and web.sh, which serves the app BENCH_APP under /BENCH_APP
with the options of the local benchmarks (bench/remote.py switches apps).
Blitnoï comes from a wheel of this checkout, built for Linux and the
Python of the deployments:

    env -u CONDA_PREFIX .venv/bin/python scripts/build-wheel.py \\
        --out target/bench-scalingo/wheels
    python bench/scalingo/deploy.py --wheel target/bench-scalingo/wheels/blitnoi-*cp313*.whl

With --client, it also deploys the client app, whose one-off containers run
the load and ramp-up tests near the deployments (bench/scalingo/client.sh),
so that this machine's connection does not limit them:

    python bench/scalingo/deploy.py --client --wheel ...

Then, while the benchmarks do not run, the containers can be stopped, and
started again before the next run; deleting the apps is left to the
Scalingo dashboard or `scalingo apps-destroy`:

    python bench/scalingo/deploy.py --stop
    python bench/scalingo/deploy.py --start
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
from importlib.metadata import version
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import common  # noqa: E402

REPO = HERE.parent.parent
OUTPUT = REPO / "target" / "bench-scalingo"
TARGETS = OUTPUT / "targets.json"
# The Python the deployments run, which the wheel is built for: the minor
# version of this one, as in the local benchmarks.
PYTHON = ".".join(sys.version.split(".")[:2])
# What the apps import, at the versions installed here; and orjson, which
# Blitnoï uses when installed, as it is here (its `fast` extra).
LIBRARIES = ("numpy", "pandas", "pyarrow", "altair", "plotly", "matplotlib", "pydeck")
BLITNOI_EXTRAS = ("orjson",)
# What the simulated users of the client app need, besides both frameworks,
# whose protocol definitions they use.
CLIENT_LIBRARIES = ("websockets", "httpx", "psutil", "locust", "websocket-client")
# The size of the client's one-off containers: room for Locust's processes.
CLIENT_SIZE = "2XL"


def pinned(names) -> list[str]:
    return [f"{name}=={version(name)}" for name in names]


def build(framework: common.Framework, wheel: Path | None, directory: Path) -> None:
    """The files of `framework`'s deployment, in `directory`."""
    apps = directory / "apps"
    apps.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as scratch:
        for app in common.app_names():
            shutil.copy(common.write_app(app, framework, Path(scratch)), apps)
    requirements = pinned(LIBRARIES)
    if framework.package == "streamlit":
        requirements.insert(0, f"streamlit=={version('streamlit')}")
    else:
        (directory / "wheels").mkdir()
        shutil.copy(wheel, directory / "wheels")
        requirements = [f"./wheels/{wheel.name}", *requirements]
        requirements += pinned(BLITNOI_EXTRAS)
    (directory / "requirements.txt").write_text(
        "\n".join(requirements) + "\n", encoding="utf-8"
    )
    (directory / ".python-version").write_text(f"{PYTHON}\n", encoding="utf-8")
    (directory / "Procfile").write_text("web: bash web.sh\n", encoding="utf-8")
    shutil.copy(HERE / "web.sh", directory)
    (directory / "package").write_text(framework.package + "\n", encoding="utf-8")
    options = [*common.SERVER_OPTIONS, *framework.extra_options]
    (directory / "server-options").write_text(
        "\n".join(options) + "\n", encoding="utf-8"
    )


def build_client(wheel: Path, targets: dict, directory: Path) -> None:
    """The files of the client app, in `directory`: the benchmarks, the
    apps (whose names they take), and the deployments to reach, by URL."""
    bench = directory / "bench"
    (bench / "scalingo").mkdir(parents=True)
    for path in common.BENCH_DIR.glob("*.py"):
        shutil.copy(path, bench)
    shutil.copytree(common.APPS_DIR, bench / "apps")
    shutil.copy(HERE / "client.sh", bench / "scalingo")
    (directory / "wheels").mkdir()
    shutil.copy(wheel, directory / "wheels")
    requirements = [
        f"./wheels/{wheel.name}",
        f"streamlit=={version('streamlit')}",
        *pinned(CLIENT_LIBRARIES),
    ]
    (directory / "requirements.txt").write_text(
        "\n".join(requirements) + "\n", encoding="utf-8"
    )
    (directory / ".python-version").write_text(f"{PYTHON}\n", encoding="utf-8")
    # A web process Scalingo can start; the app runs no container of it.
    (directory / "Procfile").write_text(
        "web: python -m http.server $PORT\n", encoding="utf-8"
    )
    urls = {name: {"url": t["url"]} for name, t in targets.items()}
    (directory / "targets.json").write_text(
        json.dumps({"frameworks": urls}) + "\n", encoding="utf-8"
    )


def deploy_client(args: argparse.Namespace) -> None:
    record = json.loads(TARGETS.read_text(encoding="utf-8"))
    name = f"{args.prefix}-client"
    directory = OUTPUT / "client"
    shutil.rmtree(directory, ignore_errors=True)
    build_client(args.wheel, record["frameworks"], directory / name)
    archive = OUTPUT / "client.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(directory / name, arcname=name)
    if not exists(name, args.region):
        subprocess.run(
            ["scalingo", "create", name, "--region", args.region], check=True
        )
    scalingo(name, args.region, "deploy", str(archive), commit())
    # Not checked: an app deployed while stopped has no web container, and
    # Scalingo refuses a scale that changes nothing.
    scalingo(name, args.region, "scale", "web:0", check=False)
    record["client"] = {"scalingo": name, "region": args.region, "size": CLIENT_SIZE}
    TARGETS.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"\nClient written to {TARGETS}")


def scalingo(app: str, region: str, *args: str, check: bool = True):
    command = ["scalingo", "--app", app, "--region", region, *args]
    print("$", " ".join(command), flush=True)
    return subprocess.run(command, check=check, text=True)


def exists(app: str, region: str) -> bool:
    return (
        subprocess.run(
            ["scalingo", "--app", app, "--region", region, "env"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def commit() -> str:
    return subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def deploy(args: argparse.Namespace) -> None:
    if args.wheel is None:
        raise SystemExit("--wheel is needed to deploy Blitnoï")
    tag = f"cp{PYTHON.replace('.', '')}"
    if tag not in args.wheel.name or "manylinux" not in args.wheel.name:
        raise SystemExit(f"{args.wheel.name} is no manylinux wheel for {tag}")
    frameworks = common.frameworks_of(args)
    # Those deployed before, with --only, stay listed, and the client too.
    record = json.loads(TARGETS.read_text(encoding="utf-8")) if TARGETS.exists() else {}
    targets = record.get("frameworks", {})
    reference = commit()
    for framework in frameworks:
        name = f"{args.prefix}-{framework.name.removeprefix('blitnoi-')}"
        directory = OUTPUT / framework.name
        shutil.rmtree(directory, ignore_errors=True)
        build(framework, args.wheel, directory / name)
        archive = OUTPUT / f"{framework.name}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(directory / name, arcname=name)
        if not exists(name, args.region):
            subprocess.run(
                ["scalingo", "create", name, "--region", args.region], check=True
            )
        scalingo(name, args.region, "env-set", "BENCH_APP=hello")
        scalingo(name, args.region, "deploy", str(archive), reference)
        scalingo(name, args.region, "scale", f"web:1:{args.size}")
        targets[framework.name] = {
            "url": f"https://{name}.{args.region}.scalingo.io",
            "scalingo": name,
            "region": args.region,
            "container": args.size,
            "commit": reference,
            "wheel": args.wheel.name if framework.package == "blitnoi" else None,
        }
    record["frameworks"] = targets
    TARGETS.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"\nDeployments written to {TARGETS}")


def scale(args: argparse.Namespace, containers: int) -> None:
    targets = json.loads(TARGETS.read_text(encoding="utf-8"))["frameworks"]
    for deployment in targets.values():
        amount = f"web:{containers}" + (
            f":{deployment['container']}" if containers else ""
        )
        scalingo(deployment["scalingo"], deployment["region"], "scale", amount)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--wheel", type=Path, help="Blitnoï's manylinux wheel")
    parser.add_argument(
        "--prefix", default="blitnoi-bench", help="of the Scalingo apps' names"
    )
    parser.add_argument("--region", default="osc-fr1")
    parser.add_argument(
        "--size", default="L", help="container size, the same for every app"
    )
    parser.add_argument(
        "--client",
        action="store_true",
        help="deploy the client app only, after the deployments",
    )
    parser.add_argument(
        "--stop", action="store_true", help="scale the apps to no container"
    )
    parser.add_argument(
        "--start", action="store_true", help="scale the apps back to one container"
    )
    common.add_variant_arguments(parser)
    args = parser.parse_args()
    if args.stop:
        scale(args, 0)
    elif args.start:
        scale(args, 1)
    elif args.client:
        if args.wheel is None:
            raise SystemExit("--wheel is needed: the client speaks Blitnoï's protocol")
        deploy_client(args)
    else:
        deploy(args)


if __name__ == "__main__":
    main()
