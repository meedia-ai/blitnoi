// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Durable protocol ownership and idle checkpoints. Storage I/O runs on the
//! blocking pool; sockets keep admitting bounded commands while saving, but
//! dispatch and new runtime starts wait at the same barrier.
use crate::script::ClientContext;
use crate::script::{EvictOutcome, LeaseRefused, RestoreRefused, ScriptRunner};
use crate::session::{App, Parked, ResumeDelivery, Session};
use crate::session_replica::{MEMORY, Replica};
use blitnoi_delta::{Commands, Error};
use blitnoi_proto::{BackMsg, ClientState, back_msg};
use prost::Message as _;
use std::collections::HashMap;
use std::sync::{Arc, atomic::Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tokio::sync::mpsc;

/// What stands for a time past the clock's range: a century.
pub(crate) const CENTURY: Duration = Duration::from_hours(100 * 365 * 24);

/// How long between two renewals, of a lease that lasts 40 seconds.
const RENEWAL: Duration = Duration::from_secs(10);
/// The same while the store does not answer.
const RETRY: Duration = Duration::from_secs(5);

/// When a lease of `lease` taken at `started` ends; one past the clock's
/// range lasts the century the clock can still count.
fn lease_end(started: Instant, lease: Duration) -> Instant {
    started
        .checked_add(lease)
        .or_else(|| started.checked_add(CENTURY))
        .unwrap_or(started)
}

pub(crate) const BUILD: &str = env!("BLITNOI_SESSION_BUILD");

#[derive(Clone, prost::Message)]
struct PageCheckpoint {
    #[prost(uint32, tag = "1")]
    format: u32,
    #[prost(bytes = "bytes", tag = "2")]
    core: bytes::Bytes,
    #[prost(message, repeated, tag = "3")]
    chunks: Vec<crate::session_dataframe::SavedChunk>,
    /// The page's media bodies, within the configured budget (format 2).
    #[prost(message, repeated, tag = "4")]
    media: Vec<crate::media::CheckpointMedia>,
}

fn unix_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .ok()
        .and_then(|time| u64::try_from(time.as_millis()).ok())
        .unwrap_or(0)
}

pub(crate) async fn initialize(
    session: &Session,
    app: &Arc<App>,
    replica: &Arc<Replica>,
) -> Result<(), LeaseRefused> {
    if !app.protocol_durable() {
        return Ok(());
    }
    if replica.lock().durable_fence == 0 {
        let runner = session.protocol_runner();
        let id = Arc::clone(session.id());
        let viewer = session.user_info();
        let ticket = replica.ticket.clone();
        let tab = replica.lock().tab.clone();
        let started = Instant::now();
        let (fence, lease) = tokio::task::spawn_blocking(move || {
            runner.protocol_begin(&id, &viewer, &ticket, &tab, BUILD)
        })
        .await
        .unwrap_or(Err(LeaseRefused::Lost))?;
        let mut state = replica.lock();
        state.durable_fence = fence;
        state.lease_deadline = Some(lease_end(started, lease));
    }
    if !replica.owner_active() {
        return Err(LeaseRefused::Lost);
    }
    background(
        replica,
        Arc::clone(session.id()),
        session.protocol_runner(),
        app.protocol_ttl(),
    );
    Ok(())
}

fn background(
    persisted: &Arc<Replica>,
    id: Arc<str>,
    runner: Arc<dyn ScriptRunner>,
    ttl: Duration,
) {
    if persisted.persistence_started.swap(true, Ordering::AcqRel) {
        return;
    }
    let weak = Arc::downgrade(persisted);
    tokio::spawn(async move {
        let ttl = ttl.max(Duration::from_secs(120));
        let mut saved = None;
        let mut saved_at = Instant::now();
        let mut wait = RENEWAL;
        loop {
            tokio::time::sleep(wait).await;
            let Some(replica) = weak.upgrade() else {
                return;
            };
            if !replica.owner_active() {
                replica.changed.notify_waiters();
                return;
            }
            let fence = replica.lock().durable_fence;
            let renewal = {
                let (runner, id) = (Arc::clone(&runner), Arc::clone(&id));
                let started = Instant::now();
                tokio::task::spawn_blocking(move || runner.protocol_renew(&id, fence))
                    .await
                    .unwrap_or(Err(LeaseRefused::Lost))
                    .map(|lease| lease_end(started, lease))
            };
            let deadline = match renewal {
                Ok(deadline) => deadline,
                // The lease holds until its deadline, which `owner_active`
                // checks before the next try.
                Err(LeaseRefused::Unavailable) => {
                    wait = RETRY;
                    continue;
                }
                Err(LeaseRefused::Lost) => {
                    replica.lock().fault = Some(Error::OwnershipLost);
                    replica.changed.notify_waiters();
                    return;
                }
            };
            wait = RENEWAL;
            replica.lock().lease_deadline = Some(deadline);
            let revision = {
                let state = replica.lock();
                (state.tree.revision(), state.chunks.revision())
            };
            if (saved.as_ref() != Some(&revision)
                || saved_at.elapsed() >= ttl.checked_div(2).unwrap_or(ttl))
                && matches!(
                    save(&replica, Arc::clone(&runner), Arc::clone(&id), false, ttl).await,
                    EvictOutcome::Stored { .. }
                )
            {
                saved = Some(revision);
                saved_at = Instant::now();
            }
        }
    });
}

#[expect(
    clippy::too_many_lines,
    reason = "the steps of a checkpoint, in the order they are taken"
)]
pub(crate) async fn save(
    replica: &Arc<Replica>,
    runner: Arc<dyn ScriptRunner>,
    id: Arc<str>,
    release: bool,
    ttl: Duration,
) -> EvictOutcome {
    if !replica.owner_active() {
        return EvictOutcome::Failed;
    }
    // Media bodies are read before the capture, off the replica lock: files
    // and objects block. The list is at most one run stale, within its budget.
    let media_budget = replica
        .app
        .upgrade()
        .map_or(0, |app| app.http_options().checkpoint_media_max_bytes);
    let media = if media_budget == 0 {
        Vec::new()
    } else {
        let session = Arc::clone(&id);
        tokio::task::spawn_blocking(move || {
            crate::media::media_files().checkpoint_media(
                &session,
                usize::try_from(media_budget).unwrap_or(usize::MAX),
            )
        })
        .await
        .unwrap_or_default()
    };
    let captured = {
        let mut state = replica.lock();
        if state.saving
            || state.running
            || state.active_command.is_some()
            || !state.backend.is_empty()
            || !state.tree.runtime_ready()
            || state.durable_fence == 0
        {
            return EvictOutcome::Failed;
        }
        let reserve = 8_usize
            .saturating_mul(
                state
                    .tree
                    .logical_bytes()
                    .saturating_add(state.tree.effect_bytes())
                    .saturating_add(state.commands.accounted_bytes())
                    .saturating_add(state.chunks.retained_bytes()),
            )
            .saturating_add(64 * 1024);
        let Ok(memory) = MEMORY.reserve(reserve) else {
            return EvictOutcome::Failed;
        };
        // Under the lock, what the page holds, its payloads shared; the
        // encoding, which walks up to `snapshot_bytes`, waits until after.
        let Ok(core) = blitnoi_delta::capture_checkpoint(
            &state.tree,
            &state.commands,
            BUILD,
            &id,
            state.durable_fence,
        ) else {
            return EvictOutcome::Failed;
        };
        let chunks = state
            .chunks
            .checkpoint(&state.tree, replica.now(), unix_ms());
        state.saving = true;
        (
            state.durable_fence,
            core,
            chunks,
            usize::try_from(state.limits.snapshot_bytes).unwrap_or(usize::MAX),
            memory,
        )
    };
    let (fence, core, chunks, snapshot_bytes, memory) = captured;
    // Encoding a page takes as long as the page is large: off the runtime's
    // threads, and off the replica's lock, which the script thread takes
    // with the interpreter attached.
    let encoded = tokio::task::spawn_blocking(move || {
        let core = blitnoi_delta::encode_checkpoint(&core, snapshot_bytes).ok()?;
        let mut checkpoint = PageCheckpoint {
            format: 2,
            core,
            chunks,
            media: Vec::new(),
        };
        // The page and its chunks keep their limit; media have their own.
        if checkpoint.encoded_len() > snapshot_bytes {
            return None;
        }
        checkpoint.media = media;
        Some(checkpoint.encode_to_vec())
    })
    .await
    .ok()
    .flatten();
    let Some(bytes) = encoded else {
        // Nothing went to the store: the session is as it was.
        replica.lock().saving = false;
        replica.changed.notify_waiters();
        return EvictOutcome::Failed;
    };
    let (result, renewed) = tokio::task::spawn_blocking(move || {
        let result = runner.protocol_save(&id, fence, &bytes, release, ttl);
        crate::session_metrics::count(
            crate::session_metrics::CHECKPOINTS,
            match result {
                EvictOutcome::Stored { .. } if release => "released",
                EvictOutcome::Stored { .. } => "stored",
                EvictOutcome::TooLarge { .. } | EvictOutcome::Failed => "failed",
            },
        );
        // After an ambiguous store response, prove ownership again before
        // allowing any queued callback or background run to execute.
        let started = Instant::now();
        let renewed = (!matches!(result, EvictOutcome::Stored { .. })).then(|| {
            runner
                .protocol_renew(&id, fence)
                .map(|lease| lease_end(started, lease))
        });
        drop(memory);
        (result, renewed)
    })
    .await
    .unwrap_or((EvictOutcome::Failed, Some(Err(LeaseRefused::Lost))));
    {
        let mut state = replica.lock();
        state.saving = false;
        // A store that does not answer leaves the lease as it was; the runner
        // says it is lost when the write that failed was the release itself.
        let holds = renewed.map_or(!release, |renewed| {
            renewed == Err(LeaseRefused::Unavailable)
        });
        let active = holds
            && state
                .lease_deadline
                .is_some_and(|deadline| Instant::now() < deadline);
        if let Some(deadline) = renewed
            .and_then(Result::ok)
            .filter(|deadline| Instant::now() < *deadline)
        {
            state.lease_deadline = Some(deadline);
        } else if !active {
            crate::session_metrics::count(crate::session_metrics::CHECKPOINTS, "ownership_lost");
            state.fault = Some(Error::OwnershipLost);
        } else {
            // Our existing lease is still active.
        }
    }
    replica.changed.notify_waiters();
    result
}

/// Restores a session from its checkpoint, for the connection that asks.
///
/// A connection that goes away meanwhile leaves the session parked, as a
/// browser that left, rather than dropped with the store's lease held
/// until it lapses: the restore runs on, and delivers it either way.
pub(crate) async fn restore(
    app: &Arc<App>,
    runner: Arc<dyn ScriptRunner>,
    id: String,
    viewer: String,
    ticket: String,
    tab: String,
) -> Option<ResumeDelivery> {
    let (reply, received) = tokio::sync::oneshot::channel();
    let app = Arc::clone(app);
    tokio::spawn(async move {
        let restored = restore_inner(Arc::clone(&app), runner, id, viewer, ticket, tab)
            .await
            .map(|parked| ResumeDelivery::new(&app, parked));
        // A connection gone takes no delivery: dropping it parks the session.
        drop(reply.send(restored));
    });
    received.await.ok().flatten()
}

async fn restore_inner(
    app: Arc<App>,
    runner: Arc<dyn ScriptRunner>,
    id: String,
    viewer: String,
    ticket: String,
    tab: String,
) -> Option<Parked> {
    if !app.protocol_durable() || !app.protocol_wait_ended(&id).await {
        return None;
    }
    let limits = crate::session_limits::protocol_limits().wire;
    // Signed captured checkpoints have bounded node/journal cardinalities. The
    // reservation also covers Python's envelope, decompression and native copy.
    // The snapshot's limit is validated to at most 1 GiB.
    let reserve = limits
        .snapshot_bytes
        .checked_mul(8)?
        .checked_add(u64::from(limits.max_nodes).checked_mul(1024)?)?
        .checked_add(64 * 1024)?;
    let memory = MEMORY.reserve(usize::try_from(reserve).ok()?).ok()?;
    let started = Instant::now();
    let resumed = {
        let (runner, id, viewer, ticket, tab) = (
            Arc::clone(&runner),
            id.clone(),
            viewer.clone(),
            ticket.clone(),
            tab.clone(),
        );
        let resumed = tokio::task::spawn_blocking(move || {
            runner.protocol_restore(&id, &viewer, &ticket, &tab, BUILD)
        })
        .await
        .unwrap_or_else(|_| {
            Err(RestoreRefused::Refused {
                reason: "unavailable".to_owned(),
            })
        });
        match resumed {
            Ok(resumed) => resumed,
            Err(refused) => {
                crate::session_metrics::count(crate::session_metrics::RESTORES, "refused");
                if let RestoreRefused::Refused { reason } = refused {
                    app.count_resume_refused(reason);
                }
                return None;
            }
        }
    };
    let checkpoint_bytes = u64::try_from(resumed.checkpoint.len()).unwrap_or(u64::MAX);
    // Decoding and rebuilding a page of up to `snapshot_bytes` is work that
    // takes as long as the page is large: off the runtime's threads.
    let restored = {
        let (app, id) = (Arc::clone(&app), id.clone());
        let (fence, deadline, checkpoint) = (
            resumed.fence,
            lease_end(started, resumed.lease),
            resumed.checkpoint,
        );
        tokio::task::spawn_blocking(move || {
            Replica::restore(&app, &id, ticket, tab, fence, deadline, checkpoint, memory)
        })
        .await
        .ok()
        .and_then(Result::ok)
    };
    let (replica, media) = if let Some((replica, media)) = restored {
        (Arc::new(replica), media)
    } else {
        crate::session_metrics::count(crate::session_metrics::RESTORES, "failed");
        let cleanup_id = id.clone();
        // The restore failed either way; a cleanup that panicked has nothing to undo.
        drop(tokio::task::spawn_blocking(move || runner.end_session(&cleanup_id, None)).await);
        return None;
    };
    let (outbox, outgoing) = mpsc::channel(crate::session::OUTBOX_CAPACITY);
    let output = crate::session_output::Output::replicated(outbox, Arc::clone(&replica));
    let session = Session::start_output(Arc::clone(&app), runner, output, Some(Arc::from(id)))
        .following_shared_state();
    session.set_client(ClientContext {
        user_info: viewer,
        ..Default::default()
    });
    session.mark_resumed();
    session.protocol_restore_page(resumed.page_script_hash);
    crate::session_replica::register(Arc::clone(session.id()), &replica);
    // The restored page shows its media at once, under the URLs it holds,
    // granted to this session's viewer; the rebuild run refers to them again
    // or lets them go.
    crate::media::media_files().restore_media(session.id(), media);
    crate::session_metrics::count(crate::session_metrics::RESTORES, "restored");
    app.count_resume(checkpoint_bytes);
    Some(Parked { session, outgoing })
}

/// Drops from `widgets` the uploaded files `session_id` does not hold in this
/// process; true when a value changed.
fn forget_missing_uploads(session_id: &str, widgets: &mut blitnoi_proto::WidgetStates) -> bool {
    use blitnoi_proto::widget_state::Value;
    let mut changed = false;
    for widget in &mut widgets.widgets {
        let Some(Value::FileUploaderStateValue(state)) = &mut widget.value else {
            continue;
        };
        let ids: Vec<String> = state
            .uploaded_file_info
            .iter()
            .map(|f| f.file_id.clone())
            .collect();
        let held: std::collections::HashSet<String> = crate::uploads::uploaded_files()
            .get(session_id, &ids)
            .iter()
            .map(|file| file.file_id.clone())
            .collect();
        let before = state.uploaded_file_info.len();
        state
            .uploaded_file_info
            .retain(|f| held.contains(&f.file_id));
        changed |= state.uploaded_file_info.len() != before;
    }
    changed
}

pub(crate) fn rebuild(session: &Session, replica: &Replica) {
    let widgets = {
        let mut state = replica.lock();
        if !state.recovering {
            return;
        }
        state.saving = false;
        state.running = true;
        state.tree.snapshot().snapshot.widgets
    };
    replica.changed.notify_waiters();
    session.handle(BackMsg {
        r#type: Some(back_msg::Type::RerunScript(ClientState {
            widget_states: widgets,
            ..Default::default()
        })),
        ..Default::default()
    });
}

impl Replica {
    #[expect(
        clippy::too_many_arguments,
        reason = "a restore takes the parked session's parts one by one"
    )]
    fn restore(
        app: &Arc<App>,
        id: &str,
        ticket: String,
        tab: String,
        fence: u64,
        deadline: Instant,
        bytes: bytes::Bytes,
        memory: blitnoi_delta::MemoryLease,
    ) -> Result<(Self, Vec<crate::media::CheckpointMedia>), Error> {
        let mut replica = Self::new(app)?;
        let limits = crate::session_limits::protocol_limits().wire;
        let media_budget = app.http_options().checkpoint_media_max_bytes;
        if u64::try_from(bytes.len()).unwrap_or(u64::MAX)
            > limits.snapshot_bytes.saturating_add(media_budget)
        {
            return Err(Error::ResourceExhausted);
        }
        #[expect(
            clippy::map_err_ignore,
            reason = "a checkpoint that does not decode is an invalid message, whatever the decoder saw"
        )]
        let checkpoint = PageCheckpoint::decode(bytes).map_err(|_| Error::InvalidMessage)?;
        if checkpoint.format != 2 || checkpoint.chunks.len() > 128 || checkpoint.media.len() > 4096
        {
            return Err(Error::InvalidMessage);
        }
        let mut media_bytes = 0_u64;
        for item in &checkpoint.media {
            media_bytes =
                media_bytes.saturating_add(u64::try_from(item.data.len()).unwrap_or(u64::MAX));
        }
        if media_bytes > media_budget {
            return Err(Error::ResourceExhausted);
        }
        let restored = blitnoi_delta::restore_checkpoint(
            // Keep core page references from retaining the envelope's chunk
            // bodies after those independent references expire.
            bytes::Bytes::copy_from_slice(&checkpoint.core),
            BUILD,
            id,
            fence,
            limits,
            Arc::clone(&super::session_replica::CONTENT),
            0,
        )?;
        let mut tree = restored.tree;
        // Uploads are process-local: a file the restoring process does not
        // hold is dropped from its uploader's value, so the page and the
        // rebuilt runtime agree that it is gone instead of showing a chip
        // whose bytes nothing can read.
        let mut widgets = tree.widget_states().clone();
        if forget_missing_uploads(id, &mut widgets) {
            tree.set_widgets(widgets, replica.now())?;
        }
        let chunks = crate::session_dataframe::Chunks::restore(
            checkpoint.chunks,
            &tree,
            replica.now(),
            unix_ms(),
        )?;
        let previous_epoch = tree.revision().epoch;
        tree.reincarnate(uuid::Uuid::new_v4().to_string())?;
        let recovered_outcomes: HashMap<_, _> = restored
            .commands
            .checkpoint()
            .into_iter()
            .map(|client| {
                (
                    client.id,
                    client
                        .records
                        .into_iter()
                        .filter_map(|record| record.outcome)
                        .collect(),
                )
            })
            .collect();
        let mut state = replica
            .state
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        state.memory = memory;
        state.tree = tree;
        state.chunks = chunks;
        state.commands = Commands::new(&limits);
        let client = state.client.clone();
        state.commands.register(client)?;
        state.recovered_outcomes = recovered_outcomes;
        state.durable_fence = fence;
        state.lease_deadline = Some(deadline);
        state.saving = true;
        state.recovering = true;
        state.tab = tab;
        state.previous_epoch = Some(previous_epoch);
        let retained = state.retained_bytes();
        state.memory.resize(retained)?;
        drop(state);
        replica.ticket = ticket;
        // Detached from the envelope, as the chunk bodies are.
        let media = checkpoint
            .media
            .into_iter()
            .map(|item| crate::media::CheckpointMedia {
                data: bytes::Bytes::copy_from_slice(&item.data),
                ..item
            })
            .collect();
        Ok((replica, media))
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use axum::{
        extract::{Path, State},
        http::{HeaderMap, Method, StatusCode},
    };
    use blitnoi_proto::{
        Dataframe, DataframeChunkRequestPayload, Delta, Element, ForwardMsg, ForwardMsgMetadata,
        LazyDataframe, NewSession, delta, element, forward_msg,
    };
    use bytes::Bytes;
    use std::sync::{Mutex, atomic::AtomicUsize};

    #[test]
    fn referenced_bodies_count_once_in_the_accounted_memory() {
        // A page's large table is held once by the content store for every
        // session that shows it: the session's accounted memory counts its
        // bytes once, not fourfold like its own structures (R-6, R-12).
        use blitnoi_proto::{
            ArrowData, Dataframe, Delta, Markdown, NewSession, delta, element, forward_msg,
        };
        let app = Arc::new(App::new("app.py").with_http_options(crate::HttpOptions::default()));
        let replica = Replica::new(&app).unwrap();
        let mut state = replica.lock();
        state.reserve_work(64 * 1024 * 1024).unwrap();
        state
            .tree
            .ingest(
                ForwardMsg {
                    metadata: Some(ForwardMsgMetadata {
                        run: Some(blitnoi_proto::RunIdentity {
                            script_run_id: "run".into(),
                            ..Default::default()
                        }),
                        ..Default::default()
                    }),
                    r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
                    ..Default::default()
                },
                0,
            )
            .unwrap();
        let before = state.retained_bytes();
        let body = 4 * 1024 * 1024;
        state
            .tree
            .ingest(
                ForwardMsg {
                    metadata: Some(ForwardMsgMetadata {
                        delta_path: vec![0, 0],
                        ..Default::default()
                    }),
                    r#type: Some(forward_msg::Type::Delta(Delta {
                        r#type: Some(delta::Type::NewElement(Element {
                            r#type: Some(element::Type::Dataframe(Dataframe {
                                arrow_data: Some(ArrowData {
                                    data: Bytes::from(vec![7_u8; body]),
                                    styler: None,
                                }),
                                ..Default::default()
                            })),
                            ..Default::default()
                        })),
                        ..Default::default()
                    })),
                    ..Default::default()
                },
                1,
            )
            .unwrap();
        assert!(state.tree.payload_bytes() >= body);
        let retained = state.retained_bytes() - before;
        assert!(retained >= body, "{retained}");
        assert!(retained < 2 * body, "counted more than once: {retained}");
        // Replacing the table releases its share.
        state
            .tree
            .ingest(
                ForwardMsg {
                    metadata: Some(ForwardMsgMetadata {
                        delta_path: vec![0, 0],
                        ..Default::default()
                    }),
                    r#type: Some(forward_msg::Type::Delta(Delta {
                        r#type: Some(delta::Type::NewElement(Element {
                            r#type: Some(element::Type::Markdown(Markdown {
                                body: "gone".into(),
                                ..Default::default()
                            })),
                            ..Default::default()
                        })),
                        ..Default::default()
                    })),
                    ..Default::default()
                },
                2,
            )
            .unwrap();
        assert_eq!(state.tree.payload_bytes(), 0);
        #[expect(
            clippy::integer_division,
            reason = "a quarter of the body, rounded down"
        )]
        let quarter = body / 4;
        assert!(state.retained_bytes() - before < quarter);
        drop(state);
    }

    #[test]
    fn a_rebuild_that_does_not_reach_readiness_faults_with_recovery_failed() {
        // While the runtime rebuilds after a restore, a run that ends without
        // bringing the page to readiness (a compile error) is a recovery
        // failure, reported as such; a successful run ends the rebuild (S-25).
        use blitnoi_proto::{NewSession, forward_msg};
        let app = Arc::new(App::new("app.py").with_http_options(crate::HttpOptions::default()));
        let new_session = || ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                run: Some(blitnoi_proto::RunIdentity {
                    script_run_id: "rebuild".into(),
                    ..Default::default()
                }),
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
            ..Default::default()
        };
        let finished = |status: forward_msg::ScriptFinishedStatus| ForwardMsg {
            r#type: Some(forward_msg::Type::ScriptFinished(status.into())),
            ..Default::default()
        };
        let failing = Replica::new(&app).unwrap();
        {
            let mut state = failing.lock();
            state.reserve_work(65536).unwrap();
            state.recovering = true;
            state.running = true;
        }
        assert!(failing.publish_message(new_session()));
        assert!(failing.publish_message(finished(
            forward_msg::ScriptFinishedStatus::FinishedWithCompileError
        )));
        let state = failing.lock();
        assert!(
            matches!(state.fault, Some(Error::RecoveryFailed)),
            "{:?}",
            state.fault
        );
        assert_eq!(state.fault.as_ref().unwrap().code(), "recovery_failed");
        drop(state);

        let recovering = Replica::new(&app).unwrap();
        {
            let mut setup = recovering.lock();
            setup.reserve_work(65536).unwrap();
            setup.recovering = true;
            setup.running = true;
        }
        assert!(recovering.publish_message(new_session()));
        assert!(recovering.publish_message(finished(
            forward_msg::ScriptFinishedStatus::FinishedSuccessfully
        )));
        let recovered = recovering.lock();
        assert!(
            recovered.fault.is_none() && !recovered.recovering && recovered.tree.runtime_ready()
        );
        drop(recovered);
    }

    #[derive(Default)]
    struct Runner {
        checkpoint: Mutex<Vec<u8>>,
        loads: AtomicUsize,
    }
    impl ScriptRunner for Runner {
        fn run(&self, _: crate::ScriptRun) {}
        fn load_dataframe_chunk_revision(
            &self,
            _: &str,
            _: &str,
            offset: u64,
            _: u32,
            _: Option<(String, bool)>,
            _: Vec<String>,
        ) -> Result<(Vec<u8>, u64), String> {
            self.loads.fetch_add(1, Ordering::SeqCst);
            Ok((b"frozen arrow".to_vec(), offset))
        }
        fn protocol_save(
            &self,
            _: &str,
            _: u64,
            bytes: &[u8],
            _: bool,
            _: Duration,
        ) -> EvictOutcome {
            *self.checkpoint.lock().unwrap() = bytes.to_vec();
            EvictOutcome::Stored {
                bytes: u64::try_from(bytes.len()).unwrap(),
            }
        }
    }

    /// A runner whose store refuses every write, and answers a renewal so.
    struct Refusing(LeaseRefused);
    impl ScriptRunner for Refusing {
        fn run(&self, _: crate::ScriptRun) {}
        fn protocol_renew(&self, _: &str, _: u64) -> Result<Duration, LeaseRefused> {
            Err(self.0)
        }
    }

    #[tokio::test]
    async fn a_store_that_does_not_answer_ends_a_session_with_its_lease_alone() {
        let fault = async |refused, lease| {
            let app = Arc::new(App::new("app.py").with_http_options(crate::HttpOptions::default()));
            let replica = Arc::new(Replica::new(&app).unwrap());
            {
                let mut state = replica.lock();
                state.tree = dataframe_tree();
                state.durable_fence = 1;
                state.lease_deadline = Some(Instant::now() + lease);
            }
            let saved = save(
                &replica,
                Arc::new(Refusing(refused)),
                "session".into(),
                false,
                Duration::from_secs(120),
            )
            .await;
            assert!(matches!(saved, EvictOutcome::Failed));
            let state = replica.lock();
            assert!(!state.saving, "the save reached the store, and ended");
            state.fault
        };
        let long = Duration::from_secs(30);
        assert_eq!(fault(LeaseRefused::Unavailable, long).await, None);
        assert_eq!(
            fault(LeaseRefused::Lost, long).await,
            Some(Error::OwnershipLost)
        );
    }

    pub(crate) fn dataframe_tree() -> blitnoi_delta::ReplicatedSession {
        let mut tree = blitnoi_delta::ReplicatedSession::new(
            "old-epoch".into(),
            blitnoi_delta::default_limits(),
            Arc::clone(&crate::session_replica::CONTENT),
        )
        .unwrap();
        for message in [
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    run: Some(blitnoi_proto::RunIdentity {
                        script_run_id: "run".into(),
                        ..Default::default()
                    }),
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
                ..Default::default()
            },
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    delta_path: vec![0, 0],
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::Delta(Delta {
                    r#type: Some(delta::Type::NewElement(Element {
                        r#type: Some(element::Type::Dataframe(Dataframe {
                            lazy_data: Some(LazyDataframe {
                                source_id: "dataset".into(),
                                row_count: Some(2000),
                                page_size: 1000,
                                ..Default::default()
                            }),
                            ..Default::default()
                        })),
                        ..Default::default()
                    })),
                    ..Default::default()
                })),
                ..Default::default()
            },
            ForwardMsg {
                r#type: Some(forward_msg::Type::ScriptFinished(
                    forward_msg::ScriptFinishedStatus::FinishedSuccessfully.into(),
                )),
                ..Default::default()
            },
        ] {
            tree.ingest(message, 0).unwrap();
        }
        tree
    }

    #[test]
    fn a_run_beyond_the_state_budget_ends_with_resource_exhausted_without_a_fault() {
        use blitnoi_proto::{
            Delta, Element, ForwardMsg, ForwardMsgMetadata, Markdown, delta, element, forward_msg,
        };
        let app = Arc::new(App::new("app.py").with_http_options(crate::HttpOptions::default()));
        let replica = Replica::new(&app).unwrap();
        let client = {
            let mut state = replica.lock();
            let mut limits = blitnoi_delta::default_limits();
            limits.state_bytes = 64 * 1024;
            state.tree = blitnoi_delta::ReplicatedSession::new(
                "epoch".into(),
                limits,
                Arc::clone(&crate::session_replica::CONTENT),
            )
            .unwrap();
            state.limits = limits;
            state.reserve_work(1024 * 1024).unwrap();
            let client = state.client.clone();
            let now = replica.now();
            state
                .commands
                .admit(
                    blitnoi_delta::wire::Command {
                        client_instance_id: client.clone(),
                        seq: 1,
                        request: Some(blitnoi_delta::wire::command::Request::Rerun(
                            ClientState::default(),
                        )),
                        ..Default::default()
                    },
                    now,
                )
                .unwrap();
            state.active_command = Some((client.clone(), 1));
            state.running = true;
            client
        };
        let delta = |path: Vec<u32>, body: String| ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                delta_path: path,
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
        };
        assert!(replica.publish_message(ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                run: Some(blitnoi_proto::RunIdentity {
                    script_run_id: "run".into(),
                    ..Default::default()
                }),
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
            ..Default::default()
        }));
        assert!(replica.publish_message(delta(vec![0, 0], "small".into())));
        // The budget refuses this element: the script is stopped, the page
        // keeps what it had, and the session is not faulted.
        assert!(!replica.publish_message(delta(vec![0, 1], "x".repeat(200 * 1024))));
        {
            let state = replica.lock();
            assert!(state.exhausted);
            assert!(state.fault.is_none());
            assert_eq!(state.tree.node_count(), 1);
        }
        assert!(!replica.publish_message(delta(vec![0, 2], "late".into())));
        // The interrupted run's finish is not a success that would clean up.
        assert!(replica.publish_message(ForwardMsg {
            r#type: Some(forward_msg::Type::ScriptFinished(
                forward_msg::ScriptFinishedStatus::FinishedSuccessfully.into(),
            )),
            ..Default::default()
        }));
        let state = replica.lock();
        assert!(!state.exhausted && !state.running && state.fault.is_none());
        assert!(state.active_command.is_none());
        let outcome = state
            .commands
            .outcomes()
            .into_iter()
            .find(|o| o.client_instance_id == client && o.seq == 1)
            .unwrap();
        assert_eq!(
            outcome.status,
            i32::from(blitnoi_delta::wire::command_outcome::Status::Cancelled)
        );
        assert_eq!(outcome.code, "resource_exhausted");
        assert_eq!(
            state.tree.node_count(),
            1,
            "nothing removed by the interrupted run"
        );
    }

    #[tokio::test]
    #[expect(
        clippy::too_many_lines,
        reason = "one step of the restore per block, each on the state the one before left"
    )]
    async fn checkpoint_restores_chunk_access_before_runtime_rebuild() {
        let app = Arc::new(App::new("app.py").with_http_options(crate::HttpOptions::default()));
        let replica = Arc::new(Replica::new(&app).unwrap());
        let id: Arc<str> = Arc::from(uuid::Uuid::new_v4().to_string());
        {
            let mut state = replica.lock();
            state.reserve_work(65536).unwrap();
            state.tree = dataframe_tree();
            state.tab = "tab".into();
            state.durable_fence = 1;
            state.lease_deadline = Some(Instant::now() + Duration::from_secs(60));
        }
        crate::session_replica::register(Arc::clone(&id), &replica);
        let node = replica.lock().tree.snapshot().snapshot.nodes[0].clone();
        let mut headers = HeaderMap::new();
        for (name, value) in [
            ("x-blitnoi-session", id.to_string()),
            ("x-blitnoi-ticket", replica.ticket.clone()),
            ("x-blitnoi-tab", "tab".into()),
            ("x-blitnoi-node", node.key.to_string()),
            ("x-blitnoi-generation", node.generation.to_string()),
        ] {
            headers.insert(name, value.parse().unwrap());
        }
        let selection = DataframeChunkRequestPayload {
            source_id: "dataset".into(),
            offset: 1000,
            limit: 2,
            ..Default::default()
        };
        let runner = Arc::new(Runner::default());
        let resolve = |scope: String, request: DataframeChunkRequestPayload| {
            crate::session_dataframe::resolve(
                State(Arc::clone(&app)),
                State::<Arc<dyn ScriptRunner>>(Arc::<Runner>::clone(&runner)),
                Path(scope),
                headers.clone(),
                request.encode_to_vec().into(),
            )
        };
        replica.lock().saving = true;
        assert_eq!(
            resolve("old-epoch".into(), selection.clone())
                .await
                .status(),
            StatusCode::SERVICE_UNAVAILABLE
        );
        assert_eq!(runner.loads.load(Ordering::SeqCst), 0);
        replica.lock().saving = false;
        let tree_revision = replica.lock().tree.revision();
        let chunks_revision = replica.lock().chunks.revision();
        let response = resolve("old-epoch".into(), selection.clone()).await;
        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(replica.lock().tree.revision(), tree_revision);
        assert_ne!(replica.lock().chunks.revision(), chunks_revision);
        let reference: serde_json::Value = serde_json::from_slice(
            &axum::body::to_bytes(response.into_body(), 4096)
                .await
                .unwrap(),
        )
        .unwrap();
        let hash = reference["hash"].as_str().unwrap().to_owned();
        {
            use blitnoi_proto::{FileUploaderState, UploadedFileInfo, WidgetState, widget_state};
            let mut state = replica.lock();
            state.reserve_work(4096).unwrap();
            let mut widgets = state.tree.widget_states().clone();
            widgets.widgets.push(WidgetState {
                id: "uploader".into(),
                value: Some(widget_state::Value::FileUploaderStateValue(
                    FileUploaderState {
                        uploaded_file_info: vec![UploadedFileInfo {
                            file_id: "lost-upload".into(),
                            name: "notes.txt".into(),
                            size: 12,
                            ..Default::default()
                        }],
                    },
                )),
            });
            let now = replica.now();
            state.tree.set_widgets(widgets, now).unwrap();
        }
        let kept = crate::media::media_files().add(
            "sampled",
            b"the image",
            "image/png",
            None,
            &id,
            "[0, 1]",
        );
        crate::media::media_files().add("sampled", b"the image", "image/png", None, &id, "[0, 2]");
        let too_large = vec![0_u8; 20 * 1024 * 1024];
        crate::media::media_files().add("large", &too_large, "video/mp4", None, &id, "[0, 3]");
        assert_eq!(
            kept,
            blitnoi_delta::media_content_id(b"the image", "image/png", None)
        );
        assert!(matches!(
            save(
                &replica,
                Arc::<Runner>::clone(&runner),
                Arc::clone(&id),
                true,
                Duration::from_secs(120)
            )
            .await,
            EvictOutcome::Stored { .. }
        ));
        let bytes = Bytes::from(runner.checkpoint.lock().unwrap().clone());
        let media_id = blitnoi_delta::media_content_id(b"the image", "image/png", None);
        let saved = PageCheckpoint::decode(bytes.clone()).unwrap();
        assert_eq!(saved.format, 2);
        assert_eq!(
            saved
                .media
                .iter()
                .map(|m| (m.id.as_str(), m.coordinates.clone(), m.data.as_ref()))
                .collect::<Vec<_>>(),
            vec![(
                media_id.as_str(),
                vec!["[0, 1]".to_owned(), "[0, 2]".to_owned()],
                &b"the image"[..]
            )],
            "the page's media, with its places, within the budget"
        );
        crate::media::media_files().clear_session_refs(&id);
        crate::media::media_files().remove_orphaned_files();
        let (restored, media) = Replica::restore(
            &app,
            &id,
            replica.ticket.clone(),
            "tab".into(),
            2,
            Instant::now() + Duration::from_secs(60),
            bytes,
            MEMORY.reserve(1024 * 1024).unwrap(),
        )
        .unwrap();
        let restored = Arc::new(restored);
        let epoch = restored.lock().tree.revision().epoch;
        assert_ne!(epoch, "old-epoch");
        let uploads: Vec<usize> = restored
            .lock()
            .tree
            .widget_states()
            .widgets
            .iter()
            .filter_map(|w| match &w.value {
                Some(blitnoi_proto::widget_state::Value::FileUploaderStateValue(v)) => {
                    Some(v.uploaded_file_info.len())
                }
                _ => None,
            })
            .collect();
        assert_eq!(
            uploads,
            vec![0],
            "an upload this process never held is forgotten"
        );
        assert_eq!(
            restored.lock().previous_epoch.as_deref(),
            Some("old-epoch"),
            "restored media URLs keep working until the rebuild"
        );
        assert!(!restored.lock().tree.runtime_ready());
        crate::session_replica::register(Arc::clone(&id), &restored);
        assert_eq!(crate::media::media_files().restore_media(&id, media), 1);
        assert!(crate::media::media_files().is_shown(&media_id));
        let mut corrupt = crate::media::CheckpointMedia {
            id: media_id.clone(),
            mimetype: "image/png".into(),
            download_name: None,
            coordinates: vec!["[9]".into()],
            data: Bytes::from_static(b"other bytes"),
        };
        assert_eq!(
            crate::media::media_files().restore_media(&id, vec![corrupt.clone()]),
            0,
            "a body must have the identity it claims"
        );
        corrupt.coordinates.clear();
        corrupt.data = Bytes::from_static(b"the image");
        assert_eq!(
            crate::media::media_files().restore_media(&id, vec![corrupt]),
            0
        );
        assert_eq!(
            resolve("old-epoch".into(), selection.clone())
                .await
                .status(),
            StatusCode::NOT_FOUND
        );
        let resolved = resolve(epoch.clone(), selection.clone()).await;
        assert_eq!(resolved.status(), StatusCode::OK);
        let current: serde_json::Value = serde_json::from_slice(
            &axum::body::to_bytes(resolved.into_body(), 4096)
                .await
                .unwrap(),
        )
        .unwrap();
        assert_eq!(current["hash"], hash);
        assert_eq!(current["url"], format!("_blitnoi/blob/{epoch}/{hash}"));
        let unavailable = resolve(
            epoch.clone(),
            DataframeChunkRequestPayload {
                offset: 1010,
                ..selection
            },
        )
        .await;
        assert_eq!(unavailable.status(), StatusCode::SERVICE_UNAVAILABLE);
        assert_eq!(runner.loads.load(Ordering::SeqCst), 1);
        let mut conditional = headers.clone();
        conditional.insert("if-none-match", format!("\"{hash}\"").parse().unwrap());
        let get = |sent| {
            crate::session_payload::payload(
                State(Arc::clone(&app)),
                State::<Arc<dyn ScriptRunner>>(Arc::<Runner>::clone(&runner)),
                Path((epoch.clone(), hash.clone())),
                Method::GET,
                sent,
                axum::http::Extensions::new(),
            )
        };
        assert_eq!(
            get(conditional.clone()).await.status(),
            StatusCode::NOT_MODIFIED
        );
        conditional.insert("x-blitnoi-ticket", "wrong".parse().unwrap());
        let denied = get(conditional).await;
        assert_eq!(denied.status(), StatusCode::NOT_FOUND);
        assert_eq!(denied.headers()["cache-control"], "no-store");
    }
}
