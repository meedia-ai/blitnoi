# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""PDF and PNG exports of an app page, a Blitnoï extension
(docs/specs/speci_issue_11832.md): the snapshot of 611, loaded into a
headless Chromium that Playwright drives, then printed or captured.

The browser gets the snapshot's files from memory, by request
interception, at an origin that resolves nowhere: no port is opened and
nothing is written. One browser serves the process: it starts with the
first render, on a thread of its own that runs Playwright's asyncio API,
and stops after five minutes without one. Each render has its own context,
which keeps no cookies and no storage.

Nothing here edits the page Streamlit renders: the readiness check reads
attributes, and the only addition is a print stylesheet in the snapshot's
own copy of `index.html` (C-3).
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import mimetypes
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from blitnoi.errors import StreamlitAPIException

FORMATS = ("pdf", "png")
LAYOUTS = ("report", "screen")
PAPERS = {
    "a4": "A4",
    "letter": "Letter",
    "legal": "Legal",
    "a3": "A3",
    "a5": "A5",
    "tabloid": "Tabloid",
}
# The origin the browser loads the snapshot from, which resolves nowhere.
ORIGIN = "http://snapshot.blitnoi.invalid"
# Streamlit's service, which a snapshot never calls (611, FR-12).
_STREAMLIT_SERVICE = "data.streamlit.io"
_IDLE_SECONDS = 300.0
_NETWORK_QUIET = 0.5
INSTALL = 'pip install "blitnoi[pdf]" && playwright install chromium'
# The tallest PNG, in device pixels. Chromium captured 160,000 in a test;
# this bounds the memory of one capture (2560 pixels wide: 670 MB) and stays
# within what image tools commonly open.
MAX_IMAGE_HEIGHT = 65535

# Page breaks (FR-6): elements that fit on a sheet stay whole, a heading
# stays with what follows, and an expander's header with its content. The
# selectors name only data-testid attributes, which a test finds in the
# pinned bundle (policy, Tier 1).
PRINT_STYLE = """<style>
      @media print {
        [data-testid="stPlotlyChart"],
        [data-testid="stVegaLiteChart"],
        [data-testid="stDeckGlJsonChart"],
        [data-testid="stGraphVizChart"],
        [data-testid="stImage"],
        [data-testid="stMetric"],
        [data-testid="stAlertContainer"],
        [data-testid="stCode"],
        [data-testid="stHorizontalBlock"] {
          break-inside: avoid;
        }
        [data-testid="stElementContainer"]:has([data-testid="stHeading"]) {
          break-after: avoid;
        }
        [data-testid="stExpanderDetails"] {
          break-before: avoid;
        }
        /* Each page of the app on new sheets, when a PDF holds several. */
        [data-testid="stLayoutWrapper"]:has(> [class*="st-key-blitnoipage"])
          ~ [data-testid="stLayoutWrapper"]:has(> [class*="st-key-blitnoipage"]) {
          break-before: page;
        }
        /* A table cannot split across sheets inline, or in a scrolling
           box. */
        [data-testid="stTable"],
        :has(> [data-testid="stTableStyledTable"]) {
          overflow: visible !important;
        }
        [data-testid="stTableStyledTable"] {
          display: table !important;
        }
        /* An expander's chevron, whose icon font's ligature would read as
           "keyboard_arrow_down" in the text; not the icons of its content,
           of its label, or of a status step. */
        [data-testid="stExpander"] [data-testid="stIconMaterial"]:not(
          [data-testid="stExpanderDetails"] *):not(
          [data-testid="stExpanderStepIcon"] *) {
          display: none !important;
        }
      }
    </style>"""
# The test IDs the stylesheet and the readiness check read (C-4).
TEST_IDS = tuple(
    sorted(
        set(re.findall(r'data-testid="(\w+)"', PRINT_STYLE))
        | {
            "stApp",
            "stMain",
            "stSkeleton",
            "stSkeletonElement",
            "stPlotlyChart",
            "stVegaLiteChart",
        }
    )
)
APP_ATTRIBUTES = ("data-test-connection-state", "data-test-script-state")

# What the page still waits for, as a list of reasons; empty once ready
# (FR-10). It reads the page and changes nothing.
_PENDING = """() => {
  const pending = [];
  const app = document.querySelector('[data-testid="stApp"]');
  if (!app || app.getAttribute("data-test-connection-state") !== "STATIC_CONNECTED"
      || app.getAttribute("data-test-script-state") !== "notRunning") {
    return ["the frontend to apply the page's messages"];
  }
  const skeletons = document.querySelectorAll(
    '[data-testid="stSkeleton"], [data-testid="stSkeletonElement"]').length;
  if (skeletons) pending.push(skeletons + " element(s) still loading");
  const images = {};
  for (const image of document.images) {
    if (!image.complete) {
      let host = "the page";
      try { host = new URL(image.src).host || host; } catch (error) {}
      images[host] = (images[host] || 0) + 1;
    }
  }
  for (const host in images) pending.push(images[host] + " image(s) from " + host);
  const plotly = [...document.querySelectorAll('[data-testid="stPlotlyChart"]')]
    .filter((chart) => !chart.querySelector(".main-svg")).length;
  if (plotly) pending.push(plotly + " Plotly chart(s)");
  const vega = [...document.querySelectorAll('[data-testid="stVegaLiteChart"]')]
    .filter((chart) => !chart.querySelector("svg, canvas")).length;
  if (vega) pending.push(vega + " Vega-Lite chart(s)");
  if (document.fonts.status !== "loaded") pending.push("the fonts");
  return pending;
}"""
# The height of the page's content, which scrolls in the main area.
_HEIGHT = """() => {
  const main = document.querySelector('[data-testid="stMain"]');
  return Math.max(document.documentElement.scrollHeight, main ? main.scrollHeight : 0);
}"""
_FOOTER = (
    '<div style="font-size:8pt;color:#6b6b73;width:100%;margin:0 10mm;'
    'display:flex;justify-content:space-between;font-family:sans-serif">'
    '<span class="title"></span>'
    '<span><span class="pageNumber"></span> / <span class="totalPages"></span></span>'
    "</div>"
)
_MARGINS = {"top": "12mm", "bottom": "16mm", "left": "10mm", "right": "10mm"}


@dataclass(frozen=True)
class RenderOptions:
    """How a page is laid out and rendered (FR-3)."""

    layout: str = "report"
    max_rows: int = 10_000
    paper: str = "a4"
    landscape: bool = False
    footer: bool = True
    width: int = 1280
    pixel_ratio: float = 2.0
    render_timeout: float = 60.0


DEFAULTS = RenderOptions()
# The formats each option applies to.
_APPLIES = {
    "layout": FORMATS,
    "max_rows": FORMATS,
    "paper": ("pdf",),
    "landscape": ("pdf",),
    "footer": ("pdf",),
    "width": ("png",),
    "pixel_ratio": ("png",),
    "render_timeout": FORMATS,
}


def _name(option: str, flags: bool) -> str:
    if not flags:
        return f"`{option}`"
    if option == "footer":
        return "--no-footer"
    return "--" + option.replace("_", "-")


def options(
    format: str,  # noqa: A002
    given: Mapping[str, Any],
    *,
    flags: bool = False,
) -> RenderOptions | None:
    """The render options of an export in `format`, from those `given`,
    whose None stands for the default; None for a format that is not
    rendered. `flags` names the options as the command line does."""
    given = {name: value for name, value in given.items() if value is not None}
    for name in given:
        applies = _APPLIES[name]
        if format not in applies:
            formats = " and ".join(applies)
            plural = "s" if len(applies) > 1 else ""
            raise StreamlitAPIException(
                f"{_name(name, flags)} applies to the {formats} format{plural} only.",
                error_id="export-option-format",
            )
    if format not in FORMATS:
        return None
    values: dict[str, Any] = {**DEFAULTS.__dict__, **given}
    if "max_rows" in given and values["layout"] != "report":
        raise StreamlitAPIException(
            f"{_name('max_rows', flags)} applies to the report layout only.",
            error_id="export-option-format",
        )
    for name, allowed in (("layout", LAYOUTS), ("paper", tuple(PAPERS))):
        value = values[name]
        if isinstance(value, str):
            value = values[name] = value.lower()
        if value not in allowed:
            listed = ", ".join(repr(item) for item in allowed)
            raise StreamlitAPIException(
                f"{_name(name, flags)} must be one of {listed}, not {value!r}.",
                error_id="export-invalid-option",
            )
    for name, low in (
        ("max_rows", 0),
        ("width", 1),
        ("pixel_ratio", None),
        ("render_timeout", None),
    ):
        value = values[name]
        valid = (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and (value >= low if low is not None else value > 0)
        )
        if name in {"max_rows", "width"}:
            valid = valid and float(value).is_integer()
        if not valid:
            what = (
                "a positive number"
                if low is None
                else (
                    "a whole number, 0 or more"
                    if low == 0
                    else "a positive whole number"
                )
            )
            raise StreamlitAPIException(
                f"{_name(name, flags)} must be {what}, not {value!r}.",
                error_id="export-invalid-option",
            )
    values["max_rows"] = int(values["max_rows"])
    values["width"] = int(values["width"])
    values["landscape"] = bool(values["landscape"])
    values["footer"] = bool(values["footer"])
    return RenderOptions(**values)


@dataclass
class Rendered:
    """A rendered page: the file's bytes, and its sheets or pixels."""

    data: bytes
    pages: int | None = None
    pixels: tuple[int, int] | None = None


def page_count(pdf: bytes) -> int:
    """The sheets of a PDF: the `/Count` of its page tree's root, the
    largest of its `/Pages` dictionaries; the outline's are not pages."""
    counts = [
        int(count)
        for tree in re.findall(rb"<<[^<>]*/Type\s*/Pages\b[^<>]*>>", pdf)
        for count in re.findall(rb"/Count\s+(\d+)", tree)
    ]
    return max(counts, default=0)


def png_size(png: bytes) -> tuple[int, int]:
    return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")


def with_print_style(index: bytes) -> bytes:
    """The snapshot's `index.html` with the stylesheet of FR-6."""
    return index.replace(b"</head>", PRINT_STYLE.encode() + b"\n  </head>", 1)


def _no_renderer(detail: str = "") -> StreamlitAPIException:
    return StreamlitAPIException(
        f"The pdf and png formats need a browser{detail}: {INSTALL}",
        error_id="export-no-renderer",
    )


class _Renderer:
    """The process's browser, on a thread of its own."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._playwright: Any = None
        self._browser: Any = None
        self._browser_key: str | None = None
        self._semaphore: asyncio.Semaphore | None = None
        # Renders that start together launch one browser.
        self._launching: asyncio.Lock | None = None
        self._slots = 0
        self._active = 0
        self._last_used = 0.0
        # The task that closes an idle browser: the loop keeps only a weak
        # reference to it.
        self._idle_close: asyncio.Task[None] | None = None

    def _start(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                ready = threading.Event()

                def run() -> None:
                    asyncio.set_event_loop(loop)
                    loop.call_soon(ready.set)
                    loop.run_forever()

                self._thread = threading.Thread(
                    target=run, name="blitnoi-render", daemon=True
                )
                self._thread.start()
                ready.wait()
                self._loop = loop
            return self._loop

    def render(
        self,
        entries: Mapping[str, bytes | Path],
        format: str,  # noqa: A002
        options: RenderOptions,
        *,
        remote: bool,
        browser: str,
        sandbox: bool,
        slots: int,
    ) -> Rendered:
        try:
            import playwright.async_api  # noqa: F401, PLC0415
        except ModuleNotFoundError as error:
            raise _no_renderer() from error
        loop = self._start()
        future = asyncio.run_coroutine_threadsafe(
            self._render(entries, format, options, remote, browser, sandbox, slots),
            loop,
        )
        return future.result()

    async def _launch(self, browser: str, sandbox: bool) -> Any:
        if self._launching is None:
            self._launching = asyncio.Lock()
        async with self._launching:
            return await self._launch_once(browser, sandbox)

    async def _launch_once(self, browser: str, sandbox: bool) -> Any:
        from playwright.async_api import Error, async_playwright  # noqa: PLC0415

        key = f"{browser}\0{sandbox}"
        if (
            self._browser is not None
            and self._browser_key == key
            and self._browser.is_connected()
        ):
            return self._browser
        await self._close()
        self._playwright = await async_playwright().start()
        arguments: dict[str, Any] = {"chromium_sandbox": sandbox}
        if browser in {"chrome", "msedge"}:
            arguments["channel"] = browser
        elif browser != "chromium":
            arguments["executable_path"] = browser
        try:
            self._browser = await self._playwright.chromium.launch(**arguments)
        except Error as error:
            await self._close()
            message = str(error).strip().splitlines()[0] if str(error).strip() else ""
            lowered = str(error).lower()
            if "executable doesn't exist" in lowered or "is not found" in lowered:
                raise _no_renderer(f" ({browser} is not installed)") from None
            if "sandbox" in lowered and sandbox:
                raise StreamlitAPIException(
                    "The browser failed to start: this system gives it no "
                    "sandbox. Allow unprivileged user namespaces, or set "
                    "browserSandbox = false in the [blitnoi.export] table of "
                    ".streamlit/config.toml.",
                    error_id="export-renderer-failed",
                ) from None
            raise StreamlitAPIException(
                f"The browser failed to start: {message.rstrip('.')}.",
                error_id="export-renderer-failed",
            ) from None
        self._browser_key = key
        return self._browser

    async def _close(self) -> None:
        browser, playwright = self._browser, self._playwright
        self._browser = self._playwright = self._browser_key = None
        try:
            if browser is not None:
                await browser.close()
        except Exception:  # noqa: BLE001, S110 (a browser already gone)
            pass
        try:
            if playwright is not None:
                await playwright.stop()
        except Exception:  # noqa: BLE001, S110
            pass

    def _schedule_idle_stop(self) -> None:
        assert self._loop is not None  # noqa: S101 (called on the loop)

        def stop_if_idle() -> None:
            if (
                self._active == 0
                and time.monotonic() - self._last_used >= _IDLE_SECONDS
            ):
                self._idle_close = asyncio.ensure_future(self._close())

        self._loop.call_later(_IDLE_SECONDS + 1, stop_if_idle)

    async def _render(
        self,
        entries: Mapping[str, bytes | Path],
        format: str,  # noqa: A002
        options: RenderOptions,
        remote: bool,
        browser: str,
        sandbox: bool,
        slots: int,
    ) -> Rendered:
        if self._semaphore is None or self._slots != slots:
            self._semaphore = asyncio.Semaphore(max(slots, 1))
            self._slots = slots
        semaphore = self._semaphore
        deadline = time.monotonic() + options.render_timeout
        waiting = ["a free renderer"]
        self._active += 1

        async def rendered() -> Rendered:
            async with semaphore:
                waiting[:] = ["the browser to start"]
                launched = await self._launch(browser, sandbox)
                return await self._page(
                    launched, entries, format, options, remote, deadline, waiting
                )

        try:
            return await asyncio.wait_for(rendered(), options.render_timeout)
        # Two classes before Python 3.11, one since.
        # pylint: disable-next=overlapping-except
        except TimeoutError:
            raise StreamlitAPIException(
                f"The page was not ready after {options.render_timeout:g} seconds; "
                f"waiting for: {', '.join(waiting) or 'the network'}.",
                error_id="export-render-timeout",
            ) from None
        finally:
            self._active -= 1
            self._last_used = time.monotonic()
            self._schedule_idle_stop()

    async def _page(  # noqa: PLR0913
        self,
        browser: Any,
        entries: Mapping[str, bytes | Path],
        format: str,  # noqa: A002
        options: RenderOptions,
        remote: bool,
        deadline: float,
        waiting: list[str],
    ) -> Rendered:
        png = format == "png"
        context = await browser.new_context(
            viewport={"width": options.width if png else 1280, "height": 900},
            device_scale_factor=options.pixel_ratio if png else 1,
            locale="en-US",
            service_workers="block",
            accept_downloads=False,
        )
        in_flight: dict[Any, str] = {}
        last_activity = [time.monotonic()]

        async def route(request_route: Any) -> None:
            from playwright.async_api import Error  # noqa: PLC0415

            url = request_route.request.url
            parts = urlsplit(url)
            try:
                if f"{parts.scheme}://{parts.netloc}" == ORIGIN:
                    name = unquote(parts.path).lstrip("/") or "index.html"
                    content = entries.get(name)
                    if content is None:
                        await request_route.fulfill(status=404, body=b"")
                        return
                    body = (
                        content.read_bytes() if isinstance(content, Path) else content
                    )
                    kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
                    await request_route.fulfill(
                        status=200, body=body, headers={"Content-Type": kind}
                    )
                elif remote and parts.hostname != _STREAMLIT_SERVICE:
                    # Fetched by Playwright and handed over: Chromium would
                    # refuse a page of an origin it deems public the
                    # intranet's content, which a viewer on the intranet
                    # sees.
                    remaining = max(deadline - time.monotonic(), 0.1)
                    try:
                        response = await request_route.fetch(
                            timeout=remaining * 1000, max_redirects=10
                        )
                    except Error:
                        await request_route.abort("failed")
                        return
                    await request_route.fulfill(response=response)
                else:
                    await request_route.abort("blockedbyclient")
            except Error:
                # The context closed while the request waited.
                pass

        def started(request: Any) -> None:
            in_flight[request] = urlsplit(request.url).hostname or "the page"
            last_activity[0] = time.monotonic()

        def ended(request: Any) -> None:
            in_flight.pop(request, None)
            last_activity[0] = time.monotonic()

        try:
            await context.route("**/*", route)
            page = await context.new_page()
            page.on("request", started)
            page.on("requestfinished", ended)
            page.on("requestfailed", ended)
            await page.goto(f"{ORIGIN}/index.html", wait_until="domcontentloaded")
            heights: list[int] = []
            while True:
                pending = await page.evaluate(_PENDING)
                # A chart that is still sizing itself moves what follows.
                heights = [*heights[-1:], await page.evaluate(_HEIGHT)]
                if not pending and (len(heights) < 2 or heights[0] != heights[1]):
                    pending = ["the page's layout to settle"]
                remote_hosts = sorted(
                    {
                        host
                        for host in in_flight.values()
                        if host != "snapshot.blitnoi.invalid"
                    }
                )
                if remote_hosts and not pending:
                    pending = [f"requests to {', '.join(remote_hosts)}"]
                waiting[:] = pending
                quiet = (
                    not in_flight
                    and time.monotonic() - last_activity[0] >= _NETWORK_QUIET
                )
                if not pending and quiet:
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError
                await asyncio.sleep(0.1)
            if png:
                await page.emulate_media(media="print")
                height = await page.evaluate("document.documentElement.scrollHeight")
                pixels = round(height * options.pixel_ratio)
                if pixels > MAX_IMAGE_HEIGHT:
                    raise StreamlitAPIException(
                        f"The page is {pixels:,} pixels tall, more than the "
                        f"{MAX_IMAGE_HEIGHT:,} a PNG export holds: lower pixel_ratio, "
                        "or use the pdf format.",
                        error_id="export-image-too-tall",
                    )
                data = await page.screenshot(full_page=True, type="png")
                return Rendered(data, pixels=png_size(data))
            data = await page.pdf(
                format=PAPERS[options.paper],
                landscape=options.landscape,
                print_background=True,
                tagged=True,
                outline=True,
                display_header_footer=options.footer,
                header_template="<span></span>",
                footer_template=_FOOTER if options.footer else "<span></span>",
                margin=_MARGINS,
            )
            return Rendered(data, pages=page_count(data))
        finally:
            await context.close()

    def shutdown(self) -> None:
        with self._lock:
            loop = self._loop
        if loop is None or not loop.is_running():
            return
        with contextlib.suppress(Exception):  # Leaving anyway.
            asyncio.run_coroutine_threadsafe(self._close(), loop).result(timeout=10)


_RENDERER = _Renderer()
atexit.register(_RENDERER.shutdown)


def render(
    entries: Mapping[str, bytes | Path],
    format: str,  # noqa: A002
    options: RenderOptions,
    *,
    remote: bool,
) -> Rendered:
    """The snapshot whose files are `entries`, printed (pdf) or captured
    (png); `remote` lets the browser fetch what is outside the snapshot."""
    from blitnoi import _config  # noqa: PLC0415

    entries = dict(entries)
    entries["index.html"] = with_print_style(_as_bytes(entries["index.html"]))
    return _RENDERER.render(
        entries,
        format,
        options,
        remote=remote,
        browser=str(_config.get_option("blitnoi.export.browser") or "chromium"),
        sandbox=bool(_config.get_option("blitnoi.export.browserSandbox")),
        slots=int(_config.get_option("blitnoi.export.maxRenders") or 1),
    )


def _as_bytes(content: bytes | Path) -> bytes:
    return content.read_bytes() if isinstance(content, Path) else content


def shutdown() -> None:
    """Stops the browser, if one runs."""
    _RENDERER.shutdown()
