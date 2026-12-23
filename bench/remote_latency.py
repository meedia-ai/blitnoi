# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Measure click -> WebSocket -> result DOM -> two-frame proxy on a deployed app.

bench/ui_latency.py starts its own server with its own apps; this one drives
an app already running behind a real network, for what a local run cannot
show: the deployment's proxy and HTTP version, and packet loss, which
Chromium's network emulation lacks (tc netem on the client is the shaper).

The interaction is page navigation in a menu, read-only: each step clicks an
entry, then waits for a text that only the target page shows. The menu may be
a custom component in an iframe of the same origin; the input timestamp is
then taken in the iframe and moved to the page's clock by timeOrigin.

Credentials, when the app asks for them, come from an env file (KEY=VALUE
lines, BLITNOI_BENCH_USER and BLITNOI_BENCH_PASSWORD), never the command line.

  .venv/bin/python bench/remote_latency.py https://host/ \\
      --env-file ~/.config/blitnoi/bench.env --label loss-0 --output /tmp/r.json
"""

import argparse
import json
import os
import platform
import random
import statistics
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

PROBE = r"""(() => {
  window.samples=[]; window.sample=null; window.sockets=0; window.closes=0;
  const WS=window.WebSocket;
  window.WebSocket=class extends WS {
    constructor(...args){super(...args);window.sockets++;
      this.addEventListener('close',()=>{window.closes++;});
      this.addEventListener('message',event=>{
        const s=window.sample;if(s&&s.send!==undefined){s.receive??=performance.now();s.messages++;
          s.bytes+=event.data.byteLength??event.data.size??0;}
      });}
    send(data){const s=window.sample;if(s){s.send??=performance.now();s.sentBytes=(s.sentBytes??0)+(data.byteLength??data.size??data.length??0);}return super.send(data);}
  };
  // Called by the harness on pointerdown, with the iframe's timestamp moved
  // to this document's clock.
  window.startSample=(input,marker)=>{
    window.sample={input,marker,messages:0,bytes:0};
  };
  // The frame that paints the result (bench/ui_latency.py has the same):
  // a marker inserted in the task that changed the DOM is painted with it,
  // and the Element Timing API reports that paint. Markers stay: an element
  // removed before its entry is dispatched has no entry.
  const paints=new Map();
  try{new PerformanceObserver(list=>{for(const entry of list.getEntries()){
    paints.set(entry.identifier,entry.renderTime||entry.startTime);}
  }).observe({type:'element',buffered:true});}catch(e){}
  let marks=0;
  const settlePaint=(s)=>{const at=paints.get(s.paintId);
    if(at!==undefined){s.paint=at;s.settled=true;return;}
    if((s.paintTries=(s.paintTries??0)+1)<40)setTimeout(()=>settlePaint(s),25);
    else s.settled=true;};
  new MutationObserver(()=>{
    const s=window.sample;if(!s||s.dom)return;
    const main=document.querySelector('[data-testid="stMain"]');
    if(!main||!main.textContent.includes(s.marker))return;
    s.dom=performance.now();
    const mark=document.createElement('span');
    s.paintId='bench-paint-'+(++marks);
    mark.setAttribute('elementtiming',s.paintId);
    mark.textContent='.';
    mark.style.cssText='position:fixed;left:0;top:0;font-size:12px;line-height:12px;color:#000;z-index:999999';
    document.body.appendChild(mark);
    requestAnimationFrame(()=>requestAnimationFrame(()=>{
      s.frameProxy=performance.now();window.samples.push(s);settlePaint(s);
    }));
  }).observe(document,{childList:true,subtree:true,characterData:true});
})();"""

# Installed in the menu's iframe: the input timestamp on the page's clock.
FRAME_PROBE = r"""(() => {
  if(window.__benchProbe)return; window.__benchProbe=true;
  document.addEventListener('pointerdown',event=>{
    const label=event.target.closest('a,li,button,div')?.textContent?.trim()??'';
    const top=window.parent;
    const input=performance.timeOrigin+performance.now()-top.performance.timeOrigin;
    top.__pendingInput={input,label};
  },true);
  // Rendered in the page itself, the menu's clicks are on the page's clock.
  if(window.parent===window)window.__pendingInput=null;
})();"""

STEPS = [
    ("Compétences", "compétence(s)"),
    ("Ressources", "ressource(s)"),
    ("Étapes", "étape(s)"),
]


def read_env(path):
    values = {}
    for line in Path(path).expanduser().read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def tcp_counters():
    """Kernel-wide TCP segments and retransmissions, to check the shaper."""
    try:
        out = subprocess.check_output(
            ["nstat", "-az", "TcpOutSegs", "TcpRetransSegs"], text=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    counters = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("Tcp"):
            counters[parts[0]] = int(parts[1])
    return counters


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q / 100 * (len(ordered) - 1))))
    return ordered[index]


def summarize(values):
    return {
        "n": len(values),
        "min": min(values, default=None),
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "p99": percentile(values, 99),
        "max": max(values, default=None),
        "mean": statistics.fmean(values) if values else None,
    }


def run(args, env):
    samples, timeouts = [], 0
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.add_init_script(PROBE)
        started = time.monotonic()
        page.goto(args.url)
        if env.get("BLITNOI_BENCH_USER"):
            page.get_by_role("textbox", name=args.user_label).fill(
                env["BLITNOI_BENCH_USER"]
            )
            page.get_by_role("textbox", name=args.password_label).fill(
                env["BLITNOI_BENCH_PASSWORD"]
            )
            page.get_by_role("button", name=args.login_button).click()
        page.get_by_text(args.ready_text).wait_for(timeout=60_000)
        load_s = time.monotonic() - started
        # The menu is a component in an iframe of the same origin, or (a
        # component v2) rendered in the page itself: the probe then lives in
        # the page, on its own clock.
        frame_element = page.locator(args.menu_iframe)
        in_frame = frame_element.count() > 0
        if in_frame:
            frame_element.wait_for()
            frame = frame_element.element_handle().content_frame()
            frame.evaluate(FRAME_PROBE)
        else:
            page.evaluate(FRAME_PROBE)
        total = args.warmup + args.samples
        for index in range(total):
            label, marker = STEPS[index % len(STEPS)]
            if in_frame:
                # The page may rebuild the iframe; reinstall the probe each time.
                frame = frame_element.element_handle().content_frame()
                frame.evaluate(FRAME_PROBE)
                target = frame.get_by_text(label, exact=True)
            else:
                target = page.get_by_text(label, exact=True)
            page.evaluate("window.__pendingInput=null")
            target.hover()
            page.mouse.down()
            input_ = page.evaluate("window.__pendingInput")
            page.evaluate(
                "([i,m])=>window.startSample(i,m)",
                [input_["input"] if input_ else None, marker],
            )
            page.mouse.up()
            try:
                page.wait_for_function(
                    "window.sample&&window.sample.settled===true",
                    timeout=args.timeout_ms,
                )
                sample = page.evaluate("window.sample")
            except PlaywrightTimeout:
                timeouts += index >= args.warmup
                sample = None
            if sample is not None and index >= args.warmup:
                base = sample["input"]
                samples.append(
                    {
                        "step": label,
                        "send": sample.get("send", base) - base,
                        "receive": sample.get("receive", base) - base,
                        "dom": sample["dom"] - base,
                        "paint": (sample["paint"] - base)
                        if "paint" in sample
                        else None,
                        "frame_proxy": sample["frameProxy"] - base,
                        "messages": sample["messages"],
                        "bytes": sample["bytes"],
                        "sent_bytes": sample.get("sentBytes", 0),
                    }
                )
            page.evaluate("window.sample=null")
            # Pacing: a pause after each result, jittered so that runs do not
            # line up with periodic work on either side.
            time.sleep(args.pause_s * (0.75 + random.random() / 2))
        sockets = page.evaluate("[window.sockets, window.closes]")
        protocol = page.evaluate(
            "performance.getEntriesByType('navigation')[0]?.nextHopProtocol"
        )
        context.close()
        browser.close()
    return samples, timeouts, load_s, sockets, protocol


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--label", default="baseline", help="e.g. loss-2")
    parser.add_argument("--samples", type=int, default=60)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--pause-s", type=float, default=1.0)
    parser.add_argument("--timeout-ms", type=int, default=20_000)
    parser.add_argument("--ready-text", default="Cas d'étude actif")
    parser.add_argument("--menu-iframe", default='iframe[src*="meedia_option_menu"]')
    parser.add_argument("--user-label", default="Identifiant")
    parser.add_argument("--password-label", default="Mot de passe")
    parser.add_argument("--login-button", default="Connecter")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    env = read_env(args.env_file) if args.env_file else {}

    before = tcp_counters()
    started_utc = datetime.now(UTC).isoformat()
    samples, timeouts, load_s, sockets, protocol = run(args, env)
    after = tcp_counters()
    tcp = None
    if before and after:
        tcp = {key: after[key] - before[key] for key in before}
        if tcp.get("TcpOutSegs"):
            tcp["retrans_ratio"] = tcp["TcpRetransSegs"] / tcp["TcpOutSegs"]

    result = {
        "started_utc": started_utc,
        "label": args.label,
        "url": args.url,
        "platform": platform.platform(),
        "page_protocol": protocol,
        "load_to_ready_s": load_s,
        "websockets_opened": sockets[0],
        "websockets_closed": sockets[1],
        "timeouts": timeouts,
        "tcp_kernel_wide": tcp,
        "summary": {
            key: summarize([s[key] for s in samples if s[key] is not None])
            for key in ("send", "receive", "dom", "paint", "frame_proxy")
        },
        "samples": samples,
    }
    args.output.write_text(
        json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    summary = result["summary"]
    print(
        f"{args.label}: n={len(samples)} timeouts={timeouts} "
        f"ws={sockets[0]}/{sockets[1]} http={protocol} load={load_s:.2f}s"
    )
    for key in ("receive", "dom", "paint", "frame_proxy"):
        s = summary[key]
        if s["n"]:
            print(
                f"  {key:12} min {s['min']:7.1f}  p50 {s['p50']:7.1f}  "
                f"p95 {s['p95']:7.1f}  p99 {s['p99']:7.1f}  max {s['max']:7.1f} ms"
            )
    if tcp:
        print(f"  tcp (kernel-wide) {tcp}")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    main()
