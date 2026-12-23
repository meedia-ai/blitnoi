// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Ordered session transport with separate state, outcome and effect cursors.
use crate::observe::Traffic;
use crate::script::LeaseRefused;
use crate::session::{Admission, App, Parked, Session};
use crate::session_replica::{MEMORY, Replica, ReplicaState, SnapshotRetention};
use crate::ws_deflate::Socket;
use axum::extract::ws::Message;
use blitnoi_delta::{Error, Flow, MemoryLease, SnapshotTransfer, wire};
use blitnoi_proto::{BackMsg, back_msg};
use bytes::Bytes;
use futures_util::{SinkExt as _, StreamExt as _};
use prost::Message as _;
use std::collections::{HashSet, VecDeque};
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::mpsc;
use tokio::time::Instant;

use crate::session_checkpoint::BUILD;
/// The identity of the frontend build the server serves, which the page
/// carries in a `<meta>` and the browser echoes in `Hello`: a page from
/// another build is told so, instead of retrying a protocol it may not speak.
static FRONTEND_BUILD: std::sync::OnceLock<String> = std::sync::OnceLock::new();

pub fn configure_frontend_build(identity: String) {
    // The build is configured once at start; a later call keeps the first.
    drop(FRONTEND_BUILD.set(identity));
}

fn frontend_build() -> Option<&'static str> {
    FRONTEND_BUILD.get().map(String::as_str)
}

fn ack_timeout() -> Duration {
    Duration::from_secs(crate::session_limits::protocol_limits().ack_timeout_secs)
}
fn update_batch_size() -> usize {
    crate::session_limits::protocol_limits().update_batch_size
}

/// The batch size, as a count of versions.
fn update_batch_versions() -> u64 {
    u64::try_from(update_batch_size()).unwrap_or(u64::MAX)
}
fn update_batch_delay() -> Duration {
    Duration::from_millis(crate::session_limits::protocol_limits().update_batch_delay_ms)
}
fn update_keep_delay() -> Duration {
    Duration::from_millis(crate::session_limits::protocol_limits().update_keep_delay_ms)
}

#[derive(Default)]
struct UpdateBatch {
    /// When the first change pending at `armed_for` was seen.
    armed_at: Option<Instant>,
    wake: Option<Instant>,
    /// The sent version whose pending changes `armed_at` was armed for.
    armed_for: Option<u64>,
}

impl UpdateBatch {
    fn finishes(update: &wire::Update) -> bool {
        update.operations.iter().any(|operation| {
            matches!(
                operation.change,
                Some(wire::operation::Change::RunFinished(_))
            )
        })
    }

    /// Whether the update changes what the browser shows: anything but keeps.
    fn visible(update: &wire::Update) -> bool {
        update
            .operations
            .iter()
            .any(|operation| !matches!(operation.change, Some(wire::operation::Change::Keep(_))))
    }

    /// When the pending batch is due: the batch delay from its first change,
    /// or the keep delay while it holds nothing visible (S-12). A visible
    /// change arriving later shortens the wait to the batch delay from that
    /// first change, which has usually passed: it is sent at once.
    fn deadline(&self, visible: bool) -> Option<Instant> {
        let delay = if visible {
            update_batch_delay()
        } else {
            update_keep_delay().max(update_batch_delay())
        };
        // A delay past the clock's range holds nothing: the batch goes now.
        self.armed_at?.checked_add(delay)
    }

    /// Whether a batch not yet due can be held without composing it: nothing
    /// forces a flush (size, a frame's worth of bytes, an effect barrier, the
    /// run's end) and the deadline has not passed. The first change of a
    /// burst starts the deadline (S-12): a run that ends within it reaches
    /// the browser as one frame, from its start to its idle status, which the
    /// browser renders once. `visible` is whether the pending changes include
    /// anything but keeps.
    fn held(&mut self, base_version: u64, forced: bool, visible: bool) -> bool {
        if forced {
            return false;
        }
        let now = Instant::now();
        if self.armed_for != Some(base_version) {
            // The first change pending at this sent version: due a delay on.
            self.armed_for = Some(base_version);
            self.armed_at = Some(now);
        }
        if let Some(deadline) = self.deadline(visible).filter(|deadline| *deadline > now) {
            self.wake = Some(deadline);
            return true;
        }
        false
    }

    fn defer(&mut self, update: &wire::Update, through: u64, effect_barrier: bool) -> bool {
        #[expect(
            clippy::expect_used,
            reason = "the tree composes every update with its revision"
        )]
        let version = update.revision.as_ref().expect("composed revision").version;
        let full = version.saturating_sub(update.base_version) >= update_batch_versions()
            || version < through;
        if !full
            && !effect_barrier
            && !Self::finishes(update)
            && let Some(deadline) = self
                .deadline(Self::visible(update))
                .filter(|deadline| *deadline > Instant::now())
        {
            self.wake = Some(deadline);
            return true;
        }
        false
    }

    const fn sent(&mut self) {
        // The next batch's deadline starts with its first change.
        self.armed_for = None;
        self.armed_at = None;
        self.wake = None;
    }
}

enum Lane {
    Outcome,
    Effect,
}
struct Control {
    lane: Lane,
    cursor: u64,
    bytes: usize,
}
#[expect(
    clippy::struct_excessive_bools,
    reason = "independent flags of the transport connection"
)]
struct Connection {
    memory: MemoryLease,
    generation: u64,
    flow: Flow,
    limits: wire::Limits,
    client: String,
    effect_sent: u64,
    outcome_sent: u64,
    controls: VecDeque<Control>,
    control_bytes: usize,
    snapshot: Option<SnapshotTransfer>,
    snapshot_id: u64,
    last_ack: Instant,
    snapshot_required: bool,
    /// The last revision sent before a resynchronization reset the flow: an
    /// acknowledgement the browser sent before it saw the new snapshot names
    /// a revision of that superseded baseline, which is not an error.
    superseded: Option<wire::Revision>,
    heartbeat_pending: bool,
    batch: UpdateBatch,
    rate: CommandRate,
    /// The browser asked for its connection to be closed
    /// (`debug_disconnect`), which the server does only in development mode
    /// and e2e tests.
    disconnect_requested: bool,
    /// With `pushed_content`, which the browser offered, the bodies of new
    /// references go on the socket ahead of their update: the hashes this
    /// connection pushed, which it references from then on without their
    /// body.
    pushed: Option<HashSet<String>>,
    /// Whether this connection's peer is remote (using WebSocket compression),
    /// so external payloads not pushed on the socket are pre-compressed in
    /// Brotli while the update travels.
    compresses_payloads: bool,
    /// Frames already counted against the credit, sent before anything else:
    /// the bodies an update references, then the update.
    ready: VecDeque<Bytes>,
}

/// Token bucket over admitted commands (S-20): one token per command,
/// refilled at the configured rate, a burst of twice the rate. An empty
/// bucket delays reading the connection rather than losing the command.
struct CommandRate {
    tokens: f64,
    refill: Instant,
}

impl CommandRate {
    fn new(rate: f64, now: Instant) -> Self {
        Self {
            tokens: rate * 2.0,
            refill: now,
        }
    }

    /// How long to wait before the next command so that admission stays
    /// within `rate` per second; zero while the burst allows it.
    fn delay(&mut self, now: Instant, rate: f64) -> Duration {
        let elapsed = now.saturating_duration_since(self.refill).as_secs_f64();
        self.refill = now;
        self.tokens = elapsed.mul_add(rate, self.tokens).min(rate * 2.0);
        if self.tokens >= 1.0 {
            self.tokens -= 1.0;
            return Duration::ZERO;
        }
        let wait = (1.0 - self.tokens) / rate;
        self.tokens = 0.0;
        let delay = Duration::from_secs_f64(wait);
        // Reserve the token for this command. Its waiting time must not
        // refill a second token for the command immediately behind it.
        self.refill = now.checked_add(delay).unwrap_or(now);
        delay
    }
}

struct Packet {
    message: Message,
    _memory: MemoryLease,
}

impl Packet {
    const fn len(&self) -> usize {
        match &self.message {
            Message::Binary(bytes) => bytes.len(),
            Message::Text(_) | Message::Ping(_) | Message::Pong(_) | Message::Close(_) => 0,
        }
    }
}

/// The frames one turn of the connection has ready, written with one flush.
/// Flushed one by one, an update and the effect behind it, or the outcome
/// and the update behind it, each went in TCP segments of their own; after
/// an idle connection Linux sends ten segments before the first
/// acknowledgement, and the eleventh frame of a run waited a round trip
/// more than its bytes need (the writer of the inherited protocol batches
/// for the same reason, `ws.rs`).
type Burst = Vec<Packet>;
/// How many pushed hashes a connection remembers before it forgets them all.
const PUSHED_HASHES: usize = 16 * 1024;
const BURST_PACKETS: usize = 128;
const BURST_BYTES: usize = 256 * 1024;

impl Connection {
    #[expect(
        clippy::too_many_lines,
        reason = "the steps of a handshake, in the order they are taken"
    )]
    fn hello(
        replica: &Replica,
        session: &Session,
        hello: wire::Hello,
    ) -> Result<(Self, wire::Welcome), Error> {
        let rejected = if !hello.versions.contains(&1) {
            Some(Error::UnsupportedVersion)
        } else if !hello.app_build.is_empty()
            && frontend_build().is_some_and(|served| served != hello.app_build)
        {
            Some(Error::IncompatibleBuild)
        } else if hello.tab_id.is_empty()
            || hello.tab_id.len() > 128
            || hello.capabilities.len() > 32
            || hello.app_build.len() > 128
        {
            Some(Error::InvalidMessage)
        } else {
            None
        };
        if let Some(error) = rejected {
            crate::session_metrics::count(crate::session_metrics::CONNECTIONS, "rejected");
            crate::session_metrics::count(crate::session_metrics::REFUSALS, "hello");
            return Err(error);
        }
        let mut state = replica.lock();
        state.reserve_work(hello.encoded_len())?;
        if !state.tab.is_empty() && state.tab != hello.tab_id {
            return Err(Error::UnknownClient);
        }
        if !hello.session_id.is_empty() && hello.session_id != session.id().as_ref() {
            return Err(Error::UnknownClient);
        }
        let unknown_client = !hello.client_instance_id.is_empty()
            && state.commands.accepted(&hello.client_instance_id).is_none();
        let recovered = state.durable_fence > 1 && (state.generation == 0 || unknown_client);
        let recovered_outcomes = if recovered {
            state
                .recovered_outcomes
                .get(&hello.client_instance_id)
                .cloned()
                .unwrap_or_default()
        } else {
            vec![]
        };
        if unknown_client && !recovered {
            return Err(Error::UnknownClient);
        }
        let generation = state
            .generation
            .checked_add(1)
            .ok_or(Error::RevisionExhausted)?;
        let mut limits = state.limits;
        if let Some(requested) = hello.limits {
            if requested.credit_bytes != 0 {
                limits.credit_bytes = limits.credit_bytes.min(requested.credit_bytes);
            }
            if requested.frame_bytes != 0 {
                limits.frame_bytes = limits.frame_bytes.min(requested.frame_bytes);
            }
            if requested.snapshot_bytes != 0 {
                limits.snapshot_bytes = limits.snapshot_bytes.min(requested.snapshot_bytes);
            }
        }
        if limits.credit_bytes < 16 * 1024
            || limits.frame_bytes < 1024
            || u64::from(limits.frame_bytes) > limits.credit_bytes
        {
            return Err(Error::InvalidMessage);
        }
        // Validate limits and reserve connection memory before changing the
        // tab, client incarnation or generation of a resumable session.
        let memory = MEMORY.reserve(16 * 1024)?;
        if recovered && state.generation == 0 {
            // The freshly restored replica already owns an unused incarnation.
        } else if !unknown_client && !hello.client_instance_id.is_empty() {
            state.client = hello.client_instance_id;
        } else if !state.tab.is_empty() {
            let client = uuid::Uuid::new_v4().to_string();
            state.commands.register(client.clone())?;
            state.client = client;
        } else {
            // The first hello of a fresh replica keeps the client it was made with.
        }
        state.tab = hello.tab_id;
        state.generation = generation;
        // Updates compose from the revision the browser is welcomed at.
        state.tree.seal();
        let current = state.tree.revision();
        let applied = hello.applied.filter(|revision| {
            revision.epoch == current.epoch && revision.version <= current.version
        });
        // Replay what the log covers when it is cheaper than the page itself;
        // a longer gap, or one the log no longer covers, uses a snapshot (S-22).
        let snapshot_required = match &applied {
            None => current.version != 0,
            Some(revision) => state
                .tree
                .replay_cost(revision)
                .is_none_or(|cost| cost > state.tree.logical_bytes()),
        };
        let applied = applied.unwrap_or_else(|| wire::Revision {
            epoch: current.epoch.clone(),
            version: 0,
        });
        // The welcome names the retained sequences: those past retention go
        // now, not at the next tick, so the browser is not told to wait on one.
        state.commands.expire(replica.now());
        let effect = state.tree.handled_effect();
        let outcome = state
            .commands
            .handled(&state.client)
            .ok_or(Error::UnknownClient)?;
        // A reconnection cannot acknowledge packets the new connection has not
        // sent. Existing server cursors form its baseline; retransmission is safe.
        let push_bodies = hello.capabilities.iter().any(|c| c == "pushed_content");
        // Widget values larger than a frame go apart from their commands, to
        // a browser that offered it (session_values).
        let values_apart = hello.capabilities.iter().any(|c| c == "value_references");
        limits.value_bytes = replica
            .app
            .upgrade()
            .filter(|_| values_apart)
            .map_or(0, |app| {
                u64::try_from(crate::session_values::max_value_bytes(&app)).unwrap_or(u64::MAX)
            });
        let welcome = wire::Welcome {
            protocol_version: 1,
            capabilities: {
                let mut capabilities = vec![
                    "byte_credit".to_owned(),
                    "snapshot_staging".to_owned(),
                    "http_content".to_owned(),
                    "http_dataframes".to_owned(),
                ];
                // Widget patches are negotiated: only a browser that offered
                // them sends them, and only then are they accepted (R-11).
                if hello.capabilities.iter().any(|c| c == "widget_patch") {
                    capabilities.push("widget_patch".to_owned());
                }
                if push_bodies {
                    capabilities.push("pushed_content".to_owned());
                }
                if values_apart {
                    capabilities.push("value_references".to_owned());
                }
                capabilities
            },
            session_id: session.id().to_string(),
            client_instance_id: state.client.clone(),
            connection_generation: state.generation,
            current: Some(current),
            accepted_seq: state.commands.accepted(&state.client).unwrap_or(0),
            retained_seqs: state.commands.retained(&state.client),
            limits: Some(limits),
            runtime_ready: state.tree.runtime_ready() && !state.recovering,
            runtime_rebuilding: state.recovering || (!state.tree.runtime_ready() && state.running),
            durable_acceptance: false,
            app_build: BUILD.into(),
            ticket: replica.ticket.clone(),
            handled_effect: effect,
            handled_outcome: outcome,
            recovered,
            recovered_outcomes,
        };
        crate::session_metrics::count(crate::session_metrics::CONNECTIONS, "welcomed");
        Ok((
            Self {
                memory,
                generation: state.generation,
                flow: Flow::new(
                    applied,
                    state.generation,
                    usize::try_from(limits.credit_bytes).unwrap_or(usize::MAX),
                ),
                limits,
                client: state.client.clone(),
                effect_sent: effect,
                outcome_sent: outcome,
                controls: VecDeque::new(),
                control_bytes: 0,
                snapshot: None,
                snapshot_id: 0,
                last_ack: Instant::now(),
                snapshot_required,
                superseded: None,
                heartbeat_pending: false,
                rate: CommandRate::new(command_rate(), Instant::now()),
                batch: UpdateBatch::default(),
                disconnect_requested: false,
                pushed: push_bodies.then(HashSet::new),
                compresses_payloads: false,
                ready: VecDeque::new(),
            },
            welcome,
        ))
    }
    fn encode(&self, message: wire::server_frame::Message) -> Bytes {
        wire::ServerFrame {
            connection_generation: self.generation,
            message: Some(message),
        }
        .encode_to_vec()
        .into()
    }
    /// The frames of the bodies `update` references that this connection
    /// has not pushed yet, to a browser that offered `pushed_content`: each
    /// within a frame, all within what the credit leaves beside the update's
    /// `size`. A body left out is fetched over HTTP, as without the
    /// capability.
    fn bodies(&mut self, state: &ReplicaState, update: &wire::Update, size: usize) -> Vec<Bytes> {
        let references = update
            .operations
            .iter()
            .filter_map(|operation| match &operation.change {
                Some(
                    wire::operation::Change::Insert(node) | wire::operation::Change::Replace(node),
                ) => node.content.as_ref(),
                _ => None,
            });
        let Some(pushed) = self.pushed.as_mut() else {
            if self.compresses_payloads {
                for reference in references.flat_map(|content| &content.payloads) {
                    if let Some(blob) = state.tree.payload(&reference.hash) {
                        crate::session_payload::precompress(&blob);
                    }
                }
            }
            return Vec::new();
        };
        let frame_bytes = usize::try_from(self.limits.frame_bytes).unwrap_or(usize::MAX);
        let mut available = usize::try_from(self.limits.credit_bytes)
            .unwrap_or(usize::MAX)
            .saturating_sub(self.flow.outstanding_bytes())
            .saturating_sub(self.control_bytes)
            .saturating_sub(size);
        // The set only spares bytes: a browser that lost a body fetches it.
        if pushed.len() >= PUSHED_HASHES {
            pushed.clear();
        }
        let mut frames = Vec::new();
        for reference in references.flat_map(|content| &content.payloads) {
            if pushed.contains(&reference.hash) {
                continue;
            }
            let Some(blob) = state.tree.payload(&reference.hash) else {
                continue;
            };
            // Larger than a frame or than the credit left, it is not encoded.
            if blob.bytes.len() >= frame_bytes.min(available) {
                if self.compresses_payloads {
                    crate::session_payload::precompress(&blob);
                }
                continue;
            }
            let frame: Bytes = wire::ServerFrame {
                connection_generation: self.generation,
                message: Some(wire::server_frame::Message::PayloadBody(
                    wire::PayloadBody {
                        hash: reference.hash.clone(),
                        data: blob.bytes.clone(),
                    },
                )),
            }
            .encode_to_vec()
            .into();
            if frame.len() > frame_bytes || frame.len() > available {
                if self.compresses_payloads {
                    crate::session_payload::precompress(&blob);
                }
                continue;
            }
            available = available.saturating_sub(frame.len());
            pushed.insert(reference.hash.clone());
            frames.push(frame);
        }
        frames
    }
    fn frame_bytes(&self) -> usize {
        usize::try_from(self.limits.frame_bytes).unwrap_or(usize::MAX)
    }
    fn credit(&self, bytes: usize) -> bool {
        self.flow
            .outstanding_bytes()
            .saturating_add(self.control_bytes)
            .saturating_add(bytes)
            <= usize::try_from(self.limits.credit_bytes).unwrap_or(usize::MAX)
            && self.controls.len() < 4096
            && bytes <= self.frame_bytes()
    }
    fn control(
        &mut self,
        message: wire::server_frame::Message,
        lane: Lane,
        cursor: u64,
    ) -> Result<Option<Bytes>, Error> {
        let bytes = self.encode(message);
        if bytes.len() > self.frame_bytes() {
            return Err(Error::ResourceExhausted);
        }
        if !self.credit(bytes.len()) {
            return Ok(None);
        }
        if self.control_bytes == 0 && self.flow.outstanding_bytes() == 0 {
            self.last_ack = Instant::now();
        }
        self.control_bytes = self.control_bytes.saturating_add(bytes.len());
        self.controls.push_back(Control {
            lane,
            cursor,
            bytes: bytes.len(),
        });
        Ok(Some(bytes))
    }
    fn next(&mut self, replica: &Replica) -> Result<Option<Packet>, Error> {
        self.memory.resize(
            self.controls
                .capacity()
                .saturating_mul(256)
                .saturating_add(self.flow.retained_bytes().saturating_mul(4))
                .saturating_add(self.ready.iter().map(Bytes::len).sum::<usize>())
                .saturating_add(16 * 1024),
        )?;
        let initial_reservation = self.ready.front().map_or_else(
            || {
                self.frame_bytes()
                    .saturating_mul(4)
                    .saturating_add(64 * 1024)
            },
            |bytes| bytes.len().saturating_add(256),
        );
        let mut memory = MEMORY.reserve(initial_reservation)?;
        let bytes = self.next_state(&mut replica.lock())?;
        let Some(bytes) = bytes else {
            return Ok(None);
        };
        memory.resize(bytes.len().saturating_add(256))?;
        Ok(Some(Packet {
            message: Message::Binary(bytes),
            _memory: memory,
        }))
    }

    #[expect(
        clippy::too_many_lines,
        reason = "the frames by priority, the first that is due going out"
    )]
    fn next_state(&mut self, state: &mut ReplicaState) -> Result<Option<Bytes>, Error> {
        self.batch.wake = None;
        if state.generation != self.generation {
            return Err(Error::StaleConnection);
        }
        if let Some(error) = state.fault {
            return Err(error);
        }
        if let Some(bytes) = self.ready.pop_front() {
            return Ok(Some(bytes));
        }
        if self.heartbeat_pending {
            self.heartbeat_pending = false;
            return Ok(Some(
                self.encode(wire::server_frame::Message::Heartbeat(true)),
            ));
        }
        if let Some(snapshot) = self.snapshot.as_mut() {
            return Ok(snapshot
                .next_chunk()
                .map(|chunk| self.encode(wire::server_frame::Message::SnapshotChunk(chunk))));
        }
        if let Some(outcome) = state.commands.next_outcome(&self.client, self.outcome_sent) {
            let cursor = outcome.delivery_seq;
            if let Some(bytes) = self.control(
                wire::server_frame::Message::Outcome(outcome),
                Lane::Outcome,
                cursor,
            )? {
                self.outcome_sent = cursor;
                return Ok(Some(bytes));
            }
        }
        let (next_effect, due) = match state.tree.next_effect(self.effect_sent)? {
            Some(effect) => (
                Some(effect.after_version),
                (effect.after_version <= self.flow.sent_version())
                    .then(|| state.tree.outgoing_effect(effect)),
            ),
            None => (None, None),
        };
        if let Some(effect) = due {
            let cursor = effect.seq;
            if let Some(bytes) = self.control(
                wire::server_frame::Message::Effect(effect),
                Lane::Effect,
                cursor,
            )? {
                self.effect_sent = cursor;
                return Ok(Some(bytes));
            }
        }
        let base = self.flow.sent_revision();
        let has_effects = next_effect.is_some();
        let through = next_effect.unwrap_or_else(|| state.tree.revision().version);
        // Wait for the effect's credit rather than replacing its target first.
        if through <= base.version && !self.snapshot_required {
            return Ok(None);
        }
        if self.snapshot_required || base != state.tree.revision() {
            // Composing and encoding a batch costs its elements: a batch that
            // is not due yet is held without, which a run of a thousand
            // elements asks a thousand times.
            if !self.snapshot_required {
                let current = state.tree.revision().version;
                let frame = self.frame_bytes().saturating_sub(64);
                let forced = current.saturating_sub(base.version) >= update_batch_versions()
                    || has_effects
                    || state.tree.boundary_version() > base.version
                    || state
                        .tree
                        .replay_cost(&base)
                        .is_none_or(|bytes| bytes > frame);
                let visible = state.tree.visible_version() > base.version;
                if self.batch.held(base.version, forced, visible) {
                    return Ok(None);
                }
            }
            if !self.snapshot_required
                && let Some(update) = state.tree.compose_batch(
                    &base,
                    through,
                    update_batch_size(),
                    self.frame_bytes().saturating_sub(64),
                )
            {
                let frame = wire::ServerFrame {
                    connection_generation: self.generation,
                    message: Some(wire::server_frame::Message::Update(update)),
                };
                #[expect(
                    clippy::unreachable,
                    reason = "the frame was made with this update just above"
                )]
                let Some(wire::server_frame::Message::Update(framed)) = frame.message.as_ref()
                else {
                    unreachable!("update frame")
                };
                let size = frame.encoded_len();
                if self.credit(size) && self.flow.can_send(size) {
                    if self.batch.defer(framed, through, has_effects) {
                        return Ok(None);
                    }
                    if self.control_bytes == 0 && self.flow.outstanding_bytes() == 0 {
                        self.last_ack = Instant::now();
                    }
                    let bodies = self.bodies(state, framed, size);
                    let pushed = bodies.iter().map(Bytes::len).sum::<usize>();
                    self.flow.sent(framed, size.saturating_add(pushed))?;
                    self.batch.sent();
                    self.ready.extend(bodies);
                    self.ready.push_back(frame.encode_to_vec().into());
                    return Ok(self.ready.pop_front());
                }
                if size <= self.frame_bytes() {
                    return Ok(None);
                }
            }
            // An explicit snapshot barrier starts after previous updates have
            // been applied. Outcome receipts continue to free their own credit.
            if self.flow.outstanding_bytes() != 0 {
                return Ok(None);
            }
            let available = self
                .limits
                .credit_bytes
                .saturating_sub(u64::try_from(self.control_bytes).unwrap_or(u64::MAX));
            if available < 1024 {
                return Ok(None);
            }
            // The snapshot carries referenced bodies as references: what it
            // copies is the page without them.
            let memory = MEMORY.reserve(
                state
                    .tree
                    .logical_bytes()
                    .saturating_sub(state.tree.payload_bytes())
                    .saturating_add(state.tree.effect_bytes())
                    .saturating_mul(8)
                    .saturating_add(4096),
            )?;
            // Updates after the snapshot compose from its revision.
            state.tree.seal();
            let mut lease = state.tree.snapshot();
            lease.snapshot.effects.clear();
            lease.snapshot.outcomes.clear();
            let data: Bytes = lease.snapshot.encode_to_vec().into();
            self.snapshot_id = self
                .snapshot_id
                .checked_add(1)
                .ok_or(Error::RevisionExhausted)?;
            let limits = wire::Limits {
                credit_bytes: available,
                ..self.limits
            };
            let transfer =
                SnapshotTransfer::new(self.snapshot_id, state.tree.revision(), data, &limits)?;
            let begin = transfer.begin.clone();
            state.snapshot = Some(Arc::new(SnapshotRetention {
                lease,
                _memory: memory,
            }));
            self.snapshot = Some(transfer);
            self.last_ack = Instant::now();
            crate::session_metrics::count(crate::session_metrics::CONNECTIONS, "snapshot_transfer");
            return Ok(Some(
                self.encode(wire::server_frame::Message::SnapshotBegin(begin)),
            ));
        }
        Ok(None)
    }
    fn acknowledge(&mut self, state: &mut ReplicaState, ack: wire::Ack) -> Result<(), Error> {
        let revision = ack.applied.ok_or(Error::InvalidAck)?;
        // Validate both control lanes before committing any lane:
        // a regressing cursor must not release state or effect data.
        if ack.handled_effect < state.tree.handled_effect()
            || ack.handled_effect > self.effect_sent
            || ack.handled_outcome
                < state
                    .commands
                    .handled(&self.client)
                    .ok_or(Error::UnknownClient)?
            || ack.handled_outcome > self.outcome_sent
        {
            return Err(Error::InvalidAck);
        }
        let outstanding = self
            .flow
            .outstanding_bytes()
            .saturating_add(self.control_bytes);
        let progressed =
            if let Some(snapshot) = self
                .snapshot
                .as_ref()
                .filter(|s| s.begin.revision.as_ref() == Some(&revision))
            {
                if !snapshot.complete() {
                    return Err(Error::InvalidAck);
                }
                self.flow.snapshot_applied(&revision)?;
                state.tree.release_log_through(&revision);
                self.snapshot = None;
                self.snapshot_required = false;
                self.superseded = None;
                state.snapshot = None;
                true
            } else if self.superseded.as_ref().is_some_and(|sent| {
                revision.epoch == sent.epoch && revision.version <= sent.version
            }) {
                // Its state lane releases nothing the new flow holds; its control
                // lanes still count.
                false
            } else {
                self.flow.acknowledge(self.generation, &revision)?;
                state.tree.release_log_through(&revision);
                false
            };
        state.tree.acknowledge_effects(ack.handled_effect)?;
        state
            .commands
            .acknowledge(&self.client, ack.handled_outcome)?;
        self.controls.retain(|packet| {
            let handled = match packet.lane {
                Lane::Effect => ack.handled_effect,
                Lane::Outcome => ack.handled_outcome,
            };
            if packet.cursor <= handled {
                self.control_bytes = self.control_bytes.saturating_sub(packet.bytes);
                false
            } else {
                true
            }
        });
        if progressed
            || self
                .flow
                .outstanding_bytes()
                .saturating_add(self.control_bytes)
                < outstanding
        {
            self.last_ack = Instant::now();
        }
        Ok(())
    }

    /// Admits a command of the browser, or fails it alone: beyond the
    /// pending limits or the memory budget, behind a stale patch, or for a
    /// value sent apart that the server does not hold.
    fn command(
        &mut self,
        replica: &Replica,
        state: &mut ReplicaState,
        command: wire::Command,
    ) -> Result<(), Error> {
        if command.client_instance_id != self.client {
            return Err(Error::UnknownClient);
        }
        let admission = blitnoi_delta::Commands::admission_bytes(&command)?;
        let seq = command.seq;
        let disconnect = matches!(
            command.request,
            Some(wire::command::Request::DebugDisconnect(_))
        );
        let behind_stale = state.commands.behind_stale(&command);
        let references = (!command.values.is_empty()).then(|| command.values.clone());
        // A command the process cannot hold fails alone, with
        // `resource_exhausted`, as one beyond the pending limits
        // does: its session goes on.
        let admitted = if state.reserve_work(admission).is_ok() {
            state.commands.admit(command, replica.now())
        } else {
            crate::session_metrics::count(crate::session_metrics::REFUSALS, "memory");
            state
                .commands
                .refuse(command, "resource_exhausted", replica.now())
        };
        match admitted {
            // A gap is this command's failure, not the connection's:
            // the browser learns the sequence the server expects.
            Err(Error::SequenceGap) => {
                state
                    .commands
                    .reject(&self.client, seq, "sequence_gap", replica.now())?;
            }
            Err(error) => return Err(error),
            Ok(blitnoi_delta::Admission::New(outcome))
                if outcome.status != i32::from(wire::command_outcome::Status::Accepted) =>
            {
                crate::session_metrics::count(crate::session_metrics::COMMANDS, "refused");
            }
            // Not queued behind a run: a control the connection
            // carries out itself, done once it is admitted.
            // Sent before the browser handled a stale rejection:
            // it sends this one again behind the repaired patch.
            Ok(blitnoi_delta::Admission::New(_)) if behind_stale => {
                state.commands.finish(
                    &self.client,
                    seq,
                    wire::command_outcome::Status::Rejected,
                    "behind_stale",
                    replica.now(),
                )?;
            }
            Ok(blitnoi_delta::Admission::New(_)) if disconnect => {
                state.commands.finish(
                    &self.client,
                    seq,
                    wire::command_outcome::Status::Completed,
                    "",
                    replica.now(),
                )?;
                self.disconnect_requested = true;
            }
            // The values it sent apart, which it holds until it runs.
            Ok(blitnoi_delta::Admission::New(_)) => {
                if let Some(references) = references {
                    let now = replica.now();
                    let client = self.client.clone();
                    if let Err(code) = state.values.attach(&client, seq, &references, now) {
                        crate::session_metrics::count(crate::session_metrics::VALUES, code);
                        state.commands.finish(
                            &client,
                            seq,
                            wire::command_outcome::Status::Rejected,
                            code,
                            now,
                        )?;
                    } else {
                        crate::session_metrics::count(
                            crate::session_metrics::COMMANDS,
                            "with_values",
                        );
                    }
                }
            }
            Ok(blitnoi_delta::Admission::Duplicate(_)) => {}
        }
        Ok(())
    }

    fn receive(&mut self, replica: &Replica, frame: wire::ClientFrame) -> Result<(), Error> {
        if frame.connection_generation != self.generation {
            return Err(Error::StaleConnection);
        }
        let mut state = replica.lock();
        if state.generation != self.generation {
            return Err(Error::StaleConnection);
        }
        match frame.message.ok_or(Error::InvalidMessage)? {
            wire::client_frame::Message::Ack(ack) => self.acknowledge(&mut state, ack)?,
            wire::client_frame::Message::SnapshotAck(ack) => {
                let snapshot = self.snapshot.as_mut().ok_or(Error::InvalidAck)?;
                let staged = snapshot.staged_bytes();
                snapshot.acknowledge(&ack)?;
                if snapshot.staged_bytes() > staged {
                    self.last_ack = Instant::now();
                }
            }
            wire::client_frame::Message::Command(command) => {
                self.command(replica, &mut state, command)?;
            }
            wire::client_frame::Message::Heartbeat(_) => self.heartbeat_pending = true,
            wire::client_frame::Message::Resynchronize(_) => {
                // Reset only the connection's baseline; the new snapshot carries
                // the authoritative epoch and cannot commit before staging.
                let sent = self.flow.sent_revision();
                if self.superseded.as_ref().is_none_or(|previous| {
                    previous.epoch != sent.epoch || previous.version < sent.version
                }) {
                    self.superseded = Some(sent);
                }
                self.flow = Flow::new(
                    wire::Revision {
                        epoch: state.tree.revision().epoch,
                        version: 0,
                    },
                    self.generation,
                    usize::try_from(self.limits.credit_bytes).unwrap_or(usize::MAX),
                );
                self.snapshot = None;
                self.snapshot_required = true;
                // An update of the superseded baseline, and its bodies, would
                // only be discarded by the browser.
                self.ready.clear();
                state.snapshot = None;
            }
            wire::client_frame::Message::Hello(_) => return Err(Error::InvalidMessage),
        }
        drop(state);
        Ok(())
    }

    fn command_delay(&mut self) -> Duration {
        let delay = self.rate.delay(Instant::now(), command_rate());
        if !delay.is_zero() {
            crate::session_metrics::count(crate::session_metrics::COMMANDS, "rate_delayed");
        }
        delay
    }
}

// At most 100,000, as validated.
fn command_rate() -> f64 {
    let rate = crate::session_limits::protocol_limits().command_rate_per_sec;
    f64::from(u32::try_from(rate).unwrap_or(u32::MAX))
}

/// Writes each burst with one flush, until the socket fails or the
/// connection stops sending; counts the frames it writes in `traffic`.
async fn write_bursts<S>(
    sink: &mut S,
    receiver: &mut mpsc::Receiver<Burst>,
    traffic: Option<&Traffic>,
) where
    S: futures_util::Sink<Message> + Unpin,
{
    while let Some(burst) = receiver.recv().await {
        for packet in burst {
            if let (Some(traffic), Message::Binary(frame)) = (traffic, &packet.message) {
                traffic.sent(frame.len());
            }
            if sink.feed(packet.message).await.is_err() {
                return;
            }
        }
        if sink.flush().await.is_err() {
            return;
        }
    }
}

/// Sends the browser of a session that ends to `url`, before its connection
/// closes: the redirect is an effect of the page, written out within a
/// second or not at all. A browser that missed it finds its session gone
/// when it reconnects, and starts a new one.
async fn send_redirect(
    replica: &Replica,
    connection: &mut Connection,
    sender: &mpsc::Sender<Burst>,
    pending: Option<Packet>,
    url: String,
) {
    let redirect = blitnoi_proto::ForwardMsg {
        metadata: Some(blitnoi_proto::ForwardMsgMetadata::default()),
        r#type: Some(blitnoi_proto::forward_msg::Type::AuthRedirect(
            blitnoi_proto::AuthRedirect { url },
        )),
        ..Default::default()
    };
    if !replica.publish_message(redirect) {
        return;
    }
    flush(replica, connection, sender, pending).await;
}

/// Hands the writer what the connection has for the browser now, `pending`
/// first, within a second: a connection that closes delivers what the page
/// showed last, to a browser that still reads.
async fn flush(
    replica: &Replica,
    connection: &mut Connection,
    sender: &mpsc::Sender<Burst>,
    pending: Option<Packet>,
) {
    let now = Instant::now();
    let deadline = now.checked_add(Duration::from_secs(1)).unwrap_or(now);
    let mut next = pending;
    loop {
        let packet = match next.take() {
            Some(packet) => packet,
            None => match connection.next(replica) {
                Ok(Some(packet)) => packet,
                Ok(None) | Err(_) => return,
            },
        };
        if !matches!(
            tokio::time::timeout_at(deadline, sender.send(vec![packet])).await,
            Ok(Ok(()))
        ) {
            return;
        }
    }
}

#[expect(clippy::too_many_lines, reason = "the kinds of command, one arm each")]
fn dispatch(session: &Session, replica: &Replica) -> Result<(), Error> {
    loop {
        let mut state = replica.lock();
        if state
            .lease_deadline
            .is_some_and(|deadline| std::time::Instant::now() >= deadline)
        {
            state.fault = Some(Error::OwnershipLost);
        }
        if let Some(fault) = state.fault {
            return Err(fault);
        }
        if state.saving || state.recovering {
            return Ok(());
        }
        let mut command = state.commands.take_stop(replica.now());
        // A rerun the browser sent waits for a script to take it. Until then
        // the session would merge the next one with it, two clicks on a
        // button into one event (S-19), also when the run before has just
        // finished and its end made the session look idle.
        let waits = session.protocol_rerun_waits();
        let busy =
            waits || state.active_command.is_some() || state.running || session.protocol_running();
        // As in Streamlit, a rerun of the whole app does not wait for the run
        // in progress: the session stops that run at its next command or its
        // pending await, as for a newer run, and starts this one.
        if command.is_none() && (!busy || (!waits && state.commands.next_is_app_rerun())) {
            command = state.commands.next_command(replica.now());
        }
        let Some(mut command) = command else {
            return Ok(());
        };
        // Value-only reruns queued behind the one taken: only the last runs
        // (S-19), as Streamlit coalesces pending reruns.
        while let Some(newer) = state.commands.supersede(&command, replica.now())? {
            crate::session_metrics::count(crate::session_metrics::COMMANDS, "superseded");
            command = newer;
        }
        let id = command.client_instance_id.clone();
        let seq = command.seq;
        // The values the command sent apart; those of the commands
        // superseded on the way, which will not run, go.
        let values = (!command.values.is_empty()).then(|| state.values.take(&id, seq));
        {
            let ReplicaState {
                values: held,
                commands,
                ..
            } = &mut *state;
            held.retain(|client, number| commands.awaits_dispatch(client, number));
        }
        let value_bytes = values
            .iter()
            .flatten()
            .flatten()
            .map(|value| value.bytes.len())
            .sum::<usize>();
        state.reserve_work(
            blitnoi_delta::Commands::admission_bytes(&command)?
                .saturating_add(value_bytes.saturating_mul(2)),
        )?;
        if let Some(values) = values {
            let restored = values.map_or(Err("value_unavailable"), |values| {
                crate::session_values::restore(&mut command.request, &values)
                    .map_err(|_invalid| "invalid_value")
            });
            if let Err(code) = restored {
                crate::session_metrics::count(crate::session_metrics::VALUES, code);
                state.commands.finish(
                    &id,
                    seq,
                    wire::command_outcome::Status::Rejected,
                    code,
                    replica.now(),
                )?;
                continue;
            }
            command.values.clear();
        }
        let mut terminal = true;
        // A widget patch is a rerun whose complete input the server
        // reconstructs from its retained widget state (S-20). A base the
        // widgets changed after is a terminal rejection: the browser then
        // sends the full state under a new sequence, and no event value or
        // command identity is reused for different content.
        let request = match command.request {
            Some(wire::command::Request::WidgetPatch(patch)) => {
                if let Some(widgets) =
                    state
                        .tree
                        .patched_widgets(patch.base.as_ref(), patch.changes, &patch.removals)
                {
                    let mut value = patch.state.unwrap_or_default();
                    value.widget_states = Some(widgets);
                    crate::session_metrics::count(crate::session_metrics::COMMANDS, "widget_patch");
                    Some(wire::command::Request::Rerun(value))
                } else {
                    crate::session_metrics::count(
                        crate::session_metrics::COMMANDS,
                        "widget_base_stale",
                    );
                    state.commands.reject_stale(&id, seq, replica.now())?;
                    continue;
                }
            }
            other => other,
        };
        let request = match request {
            Some(wire::command::Request::WidgetPatch(_)) => return Err(Error::InvalidMessage),
            Some(wire::command::Request::Rerun(mut value)) => {
                if !state.tree.runtime_ready() && !value.fragment_id.is_empty() {
                    state.commands.finish(
                        &id,
                        seq,
                        wire::command_outcome::Status::Rejected,
                        "runtime_not_ready",
                        replica.now(),
                    )?;
                    continue;
                }
                if state.durable_fence > 1
                    && value
                        .widget_states
                        .as_ref()
                        .is_some_and(|widgets| !state.tree.contains_widgets(widgets))
                {
                    state.commands.finish(
                        &id,
                        seq,
                        wire::command_outcome::Status::Rejected,
                        "widget_target_removed",
                        replica.now(),
                    )?;
                    continue;
                }
                value.cached_message_hashes.clear();
                if let Some(widgets) = &value.widget_states {
                    state.tree.set_widgets(widgets.clone(), replica.now())?;
                }
                // The run this one stops: its command is over, as its events
                // were taken when it started.
                if let Some((active, number)) = state.active_command.take() {
                    state.commands.finish(
                        &active,
                        number,
                        wire::command_outcome::Status::Completed,
                        "",
                        replica.now(),
                    )?;
                }
                state.active_command = Some((id.clone(), seq));
                state.running = true;
                terminal = false;
                Some(back_msg::Type::RerunScript(value))
            }
            Some(wire::command::Request::Stop(_)) => {
                session.protocol_stop();
                if let Some((active, number)) = state.active_command.take() {
                    state.commands.finish(
                        &active,
                        number,
                        wire::command_outcome::Status::Cancelled,
                        "stopped",
                        replica.now(),
                    )?;
                }
                None
            }
            Some(wire::command::Request::RunOnSave(value)) => {
                Some(back_msg::Type::SetRunOnSave(value))
            }
            Some(wire::command::Request::FileUrls(value)) => {
                Some(back_msg::Type::FileUrlsRequest(value))
            }
            Some(wire::command::Request::BackendOperation(value)) => {
                if !state.tree.runtime_ready() || state.backend.contains_key(&value.request_id) {
                    state.commands.finish(
                        &id,
                        seq,
                        wire::command_outcome::Status::Rejected,
                        "runtime_not_ready",
                        replica.now(),
                    )?;
                    continue;
                }
                state
                    .backend
                    .insert(value.request_id.clone(), (id.clone(), seq));
                terminal = false;
                Some(back_msg::Type::BackendOperationRequest(value))
            }
            Some(wire::command::Request::ClearCache(_) | wire::command::Request::GitInfo(_)) => {
                state.commands.finish(
                    &id,
                    seq,
                    wire::command_outcome::Status::Rejected,
                    "unsupported_command",
                    replica.now(),
                )?;
                continue;
            }
            // A debug disconnect is finished when admitted
            // (`Connection::receive`).
            Some(wire::command::Request::DebugDisconnect(_)) | None => None,
        };
        drop(state);
        if let Some(reply) = session.handle(BackMsg {
            r#type: request,
            blitnoi_client_storage: command.client_storage,
        }) && !replica.publish(reply.encode_to_vec().into())
        {
            return Err(replica.lock().fault.unwrap_or(Error::InvalidMessage));
        }
        if terminal {
            replica.lock().commands.finish(
                &id,
                seq,
                wire::command_outcome::Status::Completed,
                "",
                replica.now(),
            )?;
        }
    }
}

#[expect(
    clippy::too_many_lines,
    reason = "the connection's loop, whose branches share its state"
)]
pub(crate) async fn serve(
    mut socket: Socket,
    app: Arc<App>,
    session: Session,
    outgoing: mpsc::Receiver<Bytes>,
    admission: Option<Admission>,
    reconnected: bool,
    user_info: String,
) {
    let Some(replica) = session.replica().cloned() else {
        return;
    };
    // What `blitnoi_websocket_messages_total` and `_bytes_total` count.
    let observer = app.observer().cloned();
    let traffic = observer.as_ref().map(|observer| &observer.traffic);
    let first = tokio::time::timeout(Duration::from_secs(5), socket.next()).await;
    let hello = match first {
        Ok(Some(Ok(Message::Binary(bytes)))) if bytes.len() <= 16 * 1024 => {
            if let Some(traffic) = traffic {
                traffic.received(bytes.len());
            }
            wire::ClientFrame::decode(bytes)
                .ok()
                .and_then(|frame| match frame.message {
                    Some(wire::client_frame::Message::Hello(hello))
                        if frame.connection_generation == 0 =>
                    {
                        Some(hello)
                    }
                    _ => None,
                })
        }
        _ => None,
    };
    // A new session in place of one the tab named and could not resume:
    // its app is told its viewer's session expired (FR-1 of
    // docs/specs/speci_issue_1628.md), unless that session is still here.
    let expired = !reconnected
        && hello.as_ref().is_some_and(|hello| {
            let named = hello.expired_session_id.as_str();
            hello.session_id.is_empty()
                && !named.is_empty()
                && named.len() <= 128
                && named != session.id().as_ref()
                && !app.knows_session(named)
        });
    let result = hello
        .ok_or(Error::InvalidMessage)
        .and_then(|hello| Connection::hello(&replica, &session, hello));
    let (mut connection, welcome) = match result {
        Ok(value) => value,
        Err(error) => {
            // A typed, final answer: the browser reloads onto the served
            // build or reports the incompatibility, instead of retrying.
            let frame = wire::ServerFrame {
                connection_generation: 0,
                message: Some(wire::server_frame::Message::Error(wire::ProtocolError {
                    code: error.code().into(),
                    message: String::new(),
                    retryable: false,
                })),
            }
            .encode_to_vec();
            // The browser may already be gone, and the connection ends either way.
            drop(socket.send(Message::Binary(frame.into())).await);
            app.park(Parked { session, outgoing });
            return;
        }
    };
    connection.compresses_payloads = socket.is_compressed();
    if expired {
        let runner = session.protocol_runner();
        let id = Arc::clone(session.id());
        // Before the first run, which the browser's first command starts; the
        // session goes on whether the runner's hook ran to its end or not.
        drop(tokio::task::spawn_blocking(move || runner.mark_expired(&id)).await);
    }
    if let Err(refused) = crate::session_checkpoint::initialize(&session, &app, &replica).await {
        if refused == LeaseRefused::Unavailable {
            // An error frame is final to the browser: a close before the
            // Welcome makes it connect again, later each time.
            crate::ws::refuse(socket, "the session store does not answer").await;
            return;
        }
        let bytes = connection.encode(wire::server_frame::Message::Error(wire::ProtocolError {
            code: Error::OwnershipLost.code().into(),
            message: String::new(),
            retryable: false,
        }));
        // The browser may already be gone, and the connection ends either way.
        drop(socket.send(Message::Binary(bytes)).await);
        return;
    }
    let welcome = connection.encode(wire::server_frame::Message::Welcome(welcome));
    if let Some(traffic) = traffic {
        traffic.sent(welcome.len());
    }
    if !matches!(
        tokio::time::timeout(
            Duration::from_secs(5),
            socket.send(Message::Binary(welcome)),
        )
        .await,
        Ok(Ok(()))
    ) {
        app.park(Parked { session, outgoing });
        return;
    }
    crate::session_checkpoint::rebuild(&session, &replica);
    let (mut sink, mut stream) = socket.split();
    let (sender, mut receiver) = mpsc::channel::<Burst>(2);
    let written = observer.clone();
    let mut writer = tokio::spawn(async move {
        write_bursts(
            &mut sink,
            &mut receiver,
            written.as_ref().map(|written| &written.traffic),
        )
        .await;
    });
    let mut takeovers = app.activate(Arc::clone(session.id()), session.client_handle());
    app.record_connect(session.id(), reconnected, &user_info);
    drop(admission);
    let sign_in = crate::auth::watch(session.id());
    // Housekeeping (log and outcome expiry, the acknowledgement timeout) on
    // a coarse tick: with thousands of idle sessions, every tick is a wake.
    let mut ticks = tokio::time::interval(Duration::from_secs(5));
    // Pings, as Uvicorn sends Streamlit's: a proxy closes a connection that
    // stays silent (the Scalingo router after 60 seconds), and a browser
    // that answers none in time is gone.
    let options = app.http_options();
    let ping_timeout = Duration::from_secs(options.websocket_ping_timeout_secs);
    // A period past the clock's range sends no pings.
    let mut pings = (options.websocket_ping_interval_secs > 0)
        .then(|| Duration::from_secs(options.websocket_ping_interval_secs))
        .and_then(|period| {
            Instant::now()
                .checked_add(period)
                .map(|start| tokio::time::interval_at(start, period))
        });
    let mut awaiting_pong: Option<Instant> = None;
    let mut pending = None;
    let mut delayed_command: Option<(wire::ClientFrame, MemoryLease, Instant)> = None;
    // Commands behind the delayed one, in order, with their encoded sizes.
    let mut held_commands: VecDeque<(wire::ClientFrame, MemoryLease, usize)> = VecDeque::new();
    let mut held_bytes = 0_usize;
    let mut fatal = None;
    let mut evict_now = false;
    let mut signed_out = None;
    loop {
        let changed = replica.changed.notified();
        tokio::pin!(changed);
        changed.as_mut().enable();
        replica
            .quiet
            .store(false, std::sync::atomic::Ordering::Release);
        if let Err(error) = dispatch(&session, &replica) {
            fatal = Some(error);
            break;
        }
        if pending.is_none() {
            match connection.next(&replica) {
                Ok(frame) => pending = frame,
                Err(error) => {
                    fatal = Some(error);
                    break;
                }
            }
        }
        // With a batch deadline armed, ordinary output waits for it rather
        // than waking this task per element; the deadline, and anything that
        // is not ordinary output, still wake it.
        replica.quiet.store(
            pending.is_none() && connection.batch.wake.is_some(),
            std::sync::atomic::Ordering::Release,
        );
        tokio::select! {
            permit=sender.reserve(),if pending.is_some()=> {
                let Ok(permit)=permit else {break;};
                if let Some(packet)=pending.take() {
                    // What is due behind it goes in the same flush.
                    let mut bytes=packet.len();
                    let mut burst=vec![packet];
                    while burst.len()<BURST_PACKETS && bytes<BURST_BYTES {
                        match connection.next(&replica) {
                            Ok(Some(next)) => {
                                bytes=bytes.saturating_add(next.len());
                                burst.push(next);
                            }
                            Ok(None) => break,
                            Err(error) => {fatal=Some(error); break;}
                        }
                    }
                    permit.send(burst);
                    if fatal.is_some() {break;}
                }
            }
            // Under the rate, the socket is still read: acknowledgements,
            // snapshot receipts and pongs are not left behind the commands
            // already sent, which would time out a browser that answers.
            // Only the commands wait, as many as the browser may have
            // pending: beyond, it broke the limits it was given.
            incoming=stream.next()=> {
                match incoming {
                    // A frame wraps its command in a few bytes more than the
                    // browser counts.
                    Some(Ok(Message::Binary(bytes))) if u64::try_from(bytes.len()).unwrap_or(u64::MAX)<=connection.limits.pending_command_bytes.saturating_add(1024)=> {
                        app.activity().touch();
                        let bytes_len=bytes.len();
                        if let Some(traffic)=traffic {traffic.received(bytes_len);}
                        let Ok(decode_memory) = MEMORY.reserve(bytes_len.saturating_mul(128).saturating_add(4096)) else {fatal=Some(Error::ResourceExhausted);break;};
                        let Ok(frame)=wire::ClientFrame::decode(bytes) else {fatal=Some(Error::InvalidMessage);break;};
                        // Commands beyond the rate are held, not lost: they
                        // are admitted in order as the bucket allows, and
                        // the browser's own bounded queue holds the rest.
                        if let Some(wire::client_frame::Message::Command(command))=&frame.message {
                            if delayed_command.is_some() {
                                // Counted as the browser counts it.
                                let command_len=blitnoi_delta::Commands::wire_bytes(command);
                                held_bytes=held_bytes.saturating_add(command_len);
                                if held_commands.len()>=usize::try_from(connection.limits.pending_commands).unwrap_or(usize::MAX)
                                    || u64::try_from(held_bytes).unwrap_or(u64::MAX)>connection.limits.pending_command_bytes {fatal=Some(Error::ResourceExhausted);break;}
                                // Decoded, a command holds what its admission
                                // counts, not the bound of an unknown frame.
                                let mut decode_memory=decode_memory;
                                let Ok(decoded)=blitnoi_delta::Commands::admission_bytes(command) else {fatal=Some(Error::InvalidMessage);break;};
                                if decode_memory.resize(decoded.saturating_add(bytes_len).saturating_add(256)).is_err() {fatal=Some(Error::ResourceExhausted);break;}
                                held_commands.push_back((frame,decode_memory,command_len));
                                continue;
                            }
                            let delay=connection.command_delay();
                            if !delay.is_zero() {
                                let now=Instant::now();
                                delayed_command=Some((frame,decode_memory,now.checked_add(delay).unwrap_or(now)));
                                continue;
                            }
                        }
                        if let Err(error)=connection.receive(&replica,frame) {fatal=Some(error);break;}
                        // Streamlit's e2e tests close the socket from the
                        // browser, which Streamlit allows in development mode
                        // and e2e tests: the session waits for the browser's
                        // reconnection, as after any disconnection.
                        if std::mem::take(&mut connection.disconnect_requested) && options.debug_messages {break;}
                    }
                    Some(Ok(Message::Pong(_)))=>awaiting_pong=None,
                    Some(Ok(Message::Ping(_)))=>{},
                    _=>break,
                }
            }
            ()=crate::ws::next_ping(&mut pings)=> {
                if awaiting_pong.is_some_and(|since| since.elapsed()>=ping_timeout) {crate::session_metrics::count(crate::session_metrics::CONNECTIONS, "ping_timeout");break;}
                // With the writer's queue full, frames are going out and
                // the proxy sees traffic: this ping is skipped.
                if let Ok(memory)=MEMORY.reserve(256)
                    && sender.try_send(vec![Packet {message: Message::Ping(Bytes::new()), _memory: memory}]).is_ok() {
                    awaiting_pong.get_or_insert_with(Instant::now);
                }
            }
            // A delayed command retains its decode reservation, while output,
            // expiry and ownership takeover remain responsive during the wait.
            ()=async {
                if let Some((_,_,deadline))=&delayed_command {
                    tokio::time::sleep_until(*deadline).await;
                } else {
                    std::future::pending::<()>().await;
                }
            }=> {
                // The delayed command, then those held behind it as the
                // bucket allows: the next one past it is delayed in turn.
                let mut next=delayed_command.take().map(|(frame,memory,_)| (frame,memory));
                while let Some((frame,_memory))=next.take() {
                    if let Err(error)=connection.receive(&replica,frame) {fatal=Some(error);break;}
                    if connection.disconnect_requested && options.debug_messages {break;}
                    if let Some((held,memory,len))=held_commands.pop_front() {
                        held_bytes=held_bytes.saturating_sub(len);
                        let delay=connection.command_delay();
                        if delay.is_zero() {
                            next=Some((held,memory));
                        } else {
                            let now=Instant::now();
                            delayed_command=Some((held,memory,now.checked_add(delay).unwrap_or(now)));
                        }
                    }
                }
                if fatal.is_some() {break;}
                if std::mem::take(&mut connection.disconnect_requested) && options.debug_messages {break;}
            }
            ()=&mut changed=>{},
            ()=async {
                if let Some(deadline) = connection.batch.wake {
                    tokio::time::sleep_until(deadline).await;
                } else {
                    std::future::pending::<()>().await;
                }
            }=>{},
            _=ticks.tick()=> {
                let mut state=replica.lock();
                state.tree.expire_log(replica.now());
                state.commands.expire(replica.now());
                drop(state);
                if (connection.flow.outstanding_bytes()!=0 || connection.control_bytes!=0 || connection.snapshot.is_some()) && connection.last_ack.elapsed()>ack_timeout() {crate::session_metrics::count(crate::session_metrics::CONNECTIONS, "ack_timeout");break;}
            }
            _=&mut writer=>break,
            Some(reply)=takeovers.recv()=> {
                writer.abort();
                app.record_disconnect(session.id());
                session.disconnected();
                if let Err(parked)=reply.send(Parked {session,outgoing}) {app.park(parked);}
                return;
            }
            url=sign_in.end.ended()=> {signed_out=Some(url);break;}
            ()=session.eviction_due()=>{evict_now=true;break;},
        }
    }
    if let Some(url) = signed_out {
        send_redirect(&replica, &mut connection, &sender, pending.take(), url).await;
        drop(sender);
        // The writer is aborted after the wait anyway.
        drop(tokio::time::timeout(Duration::from_secs(1), &mut writer).await);
        writer.abort();
        app.end_connected(session.id());
        return;
    }
    if evict_now {
        // `bn.ext.sessions.evict()`: what the run that asked for the store
        // showed, the browser gets before the connection closes
        // (docs/specs/speci_issue_6602.md, FR-5).
        flush(&replica, &mut connection, &sender, pending.take()).await;
        drop(sender);
        // The writer is aborted after the wait anyway.
        drop(tokio::time::timeout(Duration::from_secs(1), &mut writer).await);
    } else if let Some(error) = fatal {
        let frame = connection.encode(wire::server_frame::Message::Error(wire::ProtocolError {
            code: error.code().into(),
            message: String::new(),
            retryable: matches!(error, Error::ResourceExhausted),
        }));
        if let Ok(memory) = MEMORY.reserve(frame.len().saturating_add(256)) {
            // A writer that is gone or full cannot take the error, and the connection ends either
            // way.
            drop(sender.try_send(vec![Packet {
                message: Message::Binary(frame),
                _memory: memory,
            }]));
        }
        drop(sender);
        // The writer is aborted after the wait anyway.
        drop(tokio::time::timeout(Duration::from_millis(100), &mut writer).await);
    } else {
        // The browser went away, or the connection failed: nothing to say.
    }
    writer.abort();
    if replica.lock().generation == connection.generation {
        replica.lock().snapshot = None;
    }
    app.record_disconnect(session.id());
    session.disconnected();
    app.park_for(Parked { session, outgoing }, evict_now);
}

#[cfg(test)]
mod burst_tests {
    use super::*;
    use std::pin::Pin;
    use std::task::{Context, Poll};

    #[derive(Default)]
    struct RecordingSink {
        messages: usize,
        flushes: usize,
    }

    impl futures_util::Sink<Message> for RecordingSink {
        type Error = ();

        fn poll_ready(self: Pin<&mut Self>, _: &mut Context<'_>) -> Poll<Result<(), ()>> {
            Poll::Ready(Ok(()))
        }

        fn start_send(mut self: Pin<&mut Self>, _: Message) -> Result<(), ()> {
            self.messages = self.messages.saturating_add(1);
            Ok(())
        }

        fn poll_flush(mut self: Pin<&mut Self>, _: &mut Context<'_>) -> Poll<Result<(), ()>> {
            self.flushes = self.flushes.saturating_add(1);
            Poll::Ready(Ok(()))
        }

        fn poll_close(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Result<(), ()>> {
            self.poll_flush(cx)
        }
    }

    fn packet() -> Packet {
        Packet {
            message: Message::Binary(Bytes::from_static(b"frame")),
            _memory: MEMORY.reserve(256).unwrap(),
        }
    }

    #[tokio::test]
    async fn a_burst_goes_with_one_flush() {
        let (sender, mut receiver) = mpsc::channel::<Burst>(2);
        sender
            .send(vec![packet(), packet(), packet()])
            .await
            .unwrap();
        sender.send(vec![packet()]).await.unwrap();
        drop(sender);
        let mut sink = RecordingSink::default();
        write_bursts(&mut sink, &mut receiver, None).await;
        assert_eq!(sink.messages, 4);
        assert_eq!(sink.flushes, 2, "one flush per burst, not per frame");
    }
}

#[cfg(test)]
mod batching_tests {
    use super::*;
    use crate::HttpOptions;
    use blitnoi_proto::{
        Delta, Element, ForwardMsg, ForwardMsgMetadata, Markdown, NewSession, delta, element,
        forward_msg,
    };

    fn replicated_session() -> (Session, Arc<Replica>, mpsc::Receiver<Bytes>) {
        let app = Arc::new(App::new("app.py").with_http_options(HttpOptions::default()));
        let (outbox, outgoing) = mpsc::channel(64);
        let replica = Arc::new(Replica::new(&app).unwrap());
        let output = crate::session_output::Output::replicated(outbox, Arc::clone(&replica));
        let session = Session::start_output(
            app,
            Arc::new(|_: crate::ScriptRun| {}),
            output,
            Some(Arc::from(format!("s1.{}", uuid::Uuid::new_v4()))),
        );
        crate::session_replica::register(Arc::clone(session.id()), &replica);
        (session, replica, outgoing)
    }

    fn new_session_message(run: &str) -> ForwardMsg {
        ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                run: Some(blitnoi_proto::RunIdentity {
                    script_run_id: run.into(),
                    ..Default::default()
                }),
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::NewSession(NewSession {
                main_script_hash: "main".into(),
                page_script_hash: "page".into(),
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    fn markdown(body: String) -> ForwardMsg {
        ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                delta_path: vec![0, 0],
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::Delta(Delta {
                r#type: Some(delta::Type::NewElement(Element {
                    r#type: Some(element::Type::Markdown(Markdown {
                        body,
                        ..Default::default()
                    })),
                    ..Default::default()
                })),
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    fn hello(replica: &Replica) -> wire::Hello {
        wire::Hello {
            versions: vec![1],
            tab_id: "tab".into(),
            client_instance_id: replica.lock().client.clone(),
            ..Default::default()
        }
    }

    fn receive(
        connection: &mut Connection,
        replica: &Replica,
        message: wire::client_frame::Message,
    ) -> Result<(), Error> {
        connection.receive(
            replica,
            wire::ClientFrame {
                connection_generation: connection.generation,
                message: Some(message),
            },
        )
    }

    #[tokio::test]
    async fn invalid_hello_limits_leave_the_session_resumable() {
        let (session, replica, _outgoing) = replicated_session();
        let original_client = replica.lock().client.clone();
        // A failed first handshake must not bind the session to its tab.
        let mut invalid = hello(&replica);
        invalid.tab_id = "wrong-tab".into();
        invalid.limits = Some(wire::Limits {
            credit_bytes: 1,
            ..Default::default()
        });
        assert!(matches!(
            Connection::hello(&replica, &session, invalid),
            Err(Error::InvalidMessage)
        ));
        {
            let state = replica.lock();
            assert_eq!(state.tab, "");
            assert_eq!(state.generation, 0);
            assert_eq!(state.client, original_client);
        }
        let (mut connection, _) = Connection::hello(&replica, &session, hello(&replica)).unwrap();
        // A failed reconnect without a client ID must not rotate that ID or
        // invalidate the generation of the connection already serving it.
        let mut no_client = hello(&replica);
        no_client.client_instance_id.clear();
        no_client.limits = Some(wire::Limits {
            frame_bytes: 1,
            ..Default::default()
        });
        assert!(matches!(
            Connection::hello(&replica, &session, no_client),
            Err(Error::InvalidMessage)
        ));
        assert_eq!(replica.lock().client, original_client);
        assert_eq!(replica.lock().generation, connection.generation);
        receive(
            &mut connection,
            &replica,
            wire::client_frame::Message::Heartbeat(true),
        )
        .unwrap();
    }

    #[tokio::test]
    async fn a_snapshot_reserves_the_page_without_its_referenced_bodies() {
        // The snapshot sends a large body by reference: reserving eight times
        // its bytes refused the snapshot of a page the session had admitted.
        let (session, replica, _outgoing) = replicated_session();
        let body = 10 * 1024 * 1024;
        {
            let mut state = replica.lock();
            state.reserve_work(2 * body).unwrap();
            state.tree.ingest(new_session_message("run"), 0).unwrap();
            state.tree.ingest(markdown("x".repeat(body)), 0).unwrap();
            assert!(state.tree.payload_bytes() >= body);
            drop(state);
        }
        let (mut connection, _) = Connection::hello(&replica, &session, hello(&replica)).unwrap();
        connection.next_state(&mut replica.lock()).unwrap().unwrap();
        let state = replica.lock();
        #[expect(
            clippy::used_underscore_binding,
            reason = "the lease is held for its drop; the test reads what it holds"
        )]
        let reserved = state.snapshot.as_ref().unwrap()._memory.bytes();
        drop(state);
        assert!(reserved < body, "{reserved}");
    }

    #[tokio::test]
    async fn regressing_outcome_ack_cannot_commit_a_snapshot() {
        let (session, replica, _outgoing) = replicated_session();
        {
            let mut state = replica.lock();
            state.reserve_work(65536).unwrap();
            state.tree.ingest(new_session_message("run"), 0).unwrap();
            state.tree.ingest(markdown("hello".into()), 0).unwrap();
            let client = state.client.clone();
            let outcome = state
                .commands
                .reject(&client, 2, "sequence_gap", 0)
                .unwrap();
            state
                .commands
                .acknowledge(&client, outcome.delivery_seq)
                .unwrap();
        }
        let (mut connection, welcome) =
            Connection::hello(&replica, &session, hello(&replica)).unwrap();
        connection.next_state(&mut replica.lock()).unwrap().unwrap();
        let snapshot = connection.snapshot.as_mut().unwrap();
        while let Some(chunk) = snapshot.next_chunk() {
            snapshot
                .acknowledge(&wire::SnapshotAck {
                    id: chunk.id,
                    staged_bytes: chunk.offset + u64::try_from(chunk.data.len()).unwrap(),
                })
                .unwrap();
        }
        let revision = snapshot.begin.revision.clone();
        let ack = wire::Ack {
            applied: revision,
            handled_outcome: 0,
            handled_effect: 0,
        };
        assert_eq!(
            receive(
                &mut connection,
                &replica,
                wire::client_frame::Message::Ack(ack.clone())
            ),
            Err(Error::InvalidAck)
        );
        assert!(connection.snapshot.is_some());
        assert!(connection.snapshot_required);
        assert!(replica.lock().snapshot.is_some());
        assert_eq!(connection.flow.sent_version(), 0);
        receive(
            &mut connection,
            &replica,
            wire::client_frame::Message::Ack(wire::Ack {
                handled_outcome: welcome.handled_outcome,
                ..ack
            }),
        )
        .unwrap();
        assert!(connection.snapshot.is_none());
        assert!(replica.lock().snapshot.is_none());
    }

    #[tokio::test]
    async fn an_acknowledgement_sent_before_a_resynchronization_is_not_an_error() {
        // The browser's acknowledgement timer may fire after it asked for a
        // snapshot: that acknowledgement names a revision of the baseline the
        // resynchronization reset, and must not close the connection.
        let (session, replica, _outgoing) = replicated_session();
        let (mut connection, welcome) =
            Connection::hello(&replica, &session, hello(&replica)).unwrap();
        let base = welcome.current.unwrap();
        let revision = wire::Revision {
            version: base.version + 1,
            ..base.clone()
        };
        connection
            .flow
            .sent(
                &wire::Update {
                    base_version: base.version,
                    revision: Some(revision.clone()),
                    operations: vec![],
                },
                100,
            )
            .unwrap();
        receive(
            &mut connection,
            &replica,
            wire::client_frame::Message::Resynchronize(revision.clone()),
        )
        .unwrap();
        receive(
            &mut connection,
            &replica,
            wire::client_frame::Message::Ack(wire::Ack {
                applied: Some(revision.clone()),
                handled_outcome: welcome.handled_outcome,
                handled_effect: welcome.handled_effect,
            }),
        )
        .unwrap();
        // A revision never sent is still refused.
        assert_eq!(
            receive(
                &mut connection,
                &replica,
                wire::client_frame::Message::Ack(wire::Ack {
                    applied: Some(wire::Revision {
                        version: revision.version + 1,
                        ..revision
                    }),
                    handled_outcome: welcome.handled_outcome,
                    handled_effect: welcome.handled_effect,
                }),
            ),
            Err(Error::InvalidAck)
        );
    }

    #[tokio::test(start_paused = true)]
    async fn only_acknowledgements_that_make_progress_extend_the_deadline() {
        let (session, replica, _outgoing) = replicated_session();
        let (mut connection, welcome) =
            Connection::hello(&replica, &session, hello(&replica)).unwrap();
        let base = welcome.current.unwrap();
        let revision = wire::Revision {
            version: base.version + 1,
            ..base.clone()
        };
        connection
            .flow
            .sent(
                &wire::Update {
                    base_version: base.version,
                    revision: Some(revision.clone()),
                    operations: vec![],
                },
                100,
            )
            .unwrap();
        let started = connection.last_ack;
        tokio::time::advance(ack_timeout() + Duration::from_secs(1)).await;
        receive(
            &mut connection,
            &replica,
            wire::client_frame::Message::Ack(wire::Ack {
                applied: Some(base),
                ..Default::default()
            }),
        )
        .unwrap();
        assert_eq!(connection.last_ack, started);
        assert!(connection.last_ack.elapsed() > ack_timeout());
        receive(
            &mut connection,
            &replica,
            wire::client_frame::Message::Ack(wire::Ack {
                applied: Some(revision),
                ..Default::default()
            }),
        )
        .unwrap();
        assert_eq!(connection.last_ack, Instant::now());
        assert_eq!(connection.flow.outstanding_bytes(), 0);

        connection.snapshot = Some(
            SnapshotTransfer::new(
                1,
                connection.flow.sent_revision(),
                Bytes::from_static(b"snapshot"),
                &connection.limits,
            )
            .unwrap(),
        );
        let chunk = connection.snapshot.as_mut().unwrap().next_chunk().unwrap();
        let chunk_started = connection.last_ack;
        tokio::time::advance(Duration::from_secs(1)).await;
        receive(
            &mut connection,
            &replica,
            wire::client_frame::Message::SnapshotAck(wire::SnapshotAck {
                id: 1,
                staged_bytes: 0,
            }),
        )
        .unwrap();
        assert_eq!(connection.last_ack, chunk_started);
        let ack = wire::SnapshotAck {
            id: 1,
            staged_bytes: u64::try_from(chunk.data.len()).unwrap(),
        };
        receive(
            &mut connection,
            &replica,
            wire::client_frame::Message::SnapshotAck(ack),
        )
        .unwrap();
        let progressed = connection.last_ack;
        assert_eq!(progressed, Instant::now());
        tokio::time::advance(ack_timeout() + Duration::from_secs(1)).await;
        receive(
            &mut connection,
            &replica,
            wire::client_frame::Message::SnapshotAck(ack),
        )
        .unwrap();
        assert_eq!(connection.last_ack, progressed);
        assert!(connection.last_ack.elapsed() > ack_timeout());
    }

    #[tokio::test]
    async fn a_rerun_naming_a_widget_the_restored_page_lacks_is_rejected() {
        // After a durable restore (fence above one), a command's widget values
        // are checked against the rebuilt page: a widget it does not hold ends
        // the command with `widget_target_removed` instead of running (S-25).
        let (session, replica, _outgoing) = replicated_session();
        let client = {
            let mut state = replica.lock();
            state.reserve_work(65536).unwrap();
            state.durable_fence = 2;
            state.tree.ingest(new_session_message("run-1"), 0).unwrap();
            state.tree.ingest(markdown("hello".into()), 0).unwrap();
            let client = state.client.clone();
            state
                .commands
                .admit(
                    wire::Command {
                        client_instance_id: client.clone(),
                        seq: 1,
                        request: Some(wire::command::Request::Rerun(blitnoi_proto::ClientState {
                            widget_states: Some(blitnoi_proto::WidgetStates {
                                widgets: vec![blitnoi_proto::WidgetState {
                                    id: "$$ID-gone".into(),
                                    value: Some(blitnoi_proto::widget_state::Value::IntValue(1)),
                                }],
                            }),
                            ..Default::default()
                        })),
                        ..Default::default()
                    },
                    replica.now(),
                )
                .unwrap();
            client
        };
        dispatch(&session, &replica).unwrap();
        let state = replica.lock();
        let outcome = state
            .commands
            .outcomes()
            .into_iter()
            .find(|o| o.client_instance_id == client && o.seq == 1)
            .unwrap();
        assert_eq!(
            outcome.status,
            i32::from(wire::command_outcome::Status::Rejected)
        );
        assert_eq!(outcome.code, "widget_target_removed");
        assert!(!state.running && state.active_command.is_none());
        drop(state);
    }

    #[tokio::test]
    async fn a_snapshot_transfer_pins_content_until_it_is_replaced_or_the_connection_ends() {
        // A snapshot in transfer pins the bodies it references past their
        // replacement on the page; a resynchronization replaces the transfer
        // and the connection's end (timeout, close) drops it: both release
        // the pins (S-23).
        let (session, replica, _outgoing) = replicated_session();
        // A store of this test's own: the process-wide one is shared with the
        // other tests, whose content would move the counts measured here.
        let store = Arc::new(blitnoi_delta::ContentStore::new(64 * 1024 * 1024, 10_000));
        let large = "x".repeat(200 * 1024);
        let before = store.resident_bytes();
        {
            let mut state = replica.lock();
            state.reserve_work(4 * 1024 * 1024).unwrap();
            let mut limits = blitnoi_delta::default_limits();
            limits.log_bytes = 0;
            state.tree =
                blitnoi_delta::ReplicatedSession::new("epoch".into(), limits, Arc::clone(&store))
                    .unwrap();
            state.limits = limits;
            state.tree.ingest(new_session_message("run-1"), 0).unwrap();
            state.tree.ingest(markdown(large.clone()), 0).unwrap();
        }
        assert!(store.resident_bytes() >= before + 200 * 1024);
        let hello = wire::Hello {
            versions: vec![1],
            tab_id: "tab".into(),
            client_instance_id: replica.lock().client.clone(),
            limits: Some(wire::Limits {
                credit_bytes: 256 * 1024,
                frame_bytes: 64 * 1024,
                snapshot_bytes: 32 * 1024 * 1024,
                ack_delay_ms: 8,
                ..blitnoi_delta::default_limits()
            }),
            ..Default::default()
        };
        let (mut connection, _welcome) = Connection::hello(&replica, &session, hello).unwrap();
        assert!(connection.snapshot_required);
        {
            let mut state = replica.lock();
            state.reserve_work(1 << 20).unwrap();
            let begin = connection.next_state(&mut state).unwrap();
            assert!(begin.is_some(), "the snapshot transfer begins");
            assert!(connection.snapshot.is_some());
            // The page replaces the large body while the transfer is open.
            state.tree.ingest(markdown("short".into()), 1).unwrap();
        }
        assert!(
            store.resident_bytes() >= before + 200 * 1024,
            "pinned by the transfer"
        );
        // Replacement: the browser asks for a fresh snapshot.
        connection
            .receive(
                &replica,
                wire::ClientFrame {
                    connection_generation: connection.generation,
                    message: Some(wire::client_frame::Message::Resynchronize(wire::Revision {
                        epoch: "epoch".into(),
                        version: 0,
                    })),
                },
            )
            .unwrap();
        assert!(connection.snapshot.is_none() && replica.lock().snapshot.is_none());
        assert!(
            store.resident_bytes() < before + 200 * 1024,
            "released on replacement: {}",
            store.resident_bytes()
        );
        // A new transfer, then the connection ends before it completes.
        {
            let mut state = replica.lock();
            state.reserve_work(1 << 20).unwrap();
            state.tree.ingest(markdown(large), 2).unwrap();
            connection.next_state(&mut state).unwrap();
            state
                .tree
                .ingest(markdown("short again".into()), 3)
                .unwrap();
        }
        assert!(store.resident_bytes() >= before + 200 * 1024);
        drop(connection);
        replica.lock().snapshot = None;
        assert!(
            store.resident_bytes() < before + 200 * 1024,
            "released when the connection ends: {}",
            store.resident_bytes()
        );
    }

    #[test]
    fn commands_beyond_the_rate_wait_without_being_lost() {
        let start = Instant::now();
        let mut rate = CommandRate::new(10.0, start);
        // The burst of twice the rate is read at once.
        for _ in 0..20 {
            assert_eq!(rate.delay(start, 10.0), Duration::ZERO);
        }
        // The next command waits for one token: 100 ms at 10 per second.
        let wait = rate.delay(start, 10.0);
        assert!((wait.as_secs_f64() - 0.1).abs() < 1e-6, "{wait:?}");
        // The delayed command consumed the token earned during its wait.
        // Every following command waits for its own token, even over a
        // sustained flood: no alternating free command doubles the rate.
        let later = start + wait;
        let mut now = later;
        for _ in 0..100 {
            let delay = rate.delay(now, 10.0);
            assert!((delay.as_secs_f64() - 0.1).abs() < 1e-6, "{delay:?}");
            now += delay;
        }
        // A quiet second refills the burst, no further.
        let quiet = now + Duration::from_secs(5);
        for _ in 0..20 {
            assert_eq!(rate.delay(quiet, 10.0), Duration::ZERO);
        }
        assert!(!rate.delay(quiet, 10.0).is_zero());
    }

    /// An update with a visible change (a replaced node).
    fn update(base: u64, version: u64) -> wire::Update {
        wire::Update {
            base_version: base,
            revision: Some(wire::Revision {
                epoch: "epoch".into(),
                version,
            }),
            operations: vec![wire::Operation {
                change: Some(wire::operation::Change::Replace(wire::Node::default())),
            }],
        }
    }

    /// An update of keeps alone: nothing the browser shows changes.
    fn keeps(base: u64, version: u64) -> wire::Update {
        wire::Update {
            base_version: base,
            revision: Some(wire::Revision {
                epoch: "epoch".into(),
                version,
            }),
            operations: vec![wire::Operation {
                change: Some(wire::operation::Change::Keep(wire::Keep::default())),
            }],
        }
    }

    #[tokio::test(start_paused = true)]
    async fn the_first_change_starts_the_deadline_and_later_changes_keep_it() {
        let mut batch = UpdateBatch::default();
        // The first change pending at the sent version 0 arms the deadline:
        // the configured 8 ms (R-10, S-12), which later arrivals keep.
        assert!(batch.held(0, false, true));
        let deadline = batch.wake;
        assert!(deadline.is_some());
        tokio::time::advance(Duration::from_millis(7)).await;
        assert!(batch.held(0, false, true));
        assert_eq!(batch.wake, deadline, "arrivals must not postpone flushing");
        assert!(batch.defer(&update(0, 3), 3, false));
        tokio::time::advance(Duration::from_millis(1)).await;
        assert!(!batch.held(0, false, true));
        assert!(!batch.defer(&update(0, 3), 3, false));
        batch.sent();
        // The next batch's deadline starts with its own first change, however
        // long after the send it comes.
        tokio::time::advance(Duration::from_secs(3)).await;
        assert!(batch.held(3, false, true));
        assert!(batch.wake.is_some_and(|wake| wake > Instant::now()));
        assert!(batch.defer(&update(3, 4), 4, false));
    }

    #[tokio::test(start_paused = true)]
    async fn keeps_alone_wait_for_the_keep_delay_until_something_visible_comes() {
        let mut batch = UpdateBatch::default();
        // Keeps alone are due the keep delay (100 ms) after the first of
        // them, not the batch delay: they change nothing the browser shows.
        assert!(batch.held(0, false, false));
        tokio::time::advance(Duration::from_millis(50)).await;
        assert!(batch.held(0, false, false));
        assert!(batch.defer(&keeps(0, 2), 2, false));
        assert!(batch.wake.is_some_and(|wake| wake > Instant::now()));
        // A visible change makes the batch due the batch delay after its
        // first change, which has passed: it goes at once, keeps included.
        assert!(!batch.held(0, false, true));
        assert!(!batch.defer(&update(0, 3), 3, false));
        batch.sent();
        // Keeps alone go at the keep delay.
        assert!(batch.held(3, false, false));
        tokio::time::advance(Duration::from_millis(100)).await;
        assert!(!batch.held(3, false, false));
        assert!(!batch.defer(&keeps(3, 4), 4, false));
    }

    #[tokio::test(start_paused = true)]
    async fn size_finish_and_effect_barriers_flush_without_waiting() {
        let mut batch = UpdateBatch::default();
        assert!(!batch.held(1, true, true), "a forced batch is never held");
        assert!(batch.held(1, false, true));
        // The configured size (4,096 revisions, R-10) flushes at once.
        assert!(!batch.defer(&update(1, 4097), 4097, false));
        assert!(!batch.defer(&update(1, 2), 3, false), "byte-limited prefix");
        assert!(!batch.defer(&update(1, 2), 2, true));
        // A run's start waits for the deadline like any change, so that a
        // quick run travels as one frame; its finish does not wait.
        let mut started = update(1, 2);
        started.operations.push(wire::Operation {
            change: Some(wire::operation::Change::RunStarted(
                wire::RunStarted::default(),
            )),
        });
        assert!(batch.defer(&started, 2, false));
        let mut finished = update(1, 2);
        finished.operations.push(wire::Operation {
            change: Some(wire::operation::Change::RunFinished(
                wire::RunFinished::default(),
            )),
        });
        assert!(!batch.defer(&finished, 2, false));
    }
}
