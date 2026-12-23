# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Runs the apps of compat/components/, one popular package of custom
components each, with Streamlit and with `blitnoi run`, and compares what a
browser shows of them.

```sh
uv sync --group components --group browser    # the packages, and Playwright
uv run compat/run_components.py               # every app
uv run compat/run_components.py option_menu   # some apps
```

The apps import `streamlit`, as their documentation does: under `blitnoi
run`, the package and the app get Blitnoï (`blitnoi.runner.streamlitAlias`,
docs/specs/streamlit_imports.md). For each app and each framework, the
script opens the page in Chromium, waits for the app's last text, and
records:

- whether the run reached its end, and the exceptions the page shows;
- the iframes of components v1, and how many elements each one's document
  holds once loaded: a component that loads nothing has none;
- the values the app writes back (`value=...`), which a component sends to
  the script: a component that never answers leaves its default.

An app is **same** when Blitnoï shows what Streamlit shows, **different**
otherwise. Results go to compat/results/components/components.json.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

COMPAT = Path(__file__).resolve().parent
APPS = COMPAT / "components"
RESULTS = COMPAT / "results" / "components"
# Blitnoï serves its session protocol (docs/specs/session_protocol.md,
# C-4): components talk to the page by postMessage and WidgetStateManager,
# as with Streamlit's.
COMMANDS = {
    "streamlit": [sys.executable, "-m", "streamlit", "run"],
    "blitnoi": [sys.executable, "-m", "blitnoi", "run"],
}
FLAGS = [
    "--server.headless", "true",
    "--server.enableXsrfProtection", "false",
    "--browser.gatherUsageStats", "false",
]  # fmt: skip


def _wait(port: int, timeout: float = 40) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health", timeout=1)
        except OSError:
            time.sleep(0.2)
        else:
            return True
    return False


def _probe(browser, port: int) -> dict:
    page = browser.new_page(viewport={"width": 1100, "height": 1400})
    page.goto(f"http://127.0.0.1:{port}/")
    try:
        page.get_by_text("done").first.wait_for(timeout=25000)
        done = True
    except Exception:  # noqa: BLE001 (the run did not end)
        done = False
    # Components load after the run: their documents, and their values.
    page.wait_for_timeout(4000)
    frames = []
    for frame in page.frames:
        if frame == page.main_frame:
            continue
        try:
            frames.append(
                frame.evaluate(
                    "document.body ? document.body.querySelectorAll('*').length : 0"
                )
            )
        except Exception:  # noqa: BLE001 (a frame that went away)
            frames.append(-1)
    exceptions = page.locator('[data-testid="stException"]').all_inner_texts()
    values = re.findall(r"value=[^\n]*", page.locator("body").inner_text())
    page.close()
    return {
        "done": done,
        "frames": frames,
        "values": values,
        "exceptions": [text.splitlines()[0] for text in exceptions],
    }


def _same(streamlit: dict, blitnoi: dict) -> bool:
    return (
        blitnoi.get("done") is True
        and not blitnoi.get("exceptions")
        and blitnoi.get("frames") == streamlit.get("frames")
        and blitnoi.get("values") == streamlit.get("values")
    )


def main(names: list[str]) -> int:
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    commands = COMMANDS
    names = names or sorted(
        path.stem.removeprefix("app_") for path in APPS.glob("app_*.py")
    )
    RESULTS.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for index, name in enumerate(names):
            app = APPS / f"app_{name}.py"
            results[name] = {}
            for offset, (framework, command) in enumerate(commands.items()):
                port = 8950 + 3 * index + offset
                log = (RESULTS / f"{name}.{framework}.log").open("w")
                server = subprocess.Popen(
                    [*command, str(app), *FLAGS, "--server.port", str(port)],
                    cwd=APPS,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
                try:
                    results[name][framework] = (
                        _probe(browser, port)
                        if _wait(port)
                        else {"done": False, "server": "did not start"}
                    )
                finally:
                    server.terminate()
                    server.wait(timeout=20)
                    log.close()
            same = all(
                _same(results[name]["streamlit"], results[name][framework])
                for framework in commands
                if framework != "streamlit"
            )
            results[name]["result"] = "same" if same else "different"
            print(f"{results[name]['result']:9} {name}", flush=True)
        browser.close()
    (RESULTS / "components.json").write_text(
        json.dumps(results, indent=1) + "\n", encoding="utf-8"
    )
    different = [name for name, result in results.items() if result["result"] != "same"]
    print(f"{len(results) - len(different)} of {len(results)} the same")
    return 1 if different else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
