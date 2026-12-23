# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Measure pointerdown -> WebSocket -> result DOM -> two-frame proxy.

Run with the release extension and installed Playwright Chromium:
  .venv/bin/python bench/ui_latency.py --output /tmp/ui-latency.json
The frame proxy is not a physical display timestamp. No timing assertion is
used in CI. Compare sequential runs on an otherwise idle machine.
"""

import argparse
import hashlib
import json
import platform
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

PROBE = r"""(() => {
  window.samples=[]; window.sample=null;
  const WS=window.WebSocket;
  window.WebSocket=class extends WS {
    constructor(...args){super(...args);this.addEventListener('message',event=>{
      const s=window.sample;if(s){s.receive??=performance.now();s.messages++;
        s.bytes+=event.data.byteLength??event.data.size??0;}
    });}
    send(data){const s=window.sample;if(s){s.send??=performance.now();s.sentBytes=(s.sentBytes??0)+(data.byteLength??data.size??data.length??0);}return super.send(data);}
  };
  // Main-thread blocking (S-29): long tasks attributed to the current
  // sample, and all of them since load for the page's decode/render cost.
  window.longTasks=[];
  try{new PerformanceObserver(list=>{for(const entry of list.getEntries()){
    window.longTasks.push({start:entry.startTime,duration:entry.duration});
    const s=window.sample;if(s&&!s.frameProxy){s.longTaskMs=(s.longTaskMs??0)+entry.duration;s.longTasks=(s.longTasks??0)+1;}
  }}).observe({type:'longtask',buffered:true});}catch(e){}
  document.addEventListener('pointerdown',()=>{
    window.sample={input:performance.now(),messages:0,bytes:0,longTaskMs:0,longTasks:0};
  },true);
  document.addEventListener('click',()=>{if(window.sample)window.sample.click=performance.now();},true);
  // The frame that paints the result: a marker inserted in the same task
  // as the result's DOM change is painted with it, and the Element Timing
  // API reports that paint (renderTime). The frame proxy below cannot tell
  // a change painted in the frame it was made in from one painted a frame
  // later; this can.
  const paints=new Map();
  try{new PerformanceObserver(list=>{for(const entry of list.getEntries()){
    paints.set(entry.identifier,entry.renderTime||entry.startTime);}
  }).observe({type:'element',buffered:true});}catch(e){}
  let marks=0;
  const settlePaint=(s)=>{const at=paints.get(s.paintId);
    if(at!==undefined){s.paint=at;window.samples.push(s);return;}
    if((s.paintTries=(s.paintTries??0)+1)<40)setTimeout(()=>settlePaint(s),25);
    else window.samples.push(s);};
  let last='';
  new MutationObserver(()=>{
    const element=Array.from(document.querySelectorAll('[data-testid="stText"]'))
      .find(e=>e.textContent.startsWith('RESULT='));
    if(!element||element.textContent===last)return;
    last=element.textContent;
    const s=window.sample;
    if(s&&!s.dom){s.dom=performance.now();s.value=last;
      const mark=document.createElement('span');
      s.paintId='bench-paint-'+(++marks);
      mark.setAttribute('elementtiming',s.paintId);
      mark.textContent='.';
      // Kept in the page: an element removed before its entry is
      // dispatched has no entry; a few spans cost nothing.
      mark.style.cssText='position:fixed;left:0;top:0;font-size:12px;line-height:12px;color:#000;z-index:999999';
      document.body.appendChild(mark);
      requestAnimationFrame(()=>requestAnimationFrame(()=>{
        s.frameProxy=performance.now();settlePaint(s);
      }));
    }
  }).observe(document,{childList:true,subtree:true,characterData:true});
})();"""

BASE = """import blitnoi as bn
bn.set_page_config(layout="wide")
if "count" not in bn.session_state: bn.session_state.count=0
if bn.button("Increment"): bn.session_state.count+=1
out=bn.empty()
"""
CASES = {
    "button": "",
    "texts200": 'for i in range(200): bn.text(f"Static text {i}")\n',
    "texts1000": 'for i in range(1000): bn.text(f"Static text {i}")\n',
    "texts10000": 'for i in range(10000): bn.text(f"Static text {i}")\n',
    # A visible result while the script continues: waiting for its finish
    # would hide transport/render deadlines from the click-latency benchmark.
    "streaming1000": 'for i in range(1000): bn.text(f"Static text {i}")\n'
    'out.text("RESULT="+str(bn.session_state.count))\n'
    "import time\ntime.sleep(0.08)\n",
    "sliders40": 'for i in range(40): bn.slider(f"Slider {i}", 0, 100, 50)\n',
    "dataframe": "bn.dataframe({f'c{i}': list(range(10000)) for i in range(10)})\n",
    "selection": "s=bn.dataframe({'a': list(range(20)), 'b': list(range(20))}, "
    "on_select='rerun', selection_mode='single-row', key='table')\n",
    # A payload that changes with every click (S-29, R-9): the result text
    # must not wait for the table's bytes. Sizes are the Arrow bytes sent.
    "table1mb": "import numpy as np\n"
    "bn.dataframe(np.random.default_rng(bn.session_state.count).random((13000, 10)))\n",
    "table8mb": "import numpy as np\n"
    "bn.dataframe(np.random.default_rng(bn.session_state.count).random((105000, 10)))\n",
    "table32mb": "import numpy as np\n"
    "bn.dataframe(np.random.default_rng(bn.session_state.count).random((420000, 10)))\n",
}


def percentile(values, fraction):
    values = sorted(values)
    position = (len(values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    return values[lower] + (values[upper] - values[lower]) * (position - lower)


def run_case(
    browser,
    directory,
    name,
    count,
    cpu_rate,
    network=None,
    flags=(),
    frontend=None,
):
    app = directory / f"{name}.py"
    result = (
        "str(s.selection.rows)"
        if name == "selection"
        else "str(bn.session_state.count)"
    )
    app.write_text(
        BASE + CASES[name] + f'out.text("RESULT="+{result})\n', encoding="utf-8"
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (directory / f"{name}.log").open("w") as log:
        launcher = (
            ["-m", "blitnoi"]
            if frontend is None
            else [
                "-c",
                (
                    "from pathlib import Path; from blitnoi import cli; "
                    f"cli._frontend_dir = lambda: Path({str(frontend)!r}); cli.main()"
                ),
            ]
        )
        process = subprocess.Popen(
            [
                sys.executable,
                *launcher,
                "run",
                str(app),
                "--server.headless",
                "true",
                "--server.port",
                str(port),
                "--server.fileWatcherType",
                "none",
                "--browser.gatherUsageStats",
                "false",
                *flags,
            ],
            stdout=log,
            stderr=log,
        )
        page = None
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/_stcore/health", timeout=0.5
                    ):
                        break
                except OSError:
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError(
                            (directory / f"{name}.log").read_text(encoding="utf-8")
                        ) from None
                    time.sleep(0.05)
            # A fresh context: no cache, so the first load is a cold one.
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            page = context.new_page()
            if cpu_rate != 1 or network:
                session = context.new_cdp_session(page)
                if cpu_rate != 1:
                    session.send("Emulation.setCPUThrottlingRate", {"rate": cpu_rate})
                if network:
                    # Round-trip latency and bandwidth of a delayed network (R-9).
                    session.send(
                        "Network.emulateNetworkConditions",
                        {
                            "offline": False,
                            "latency": network["latency_ms"],
                            "downloadThroughput": network["download_kbps"] * 125,
                            "uploadThroughput": network["download_kbps"] * 125,
                        },
                    )
            page.add_init_script(PROBE)
            # Load to first result: cold (empty cache), then warm (a reload).
            load = {}
            for label in ("cold", "warm"):
                started = time.monotonic()
                if label == "cold":
                    page.goto(f"http://127.0.0.1:{port}")
                else:
                    page.reload()
                page.get_by_text("RESULT=", exact=False).wait_for()
                load[label] = round((time.monotonic() - started) * 1000, 1)
            page.wait_for_timeout(500)
            for index in range(count + 3):
                previous = page.evaluate("window.samples.length")
                if name == "selection":
                    box = page.get_by_test_id("data-grid-canvas").bounding_box()
                    page.mouse.click(box["x"] + 15, box["y"] + 53 + (index % 2) * 35)
                else:
                    page.get_by_role("button", name="Increment", exact=True).click()
                page.wait_for_function(
                    "n=>window.samples.length>n", arg=previous, timeout=10000
                )
                if "dataframe" in CASES[name]:
                    # The table's own completion (S-29, R-9): its body fetched,
                    # decoded and shown, after the result text.
                    page.wait_for_function(
                        "() => !document.querySelector('[data-testid=stAlert]')"
                        " && document.querySelector('[data-testid=data-grid-canvas]')",
                        timeout=60000,
                    )
                    page.evaluate(
                        "() => { const s = window.samples.at(-1);"
                        " s.tableSettled = performance.now(); }"
                    )
                page.wait_for_timeout(100)
            samples = page.evaluate("window.samples.slice(3)")
            long_tasks = page.evaluate("window.longTasks")
            # Compare observable state, independent of generated node/widget IDs.
            # This deliberately does not claim pixel or full corpus equivalence.
            observed = page.evaluate("""() => ({
              texts: [...document.querySelectorAll('[data-testid=stMainBlockContainer] [data-testid=stText]')].map(n=>n.textContent),
              sliders: [...document.querySelectorAll('[data-testid=stMainBlockContainer] [role=slider]')].map(n=>[n.getAttribute('aria-label'), n.getAttribute('aria-valuenow')]),
              inputs: [...document.querySelectorAll('[data-testid=stMainBlockContainer] input')].map(n=>[n.type, n.value, n.checked]),
              exceptions: [...document.querySelectorAll('[data-testid=stException]')].map(n=>n.textContent),
              alerts: [...document.querySelectorAll('[data-testid=stAlert]')].map(n=>n.textContent),
              grids: document.querySelectorAll('[data-testid=data-grid-canvas]').length
            })""")
            if observed["exceptions"]:
                raise RuntimeError(str(observed["exceptions"]))
            # A page whose content failed to arrive measures nothing: an
            # unavailable payload or a missing table is a failed run.
            if observed["alerts"] or (
                "dataframe" in CASES[name] and not observed["grids"]
            ):
                raise RuntimeError(
                    f"Content missing: {observed['alerts'] or 'no table'}"
                )
            if samples[-1]["value"] not in observed["texts"]:
                raise RuntimeError(
                    "Observed-state selector did not find the final result"
                )
            if name != "selection" and [s["value"] for s in samples] != [
                f"RESULT={index + 4}" for index in range(count)
            ]:
                raise RuntimeError("An interaction was lost or executed more than once")
            summary = {
                metric: {
                    label: percentile(
                        [s[metric] - s["input"] for s in samples], quantile
                    )
                    for label, quantile in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))
                }
                for metric in ("click", "send", "receive", "dom", "paint", "frameProxy")
                if all(metric in s for s in samples)
            }
            if all("tableSettled" in s for s in samples):
                summary["tableSettled"] = {
                    label: percentile(
                        [s["tableSettled"] - s["input"] for s in samples], quantile
                    )
                    for label, quantile in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))
                }
            blocking = [s.get("longTaskMs", 0) for s in samples]
            return {
                "milliseconds_from_pointerdown": summary,
                # Navigation to the first result, in milliseconds: with an
                # empty cache, then a reload of the same page (R-9).
                "load_ms": load,
                # Bytes the browser sent on the WebSocket per interaction
                # (the command and its acknowledgements; R-11).
                "websocket_sent_bytes": {
                    label: percentile(
                        [s.get("sentBytes", 0) for s in samples], quantile
                    )
                    for label, quantile in (("p50", 0.5), ("p95", 0.95))
                },
                # Long tasks (over 50 ms on the main thread) attributed to each
                # interaction until its frame proxy, and over the whole page.
                "main_thread_blocking": {
                    "per_interaction_ms": {
                        label: percentile(blocking, quantile)
                        for label, quantile in (
                            ("p50", 0.5),
                            ("p95", 0.95),
                            ("p99", 0.99),
                        )
                    },
                    "interactions_with_long_tasks": sum(
                        1 for s in samples if s.get("longTasks")
                    ),
                    "page_long_tasks": len(long_tasks),
                    "page_long_task_ms": sum(t["duration"] for t in long_tasks),
                },
                "samples": samples,
                "observed": observed,
            }
        finally:
            if page is not None:
                page.context.close()
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cases", nargs="+", choices=CASES, default=["button", "selection", "texts200"]
    )
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--build-label", default="unspecified")
    parser.add_argument(
        "--frontend",
        type=Path,
        help="serve this frontend bundle without replacing the installed one",
    )
    parser.add_argument("--cpu-rate", type=float, default=1)
    parser.add_argument(
        "--latency-ms",
        type=int,
        default=0,
        help="emulate a network with this round-trip latency (with --download-kbps)",
    )
    parser.add_argument(
        "--download-kbps",
        type=int,
        default=0,
        help="emulate a network with this bandwidth, both ways (0: unlimited)",
    )
    parser.add_argument(
        "--server-flag",
        action="append",
        default=[],
        help="an extra server flag, as --server-flag=--blitnoi.protocol.updateBatchDelayMs=2",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.samples < 1 or args.cpu_rate < 1 or args.repeats < 1:
        parser.error("samples, repeats and cpu-rate must be at least one")
    from blitnoi import _blitnoi, cli

    if args.frontend is not None:
        args.frontend = args.frontend.resolve()
        if not (args.frontend / "index.html").is_file():
            parser.error("--frontend must contain index.html")

    results = {
        "started_utc": datetime.now(UTC).isoformat(),
        "build_label": args.build_label,
        "cpu_rate": args.cpu_rate,
        "network": (
            {"latency_ms": args.latency_ms, "download_kbps": args.download_kbps}
            if args.latency_ms or args.download_kbps
            else None
        ),
        "server_flags": args.server_flag,
        "python": sys.version,
        "platform": platform.platform(),
        "native_extension": _blitnoi.__file__,
        "samples_per_run": args.samples,
        "warmup_samples": 3,
        "tail_estimates_exploratory": args.samples < 1000,
        "frontend": str(args.frontend or cli._frontend_dir()),
        "runs": [],
    }
    with Path(_blitnoi.__file__).open("rb") as extension:
        results["native_sha256"] = hashlib.file_digest(extension, "sha256").hexdigest()
    root = Path(__file__).resolve().parents[1]
    results["git_head"] = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()
    results["working_tree_dirty"] = bool(
        subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=root, text=True
        ).strip()
    )
    manifest = Path(results["frontend"]) / "BUILD.json"
    results["frontend"] = {
        "path": results["frontend"],
        "build": json.loads(manifest.read_text(encoding="utf-8"))
        if manifest.exists()
        else None,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(prefix="blitnoi-ui-latency-") as temporary,
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        results["chromium"] = browser.version
        try:
            for repeat in range(args.repeats):
                for name in args.cases:
                    result = run_case(
                        browser,
                        Path(temporary),
                        name,
                        args.samples,
                        args.cpu_rate,
                        results["network"],
                        [
                            flag
                            for pair in args.server_flag
                            for flag in pair.split("=", 1)
                        ],
                        args.frontend,
                    )
                    # The protocol, which check_envelope.py keys runs by, as
                    # in the baselines of when Blitnoï served two.
                    results["runs"].append(
                        {
                            "case": name,
                            "protocol": "session",
                            "repeat": repeat,
                            **result,
                        }
                    )
                    print(
                        name,
                        repeat,
                        json.dumps(result["milliseconds_from_pointerdown"]),
                        flush=True,
                    )
                    args.output.write_text(
                        json.dumps(results, indent=2) + "\n", encoding="utf-8"
                    )
        finally:
            browser.close()


if __name__ == "__main__":
    main()
