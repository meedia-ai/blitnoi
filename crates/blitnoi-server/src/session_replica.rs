// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Shared protocol state outlives each socket generation.
use crate::script::Handed;
use blitnoi_delta::{
    Commands, ContentStore, Error, MemoryBudget, MemoryLease, ReplicatedSession, wire,
};
use blitnoi_proto::{ForwardMsg, forward_msg};
use bytes::Bytes;
use prost::Message as _;
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard, PoisonError, RwLock, Weak};
use std::time::Instant;
use tokio::sync::Notify;
use uuid::Uuid;

pub(crate) static CONTENT: LazyLock<Arc<ContentStore>> = LazyLock::new(|| {
    let limits = crate::session_limits::protocol_limits();
    Arc::new(ContentStore::new(
        limits.content_bytes,
        limits.content_entries,
    ))
});
// In addition to the physical content-store cap, every session and transport
// reserves from this shared process budget. Accounting is conservative and
// includes protobuf/container overhead; it is not an estimate of process RSS.
pub(crate) static MEMORY: LazyLock<Arc<MemoryBudget>> = LazyLock::new(|| {
    Arc::new(MemoryBudget::new(
        crate::session_limits::protocol_limits().memory_bytes,
    ))
});
static SESSIONS: LazyLock<RwLock<HashMap<Arc<str>, Weak<Replica>>>> =
    LazyLock::new(RwLock::default);
static SCOPES: LazyLock<RwLock<HashMap<String, Weak<Replica>>>> = LazyLock::new(RwLock::default);
/// Random bytes in a session's ticket: 256 bits.
const TICKET_BYTES: usize = 32;

/// A new ticket, which a browser presents to take its session back: random,
/// never derived from the session ID.
fn new_ticket() -> String {
    let mut bytes = [0_u8; TICKET_BYTES];
    #[expect(
        clippy::expect_used,
        reason = "a server without a source of random bytes has no safe ticket to give"
    )]
    getrandom::fill(&mut bytes).expect("the system has no source of random bytes");
    crate::xsrf::hex(&bytes)
}

pub(crate) fn memory_stats() -> (usize, usize) {
    (MEMORY.used(), CONTENT.resident_bytes())
}

pub(crate) fn content_entries() -> usize {
    CONTENT.entries()
}

/// Replicated sessions this process holds.
pub(crate) fn session_count() -> usize {
    SESSIONS
        .read()
        .unwrap_or_else(PoisonError::into_inner)
        .values()
        .filter(|replica| replica.strong_count() != 0)
        .count()
}

pub(crate) fn is_replicated(id: &str) -> bool {
    SESSIONS
        .read()
        .unwrap_or_else(PoisonError::into_inner)
        .get(id)
        .is_some_and(|replica| replica.strong_count() != 0)
}

pub(crate) fn registered(id: &str) -> Option<Arc<Replica>> {
    SESSIONS
        .read()
        .unwrap_or_else(PoisonError::into_inner)
        .get(id)?
        .upgrade()
}

const fn should_sweep(len: usize) -> bool {
    len >= 256 && len.is_power_of_two()
}

pub(crate) fn register(id: Arc<str>, replica: &Arc<Replica>) {
    let epoch = replica.lock().tree.revision().epoch;
    let mut sessions = SESSIONS.write().unwrap_or_else(PoisonError::into_inner);
    if should_sweep(sessions.len()) {
        sessions.retain(|_, value| value.strong_count() != 0);
    }
    sessions.insert(id, Arc::downgrade(replica));
    drop(sessions);
    let mut scopes = SCOPES.write().unwrap_or_else(PoisonError::into_inner);
    if should_sweep(scopes.len()) {
        scopes.retain(|_, value| value.strong_count() != 0);
    }
    scopes.insert(epoch, Arc::downgrade(replica));
}

pub(crate) fn public_scope(app: &Arc<crate::session::App>, scope: &str) -> Option<Arc<Replica>> {
    if app.http_options().payload_cache_policy != crate::PayloadCachePolicy::Public {
        return None;
    }
    let replica = SCOPES
        .read()
        .unwrap_or_else(PoisonError::into_inner)
        .get(scope)?
        .upgrade()?;
    Arc::ptr_eq(app, &replica.app.upgrade()?).then_some(replica)
}

pub(crate) fn for_session(app: &Arc<crate::session::App>, id: &str) -> Option<Arc<Replica>> {
    let replica = SESSIONS
        .read()
        .unwrap_or_else(PoisonError::into_inner)
        .get(id)?
        .upgrade()?;
    Arc::ptr_eq(app, &replica.app.upgrade()?).then_some(replica)
}

pub(crate) fn authorized(
    app: &Arc<crate::session::App>,
    id: &str,
    ticket: &str,
    tab: &str,
) -> Option<Arc<Replica>> {
    let replica = SESSIONS
        .read()
        .unwrap_or_else(PoisonError::into_inner)
        .get(id)?
        .upgrade()?;
    let owner = replica.app.upgrade()?;
    if !Arc::ptr_eq(app, &owner)
        || !constant_time_eq::constant_time_eq(ticket.as_bytes(), replica.ticket.as_bytes())
    {
        return None;
    }
    let valid_tab = replica.lock().tab == tab && !tab.is_empty();
    valid_tab.then_some(replica)
}

#[expect(
    clippy::struct_excessive_bools,
    reason = "the flags are not one state: a recovering replica runs, for one"
)]
pub(crate) struct ReplicaState {
    pub(crate) memory: MemoryLease,
    pub(crate) durable_fence: u64,
    pub(crate) lease_deadline: Option<Instant>,
    pub(crate) saving: bool,
    pub(crate) recovering: bool,
    pub(crate) recovered_outcomes: HashMap<String, Vec<wire::CommandOutcome>>,
    pub(crate) tree: ReplicatedSession,
    pub(crate) commands: Commands,
    pub(crate) limits: wire::Limits,
    pub(crate) generation: u64,
    pub(crate) client: String,
    pub(crate) tab: String,
    pub(crate) fault: Option<Error>,
    pub(crate) active_command: Option<(String, u64)>,
    pub(crate) running: bool,
    pub(crate) backend: HashMap<String, (String, u64)>,
    pub(crate) snapshot: Option<Arc<SnapshotRetention>>,
    pub(crate) chunks: crate::session_dataframe::Chunks,
    /// The epoch of the checkpoint a restored page came from, whose media
    /// URLs it still shows until its rebuild run replaces them.
    pub(crate) previous_epoch: Option<String>,
    /// The current run exceeded a state budget: its remaining output is
    /// refused, which stops the script at its next command, and its finish
    /// completes the command with `resource_exhausted` without cleaning up.
    pub(crate) exhausted: bool,
    /// Widget values the browser sent apart from their commands.
    pub(crate) values: crate::session_values::Values,
}

pub(crate) struct SnapshotRetention {
    pub(crate) lease: blitnoi_delta::SnapshotLease,
    pub(crate) _memory: MemoryLease,
}

impl ReplicaState {
    pub(crate) fn retained_bytes(&self) -> usize {
        // Referenced bodies count once: the content store holds them once
        // for every session, and their own index is bounded apart.
        let payloads = self.tree.payload_bytes();
        8192_usize
            .saturating_add(self.chunks.retained_bytes())
            .saturating_add(payloads)
            .saturating_add(
                4_usize.saturating_mul(
                    self.tree
                        .logical_bytes()
                        .saturating_sub(payloads)
                        .saturating_add(self.tree.log_bytes())
                        .saturating_add(self.tree.effect_bytes())
                        .saturating_add(self.commands.accounted_bytes()),
                ),
            )
            .saturating_add(self.backend.len().saturating_mul(512))
            .saturating_add(
                self.recovered_outcomes
                    .values()
                    .flatten()
                    .map(|outcome| outcome.encoded_len().saturating_add(256))
                    .sum::<usize>(),
            )
    }
    /// Reserve before an operation can clone or grow any retained structure.
    /// The previous page bounds the largest cleanup/update; the incoming bytes
    /// bound content, effects, captured widget state and journal records.
    pub(crate) fn reserve_work(&mut self, incoming: usize) -> Result<(), Error> {
        // A large message is mostly one body (an Arrow table), stored once:
        // the sixteenfold margin for decoded containers and journal records
        // applies to its first megabytes, the rest is reserved twice.
        let margin = incoming
            .saturating_mul(14)
            .min(8 * 1024 * 1024)
            .saturating_add(incoming.saturating_mul(2));
        let payloads = self.tree.payload_bytes();
        self.memory.resize(
            self.retained_bytes()
                .saturating_sub(payloads)
                .saturating_mul(2)
                .saturating_add(payloads)
                .saturating_add(margin)
                .saturating_add(64 * 1024),
        )
    }
}

/// The replica's state, locked. Letting it go sets what [`Replica::hand`]
/// answers the script until the next time: whether output is refused.
pub(crate) struct ReplicaGuard<'a>(MutexGuard<'a, ReplicaState>, &'a AtomicBool);
impl std::ops::Deref for ReplicaGuard<'_> {
    type Target = ReplicaState;
    fn deref(&self) -> &Self::Target {
        &self.0
    }
}
impl std::ops::DerefMut for ReplicaGuard<'_> {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.0
    }
}
impl Drop for ReplicaGuard<'_> {
    fn drop(&mut self) {
        let retained = self.0.retained_bytes();
        // Only shrinking is expected: every growing entry point reserves first.
        debug_assert!(
            retained <= self.0.memory.bytes(),
            "retained {retained} > reserved {} (tree {} log {} effects {} commands {} chunks {})",
            self.0.memory.bytes(),
            self.0.tree.logical_bytes(),
            self.0.tree.log_bytes(),
            self.0.tree.effect_bytes(),
            self.0.commands.accounted_bytes(),
            self.0.chunks.retained_bytes()
        );
        if self.0.memory.resize(retained).is_err() {
            self.0.fault = Some(Error::ResourceExhausted);
        }
        self.1.store(
            self.0.fault.is_some() || self.0.exhausted,
            Ordering::Release,
        );
    }
}

/// Output the script thread handed over without ingesting it (S-12): the
/// ingestion, which encodes, hashes and diffs each element, happens under
/// the replica's lock on whichever thread takes it next, the connection's
/// most often, rather than on the script's with the interpreter attached.
#[derive(Default)]
struct Inbox {
    messages: Vec<(ForwardMsg, Option<usize>)>,
    bytes: usize,
}

/// How much output waits in the inbox before the script thread ingests it
/// itself, the interpreter detached: a session without a connection, whose
/// lock nobody else takes, is bounded too.
const INBOX_MESSAGES: usize = 256;
const INBOX_BYTES: usize = 256 * 1024;

/// Output the connection batches anyway (S-12): it is held until the
/// batch's deadline rather than waking the connection per element.
fn plain_output(message: &ForwardMsg) -> bool {
    !blitnoi_delta::message_has_effect(message)
        && match message.r#type.as_ref() {
            Some(
                forward_msg::Type::Delta(_)
                | forward_msg::Type::NewSession(_)
                | forward_msg::Type::ScriptFinished(_)
                | forward_msg::Type::PageConfigChanged(_)
                | forward_msg::Type::PageInfoChanged(_)
                | forward_msg::Type::Navigation(_)
                | forward_msg::Type::Logo(_)
                | forward_msg::Type::GitInfoChanged(_),
            ) => true,
            Some(forward_msg::Type::SessionStatusChanged(status)) => status.script_is_running,
            _ => false,
        }
}

pub(crate) struct Replica {
    pub(crate) state: Mutex<ReplicaState>,
    pub(crate) changed: Notify,
    /// The connection holds a batch until a deadline of its own: ordinary
    /// output (elements, a run's start or finish) need not wake it, which
    /// would cost a wake and three replica locks per element, contended
    /// with the script thread. Anything else (effects, outcomes, the idle
    /// status, faults) wakes it at once.
    pub(crate) quiet: AtomicBool,
    inbox: Mutex<Inbox>,
    /// The inbox holds output: [`Replica::lock`] ingests it first.
    queued: AtomicBool,
    /// Output is refused, as of the last time the lock was let go.
    refusing: AtomicBool,
    pub(crate) clock: Instant,
    pub(crate) app: Weak<crate::session::App>,
    pub(crate) ticket: String,
    pub(crate) persistence_started: AtomicBool,
    pub(crate) chunk_work: Arc<tokio::sync::Semaphore>,
}

#[expect(
    clippy::multiple_inherent_impl,
    reason = "saving and restoring a replica live in session_checkpoint, with the format"
)]
impl Replica {
    pub(crate) fn new(app: &Arc<crate::session::App>) -> Result<Self, Error> {
        let limits = crate::session_limits::protocol_limits().wire;
        let client = Uuid::new_v4().to_string();
        let mut commands = Commands::new(&limits);
        commands.register(client.clone())?;
        Ok(Self {
            state: Mutex::new(ReplicaState {
                memory: MEMORY.reserve(64 * 1024)?,
                durable_fence: 0,
                lease_deadline: None,
                saving: false,
                recovering: false,
                recovered_outcomes: HashMap::new(),
                tree: ReplicatedSession::new(
                    Uuid::new_v4().to_string(),
                    limits,
                    Arc::clone(&CONTENT),
                )?,
                commands,
                limits,
                generation: 0,
                client,
                tab: String::new(),
                fault: None,
                active_command: None,
                running: false,
                backend: HashMap::new(),
                snapshot: None,
                chunks: crate::session_dataframe::Chunks::default(),
                previous_epoch: None,
                exhausted: false,
                values: crate::session_values::Values::default(),
            }),
            changed: Notify::new(),
            quiet: AtomicBool::new(false),
            inbox: Mutex::default(),
            queued: AtomicBool::new(false),
            refusing: AtomicBool::new(false),
            clock: Instant::now(),
            app: Arc::downgrade(app),
            ticket: new_ticket(),
            persistence_started: AtomicBool::new(false),
            chunk_work: Arc::new(tokio::sync::Semaphore::new(2)),
        })
    }
    /// The state, with the output the script handed over ingested, in its
    /// order, before anything else sees or changes it.
    pub(crate) fn lock(&self) -> ReplicaGuard<'_> {
        let mut state = ReplicaGuard(
            self.state.lock().unwrap_or_else(PoisonError::into_inner),
            &self.refusing,
        );
        // A save captures the page as it is; what came meanwhile waits for
        // its end, as a publication waits (no run is saved, so none does).
        if self.queued.load(Ordering::Acquire) && !state.saving {
            let messages = {
                let mut inbox = self.inbox.lock().unwrap_or_else(PoisonError::into_inner);
                self.queued.store(false, Ordering::Release);
                inbox.bytes = 0;
                std::mem::take(&mut inbox.messages)
            };
            let mut wake = false;
            for (message, size) in messages {
                wake |= self.apply(&mut state, message, size).1;
            }
            if wake {
                self.changed.notify_waiters();
            }
        }
        state
    }

    /// Hands `message`, encoded to `size` bytes when known, to the replica
    /// without ingesting it: the next [`Self::lock`] does. The connection is
    /// woken as a publication would wake it.
    pub(crate) fn hand(&self, message: ForwardMsg, size: Option<usize>) -> Handed {
        if self.refusing.load(Ordering::Acquire) {
            return Handed::Refused;
        }
        let wake = !plain_output(&message) || !self.quiet.load(Ordering::Acquire);
        let bytes = size.unwrap_or_else(|| message.encoded_len());
        let full = {
            let mut inbox = self.inbox.lock().unwrap_or_else(PoisonError::into_inner);
            inbox.messages.push((message, size));
            inbox.bytes = inbox.bytes.saturating_add(bytes);
            self.queued.store(true, Ordering::Release);
            inbox.messages.len() >= INBOX_MESSAGES || inbox.bytes >= INBOX_BYTES
        };
        if wake {
            self.changed.notify_waiters();
        }
        if full { Handed::Full } else { Handed::Taken }
    }

    /// Ingests the output handed over; whether output is still taken.
    pub(crate) fn take_up(&self) -> bool {
        drop(self.lock());
        !self.refusing.load(Ordering::Acquire)
    }
    pub(crate) fn now(&self) -> u64 {
        u64::try_from(self.clock.elapsed().as_millis()).unwrap_or(u64::MAX)
    }
    pub(crate) fn owner_active(&self) -> bool {
        let mut state = self.lock();
        if state
            .lease_deadline
            .is_some_and(|deadline| Instant::now() >= deadline)
        {
            state.fault = Some(Error::OwnershipLost);
        }
        state.fault.is_none()
    }

    pub(crate) async fn writable(&self) -> bool {
        loop {
            let changed = self.changed.notified();
            tokio::pin!(changed);
            changed.as_mut().enable();
            if !self.owner_active() {
                return false;
            }
            if !self.lock().saving {
                return true;
            }
            #[expect(
                clippy::let_underscore_must_use,
                reason = "a timeout only means the save is looked at again"
            )]
            let _: Result<_, tokio::time::error::Elapsed> =
                tokio::time::timeout(std::time::Duration::from_secs(1), changed).await;
        }
    }

    pub(crate) fn publish(&self, bytes: Bytes) -> bool {
        ForwardMsg::decode(bytes).map_or_else(
            |_| {
                self.lock().fault = Some(Error::InvalidMessage);
                self.changed.notify_waiters();
                false
            },
            |message| self.publish_message(message),
        )
    }
    pub(crate) fn publish_message(&self, message: ForwardMsg) -> bool {
        self.publish_sized(message, None)
    }

    /// Publishes `message`, encoded to `size` bytes when the caller knows.
    pub(crate) fn publish_sized(&self, message: ForwardMsg, size: Option<usize>) -> bool {
        let mut state = self.lock();
        let (published, wake) = self.apply(&mut state, message, size);
        drop(state);
        if wake {
            self.changed.notify_waiters();
        }
        published
    }

    /// Ingests `message` into the locked `state`: whether it was taken, and
    /// whether the connection is to be woken for it.
    #[expect(
        clippy::too_many_lines,
        reason = "the steps of a publication, in the order they are taken"
    )]
    fn apply(
        &self,
        state: &mut ReplicaState,
        message: ForwardMsg,
        size: Option<usize>,
    ) -> (bool, bool) {
        if state
            .lease_deadline
            .is_some_and(|deadline| Instant::now() >= deadline)
        {
            state.fault = Some(Error::OwnershipLost);
        }
        if state.fault.is_some() || state.saving {
            return (false, false);
        }
        let now = self.now();
        let mut message = message;
        if state.exhausted {
            match message.r#type.as_ref() {
                // A new run begins without the exhausted one having ended: a
                // rerun superseded it before its `ScriptFinished`. The budget
                // was that run's; its command ends, and this run is admitted.
                Some(forward_msg::Type::NewSession(_)) => {
                    state.running = false;
                    state.exhausted = false;
                    if let Some((id, seq)) = state.active_command.take() {
                        // The run is over either way; a command the log no longer knows has no
                        // outcome to record.
                        drop(state.commands.finish(
                            &id,
                            seq,
                            wire::command_outcome::Status::Cancelled,
                            "resource_exhausted",
                            now,
                        ));
                    }
                }
                // The run ends: as an interruption, not as a success that
                // would remove what the budget kept it from sending.
                Some(forward_msg::Type::ScriptFinished(_)) => {
                    message.r#type = Some(forward_msg::Type::ScriptFinished(
                        forward_msg::ScriptFinishedStatus::FinishedEarlyForRerun.into(),
                    ));
                    // The finish and the outcome record grow the journal and
                    // the command log: reserve before them, like every ingest.
                    if state.reserve_work(message.encoded_len()).is_err() {
                        state.fault = Some(Error::ResourceExhausted);
                        return (false, true);
                    }
                    let ended = state.tree.ingest_live(message, now).is_ok();
                    state.running = false;
                    state.exhausted = false;
                    if let Some((id, seq)) = state.active_command.take() {
                        // The run ends either way; a command the log no longer knows has no outcome
                        // to record.
                        drop(state.commands.finish(
                            &id,
                            seq,
                            wire::command_outcome::Status::Cancelled,
                            "resource_exhausted",
                            now,
                        ));
                    }
                    return (ended, true);
                }
                // Output of the exhausted run: refused, which stops the script.
                Some(
                    forward_msg::Type::Delta(_)
                    | forward_msg::Type::PageConfigChanged(_)
                    | forward_msg::Type::PageInfoChanged(_)
                    | forward_msg::Type::Navigation(_)
                    | forward_msg::Type::Logo(_),
                ) => return (false, false),
                _ => {}
            }
        }
        let is_output = matches!(
            message.r#type.as_ref(),
            Some(forward_msg::Type::Delta(_) | forward_msg::Type::NewSession(_))
        );
        let plain = plain_output(&message);
        let result = (|| {
            state.reserve_work(size.unwrap_or_else(|| message.encoded_len()))?;
            let started = matches!(message.r#type, Some(forward_msg::Type::NewSession(_)));
            let finished = match message.r#type.as_ref() {
                Some(forward_msg::Type::ScriptFinished(status)) => Some(*status),
                _ => None,
            };
            let backend = match message.r#type.as_ref() {
                Some(forward_msg::Type::BackendOperationResponse(response)) => {
                    Some(response.request_id.clone())
                }
                _ => None,
            };
            let idle = matches!(&message.r#type,Some(forward_msg::Type::SessionStatusChanged(status)) if !status.script_is_running);
            state.tree.ingest_live(message, now)?;
            if started {
                state.running = true;
            }
            if let Some(status) = finished {
                #[expect(
                    clippy::map_err_ignore,
                    reason = "a status the enum does not know is an invalid message"
                )]
                let status = forward_msg::ScriptFinishedStatus::try_from(status)
                    .map_err(|_| Error::InvalidMessage)?;
                if status != forward_msg::ScriptFinishedStatus::FinishedEarlyForRerun {
                    state.running = false;
                    if state.recovering {
                        if state.tree.runtime_ready() {
                            state.recovering = false;
                        } else {
                            state.fault = Some(Error::RecoveryFailed);
                        }
                    }
                    if let Some((id, seq)) = state.active_command.take() {
                        state.commands.finish(
                            &id,
                            seq,
                            wire::command_outcome::Status::Completed,
                            "",
                            now,
                        )?;
                    }
                }
            }
            if idle {
                state.running = false;
            }
            if let Some(request) = backend
                && let Some((id, seq)) = state.backend.remove(&request)
            {
                state.commands.finish(
                    &id,
                    seq,
                    wire::command_outcome::Status::Completed,
                    "",
                    now,
                )?;
            }
            Ok(())
        })();
        match result {
            // A budget the script's output exceeded is the run's failure, not
            // the session's: the tree is unchanged, the script stops at its
            // next command, and the command ends with `resource_exhausted`.
            Err(Error::ResourceExhausted) if is_output && state.running => {
                crate::session_metrics::count(crate::session_metrics::REFUSALS, "state");
                state.exhausted = true;
            }
            Err(error) => state.fault = Some(error),
            Ok(()) => {}
        }
        (
            result.is_ok(),
            result.is_err() || !plain || !self.quiet.load(Ordering::Acquire),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::session::App;
    use blitnoi_proto::{Delta, NewSession};

    #[test]
    fn a_ticket_is_random() {
        let ticket = new_ticket();
        assert_eq!(ticket.len(), 2 * TICKET_BYTES);
        assert_ne!(ticket, new_ticket());
    }

    fn app() -> Arc<App> {
        Arc::new(App::new("app.py"))
    }

    fn new_session(run: &str) -> ForwardMsg {
        ForwardMsg {
            metadata: Some(blitnoi_proto::ForwardMsgMetadata {
                run: Some(blitnoi_proto::RunIdentity {
                    script_run_id: run.into(),
                    ..Default::default()
                }),
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
            ..Default::default()
        }
    }

    fn delta() -> ForwardMsg {
        ForwardMsg {
            r#type: Some(forward_msg::Type::Delta(Delta::default())),
            ..Default::default()
        }
    }

    #[test]
    fn a_new_run_is_admitted_after_the_exhausted_one_was_superseded() {
        // The run that spent its budget never sent `ScriptFinished`: a rerun
        // superseded it. The next run's `NewSession` must not be refused for
        // good, which left the session unable to run again.
        let replica = Replica::new(&app()).unwrap();
        assert!(replica.publish(Bytes::from(new_session("first").encode_to_vec())));
        {
            let mut state = replica.lock();
            assert!(state.running);
            state.exhausted = true;
            state.active_command = Some(("cmd".to_owned(), 1));
        }
        assert!(!replica.publish(Bytes::from(delta().encode_to_vec())));

        assert!(replica.publish(Bytes::from(new_session("second").encode_to_vec())));

        let state = replica.lock();
        assert!(!state.exhausted);
        assert!(state.running);
        assert_eq!(state.active_command, None);
        assert_eq!(state.fault, None);
    }

    #[test]
    fn a_large_external_body_stays_within_its_reservation() {
        // A whole element sent apart is a body the content store holds once,
        // like a field payload: counted fourfold, a 20 MiB Markdown went
        // beyond what its ingestion reserved, then faulted the session.
        let replica = Replica::new(&app()).unwrap();
        assert!(replica.publish(Bytes::from(new_session("run").encode_to_vec())));
        let body = 20 * 1024 * 1024;
        let message = ForwardMsg {
            metadata: Some(blitnoi_proto::ForwardMsgMetadata {
                delta_path: vec![0, 0],
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::Delta(Delta {
                r#type: Some(blitnoi_proto::delta::Type::NewElement(
                    blitnoi_proto::Element {
                        r#type: Some(blitnoi_proto::element::Type::Markdown(
                            blitnoi_proto::Markdown {
                                body: "x".repeat(body),
                                ..Default::default()
                            },
                        )),
                        ..Default::default()
                    },
                )),
                ..Default::default()
            })),
            ..Default::default()
        };
        assert!(replica.publish(Bytes::from(message.encode_to_vec())));

        let state = replica.lock();
        assert_eq!(state.fault, None);
        assert!(state.tree.payload_bytes() >= body);
        assert!(state.retained_bytes() < 2 * body);
        drop(state);
    }

    fn markdown(index: u32, body: &str) -> ForwardMsg {
        ForwardMsg {
            metadata: Some(blitnoi_proto::ForwardMsgMetadata {
                delta_path: vec![0, index],
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::Delta(Delta {
                r#type: Some(blitnoi_proto::delta::Type::NewElement(
                    blitnoi_proto::Element {
                        r#type: Some(blitnoi_proto::element::Type::Markdown(
                            blitnoi_proto::Markdown {
                                body: body.into(),
                                ..Default::default()
                            },
                        )),
                        ..Default::default()
                    },
                )),
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    #[test]
    fn handed_output_is_ingested_before_anything_reads_the_state() {
        let replica = Replica::new(&app()).unwrap();
        assert!(replica.publish_message(new_session("run")));
        let before = replica.lock().tree.node_count();
        assert_eq!(replica.hand(markdown(0, "a"), None), Handed::Taken);
        assert_eq!(replica.hand(markdown(1, "b"), None), Handed::Taken);
        assert!(replica.queued.load(Ordering::Acquire));

        // The run's end, published from the runtime's thread, goes behind.
        assert!(replica.publish_message(ForwardMsg {
            r#type: Some(forward_msg::Type::ScriptFinished(
                forward_msg::ScriptFinishedStatus::FinishedSuccessfully.into(),
            )),
            ..Default::default()
        }));

        let state = replica.lock();
        assert_eq!(state.tree.node_count(), before + 2);
        assert!(!state.running);
        assert_eq!(state.fault, None);
        assert!(!replica.queued.load(Ordering::Acquire));
    }

    #[test]
    fn a_run_past_its_budget_has_its_handed_output_refused_until_the_next_run() {
        let replica = Replica::new(&app()).unwrap();
        assert!(replica.publish_message(new_session("first")));
        replica.lock().exhausted = true;
        assert_eq!(replica.hand(markdown(0, "a"), None), Handed::Refused);

        assert!(replica.publish_message(new_session("second")));
        assert_eq!(replica.hand(markdown(0, "a"), None), Handed::Taken);
        assert!(replica.take_up());
    }

    #[test]
    fn a_full_inbox_is_for_the_script_to_ingest() {
        let replica = Replica::new(&app()).unwrap();
        assert!(replica.publish_message(new_session("run")));
        let handed: Vec<Handed> = (0..u32::try_from(INBOX_MESSAGES).unwrap())
            .map(|index| replica.hand(markdown(index, "x"), None))
            .collect();
        assert!(
            handed[..INBOX_MESSAGES - 1]
                .iter()
                .all(|h| *h == Handed::Taken)
        );
        assert_eq!(handed[INBOX_MESSAGES - 1], Handed::Full);

        assert!(replica.take_up());
        assert!(!replica.queued.load(Ordering::Acquire));
        assert_eq!(replica.inbox.lock().unwrap().bytes, 0);
    }

    #[test]
    fn handed_output_waits_for_a_save_to_end() {
        let replica = Replica::new(&app()).unwrap();
        assert!(replica.publish_message(new_session("run")));
        let before = replica.lock().tree.node_count();
        replica.lock().saving = true;
        assert_eq!(replica.hand(markdown(0, "a"), None), Handed::Taken);
        assert_eq!(replica.lock().tree.node_count(), before);

        replica.lock().saving = false;
        assert_eq!(replica.lock().tree.node_count(), before + 1);
    }

    #[tokio::test]
    async fn a_refused_publication_fails_the_send_rather_than_spinning() {
        let replica = Arc::new(Replica::new(&app()).unwrap());
        assert!(replica.publish(Bytes::from(new_session("first").encode_to_vec())));
        replica.lock().exhausted = true;
        let (channel, _receiver) = tokio::sync::mpsc::channel(1);
        let output = crate::session_output::Output::replicated(channel, Arc::clone(&replica));

        let sent = tokio::time::timeout(
            std::time::Duration::from_secs(5),
            output.send(Bytes::from(delta().encode_to_vec())),
        )
        .await
        .expect("the send ends rather than looping on the refusal");

        assert!(sent.is_err());
        assert_eq!(replica.lock().fault, None);
    }
}
