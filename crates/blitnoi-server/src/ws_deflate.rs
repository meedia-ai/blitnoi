// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! permessage-deflate (RFC 7692) on the `/_blitnoi/session` WebSocket, with
//! `server.enableWebsocketCompression`, as Streamlit's Uvicorn offers it.
//!
//! Tungstenite, which axum's WebSocket runs on, knows no extension: it fails
//! a connection whose frames set RSV1. A connection that negotiates the
//! extension goes through [`DeflateSocket`] instead, which frames RFC 6455 as
//! a server needs it, and hands [`crate::session_ws`] the same messages.
//!
//! The server keeps its compression context from one message to the next:
//! the deltas of a run repeat one another, and sent that way they take less
//! than half the bytes they take compressed one by one. That costs each
//! connection the compressor's state, 311 KiB with `miniz_oxide`, allocated
//! only when its first nonempty data message is sent. The
//! browser starts each of its messages afresh (`client_no_context_takeover`):
//! they are small, and the server keeps no decompressor between them.
//!
//! A connection without the extension goes through [`DeflateSocket`] too,
//! which then compresses nothing: tungstenite copies each message into a
//! buffer it never gives back, so that a connection that once carried a
//! dataframe of 400 KiB kept 400 KiB for as long as its tab stayed open.
//! Here a large message is written from the bytes the session holds, with
//! no copy and nothing kept, and a connection that has sent nothing between
//! two of the server's pings lets go of its buffers and of its compressor.

use std::collections::VecDeque;
use std::io;
use std::pin::Pin;
use std::task::{Context, Poll, ready};

use axum::body::Body;
use axum::extract::ws::{CloseFrame, Message, Utf8Bytes, WebSocket};
use axum::http::header::{
    CONNECTION, SEC_WEBSOCKET_ACCEPT, SEC_WEBSOCKET_EXTENSIONS, SEC_WEBSOCKET_PROTOCOL, UPGRADE,
};
use axum::http::{HeaderMap, HeaderValue, StatusCode};
use axum::response::Response;
use base64::Engine as _;
use bytes::{Buf as _, BufMut as _, Bytes, BytesMut};
use flate2::{Compress, Compression, Decompress, FlushCompress, FlushDecompress, Status};
use futures_util::{Sink, Stream};
use hyper::upgrade::{OnUpgrade, Upgraded};
use hyper_util::rt::TokioIo;
use sha1::{Digest as _, Sha1};
use tokio::io::{AsyncRead, AsyncWrite, ReadBuf};

const EXTENSION: &str = "permessage-deflate";

/// The trailer a sync flush ends with, which a sender takes off each message
/// and a receiver puts back (RFC 7692, section 7.2.1).
const TRAILER: [u8; 4] = [0x00, 0x00, 0xff, 0xff];

/// Fast compression: it runs on the connection's task, and a large message
/// gains little more from a slower level than the context already gives.
const LEVEL: u32 = 1;

/// What the socket reads at least at a time. The frontend's messages are
/// small; the buffer grows for a larger one.
const READ_CHUNK_BYTES: usize = 4 * 1024;

/// What the socket reads at most at a time.
const MAX_READ_BYTES: usize = 64 * 1024;

/// Frames waiting to be written, beyond which a send waits for the peer.
const WRITE_HIGH_WATER_BYTES: usize = 128 * 1024;

/// A buffer larger than this, once empty, is let go, so that a connection
/// that once carried a large message does not keep its room.
const KEPT_BUFFER_BYTES: usize = 64 * 1024;
/// Keep the small encoded deltas, not a large scratch buffer per viewer.
const KEPT_DEFLATE_BYTES: usize = 64 * 1024;

/// A message sent as it is, at least this large, is written from its own
/// bytes, which the session shares, rather than copied into the buffer.
const SHARED_PAYLOAD_BYTES: usize = 16 * 1024;
/// What of such a message goes into the buffer all the same, with its
/// header and the small frames before it: they leave in one write.
const SHARED_HEAD_BYTES: usize = 4 * 1024;

const OP_CONTINUATION: u8 = 0x0;
const OP_TEXT: u8 = 0x1;
const OP_BINARY: u8 = 0x2;
const OP_CLOSE: u8 = 0x8;
const OP_PING: u8 = 0x9;
const OP_PONG: u8 = 0xa;

const FIN: u8 = 0x80;
const RSV1: u8 = 0x40;
const RSV2_RSV3: u8 = 0x30;
const MASKED: u8 = 0x80;

/// A close frame's status: none was given (RFC 6455, section 7.1.5).
const NO_STATUS: u16 = 1005;

/// The extension, as the server agreed to it.
#[derive(Debug, PartialEq, Eq)]
pub(crate) struct Deflate {
    /// The browser asked the server to start each message afresh.
    server_no_context_takeover: bool,
}

impl Deflate {
    /// The extension the browser offers in `headers`, if the server can
    /// take one of its offers. Browsers offer
    /// `permessage-deflate; client_max_window_bits`.
    pub(crate) fn negotiate(headers: &HeaderMap) -> Option<Self> {
        headers
            .get_all(SEC_WEBSOCKET_EXTENSIONS)
            .iter()
            .filter_map(|value| value.to_str().ok())
            .flat_map(|value| value.split(','))
            .find_map(Self::accept_offer)
    }

    fn accept_offer(offer: &str) -> Option<Self> {
        let mut parts = offer.split(';').map(str::trim);
        if !parts.next()?.eq_ignore_ascii_case(EXTENSION) {
            return None;
        }
        let mut deflate = Self {
            server_no_context_takeover: false,
        };
        let mut seen = 0_u8;
        for param in parts {
            let (name, value) = match param.split_once('=') {
                Some((name, value)) => (name.trim(), Some(value.trim().trim_matches('"'))),
                None => (param, None),
            };
            let parameter = if name.eq_ignore_ascii_case("server_no_context_takeover") {
                1
            } else if name.eq_ignore_ascii_case("client_no_context_takeover") {
                2
            } else if name.eq_ignore_ascii_case("client_max_window_bits") {
                4
            } else if name.eq_ignore_ascii_case("server_max_window_bits") {
                8
            } else {
                return None;
            };
            // A parameter given twice declines the offer (section 7).
            if seen & parameter != 0 {
                return None;
            }
            #[expect(
                clippy::match_same_arms,
                reason = "one arm per parameter the server accepts, each with its reason"
            )]
            match (parameter, value) {
                (1, None) => deflate.server_no_context_takeover = true,
                // The browser starts each message afresh anyway.
                (2, None) => {}
                // Whatever window the browser compresses with, the server's
                // decompressor, with the largest, reads it.
                (4, None) => {}
                (4, Some(bits)) if window_bits(bits).is_some() => {}
                // The server's compressor only has the largest window.
                (8, Some("15")) => {}
                _ => return None,
            }
            seen |= parameter;
        }
        Some(deflate)
    }

    /// The `Sec-WebSocket-Extensions` of the server's answer.
    const fn response_header(&self) -> HeaderValue {
        HeaderValue::from_static(if self.server_no_context_takeover {
            "permessage-deflate; client_no_context_takeover; server_no_context_takeover"
        } else {
            "permessage-deflate; client_no_context_takeover"
        })
    }
}

fn window_bits(bits: &str) -> Option<u8> {
    bits.parse().ok().filter(|bits| (8..=15).contains(bits))
}

/// The `Sec-WebSocket-Accept` for the browser's `Sec-WebSocket-Key`
/// (RFC 6455, section 4.2.2).
#[expect(clippy::expect_used, reason = "base64 is a valid header value")]
fn accept_key(key: &[u8]) -> HeaderValue {
    let mut sha1 = Sha1::new();
    sha1.update(key);
    sha1.update(b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11");
    let accept = base64::engine::general_purpose::STANDARD.encode(sha1.finalize());
    HeaderValue::from_str(&accept).expect("base64 is a valid header value")
}

/// Upgrades the connection, with the extension when `deflate` has one, as
/// [`WebSocketUpgrade::on_upgrade`](axum::extract::ws::WebSocketUpgrade::on_upgrade)
/// does without: `callback` gets the socket once the browser has the answer
/// this returns.
#[expect(clippy::expect_used, reason = "the handshake's headers are valid")]
pub(crate) fn upgrade<C, F>(
    key: &HeaderValue,
    protocol: Option<HeaderValue>,
    on_upgrade: OnUpgrade,
    deflate: Option<&Deflate>,
    max_message_bytes: usize,
    callback: C,
) -> Response
where
    C: FnOnce(DeflateSocket<TokioIo<Upgraded>>) -> F + Send + 'static,
    F: Future<Output = ()> + Send + 'static,
{
    let reset = deflate.map(|deflate| deflate.server_no_context_takeover);
    tokio::spawn(async move {
        // As axum's: a connection that could not upgrade has nothing to serve.
        let Ok(upgraded) = on_upgrade.await else {
            return;
        };
        let io = TokioIo::new(upgraded);
        let socket = match reset {
            Some(reset) => DeflateSocket::new(io, max_message_bytes, reset),
            None => DeflateSocket::plain(io, max_message_bytes),
        };
        callback(socket).await;
    });
    let mut response = Response::builder()
        .status(StatusCode::SWITCHING_PROTOCOLS)
        .header(CONNECTION, "upgrade")
        .header(UPGRADE, "websocket")
        .header(SEC_WEBSOCKET_ACCEPT, accept_key(key.as_bytes()))
        .body(Body::empty())
        .expect("the handshake's headers are valid");
    if let Some(deflate) = deflate {
        response
            .headers_mut()
            .insert(SEC_WEBSOCKET_EXTENSIONS, deflate.response_header());
    }
    if let Some(protocol) = protocol {
        response
            .headers_mut()
            .insert(SEC_WEBSOCKET_PROTOCOL, protocol);
    }
    response
}

fn protocol_error(what: &'static str) -> axum::Error {
    axum::Error::new(io::Error::new(io::ErrorKind::InvalidData, what))
}

fn too_big() -> axum::Error {
    protocol_error("the message is larger than the server takes")
}

/// The data message being received, frame by frame.
struct Partial {
    text: bool,
    compressed: bool,
    payload: BytesMut,
}

/// A frame as the browser sent it, unmasked.
struct Frame {
    fin: bool,
    rsv1: bool,
    opcode: u8,
    payload: BytesMut,
}

/// A server's WebSocket. With permessage-deflate it compresses every data
/// message it sends, and reads compressed and plain messages alike;
/// without, it sends and reads them as they are.
#[expect(
    clippy::struct_excessive_bools,
    reason = "independent states of the connection, each a flag"
)]
pub(crate) struct DeflateSocket<S> {
    io: S,
    /// What was read and not parsed yet.
    read: BytesMut,
    /// Frames not written yet, which go after `shared`.
    write: BytesMut,
    /// What goes first, in order: the large messages sent as they are, as
    /// the bytes their session holds, each after the buffer that led to it.
    shared: VecDeque<Bytes>,
    /// The bytes of `shared`.
    shared_bytes: usize,
    message: Option<Partial>,
    /// The connection negotiated permessage-deflate.
    deflates: bool,
    /// A data message went since the server's last ping.
    sent_data: bool,
    compress: Option<Compress>,
    /// `server_no_context_takeover`: each message is compressed afresh.
    reset_after_message: bool,
    /// The compressed message, before it goes into `write`.
    deflated: Vec<u8>,
    max_message_bytes: usize,
    /// The answer to the last ping, while frames wait beyond the high
    /// water: a later ping replaces it (RFC 6455, section 5.5.3), so a
    /// browser that pings and never reads queues no more.
    pong: Option<BytesMut>,
    close_sent: bool,
    /// The writer waits for the connection to take its frames. The
    /// connection wakes only the last task that tried to write: the reader
    /// then leaves the frames it queued to the writer, rather than take its
    /// wakeup.
    writer_waiting: bool,
    /// Nothing more comes: the browser closed, the connection ended, or it
    /// broke the protocol.
    read_done: bool,
}

impl<S> DeflateSocket<S> {
    /// A connection with permessage-deflate.
    pub(crate) fn new(io: S, max_message_bytes: usize, reset_after_message: bool) -> Self {
        Self {
            deflates: true,
            ..Self::plain(io, max_message_bytes)
        }
        .resetting(reset_after_message)
    }

    const fn resetting(mut self, reset_after_message: bool) -> Self {
        self.reset_after_message = reset_after_message;
        self
    }

    /// A connection without extension: messages go as they are.
    pub(crate) fn plain(io: S, max_message_bytes: usize) -> Self {
        Self {
            io,
            read: BytesMut::with_capacity(READ_CHUNK_BYTES),
            write: BytesMut::new(),
            shared: VecDeque::new(),
            shared_bytes: 0,
            message: None,
            deflates: false,
            sent_data: false,
            compress: None,
            reset_after_message: false,
            deflated: Vec::new(),
            max_message_bytes,
            pong: None,
            close_sent: false,
            writer_waiting: false,
            read_done: false,
        }
    }

    /// The next frame in `read`, once it is all there.
    fn parse_frame(&mut self) -> Result<Option<Frame>, axum::Error> {
        let buf = &*self.read;
        let [first, second, rest @ ..] = buf else {
            return Ok(None);
        };
        let (first, second) = (*first, *second);
        if second & MASKED == 0 {
            return Err(protocol_error("a browser's frame is not masked"));
        }
        let (length, length_bytes): (u64, usize) = match second & 0x7f {
            126 => match rest.first_chunk::<2>() {
                Some(&bytes) => (u64::from(u16::from_be_bytes(bytes)), 2),
                None => return Ok(None),
            },
            127 => match rest.first_chunk::<8>() {
                Some(&bytes) => (u64::from_be_bytes(bytes), 8),
                None => return Ok(None),
            },
            length => (u64::from(length), 0),
        };
        let opcode = first & 0x0f;
        let control = opcode & 0x8 != 0;
        if control && (length > 125 || first & FIN == 0) {
            return Err(protocol_error("a control frame is fragmented or too long"));
        }
        let received = self
            .message
            .as_ref()
            .map_or(0, |message| message.payload.len());
        let length = usize::try_from(length)
            .ok()
            .filter(|&length| control || length <= self.max_message_bytes.saturating_sub(received))
            .ok_or_else(too_big)?;
        // Two bytes, the extended length, and the four of the mask.
        let header = length_bytes.saturating_add(6);
        let Some(total) = header
            .checked_add(length)
            .filter(|&total| total <= buf.len())
        else {
            // Room for the rest of the frame, read in large chunks, but not
            // taken on the word of a header alone.
            let missing = header
                .saturating_add(length)
                .saturating_sub(self.read.len());
            self.read.reserve(missing.min(MAX_READ_BYTES));
            return Ok(None);
        };
        let Some(&mask) = rest.get(length_bytes..).and_then(<[u8]>::first_chunk::<4>) else {
            return Ok(None);
        };
        let mut frame = self.read.split_to(total);
        frame.advance(header);
        unmask(&mut frame, mask);
        if first & RSV2_RSV3 != 0 {
            return Err(protocol_error("a frame sets RSV2 or RSV3"));
        }
        Ok(Some(Frame {
            fin: first & FIN != 0,
            rsv1: first & RSV1 != 0,
            opcode,
            payload: frame,
        }))
    }

    /// The message that `frame` completes, if any.
    fn receive_frame(&mut self, frame: Frame) -> Result<Option<Message>, axum::Error> {
        let Frame {
            fin,
            rsv1,
            opcode,
            payload,
        } = frame;
        if rsv1 && !matches!(opcode, OP_TEXT | OP_BINARY) {
            return Err(protocol_error(
                "RSV1 is set on a frame that starts no message",
            ));
        }
        if rsv1 && !self.deflates {
            return Err(protocol_error("RSV1 is set without an extension"));
        }
        let message = match opcode {
            OP_TEXT | OP_BINARY => {
                if self.message.is_some() {
                    return Err(protocol_error("a message starts inside another"));
                }
                Partial {
                    text: opcode == OP_TEXT,
                    compressed: rsv1,
                    payload,
                }
            }
            OP_CONTINUATION => {
                let Some(mut message) = self.message.take() else {
                    return Err(protocol_error("a continuation frame continues no message"));
                };
                message.payload.unsplit(payload);
                message
            }
            OP_CLOSE => return self.receive_close(&payload).map(Some),
            OP_PING => {
                // Answered as tungstenite answers: as soon as it can write,
                // the last ping only.
                if !self.close_sent {
                    self.pong = Some(payload.clone());
                    self.queue_pong();
                }
                return Ok(Some(Message::Ping(payload.freeze())));
            }
            OP_PONG => return Ok(Some(Message::Pong(payload.freeze()))),
            _ => return Err(protocol_error("a frame has an unknown opcode")),
        };
        if !fin {
            self.message = Some(message);
            return Ok(None);
        }
        let content = if message.compressed {
            inflate(&message.payload, self.max_message_bytes)?
        } else {
            message.payload.freeze()
        };
        if message.text {
            #[expect(
                clippy::map_err_ignore,
                reason = "the browser broke the protocol: what it did is all the server reports"
            )]
            let text = Utf8Bytes::try_from(content)
                .map_err(|_| protocol_error("a text message is not UTF-8"))?;
            Ok(Some(Message::Text(text)))
        } else {
            Ok(Some(Message::Binary(content)))
        }
    }

    /// The browser's close frame, which the server echoes, unless it sent
    /// its own already.
    fn receive_close(&mut self, payload: &[u8]) -> Result<Message, axum::Error> {
        self.read_done = true;
        let frame = match payload {
            [] => None,
            [_] => return Err(protocol_error("a close frame has half a status")),
            [high, low, reason @ ..] => {
                #[expect(
                    clippy::map_err_ignore,
                    reason = "the browser broke the protocol: what it did is all the server reports"
                )]
                let reason = std::str::from_utf8(reason)
                    .map_err(|_| protocol_error("a close reason is not UTF-8"))?;
                Some(CloseFrame {
                    code: u16::from_be_bytes([*high, *low]),
                    reason: Utf8Bytes::from(reason),
                })
            }
        };
        if !self.close_sent {
            let code = frame.as_ref().map_or(NO_STATUS, |frame| frame.code);
            self.send_close(code, "");
        }
        Ok(Message::Close(frame))
    }

    /// Queues the answer to the last ping, unless frames wait beyond the
    /// high water.
    fn queue_pong(&mut self) {
        if self.pending_bytes() < WRITE_HIGH_WATER_BYTES
            && let Some(pong) = self.pong.take()
        {
            self.put_frame(OP_PONG, false, &pong);
        }
    }

    /// Queues a close frame; nothing goes after it.
    fn send_close(&mut self, code: u16, reason: &str) {
        self.pong = None;
        let mut payload = Vec::with_capacity(reason.len().saturating_add(2));
        if code != NO_STATUS {
            payload.extend_from_slice(&code.to_be_bytes());
            payload.extend_from_slice(reason.as_bytes());
        }
        self.put_frame(OP_CLOSE, false, &payload);
        self.close_sent = true;
    }

    /// What waits to be written.
    fn pending_bytes(&self) -> usize {
        self.shared_bytes.saturating_add(self.write.len())
    }

    /// The server pings: a connection that sent no data since its last ping
    /// is idle, and lets go of what only sending needs. The next message
    /// starts a compression context of its own, as after a reset.
    fn release_if_idle(&mut self) {
        if std::mem::take(&mut self.sent_data) {
            return;
        }
        self.compress = None;
        self.deflated = Vec::new();
        if self.pending_bytes() == 0 {
            self.write = BytesMut::new();
        }
    }

    /// Queues a data message, compressed where the connection compresses.
    fn send_data(&mut self, opcode: u8, payload: &Bytes) -> Result<(), axum::Error> {
        self.sent_data = true;
        if !self.deflates {
            self.put_shared_frame(opcode, payload);
            return Ok(());
        }
        // An empty message goes as it is, which leaves the context alone.
        if payload.is_empty() {
            self.put_frame(opcode, false, payload);
            return Ok(());
        }
        let mut deflated = std::mem::take(&mut self.deflated);
        deflated.clear();
        // Pings, closes and empty messages need no compression context.
        let compress = self
            .compress
            .get_or_insert_with(|| Compress::new(Compression::new(LEVEL), false));
        deflate(compress, payload, &mut deflated)?;
        if self.reset_after_message {
            compress.reset();
        }
        self.put_frame(opcode, true, &deflated);
        if deflated.capacity() <= KEPT_DEFLATE_BYTES {
            self.deflated = deflated;
        }
        Ok(())
    }

    /// Queues a frame of the server: whole, never masked.
    fn put_frame(&mut self, opcode: u8, rsv1: bool, payload: &[u8]) {
        let first = FIN | if rsv1 { RSV1 } else { 0 } | opcode;
        self.write.reserve(payload.len().saturating_add(10));
        self.put_header(first, payload.len());
        self.write.extend_from_slice(payload);
    }

    /// Queues a data frame sent as it is. A large one keeps its bytes where
    /// they are: only its start is copied, after its header, so that the
    /// small frames before it and that start leave in one write.
    fn put_shared_frame(&mut self, opcode: u8, payload: &Bytes) {
        if payload.len() < SHARED_PAYLOAD_BYTES {
            self.put_frame(opcode, false, payload);
            return;
        }
        let (head, rest) = payload.split_at(SHARED_HEAD_BYTES);
        self.write.reserve(head.len().saturating_add(10));
        self.put_header(FIN | opcode, payload.len());
        self.write.extend_from_slice(head);
        let buffered = self.write.split().freeze();
        self.shared_bytes = self
            .shared_bytes
            .saturating_add(buffered.len())
            .saturating_add(rest.len());
        self.shared.push_back(buffered);
        self.shared.push_back(payload.slice(SHARED_HEAD_BYTES..));
    }

    /// Queues the header of an unmasked frame of `length` bytes.
    fn put_header(&mut self, first: u8, length: usize) {
        self.write.put_u8(first);
        if let Ok(length) = u8::try_from(length)
            && length <= 125
        {
            self.write.put_u8(length);
        } else if let Ok(length) = u16::try_from(length) {
            self.write.put_u8(126);
            self.write.put_u16(length);
        } else {
            self.write.put_u8(127);
            self.write
                .put_u64(u64::try_from(length).unwrap_or(u64::MAX));
        }
    }
}

impl<S: AsyncRead + AsyncWrite + Unpin> DeflateSocket<S> {
    /// Writes the frames queued, as far as the connection takes them.
    fn poll_write_out(&mut self, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        loop {
            self.queue_pong();
            if let Some(front) = self.shared.front_mut() {
                if front.is_empty() {
                    self.shared.pop_front();
                    continue;
                }
                let written = ready!(Pin::new(&mut self.io).poll_write(cx, front))?;
                if written == 0 {
                    return Poll::Ready(Err(io::ErrorKind::WriteZero.into()));
                }
                front.advance(written);
                self.shared_bytes = self.shared_bytes.saturating_sub(written);
                continue;
            }
            if self.write.is_empty() {
                break;
            }
            let written = ready!(Pin::new(&mut self.io).poll_write(cx, &self.write))?;
            if written == 0 {
                return Poll::Ready(Err(io::ErrorKind::WriteZero.into()));
            }
            self.write.advance(written);
        }
        // Advancing over sent bytes hides capacity at the allocation's start.
        // Reclaim without allocating to detect and release that large buffer.
        if self.write.capacity() > KEPT_BUFFER_BYTES
            || self.write.try_reclaim(KEPT_BUFFER_BYTES + 1)
        {
            self.write = BytesMut::new();
        }
        Poll::Ready(Ok(()))
    }

    /// Writes what the reader queued, unless the writer is waiting to: it
    /// writes it then.
    fn poll_write_from_reader(&mut self, cx: &mut Context<'_>) {
        if !self.writer_waiting && (self.pending_bytes() > 0 || self.pong.is_some()) {
            // The writer meets the same error on its next write.
            drop(self.poll_write_out(cx));
        }
    }

    /// Writes the frames queued for the writer, which waits if the
    /// connection does not take them yet.
    fn poll_write_from_writer(&mut self, cx: &mut Context<'_>) -> Poll<Result<(), axum::Error>> {
        let written = self.poll_write_out(cx);
        self.writer_waiting = written.is_pending();
        written.map_err(axum::Error::new)
    }

    /// Reads more of the connection into `read`; `false` when it ended.
    fn poll_read_more(&mut self, cx: &mut Context<'_>) -> Poll<io::Result<bool>> {
        let filled = self.read.len();
        let room = self
            .read
            .capacity()
            .saturating_sub(filled)
            .clamp(READ_CHUNK_BYTES, MAX_READ_BYTES);
        self.read.reserve(room);
        #[expect(clippy::indexing_slicing, reason = "the room was reserved above")]
        let mut buf = ReadBuf::uninit(&mut self.read.spare_capacity_mut()[..room]);
        let pointer = buf.filled().as_ptr();
        let result = Pin::new(&mut self.io).poll_read(cx, &mut buf);
        assert_eq!(
            pointer,
            buf.filled().as_ptr(),
            "the reader writes where it was told"
        );
        let read = buf.filled().len();
        ready!(result)?;
        // SAFETY: ReadBuf::filled contains exactly the initialized bytes the
        // reader wrote into this buffer's spare capacity. The pointer check
        // ensures the reader did not replace its destination. Pending/error
        // reads leave the original length intact.
        unsafe { self.read.advance_mut(read) };
        Poll::Ready(Ok(read > 0))
    }

    fn poll_next_message(
        &mut self,
        cx: &mut Context<'_>,
    ) -> Poll<Option<Result<Message, axum::Error>>> {
        loop {
            if self.read_done {
                return Poll::Ready(None);
            }
            let received = match self.parse_frame() {
                Ok(Some(frame)) => match self.receive_frame(frame) {
                    // A piece of a message: the next may be read already.
                    Ok(None) => continue,
                    received => received,
                },
                // Not all there yet: more is read.
                Ok(None) => Ok(None),
                Err(error) => Err(error),
            };
            match received {
                Ok(Some(message)) => {
                    // A pong or a close reply goes out at once, if it can.
                    self.poll_write_from_reader(cx);
                    return Poll::Ready(Some(Ok(message)));
                }
                Err(error) => {
                    self.read_done = true;
                    return Poll::Ready(Some(Err(error)));
                }
                Ok(None) => {}
            }
            match ready!(self.poll_read_more(cx)) {
                Ok(true) => {}
                // As tungstenite, whose stream ends with the connection.
                Ok(false) => {
                    self.read_done = true;
                    return Poll::Ready(None);
                }
                Err(error) => {
                    self.read_done = true;
                    return Poll::Ready(Some(Err(axum::Error::new(error))));
                }
            }
        }
    }
}

impl<S: AsyncRead + AsyncWrite + Unpin> Stream for DeflateSocket<S> {
    type Item = Result<Message, axum::Error>;

    fn poll_next(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        let this = &mut *self;
        // What the reader queued, and a slow browser held up, goes on.
        this.poll_write_from_reader(cx);
        this.poll_next_message(cx)
    }
}

impl<S: AsyncRead + AsyncWrite + Unpin> Sink<Message> for DeflateSocket<S> {
    type Error = axum::Error;

    fn poll_ready(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
        if self.pending_bytes() >= WRITE_HIGH_WATER_BYTES {
            ready!(self.poll_write_from_writer(cx))?;
        }
        Poll::Ready(Ok(()))
    }

    fn start_send(mut self: Pin<&mut Self>, item: Message) -> Result<(), Self::Error> {
        if self.close_sent {
            return Err(axum::Error::new(io::Error::new(
                io::ErrorKind::NotConnected,
                "the WebSocket is closed",
            )));
        }
        match item {
            Message::Binary(data) => self.send_data(OP_BINARY, &data)?,
            Message::Text(text) => self.send_data(OP_TEXT, &Bytes::from(text))?,
            Message::Ping(data) => {
                self.release_if_idle();
                self.put_frame(OP_PING, false, control_payload(&data));
            }
            Message::Pong(data) => self.put_frame(OP_PONG, false, control_payload(&data)),
            Message::Close(frame) => match frame {
                Some(frame) => self.send_close(frame.code, frame.reason.as_str()),
                None => self.send_close(NO_STATUS, ""),
            },
        }
        Ok(())
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
        ready!(self.poll_write_from_writer(cx))?;
        Pin::new(&mut self.io)
            .poll_flush(cx)
            .map_err(axum::Error::new)
    }

    fn poll_close(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
        // As tungstenite, closing sends a close frame.
        if !self.close_sent {
            self.send_close(NO_STATUS, "");
        }
        ready!(self.as_mut().poll_flush(cx))?;
        Pin::new(&mut self.io)
            .poll_shutdown(cx)
            .map_err(axum::Error::new)
    }
}

/// Unmask words without requiring the frame's payload to be aligned.
fn unmask(payload: &mut [u8], mask: [u8; 4]) {
    let key = u32::from_ne_bytes(mask);
    let (words, tail) = payload.as_chunks_mut::<4>();
    for word in words {
        let value = u32::from_ne_bytes(*word) ^ key;
        *word = value.to_ne_bytes();
    }
    for (byte, mask_byte) in tail.iter_mut().zip(mask) {
        *byte ^= mask_byte;
    }
}

/// Compresses `payload` into `out` as a message of the extension: raw
/// deflate, sync-flushed, without the trailer.
fn deflate(compress: &mut Compress, payload: &[u8], out: &mut Vec<u8>) -> Result<(), axum::Error> {
    let start = compress.total_in();
    // Repetitive payloads can shrink by orders of magnitude. Start bounded
    // and grow only if the encoder actually fills the output buffer.
    #[expect(
        clippy::integer_division,
        reason = "half the payload, rounded down, is only a first capacity"
    )]
    out.reserve((payload.len() / 2).saturating_add(64).min(32 * 1024));
    // Whether the compressor may hold output it could not give yet. A call
    // that finds some only gives it, and returns before the flush: room left
    // over is not enough, the call must also have started with none.
    let mut held = false;
    loop {
        // The codec's total only grows: the subtraction never saturates.
        let (consumed, rest) = split_taken(payload, compress.total_in().saturating_sub(start))?;
        // Feed the input without forcing a flush at each buffer boundary.
        // Flush once all input has been consumed, including any held output.
        let flushing = consumed == payload.len();
        compress
            .compress_vec(
                rest,
                out,
                if flushing {
                    FlushCompress::Sync
                } else {
                    FlushCompress::None
                },
            )
            .map_err(axum::Error::new)?;
        let (after, _) = split_taken(payload, compress.total_in().saturating_sub(start))?;
        let full = out.len() == out.capacity();
        // The flush is complete once all went in, nothing was held at the
        // start, and room was left over.
        if flushing && after == payload.len() && !held && !full {
            break;
        }
        held = full;
        if full {
            out.reserve(out.capacity().max(4096));
        }
    }
    // Sent cut short, a message would fail the connection in the browser.
    if !out.ends_with(&TRAILER) {
        return Err(axum::Error::new(io::Error::other(
            "a compressed message without its flush",
        )));
    }
    out.truncate(out.len().saturating_sub(TRAILER.len()));
    Ok(())
}

/// A control frame's payload: at most 125 bytes (RFC 6455, section 5.5).
fn control_payload(data: &[u8]) -> &[u8] {
    data.get(..125).unwrap_or(data)
}

/// How much of `input` a codec took, `taken` bytes from its start, and the
/// rest it has yet to take.
fn split_taken(input: &[u8], taken: u64) -> Result<(usize, &[u8]), axum::Error> {
    usize::try_from(taken)
        .ok()
        .and_then(|taken| Some((taken, input.get(taken..)?)))
        .ok_or_else(|| axum::Error::new(io::Error::other("a codec took more than its input")))
}

/// A message of the extension, decompressed; no larger than `max_bytes`.
fn inflate(payload: &[u8], max_bytes: usize) -> Result<Bytes, axum::Error> {
    // Each message starts afresh: `client_no_context_takeover`.
    let mut decompress = Decompress::new(false);
    // Compressed length does not predict decoded length. Bound the initial
    // reservation and grow only when the decoder fills it.
    let initial = payload.len().saturating_mul(4).clamp(64, 64 * 1024);
    let mut out = Vec::with_capacity(initial.min(max_bytes.saturating_add(1)));
    for input in [payload, &TRAILER[..]] {
        let start = decompress.total_in();
        loop {
            // The codec's total only grows: the subtraction never saturates.
            let (consumed, rest) = split_taken(input, decompress.total_in().saturating_sub(start))?;
            let produced = out.len();
            #[expect(
                clippy::map_err_ignore,
                reason = "the browser broke the protocol: what it did is all the server reports"
            )]
            let status = decompress
                .decompress_vec(rest, &mut out, FlushDecompress::Sync)
                .map_err(|_| protocol_error("a compressed message is corrupt"))?;
            if out.len() > max_bytes {
                return Err(too_big());
            }
            let (now_consumed, _) =
                split_taken(input, decompress.total_in().saturating_sub(start))?;
            // The browser ended the stream: what may follow is ignored.
            if status == Status::StreamEnd {
                return Ok(Bytes::from(out.into_boxed_slice()));
            }
            if now_consumed == input.len() && out.len() < out.capacity() {
                break;
            }
            if out.len() == out.capacity() {
                // One byte beyond the limit tells a message too big.
                let room = out
                    .capacity()
                    .max(4096)
                    // `out` is at most `max_bytes` here, checked above.
                    .min(max_bytes.saturating_add(1).saturating_sub(out.len()));
                out.reserve_exact(room);
            } else if now_consumed == consumed && out.len() == produced {
                return Err(protocol_error("a compressed message is corrupt"));
            } else {
                // The inflater moved on: the next pass takes what is left.
            }
        }
    }
    Ok(Bytes::from(out.into_boxed_slice()))
}

/// The `/_blitnoi/session` connection: Blitnoï's own framing, with or without
/// permessage-deflate, or tungstenite's where the handshake leaves no other
/// (HTTP/2, which has no `Sec-WebSocket-Key`).
pub(crate) enum Socket {
    Plain(WebSocket),
    Deflate(DeflateSocket<TokioIo<Upgraded>>),
}

impl Socket {
    pub(crate) const fn is_compressed(&self) -> bool {
        matches!(self, Self::Deflate(socket) if socket.deflates)
    }
}

impl Stream for Socket {
    type Item = Result<Message, axum::Error>;

    fn poll_next(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        match self.get_mut() {
            Self::Plain(socket) => Pin::new(socket).poll_next(cx),
            Self::Deflate(socket) => Pin::new(socket).poll_next(cx),
        }
    }
}

impl Sink<Message> for Socket {
    type Error = axum::Error;

    fn poll_ready(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
        match self.get_mut() {
            Self::Plain(socket) => Pin::new(socket).poll_ready(cx),
            Self::Deflate(socket) => Pin::new(socket).poll_ready(cx),
        }
    }

    fn start_send(self: Pin<&mut Self>, item: Message) -> Result<(), Self::Error> {
        match self.get_mut() {
            Self::Plain(socket) => Pin::new(socket).start_send(item),
            Self::Deflate(socket) => Pin::new(socket).start_send(item),
        }
    }

    fn poll_flush(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
        match self.get_mut() {
            Self::Plain(socket) => Pin::new(socket).poll_flush(cx),
            Self::Deflate(socket) => Pin::new(socket).poll_flush(cx),
        }
    }

    fn poll_close(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
        match self.get_mut() {
            Self::Plain(socket) => Pin::new(socket).poll_close(cx),
            Self::Deflate(socket) => Pin::new(socket).poll_close(cx),
        }
    }
}

#[cfg(test)]
mod tests {
    use futures_util::{SinkExt as _, StreamExt as _};
    use std::time::Duration;

    use tokio::io::{AsyncReadExt as _, AsyncWriteExt as _, DuplexStream};

    use super::*;

    const MAX: usize = 1 << 20;

    #[test]
    fn drained_large_write_allocations_are_released_after_partial_or_complete_writes() {
        struct Writer {
            output: Vec<u8>,
            chunk: usize,
            pending: bool,
        }
        impl AsyncRead for Writer {
            fn poll_read(
                self: Pin<&mut Self>,
                _: &mut Context<'_>,
                _: &mut ReadBuf<'_>,
            ) -> Poll<io::Result<()>> {
                Poll::Pending
            }
        }
        impl AsyncWrite for Writer {
            fn poll_write(
                mut self: Pin<&mut Self>,
                cx: &mut Context<'_>,
                buf: &[u8],
            ) -> Poll<io::Result<usize>> {
                if self.pending {
                    self.pending = false;
                    cx.waker().wake_by_ref();
                    return Poll::Pending;
                }
                let written = buf.len().min(self.chunk);
                self.output.extend_from_slice(&buf[..written]);
                self.pending = true;
                Poll::Ready(Ok(written))
            }
            fn poll_flush(self: Pin<&mut Self>, _: &mut Context<'_>) -> Poll<io::Result<()>> {
                Poll::Ready(Ok(()))
            }
            fn poll_shutdown(self: Pin<&mut Self>, _: &mut Context<'_>) -> Poll<io::Result<()>> {
                Poll::Ready(Ok(()))
            }
        }
        let payload = vec![b'x'; KEPT_BUFFER_BYTES + 17];
        let mut expected = vec![FIN | OP_BINARY, 127];
        expected.extend_from_slice(&u64::try_from(payload.len()).unwrap().to_be_bytes());
        expected.extend_from_slice(&payload);
        for chunk in [usize::MAX, 64 * 1024] {
            let io = Writer {
                output: Vec::new(),
                chunk,
                pending: false,
            };
            let mut socket = DeflateSocket::new(io, MAX, false);
            socket.put_frame(OP_BINARY, false, &payload);
            let mut cx = Context::from_waker(std::task::Waker::noop());
            loop {
                match Pin::new(&mut socket).poll_flush(&mut cx) {
                    Poll::Ready(result) => {
                        result.unwrap();
                        break;
                    }
                    Poll::Pending => assert!(!socket.write.is_empty()),
                }
            }
            assert_eq!(socket.io.output, expected);
            assert!(socket.write.is_empty());
            assert_eq!(socket.write.capacity(), 0);
            socket.put_frame(OP_PONG, false, b"ok");
            loop {
                if let Poll::Ready(result) = Pin::new(&mut socket).poll_flush(&mut cx) {
                    result.unwrap();
                    break;
                }
            }
            assert_eq!(
                &socket.io.output[expected.len()..],
                &[FIN | OP_PONG, 2, b'o', b'k']
            );
            assert!(socket.write.is_empty());
            assert!(socket.write.capacity() > 0);
        }
    }

    #[test]
    fn inflated_messages_obey_exact_limits_across_buffer_boundaries() {
        for length in [
            0, 1, 63, 64, 65, 4095, 4096, 4097, 65_535, 65_536, 65_537, MAX,
        ] {
            let payload = vec![b'x'; length];
            for level in [Compression::none(), Compression::fast()] {
                let mut compressed = Vec::new();
                deflate(&mut Compress::new(level, false), &payload, &mut compressed).unwrap();
                assert_eq!(inflate(&compressed, length).unwrap(), payload);
                assert_eq!(inflate(&compressed, usize::MAX).unwrap(), payload);
                if length > 0 {
                    assert!(inflate(&compressed, length - 1).is_err(), "length {length}");
                }
            }
        }
    }

    #[test]
    fn inflated_finished_streams_obey_the_limit() {
        let payload = vec![b'x'; 65_536];
        let mut compressed = Vec::with_capacity(payload.len() + 128);
        assert_eq!(
            Compress::new(Compression::none(), false)
                .compress_vec(&payload, &mut compressed, FlushCompress::Finish)
                .unwrap(),
            Status::StreamEnd
        );
        assert_eq!(inflate(&compressed, payload.len()).unwrap(), payload);
        inflate(&compressed, payload.len() - 1).unwrap_err();
    }

    #[test]
    fn word_masks_match_byte_masks_at_every_alignment_and_tail() {
        let mask = [0x37, 0xfa, 0x21, 0x3d];
        for offset in 0..8 {
            for length in 0..257 {
                let mut actual = vec![0xa5; offset + length];
                let mut expected = actual.clone();
                for (byte, key) in expected[offset..].iter_mut().zip(mask.iter().cycle()) {
                    *byte ^= key;
                }
                unmask(&mut actual[offset..], mask);
                assert_eq!(actual, expected, "offset {offset}, length {length}");
            }
        }
    }

    #[test]
    fn text_validation_shares_the_received_payload() {
        let mut socket = DeflateSocket::new((), MAX, false);
        let payload = BytesMut::from("Bonjour é 🦀".as_bytes());
        let pointer = payload.as_ptr();
        let Some(Message::Text(text)) = socket
            .receive_frame(Frame {
                fin: true,
                rsv1: false,
                opcode: OP_TEXT,
                payload,
            })
            .unwrap()
        else {
            panic!("expected text")
        };
        assert_eq!(text.as_str(), "Bonjour é 🦀");
        assert_eq!(text.as_str().as_ptr(), pointer);
    }

    #[test]
    fn compression_contexts_and_scratch_buffers_follow_data_demand() {
        let mut socket = DeflateSocket::new((), MAX, false);
        assert!(socket.compress.is_none());
        socket.put_frame(OP_PING, false, b"x");
        socket.send_data(OP_BINARY, &Bytes::new()).unwrap();
        assert!(socket.compress.is_none());
        socket
            .send_data(OP_BINARY, &Bytes::from(vec![b'a'; 800_000]))
            .unwrap();
        assert!(socket.compress.is_some());
        assert!(socket.deflated.capacity() <= KEPT_DEFLATE_BYTES);

        let mut state = 0x2545_f491_u32;
        let noise: Vec<_> = std::iter::repeat_with(|| {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            state.to_le_bytes()[0]
        })
        .take(128_000)
        .collect();
        socket.send_data(OP_BINARY, &Bytes::from(noise)).unwrap();
        assert_eq!(socket.deflated.capacity(), 0);
    }

    #[tokio::test]
    async fn an_idle_connection_lets_go_of_what_sending_needs() {
        let (mut socket, mut client) = socket();
        let data = Bytes::from(vec![b'a'; 100_000]);
        socket.send(Message::Binary(data.clone())).await.unwrap();
        server_frame(&mut client).await;
        assert!(socket.compress.is_some());
        // The first ping after data keeps everything: the connection is busy.
        socket.send(Message::Ping(Bytes::new())).await.unwrap();
        assert_eq!(server_frame(&mut client).await.0, FIN | OP_PING);
        assert!(socket.compress.is_some());
        // The next finds it idle.
        socket.send(Message::Ping(Bytes::new())).await.unwrap();
        assert_eq!(server_frame(&mut client).await.0, FIN | OP_PING);
        assert!(socket.compress.is_none());
        assert_eq!(socket.deflated.capacity(), 0);
        // And the message after starts a context the browser reads on.
        socket.send(Message::Binary(data.clone())).await.unwrap();
        let (first, mut payload) = server_frame(&mut client).await;
        assert_eq!(first, FIN | RSV1 | OP_BINARY);
        payload.extend_from_slice(&TRAILER);
        let mut out = Vec::with_capacity(data.len() + 1);
        Decompress::new(false)
            .decompress_vec(&payload, &mut out, FlushDecompress::Sync)
            .unwrap();
        assert_eq!(out, data);
    }

    fn plain_socket() -> (DeflateSocket<DuplexStream>, DuplexStream) {
        let (server, client) = tokio::io::duplex(4 * MAX);
        (DeflateSocket::plain(server, MAX), client)
    }

    #[tokio::test]
    async fn without_the_extension_messages_go_as_they_are() {
        let (mut socket, mut client) = plain_socket();
        let small = Bytes::from_static(b"delta");
        let large: Bytes = (0..200_000_u32).flat_map(u32::to_le_bytes).collect();
        let edge = Bytes::from(vec![7; SHARED_PAYLOAD_BYTES]);
        socket.feed(Message::Binary(small.clone())).await.unwrap();
        socket.feed(Message::Binary(large.clone())).await.unwrap();
        socket.feed(Message::Text("é".into())).await.unwrap();
        socket.feed(Message::Binary(edge.clone())).await.unwrap();
        socket.feed(Message::Binary(Bytes::new())).await.unwrap();
        socket.flush().await.unwrap();
        // In order, whole, and none compressed.
        assert_eq!(
            server_frame(&mut client).await,
            (FIN | OP_BINARY, small.to_vec())
        );
        assert_eq!(
            server_frame(&mut client).await,
            (FIN | OP_BINARY, large.to_vec())
        );
        assert_eq!(
            server_frame(&mut client).await,
            (FIN | OP_TEXT, "é".as_bytes().to_vec())
        );
        assert_eq!(
            server_frame(&mut client).await,
            (FIN | OP_BINARY, edge.to_vec())
        );
        assert_eq!(server_frame(&mut client).await, (FIN | OP_BINARY, vec![]));
        // The large messages were not copied: nothing of them is kept.
        assert_eq!(socket.pending_bytes(), 0);
        assert_eq!(socket.shared, VecDeque::new());
        assert!(socket.write.capacity() < SHARED_PAYLOAD_BYTES);
        assert!(socket.compress.is_none());

        // The browser's messages are read as they are, in pieces too.
        client
            .write_all(&client_frame(FIN | OP_BINARY, &large))
            .await
            .unwrap();
        assert_eq!(
            socket.next().await.unwrap().unwrap(),
            Message::Binary(large)
        );
        // A compressed frame was not agreed to.
        client
            .write_all(&client_frame(FIN | RSV1 | OP_BINARY, &[0xf2, 0x00]))
            .await
            .unwrap();
        socket.next().await.unwrap().unwrap_err();
        assert!(socket.next().await.is_none());
    }

    #[tokio::test]
    async fn a_shared_message_goes_whole_to_a_slow_browser() {
        // A pipe much smaller than the message: it leaves in many writes,
        // with a small frame queued behind it meanwhile.
        let (server, mut client) = tokio::io::duplex(1024);
        let mut socket = DeflateSocket::plain(server, MAX);
        let large: Bytes = (0..50_000_u32).flat_map(u32::to_le_bytes).collect();
        let sent = large.clone();
        let writer = tokio::spawn(async move {
            socket.feed(Message::Binary(sent)).await.unwrap();
            socket
                .feed(Message::Binary(Bytes::from_static(b"after")))
                .await
                .unwrap();
            socket.flush().await.unwrap();
            socket
        });
        assert_eq!(
            server_frame(&mut client).await,
            (FIN | OP_BINARY, large.to_vec())
        );
        assert_eq!(
            server_frame(&mut client).await,
            (FIN | OP_BINARY, b"after".to_vec())
        );
        let drained = writer.await.unwrap();
        assert_eq!(drained.pending_bytes(), 0);
    }

    #[tokio::test]
    async fn pending_reads_preserve_the_initialized_prefix() {
        let (mut socket, mut client) = socket();
        let frame = client_frame(FIN | OP_TEXT, "Bonjour é 🦀".as_bytes());
        let mut context = Context::from_waker(std::task::Waker::noop());
        assert!(Pin::new(&mut socket).poll_next(&mut context).is_pending());
        assert!(socket.read.is_empty());
        client.write_all(&frame[..3]).await.unwrap();
        assert!(Pin::new(&mut socket).poll_next(&mut context).is_pending());
        assert_eq!(&*socket.read, &frame[..3]);
        client.write_all(&frame[3..]).await.unwrap();
        assert_eq!(
            socket.next().await.unwrap().unwrap(),
            Message::Text("Bonjour é 🦀".into())
        );
    }

    fn offer(value: &'static str) -> Option<Deflate> {
        let mut headers = HeaderMap::new();
        headers.insert(SEC_WEBSOCKET_EXTENSIONS, HeaderValue::from_static(value));
        Deflate::negotiate(&headers)
    }

    /// A frame as a browser sends it: masked.
    fn client_frame(first: u8, payload: &[u8]) -> Vec<u8> {
        let mask = [0x37, 0xfa, 0x21, 0x3d];
        let mut frame = vec![first];
        match payload.len() {
            length @ 0..=125 => frame.push(MASKED | u8::try_from(length).unwrap()),
            length @ 126..=0xffff => {
                frame.push(MASKED | 0x7e);
                frame.extend_from_slice(&u16::try_from(length).unwrap().to_be_bytes());
            }
            length => {
                frame.push(MASKED | 0x7f);
                frame.extend_from_slice(&u64::try_from(length).unwrap().to_be_bytes());
            }
        }
        frame.extend_from_slice(&mask);
        frame.extend(payload.iter().zip(mask.iter().cycle()).map(|(b, k)| b ^ k));
        frame
    }

    /// The next frame the server sent: its first byte and its payload.
    async fn server_frame(client: &mut DuplexStream) -> (u8, Vec<u8>) {
        let mut head = [0; 2];
        client.read_exact(&mut head).await.unwrap();
        assert_eq!(head[1] & MASKED, 0, "a server's frame is never masked");
        let length = match head[1] & 0x7f {
            126 => usize::from(client.read_u16().await.unwrap()),
            127 => usize::try_from(client.read_u64().await.unwrap()).unwrap(),
            length => usize::from(length),
        };
        let mut payload = vec![0; length];
        client.read_exact(&mut payload).await.unwrap();
        (head[0], payload)
    }

    fn socket() -> (DeflateSocket<DuplexStream>, DuplexStream) {
        let (server, client) = tokio::io::duplex(4 * MAX);
        (DeflateSocket::new(server, MAX, false), client)
    }

    #[test]
    fn browsers_offers_are_taken() {
        let taken = Some(Deflate {
            server_no_context_takeover: false,
        });
        // Chrome's and Firefox's offer.
        assert_eq!(offer("permessage-deflate; client_max_window_bits"), taken);
        assert_eq!(offer("Permessage-Deflate"), taken);
        assert_eq!(
            offer("permessage-deflate; CLIENT_MAX_WINDOW_BITS; Server_Max_Window_Bits=\"15\""),
            taken
        );
        assert_eq!(
            offer("permessage-deflate; client_max_window_bits=10; server_max_window_bits=15"),
            taken
        );
        assert_eq!(
            offer("permessage-deflate; server_no_context_takeover"),
            Some(Deflate {
                server_no_context_takeover: true
            })
        );
        assert_eq!(
            offer("permessage-deflate").unwrap().response_header(),
            "permessage-deflate; client_no_context_takeover"
        );
    }

    #[test]
    fn offers_the_server_cannot_keep_are_declined() {
        assert_eq!(
            offer("permessage-deflate; client_max_window_bits; CLIENT_MAX_WINDOW_BITS"),
            None
        );
        // Its compressor has no smaller window than 15 bits.
        assert_eq!(offer("permessage-deflate; server_max_window_bits=12"), None);
        assert_eq!(offer("permessage-deflate; client_max_window_bits=16"), None);
        assert_eq!(offer("permessage-deflate; unknown"), None);
        assert_eq!(
            offer("permessage-deflate; client_max_window_bits; client_max_window_bits"),
            None
        );
        assert_eq!(offer("x-webkit-deflate-frame"), None);
        // A later offer the server can keep.
        assert!(
            offer("permessage-deflate; server_max_window_bits=10, permessage-deflate").is_some()
        );
    }

    #[test]
    fn the_accept_key_is_rfc_6455s() {
        assert_eq!(
            accept_key(b"dGhlIHNhbXBsZSBub25jZQ=="),
            "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
        );
    }

    #[tokio::test]
    async fn rfc_7692s_messages_are_read() {
        let (mut socket, mut client) = socket();
        // "Hello", compressed, whole and in two frames (section 7.2.3.1),
        // then not compressed (section 7.2.3.3).
        let hello = [0xf2, 0x48, 0xcd, 0xc9, 0xc9, 0x07, 0x00];
        let mut frames = client_frame(FIN | RSV1 | OP_TEXT, &hello);
        frames.extend(client_frame(RSV1 | OP_TEXT, &hello[..3]));
        frames.extend(client_frame(FIN | OP_CONTINUATION, &hello[3..]));
        frames.extend(client_frame(FIN | OP_BINARY, b"Hello"));
        client.write_all(&frames).await.unwrap();
        for _ in 0..2 {
            assert_eq!(
                socket.next().await.unwrap().unwrap(),
                Message::Text("Hello".into())
            );
        }
        assert_eq!(
            socket.next().await.unwrap().unwrap(),
            Message::Binary(Bytes::from_static(b"Hello"))
        );
    }

    #[tokio::test]
    async fn sent_messages_share_their_context() {
        let (mut socket, mut client) = socket();
        let delta = b"{\"element\": {\"markdown\": {\"body\": \"Hello\"}}, \"index\": [0, 1]}";
        socket
            .send(Message::Binary(Bytes::from_static(delta)))
            .await
            .unwrap();
        socket
            .send(Message::Binary(Bytes::from_static(delta)))
            .await
            .unwrap();
        socket.send(Message::Binary(Bytes::new())).await.unwrap();
        // The browser's side: one decompressor for the connection.
        let mut decompress = Decompress::new(false);
        let mut sizes = Vec::new();
        for _ in 0..2 {
            let (first, mut payload) = server_frame(&mut client).await;
            assert_eq!(first, FIN | RSV1 | OP_BINARY);
            sizes.push(payload.len());
            payload.extend_from_slice(&TRAILER);
            let mut out = Vec::with_capacity(1024);
            decompress
                .decompress_vec(&payload, &mut out, FlushDecompress::Sync)
                .unwrap();
            assert_eq!(out, delta);
        }
        // The second refers to the first.
        assert!(sizes[1].saturating_mul(4) < sizes[0], "{sizes:?}");
        // An empty message goes as it is.
        assert_eq!(
            server_frame(&mut client).await,
            (FIN | OP_BINARY, Vec::new())
        );
    }

    #[tokio::test]
    async fn large_messages_go_whole() {
        let (mut socket, mut client) = socket();
        let data: Vec<u8> = (0..200_000_u32).flat_map(u32::to_le_bytes).collect();
        socket
            .send(Message::Binary(data.clone().into()))
            .await
            .unwrap();
        let (first, mut payload) = server_frame(&mut client).await;
        assert_eq!(first, FIN | RSV1 | OP_BINARY);
        payload.extend_from_slice(&TRAILER);
        let mut out = Vec::with_capacity(data.len() + 1);
        Decompress::new(false)
            .decompress_vec(&payload, &mut out, FlushDecompress::Sync)
            .unwrap();
        assert_eq!(out, data);

        // And from the browser, in a frame read in many pieces.
        let mut compress = Compress::new(Compression::none(), false);
        let mut deflated = Vec::new();
        deflate(&mut compress, &data, &mut deflated).unwrap();
        assert!(deflated.len() > 65_536);
        client
            .write_all(&client_frame(FIN | RSV1 | OP_BINARY, &deflated))
            .await
            .unwrap();
        assert_eq!(
            socket.next().await.unwrap().unwrap(),
            Message::Binary(data.into())
        );
    }

    #[tokio::test]
    async fn messages_that_fill_the_first_buffer_go_whole() {
        // Base64 of pseudo-random bytes takes three quarters of its size
        // compressed: from about 58.5 KB, more than the first buffer holds,
        // and the compressor gives the rest over two calls.
        let mut state: u64 = 1;
        let alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
        let text: Vec<u8> = std::iter::repeat_with(|| {
            state = state
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            alphabet[usize::try_from(state >> 58).unwrap()]
        })
        .take(64_000)
        .collect();
        for length in (56_000..64_000).step_by(250) {
            // A new connection each: the context would shrink a repeat.
            let (mut socket, mut client) = socket();
            let data = &text[..length];
            socket
                .send(Message::Binary(Bytes::copy_from_slice(data)))
                .await
                .unwrap();
            let (first, mut payload) = server_frame(&mut client).await;
            assert_eq!(first, FIN | RSV1 | OP_BINARY);
            payload.extend_from_slice(&TRAILER);
            let mut out = Vec::with_capacity(length + 1);
            Decompress::new(false)
                .decompress_vec(&payload, &mut out, FlushDecompress::Sync)
                .unwrap();
            assert_eq!(out, data, "{length} bytes");
        }
    }

    /// How long a slow browser's exchange may take: Miri interprets a
    /// hundredfold slower.
    const PATIENCE: Duration = Duration::from_secs(if cfg!(miri) { 500 } else { 5 });

    #[tokio::test]
    async fn a_ping_does_not_leave_a_waiting_writer_asleep() {
        // A browser that reads slowly: the connection takes 64 bytes at a time.
        let (server, mut client) = tokio::io::duplex(64);
        let (mut sink, mut stream) = DeflateSocket::new(server, MAX, false).split();
        // Noise, which compression leaves as large.
        let mut state = 0x2545_f491_u32;
        let noise: Vec<u8> = std::iter::repeat_with(|| {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            state.to_le_bytes()[0]
        })
        .take(20_000)
        .collect();
        let mut writer = tokio::spawn(async move {
            sink.send(Message::Binary(noise.into())).await.unwrap();
        });
        tokio::task::yield_now().await;
        assert!(!writer.is_finished());
        // The writer waits for the browser to read, when a ping comes.
        client
            .write_all(&client_frame(FIN | OP_PING, b"x"))
            .await
            .unwrap();
        assert!(matches!(stream.next().await, Some(Ok(Message::Ping(_)))));
        let drained = async {
            let mut chunk = [0; 1024];
            loop {
                tokio::select! {
                    written = &mut writer => break written.unwrap(),
                    read = client.read(&mut chunk) => assert!(read.unwrap() > 0),
                }
            }
        };
        tokio::time::timeout(PATIENCE, drained)
            .await
            .expect("the writer was woken");
    }

    #[tokio::test]
    async fn a_browser_that_pings_and_never_reads_queues_one_pong() {
        // The connection takes 64 bytes, and the browser reads none.
        let (server, mut client) = tokio::io::duplex(64);
        let mut socket = DeflateSocket::new(server, MAX, false);
        let ping = |index: usize| format!("{index:0125}").into_bytes();
        let pings: Vec<u8> = (0..10_000)
            .flat_map(|index| client_frame(FIN | OP_PING, &ping(index)))
            .collect();
        let sending = tokio::spawn(async move {
            client.write_all(&pings).await.unwrap();
            client
        });
        for _ in 0..10_000 {
            assert!(matches!(socket.next().await, Some(Ok(Message::Ping(_)))));
        }
        let mut returned = sending.await.unwrap();
        assert!(socket.write.len() < WRITE_HIGH_WATER_BYTES + 128);

        // The last ping is answered, once the browser reads.
        let last = async {
            loop {
                let (first, payload) = server_frame(&mut returned).await;
                assert_eq!(first, FIN | OP_PONG);
                if payload == ping(9_999) {
                    break;
                }
            }
        };
        let (flushed, ()) =
            tokio::time::timeout(PATIENCE, async { tokio::join!(socket.flush(), last) })
                .await
                .expect("the last pong went");
        flushed.unwrap();
    }

    #[tokio::test]
    async fn pings_are_answered_and_closes_echoed() {
        let (mut socket, mut client) = socket();
        let mut frames = client_frame(FIN | OP_PING, b"ping");
        frames.extend(client_frame(FIN | OP_CLOSE, &[0x03, 0xe9]));
        client.write_all(&frames).await.unwrap();
        assert_eq!(
            socket.next().await.unwrap().unwrap(),
            Message::Ping(Bytes::from_static(b"ping"))
        );
        assert_eq!(
            server_frame(&mut client).await,
            (FIN | OP_PONG, b"ping".to_vec())
        );
        assert_eq!(
            socket.next().await.unwrap().unwrap(),
            Message::Close(Some(CloseFrame {
                code: 1001,
                reason: "".into()
            }))
        );
        assert_eq!(
            server_frame(&mut client).await,
            (FIN | OP_CLOSE, vec![0x03, 0xe9])
        );
        assert!(socket.next().await.is_none());
        assert!(socket.send(Message::Binary(Bytes::new())).await.is_err());
    }

    #[tokio::test]
    async fn a_close_the_server_sends_stops_its_messages() {
        let (mut socket, mut client) = socket();
        socket
            .send(Message::Close(Some(CloseFrame {
                code: 1009,
                reason: "".into(),
            })))
            .await
            .unwrap();
        assert_eq!(
            server_frame(&mut client).await,
            (FIN | OP_CLOSE, vec![0x03, 0xf1])
        );
        assert!(socket.send(Message::Binary(Bytes::new())).await.is_err());
        // The browser's answer is not answered again.
        client
            .write_all(&client_frame(FIN | OP_CLOSE, &[0x03, 0xf1]))
            .await
            .unwrap();
        assert!(matches!(
            socket.next().await,
            Some(Ok(Message::Close(Some(_))))
        ));
        drop(socket);
        let mut rest = Vec::new();
        client.read_to_end(&mut rest).await.unwrap();
        assert_eq!(rest, Vec::<u8>::new());
    }

    async fn fails(frames: &[u8]) {
        let (mut socket, mut client) = socket();
        client.write_all(frames).await.unwrap();
        socket.next().await.unwrap().unwrap_err();
        assert!(socket.next().await.is_none());
    }

    #[tokio::test]
    async fn broken_frames_fail_the_connection() {
        // Not masked.
        fails(&[FIN | OP_BINARY, 0x01, 0x00]).await;
        fails(&client_frame(FIN | RSV1 | 0x10 | OP_BINARY, b"x")).await;
        fails(&client_frame(FIN | RSV1 | OP_PING, b"")).await;
        fails(&client_frame(OP_PING, b"")).await;
        fails(&client_frame(FIN | 0x3, b"")).await;
        fails(&client_frame(FIN | OP_CONTINUATION, b"")).await;
        let mut started_twice = client_frame(OP_BINARY, b"a");
        started_twice.extend(client_frame(FIN | OP_BINARY, b"b"));
        fails(&started_twice).await;
        // RSV1 on a continuation.
        let mut continued = client_frame(RSV1 | OP_BINARY, &[0xf2]);
        continued.extend(client_frame(FIN | RSV1 | OP_CONTINUATION, &[0x00]));
        fails(&continued).await;
        fails(&client_frame(FIN | RSV1 | OP_BINARY, b"not deflate at all")).await;
        fails(&client_frame(FIN | OP_TEXT, &[0xff])).await;
        fails(&client_frame(FIN | OP_CLOSE, &[0x03])).await;
    }

    #[tokio::test]
    async fn messages_beyond_the_limit_fail_the_connection() {
        // Too long as it comes, even before it all came.
        let mut header = vec![FIN | OP_BINARY, MASKED | 127];
        header.extend_from_slice(&(u64::try_from(MAX).unwrap() + 1).to_be_bytes());
        header.extend_from_slice(&[0; 4]);
        fails(&header).await;
        // Too long once decompressed: 64 MiB of zeros, deflated.
        let mut compress = Compress::new(Compression::best(), false);
        let mut bomb = Vec::new();
        deflate(&mut compress, &vec![0; 64 * MAX], &mut bomb).unwrap();
        assert!(bomb.len().saturating_mul(4) < MAX);
        fails(&client_frame(FIN | RSV1 | OP_BINARY, &bomb)).await;
    }
}
