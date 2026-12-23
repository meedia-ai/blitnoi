# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The 3D viewer from end to end (docs/specs/occ_viewer.md, AC-7 and Q5): the
time to mesh and export a STEP file on the server, the time to the first paint
in a browser, cold and with the server's mesh cache warm, and the time a pick
takes on the mesh.

    uv run python bench/bench_occ_viewer.py model.step [more.step ...] [--quality 1 0.25]
        [--parts] [--python PATH] [--renderer gl|swiftshader]

The app runs with `--python`, which needs pythonocc-core and Blitnoï; the
browser is driven from this process, which needs Playwright and its
Chromium. `--renderer gl` takes the machine's GPU through ANGLE, in headless
Chromium; `swiftshader` is the software renderer, the floor of a machine
without one. `--parts` shows the parts of the file as shapes of their own,
as `read_step_file_with_names_colors` gives them, instead of one compound.

- **STEP reading**: the file read once, by a first visit, and kept with
  `st.cache_resource`; it is not the viewer's, and the other times leave it
  out.
- **Server**: the `occ_viewer` call of the first run, which meshes, writes
  the bytes and stores them.
- **First paint**: from the navigation to the frame after the meshes are
  loaded and drawn, in a new page, as the viewer marks it
  (`bn-occ-viewer-painted`); cold, the meshes made by that run, then warm:
  a new session, the mesh cache of the process already filled.
- **Pick**: `Viewer.pick` at points spread over the canvas, on the static
  test page with the same meshes, the median and the slowest: it draws the
  ids of a 13 × 13 window, reads them back and casts a ray on one face.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "python" / "blitnoi" / "ext" / "_occ_viewer"
RENDERERS = {
    "gl": ["--use-angle=gl", "--ignore-gpu-blocklist"],
    "swiftshader": ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
}

APP = """
import importlib
import json
import time

import blitnoi as bn

PATH = {path!r}
QUALITY = {quality!r}
PARTS = {parts!r}


@bn.cache_resource
def model():
    from OCC.Extend.DataExchange import read_step_file, read_step_file_with_names_colors

    start = time.perf_counter()
    if PARTS:
        shapes = [
            bn.ext.OccShape(shape, name=name, color=color)
            for shape, (name, color) in read_step_file_with_names_colors(PATH).items()
        ]
    else:
        shapes = read_step_file(PATH)
    return shapes, time.perf_counter() - start


shapes, reading = model()
if bn.query_params.get("read"):
    # The bench's first visit reads the file, and no more.
    bn.text("read=" + json.dumps({{"read_ms": round(reading * 1000)}}))
    bn.stop()
start = time.perf_counter()
bn.ext.occ_viewer("Model", shapes, mesh_quality=QUALITY, key="v", height=700)
elapsed = time.perf_counter() - start
viewer = importlib.import_module("blitnoi.ext.occ_viewer")
entries = shapes if PARTS else [shapes]
meshes = [viewer._MESHES.get(getattr(e, "shape", e), float(QUALITY)) for e in entries]
bn.text(
    "bench="
    + json.dumps(
        {{
            "server_ms": round(elapsed * 1000),
            "shapes": len(meshes),
            "triangles": sum(m.triangles for m in meshes),
            "megabytes": round(sum(len(m.data) for m in meshes) / 1e6, 1),
            "export": importlib.import_module("blitnoi.ext._occ_viewer.mesh").has_export(),
        }}
    )
)
"""

# Writes the meshes the app shows, for the static page.
MESHES = """
import sys
from pathlib import Path
from OCC.Extend.DataExchange import read_step_file, read_step_file_with_names_colors
from blitnoi.ext._occ_viewer.mesh import mesh

path, quality, parts, out = sys.argv[1], float(sys.argv[2]), sys.argv[3] == "1", Path(sys.argv[4])
shapes = list(read_step_file_with_names_colors(path)) if parts else [read_step_file(path)]
for index, shape in enumerate(shapes):
    (out / f"{index}.ocv").write_bytes(mesh(shape, quality).to_bytes())
print(len(shapes))
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def serve(python: str, script: Path) -> tuple[subprocess.Popen, int]:
    port = free_port()
    process = subprocess.Popen(
        [
            python,
            "-m",
            "blitnoi",
            "run",
            str(script),
            "--server.headless",
            "true",
            "--server.port",
            str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ),
    )
    deadline = time.monotonic() + 60
    while True:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
        except OSError:
            if time.monotonic() > deadline:
                process.terminate()
                raise
            time.sleep(0.1)
        else:
            return process, port


def read_file(browser, port: int) -> float:
    """Has the app read the STEP file, and returns the milliseconds it took."""
    page = browser.new_page()
    try:
        page.goto(f"http://127.0.0.1:{port}/?read=1")
        text = page.get_by_text("read=", exact=False).inner_text(timeout=600_000)
        return json.loads(text.removeprefix("read="))["read_ms"]
    finally:
        page.close()


def first_paint(browser, port: int) -> tuple[float, dict]:
    """The milliseconds from the navigation to the frame after the model is
    drawn, and what the app reports."""
    page = browser.new_page(viewport={"width": 1400, "height": 1000})
    try:
        page.goto(f"http://127.0.0.1:{port}/")
        # The viewer is busy until the frame after the one that draws the
        # model.
        drawn = page.locator(".bn-occ-body[aria-busy='false']")
        failed = page.get_by_text("The model could not be loaded", exact=False)
        drawn.or_(failed).first.wait_for(timeout=600_000)
        if failed.count():
            raise RuntimeError(failed.inner_text())
        painted = page.evaluate(
            "() => performance.getEntriesByName('bn-occ-viewer-painted')[0].startTime"
        )
        text = page.get_by_text("bench=", exact=False).inner_text(timeout=600_000)
        return painted, json.loads(text.removeprefix("bench="))
    finally:
        page.close()


def picks(
    browser, python: str, model: Path, quality: float, parts: bool
) -> list[float]:
    """The milliseconds of picks spread over the canvas, on the static test
    page with the same meshes."""
    with tempfile.TemporaryDirectory(prefix="blitnoi-bench-occ-") as folder:
        out = Path(folder)
        count = int(
            subprocess.run(
                [
                    python,
                    "-c",
                    MESHES,
                    str(model),
                    str(quality),
                    "1" if parts else "0",
                    folder,
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split()[-1]
        )
        files = {
            "/viewer.js": ((PACKAGE / "viewer.js").read_bytes(), "text/javascript"),
            "/src/test.html": ((PACKAGE / "src/test.html").read_bytes(), "text/html"),
        }
        for index in range(count):
            files[f"/src/{index}.ocv"] = (
                (out / f"{index}.ocv").read_bytes(),
                "application/octet-stream",
            )
        page = browser.new_page(viewport={"width": 1400, "height": 1000})
        origin = "http://occ-bench.test"

        def route(request_route):
            path = request_route.request.url.removeprefix(origin).split("?")[0]
            body, content_type = files[path]
            request_route.fulfill(body=body, content_type=content_type)

        page.route(f"{origin}/**", route)
        names = ",".join(f"{index}.ocv" for index in range(count))
        page.goto(f"{origin}/src/test.html?mesh={names}")
        page.wait_for_function("window.ready === true", timeout=600_000)
        timings = page.evaluate(
            """() => new Promise((resolve) => requestAnimationFrame(() => {
            const rect = viewer.canvas.getBoundingClientRect();
            const times = [];
            for (let row = 1; row <= 7; row++) {
                for (let column = 1; column <= 9; column++) {
                    const x = rect.left + rect.width * column / 10;
                    const y = rect.top + rect.height * row / 8;
                    const start = performance.now();
                    viewer.pick(x, y);
                    times.push(performance.now() - start);
                }
            }
            resolve(times);
        }))"""
        )
        page.close()
        # The first pick compiles the pick shaders.
        return timings[1:]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("models", nargs="+", type=Path)
    parser.add_argument("--quality", nargs="+", type=float, default=[1.0])
    parser.add_argument("--parts", action="store_true")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--renderer", choices=list(RENDERERS), default="gl")
    args = parser.parse_args()

    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    print(
        "| Model | Shapes | Quality | Triangles | MB | Export | STEP reading | Server "
        "| First paint, cold | First paint, warm | Pick, median | Pick, slowest |"
    )
    print("|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chromium", args=RENDERERS[args.renderer]
        )
        for model in args.models:
            for quality in args.quality:
                with tempfile.TemporaryDirectory(prefix="blitnoi-bench-occ-") as folder:
                    script = Path(folder) / "app.py"
                    script.write_text(
                        APP.format(
                            path=str(model.resolve()),
                            quality=quality,
                            parts=args.parts,
                        ),
                        encoding="utf-8",
                    )
                    process, port = serve(args.python, script)
                    try:
                        reading = read_file(browser, port)
                        cold, report = first_paint(browser, port)
                        warm, _ = first_paint(browser, port)
                    finally:
                        process.terminate()
                        process.wait(timeout=30)
                times = picks(browser, args.python, model, quality, args.parts)
                print(
                    f"| {model.name} | {report['shapes']:,} | {quality:g} "
                    f"| {report['triangles']:,} | {report['megabytes']} "
                    f"| {'TopologyTesselator' if report['export'] else 'Python'} "
                    f"| {reading:,} ms | {report['server_ms']:,} ms "
                    f"| {cold:,.0f} ms | {warm:,.0f} ms "
                    f"| {statistics.median(times):.1f} ms | {max(times):.1f} ms |",
                    flush=True,
                )
        browser.close()


if __name__ == "__main__":
    main()
