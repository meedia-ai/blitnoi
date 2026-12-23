# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Streamlit's protocol over Blitnoï's session protocol, for the tests and
tools that speak Streamlit's to a server: `connect()` stands for
`websockets.connect()` to `/_stcore/stream`, takes BackMsg and gives
ForwardMsg, and speaks the session protocol (docs/session-protocol.md) to
`/_blitnoi/session` underneath, as Blitnoï's frontend does.

What a run sends comes as Streamlit sends it, as it arrives: a `new_session`
as each run starts (the session protocol sends it when it changes), the
session's other metadata (a `page_info_changed`...), a delta per element
and block the run inserts, replaces, keeps or moves, and the transients
(`new_transient`) of a position, then `script_finished`; `new_session` and
`script_finished` name their run (`metadata.run`). A snapshot the server
sends during a run, when its log cannot hold the run's operations (a large
element), gives the messages of what it changed. A body the server sent
by reference is fetched, or taken from the socket, and put back in its
element. A connection that names a session this module saw resumes it, with
the ticket and tab its Welcome gave (S-32), as a reloaded page does.

What the session protocol does otherwise by design stays its own: a page
config or a navigation goes when it changes, not at each run (S-11), which
`applied_page_config` folds as the browser does; a lazy dataframe's rows come
over HTTP (`SessionSocket.dataframe_chunk`, S-30); a test that checks the
protocol underneath reads `SessionSocket.operations`.

Streamlit's protocol is no longer served (docs/specs/session_protocol.md,
R-4): this keeps the comparisons with Streamlit message for message where
the page is the same, which is what they check.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import websockets

from blitnoi.proto import Session_pb2 as wire
from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.Block_pb2 import Block
from blitnoi.proto.Element_pb2 import Element
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

SUBPROTOCOL = "blitnoi.session.v1"
NEW_SESSION = ForwardMsg.DESCRIPTOR.fields_by_name["new_session"].number
# The end of a run another one replaces: its page is not whole.
EARLY_FOR_RERUN = ForwardMsg.FINISHED_EARLY_FOR_RERUN
CAPABILITIES = ("byte_credit", "snapshot_staging", "http_content", "pushed_content")
LIMITS = {
    "credit_bytes": 1024 * 1024,
    "frame_bytes": 256 * 1024,
    "snapshot_bytes": 64 * 1024 * 1024,
    "ack_delay_ms": 0,
    "pending_commands": 128,
    "pending_command_bytes": 2 * 1024 * 1024,
}

# The sessions this process saw: their ticket and tab, by ID, so that a
# connection naming one resumes it.
_TICKETS: dict[str, tuple[str, str]] = {}


class SessionRefused(ConnectionError):
    """The server's error in answer to the hello, by its code."""

    def __init__(self, code: str) -> None:
        super().__init__(f"the server refused the session: {code}")
        self.code = code


def _forward_msg(kind: int, data: bytes, active_script_hash: str = "") -> ForwardMsg:
    """The ForwardMsg whose field number `kind` holds `data`: the session
    protocol's metadata are Streamlit's messages, by their field."""
    message = ForwardMsg()
    field = ForwardMsg.DESCRIPTOR.fields_by_number[kind]
    getattr(message, field.name).ParseFromString(data)
    if active_script_hash:
        message.metadata.active_script_hash = active_script_hash
    return message


def _splice(element: Element, reference, body: bytes) -> None:
    """Puts a body sent by reference back at its field of `element`; an
    empty field path stands for the whole element."""
    message = element
    numbers = list(reference.field_path)
    if not numbers:
        element.Clear()
        element.ParseFromString(body)
        return
    while len(numbers) > 1:
        field = message.DESCRIPTOR.fields_by_number[numbers.pop(0)]
        message = getattr(message, field.name)
        if field.is_repeated:
            # A repeated field is followed by the item's index.
            message = message[numbers.pop(0)]
    setattr(message, message.DESCRIPTOR.fields_by_number[numbers[0]].name, body)


class SessionSocket:
    """One connection: what tests do with a socket of Streamlit's protocol,
    `send`, `recv`, `close`, iteration, over the session protocol."""

    def __init__(
        self,
        socket: websockets.ClientConnection,
        base_url: str,
        headers: dict[str, str],
        context=None,
    ) -> None:
        self.socket = socket
        self.base_url = base_url
        self.headers = headers
        # The TLS context of an https server, for its HTTP requests.
        self.context = context
        self.generation = 0
        self.client = ""
        self.seq = 0
        self.effect = 0
        self.outcome = 0
        self.applied = None
        self.session_id = ""
        self.ticket = ""
        self.tab = ""
        self.welcome: wire.Welcome | None = None
        self.nodes: dict[int, wire.Node] = {}
        # The session protocol's operations, for a test that checks them:
        # recorded once it sets a list here.
        self.operations: list[wire.Operation] | None = None
        # The run under way, and the session's `new_session`, which the
        # session protocol sends when it changes and Streamlit at every run.
        self.run: wire.RunStarted | None = None
        self.new_session: tuple[bytes, str] | None = None
        self.announced = False
        # The other metadata sent, by kind, for a snapshot to send changes of.
        self.metadata: dict[int, tuple[bytes, str]] = {}
        self.media: MediaNames | None = None
        self.bodies: dict[str, bytes] = {}
        self.staging: list[bytes] = []
        # Whether the page is that of a run of this runtime: a session
        # restored from its checkpoint has the stored page until the run it
        # makes by itself is over.
        self.ready = False
        self.messages: asyncio.Queue = asyncio.Queue()
        self.reader: asyncio.Task | None = None

    # The handshake.

    async def hello(self, session_id: str | None, expired_session_id: str = "") -> None:
        frame = wire.ClientFrame(connection_generation=0)
        frame.hello.versions.append(1)
        frame.hello.capabilities.extend(CAPABILITIES)
        for name, value in LIMITS.items():
            setattr(frame.hello.limits, name, value)
        known = _TICKETS.get(session_id or "")
        if known:
            frame.hello.session_id = session_id
            frame.hello.ticket, self.tab = known
        else:
            self.tab = uuid.uuid4().hex
        frame.hello.tab_id = self.tab
        # The session a page gave up when the server could not resume it.
        frame.hello.expired_session_id = expired_session_id
        await self.socket.send(frame.SerializeToString())
        reply = wire.ServerFrame.FromString(await self.socket.recv())
        kind = reply.WhichOneof("message")
        if kind == "error":
            raise SessionRefused(reply.error.code)
        if kind != "welcome":
            raise ConnectionError(f"expected Welcome, got {kind}")
        self.welcome = reply.welcome
        self.generation = reply.welcome.connection_generation
        self.client = reply.welcome.client_instance_id
        self.applied = reply.welcome.current
        self.effect = reply.welcome.handled_effect
        self.outcome = reply.welcome.handled_outcome
        self.session_id = reply.welcome.session_id
        self.ticket = reply.welcome.ticket
        self.seq = reply.welcome.accepted_seq
        _TICKETS[self.session_id] = (self.ticket, self.tab)
        self.reader = asyncio.create_task(self._read())

    # What the test sends.

    async def send(self, message: bytes | BackMsg) -> None:
        back = message if isinstance(message, BackMsg) else BackMsg.FromString(message)
        if self.media is not None:
            back = self.media.restore(back)
        kind = back.WhichOneof("type")
        frame = wire.ClientFrame(connection_generation=self.generation)
        if kind == "app_heartbeat":
            frame.heartbeat = True
            await self.socket.send(frame.SerializeToString())
            return
        self.seq += 1
        command = frame.command
        command.client_instance_id = self.client
        command.seq = self.seq
        if kind == "rerun_script":
            command.rerun.ParseFromString(back.rerun_script.SerializeToString())
        elif kind == "file_urls_request":
            command.file_urls.ParseFromString(
                back.file_urls_request.SerializeToString()
            )
        elif kind == "backend_operation_request":
            command.backend_operation.ParseFromString(
                back.backend_operation_request.SerializeToString()
            )
        elif kind == "stop_script":
            command.stop = True
        elif kind == "set_run_on_save":
            command.run_on_save = back.set_run_on_save
        elif kind == "clear_cache":
            command.clear_cache = True
        elif kind == "load_git_info":
            command.git_info = True
        elif kind == "debug_disconnect_websocket":
            command.debug_disconnect = True
        else:
            raise NotImplementedError(f"BackMsg {kind} has no session command")
        await self.socket.send(frame.SerializeToString())

    # What the test receives.

    async def recv(self) -> bytes:
        message = await self.messages.get()
        if isinstance(message, BaseException):
            raise message
        return self.media.rename(message) if self.media else message

    async def settled(self, timeout: float = 30) -> list[Element]:
        """The page's elements, in the order of their paths, once a run of
        this runtime has made it and none is under way: what a browser shows
        then. The run a restored session makes by itself may end before the
        connection has its snapshot, which then holds its page and no message
        follows, or after, and its messages come: the page is the same. The
        messages received until then are dropped, for those of the next run
        to be the next ones."""
        deadline = time.monotonic() + timeout
        while not self.ready or self.run is not None:
            if self.reader is None or self.reader.done():
                raise ConnectionError("the connection ended before its page was whole")
            if time.monotonic() > deadline:
                raise TimeoutError("the page did not settle")
            await asyncio.sleep(0.01)
        while not self.messages.empty():
            self.messages.get_nowait()
        nodes = sorted(self.nodes.values(), key=lambda node: list(node.path))
        return [
            await self._element(node)
            for node in nodes
            if node.HasField("content") and node.content.kind != wire.Content.BLOCK
        ]

    def __aiter__(self):
        return self

    async def __anext__(self) -> bytes:
        try:
            return await self.recv()
        except websockets.ConnectionClosed:
            raise StopAsyncIteration from None

    async def close(self) -> None:
        if self.reader is not None:
            self.reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.reader
        await self.socket.close()

    # The session protocol underneath.

    async def _read(self) -> None:
        try:
            async for raw in self.socket:
                await self._take(wire.ServerFrame.FromString(raw))
        except Exception as error:  # noqa: BLE001 (handed to recv)
            self.messages.put_nowait(error)
            return
        self.messages.put_nowait(websockets.ConnectionClosedOK(None, None))

    async def _take(self, frame) -> None:
        kind = frame.WhichOneof("message")
        if kind == "update":
            self.applied = frame.update.revision
            for operation in frame.update.operations:
                await self._operation(operation)
        elif kind == "effect":
            self.effect = frame.effect.seq
            if not frame.effect.expired:
                await self._operation(frame.effect.operation)
        elif kind == "outcome":
            self.outcome = frame.outcome.delivery_seq
            if frame.outcome.status == wire.CommandOutcome.REJECTED:
                self.messages.put_nowait(
                    RuntimeError(f"the command was rejected: {frame.outcome.code}")
                )
        elif kind == "payload_body":
            self.bodies[frame.payload_body.hash] = frame.payload_body.data
            return
        elif kind == "snapshot_begin":
            self.staging = []
            return
        elif kind == "snapshot_chunk":
            self.staging.append(frame.snapshot_chunk.data)
            ack = wire.ClientFrame(connection_generation=self.generation)
            ack.snapshot_ack.id = frame.snapshot_chunk.id
            ack.snapshot_ack.staged_bytes = sum(len(chunk) for chunk in self.staging)
            await self.socket.send(ack.SerializeToString())
            if not frame.snapshot_chunk.last:
                return
            snapshot = wire.Snapshot.FromString(b"".join(self.staging))
            self.staging = []
            self.applied = snapshot.revision
            previous = self.nodes
            self.nodes = {node.key: node for node in snapshot.nodes}
            replay = self.run is not None or snapshot.running
            for metadata in snapshot.metadata:
                if metadata.kind == NEW_SESSION:
                    self.new_session = (metadata.data, metadata.active_script_hash)
            if replay:
                await self._replay(previous, snapshot)
            self.ready = snapshot.runtime_ready
        elif kind == "error":
            self.messages.put_nowait(
                ConnectionError(f"protocol error: {frame.error.code}")
            )
            return
        else:
            return
        ack = wire.ClientFrame(connection_generation=self.generation)
        ack.ack.applied.CopyFrom(self.applied)
        ack.ack.handled_effect = self.effect
        ack.ack.handled_outcome = self.outcome
        await self.socket.send(ack.SerializeToString())

    async def _operation(self, operation) -> None:
        if self.operations is not None:
            self.operations.append(operation)
        change = operation.WhichOneof("change")
        value = getattr(operation, change)
        if change in {"insert", "replace"}:
            self.nodes[value.key] = value
            await self._send_node(value)
        elif change == "keep":
            keys = set(value.keys)
            for span in value.ranges:
                keys.update(range(span.first, span.last + 1))
            kept = sorted(
                (self.nodes[key] for key in keys if key in self.nodes),
                key=lambda node: list(node.path),
            )
            for node in kept:
                # The run's identity, which Streamlit's delta would carry.
                node.fragment_id = value.fragment_id
                if value.active_script_hash:
                    node.active_script_hash = value.active_script_hash
                await self._send_node(node)
        elif change == "remove":
            for key in value.keys:
                self.nodes.pop(key, None)
        elif change == "relocate":
            node = self.nodes.get(value.key)
            if node is not None:
                del node.path[:]
                node.path.extend(value.path)
                await self._send_node(node)
        elif change == "transients":
            message = ForwardMsg()
            message.metadata.delta_path.extend(value.path)
            message.delta.new_transient.ParseFromString(value.elements)
            self._put(message)
        elif change == "metadata" and value.kind == NEW_SESSION:
            self.new_session = (value.data, value.active_script_hash)
            if self.announced:
                # A change during the run goes as it comes.
                self._announce()
        elif change == "metadata":
            self.metadata[value.kind] = (value.data, value.active_script_hash)
            self._put(_forward_msg(value.kind, value.data, value.active_script_hash))
        elif change == "run_started":
            self.run = value
            self._announce()
        elif change == "run_finished":
            finished = ForwardMsg()
            finished.script_finished = value.status
            self._identify(finished, value.run_id)
            self._put(finished)
            self.run = None
            self.announced = False
            self.ready = value.status != EARLY_FOR_RERUN

    async def _replay(self, previous: dict, snapshot) -> None:
        """The messages of the operations a snapshot sent during a run stands
        for, the server's log not holding them (a large element, say): the
        run's start, the metadata that changed, each node the run inserted,
        replaced, kept or moved and each position whose transients changed,
        in the order of their paths, then the run's end."""
        if snapshot.running and (
            self.run is None or self.run.run_id != snapshot.run.run_id
        ):
            self.run = snapshot.run
            self._announce()
        for metadata in snapshot.metadata:
            if metadata.kind == NEW_SESSION:
                continue
            sent = (metadata.data, metadata.active_script_hash)
            if self.metadata.get(metadata.kind) != sent:
                self.metadata[metadata.kind] = sent
                self._put(_forward_msg(metadata.kind, *sent))
        for node in sorted(snapshot.nodes, key=lambda node: list(node.path)):
            old = previous.get(node.key)
            if node.HasField("content") and (
                old is None
                or old.generation != node.generation
                or old.run_id != node.run_id
                or list(old.path) != list(node.path)
            ):
                await self._send_node(node)
            if (old.transients if old is not None else b"") != node.transients:
                message = ForwardMsg()
                message.metadata.delta_path.extend(node.path)
                message.delta.new_transient.ParseFromString(node.transients)
                self._put(message)
        if not snapshot.running and self.run is not None:
            finished = ForwardMsg()
            finished.script_finished = snapshot.last_status
            self._identify(finished, self.run.run_id)
            self._put(finished)
            self.run = None
            self.announced = False

    def _put(self, message: ForwardMsg) -> None:
        self.messages.put_nowait(message.SerializeToString())

    def _identify(self, message: ForwardMsg, run_id: str = "") -> None:
        """Names the run a `new_session` or a `script_finished` belongs to,
        as Streamlit does (`ForwardMsgMetadata.run`)."""
        run = self.run
        if run is None or (run_id and run.run_id != run_id):
            if run_id:
                message.metadata.run.script_run_id = run_id
            return
        message.metadata.run.script_run_id = run.run_id
        message.metadata.run.fragment_ids.extend(run.fragments)

    def _announce(self) -> None:
        """The `new_session` Streamlit sends as a run starts."""
        if self.new_session is None or self.run is None:
            return
        message = _forward_msg(NEW_SESSION, *self.new_session)
        self._identify(message)
        self._put(message)
        self.announced = True

    async def _send_node(self, node) -> None:
        """The delta of an element or a block, as Streamlit sends it."""
        message = ForwardMsg()
        message.metadata.delta_path.extend(node.path)
        if node.active_script_hash:
            message.metadata.active_script_hash = node.active_script_hash
        if node.fragment_id:
            message.delta.fragment_id = node.fragment_id
        if node.content.kind == wire.Content.BLOCK:
            message.delta.add_block.CopyFrom(Block.FromString(node.content.data))
        else:
            message.delta.new_element.CopyFrom(await self._element(node))
        self._put(message)

    async def _element(self, node) -> Element:
        """The element of a node, with the bodies it references."""
        element = Element.FromString(node.content.data)
        for reference in node.content.payloads:
            _splice(element, reference, await self._body(reference))
        return element

    async def _body(self, reference) -> bytes:
        if reference.hash in self.bodies:
            return self.bodies[reference.hash]
        url = urllib.parse.urljoin(self.base_url + "/", reference.url.lstrip("./"))
        headers = {
            **self.headers,
            "x-blitnoi-session": self.session_id,
            "x-blitnoi-ticket": self.ticket,
            "x-blitnoi-tab": self.tab,
        }

        def fetch() -> bytes:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(
                request, timeout=30, context=self.context
            ) as response:
                return response.read()

        body = await asyncio.get_running_loop().run_in_executor(None, fetch)
        self.bodies[reference.hash] = body
        return body

    async def dataframe_chunk(
        self, request, session_id: str | None = None
    ) -> tuple[int, bytes]:
        """Rows of a lazy dataframe as Blitnoï's browser loads them (S-30):
        the session's endpoint resolves the selection, a
        `DataframeChunkRequestPayload`, to a reference, which is then
        fetched. Returns the HTTP status and the encoded
        `DataframeChunkResponsePayload`, empty when it is refused."""
        node = None
        for candidate in self.nodes.values():
            if candidate.content.kind == wire.Content.ELEMENT:
                element = await self._element(candidate)
                if element.dataframe.lazy_data.source_id == request.source_id:
                    node = candidate
        url = f"{self.base_url}/_blitnoi/blob/{self.applied.epoch}/dataframe"
        headers = {
            **self.headers,
            "content-type": "application/x-protobuf",
            "x-blitnoi-session": session_id or self.session_id,
            "x-blitnoi-ticket": self.ticket,
            "x-blitnoi-tab": self.tab,
            "x-blitnoi-node": str(node.key if node else 0),
            "x-blitnoi-generation": str(node.generation if node else 0),
        }

        def resolve() -> tuple[int, bytes]:
            post = urllib.request.Request(
                url, data=request.SerializeToString(), headers=headers, method="POST"
            )
            try:
                with urllib.request.urlopen(
                    post, timeout=60, context=self.context
                ) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as error:
                return error.code, b""

        status, body = await asyncio.get_running_loop().run_in_executor(None, resolve)
        if status != 200:
            return status, b""
        found = json.loads(body)
        reference = wire.PayloadReference(hash=found["hash"], url=found["url"])
        return status, await self._body(reference)


def _speaks_session(base_url: str, headers: dict[str, str], context) -> bool:
    """Whether the server is Blitnoï's: its host-config says so."""
    request = urllib.request.Request(f"{base_url}/_stcore/host-config", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10, context=context) as response:
            return b'"blitnoiSessionProtocol":true' in response.read().replace(
                b" ", b""
            )
    except OSError:
        return False


class MediaNames:
    """Media URLs by the order they appear in, for comparing two servers:
    Streamlit's name a file by its content, Blitnoï's session protocol by
    its content in the session's scope, with the session's proof (S-28).

    The ID of an element that shows a media file (`$$ID-<hash>-<key>`) is
    computed from its URL by both, so it is named by its order too, and
    given back as it was in the widget states the test sends."""

    URL = re.compile(
        r"/media/(?:[0-9a-f-]{36}/)?(?P<id>[0-9a-f]{16,64})(?:\.(?P<ext>\w+))?"
        r"(?:\?[^\s\"']*)?"
    )
    ID = re.compile(r"\$\$ID-(?P<hash>[0-9a-f]{32})-")

    def __init__(self) -> None:
        self.names: dict[str, int] = {}
        self.ids: dict[str, str] = {}
        self.original_ids: dict[str, str] = {}

    def _name(self, match: re.Match) -> str:
        name = f"/media/{self.names.setdefault(match['id'], len(self.names))}"
        return f"{name}.{match['ext']}" if match["ext"] else name

    def text(self, value: str) -> str:
        """`value` with its media URLs named by their order."""
        return self.URL.sub(self._name, value)

    def _id(self, value: str) -> str:
        match = self.ID.match(value)
        if match is None:
            return value
        named = self.ids.setdefault(match["hash"], f"media{len(self.ids):026}")
        renamed = f"$$ID-{named}-{value[match.end() :]}"
        self.original_ids[renamed] = value
        return renamed

    def message(self, message) -> bool:
        """Renames the media URLs in `message`, and the ID of a message that
        has one; whether it had one."""
        named = False
        for field, value in message.ListFields():
            if field.type == field.TYPE_STRING:
                items = list(value) if field.is_repeated else [value]
                renamed = [self.text(item) for item in items]
                if renamed != items:
                    named = True
                    if field.is_repeated:
                        value[:] = renamed
                    else:
                        setattr(message, field.name, renamed[0])
            elif field.type == field.TYPE_MESSAGE:
                if field.message_type.GetOptions().map_entry:
                    continue
                items = value if field.is_repeated else [value]
                for item in items:
                    named = self.message(item) or named
        id_field = message.DESCRIPTOR.fields_by_name.get("id")
        if named and id_field is not None and id_field.type == id_field.TYPE_STRING:
            message.id = self._id(message.id)
        return named

    def rename(self, raw: bytes) -> bytes:
        message = ForwardMsg.FromString(raw)
        self.message(message)
        return message.SerializeToString()

    def restore(self, back: BackMsg) -> BackMsg:
        """`back` with the IDs this renamed as the server gave them."""
        for state in back.rerun_script.widget_states.widgets:
            state.id = self.original_ids.get(state.id, state.id)
        return back


class _Streamlit:
    """Streamlit's socket, its media named as `MediaNames` names them."""

    def __init__(self, socket, media: MediaNames) -> None:
        self.socket = socket
        self.media = media

    async def send(self, message) -> None:
        back = message if isinstance(message, BackMsg) else BackMsg.FromString(message)
        await self.socket.send(self.media.restore(back).SerializeToString())

    async def recv(self) -> bytes:
        return self.media.rename(await self.socket.recv())

    def __aiter__(self):
        return self

    async def __anext__(self) -> bytes:
        try:
            return await self.recv()
        except websockets.ConnectionClosed:
            raise StopAsyncIteration from None

    async def close(self) -> None:
        await self.socket.close()


# pylint: disable-next=invalid-name
class connect:  # noqa: N801 (as websockets names it)
    """`websockets.connect(url, ...)` to `/_stcore/stream`, as a context
    manager or awaited: Streamlit's socket on Streamlit's server, a session
    protocol socket that speaks Streamlit's on Blitnoï's. The subprotocols
    name Streamlit's protocol, the XSRF token and the session to come back
    to, as Streamlit's frontend gives them. With `media_names`, media URLs
    come named by their order (`MediaNames`), on both servers."""

    def __init__(
        self,
        url: str,
        subprotocols: list[str] | None = None,
        origin: str | None = None,
        additional_headers: dict[str, str] | None = None,
        *,
        media_names: bool = False,
        expired_session_id: str = "",
        **options,
    ) -> None:
        self.url = url
        self.entries = list(subprotocols or ["streamlit"])
        self.origin = origin
        self.headers = additional_headers
        self.media_names = media_names
        self.expired_session_id = expired_session_id
        self.options = options
        self.socket = None

    async def _open(self):
        parts = urllib.parse.urlsplit(self.url)
        path = parts.path.removesuffix("_stcore/stream")
        scheme = "https" if parts.scheme == "wss" else "http"
        base_url = f"{scheme}://{parts.netloc}{path.rstrip('/')}"
        # What the browser's own requests carry too: its cookies, and the
        # assertion a gateway signs on each of them (docs/specs/gateway_contract.md).
        cookies = {
            key: value
            for key, value in dict(self.headers or {}).items()
            if key.lower() in {"cookie", "x-blitnoi-assertion"}
        }
        media = MediaNames() if self.media_names else None
        context = self.options.get("ssl") if scheme == "https" else None
        if context is True:
            context = None
        blitnoi = await asyncio.get_running_loop().run_in_executor(
            None, _speaks_session, base_url, cookies, context
        )
        if not blitnoi:
            raw = await websockets.connect(
                self.url,
                subprotocols=self.entries,
                origin=self.origin,
                additional_headers=self.headers,
                **self.options,
            )
            return _Streamlit(raw, media) if media else raw
        target = urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, path + "_blitnoi/session", parts.query, "")
        )
        session_id = self.entries[2] if len(self.entries) > 2 else None
        subprotocols = [SUBPROTOCOL, *self.entries[1:2]]
        known = _TICKETS.get(session_id or "")
        if known:
            # The session to resume, its ticket and its tab, as Blitnoï's
            # frontend names them on a reload (S-32).
            subprotocols = [SUBPROTOCOL, self.entries[1], session_id, *known]
        raw = await websockets.connect(
            target,
            subprotocols=subprotocols,
            origin=self.origin,
            additional_headers=self.headers,
            **self.options,
        )
        socket = SessionSocket(raw, base_url, cookies, context)
        socket.media = media
        try:
            await socket.hello(session_id, self.expired_session_id)
        except SessionRefused as error:
            await raw.close()
            if error.code != "unknown_client" or not known:
                raise
            # As Blitnoï's frontend does (patch 0029): when the server refuses
            # the session the page names, the page forgets it and starts anew.
            _TICKETS.pop(session_id or "", None)
            return await self._open()
        except BaseException:
            await raw.close()
            raise
        return socket

    def __await__(self):
        return self._open().__await__()

    async def __aenter__(self):
        self.socket = await self._open()
        return self.socket

    async def __aexit__(self, *_) -> None:
        await self.socket.close()


def applied_page_config(applied, config):
    """The page config a browser holds once it applies `config` to
    `applied`, as Streamlit's `App.handlePageConfigChanged` does: what a
    message leaves unset keeps its value, menu items add up."""
    result = (
        type(config)()
        if applied is None
        else type(config).FromString(applied.SerializeToString())
    )
    if config.title:
        result.title = config.title
    if config.favicon:
        result.favicon = config.favicon
    if config.layout != config.LAYOUT_UNSET:
        result.layout = config.layout
    if config.initial_sidebar_state != config.SIDEBAR_UNSET:
        result.initial_sidebar_state = config.initial_sidebar_state
    if config.HasField("initial_sidebar_width"):
        result.initial_sidebar_width.CopyFrom(config.initial_sidebar_width)
    if config.HasField("menu_items"):
        result.menu_items.MergeFrom(config.menu_items)
        if config.menu_items.clear_about_md:
            result.menu_items.about_section_md = ""
    return result


class _Websockets:
    """The websockets module but for `connect`."""

    def __init__(self, real, connect) -> None:
        self._real = real
        self.connect = connect

    def __getattr__(self, name: str):
        return getattr(self._real, name)


def websockets_module(real, *, media_names: bool = False) -> _Websockets:
    """`real`, the websockets module, with `connect` as this module's: what
    a test module that names `websockets.connect` takes instead."""
    return _Websockets(
        real,
        (lambda *args, **options: connect(*args, media_names=True, **options))
        if media_names
        else connect,
    )
