# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Real apps at a person's pace: apps that others wrote, run unchanged.

The apps of bench/corpus.toml are Streamlit's own reference apps and
templates, fetched at a commit by `scripts/fetch-corpus.py --manifest
bench/corpus.toml`. Each runs from its own directory, from the same files
for every framework: `blitnoi run` gives the app Blitnoï where it imports
`streamlit`, and no line of it changes.

One simulated user per framework opens the app and uses it as a person
would. At each step it changes a widget the page shows, picked at random,
with a valid new value, or goes to another page of the app; then it waits
(--think) before the next. Every framework gets the same user: the same
seed makes the same choices as long as the pages are the same, which the
benchmark checks at every step, by the action the user took and by the
elements of the page it got. Steps where the frameworks parted, or where
a page showed an exception, are counted and left out of the comparison.

The servers of all the frameworks run at once and take the steps in turn,
in an order that rotates, so that each sees the machine in the same state.
An interaction is timed from its request until the run it starts has
finished, through the reruns the app asks for itself (`st.rerun`). The
server's CPU time is read over the measured steps, think time included.

Streamlit is measured twice: as it ships, and with TCP_NODELAY on
(`streamlit-nodelay`, bench/controls/nodelay), a control that sets aside
the 40 ms that Streamlit loses to Nagle's algorithm when a request
follows an answer closely. Blitnoï is compared with both: the second
ratio is the one a fix of that defect upstream would leave.

Each user speaks the protocol of its framework's frontend, as the browser
does. On Streamlit's protocol it keeps the messages the server marks
cacheable and names them in each request, so that the server only refers
to those it would send again. On Blitnoï's session protocol
(docs/session-protocol.md), which sends what a run changed instead of the
page, it keeps the page as the protocol replicates it, acknowledges every
update and fetches over HTTP the payloads the page references, once each.

Every step also counts the bytes it received and sent: the WebSocket
frames, and the HTTP exchanges of the payloads with their headers. Neither
server compresses for a browser on its own machine, so these are the
messages' own bytes; over a network Blitnoï compresses them by default and
Streamlit does not, which --network shows.

Then each server, alone, takes a crowd: sessions that each open the app
and take a few steps, and stay open. Its anonymous memory is read once the
app is loaded, with --memory-sessions sessions open, with twice and with
four times as many: the slope from the first level to the last is what a
session costs (bench/bench_app_memory.py). The slope of each stretch comes
with it: two servers whose stretches overlap are not told apart. A small
crowd measures the allocators, not the sessions: under some eighty
sessions the slope of one server went from 200 KiB to a negative figure.

With --network, as 50:20:5 for 50 ms of round trip at 20 Mbit/s down and
5 up, the servers are reached through a network that bench/shape.sh slows
down, and each framework behaves as it does for a browser on another
machine: the user offers the compression a browser offers, which Blitnoï
takes by default and Streamlit does not, and shows the hop of a proxy
(FAR), without which Blitnoï would send the session protocol's payloads
uncompressed, as to a browser on its own machine. The bytes are then those the
network carried, read from its queues, headers of every layer included.

    python bench/bench_apps.py
    python bench/bench_apps.py --apps demos/bi-dashboard --rounds 1
    python bench/bench_apps.py --network 50:20:5 --memory-sessions 0
    python bench/bench_apps.py --apps support-tickets-template --rows 1000 10000

With --rows, an app of the corpus that makes its own dataset also runs as
copies that make that many rows (`grow` in bench/corpus.toml): the measure
of large data, as a ratio at each size.
    python bench/bench_apps.py --server-cpus 16,17 --cpu-mhz 2000
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import itertools
import math
import os
import random
import sys
import time
import tomllib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import bench_app_memory
import common
import protocol
import shaping
import websockets
from streamlit.proto.Element_pb2 import Element
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
from streamlit.proto.Navigation_pb2 import Navigation
from streamlit.proto.WidgetStates_pb2 import WidgetState

from blitnoi.proto import Session_pb2 as session

MANIFEST = common.BENCH_DIR / "corpus.toml"
CORPUS_DIR = common.BENCH_DIR / "corpus"
FETCH = "scripts/fetch-corpus.py --manifest bench/corpus.toml"
# What a browser on another machine shows the server when it reaches it at
# bench/shape.sh's loopback address: a hop, as through the proxy most
# deployments have. Without it Blitnoï takes the browser for one on its own
# machine and sends the session protocol's payloads uncompressed, which a
# far browser never gets (session_payload.rs, `is_local`); the WebSocket
# option of as_for_a_far_browser does not reach them.
FAR = {"Via": "1.1 bench-network"}

# Elements that stand for content to come, which a framework may show or
# not while the content is on its way, and toasts, which are events: the
# browser shows one for a few seconds whatever the runs that follow, and
# the session protocol keeps its node where Streamlit's sends it once.
# None is part of what a page shows.
PLACEHOLDERS = {"empty", "skeleton", "toast"}
# How often the user goes to another page of a multipage app.
NAVIGATION_SHARE = 0.15
RESAMPLES = 2000
# Sessions that join a crowd at once, and how long the server is left to
# settle before its memory is read: Blitnoï compresses its bundle as it
# starts, then gives the encoders' memory back.
CROWD_CONCURRENCY = 6
SETTLE_SECONDS = 6.0


@dataclass(frozen=True)
class App:
    """An app of the corpus: demos/bi-dashboard, and its entry script."""

    name: str
    script: Path
    source: str


def grown(script: str, grow: dict, rows: int) -> str:
    """`script` making `rows` rows where it made `grow["rows"]`, by the
    replacements of `grow`, each of which has to be found."""
    for old, new in grow["replace"]:
        if old not in script:
            raise SystemExit(f"Nothing to replace in the app: {old!r}")
        script = script.replace(old, new.format(rows=rows))
    return script


def corpus(names: list[str] | None, rows: list[int] | None = None) -> list[App]:
    """The apps of bench/corpus.toml, or those of them named `names`. With
    `rows`, each app that makes its own dataset also comes as copies that
    make that many rows, named as support-tickets-template@10000 and
    written next to its script."""
    apps, grows = [], {}
    for repo in tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["repo"]:
        for path in repo["apps"]:
            script = CORPUS_DIR / repo["name"] / path
            name = repo["name"]
            if len(repo["apps"]) > 1:
                name += f"/{Path(path).parent.name}"
            apps.append(App(name, script, f"{repo['url']} at {repo['commit'][:12]}"))
            if "grow" in repo:
                grows[name] = repo["grow"]
    unknown = set(names or ()) - {app.name for app in apps}
    if unknown:
        known = ", ".join(app.name for app in apps)
        raise SystemExit(f"Not in {MANIFEST.name}: {', '.join(unknown)}; has {known}")
    apps = [app for app in apps if not names or app.name in names]
    missing = [app.name for app in apps if not app.script.is_file()]
    if missing:
        raise SystemExit(f"Not fetched: {', '.join(missing)}; run {FETCH}")
    if rows and not any(app.name in grows for app in apps):
        raise SystemExit(f"--rows: none of these apps grows; {', '.join(grows)} do")
    sized = []
    for app in apps:
        sized.append(app)
        grow = grows.get(app.name)
        for count in rows if grow and rows else ():
            copy = app.script.with_name(f"{app.script.stem}.rows-{count}.py")
            copy.write_text(
                grown(app.script.read_text(encoding="utf-8"), grow, count),
                encoding="utf-8",
            )
            source = f"{app.source}, its {grow['rows']:,} rows grown to {count:,}"
            sized.append(App(f"{app.name}@{count}", copy, source))
    return sized


def _label(widget: protocol.Widget) -> str:
    element = widget.element
    return getattr(element, "label", "") or getattr(element, "placeholder", "")


def _canonical(widget: protocol.Widget) -> tuple:
    """What orders the widgets of a page the same way on every framework,
    whatever the order their elements arrived in: parallel fragments send
    theirs as they finish."""
    options = getattr(widget.element, "options", ())
    return widget.kind, _label(widget), str(list(options))[:200], widget.form_id != ""


def _value(state: WidgetState) -> str:
    which = state.WhichOneof("value")
    text = " ".join(str(getattr(state, which)).split())
    return text if len(text) <= 60 else text[:57] + "..."


def _signature(kinds) -> dict[str, int]:
    """How many elements of each kind a page shows, placeholders aside."""
    counts = Counter(kind for kind in kinds if kind not in PLACEHOLDERS)
    return dict(sorted(counts.items()))


class Page:
    """The elements a run of Streamlit's protocol left on the page: the
    last at each place, as the browser keeps them."""

    def __init__(self) -> None:
        self.elements: dict[tuple[int, ...], Element] = {}

    def apply(self, message: ForwardMsg) -> None:
        path = tuple(message.metadata.delta_path)
        change = message.delta.WhichOneof("type")
        if change == "add_block":
            # A container put there again starts empty.
            for inside in [p for p in self.elements if p[: len(path)] == path]:
                del self.elements[inside]
        elif change == "new_element":
            self.elements[path] = message.delta.new_element

    def shown(self) -> list[Element]:
        return [self.elements[path] for path in sorted(self.elements)]

    def signature(self) -> dict[str, int]:
        return _signature(e.WhichOneof("type") for e in self.elements.values())


class Tree:
    """The page as the session protocol replicates it: nodes by key, which
    updates insert, replace, move and remove. The server removes what a
    finished run no longer shows, and every node under a removed block."""

    def __init__(self, whole: dict[str, Element] | None = None) -> None:
        # By key: where the node is, and its element, or the hash of one
        # sent whole as a payload, which `whole` has once it is fetched.
        self.nodes: dict[int, tuple[tuple[int, ...], Element | str | None]] = {}
        self.whole = {} if whole is None else whole

    def put(self, node) -> None:
        content = node.content
        element: Element | str | None = None
        if content.kind == session.Content.ELEMENT:
            if content.data:
                element = Element.FromString(content.data)
            else:
                # A large element goes whole, by reference, with no path.
                element = next(
                    (r.hash for r in content.payloads if not r.field_path), None
                )
        self.nodes[node.key] = (tuple(node.path), element)

    def _elements(self) -> list[Element]:
        """The elements of the page, in its order."""
        found = []
        for _, element in sorted(self.nodes.values(), key=lambda node: node[0]):
            resolved = self.whole.get(element) if isinstance(element, str) else element
            if resolved is not None:
                found.append(resolved)
        return found

    def apply(self, operation) -> None:
        change = operation.WhichOneof("change")
        if change in {"insert", "replace"}:
            self.put(getattr(operation, change))
        elif change == "remove":
            for key in operation.remove.keys:
                self.nodes.pop(key, None)
        elif change == "relocate" and operation.relocate.key in self.nodes:
            _, element = self.nodes[operation.relocate.key]
            self.nodes[operation.relocate.key] = (
                tuple(operation.relocate.path),
                element,
            )

    def shown(self) -> list[Element]:
        return self._elements()

    def signature(self) -> dict[str, int]:
        return _signature(e.WhichOneof("type") for e in self._elements())


def _frame(length: int, masked: bool) -> int:
    """The bytes of a WebSocket frame carrying `length` bytes (RFC 6455):
    the browser masks its own."""
    header = 2 if length < 126 else 4 if length < 65536 else 10
    return header + (4 if masked else 0) + length


def _http(response) -> tuple[int, int]:
    """The bytes an HTTP exchange took, down and up: the body as it came,
    and the headers of both sides as HTTP/1.1 writes them."""

    def head(headers, line: int) -> int:
        return line + sum(len(k) + len(v) + 4 for k, v in headers.raw) + 2

    request = response.request
    target = request.url.raw_path
    down = head(response.headers, len("HTTP/1.1 200 OK\r\n"))
    up = head(request.headers, len(request.method) + len(target) + 12)
    return down + response.num_bytes_downloaded, up


class Counted:
    """A socket that counts the bytes of the frames it passes. Neither
    server compresses them for a browser on its own machine, so they are
    the messages' own bytes."""

    def __init__(self, socket: websockets.ClientConnection) -> None:
        self.socket = socket
        self.down = self.up = 0

    async def recv(self) -> bytes:
        data = await self.socket.recv()
        self.down += _frame(len(data), masked=False)
        return data

    async def send(self, data: bytes) -> None:
        self.up += _frame(len(data), masked=True)
        await self.socket.send(data)

    async def close(self) -> None:
        await self.socket.close()


class Cache:
    """The browser's cache of Streamlit's protocol, as its frontend keeps
    it (ForwardMessageCache.ts): the messages the server marks cacheable
    stay, each run names their hashes, the server refers to those it
    would send again, and a message no run has used for `max_age` runs
    goes."""

    def __init__(self) -> None:
        self.messages: dict[str, tuple[ForwardMsg, int]] = {}
        self.runs = 0
        self.max_age = 2

    def hashes(self) -> list[str]:
        return list(self.messages)

    def resolve(self, message: ForwardMsg) -> ForwardMsg:
        """`message`, or the cached one it refers to, at its place."""
        if message.WhichOneof("type") != "ref_hash":
            if message.metadata.cacheable and message.hash:
                self.messages[message.hash] = (message, self.runs)
            return message
        cached, _ = self.messages[message.ref_hash]
        self.messages[message.ref_hash] = (cached, self.runs)
        resolved = ForwardMsg()
        resolved.CopyFrom(cached)
        resolved.metadata.CopyFrom(message.metadata)
        return resolved

    def finished(self) -> None:
        """A run ended: what it did not use ages."""
        self.runs += 1
        self.messages = {
            h: (m, used)
            for h, (m, used) in self.messages.items()
            if self.runs - used <= self.max_age
        }


def _pages(navigation) -> tuple[dict[str, str], str]:
    """The pages of a multipage app, by the path of each, and the path of
    the one shown: each framework names its pages with hashes of its own."""
    pages = {
        page.url_pathname or page.page_name: page.page_script_hash
        for page in navigation.app_pages
        if not page.is_hidden
    }
    current = navigation.page_script_hash
    return pages, next((path for path, h in pages.items() if h == current), "")


class Fetched(protocol.Payloads):
    """The payloads a page references, whose bytes count with what the
    browser received, and the elements among them that came whole."""

    def __init__(self, base_url: str, counter: Counted) -> None:
        super().__init__(base_url)
        self.counter = counter
        self.elements: dict[str, Element] = {}
        # What the browser adds to every request, the session's credentials
        # aside: FAR for one on another machine.
        self.extra: dict[str, str] = {}

    async def fetch(self, client, references) -> None:
        for reference in references:
            body = self.bodies.get(reference.hash)
            if body is not None and not reference.field_path:
                self.elements[reference.hash] = Element.FromString(body)
        fresh = self.new(references)
        responses = await asyncio.gather(
            *(client.get(self.url(r), headers=self.headers | self.extra) for r in fresh)
        )
        for reference, response in zip(fresh, responses, strict=True):
            self.check(response)
            down, up = _http(response)
            self.counter.down += down
            self.counter.up += up
            if not reference.field_path:
                self.elements[reference.hash] = Element.FromString(response.content)


class StreamlitWire:
    """The browser's side of Streamlit's protocol, its cache of messages
    included."""

    def __init__(self, socket: Counted, url: str) -> None:
        self.socket = socket
        self.cache = Cache()
        self.pages: dict[str, str] = {}
        self.current = ""

    async def hello(self, timeout: float) -> None:
        """Nothing: the protocol starts with the first run."""

    async def run(self, states: list[WidgetState], page_hash: str, timeout: float):
        """Asks for a run and waits until the page is at rest: past the
        reruns the app itself asks for. Returns the page."""
        page = Page()
        request = protocol.rerun_request(states, page_hash, self.cache.hashes())
        await self.socket.send(request)
        async with asyncio.timeout(timeout):
            while True:
                received = ForwardMsg.FromString(await self.socket.recv())
                message = self.cache.resolve(received)
                kind = message.WhichOneof("type")
                if kind == "new_session":
                    page = Page()  # A run starts, the app's own included.
                    age = message.new_session.config.max_cached_message_age
                    self.cache.max_age = age or self.cache.max_age
                elif kind == "navigation":
                    self.pages, self.current = _pages(message.navigation)
                elif kind == "delta":
                    page.apply(message)
                elif (
                    kind == "script_finished"
                    and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
                ):
                    self.cache.finished()
                    return page

    async def close(self) -> None:
        await self.socket.close()


class SessionWire(protocol.SessionTransport):
    """The browser's side of the session protocol, which keeps the page
    from one run to the next."""

    def __init__(self, socket: Counted, url: str) -> None:
        super().__init__(socket, url)  # type: ignore[arg-type]
        self.payloads = Fetched(url, socket)
        self.tree = Tree(self.payloads.elements)
        self.pages: dict[str, str] = {}
        self.current = ""
        self._status = ForwardMsg.FINISHED_SUCCESSFULLY

    def _apply(self, operation) -> None:
        self.tree.apply(operation)
        change = operation.WhichOneof("change")
        if change == "run_finished":
            self._status = operation.run_finished.status
        elif change == "metadata":
            self._metadata(operation.metadata)

    def _metadata(self, metadata) -> None:
        # Page-level messages keep the number of their field in ForwardMsg.
        if metadata.kind == ForwardMsg.NAVIGATION_FIELD_NUMBER:
            self.pages, self.current = _pages(Navigation.FromString(metadata.data))

    def handle(self, frame, elements: list | None) -> bool:
        kind = frame.WhichOneof("message")
        if kind == "update":
            for operation in frame.update.operations:
                self._apply(operation)
        elif kind == "effect":
            self._apply(frame.effect.operation)
        elif kind == "snapshot_chunk" and frame.snapshot_chunk.last and self.staging:
            # The whole page at once, when it is too large for updates.
            snapshot = session.Snapshot.FromString(
                b"".join([*self.staging.parts, frame.snapshot_chunk.data])
            )
            self.tree = Tree(self.payloads.elements)
            for node in snapshot.nodes:
                self.tree.put(node)
            for metadata in snapshot.metadata:
                self._metadata(metadata)
            self._status = snapshot.last_status
        finished = super().handle(frame, elements)
        # A run the app ended to start another: the page is not at rest.
        return finished and self._status != ForwardMsg.FINISHED_EARLY_FOR_RERUN

    # pylint: disable-next=arguments-differ
    async def run(  # type: ignore[override]
        self, states: list[WidgetState], page_hash: str, timeout: float
    ):
        await super().run(states, timeout, None, page_hash)
        return self.tree


@dataclass
class Step:
    """What a user did at a step, and what it got."""

    action: str
    seconds: float
    signature: dict[str, int]
    exceptions: int
    # The bytes of the messages received and sent, payloads included.
    down: int
    up: int


@dataclass
class Visitor:
    """One user of one server, speaking its protocol as the browser does,
    who chooses what to do next from what the page shows."""

    wire: StreamlitWire | SessionWire
    counter: Counted
    rng: random.Random
    timeout: float
    # The bytes received and sent so far: the socket's count by default,
    # the network's when it is shaped (shaping.wire_bytes).
    meter: Callable[[], tuple[int, int]] | None = None
    browser: protocol.Browser = field(init=False)
    # The page of a multipage app the user is on, by its path.
    page: str = ""
    first: Step | None = None

    def __post_init__(self) -> None:
        self.browser = protocol.Browser(self.rng)

    @classmethod
    async def open(
        cls,
        server: common.Server,
        seed: int,
        timeout: float,
        *,
        far: bool = False,
        meter: Callable[[], tuple[int, int]] | None = None,
    ) -> Visitor:
        """Opens the app as a browser does. `far`: from another machine,
        which offers the compression that servers leave out for a browser
        on their own. `meter`: what counts the bytes instead of the
        socket."""
        before = meter() if meter else None
        start = time.perf_counter()
        replicated = server.framework.protocol == "session"
        socket = await websockets.connect(
            server.stream_url,
            subprotocols=["blitnoi.session.v1" if replicated else "streamlit"],
            origin=server.url,
            max_size=None,
            open_timeout=timeout,
            ping_interval=None,
            # A browser always offers it; neither server takes it from a
            # browser on its own machine, which leaving it out stands for.
            compression="deflate" if far else None,
            additional_headers=FAR if far else None,
        )
        counter = Counted(socket)
        wire = (SessionWire if replicated else StreamlitWire)(counter, server.url)
        if far and isinstance(wire, SessionWire):
            wire.payloads.extra = FAR
        visitor = cls(wire, counter, random.Random(seed), timeout, meter)
        try:
            await wire.hello(timeout)
            visitor.first = await visitor.run([], "first visit")
        except BaseException:
            await wire.close()
            raise
        visitor.first.seconds = time.perf_counter() - start
        if before:
            # With the connection and its handshake, which the network saw.
            down, up = visitor.count()
            visitor.first.down, visitor.first.up = down - before[0], up - before[1]
        return visitor

    def count(self) -> tuple[int, int]:
        """The bytes received and sent so far."""
        return self.meter() if self.meter else (self.counter.down, self.counter.up)

    async def run(self, states: list[WidgetState], action: str) -> Step:
        down, up = self.count()
        start = time.perf_counter()
        page = await self.wire.run(
            states, self.wire.pages.get(self.page, ""), self.timeout
        )
        seconds = time.perf_counter() - start
        after = self.count()
        self.page = self.wire.current or self.page
        shown = page.shown()
        self.browser.showed(shown)
        self.browser.widgets.sort(key=_canonical)
        return Step(
            action,
            seconds,
            page.signature(),
            sum(e.WhichOneof("type") == "exception" for e in shown),
            after[0] - down,
            after[1] - up,
        )

    async def step(self) -> Step:
        """Does what a person might: another page now and then, or a new
        value for a widget of this one."""
        others = sorted(path for path in self.wire.pages if path != self.page)
        if others and self.rng.random() < NAVIGATION_SHARE:
            self.page = self.rng.choice(others)
            self.browser.kept.clear()
            return await self.run([], f"go to page /{self.page}")
        before = dict(self.browser.kept)
        states = self.browser.interaction()
        by_id = {widget.id: widget for widget in self.browser.widgets}
        changed = [s for s in states if before.get(s.id) != s]
        action = "; ".join(
            f"{by_id[s.id].kind} {_label(by_id[s.id])!r} = {_value(s)}"
            for s in changed
            if s.id in by_id
        )
        return await self.run(states, action or "rerun")

    async def close(self) -> None:
        await self.wire.close()


async def visit(
    servers: dict[str, common.Server], args: argparse.Namespace, seed: int
) -> dict:
    """One user per framework, taking the same steps in turn."""
    names = list(servers)
    visitors: dict[str, Visitor] = {}
    think = random.Random(seed)  # The same waits whatever the frameworks.
    far = args.network is not None
    try:
        for name in names:
            # One user acts at a time: what the network carries is its own.
            visitors[name] = await Visitor.open(
                servers[name],
                seed,
                args.timeout,
                far=far,
                meter=shaping.wire_bytes if far else None,
            )
        monitors = {name: common.monitor_of(servers[name]) for name in names}
        steps: list[dict[str, Step]] = []
        cpu_before: dict[str, float] = {}
        for index in range(args.warmup + args.interactions):
            if index == args.warmup:
                cpu_before = {n: monitors[n].cpu_seconds() for n in names}
            turn = index % len(names)
            row = {}
            for name in names[turn:] + names[:turn]:
                row[name] = await visitors[name].step()
                await asyncio.sleep(args.think * think.uniform(0.6, 1.4))
            steps.append(row)
        cpu = {n: monitors[n].cpu_seconds() - cpu_before[n] for n in names}
    finally:
        await asyncio.gather(
            *(visitor.close() for visitor in visitors.values()),
            return_exceptions=True,
        )
    measured = steps[args.warmup :]
    return {
        "seed": seed,
        "open_seconds": {n: visitors[n].first.seconds for n in names},
        "open_bytes": {n: visitors[n].first.down for n in names},
        "cpu_seconds": cpu,
        "steps": [
            {
                "action": row[names[0]].action,
                "same_action": len({row[n].action for n in names}) == 1,
                "same_page": all(
                    row[n].signature == row[names[0]].signature for n in names
                ),
                "exceptions": {n: row[n].exceptions for n in names},
                "seconds": {n: row[n].seconds for n in names},
                "down": {n: row[n].down for n in names},
                "up": {n: row[n].up for n in names},
            }
            for row in measured
        ],
    }


# The crowd grows through these multiples of --memory-sessions, and a
# session costs the slope from the first to the last: under some eighty
# sessions the allocators' own slack hides it.
CROWD_LEVELS = (1, 2, 4)


async def crowd(server: common.Server, args: argparse.Namespace) -> dict:
    """Sessions that each open the app, take a few steps and stay open:
    the server's anonymous memory once the app is loaded, then at each
    level of the crowd. What a session costs is the slope from the first
    level to the last, given with the slope of each stretch between."""
    pid = server.process.pid
    users: list[Visitor] = []
    failed = 0

    async def join(index: int) -> Visitor:
        user = await Visitor.open(
            server, args.seed + 1000 + index, args.timeout, far=args.network is not None
        )
        for _ in range(args.memory_steps):
            await user.step()
        return user

    async def grow(count: int) -> None:
        nonlocal failed
        for first in range(0, count, CROWD_CONCURRENCY):
            batch = range(first, min(count, first + CROWD_CONCURRENCY))
            joined = await asyncio.gather(
                *(join(len(users) + failed + i) for i in batch),
                return_exceptions=True,
            )
            users.extend(u for u in joined if isinstance(u, Visitor))
            failed += sum(isinstance(u, BaseException) for u in joined)

    levels: list[tuple[int, int]] = []
    try:
        # A few sessions first: the app's imports and caches are the
        # process's, not a session's.
        await grow(3)
        await asyncio.sleep(SETTLE_SECONDS)
        loaded, asked = bench_app_memory.anonymous_bytes(pid), 0
        for multiple in CROWD_LEVELS:
            await grow(multiple * args.memory_sessions - asked)
            asked = multiple * args.memory_sessions
            await asyncio.sleep(2)
            levels.append((len(users), bench_app_memory.anonymous_bytes(pid)))
    finally:
        await asyncio.gather(*(u.close() for u in users), return_exceptions=True)
    return {
        "sessions": len(users),
        "failed": failed,
        "loaded_bytes": loaded,
        "levels": levels,
        "per_session_bytes": _slope(levels[0], levels[-1]),
        "per_session_stretches": [
            _slope(low, high) for low, high in itertools.pairwise(levels)
        ],
        "total_bytes": levels[-1][1],
    }


def _slope(low: tuple[int, int], high: tuple[int, int]) -> float | None:
    """Bytes per session between two levels of a crowd."""
    return (high[1] - low[1]) / (high[0] - low[0]) if high[0] > low[0] else None


def _apart(mine: list | None, theirs: list | None) -> bool:
    """Whether two costs of a session tell apart: the slopes of the one's
    stretches all on one side of the other's."""
    mine = [s for s in mine or [] if s is not None]
    theirs = [s for s in theirs or [] if s is not None]
    if not mine or not theirs:
        return False
    return max(mine) < min(theirs) or max(theirs) < min(mine)


def measure(app: App, frameworks: list[common.Framework], args) -> dict:
    """The rounds of one app, then its crowds. How long each took is in
    `minutes`, for sizing a run."""
    rounds = []
    minutes: dict = {"rounds": [], "memory": {}}
    for index in range(args.rounds):
        start = time.monotonic()
        with contextlib.ExitStack() as stack:
            servers = {
                f.name: stack.enter_context(
                    common.run_server(f, app.script, cwd=app.script.parent)
                )
                # Started in an order that alternates, like the steps.
                for f in common.alternate(frameworks, index)
            }
            servers = {f.name: servers[f.name] for f in frameworks}
            rounds.append(asyncio.run(visit(servers, args, args.seed + index)))
        minutes["rounds"].append(round((time.monotonic() - start) / 60, 2))
        done = rounds[-1]
        print(
            f"{app.name}, round {index + 1}: "
            + ", ".join(
                f"{name} {common.ms(_median(list(_seconds(done, name))))}"
                for name in servers
            ),
            file=sys.stderr,
            flush=True,
        )
    memory = {}
    if args.memory_sessions and (not args.memory_apps or app.name in args.memory_apps):
        # Each server alone, and not the control: it is Streamlit's code.
        for framework in frameworks:
            if framework is common.NODELAY:
                continue
            if args.budget.spent(f"{app.name} memory on {framework.name}"):
                break
            start = time.monotonic()
            with common.run_server(
                framework, app.script, cwd=app.script.parent
            ) as server:
                memory[framework.name] = asyncio.run(crowd(server, args))
            minutes["memory"][framework.name] = round(
                (time.monotonic() - start) / 60, 2
            )
    if memory:
        print(
            f"{app.name}, memory per session: "
            + ", ".join(
                f"{name} {_kib(of['per_session_bytes'])}" for name, of in memory.items()
            ),
            file=sys.stderr,
            flush=True,
        )
    return {
        "source": app.source,
        "rounds": rounds,
        "memory": memory,
        "minutes": minutes,
    } | summarize(rounds, frameworks, memory)


def _seconds(done: dict, name: str):
    return (step["seconds"][name] for step in done["steps"])


def _median(values: list[float]) -> float:
    return common.summarize(values).get("median", 0.0)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def ratio_interval(
    reference: list[float], ours: list[float], rng: random.Random
) -> dict[str, float]:
    """The reference's median over ours, with the 95 % interval of a
    bootstrap over the steps, which both took."""
    if not reference:
        return {}
    count = len(reference)
    ratios = []
    for _ in range(RESAMPLES):
        picks = [rng.randrange(count) for _ in range(count)]
        ratios.append(
            _median([reference[i] for i in picks]) / _median([ours[i] for i in picks])
        )
    ratios.sort()
    return {
        "ratio": _median(reference) / _median(ours),
        "low": ratios[int(RESAMPLES * 0.025)],
        "high": ratios[int(RESAMPLES * 0.975) - 1],
    }


def _over(reference: float | None, ours: float | None) -> float | None:
    """How many times less `ours` is than `reference`; None when either is
    missing or not a cost, as a memory slope that came out negative."""
    if not reference or not ours or reference <= 0 or ours <= 0:
        return None
    return reference / ours


def pairs(names: list[str]) -> list[tuple[str, str]]:
    """What is compared: each Blitnoï with each Streamlit."""
    return [
        (ours, reference)
        for ours in names
        if ours.startswith("blitnoi")
        for reference in names
        if reference.startswith("streamlit")
    ]


def summarize(
    rounds: list[dict], frameworks: list[common.Framework], memory: dict | None = None
) -> dict:
    """Over every round's steps: the latencies of the steps all the
    frameworks took alike, the CPU time and the bytes per step, the memory
    of a crowd, and how the frameworks compare."""
    memory = memory or {}
    names = [f.name for f in frameworks]
    steps = [step for done in rounds for step in done["steps"]]
    # A page that shows an exception is not the app: such a step measures
    # how fast a framework fails, and is left out for all of them.
    alike = [
        step
        for step in steps
        if step["same_action"] and not any(step["exceptions"].values())
    ]
    count = sum(len(done["steps"]) for done in rounds)
    rng = random.Random(1)  # The same intervals at every build.
    summary: dict = {
        "steps": len(steps),
        "same_action": sum(step["same_action"] for step in steps),
        "compared": len(alike),
        "same_page": sum(step["same_page"] for step in alike),
        "frameworks": {},
        "comparisons": {},
    }
    for name in names:
        of_memory = memory.get(name, {})
        summary["frameworks"][name] = {
            "seconds": common.summarize([s["seconds"][name] for s in alike]),
            "open_seconds": common.summarize(
                [done["open_seconds"][name] for done in rounds]
            ),
            "open_bytes": _median([done["open_bytes"][name] for done in rounds]),
            "cpu_seconds_per_step": sum(d["cpu_seconds"][name] for d in rounds) / count,
            "bytes_down_per_step": _mean([s["down"][name] for s in alike]),
            "bytes_up_per_step": _mean([s["up"][name] for s in alike]),
            "memory_loaded_bytes": of_memory.get("loaded_bytes"),
            "memory_per_session_bytes": of_memory.get("per_session_bytes"),
            "memory_per_session_stretches": of_memory.get("per_session_stretches"),
            "exceptions": sum(step["exceptions"][name] for step in steps),
        }
    for ours, reference in pairs(names):
        mine, theirs = summary["frameworks"][ours], summary["frameworks"][reference]
        summary["comparisons"][f"{ours} vs {reference}"] = {
            "latency": ratio_interval(
                [s["seconds"][reference] for s in alike],
                [s["seconds"][ours] for s in alike],
                rng,
            ),
            "cpu": _over(theirs["cpu_seconds_per_step"], mine["cpu_seconds_per_step"]),
            "bytes": _over(theirs["bytes_down_per_step"], mine["bytes_down_per_step"]),
            "memory": _over(
                theirs["memory_per_session_bytes"], mine["memory_per_session_bytes"]
            ),
            "memory_apart": _apart(
                mine["memory_per_session_stretches"],
                theirs["memory_per_session_stretches"],
            ),
        }
    return summary


def _times(value: float | None) -> str:
    """×3.2 less, or ×1.5 more when it is the other way round."""
    if not value:
        return "–"
    return f"×{value:.1f}" if value >= 1 else f"×{1 / value:.1f} more"


def _ratio(comparison: dict | None) -> str:
    latency = (comparison or {}).get("latency")
    if not latency:
        return "–"
    return f"×{latency['ratio']:.1f} ({latency['low']:.1f} to {latency['high']:.1f})"


def _kib(size: float | None) -> str:
    return "–" if size is None else f"{size / 1024:,.0f} KiB"


def _session_cost(of: dict) -> str:
    """What a session costs, with the slopes of the crowd's stretches."""
    cost = _kib(of["memory_per_session_bytes"])
    stretches = [s for s in of.get("memory_per_session_stretches") or [] if s]
    if len(stretches) < 2:
        return cost
    return f"{cost} ({min(stretches) / 1024:,.0f} to {max(stretches) / 1024:,.0f})"


def _mb(size: float | None) -> str:
    return "–" if size is None else common.mb(size)


def geometric_mean(values: list[float]) -> float:
    return math.exp(sum(math.log(value) for value in values) / len(values))


def _mean_cell(values: list[float | None]) -> str:
    kept = [value for value in values if value]
    return f"**{_times(geometric_mean(kept))}**" if kept else "–"


def print_tables(results: dict[str, dict], names: list[str], args) -> None:
    for app, result in results.items():
        rows = []
        for name in names:
            of = result["frameworks"][name]
            seconds = of["seconds"]
            rows.append(
                [
                    name,
                    common.ms(seconds.get("median", 0)),
                    common.ms(seconds.get("p95", 0)),
                    f"{of['cpu_seconds_per_step'] * 1000:,.1f} ms",
                    _kib(of["bytes_down_per_step"]),
                    common.ms(of["open_seconds"].get("median", 0)),
                    _kib(of["open_bytes"]),
                    _mb(of["memory_loaded_bytes"]),
                    _session_cost(of),
                    of["exceptions"],
                ]
            )
        common.print_table(
            f"`{app}`: {result['compared']} interactions of {result['steps']} "
            "compared (the same action on every framework, no exception "
            f"shown), {result['same_page']} of them with the same page",
            [
                "Framework",
                "Interaction p50",
                "Interaction p95",
                "Server CPU per interaction",
                "Received per interaction",
                "First visit",
                "Received at the first visit",
                "Server memory, app loaded",
                "Memory per open session",
                "Exceptions shown",
            ],
            rows,
        )
    references = [n for n in names if n.startswith("streamlit")]
    measures = (
        ("cpu", "Less CPU"),
        ("bytes", "Fewer bytes"),
        ("memory", "Less memory"),
    )
    for ours in (n for n in names if n.startswith("blitnoi")):
        rows = []
        for app, result in results.items():
            row = [f"`{app}`"]
            for reference in references:
                comparison = result["comparisons"].get(f"{ours} vs {reference}", {})
                row.append(_ratio(comparison))
                row += [_times(comparison.get(key)) for key, _ in measures]
            rows.append(row)
        means = ["**Geometric mean**"]
        for reference in references:
            of = [
                result["comparisons"].get(f"{ours} vs {reference}", {})
                for result in results.values()
            ]
            means.append(
                _mean_cell([c["latency"]["ratio"] for c in of if c.get("latency")])
            )
            means += [_mean_cell([c.get(key) for c in of]) for key, _ in measures]
        common.print_table(
            f"{ours} against Streamlit: how many times sooner an interaction "
            "is answered (95 % interval), and how many times less server CPU, "
            "bytes received and memory per open session it takes",
            ["App"]
            + [
                header
                for reference in references
                for header in (
                    f"Sooner than {reference}",
                    *(title for _, title in measures),
                )
            ],
            [*rows, means],
        )
    print(
        f"\n{args.rounds} rounds of {args.interactions} interactions per app, "
        f"after {args.warmup} that do not count, a user waiting about "
        f"{args.think:g} s after each."
        + (
            f" Through a network of {args.network.label}, each framework "
            "serving as it does for a browser on another machine; the bytes "
            "are those the network carried."
            if args.network
            else ""
        )
        + (
            f" Memory: {CROWD_LEVELS[-1] * args.memory_sessions + 3} sessions "
            f"per server, each of {args.memory_steps} steps; the cost of a "
            f"session is the slope between {args.memory_sessions + 3} and "
            f"{CROWD_LEVELS[-1] * args.memory_sessions + 3}, given with the "
            "slopes of the stretches between."
            if args.memory_sessions
            else ""
        )
    )


def as_for_a_far_browser(framework: common.Framework) -> common.Framework:
    """`framework` serving a browser on this machine as it serves one on
    another. Blitnoï compresses the WebSocket by default, except for a
    browser on the server's own machine; naming the option makes it do so
    there too. Streamlit, which leaves it off by default, stays as it is."""
    if framework.package != "blitnoi":
        return framework
    option = ("--server.enableWebsocketCompression", "true")
    return dataclasses.replace(
        framework, extra_options=(*framework.extra_options, *option)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apps", nargs="+", help="apps of bench/corpus.toml; all")
    parser.add_argument(
        "--rows",
        type=int,
        nargs="+",
        help="also run the apps that make their own dataset with these many "
        "rows, as 1000 10000 100000",
    )
    parser.add_argument("--rounds", type=int, default=3, help="sessions per app")
    parser.add_argument(
        "--interactions", type=int, default=60, help="measured steps per session"
    )
    parser.add_argument(
        "--warmup", type=int, default=5, help="first steps that do not count"
    )
    parser.add_argument(
        "--think", type=float, default=0.3, help="seconds a user waits, about"
    )
    parser.add_argument("--seed", type=int, default=2026, help="of the first session")
    parser.add_argument("--timeout", type=float, default=120, help="seconds per step")
    parser.add_argument(
        "--memory-sessions",
        type=int,
        default=80,
        help="sessions of the first level of the crowd whose memory is read, "
        "the next having twice and four times as many; 0 for no crowd",
    )
    parser.add_argument(
        "--memory-steps", type=int, default=3, help="steps of each of its sessions"
    )
    parser.add_argument(
        "--memory-apps",
        nargs="+",
        help="the apps whose memory the crowd reads; all. A crowd takes some "
        "three minutes per server",
    )
    parser.add_argument(
        "--server-cpus",
        help="cores the servers run on, as 16,17; the clients get the others",
    )
    parser.add_argument(
        "--cpu-mhz", type=int, help="frequency those cores are fixed at, e.g. 2000"
    )
    parser.add_argument(
        "--network",
        type=shaping.Profile.parse,
        help="reach the servers through a slower network, as RTT[:DOWN[:UP]] "
        "in ms and Mbit/s: 50:20:5 (bench/shape.sh)",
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
    if args.network:
        # Before any server starts: they listen where the network is slow.
        os.environ[common.ADDRESS_VARIABLE] = shaping.SHAPED_ADDRESS
    if common.remote():
        parser.error(f"{common.REMOTE_VARIABLE} is set: this benchmark runs locally")
    common.require_release_build()
    apps = corpus(args.apps, args.rows)
    args.control = not args.no_control
    frameworks = common.frameworks_of(args)
    if args.network:
        frameworks = [as_for_a_far_browser(f) for f in frameworks]

    if args.server_cpus:
        os.environ[common.SERVER_CPUS_VARIABLE] = args.server_cpus
    cpus = common.server_cpus()
    shaping.keep_clients_off(cpus)
    results = {}
    try:
        if args.cpu_mhz:
            shaping.fix_cpus(cpus, args.cpu_mhz)
        if args.network:
            shaping.set_network(args.network)
        for app in apps:
            if args.budget.spent(app.name):
                continue
            results[app.name] = measure(app, frameworks, args)
    finally:
        if args.cpu_mhz or args.network:
            shaping.undo()

    if results:
        print_tables(results, [f.name for f in frameworks], args)
    record = {
        "apps": results,
        "rounds": args.rounds,
        "interactions": args.interactions,
        "warmup": args.warmup,
        "think_seconds": args.think,
        "seed": args.seed,
        "memory_sessions": args.memory_sessions,
        "memory_apps": args.memory_apps,
        "memory_steps": args.memory_steps,
        "memory_crowd": CROWD_LEVELS[-1] * args.memory_sessions + 3,
        "server_cpus": sorted(cpus) if cpus else None,
        "cpu_mhz": args.cpu_mhz,
        "network": args.network.label if args.network else None,
        "minutes": round(args.budget.elapsed() / 60, 2),
        "budget_minutes": args.budget.minutes,
        "skipped": args.budget.skipped,
    }
    print(f"\nResults saved to {common.save('apps', record)}")


if __name__ == "__main__":
    main()
