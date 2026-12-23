# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The simulated users of bench_ramp.py, for Locust.

Each user speaks the protocol of the frontend, as in protocol.py:
Streamlit's for Streamlit, Blitnoï's session protocol for Blitnoï, over a blocking WebSocket that gevent, on which Locust runs, makes
cooperative. It opens a session and has the script run, like a page load.
Then, again and again, it waits, as a person reading the page, and changes
a widget the page shows, picked at random, with a valid new value; the
request carries the values of the widgets it changed before, as the
browser's does. An app without widgets is rerun. An exception the app shows
counts as a failure. A server that turns the browser away, overloaded
(docs/specs/overload.md), counts as neither an open nor a failure: the user
comes back at its next interaction, as Streamlit's frontend does.

Each process of Locust writes what its users do to a file of its own in
the directory bench_ramp.py gives: when a user arrives and leaves, and the
end, the latency and the outcome of each open and interaction. Locust's own
statistics are reported every few seconds and rounded to the millisecond;
bench_ramp.py computes its statistics from these events instead.

bench_ramp.py sets the parameters in the environment: that directory, the
timeout of each step, and the range of the waits between interactions.
bench_soak.py sets two more. A share of the users stays the whole test;
each of the others leaves after a while picked in a range, and another
person, with a page of their own, takes its place at once: the users stay
as many, while sessions keep opening and closing. And each event is written
at once, so that bench_soak.py reads them as the test goes.

With BLITNOI_RAMP_DOWN set, bench_ramp.py --down sets the load itself
(UpAndDown): the users arrive at BLITNOI_RAMP_SPAWN_RATE a second up to
BLITNOI_RAMP_USERS, stay BLITNOI_RAMP_HOLD seconds, then leave at that
rate, and the test ends BLITNOI_RAMP_DOWN seconds after the last has
left. A newcomer (Newcomer), all along, opens the app afresh every half
second and closes it: the time to connect while users leave, when none
arrives, as while they arrive.
"""

from __future__ import annotations

import atexit
import contextlib
import itertools
import os
import random
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import IO

import httpx
import protocol
import websocket
from locust import LoadTestShape, User, between, constant, events, task
from streamlit.proto.Element_pb2 import Element
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg

from blitnoi.proto import Session_pb2 as session

EVENTS_DIR = os.environ.get("BLITNOI_RAMP_EVENTS_DIR")
# The protocol the users speak: streamlit, or Blitnoï's session protocol.
PROTOCOL = os.environ.get("BLITNOI_RAMP_PROTOCOL", "streamlit")
# What an overloaded server answers a browser asking for a new session.
TURNED_AWAY = 503
TIMEOUT = float(os.environ.get("BLITNOI_RAMP_TIMEOUT", "30"))
THINK = tuple(float(s) for s in os.environ.get("BLITNOI_RAMP_THINK", "1,3").split(","))
# The seconds a user who does not stay keeps the page open, as a range;
# unset, every user stays.
LIFETIME = tuple(
    float(s) for s in os.environ.get("BLITNOI_RAMP_LIFETIME", "").split(",") if s
)
# The share of the users who stay, when the others leave.
STAYING = float(os.environ.get("BLITNOI_RAMP_STAYING", "0.5"))
# Each event written at once, for a reader that follows the files.
LINE_BUFFERED = os.environ.get("BLITNOI_RAMP_LINE_BUFFERED") == "1"
# The seconds at the bottom once the users have left; unset, no descent.
DOWN = os.environ.get("BLITNOI_RAMP_DOWN")

# This process's events, opened once Locust has forked its processes.
_events: IO[str] | None = None
_user_ids = itertools.count()


class TurnedAway(Exception):
    """The server is overloaded: it takes no new session for now."""


def record(
    kind: str, user: str, latency_ms: float | None = None, ok: bool = True
) -> None:
    """Writes an event: `kind` is start, open, interaction, turned_away or
    stop."""
    global _events  # noqa: PLW0603
    if EVENTS_DIR is None:
        return
    if _events is None:
        path = Path(EVENTS_DIR) / f"events-{os.getpid()}.csv"
        _events = path.open("a", buffering=1 if LINE_BUFFERED else 1 << 20)
    latency = "" if latency_ms is None else f"{latency_ms:.3f}"
    _events.write(f"{kind},{user},{time.time():.4f},{latency},{int(ok)}\n")


@events.test_stop.add_listener
@events.quitting.add_listener
def flush(**_: object) -> None:
    if _events is not None:
        _events.flush()


atexit.register(flush)


class AppUser(User):
    """A person with the app open, who interacts with it now and then."""

    wait_time = between(*THINK)

    def on_start(self) -> None:
        # Drawn once for the Locust user, not for each person it plays: a
        # person who leaves is replaced by one who leaves too, so that the
        # share who leave does not halve with each replacement.
        rng = random.Random(f"{os.getpid()}.{next(_user_ids)}.stays")
        self.stays = not LIFETIME or rng.random() < STAYING
        self.arrive()
        record("start", self.id)
        self.open_app()

    def arrive(self) -> None:
        """A new person, with a page of their own."""
        self.id = f"{os.getpid()}.{next(_user_ids)}"
        self.socket: websocket.WebSocket | None = None
        self.browser = protocol.Browser(random.Random(self.id))
        # The session protocol's connection state (protocol.SessionTransport
        # does the same over an asynchronous socket).
        self.generation = 0
        self.client = ""
        self.seq = 0
        self.effect = 0
        self.outcome = 0
        # The payloads its page references, which the browser fetches.
        self.payloads = protocol.Payloads(self.host)
        self.http = httpx.Client(timeout=TIMEOUT)
        self.leaves_at = (
            None
            if self.stays
            else time.monotonic()
            + random.Random(f"{self.id}.lifetime").uniform(*LIFETIME)
        )

    def on_stop(self) -> None:
        self.close()
        record("stop", self.id)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.http.close()
        if self.socket is not None:
            with contextlib.suppress(Exception):
                self.socket.close()
            self.socket = None

    def _recv(self, deadline: float) -> bytes:
        assert self.socket is not None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"the run did not finish within {TIMEOUT:g} s")
        self.socket.settimeout(remaining)
        return self.socket.recv()

    def hello(self) -> None:
        """The session protocol's first exchange."""
        assert self.socket is not None
        tab_id = uuid.uuid4().hex
        self.socket.send_binary(protocol.session_hello(tab_id))
        frame = session.ServerFrame.FromString(self._recv(time.monotonic() + TIMEOUT))
        kind = frame.WhichOneof("message")
        if kind != "welcome":
            code = frame.error.code if kind == "error" else kind
            raise RuntimeError(f"the server refused the session: {code}")
        self.generation = frame.connection_generation
        self.client = frame.welcome.client_instance_id
        # A new tab: its commands count from the start again, also when a
        # user opens the app anew after a failure.
        self.seq = self.effect = self.outcome = 0
        self.payloads.authorize(frame.welcome, tab_id)

    def run_script(self, states: list) -> None:
        """Sends a rerun carrying `states` and waits until the run has
        finished; the page then shows the run's widgets."""
        assert self.socket is not None
        elements: list[Element] = []
        deadline = time.monotonic() + TIMEOUT
        if PROTOCOL == "session":
            self.seq += 1
            self.socket.send_binary(
                protocol.session_command(self.generation, self.client, self.seq, states)
            )
            staging: protocol.SnapshotStaging | None = None
            references: list = []
            while True:
                frame = session.ServerFrame.FromString(self._recv(deadline))
                kind = frame.WhichOneof("message")
                if kind == "snapshot_begin":
                    staging = protocol.SnapshotStaging(frame.snapshot_begin)
                elif kind == "snapshot_chunk":
                    if staging is None:
                        raise RuntimeError("a snapshot chunk without its beginning")
                    ack = staging.append(frame.snapshot_chunk)
                    ack.connection_generation = self.generation
                    self.socket.send_binary(ack.SerializeToString())
                    if frame.snapshot_chunk.last:
                        snapshot = staging.finish()
                        staging = None
                        elements.extend(protocol.snapshot_elements(snapshot))
                        references += protocol.payload_references(snapshot.nodes)
                        self.socket.send_binary(
                            protocol.session_ack(
                                self.generation,
                                snapshot.revision,
                                self.effect,
                                self.outcome,
                            )
                        )
                        if not snapshot.running:
                            break
                elif kind == "update":
                    elements.extend(protocol.session_elements(frame.update))
                    references += protocol.payload_references(
                        protocol.update_nodes(frame.update)
                    )
                    self.socket.send_binary(
                        protocol.session_ack(
                            self.generation,
                            frame.update.revision,
                            self.effect,
                            self.outcome,
                        )
                    )
                    if protocol.session_frame_ended_run(frame.update):
                        break
                elif kind == "effect":
                    self.effect = frame.effect.seq
                elif kind == "outcome":
                    self.outcome = frame.outcome.delivery_seq
                    if frame.outcome.status == session.CommandOutcome.REJECTED:
                        raise RuntimeError(
                            f"the command was rejected: {frame.outcome.code}"
                        )
                elif kind == "error":
                    raise RuntimeError(f"protocol error: {frame.error.code}")
            # The page shows once the browser has the payloads it references.
            self.payloads.fetch_sync(self.http, references)
        else:
            self.socket.send_binary(protocol.rerun_request(states))
            messages: list[ForwardMsg] = []
            while True:
                message = ForwardMsg.FromString(self._recv(deadline))
                messages.append(message)
                if message.WhichOneof("type") == "script_finished":
                    break
            elements = protocol.elements_of(messages)
        self.browser.showed(elements)
        for element in elements:
            if element.WhichOneof("type") == "exception":
                raise RuntimeError(
                    f"the app failed: {element.exception.type}: {element.exception.message}"
                )

    def measure(self, name: str, action: Callable[[], None]) -> bool:
        """Runs `action`, and records it as an event named `name`, and for
        Locust as a request; a failure closes the session, which the user
        opens again next time."""
        start = time.perf_counter()
        exception = None
        turned_away = False
        try:
            action()
        except TurnedAway:
            turned_away = True
            self.close()
        except Exception as error:  # noqa: BLE001 (every failure is counted)
            exception = error
            self.close()
        latency_ms = (time.perf_counter() - start) * 1000
        record(
            "turned_away" if turned_away else name,
            self.id,
            latency_ms,
            ok=exception is None,
        )
        self.environment.events.request.fire(
            request_type="WS",
            name="turned away" if turned_away else name,
            response_time=latency_ms,
            response_length=0,
            exception=exception,
            context={},
        )
        return exception is None and not turned_away

    def open_app(self) -> bool:
        """Opens the app like a browser: the session, then the first run."""

        def open_session() -> None:
            replicated = PROTOCOL == "session"
            try:
                self.socket = websocket.create_connection(
                    self.host.replace("http", "ws", 1)
                    + ("/_blitnoi/session" if replicated else "/_stcore/stream"),
                    subprotocols=["blitnoi.session.v1" if replicated else "streamlit"],
                    origin=self.host,
                    timeout=TIMEOUT,
                )
            except websocket.WebSocketBadStatusException as refused:
                if refused.status_code != TURNED_AWAY:
                    raise
                raise TurnedAway from None
            if replicated:
                self.hello()
            self.run_script([])

        return self.measure("open", open_session)

    @task
    def interact(self) -> None:
        """Changes a widget the page shows, or reruns an app without one."""
        if self.leaves_at is not None and time.monotonic() >= self.leaves_at:
            # The person closes the tab, and another opens the app.
            self.close()
            record("stop", self.id)
            self.arrive()
            record("start", self.id)
        if self.socket is None and not self.open_app():
            return
        states = self.browser.interaction()
        self.measure("interaction", lambda: self.run_script(states))


if DOWN is not None:

    class Newcomer(AppUser):
        """Someone who opens the app afresh every half second, and closes
        it: not a user the ramp counts, as it records no arrival."""

        fixed_count = 1
        wait_time = constant(0.5)

        def on_start(self) -> None:
            self.stays = True
            self.arrive()

        def on_stop(self) -> None:
            self.close()

        def probe(self) -> None:
            self.close()
            self.arrive()
            self.open_app()
            self.close()

    # Locust adds the tasks of the base class to those a class declares.
    Newcomer.tasks = [Newcomer.probe]

    class UpAndDown(LoadTestShape):
        """Up to the users at the spawn rate, held, then down at that rate
        to none, and the bottom for a while; the newcomer counts as one."""

        users = int(os.environ["BLITNOI_RAMP_USERS"])
        rate = float(os.environ["BLITNOI_RAMP_SPAWN_RATE"])
        hold = float(os.environ["BLITNOI_RAMP_HOLD"])
        bottom = float(DOWN)

        def tick(self) -> tuple[int, float] | None:
            elapsed = self.get_run_time()
            travel = self.users / self.rate
            if elapsed < travel + self.hold:
                return self.users + 1, self.rate
            if elapsed < 2 * travel + self.hold + self.bottom:
                return 1, self.rate
            return None
