# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The browser's side of the protocols, for simulated users: Streamlit's,
which Streamlit's frontend speaks, and Blitnoï's session protocol
(docs/specs/session_protocol.md), which Blitnoï's frontend speaks."""

from __future__ import annotations

import asyncio
import itertools
import random
import re
import time
import urllib.request
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import common
import httpx
import websockets
from streamlit.proto.BackMsg_pb2 import BackMsg
from streamlit.proto.Element_pb2 import Element
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
from streamlit.proto.Slider_pb2 import Slider
from streamlit.proto.WidgetStates_pb2 import WidgetState

from blitnoi.proto import ClientState_pb2 as session_client_state
from blitnoi.proto import Session_pb2 as session
from blitnoi.proto import WidgetStates_pb2 as session_widgets

# The limits a browser offers in Hello, the frontend's.
SESSION_LIMITS = {
    "credit_bytes": 256 * 1024,
    "frame_bytes": 64 * 1024,
    "snapshot_bytes": 32 * 1024 * 1024,
    "ack_delay_ms": 8,
    "pending_commands": 128,
    "pending_command_bytes": 2 * 1024 * 1024,
}
SESSION_CAPABILITIES = (
    "byte_credit",
    "snapshot_staging",
    "http_content",
    "pushed_content",
)


def slider_states(
    slider: Slider | None = None, interaction: int = 0, start: float = 0.0
) -> list[WidgetState]:
    """The widget values of a rerun: none, as the Rerun menu asks for one;
    with `slider`, its value moved to what `slider_value` gives."""
    if slider is None:
        return []
    state = WidgetState(id=slider.id)
    state.double_array_value.data.append(slider_value(slider, interaction, start))
    return [state]


def rerun_request(
    states: Sequence[WidgetState] = (),
    page_hash: str = "",
    cached: Sequence[str] = (),
) -> bytes:
    """A rerun of the Streamlit protocol carrying `states`; with
    `page_hash`, of that page of a multipage app, as the browser names the
    page its user is on; with `cached`, the hashes of the messages the
    browser holds, which the server then only refers to."""
    message = BackMsg()
    message.rerun_script.SetInParent()
    message.rerun_script.widget_states.widgets.extend(states)
    message.rerun_script.cached_message_hashes.extend(cached)
    if page_hash:
        message.rerun_script.page_script_hash = page_hash
    return message.SerializeToString()


def slider_value(slider: Slider, interaction: int, start: float) -> float:
    """The value a user sets `slider` to at its `interaction`-th move: the
    next notch from `start`, a fraction of the range, skipping the default.
    Every move gives the user a value it has not had yet, as long as there
    are notches left, so that the run is not one the server has seen from
    this user; a cache would otherwise answer from the second move on."""
    step = slider.step or 1
    notches = max(1, round((slider.max - slider.min) / step) + 1)
    default = round((slider.default[0] - slider.min) / step)
    others = [notch for notch in range(notches) if notch != default] or [default]
    notch = others[(int(start * len(others)) + interaction) % len(others)]
    value = min(slider.max, slider.min + notch * step)
    # A float step leaves rounding noise, as 0.9500000000000001.
    return round(value) if slider.data_type == Slider.INT else round(value, 12)


# Where the users start on the slider: each one along from the last by the
# golden ratio, so that any number of users spread evenly over the range
# and seldom set the same values as others.
_GOLDEN = (5**0.5 - 1) / 2
_starts = itertools.count()


def next_start() -> float:
    return (next(_starts) * _GOLDEN) % 1.0


RERUN = rerun_request()


def elements_of(messages: list[ForwardMsg]) -> list[Element]:
    """The elements a run of the Streamlit protocol showed, in order."""
    return [
        message.delta.new_element
        for message in messages
        if message.WhichOneof("type") == "delta"
        and message.delta.WhichOneof("type") == "new_element"
    ]


def first_slider(elements: list[Element]) -> Slider | None:
    """The first numeric slider a run shows, which simulated users move."""
    for element in elements:
        if element.WhichOneof("type") != "slider":
            continue
        slider = element.slider
        if (
            slider.type == Slider.SLIDER
            and slider.data_type in (Slider.INT, Slider.FLOAT)
            and len(slider.default) == 1
        ):
            return slider
    return None


async def run_script(
    socket, request: bytes, timeout: float, messages: list | None = None
) -> float:
    """Sends `request` and waits until the run has finished; returns the latency."""
    start = time.perf_counter()
    await socket.send(request)
    async with asyncio.timeout(timeout):
        while True:
            message = ForwardMsg.FromString(await socket.recv())
            if messages is not None:
                messages.append(message)
            if message.WhichOneof("type") == "script_finished":
                return time.perf_counter() - start


class StreamlitTransport:
    """A browser's socket of the Streamlit protocol."""

    def __init__(self, socket: websockets.ClientConnection) -> None:
        self.socket = socket

    async def run(
        self,
        states: Sequence[WidgetState],
        timeout: float,
        elements: list | None = None,
    ) -> float:
        messages: list[ForwardMsg] | None = [] if elements is not None else None
        latency = await run_script(
            self.socket, rerun_request(states), timeout, messages
        )
        if elements is not None and messages is not None:
            elements.extend(elements_of(messages))
        return latency

    async def close(self) -> None:
        await self.socket.close()


def session_hello(tab_id: str | None = None) -> bytes:
    """The first frame of the session protocol: what the browser speaks and
    offers, with a tab identity of its own."""
    frame = session.ClientFrame(connection_generation=0)
    frame.hello.versions.append(1)
    frame.hello.capabilities.extend(SESSION_CAPABILITIES)
    frame.hello.tab_id = tab_id or uuid.uuid4().hex
    for name, value in SESSION_LIMITS.items():
        setattr(frame.hello.limits, name, value)
    return frame.SerializeToString()


def session_command(
    generation: int,
    client: str,
    seq: int,
    states: Sequence[WidgetState],
    page_hash: str = "",
) -> bytes:
    """A rerun command of the session protocol carrying `states`, as the
    frontend sends one (full widget state; the patch of S-20 is left to it);
    with `page_hash`, of that page of a multipage app."""
    frame = session.ClientFrame(connection_generation=generation)
    command = frame.command
    command.client_instance_id = client
    command.seq = seq
    state = session_client_state.ClientState(
        widget_states=session_widgets.WidgetStates(
            widgets=[
                session_widgets.WidgetState.FromString(state.SerializeToString())
                for state in states
            ]
        )
    )
    if page_hash:
        state.page_script_hash = page_hash
    command.rerun.CopyFrom(state)
    return frame.SerializeToString()


def session_ack(generation: int, revision, effect: int, outcome: int) -> bytes:
    frame = session.ClientFrame(connection_generation=generation)
    frame.ack.applied.CopyFrom(revision)
    frame.ack.handled_effect = effect
    frame.ack.handled_outcome = outcome
    return frame.SerializeToString()


def session_elements(update) -> list[Element]:
    """The elements an update inserted or replaced, with their inline
    content; a body sent by reference (a large table) is not an element a
    simulated user interacts with."""
    elements = []
    for operation in update.operations:
        change = operation.WhichOneof("change")
        if change not in {"insert", "replace"}:
            continue
        node = getattr(operation, change)
        content = node.content
        if content.kind == session.Content.ELEMENT and content.data:
            elements.append(Element.FromString(content.data))
    return elements


def payload_references(nodes) -> list:
    """The payloads that `nodes` reference: bodies above the inline limit,
    which the browser fetches over HTTP before it shows them."""
    return [reference for node in nodes for reference in node.content.payloads]


def update_nodes(update) -> list:
    """The nodes an update inserted or replaced."""
    return [
        getattr(operation, change)
        for operation in update.operations
        if (change := operation.WhichOneof("change")) in {"insert", "replace"}
    ]


class Payloads:
    """The browser's side of the payloads a page references: fetched over
    HTTP with the session's credentials, once per content hash, as the
    browser's cache keeps them."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.headers: dict[str, str] = {}
        self.fetched: set[str] = set()
        # The bodies the server sent on the socket, ahead of their update.
        self.bodies: dict[str, bytes] = {}

    def push(self, body) -> None:
        """A body the server sent on the socket: the browser has it, as if
        fetched."""
        self.fetched.add(body.hash)
        self.bodies[body.hash] = body.data

    def authorize(self, welcome, tab_id: str) -> None:
        self.headers = {
            "x-blitnoi-session": welcome.session_id,
            "x-blitnoi-ticket": welcome.ticket,
            "x-blitnoi-tab": tab_id,
        }

    def new(self, references) -> list:
        """Those of `references` the browser does not have yet."""
        fresh = []
        for reference in references:
            if reference.hash not in self.fetched:
                self.fetched.add(reference.hash)
                fresh.append(reference)
        return fresh

    def url(self, reference) -> str:
        return f"{self.base_url}/{reference.url.lstrip('./')}"

    def check(self, response) -> int:
        if response.status_code != 200:
            raise RuntimeError(
                f"payload {response.url} answered {response.status_code}"
            )
        return len(response.content)

    async def fetch(self, client: httpx.AsyncClient, references) -> None:
        """Fetches those of `references` not fetched yet, all at once."""
        responses = await asyncio.gather(
            *(
                client.get(self.url(reference), headers=self.headers)
                for reference in self.new(references)
            )
        )
        for response in responses:
            self.check(response)

    def fetch_sync(self, client: httpx.Client, references) -> None:
        """The same, one after the other, for a user without an event loop."""
        for reference in self.new(references):
            self.check(client.get(self.url(reference), headers=self.headers))


def session_frame_ended_run(update) -> bool:
    return any(
        operation.WhichOneof("change") == "run_finished"
        for operation in update.operations
    )


def snapshot_elements(snapshot) -> list[Element]:
    """The elements of a snapshot's page, with their inline content."""
    return [
        Element.FromString(node.content.data)
        for node in snapshot.nodes
        if node.content.kind == session.Content.ELEMENT and node.content.data
    ]


class SnapshotStaging:
    """A snapshot arriving in chunks (S-23): each chunk is acknowledged by
    the bytes staged so far; the last one gives the snapshot, which the
    browser then acknowledges as applied, at its revision."""

    def __init__(self, begin) -> None:
        self.begin = begin
        self.parts: list[bytes] = []
        self.staged = 0

    def append(self, chunk) -> bytes:
        if chunk.id != self.begin.id or chunk.offset != self.staged:
            raise RuntimeError("snapshot chunks out of order")
        self.parts.append(chunk.data)
        self.staged += len(chunk.data)
        ack = session.ClientFrame()
        ack.snapshot_ack.id = chunk.id
        ack.snapshot_ack.staged_bytes = self.staged
        return ack

    def finish(self):
        if self.staged != self.begin.size:
            raise RuntimeError("snapshot incomplete")
        return session.Snapshot.FromString(b"".join(self.parts))


class SessionTransport:
    """A browser's socket of the session protocol: Hello, every update
    acknowledged at once, commands with the sequence the server expects."""

    def __init__(self, socket: websockets.ClientConnection, base_url: str) -> None:
        self.socket = socket
        self.generation = 0
        self.client = ""
        self.seq = 0
        self.effect = 0
        self.outcome = 0
        self.staging: SnapshotStaging | None = None
        self.payloads = Payloads(base_url)
        # Six connections, as a browser opens to a host over HTTP/1.1; no
        # timeout of their own, as in a browser: the run's bounds them.
        self.http = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=6), timeout=None
        )
        self._references: list = []

    async def hello(self, timeout: float) -> None:
        tab_id = uuid.uuid4().hex
        await self.socket.send(session_hello(tab_id))
        async with asyncio.timeout(timeout):
            frame = session.ServerFrame.FromString(await self.socket.recv())
        kind = frame.WhichOneof("message")
        if kind == "error":
            raise RuntimeError(f"the server refused the session: {frame.error.code}")
        if kind != "welcome":
            raise RuntimeError(f"expected Welcome, got {kind}")
        self.generation = frame.connection_generation
        self.client = frame.welcome.client_instance_id
        self.payloads.authorize(frame.welcome, tab_id)

    def handle(self, frame, elements: list | None) -> bool:
        """Handles one frame; True once a run finished. Acknowledgements are
        queued on the socket by the caller."""
        kind = frame.WhichOneof("message")
        if kind == "update":
            if elements is not None:
                elements.extend(session_elements(frame.update))
            self._references += payload_references(update_nodes(frame.update))
            self._ack = session_ack(
                self.generation, frame.update.revision, self.effect, self.outcome
            )
            return session_frame_ended_run(frame.update)
        if kind == "effect":
            self.effect = frame.effect.seq
        elif kind == "outcome":
            self.outcome = frame.outcome.delivery_seq
            if frame.outcome.status == session.CommandOutcome.REJECTED:
                raise RuntimeError(f"the command was rejected: {frame.outcome.code}")
        elif kind == "error":
            raise RuntimeError(f"protocol error: {frame.error.code}")
        elif kind == "payload_body":
            self.payloads.push(frame.payload_body)
        elif kind == "snapshot_begin":
            # A page too large for the credit window comes as a snapshot.
            self.staging = SnapshotStaging(frame.snapshot_begin)
        elif kind == "snapshot_chunk":
            if self.staging is None:
                raise RuntimeError("a snapshot chunk without its beginning")
            ack = self.staging.append(frame.snapshot_chunk)
            ack.connection_generation = self.generation
            self._ack = ack.SerializeToString()
            if frame.snapshot_chunk.last:
                snapshot = self.staging.finish()
                self.staging = None
                if elements is not None:
                    elements.extend(snapshot_elements(snapshot))
                self._references += payload_references(snapshot.nodes)
                self._applied = session_ack(
                    self.generation, snapshot.revision, self.effect, self.outcome
                )
                return not snapshot.running
        return False

    async def run(
        self,
        states: Sequence[WidgetState],
        timeout: float,
        elements: list | None = None,
        page_hash: str = "",
    ) -> float:
        self.seq += 1
        start = time.perf_counter()
        await self.socket.send(
            session_command(self.generation, self.client, self.seq, states, page_hash)
        )
        fetches = []
        async with asyncio.timeout(timeout):
            while True:
                frame = session.ServerFrame.FromString(await self.socket.recv())
                self._ack = self._applied = None
                finished = self.handle(frame, elements)
                if self._ack is not None:
                    await self.socket.send(self._ack)
                if self._applied is not None:
                    await self.socket.send(self._applied)
                if self._references:
                    # Fetched as the browser does, as soon as it learns of
                    # them, while the rest of the run arrives.
                    fetches.append(
                        asyncio.create_task(
                            self.payloads.fetch(self.http, self._references)
                        )
                    )
                    self._references = []
                if finished:
                    await asyncio.gather(*fetches)
                    return time.perf_counter() - start

    async def close(self) -> None:
        await self.http.aclose()
        await self.socket.close()


def page_assets(server: common.Server) -> list[str]:
    """The scripts and styles that index.html makes a browser fetch right away."""
    with urllib.request.urlopen(server.url) as response:
        index = response.read().decode()
    return sorted(
        set(re.findall(r'(?:src|href)="\./(static/[^"]+\.(?:js|css))"', index))
    )


async def visit(server: common.Server, assets: list[str], timeout: float) -> None:
    """Downloads the page and its assets, as a browser with an empty cache does."""
    # Six connections per host, like a browser over HTTP/1.1.
    limits = httpx.Limits(max_connections=6)
    async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:

        async def fetch(path: str) -> None:
            response = await client.get(f"{server.url}/{path}")
            response.raise_for_status()

        await asyncio.gather(*(fetch(path) for path in ("", *assets)))


@dataclass
class User:
    """A simulated user with the app open."""

    transport: StreamlitTransport | SessionTransport
    # From the first request until the first run has finished.
    open_seconds: float
    slider: Slider | None
    interactions: int = 0
    # Where its moves of the slider start, as a fraction of the range.
    start: float = field(default_factory=next_start)

    async def interact(self, timeout: float) -> float:
        """Moves the app's slider, or reruns an app without one; returns the
        time until the run has finished."""
        states = slider_states(self.slider, self.interactions, self.start)
        self.interactions += 1
        return await self.transport.run(states, timeout)

    async def close(self) -> None:
        await self.transport.close()


async def open_app(
    server: common.Server, timeout: float, assets: list[str] | None = None
) -> User:
    """Opens the app like a browser: the session, then the first run."""
    start = time.perf_counter()
    if assets is not None:
        await visit(server, assets, timeout)
    replicated = server.framework.protocol == "session"
    socket = await websockets.connect(
        server.stream_url,
        subprotocols=["blitnoi.session.v1" if replicated else "streamlit"],
        origin=server.url,
        max_size=None,
        open_timeout=timeout,
        ping_interval=None,
    )
    transport = (
        SessionTransport(socket, server.url)
        if replicated
        else StreamlitTransport(socket)
    )
    elements: list[Element] = []
    try:
        if replicated:
            await transport.hello(timeout)
        await transport.run([], timeout, elements)
    except BaseException:
        await transport.close()
        raise
    return User(transport, time.perf_counter() - start, first_slider(elements))


async def warm_up(server: common.Server, timeout: float) -> None:
    """One session first, so that the app and its imports are loaded."""
    user = await open_app(server, timeout)
    await user.interact(timeout)
    await user.close()


# Interactions with any widget, as a person makes them in the browser.

# What users type into text fields and ask the chat.
_WORDS = ["Ada", "Grace", "orders", "north", "weekly", "refund", "priority"]
_QUESTIONS = ["Which region sells most?", "Any urgent orders?", "Revenue this week?"]
# The formats the frontend sends dates and times in; a new value keeps the
# format of the widget's default, as the frontend does.
_DATE_FORMATS = ("%Y/%m/%d", "%Y-%m-%d")
_DATETIME_FORMATS = (
    "%Y/%m/%d, %H:%M",
    "%Y-%m-%dT%H:%M",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
)
# The states of these widgets hold for one run, as a click does.
_EVENTS = {"trigger_value", "string_trigger_value", "chat_input_value"}


@dataclass
class Widget:
    """A widget a run showed: its kind, as the element's field, and its
    element, which gives its options."""

    kind: str
    id: str
    form_id: str
    element: object


def widgets_of(elements: list[Element]) -> list[Widget]:
    """The widgets a run's `elements` showed, the last of each ID."""
    found: dict[str, Widget] = {}
    for element in elements:
        kind = element.WhichOneof("type")
        proto = getattr(element, kind)
        widget_id = getattr(proto, "id", "")
        if widget_id:
            found[widget_id] = Widget(
                kind, widget_id, getattr(proto, "form_id", ""), proto
            )
    return list(found.values())


def _parse(text: str, formats: tuple[str, ...]) -> tuple[datetime, str] | None:
    for fmt in formats:
        try:
            # The frontend sends local times, without a time zone.
            return datetime.strptime(text, fmt), fmt  # noqa: DTZ007
        except ValueError:
            continue
    return None


def _moments(e, formats, count: int, rng: random.Random, days: int) -> list[str] | None:
    """`count` moments in order between the widget's bounds, in the format
    of its default; bounds it does not have are `days` around the default."""
    parsed = _parse(e.default[0], formats) if e.default else None
    if parsed is None:
        return None
    default, fmt = parsed
    parsed_low = _parse(e.min, formats) if e.min else None
    parsed_high = _parse(e.max, formats) if e.max else None
    low = parsed_low[0] if parsed_low else default - timedelta(days=days)
    high = parsed_high[0] if parsed_high else default + timedelta(days=days)
    span = max(0, int((high - low).total_seconds() // 60))
    picks = sorted(low + timedelta(minutes=rng.randint(0, span)) for _ in range(count))
    return [pick.strftime(fmt) for pick in picks]


def _snap(value: float, low: float, step: float, integer: bool) -> float:
    if step > 0:
        value = low + round((value - low) / step) * step
    return round(value) if integer else round(value, 6)


def new_state(widget: Widget, rng: random.Random) -> WidgetState | None:
    """A new value of `widget`, as the frontend sends it when a person
    changes it; None for widgets whose use a rerun does not make, such as
    file uploads and downloads."""
    e, kind = widget.element, widget.kind
    state = WidgetState(id=widget.id)
    if kind == "checkbox":
        state.bool_value = rng.random() < 0.5
    elif kind in {"radio", "selectbox"} and e.options:
        state.string_value = rng.choice(list(e.options))
    elif kind == "multiselect" and e.options:
        most = min(3, len(e.options), e.max_selections or len(e.options))
        state.string_array_value.data.extend(
            rng.sample(list(e.options), rng.randint(1, most))
        )
    elif kind == "button_group" and e.options:
        options = [option.content for option in e.options]
        count = rng.randint(1, len(options)) if e.click_mode == e.MULTI_SELECT else 1
        state.string_array_value.data.extend(rng.sample(options, count))
    elif kind == "slider" and e.options:
        indices = sorted(
            rng.sample(range(len(e.options)), min(len(e.default) or 1, len(e.options)))
        )
        state.string_array_value.data.extend(e.options[i] for i in indices)
    elif kind == "slider" and e.data_type in (Slider.INT, Slider.FLOAT):
        integer = e.data_type == Slider.INT
        values = sorted(
            _snap(rng.uniform(e.min, e.max), e.min, e.step, integer)
            for _ in range(len(e.default) or 1)
        )
        state.double_array_value.data.extend(values)
    elif kind == "number_input":
        low = e.min if e.has_min else e.default - 10 * (e.step or 1)
        high = e.max if e.has_max else e.default + 10 * (e.step or 1)
        state.double_value = _snap(
            rng.uniform(low, high), low, e.step, e.data_type == e.INT
        )
    elif kind in {"text_input", "text_area"}:
        text = f"{rng.choice(_WORDS)} {rng.randint(1, 99)}"
        state.string_value = text[: e.max_chars] if e.max_chars else text
    elif kind == "color_picker":
        state.string_value = f"#{rng.randrange(0x1000000):06x}"
    elif kind == "time_input":
        seconds = len(e.default) > 5 if e.default else False
        text = f"{rng.randrange(24):02d}:{rng.randrange(60):02d}"
        state.string_value = text + (f":{rng.randrange(60):02d}" if seconds else "")
    elif kind == "date_input":
        dates = _moments(e, _DATE_FORMATS, len(e.default) or 1, rng, days=365)
        if dates is None:
            return None
        state.string_array_value.data.extend(dates)
    elif kind == "date_time_input":
        moments = _moments(e, _DATETIME_FORMATS, len(e.default) or 1, rng, days=30)
        if moments is None:
            return None
        state.string_array_value.data.extend(moments)
    elif kind == "feedback":
        state.string_value = str(rng.randrange(2 if e.type == e.THUMBS else 5))
    elif kind == "pagination":
        state.int_value = rng.randint(1, max(1, e.num_pages))
    elif kind == "button" and not e.disabled:
        state.trigger_value = True
    elif kind == "menu_button" and e.options:
        state.string_trigger_value.data = rng.choice(list(e.options))
    elif kind == "chat_input" and not e.disabled:
        state.chat_input_value.data = rng.choice(_QUESTIONS)
    else:
        return None
    return state


class Browser:
    """The widget values a page keeps in the browser: those the user
    changed, which each rerun sends again, as the frontend does."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.widgets: list[Widget] = []
        self.kept: dict[str, WidgetState] = {}

    def showed(self, elements: list[Element]) -> None:
        """Takes the widgets of the run that just ended; the values of
        widgets it no longer shows go."""
        self.widgets = widgets_of(elements)
        shown = {widget.id for widget in self.widgets}
        self.kept = {k: v for k, v in self.kept.items() if k in shown}

    def interaction(self) -> list[WidgetState]:
        """The widget values of a person changing a widget picked at random
        among those the page shows; none for a plain rerun of a page without
        any. A widget of a form counts once the form is submitted, which the
        values include."""
        choices = [(w, s) for w in self.widgets if (s := new_state(w, self.rng))]
        if not choices:
            return []
        widget, state = self.rng.choice(choices)
        states = [state]
        if widget.form_id:
            submit = next(
                (
                    w for w in self.widgets
                    if w.kind == "button" and w.form_id == widget.form_id
                    and w.element.is_form_submitter and w.id != widget.id
                ),
                None,
            )  # fmt: skip
            if submit is not None:
                states.append(WidgetState(id=submit.id, trigger_value=True))
        for new in states:
            if new.WhichOneof("value") not in _EVENTS:
                self.kept[new.id] = new
        # The values the page keeps, with the new one, and its click.
        return [
            *(v for k, v in self.kept.items() if all(k != s.id for s in states)),
            *states,
        ]
