# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A minimal Chrome DevTools Protocol client, to time page loads in headless Chrome."""

from __future__ import annotations

import asyncio
import itertools
import json
import shutil
import tempfile
import time
import urllib.request
from typing import Any, Self

import common
import websockets

# Installed before the page's own scripts: records when the text of the app's
# last element is in the DOM, in milliseconds since navigation started.
READY_PROBE = """
(() => {
  const observer = new MutationObserver(() => {
    if (window.__benchReady === undefined && document.body
        && document.body.textContent.includes(SENTINEL)) {
      window.__benchReady = performance.now();
      observer.disconnect();
    }
  });
  observer.observe(document, {childList: true, subtree: true, characterData: true});
})();
""".replace("SENTINEL", json.dumps(common.SENTINEL))

TIMINGS = """
(() => {
  if (!location.href.startsWith("http")) return null;
  const navigation = performance.getEntriesByType("navigation")[0];
  const paint = performance.getEntriesByName("first-contentful-paint")[0];
  return {
    first_contentful_paint: paint ? paint.startTime : null,
    dom_content_loaded: navigation ? navigation.domContentLoadedEventEnd : null,
    app_displayed: window.__benchReady ?? null,
  };
})()
"""


def find_chrome() -> str:
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
    ):
        if path := shutil.which(name):
            return path
    raise SystemExit("Chrome or Chromium is needed: give its path with --chrome")


def _read_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=1) as response:
        return json.load(response)


class Chrome:
    """A headless Chrome with a throwaway profile."""

    def __init__(self, binary: str | None = None) -> None:
        self.binary = binary or find_chrome()
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}

    async def __aenter__(self) -> Self:
        # Chrome may still be writing to its profile when it is removed.
        self._profile = tempfile.TemporaryDirectory(
            prefix="bench-chrome-", ignore_cleanup_errors=True
        )
        port = common.free_port()
        self._process = await asyncio.create_subprocess_exec(
            self.binary,
            "--headless=new",
            "--disable-gpu",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-component-update",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={self._profile.name}",
            f"--remote-debugging-port={port}",
            "--window-size=1280,800",
            "about:blank",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self._socket = await websockets.connect(
            await self._debugger_url(port), max_size=None
        )
        self._reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self._reader.cancel()
        await self._socket.close()
        self._process.terminate()
        await self._process.wait()
        self._profile.cleanup()

    async def _debugger_url(self, port: int) -> str:
        url = f"http://127.0.0.1:{port}/json/version"
        deadline = time.monotonic() + 30
        while True:
            try:
                return (await asyncio.to_thread(_read_json, url))[
                    "webSocketDebuggerUrl"
                ]
            except OSError:
                if time.monotonic() > deadline:
                    raise RuntimeError("Chrome did not start") from None
                await asyncio.sleep(0.05)

    async def _read(self) -> None:
        async for raw in self._socket:
            message = json.loads(raw)
            future = self._pending.pop(message.get("id"), None)
            if future is None or future.done():
                continue  # An event, which the benchmarks do not use.
            if "error" in message:
                future.set_exception(RuntimeError(message["error"]))
            else:
                future.set_result(message.get("result", {}))

    async def call(self, method: str, session: str | None = None, **params: Any):
        message_id = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._pending[message_id] = future
        message = {"id": message_id, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        await self._socket.send(json.dumps(message))
        return await future

    async def load(self, url: str, *, clear_cache: bool, timeout: float = 60) -> dict:
        """Opens `url` in a new tab and returns its timings, in milliseconds."""
        target = (await self.call("Target.createTarget", url="about:blank"))["targetId"]
        try:
            attached = await self.call(
                "Target.attachToTarget", targetId=target, flatten=True
            )
            session = attached["sessionId"]
            # Scripts added for new documents only apply with Page enabled.
            await self.call("Page.enable", session)
            await self.call("Network.enable", session)
            if clear_cache:
                await self.call("Network.clearBrowserCache", session)
            await self.call(
                "Page.addScriptToEvaluateOnNewDocument", session, source=READY_PROBE
            )
            await self.call("Page.navigate", session, url=url)
            deadline = time.monotonic() + timeout
            while True:
                result = await self.call(
                    "Runtime.evaluate", session, expression=TIMINGS, returnByValue=True
                )
                timings = result["result"].get("value")
                # The first paint can be recorded just after the app is displayed.
                if timings and None not in timings.values():
                    return timings
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{url} was not displayed within {timeout} s")
                await asyncio.sleep(0.02)
        finally:
            await self.call("Target.closeTarget", targetId=target)
