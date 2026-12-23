// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! App sessions, one per browser connection.
//!
//! A session answers the browser's `BackMsg`s and runs the script when asked
//! to, sending the `ForwardMsg`s the frontend expects in the order Streamlit's
//! `AppSession` sends them.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::env;
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard, OnceLock, PoisonError, RwLock, Weak};
use std::time::{Duration, Instant};

use blake2::digest::consts::U16;
use blake2::{Blake2b, Digest as _};
use blitnoi_proto::ChatInputValue;
use blitnoi_proto::{
    AppPage, ArrowData, BackMsg, BackendOperationRequest, BackendOperationResponse, Config,
    CustomThemeConfig, DataframeChunkRequestPayload, DataframeChunkResponsePayload,
    DeferredFileResponsePayload, DismissSkillsNudgeResponsePayload, EnvironmentInfo, FileUrLs,
    FileUrLsRequest, FileUrLsResponse, ForwardMsg, Initialize, InstallSkillsResponsePayload,
    NewSession, STREAMLIT_VERSION, SessionStatus, UserInfo, WidgetState, back_msg,
    backend_operation_request, backend_operation_response, config, forward_msg, sort_state,
    widget_state,
};
use blitnoi_proto::{ContextInfo, SessionEvent, session_event};
use bytes::Bytes;
use prost::Message as _;
use tokio::sync::mpsc::error::TrySendError;
use tokio::sync::{Notify, OwnedSemaphorePermit, Semaphore, broadcast, mpsc, oneshot};
use uuid::Uuid;

use crate::metrics::{MemoryStats, SessionEventCounts, UserLabels};
use crate::observe::{Observer, RunCause, RunKind, RunStatus, SchedulerGauges};
use crate::options::HttpOptions;
use crate::scheduler::RunSlots;
use crate::script::{
    ClientContext, ClientHandle, EvictOutcome, PendingTexts, RunControl, ScriptRerun, ScriptRun,
    ScriptRunner, SessionPages, same_viewer, set_max_message_size, take_texts,
};
use crate::threads::ScriptThreads;
use crate::uploads::{MAX_UPLOAD_BYTES, UPLOAD_ENDPOINT, uploaded_files};
use crate::xsrf::hex;

/// Streamlit's `server.disconnectedSessionTTL` default.
const DISCONNECTED_SESSION_TTL: Duration = Duration::from_secs(120);
/// The disconnected sessions Streamlit keeps at most; older ones end, or,
/// with a store, go to it (`docs/specs/speci_issue_6602.md`).
const MAX_DISCONNECTED_SESSIONS: usize = 128;
/// Messages queued for a slow browser before the script has to wait.
pub(crate) const OUTBOX_CAPACITY: usize = 256;
/// How often a parked session whose run has not stopped yet is looked at
/// again before it goes to the store (`docs/specs/speci_issue_6602.md`, Q2).
const EVICTION_RETRY: Duration = Duration::from_millis(100);
/// How long a session resumed in the process that evicted it waits for
/// that process to have forgotten it.
const EVICTED_END_TIMEOUT: Duration = Duration::from_secs(5);
/// How long a server that stops takes at most to write its sessions to the
/// store, before it ends them (`docs/specs/speci_issue_6602.md`, AC-8).
const PERSIST_TIMEOUT: Duration = Duration::from_secs(10);
/// Bound simultaneous snapshots and store writes during a disconnect burst.
const MAX_SESSION_WRITES: usize = 4;
/// The requests a browser makes outside script runs, such as for a
/// download or the rows of a dataframe, that a session serves at once;
/// the others wait their turn.
const MAX_BACKEND_OPERATIONS: usize = 4;
/// Those requests a session holds at most, served or waiting: past them, a
/// browser gets an error at once, instead of a task that waits its turn.
const MAX_PENDING_BACKEND_OPERATIONS: usize = 64;
/// The files one request may ask upload URLs for. A browser asks for those
/// the visitor drops at once; each costs a UUID and two URLs in the reply,
/// so a message of empty names must not turn into gigabytes.
const MAX_FILE_URLS: usize = 10_000;

/// The client options and the custom theme browsers get with each run, as
/// Streamlit's config sets them; `st.set_option` changes them for every
/// session while the app runs.
static CLIENT_CONFIG: RwLock<Option<Config>> = RwLock::new(None);
static CUSTOM_THEME: RwLock<Option<CustomThemeConfig>> = RwLock::new(None);

/// Sets the client options browsers get.
pub fn set_client_config(config: Config) {
    *CLIENT_CONFIG
        .write()
        .unwrap_or_else(PoisonError::into_inner) = Some(config);
}

/// Sets the custom theme browsers get; `None` for Streamlit's own.
pub fn set_custom_theme(theme: Option<CustomThemeConfig>) {
    *CUSTOM_THEME.write().unwrap_or_else(PoisonError::into_inner) = theme;
}

/// The client options, with Streamlit's defaults until they are set.
fn client_config() -> Config {
    let config = *CLIENT_CONFIG.read().unwrap_or_else(PoisonError::into_inner);
    config.unwrap_or_else(|| Config {
        // Blitnoï apps send no usage statistics.
        gather_usage_stats: false,
        max_cached_message_age: 2,
        allow_run_on_save: true,
        toolbar_mode: config::ToolbarMode::Auto.into(),
        show_error_links: config::ShowErrorLinks::Auto.into(),
        ..Default::default()
    })
}

/// The app a server runs: its main script and the identifiers derived from
/// it, and its sessions.
pub struct App {
    shutdown: AppShutdown,
    main_script_path: String,
    name: String,
    main_script_hash: String,
    sessions: Mutex<Sessions>,
    disconnected_session_ttl: Duration,
    /// How sessions outlive their browser (`docs/specs/speci_issue_6602.md`).
    durable: DurableSessions,
    /// The runner of the app's scripts, which resumes sessions from the
    /// store; set by the router.
    runner: OnceLock<Arc<dyn ScriptRunner>>,
    session_writes: Arc<Semaphore>,
    /// The port browsers connect to, which XSRF headers name.
    server_port: u16,
    /// The largest file browsers may upload, in bytes.
    max_upload_bytes: usize,
    /// Whether uploads must carry the token of the XSRF cookie.
    xsrf_protection: bool,
    /// Whether sessions start rerunning when a source file changes, as
    /// `server.runOnSave` says; the browser turns it on or off.
    run_on_save: bool,
    http_options: HttpOptions,
    /// The last measure of the memory of the caches, for `/_stcore/metrics`.
    memory_stats: MemoryStats,
    /// How many runs execute at once.
    run_slots: RunSlots,
    /// How long a run may wait for its turn before the app turns new
    /// sessions away; none turns none away (`blitnoi.overload.maxWait`).
    max_run_wait: Option<Duration>,
    /// The sessions the app holds at once, browser connected or not; 0 for
    /// any number (`blitnoi.overload.maxSessions`).
    max_sessions: usize,
    /// The sessions turned away while overloaded, for `/_stcore/metrics`.
    refused_sessions: AtomicU64,
    /// The threads runs execute on.
    script_threads: ScriptThreads,
    /// Held while `/_stcore/script-health-check` runs the script, so that
    /// probes that overlap share one run.
    health_check: Arc<tokio::sync::Mutex<()>>,
    /// What the server counts for the run metrics, once
    /// `blitnoi.observability.metrics` is on (`docs/specs/speci_issue_9159.md`).
    observer: Option<Arc<Observer>>,
    /// When the app was last used, and the runs executing, which a
    /// supervisor reads (`docs/specs/gateway_contract.md`, FR-14).
    activity: crate::control::Activity,
    /// Whether the app turns new sessions away, a supervisor replacing its
    /// process (FR-15), and how many it turned away so.
    draining: AtomicBool,
    drained_sessions: AtomicU64,
    /// Whether the page never offers to install the skill for AI agents
    /// while the server runs, as the runner said once: headless, the welcome
    /// message hidden, or the demo.
    skills_nudge_off: AtomicBool,
}

impl std::fmt::Debug for App {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("App")
            .field("name", &self.name)
            .field("main_script_path", &self.main_script_path)
            .field("server_port", &self.server_port)
            .field("max_sessions", &self.max_sessions)
            .finish_non_exhaustive()
    }
}

/// How sessions outlive their browser: the Blitnoï options of
/// `[blitnoi.sessions]` the server acts on (`docs/specs/speci_issue_6602.md`).
/// The default is Streamlit's behavior.
#[derive(Clone, Copy, Debug, Default)]
pub struct DurableSessions {
    /// Whether a parked session goes to the store (`backend = "store"`),
    /// which the runner writes and reads.
    pub store: bool,
    /// How long a parked session stays in memory before it goes to the
    /// store (`evictAfter`).
    pub evict_after: Duration,
}

/// A server's session teardown, independent of its HTTP router.
#[derive(Clone)]
pub struct AppShutdown(Arc<ShutdownState>);

impl std::fmt::Debug for AppShutdown {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AppShutdown").finish_non_exhaustive()
    }
}

struct ShutdownState {
    requested: tokio::sync::watch::Sender<bool>,
    sessions: AtomicUsize,
    finished: Notify,
    /// The number of sessions alive, parked ones included, for a server
    /// that exits once it has had none for a while
    /// (`docs/specs/speci_issue_7688.md`, FR-6).
    live: tokio::sync::watch::Sender<usize>,
    /// The app whose sessions go to the store before they end, when it has
    /// one (`docs/specs/speci_issue_6602.md`, AC-8).
    persisting: OnceLock<Weak<App>>,
}

impl Default for AppShutdown {
    fn default() -> Self {
        Self(Arc::new(ShutdownState {
            requested: tokio::sync::watch::channel(false).0,
            sessions: AtomicUsize::new(0),
            finished: Notify::new(),
            live: tokio::sync::watch::channel(0).0,
            persisting: OnceLock::new(),
        }))
    }
}

impl AppShutdown {
    async fn requested(&self) {
        let mut receiver = self.0.requested.subscribe();
        // A sender that is gone asks for nothing more.
        drop(receiver.wait_for(|requested| *requested).await);
    }

    /// A session started or ended: `delta` is +1 or -1.
    fn sessions_changed(&self, delta: isize) {
        self.0
            .live
            .send_modify(|count| *count = count.saturating_add_signed(delta));
    }

    /// Resolves once the server has had no session, parked ones included,
    /// for `idle`: counted from now, or from the end of its last session
    /// (`docs/specs/speci_issue_7688.md`, FR-6). A session that starts
    /// meanwhile restarts the count.
    pub async fn idle_for(&self, idle: Duration) {
        let mut live = self.0.live.subscribe();
        loop {
            if *live.borrow_and_update() == 0 {
                tokio::select! {
                    () = tokio::time::sleep(idle) => return,
                    changed = live.changed() => {
                        if changed.is_err() {
                            return;
                        }
                    }
                }
            } else if live.changed().await.is_err() {
                return;
            } else {
                // The count changed: look at it again.
            }
        }
    }

    /// Interrupts all runs and waits at most five seconds for their session
    /// finalizers. One deadline covers all sessions, including idle ones.
    /// With a store, the sessions go to it first, so that a restart loses
    /// none (`docs/specs/speci_issue_6602.md`, AC-8).
    pub async fn shutdown(&self) {
        if let Some(app) = self.0.persisting.get().and_then(Weak::upgrade) {
            #[expect(
                clippy::let_underscore_must_use,
                reason = "the sessions not written in time are lost with the process, as without a store"
            )]
            let _: Result<_, tokio::time::error::Elapsed> =
                tokio::time::timeout(PERSIST_TIMEOUT, app.persist_sessions()).await;
        }
        self.0.requested.send_replace(true);
        let drained = async {
            while self.0.sessions.load(Ordering::Acquire) != 0 {
                self.0.finished.notified().await;
            }
        };
        #[expect(
            clippy::let_underscore_must_use,
            reason = "the server stops after the deadline whether the sessions drained or not"
        )]
        let _: Result<_, tokio::time::error::Elapsed> =
            tokio::time::timeout(Duration::from_secs(5), drained).await;
    }
}

/// A change to the app's source files, which sessions react to: they rerun
/// the script, or tell the browser it changed.
#[derive(Clone, Debug)]
struct SourceChange {
    /// The pages the changed file is the script of; `None` for a file that
    /// is no page, which concerns every page.
    page_script_hashes: Option<Vec<String>>,
}

static SOURCE_CHANGES: LazyLock<broadcast::Sender<SourceChange>> =
    LazyLock::new(|| broadcast::channel(16).0);

/// Tells the sessions that a source file changed, as Streamlit's file
/// watchers do: `page_script_hashes` are the pages it is the script of,
/// if any; sessions on other pages ignore it.
pub fn notify_source_changed(page_script_hashes: Option<Vec<String>>) {
    // Nobody listens while no session exists.
    drop(SOURCE_CHANGES.send(SourceChange { page_script_hashes }));
}

/// A session and the messages it has for its browser, while no browser is
/// connected to it.
pub(crate) struct Parked {
    pub(crate) session: Session,
    pub(crate) outgoing: mpsc::Receiver<Bytes>,
}

/// A restored session stays resumable if its handshake disappears, even
/// after the reply was sent but before the receiver consumes it.
pub(crate) struct ResumeDelivery {
    app: Arc<App>,
    parked: Option<Parked>,
}

impl ResumeDelivery {
    pub(crate) fn new(app: &Arc<App>, parked: Parked) -> Self {
        Self {
            app: Arc::clone(app),
            parked: Some(parked),
        }
    }

    /// The session, which its connection now has.
    pub(crate) fn take(mut self) -> Option<Parked> {
        self.parked.take()
    }
}

impl Drop for ResumeDelivery {
    fn drop(&mut self) {
        if let Some(parked) = self.parked.take() {
            self.app.park(parked);
        }
    }
}

/// A place a new browser holds against `max_sessions` until its session is
/// connected: dropping it gives the place back.
pub(crate) struct Admission(Option<Arc<App>>);

impl Drop for Admission {
    fn drop(&mut self) {
        if let Some(app) = self.0.take() {
            let mut sessions = app.sessions();
            sessions.admitting = sessions.admitting.saturating_sub(1);
        }
    }
}

/// Where a connection takes over a session from another one.
pub(crate) type Takeovers = mpsc::Receiver<oneshot::Sender<Parked>>;

#[derive(Default)]
struct Sessions {
    /// The sessions a browser is connected to, and how another connection
    /// takes each over.
    connected: HashMap<Arc<str>, (mpsc::Sender<oneshot::Sender<Parked>>, ClientHandle)>,
    /// The sessions whose browser went away, by when they did.
    disconnected: HashMap<Arc<str>, DisconnectedSession>,
    disconnections: u64,
    /// The session events `/_stcore/metrics` counts, and since when each
    /// connected session is.
    events: SessionEventCounts,
    connected_at: HashMap<Arc<str>, Instant>,
    /// Stable positions in the ordered user counters, keyed by labels.
    user_event_lookup: HashMap<UserLabels, usize>,
    /// The viewer's counter for each connected session's disconnection.
    user_event_indices: HashMap<Arc<str>, usize>,
    /// The sessions this process wrote to the store and dropped, until
    /// they resume or expire (`docs/specs/speci_issue_6602.md`, FR-3).
    evicted: HashMap<Arc<str>, EvictedSession>,
    /// Writes that must finish before a browser can use the session again.
    writing: HashMap<Arc<str>, tokio::sync::watch::Receiver<()>>,
    /// What `/_stcore/metrics` tells of durable sessions (FR-13).
    durable: DurableCounts,
    /// The connections admitted whose session is not connected yet: they
    /// count against `max_sessions` from the moment they are let in.
    admitting: usize,
    /// Whether the server, stopping, writes its sessions to the store: no
    /// eviction starts then, which would write one of them a second time.
    persisting: bool,
}

/// The events of durable sessions, for `/_stcore/metrics`
/// (`docs/specs/speci_issue_6602.md`, FR-13).
#[derive(Clone, Debug, Default)]
pub(crate) struct DurableCounts {
    pub(crate) parked: u64,
    pub(crate) evicted: u64,
    pub(crate) evictions: u64,
    /// Resumes by where the state came from: `store`.
    pub(crate) resumes: BTreeMap<&'static str, u64>,
    pub(crate) bytes_written: u64,
    pub(crate) bytes_read: u64,
    /// Resumes refused, by reason.
    pub(crate) refused: BTreeMap<String, u64>,
    /// Sessions ended rather than evicted, their state too large.
    pub(crate) too_large: u64,
}

struct DisconnectedSession {
    generation: u64,
    expires_at: tokio::time::Instant,
    parked: Parked,
    /// Whether the session is being written to the store.
    evicting: bool,
    _expiry: SessionExpiry,
}

/// A session this process wrote to the store and dropped.
struct EvictedSession {
    /// Resolves once the process has forgotten the session, which a resume
    /// here waits for.
    ended: Option<oneshot::Receiver<()>>,
    _expiry: SessionExpiry,
}

impl DisconnectedSession {
    /// Check the actual deadline even if the cleanup task has not run yet.
    /// Called outside the sessions lock: an expired session ends here.
    fn into_live(self) -> Option<Parked> {
        (tokio::time::Instant::now() < self.expires_at).then_some(self.parked)
    }
}

/// The end of a session's write to the store, however it ends: its entry
/// in `writing` goes, which the reconnections waiting on it then look past,
/// and a write that panicked leaves the session to be evicted again.
struct WriteDone {
    app: Arc<App>,
    id: Arc<str>,
    generation: u64,
    /// Dropped after the entry goes: the reconnections waiting look again.
    finished: Option<tokio::sync::watch::Sender<()>>,
    _permit: OwnedSemaphorePermit,
}

impl Drop for WriteDone {
    fn drop(&mut self) {
        let mut sessions = self.app.sessions();
        sessions.writing.remove(&self.id);
        if std::thread::panicking()
            && let Some(entry) = sessions.disconnected.get_mut(&self.id)
            && entry.generation == self.generation
        {
            entry.evicting = false;
        }
        drop(sessions);
        drop(self.finished.take());
    }
}

/// Removing an entry cancels its timer, including on reconnect or eviction.
struct SessionExpiry(tokio::task::AbortHandle);

impl Drop for SessionExpiry {
    fn drop(&mut self) {
        self.0.abort();
    }
}

impl Sessions {
    /// Finds a viewer once on connection. Disconnection already knows its
    /// position, and neither operation scans past viewers under the lock.
    fn count_user_event(&mut self, labels: Vec<(String, String)>, event: &'static str) -> usize {
        let index = if let Some(&index) = self.user_event_lookup.get(labels.as_slice()) {
            index
        } else {
            let labels: UserLabels = labels.into();
            let index = self.events.user_events.len();
            self.user_event_lookup.insert(Arc::clone(&labels), index);
            self.events.user_events.push((labels, Vec::new()));
            index
        };
        self.events.count_user_event_at(index, event);
        index
    }

    /// The sessions the app holds, and those of connections let in.
    fn held(&self) -> usize {
        self.connected
            .len()
            .saturating_add(self.disconnected.len())
            .saturating_add(self.admitting)
    }

    fn take_disconnected(&mut self, id: &str, user_info: &str) -> Option<DisconnectedSession> {
        let entry = self.disconnected.get(id)?;
        if !entry.evicting && !entry.parked.session.resumable() {
            // Signed out: it ends rather than wait for a browser.
            drop(self.disconnected.remove(id));
            return None;
        }
        if entry.evicting || !same_viewer(&entry.parked.session.user_info(), user_info) {
            return None;
        }
        if tokio::time::Instant::now() >= entry.expires_at {
            // Expired, before its timer ran: it ends here.
            drop(self.disconnected.remove(id));
            return None;
        }
        self.disconnected.remove(id)
    }
}

impl App {
    pub fn new(main_script_path: impl Into<String>) -> Self {
        let main_script_path = main_script_path.into();
        let name = Path::new(&main_script_path)
            .file_stem()
            .map(|stem| stem.to_string_lossy().into_owned())
            .unwrap_or_default();

        // Streamlit's `calc_hash` of the path: widget IDs include it.
        let digest = Blake2b::<U16>::digest(main_script_path.as_bytes());
        let main_script_hash = hex(&digest);

        Self {
            main_script_path,
            shutdown: AppShutdown::default(),
            name,
            main_script_hash,
            sessions: Mutex::default(),
            disconnected_session_ttl: DISCONNECTED_SESSION_TTL,
            durable: DurableSessions::default(),
            runner: OnceLock::new(),
            session_writes: Arc::new(Semaphore::new(MAX_SESSION_WRITES)),
            // Streamlit's default `server.port`.
            server_port: 8501,
            max_upload_bytes: MAX_UPLOAD_BYTES,
            xsrf_protection: true,
            run_on_save: false,
            http_options: HttpOptions::default(),
            memory_stats: MemoryStats::default(),
            run_slots: RunSlots::new(0),
            max_run_wait: None,
            max_sessions: 0,
            refused_sessions: AtomicU64::new(0),
            script_threads: ScriptThreads::default(),
            health_check: Arc::default(),
            observer: None,
            activity: crate::control::Activity::default(),
            draining: AtomicBool::new(false),
            drained_sessions: AtomicU64::new(0),
            skills_nudge_off: AtomicBool::new(false),
        }
    }

    /// The handle the server calls before dropping its runtime.
    #[must_use]
    pub fn shutdown_handle(&self) -> AppShutdown {
        self.shutdown.clone()
    }

    /// The lock the script health check holds while it runs the script.
    pub(crate) fn health_check(&self) -> Arc<tokio::sync::Mutex<()>> {
        Arc::clone(&self.health_check)
    }

    /// The app, running at most `limit` scripts at once, in the order they
    /// were asked for; 0 for any number. A run waiting on something else,
    /// such as the network, does not count.
    #[must_use]
    pub fn with_max_concurrent_runs(mut self, limit: usize) -> Self {
        self.run_slots = RunSlots::new(limit);
        self
    }

    /// The app turning new sessions away while a run waits for its turn
    /// longer than `max_run_wait`, or while it holds `max_sessions`; none
    /// and 0 turn none away, as Streamlit turns none away.
    #[must_use]
    pub const fn with_overload(
        mut self,
        max_run_wait: Option<Duration>,
        max_sessions: usize,
    ) -> Self {
        self.max_run_wait = max_run_wait;
        self.max_sessions = max_sessions;
        self
    }

    /// Whether the app is behind: its runs wait too long, or it holds as
    /// many sessions as it may. A browser that comes then waits outside,
    /// rather than slowing down the sessions under way.
    pub(crate) fn overloaded(&self) -> bool {
        if self
            .max_run_wait
            .is_some_and(|longer_than| self.run_slots.queue_stands(longer_than))
        {
            return true;
        }
        if self.max_sessions == 0 {
            return false;
        }
        self.sessions().held() >= self.max_sessions
    }

    /// Lets a new browser in, unless the app is overloaded: its place counts
    /// against `max_sessions` until its session is connected, or until the
    /// admission drops because the connection failed. Checking and taking
    /// the place at once keeps a burst of connections within the limit.
    pub(crate) fn admit(self: &Arc<Self>) -> Option<Admission> {
        if self
            .max_run_wait
            .is_some_and(|longer_than| self.run_slots.queue_stands(longer_than))
        {
            return None;
        }
        if self.max_sessions == 0 {
            return Some(Admission(None));
        }
        let mut sessions = self.sessions();
        if sessions.held() >= self.max_sessions {
            return None;
        }
        sessions.admitting = sessions.admitting.saturating_add(1);
        drop(sessions);
        Some(Admission(Some(Arc::clone(self))))
    }

    /// Whether the app may turn sessions away at all, which its metrics
    /// tell only then.
    pub(crate) const fn turns_sessions_away(&self) -> bool {
        self.max_run_wait.is_some() || self.max_sessions > 0
    }

    /// When the app was last used, and the runs executing.
    pub(crate) const fn activity(&self) -> &crate::control::Activity {
        &self.activity
    }

    /// Whether the app turns new sessions away while a supervisor replaces
    /// its process (`docs/specs/gateway_contract.md`, FR-15).
    pub(crate) fn draining(&self) -> bool {
        self.draining.load(Ordering::Relaxed)
    }

    pub(crate) fn set_draining(&self, draining: bool) {
        self.draining.store(draining, Ordering::Relaxed);
    }

    /// Counts a session turned away while draining, which overload's
    /// refusals do not count.
    pub(crate) fn count_drained_session(&self) {
        self.drained_sessions.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn drained_sessions(&self) -> u64 {
        self.drained_sessions.load(Ordering::Relaxed)
    }

    /// The sessions a browser is connected to, those waiting for theirs,
    /// and those in the store, now.
    pub(crate) fn session_counts(&self) -> (usize, usize, usize) {
        let sessions = self.sessions();
        (
            sessions.connected.len(),
            sessions.disconnected.len(),
            sessions.evicted.len(),
        )
    }

    /// Whether the app has a store its sessions go to.
    pub(crate) const fn has_session_store(&self) -> bool {
        self.durable.store
    }

    /// Ends the sessions waiting for their browser whose viewer `ends`
    /// says, as when they expire: those being written to the store are left
    /// to it. Returns how many ended (`docs/specs/gateway_contract.md`,
    /// FR-16).
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the sessions are found and removed under one lock"
    )]
    pub(crate) fn end_parked(&self, ends: impl Fn(&str) -> bool) -> usize {
        let ended: Vec<DisconnectedSession> = {
            let mut sessions = self.sessions();
            let ids: Vec<Arc<str>> = sessions
                .disconnected
                .iter()
                .filter(|(_, entry)| !entry.evicting && ends(&entry.parked.session.user_info()))
                .map(|(id, _)| Arc::clone(id))
                .collect();
            ids.iter()
                .filter_map(|id| sessions.disconnected.remove(id))
                .collect()
        };
        let count = ended.len();
        // Dropping a session ends it, outside the lock.
        drop(ended);
        count
    }

    /// Counts a session turned away, for `/_stcore/metrics`.
    pub(crate) fn count_refused_session(&self) {
        self.refused_sessions.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn refused_sessions(&self) -> u64 {
        self.refused_sessions.load(Ordering::Relaxed)
    }

    pub(crate) const fn memory_stats(&self) -> &MemoryStats {
        &self.memory_stats
    }

    /// The sessions a browser is connected to.
    pub(crate) fn active_session_ids(&self) -> Vec<String> {
        self.sessions()
            .connected
            .keys()
            .map(ToString::to_string)
            .collect()
    }

    /// The session events so far, and the sessions connected now.
    pub(crate) fn session_event_counts(&self, include_users: bool) -> SessionEventCounts {
        let sessions = self.sessions();
        SessionEventCounts {
            active: count_of(sessions.connected.len()),
            user_events_enabled: !self.http_options.metrics_user_attributes.is_empty(),
            connects: sessions.events.connects,
            reconnects: sessions.events.reconnects,
            disconnects: sessions.events.disconnects,
            duration_seconds: sessions.events.duration_seconds,
            // A scrape of scalar counters need not copy every past viewer.
            user_events: if include_users {
                sessions.events.user_events.clone()
            } else {
                Vec::new()
            },
        }
    }

    /// Counts a browser connecting to a session, new or not, as Streamlit's
    /// session manager does; by viewer too, as `user_info` says who it is,
    /// with `server.unsafeMetricsUserAttributes`.
    pub(crate) fn record_connect(&self, session_id: &Arc<str>, reconnected: bool, user_info: &str) {
        let labels = user_labels(&self.http_options.metrics_user_attributes, user_info);
        let mut sessions = self.sessions();
        let event = if reconnected {
            sessions.events.reconnects = sessions.events.reconnects.saturating_add(1);
            "reconnect"
        } else {
            sessions.events.connects = sessions.events.connects.saturating_add(1);
            "connect"
        };
        sessions
            .connected_at
            .insert(Arc::clone(session_id), Instant::now());
        if let Some(labels) = labels {
            let index = sessions.count_user_event(labels, event);
            sessions
                .user_event_indices
                .insert(Arc::clone(session_id), index);
        }
    }

    /// Counts a browser leaving a session, and the time it spent there.
    pub(crate) fn record_disconnect(&self, session_id: &str) {
        let mut sessions = self.sessions();
        sessions.events.disconnects = sessions.events.disconnects.saturating_add(1);
        if let Some(connected_at) = sessions.connected_at.remove(session_id) {
            sessions.events.duration_seconds += connected_at.elapsed().as_secs_f64();
        }
        // The viewer who connected, whom the disconnection counts for.
        if let Some(index) = sessions.user_event_indices.remove(session_id) {
            sessions.events.count_user_event_at(index, "disconnect");
        }
    }

    /// The app, with the HTTP options of Streamlit's `server.*` config.
    #[must_use]
    pub fn with_http_options(mut self, options: HttpOptions) -> Self {
        set_max_message_size(options.max_message_bytes);
        self.observer = options.run_metrics.then(|| {
            Arc::new(Observer::new(
                &options.base_url_path,
                options.metrics_info.clone(),
            ))
        });
        self.http_options = options;
        self
    }

    /// What the server counts for the run metrics; none with the option off.
    pub(crate) const fn observer(&self) -> Option<&Arc<Observer>> {
        self.observer.as_ref()
    }

    /// The gauges of the scheduler, for the run metrics.
    pub(crate) fn scheduler_gauges(&self) -> SchedulerGauges {
        SchedulerGauges {
            waiting: self.run_slots.waiting(),
            slots: self.run_slots.limit(),
        }
    }

    pub(crate) const fn http_options(&self) -> &HttpOptions {
        &self.http_options
    }

    /// The app, whose sessions rerun on changes to the sources, or not.
    #[must_use]
    pub const fn with_run_on_save(mut self, run_on_save: bool) -> Self {
        self.run_on_save = run_on_save;
        self
    }

    /// The app, keeping sessions whose browser went away for `ttl`.
    #[must_use]
    pub const fn with_disconnected_session_ttl(mut self, ttl: Duration) -> Self {
        self.disconnected_session_ttl = ttl;
        self
    }

    /// The app, whose sessions outlive their browser as `durable` says
    /// (`docs/specs/speci_issue_6602.md`).
    #[must_use]
    pub const fn with_durable_sessions(mut self, durable: DurableSessions) -> Self {
        self.durable = durable;
        self
    }

    /// Gives the app the runner of its scripts, which writes sessions to
    /// the store and reads them back; with a store, the app's sessions go
    /// to it when the server stops.
    pub(crate) fn attach_runner(self: &Arc<Self>, runner: Arc<dyn ScriptRunner>) {
        // The runner is attached once; a later call keeps the first.
        drop(self.runner.set(runner));
        if self.durable.store {
            // The app is attached once; a later call keeps the first.
            drop(self.shutdown.0.persisting.set(Arc::downgrade(self)));
        }
    }

    pub(crate) const fn protocol_durable(&self) -> bool {
        self.durable.store
    }
    pub(crate) const fn protocol_ttl(&self) -> Duration {
        self.disconnected_session_ttl
    }

    pub(crate) async fn protocol_wait_ended(&self, id: &str) -> bool {
        let ended = self
            .sessions()
            .evicted
            .get_mut(id)
            .and_then(|entry| entry.ended.take());
        if let Some(mut ended) = ended
            && tokio::time::timeout(EVICTED_END_TIMEOUT, &mut ended)
                .await
                .is_err()
        {
            if let Some(entry) = self.sessions().evicted.get_mut(id) {
                entry.ended = Some(ended);
            }
            return false;
        }
        self.sessions().evicted.remove(id);
        true
    }

    /// Whether the app says anything of durable sessions in its metrics:
    /// only once they are used (`docs/specs/speci_issue_6602.md`, FR-13).
    pub(crate) const fn reports_durable_sessions(&self) -> bool {
        self.durable.store
    }

    /// The events of durable sessions so far, and the sessions parked and
    /// evicted now.
    pub(crate) fn durable_counts(&self) -> DurableCounts {
        let sessions = self.sessions();
        DurableCounts {
            parked: count_of(sessions.disconnected.len()),
            evicted: count_of(sessions.evicted.len()),
            ..sessions.durable.clone()
        }
    }

    /// The app served on `port`.
    #[must_use]
    pub const fn with_server_port(mut self, port: u16) -> Self {
        self.server_port = port;
        self
    }

    /// The app taking uploads of at most `bytes`.
    #[must_use]
    pub const fn with_max_upload_size(mut self, bytes: usize) -> Self {
        self.max_upload_bytes = bytes;
        self
    }

    /// The app checking the XSRF token of uploads, or not.
    #[must_use]
    pub const fn with_xsrf_protection(mut self, enabled: bool) -> Self {
        self.xsrf_protection = enabled;
        self
    }

    pub(crate) const fn max_upload_bytes(&self) -> usize {
        self.max_upload_bytes
    }

    pub(crate) const fn xsrf_protection(&self) -> bool {
        self.xsrf_protection
    }

    /// The URL browsers open, as Streamlit writes it for its XSRF headers.
    pub(crate) fn browser_url(&self) -> String {
        if self.http_options.browser_url.is_empty() {
            format!("http://localhost:{}", self.server_port)
        } else {
            self.http_options.browser_url.clone()
        }
    }

    /// Whether a browser is connected to the session: as in Streamlit, only
    /// those take uploads.
    pub(crate) fn is_active_session(&self, session_id: &str) -> bool {
        self.sessions().connected.contains_key(session_id)
    }

    /// Records that a browser is connected to the session; the receiver gets
    /// the requests of connections that take it over.
    pub(crate) fn activate(&self, session_id: Arc<str>, client: ClientHandle) -> Takeovers {
        let (takeover, takeovers) = mpsc::channel(1);
        self.sessions()
            .connected
            .insert(session_id, (takeover, client));
        takeovers
    }

    /// Forgets a connected session that ends with its connection instead of
    /// waiting for its browser, as when its sign-in ended or its writer
    /// failed: it no longer counts or takes uploads.
    pub(crate) fn end_connected(&self, id: &str) {
        self.sessions().connected.remove(id);
    }

    /// Keeps a session whose browser went away, for a while: it ends when no
    /// browser came back to it in time, or when too many others wait. With
    /// a store, it goes there after `evictAfter`, and the process drops it
    /// (`docs/specs/speci_issue_6602.md`, FR-3).
    pub(crate) fn park(self: &Arc<Self>, parked: Parked) {
        self.park_for(parked, false);
    }

    /// Parks a session, which goes to the store at once when `evict_now`,
    /// as `bn.ext.sessions.evict()` asks (FR-5).
    pub(crate) fn park_for(self: &Arc<Self>, parked: Parked, evict_now: bool) {
        let id = Arc::clone(&parked.session.id);
        if !parked.session.resumable() {
            // A session whose viewer signed out is never resumed, from memory
            // or the store: it ends with its connection (Streamlit 1.67).
            self.sessions().connected.remove(&id);
            drop(parked);
            return;
        }
        // Construct the timer now: its deadline must not move if the task
        // starts late under load. Sleep also handles very large durations.
        let expiration = tokio::time::sleep(self.disconnected_session_ttl);
        let expires_at = expiration.deadline();
        // A session that outlives `evictAfter` goes to the store then.
        let evicts = self.durable.store && self.runner.get().is_some();
        let evict_at = evicts
            .then(|| {
                if evict_now {
                    tokio::time::Instant::now()
                } else {
                    tokio::time::sleep(self.durable.evict_after).deadline()
                }
            })
            .filter(|evict_at| *evict_at < expires_at);
        let (replaced, ended, overflow) = {
            let mut sessions = self.sessions();
            sessions.connected.remove(&id);
            sessions.disconnections = sessions.disconnections.saturating_add(1);
            let generation = sessions.disconnections;
            let app = Arc::clone(self);
            let expiring_id = Arc::clone(&id);
            let task = tokio::spawn(async move {
                // Expiry remains independent of a running script, a busy
                // store, and the queue of sessions waiting to be written.
                let eviction = async {
                    if let Some(evict_at) = evict_at {
                        tokio::time::sleep_until(evict_at).await;
                        app.evict(&expiring_id, generation).await;
                    }
                    std::future::pending::<()>().await;
                };
                tokio::select! {
                    () = eviction => {},
                    () = expiration => {},
                }
                let expired = {
                    let mut current = app.sessions();
                    match current.disconnected.get(&expiring_id) {
                        Some(entry) if entry.generation == generation => {
                            current.disconnected.remove(&expiring_id)
                        }
                        _ => None,
                    }
                };
                drop(expired);
            });
            let replaced = sessions.disconnected.insert(
                id,
                DisconnectedSession {
                    generation,
                    expires_at,
                    parked,
                    evicting: false,
                    _expiry: SessionExpiry(task.abort_handle()),
                },
            );
            // Past Streamlit's limit, the oldest session ends; with a
            // store, it goes there instead.
            let (mut ended, mut overflow) = (None, None);
            if sessions.disconnected.len() > MAX_DISCONNECTED_SESSIONS {
                let oldest = sessions
                    .disconnected
                    .iter()
                    .filter(|(_, entry)| !entry.evicting)
                    .min_by_key(|(_, entry)| entry.generation)
                    .map(|(key, entry)| (Arc::clone(key), entry.generation));
                match oldest {
                    Some(oldest) if evicts => overflow = Some(oldest),
                    Some((oldest, _)) => {
                        ended = sessions.disconnected.remove(&oldest);
                    }
                    None => {}
                }
            }
            drop(sessions);
            (replaced, ended, overflow)
        };
        // Dropping a session ends it, outside the lock.
        drop(replaced);
        drop(ended);
        if let Some((oldest, generation)) = overflow {
            let app = Arc::clone(self);
            tokio::spawn(async move { app.evict(&oldest, generation).await });
        }
    }

    /// Writes a parked session to the store, and drops it from memory
    /// (`docs/specs/speci_issue_6602.md`, FR-3): once its run is over (Q2);
    /// a session too large for the store ends (Q3); one the store failed to
    /// take stays in memory until it expires.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the session is read and marked under one lock"
    )]
    async fn evict(self: &Arc<Self>, id: &Arc<str>, generation: u64) {
        let Some(runner) = self.runner.get().map(Arc::clone) else {
            return;
        };
        let (ttl, permit, finished) = loop {
            // The semaphore is never closed: no permit, no write.
            let Ok(permit) = Arc::clone(&self.session_writes).acquire_owned().await else {
                return;
            };
            let found = {
                let mut sessions = self.sessions();
                if sessions.persisting {
                    return;
                }
                match sessions.disconnected.get_mut(id) {
                    Some(entry)
                        if entry.generation == generation
                            && !entry.evicting
                            && tokio::time::Instant::now() < entry.expires_at =>
                    {
                        let running = entry.parked.session.running.load(Ordering::Relaxed);
                        if !running {
                            entry.evicting = true;
                        }
                        let found = (
                            running,
                            entry
                                .expires_at
                                .saturating_duration_since(tokio::time::Instant::now()),
                        );
                        let finished = if running {
                            None
                        } else {
                            let (finished, waiting) = tokio::sync::watch::channel(());
                            sessions.writing.insert(Arc::clone(id), waiting);
                            Some(finished)
                        };
                        Some((found, finished))
                    }
                    _ => None,
                }
            };
            match found {
                None => return,
                Some(((true, ..), _)) => {
                    drop(permit);
                    tokio::time::sleep(EVICTION_RETRY).await;
                }
                Some(((false, ttl), finished)) => {
                    break (ttl, permit, finished);
                }
            }
        };
        // spawn_blocking cannot be cancelled once it starts. Its result
        // must be handled even when expiry cancels the scheduling task.
        let app = Arc::clone(self);
        let id = Arc::clone(id);
        let write = tokio::spawn(async move {
            let done = WriteDone {
                app: Arc::clone(&app),
                id: Arc::clone(&id),
                generation,
                finished,
                _permit: permit,
            };
            app.finish_eviction(&id, generation, runner, ttl).await;
            drop(done);
        });
        // A write that panicked leaves the session as it was, which the next one takes up.
        drop(write.await);
    }

    async fn finish_eviction(
        self: &Arc<Self>,
        id: &Arc<str>,
        generation: u64,
        runner: Arc<dyn ScriptRunner>,
        ttl: Duration,
    ) {
        let replica = self
            .sessions()
            .disconnected
            .get(id)
            .and_then(|entry| entry.parked.session.replica().cloned());
        // Only a session of the session protocol has a checkpoint to write;
        // the store keeps a late one, which expires there on its own.
        let outcome = match replica {
            Some(replica) => {
                crate::session_checkpoint::save(&replica, runner, Arc::clone(id), true, ttl).await
            }
            None => EvictOutcome::Failed,
        };
        self.complete_eviction(id, generation, outcome);
    }

    fn complete_eviction(self: &Arc<Self>, id: &Arc<str>, generation: u64, outcome: EvictOutcome) {
        let mut sessions = self.sessions();
        let current = sessions
            .disconnected
            .get(id)
            .is_some_and(|entry| entry.generation == generation);
        if !current {
            return;
        }
        match outcome {
            EvictOutcome::Stored { bytes } => {
                sessions.durable.evictions = sessions.durable.evictions.saturating_add(1);
                sessions.durable.bytes_written =
                    sessions.durable.bytes_written.saturating_add(bytes);
                let Some(entry) = sessions.disconnected.remove(id) else {
                    return;
                };
                // Its uploads on disk stay, for a resume in this process
                // (docs/specs/speci_issue_6602.md, Q5).
                entry
                    .parked
                    .session
                    .keep_files
                    .store(true, Ordering::Relaxed);
                let ended = entry
                    .parked
                    .session
                    .ended
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner)
                    .take();
                let expires_at = entry.expires_at;
                let task = self.expire_evicted(id, expires_at);
                sessions.evicted.insert(
                    Arc::clone(id),
                    EvictedSession {
                        ended,
                        _expiry: SessionExpiry(task.abort_handle()),
                    },
                );
                drop(sessions);
                // The session ends in this process.
                drop(entry);
            }
            EvictOutcome::TooLarge { .. } => {
                sessions.durable.too_large = sessions.durable.too_large.saturating_add(1);
                let ended = sessions.disconnected.remove(id);
                drop(sessions);
                drop(ended);
            }
            EvictOutcome::Failed => {
                if let Some(entry) = sessions.disconnected.get_mut(id) {
                    entry.evicting = false;
                }
            }
        }
    }

    /// Forgets an evicted session once it expires: its uploads on disk. Its
    /// checkpoint expires in the store on its own.
    fn expire_evicted(
        self: &Arc<Self>,
        id: &Arc<str>,
        expires_at: tokio::time::Instant,
    ) -> tokio::task::JoinHandle<()> {
        let app = Arc::clone(self);
        let id = Arc::clone(id);
        tokio::spawn(async move {
            tokio::time::sleep_until(expires_at).await;
            let expired = app.sessions().evicted.remove(&id);
            if expired.is_some() {
                // Removing the entry aborted this task: the rest goes on
                // without it.
                tokio::task::spawn_blocking(move || uploaded_files().remove_session_files(&id));
            }
        })
    }

    /// The session a browser comes back to, if it is in memory and the
    /// viewer, `user_info`, is the one it belongs to; one that another
    /// connection has is taken over from it, as in Streamlit. One that is
    /// not in memory comes back from its checkpoint
    /// ([`crate::session_checkpoint::restore`]).
    pub(crate) async fn reconnect(
        self: &Arc<Self>,
        session_id: &str,
        user_info: &str,
    ) -> Option<Parked> {
        let found = loop {
            let writing = {
                let mut sessions = self.sessions();
                if let Some(writing) = sessions.writing.get(session_id) {
                    writing.clone()
                } else if sessions.disconnected.contains_key(session_id) {
                    break Err(sessions.take_disconnected(session_id, user_info));
                } else {
                    break Ok(sessions
                        .connected
                        .get(session_id)
                        .map(|(takeover, client)| {
                            let client = client.lock().unwrap_or_else(PoisonError::into_inner);
                            (
                                takeover.clone(),
                                client.user_info.clone(),
                                client.logged_out,
                            )
                        }));
                }
            };
            let mut writing = writing;
            // A writer that ended drops its sender, once its entry is gone;
            // the loop looks again either way. An entry whose writer is
            // gone and left it would answer at once, again and again.
            if writing.changed().await.is_err() {
                let mut sessions = self.sessions();
                if sessions
                    .writing
                    .get(session_id)
                    .is_some_and(|current| current.same_channel(&writing))
                {
                    sessions.writing.remove(session_id);
                }
            }
        };
        let takeover = match found {
            Err(parked) => {
                return parked.and_then(DisconnectedSession::into_live);
            }
            Ok(None) => return None,
            Ok(Some((takeover, owner, logged_out))) => {
                // A signed-out session is no one's to resume.
                if logged_out || !same_viewer(&owner, user_info) {
                    return None;
                }
                takeover
            }
        };
        let (reply, handed_over) = oneshot::channel();
        if takeover.send(reply).await.is_ok()
            && let Ok(parked) = handed_over.await
        {
            return Some(parked);
        }
        // The other connection went away meanwhile, leaving the session.
        let parked = self.sessions().take_disconnected(session_id, user_info);
        parked.and_then(DisconnectedSession::into_live)
    }

    /// Counts a session restored from its checkpoint, of `bytes`
    /// (`docs/specs/speci_issue_6602.md`, FR-13).
    pub(crate) fn count_resume(&self, bytes: u64) {
        let mut sessions = self.sessions();
        let durable = &mut sessions.durable;
        durable.bytes_read = durable.bytes_read.saturating_add(bytes);
        let count = durable.resumes.entry("store").or_default();
        *count = count.saturating_add(1);
        drop(sessions);
    }

    /// Counts a restore its checkpoint refused, for `reason` (FR-9, FR-13).
    pub(crate) fn count_resume_refused(&self, reason: String) {
        let mut sessions = self.sessions();
        let count = sessions.durable.refused.entry(reason).or_default();
        *count = count.saturating_add(1);
        drop(sessions);
    }

    /// Whether a session is connected to a browser now.
    pub(crate) fn is_connected(&self, session_id: &str) -> bool {
        self.sessions().connected.contains_key(session_id)
    }

    /// Whether a session in memory has this ID: connected, waiting for its
    /// browser, or written to the store by this process. The app admits a
    /// browser that names one when overloaded, as a reconnection; an ID it
    /// does not know would let any client past the limit.
    pub(crate) fn knows_session(&self, session_id: &str) -> bool {
        let sessions = self.sessions();
        sessions.connected.contains_key(session_id)
            || sessions.disconnected.contains_key(session_id)
            || sessions.evicted.contains_key(session_id)
    }

    /// Where this process has a session: connected to a browser, parked in
    /// memory for one, or evicted to the store by this process; `None` for a
    /// session it does not have (`docs/specs/gateway_contract.md`, FR-14).
    pub(crate) fn session_state(&self, session_id: &str) -> Option<&'static str> {
        let sessions = self.sessions();
        if sessions.connected.contains_key(session_id) {
            Some("connected")
        } else if sessions.disconnected.contains_key(session_id) {
            Some("parked")
        } else if sessions.evicted.contains_key(session_id) {
            Some("evicted")
        } else {
            None
        }
    }

    /// Writes every session to the store as the server stops, the connected
    /// ones as the parked ones, so that the browsers resume on the server
    /// that follows (`docs/specs/speci_issue_6602.md`, AC-8).
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the iterators borrow the sessions until they are collected"
    )]
    async fn persist_sessions(self: &Arc<Self>) {
        use futures_util::{StreamExt as _, stream};
        type Target = (Arc<str>, Duration);
        let Some(runner) = self.runner.get().map(Arc::clone) else {
            return;
        };
        let (targets, under_way): (Vec<Target>, Vec<tokio::sync::watch::Receiver<()>>) = {
            let mut guard = self.sessions();
            let sessions = &mut *guard;
            sessions.persisting = true;
            let now = tokio::time::Instant::now();
            // A signed-out session is never written: no browser may resume it.
            let connected = sessions.connected.iter().filter_map(|(id, (_, client))| {
                let client = client.lock().unwrap_or_else(PoisonError::into_inner);
                (!client.logged_out).then(|| (Arc::clone(id), self.disconnected_session_ttl))
            });
            // A session being evicted is left to its eviction, which this
            // waits for below: written again once the eviction has let its
            // state go, it would replace its entry with an empty session.
            // The others are marked, so that no eviction starts on them.
            let parked: Vec<_> = sessions
                .disconnected
                .iter_mut()
                .filter(|(_, entry)| !entry.evicting)
                .map(|(id, entry)| {
                    let ttl = entry.expires_at.saturating_duration_since(now);
                    if !ttl.is_zero() {
                        entry.evicting = true;
                    }
                    (Arc::clone(id), ttl)
                })
                .collect();
            let targets = connected
                .chain(parked)
                .filter(|(_, ttl)| !ttl.is_zero())
                .collect();
            (targets, sessions.writing.values().cloned().collect())
        };
        for mut write in under_way {
            // Err once the write is over and its sender dropped.
            while write.changed().await.is_ok() {}
        }
        if targets.is_empty() {
            return;
        }
        let written: Vec<u64> =
            stream::iter(targets.iter().filter_map(|(id, ttl)| {
                let replica = crate::session_replica::for_session(self, id)?;
                let (runner, id, ttl) = (Arc::clone(&runner), Arc::clone(id), *ttl);
                Some(async move {
                    crate::session_checkpoint::save(&replica, runner, id, true, ttl).await
                })
            }))
            .buffer_unordered(MAX_SESSION_WRITES)
            .filter_map(|outcome| async move {
                match outcome {
                    EvictOutcome::Stored { bytes } => Some(bytes),
                    EvictOutcome::TooLarge { .. } | EvictOutcome::Failed => None,
                }
            })
            .collect()
            .await;
        let mut sessions = self.sessions();
        sessions.durable.evictions = sessions
            .durable
            .evictions
            .saturating_add(count_of(written.len()));
        sessions.durable.bytes_written = sessions
            .durable
            .bytes_written
            .saturating_add(written.iter().sum::<u64>());
    }

    fn sessions(&self) -> MutexGuard<'_, Sessions> {
        self.sessions.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// A number of sessions or writes as a metric's count, saturated.
fn count_of(len: usize) -> u64 {
    u64::try_from(len).unwrap_or(u64::MAX)
}

/// The labels of a viewer's session events: each of `attributes`, with the
/// value `user_info` has for it, as Python writes it, or empty; sorted, as
/// Streamlit sorts them. `None` when no attribute is asked for.
fn user_labels(attributes: &[String], user_info: &str) -> Option<Vec<(String, String)>> {
    if attributes.is_empty() {
        return None;
    }
    let info: serde_json::Map<String, serde_json::Value> =
        serde_json::from_str(user_info).unwrap_or_default();
    let mut labels: Vec<(String, String)> = attributes
        .iter()
        .map(|name| {
            let value = match info.get(name) {
                None | Some(serde_json::Value::Null) => String::new(),
                Some(serde_json::Value::Bool(true)) => "True".to_owned(),
                Some(serde_json::Value::Bool(false)) => "False".to_owned(),
                Some(serde_json::Value::String(text)) => text.clone(),
                Some(other) => other.to_string(),
            };
            (name.clone(), value)
        })
        .collect();
    labels.sort();
    Some(labels)
}

/// The browser's reruns, counted: the last one queued, and the last one a
/// script was handed, with its events, or that was dropped. The session
/// protocol waits for the one before to be handed over before it sends a
/// rerun that replaces the run in progress: merged while they both wait,
/// two clicks on a button would be one event (S-19).
#[derive(Default)]
struct Delivery {
    queued: AtomicU64,
    handed: AtomicU64,
}

impl Delivery {
    /// Counts a rerun the browser sends; its number.
    fn queue(&self) -> u64 {
        self.queued
            .fetch_add(1, Ordering::Relaxed)
            .saturating_add(1)
    }

    /// The rerun numbered `serial`, and those before, are a script's now.
    fn hand(&self, serial: u64) {
        self.handed.fetch_max(serial, Ordering::Relaxed);
    }

    /// Whether a rerun the browser sent still waits for a script.
    fn waits(&self) -> bool {
        self.handed.load(Ordering::Relaxed) < self.queued.load(Ordering::Relaxed)
    }
}

/// A rerun asked for by the browser, or by the script with `st.rerun()`.
#[expect(
    clippy::struct_excessive_bools,
    reason = "the flags are independent facts of the request"
)]
#[derive(Default)]
struct RerunRequest {
    /// The number of the browser's rerun it carries, the latest of those
    /// merged into it; 0 when the browser sent none of it.
    serial: u64,
    /// `None` when the script asked for the run: widget values stay as they are.
    widget_states: Option<Vec<WidgetState>>,
    /// The fragments to run alone; none to run the script.
    fragment_ids: Vec<String>,
    /// Whether the rerun targets fragments, so that it stops the run in
    /// progress as a run of the script does.
    fragment_scoped: bool,
    /// Whether the browser asked for a fragment, which the session must
    /// still have.
    from_browser: bool,
    /// The page's query string, as the browser sent it; `None` when the
    /// script asked for the run, which keeps the query parameters.
    query_string: Option<String>,
    /// The page to run, by hash or URL path; both empty for the main page.
    page_script_hash: String,
    page_name: String,
    /// What the browser told of itself; `None` when the script asked for
    /// the run.
    context_info: Option<ContextInfo>,
    /// The events of an interaction whose callbacks have already run, which
    /// the run applies on top of its widget values without calling them
    /// again, so that the script body still sees them.
    replay_trigger_states: Option<Vec<WidgetState>>,
    /// Whether the browser's back or forward button changed the URL: the
    /// widgets bound to it take their values from it again.
    is_history_navigation: bool,
    /// Whether the browser asked for the run on its own, on a timer.
    is_auto_rerun: bool,
    /// Why the run is asked for (`docs/specs/speci_issue_9159.md`, FR-3).
    cause: RunCause,
    /// When it was asked for, which its duration counts from; now when
    /// unknown.
    requested_at: Option<Instant>,
}

impl RerunRequest {
    /// Merges a newer request into this one, as Streamlit coalesces reruns:
    /// the newer widget values win, but a button click still pending in this
    /// one is kept, so that it is not lost.
    fn coalesce(self, newer: Self) -> Self {
        let widget_states = match (self.widget_states, newer.widget_states) {
            (old, None) => old,
            (None, new) => new,
            (Some(old_states), Some(mut widget_states))
                if old_states.len() < 32 && widget_states.len() < 32 =>
            {
                // Small pages keep the original loop, without bookkeeping
                // for an index whose construction would cost more than it saves.
                for old in old_states {
                    if !is_event(&old) {
                        continue;
                    }
                    match widget_states.iter_mut().find(|state| state.id == old.id) {
                        Some(state) if is_no_event(state) => *state = old,
                        Some(_) => {}
                        None => widget_states.push(old),
                    }
                }
                Some(widget_states)
            }
            (Some(old_states), Some(mut widget_states)) => {
                // Most requests carry at most one pending click. Keep that
                // path allocation-free; index only after several searches
                // on a larger page, where repeated scans become expensive.
                let mut positions: Option<HashMap<String, usize>> = None;
                for (searched, old) in old_states.into_iter().filter(is_event).enumerate() {
                    if positions.is_none() && searched >= 8 && widget_states.len() >= 32 {
                        let mut index = HashMap::with_capacity(widget_states.len());
                        for (position, state) in widget_states.iter().enumerate() {
                            // As with the scan, the first occurrence wins
                            // if a request contains duplicate widget IDs.
                            index.entry(state.id.clone()).or_insert(position);
                        }
                        positions = Some(index);
                    }
                    let state = match &positions {
                        Some(index) => index
                            .get(&old.id)
                            .and_then(|&position| widget_states.get_mut(position)),
                        None => widget_states.iter_mut().find(|state| state.id == old.id),
                    };
                    match state {
                        Some(state) if is_no_event(state) => *state = old,
                        Some(_) => {}
                        None => {
                            if let Some(index) = &mut positions {
                                index.insert(old.id.clone(), widget_states.len());
                            }
                            widget_states.push(old);
                        }
                    }
                }
                Some(widget_states)
            }
        };
        let fragments = ScriptRerun {
            fragment_ids: self.fragment_ids,
            fragment_scoped: self.fragment_scoped,
            ..Default::default()
        }
        .merge(ScriptRerun {
            fragment_ids: newer.fragment_ids,
            fragment_scoped: newer.fragment_scoped,
            ..Default::default()
        });
        let external_or_file = matches!(newer.cause, RunCause::External | RunCause::FileChange);
        let (page_script_hash, page_name) = if external_or_file
            && (!self.page_script_hash.is_empty() || !self.page_name.is_empty())
        {
            (self.page_script_hash, self.page_name)
        } else {
            (newer.page_script_hash, newer.page_name)
        };
        Self {
            serial: self.serial.max(newer.serial),
            widget_states,
            // As in Streamlit, the newest query string wins.
            query_string: newer.query_string.or(self.query_string),
            // As in Streamlit, the newer request's page wins, unless a
            // background rerun arrives while a navigation is still pending.
            page_script_hash,
            page_name,
            fragment_ids: fragments.fragment_ids,
            fragment_scoped: fragments.fragment_scoped,
            // Only a request of its own is dropped for a fragment that is gone.
            from_browser: false,
            // As in Streamlit, the newer request's context wins.
            context_info: newer.context_info.or(self.context_info),
            // The events to replay of both, since neither has shown them to
            // a script body yet.
            replay_trigger_states: crate::script::merge_replay_triggers(
                self.replay_trigger_states,
                newer.replay_trigger_states,
            ),
            // As in Streamlit, the newer request's; a pending one survives
            // only a timer's rerun, which must not cancel the restoring of
            // the URL. A click that lands meanwhile drops it.
            is_history_navigation: newer.is_history_navigation
                || (self.is_history_navigation && newer.is_auto_rerun),
            is_auto_rerun: newer.is_auto_rerun,
            // The run answers the first request, which the viewer has
            // waited for since it came.
            cause: self.cause,
            requested_at: self.requested_at.or(newer.requested_at),
        }
    }

    /// Whether the request stops the run in progress: as in Streamlit, one
    /// that only asks for fragments waits for it to end.
    const fn preempts(&self) -> bool {
        self.fragment_ids.is_empty() || self.fragment_scoped
    }
}

/// Whether `state` holds an event the script has not seen yet: a click, a
/// chat message, or a menu choice.
pub fn is_event(state: &WidgetState) -> bool {
    match &state.value {
        Some(widget_state::Value::TriggerValue(clicked)) => *clicked,
        Some(widget_state::Value::ChatInputValue(message)) => *message != ChatInputValue::default(),
        Some(widget_state::Value::StringTriggerValue(trigger)) => trigger.data.is_some(),
        Some(widget_state::Value::JsonTriggerValue(json)) => !json.is_empty(),
        _ => false,
    }
}

/// Whether `state` belongs to a widget of events, and holds none.
fn is_no_event(state: &WidgetState) -> bool {
    match &state.value {
        Some(widget_state::Value::TriggerValue(clicked)) => !*clicked,
        Some(widget_state::Value::ChatInputValue(message)) => *message == ChatInputValue::default(),
        Some(widget_state::Value::StringTriggerValue(trigger)) => trigger.data.is_none(),
        Some(widget_state::Value::JsonTriggerValue(json)) => json.is_empty(),
        _ => false,
    }
}

/// The rerun request waiting for a session's runs, if any: as in Streamlit,
/// at most one waits, into which newer ones merge as they come, so that a
/// browser sending many holds no more than one in memory.
type Pending = Arc<Mutex<Option<RerunRequest>>>;

/// Where rerun requests go: into the pending one, with a signal to the
/// runs. One signal is enough for any number of requests.
struct Reruns {
    pending: Pending,
    signal: mpsc::Sender<()>,
}

impl Reruns {
    /// Queues `request`; `false` once the session's runs have ended.
    fn send(&self, request: RerunRequest) -> bool {
        queue_rerun(&self.pending, &self.signal, request)
    }
}

fn queue_rerun(pending: &Pending, signal: &mpsc::Sender<()>, request: RerunRequest) -> bool {
    {
        let mut pending = pending.lock().unwrap_or_else(PoisonError::into_inner);
        *pending = Some(match pending.take() {
            Some(earlier) => earlier.coalesce(request),
            None => request,
        });
    }
    match signal.try_send(()) {
        // Full: the runs were told already.
        Ok(()) | Err(TrySendError::Full(())) => true,
        Err(TrySendError::Closed(())) => false,
    }
}

/// What a shared-state rerun runs: the page, or fragments alone.
#[derive(Clone, Debug, PartialEq, Eq)]
enum RerunTarget {
    Page,
    Fragments(BTreeSet<String>),
}

impl RerunTarget {
    fn merge(self, other: Self) -> Self {
        match (self, other) {
            (Self::Fragments(mut ids), Self::Fragments(more)) => {
                ids.extend(more);
                Self::Fragments(ids)
            }
            _ => Self::Page,
        }
    }
}

/// When a session last reran for shared state, and what it reruns once
/// its interval is over, if anything waits.
#[derive(Default)]
struct RerunLimit {
    last: Option<Instant>,
    waiting: Option<RerunTarget>,
}

/// How shared state reruns a session (`docs/specs/speci_issue_10067.md`,
/// FR-5): through its pending request, as a rerun the script asks for,
/// which keeps widget values, at most once per interval.
struct SharedStateReruns {
    pending: Pending,
    signal: mpsc::WeakSender<()>,
    pages: Arc<Mutex<SessionPages>>,
    context_info: Arc<Mutex<Option<ContextInfo>>>,
    stop: Arc<Stop>,
    /// Who the session's viewer is, for `request_rerun(user=...)`.
    client: ClientHandle,
    /// Where a rerun waits for the end of its interval.
    runtime: Option<tokio::runtime::Handle>,
    limit: Mutex<RerunLimit>,
}

/// The sessions that shared state can rerun, by ID.
static SHARED_STATE_RERUNS: LazyLock<Mutex<HashMap<Arc<str>, Arc<SharedStateReruns>>>> =
    LazyLock::new(Mutex::default);

impl SharedStateReruns {
    /// Reruns `target` now, or once `min_interval` has passed since the
    /// last rerun, merged with the targets that come meanwhile.
    fn request(self: &Arc<Self>, target: RerunTarget, min_interval: Duration) {
        let now = Instant::now();
        let mut limit = self.limit.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(waiting) = limit.waiting.take() {
            limit.waiting = Some(waiting.merge(target));
            return;
        }
        // How long until `min_interval` has passed since the last rerun.
        let wait = limit.last.map_or(Duration::ZERO, |last| {
            min_interval.saturating_sub(now.saturating_duration_since(last))
        });
        let Some(runtime) = self.runtime.as_ref().filter(|_| !wait.is_zero()) else {
            limit.last = Some(now);
            drop(limit);
            self.queue(target);
            return;
        };
        limit.waiting = Some(target);
        drop(limit);
        let reruns = Arc::clone(self);
        runtime.spawn(async move {
            tokio::time::sleep(wait.saturating_sub(now.elapsed())).await;
            let merged = {
                let mut held = reruns.limit.lock().unwrap_or_else(PoisonError::into_inner);
                held.last = Some(Instant::now());
                held.waiting.take()
            };
            if let Some(merged) = merged {
                reruns.queue(merged);
            }
        });
    }

    fn queue(&self, target: RerunTarget) {
        let Some(signal) = self.signal.upgrade() else {
            return;
        };
        let page_script_hash = self
            .pages
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .current_page_script_hash
            .clone();
        let context_info = self
            .context_info
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone();
        // Fragments alone stop the run in progress too (FR-5).
        let (fragment_ids, fragment_scoped) = match target {
            RerunTarget::Page => (Vec::new(), false),
            RerunTarget::Fragments(ids) => (ids.into_iter().collect(), true),
        };
        queue_rerun(
            &self.pending,
            &signal,
            RerunRequest {
                page_script_hash,
                context_info,
                fragment_ids,
                fragment_scoped,
                cause: RunCause::External,
                requested_at: Some(Instant::now()),
                ..Default::default()
            },
        );
    }
}

/// Reruns the sessions that follow a key of `bn.ext.server_state` that
/// changed (`docs/specs/speci_issue_10067.md`, FR-5).
///
/// Each target's page is rerun, or its fragments alone when `Some`, keeping
/// its widget values, at most once per `min_interval`. A session whose
/// browser is away is left alone: the browser asks for a run when it comes
/// back.
pub fn rerun_sessions(targets: Vec<(String, Option<Vec<String>>)>, min_interval: Duration) {
    for (session_id, fragment_ids) in targets {
        let reruns = SHARED_STATE_RERUNS
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .get(session_id.as_str())
            .cloned();
        let Some(reruns) = reruns else {
            continue;
        };
        let target = match fragment_ids {
            Some(ids) if !ids.is_empty() => RerunTarget::Fragments(ids.into_iter().collect()),
            _ => RerunTarget::Page,
        };
        if reruns.stop.is_gone() {
            reruns.stop.owe(target);
            continue;
        }
        reruns.request(target, min_interval);
    }
}

/// The email of an identity, as a JSON object; `None` without one.
fn viewer_email(user_info: &str) -> Option<String> {
    let identity: serde_json::Value = serde_json::from_str(user_info).ok()?;
    identity.get("email")?.as_str().map(str::to_owned)
}

/// Reruns every session, or those whose viewer has `user` as email, but
/// `except`, for `bn.ext.request_rerun()` (`docs/specs/speci_issue_10067.md`,
/// FR-8), as [`rerun_sessions`] does.
pub fn rerun_all_sessions(user: Option<&str>, except: Option<&str>, min_interval: Duration) {
    let sessions: Vec<(Arc<str>, Arc<SharedStateReruns>)> = SHARED_STATE_RERUNS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .iter()
        .map(|(id, reruns)| (Arc::clone(id), Arc::clone(reruns)))
        .collect();
    for (id, reruns) in sessions {
        if except == Some(&*id) {
            continue;
        }
        if let Some(user) = user {
            let user_info = reruns
                .client
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .user_info
                .clone();
            if viewer_email(&user_info).as_deref() != Some(user) {
                continue;
            }
        }
        if reruns.stop.is_gone() {
            reruns.stop.owe(RerunTarget::Page);
            continue;
        }
        reruns.request(RerunTarget::Page, min_interval);
    }
}

/// The sessions a browser is connected to, with who their viewer is, as a
/// JSON object, for the recheck of sign-ins
/// (`docs/specs/speci_issue_8518.md`, FR-20).
pub fn viewer_sessions() -> Vec<(String, String)> {
    SHARED_STATE_RERUNS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .iter()
        .filter(|(_, reruns)| !reruns.stop.is_gone())
        .map(|(id, reruns)| {
            let user_info = reruns
                .client
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .user_info
                .clone();
            (id.to_string(), user_info)
        })
        .collect()
}

/// The key of the viewer of a session a browser is connected to, as it is
/// now; `None` for no one, or a session of no browser.
pub(crate) fn viewer_key_of_session(session_id: &str) -> Option<Arc<str>> {
    let reruns = SHARED_STATE_RERUNS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .get(session_id)
        .cloned()?;
    let client = Arc::clone(&reruns.client.lock().unwrap_or_else(PoisonError::into_inner));
    // Most viewers are no one: their files need no parsing.
    if matches!(client.user_info.as_str(), "" | "{}") {
        return None;
    }
    crate::script::viewer_key(&client.user_info)
}

/// Gives the session's viewer a new identity, and one rerun: their name or
/// roles changed, or, with an empty object, their sign-in ended in an app
/// without the gate. `false` for a session that is gone.
pub fn set_viewer(session_id: &str, user_info: String) -> bool {
    let reruns = SHARED_STATE_RERUNS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .get(session_id)
        .cloned();
    let Some(reruns) = reruns.filter(|reruns| !reruns.stop.is_gone()) else {
        return false;
    };
    {
        let mut client = reruns.client.lock().unwrap_or_else(PoisonError::into_inner);
        // An ended sign-in leaves a session no browser may resume.
        let logged_out = client.logged_out || matches!(user_info.as_str(), "" | "{}");
        *client = Arc::new(ClientContext {
            user_info,
            logged_out,
            ..(**client).clone()
        });
    }
    reruns.request(RerunTarget::Page, Duration::ZERO);
    true
}

/// Where a session's runs take their requests from.
struct RerunInbox {
    pending: Pending,
    signals: mpsc::Receiver<()>,
}

impl RerunInbox {
    /// The next request; `None` once the session is gone.
    async fn recv(&mut self) -> Option<RerunRequest> {
        loop {
            self.signals.recv().await?;
            let request = self
                .pending
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .take();
            if let Some(request) = request {
                return Some(request);
            }
        }
    }
}

/// How a session stops the script that runs: when its browser goes away,
/// or a test's run runs out of time.
#[derive(Default)]
struct Stop {
    /// Whether the browser is away: runs then stop before the script's body.
    gone: AtomicBool,
    /// A rerun the session is owed while its browser is away, delivered once
    /// when it is back, as durable sessions coalesce owed reruns at resume.
    owed: Mutex<Option<RerunTarget>>,
    /// The control of the run in progress, if any: told directly, so
    /// that nothing is lost between two waits.
    current: Mutex<Option<Arc<RunControl>>>,
    /// Wakes a run waiting for its turn, which then looks at `gone`.
    wake: Notify,
}

impl Stop {
    fn browser_gone(&self) {
        self.gone.store(true, Ordering::Relaxed);
        self.interrupt_current();
        self.wake.notify_one();
    }

    fn browser_back(&self) {
        self.gone.store(false, Ordering::Relaxed);
    }

    fn owe(&self, target: RerunTarget) {
        let mut owed = self.owed.lock().unwrap_or_else(PoisonError::into_inner);
        *owed = Some(match owed.take() {
            Some(earlier) => earlier.merge(target),
            None => target,
        });
    }

    fn take_owed(&self) -> Option<RerunTarget> {
        self.owed
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take()
    }

    fn is_gone(&self) -> bool {
        self.gone.load(Ordering::Relaxed)
    }

    /// Stops the run in progress at its next command, if there is one.
    fn interrupt_current(&self) {
        if let Some(control) = self
            .current
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .as_ref()
        {
            control.interrupt();
        }
    }

    fn set_current(&self, control: Option<Arc<RunControl>>) {
        *self.current.lock().unwrap_or_else(PoisonError::into_inner) = control;
    }
}

/// A session, as seen from its connection. Dropping it ends the session.
pub(crate) struct Session {
    id: Arc<str>,
    reruns: Reruns,
    /// Stops the script that runs, if any.
    stop: Arc<Stop>,
    runner: Arc<dyn ScriptRunner>,
    outbox: crate::session_output::Output,
    /// The request of the connection the browser uses now, which its runs
    /// show in `st.context`.
    client: Arc<Mutex<Arc<ClientContext>>>,
    /// Whether the session reruns when a source file changes.
    run_on_save: Arc<AtomicBool>,
    /// Whether a script run is in progress, as the browser was last told.
    running: Arc<AtomicBool>,
    /// The browser's reruns that a script took.
    delivery: Arc<Delivery>,
    /// What the browser last told of itself, which reruns on save keep.
    context_info: Arc<Mutex<Option<ContextInfo>>>,
    /// The session's pages, whose current one a shared-state rerun runs.
    pages: Arc<Mutex<SessionPages>>,
    /// How many requests outside runs the session serves at once.
    backend_operations: Arc<Semaphore>,
    /// How many it holds at once, served or waiting their turn.
    pending_backend_operations: Arc<Semaphore>,
    /// The page a session resumed from the store was on, which its first
    /// run shows when the browser names none
    /// (`docs/specs/speci_issue_6602.md`, FR-6).
    restored_page: Mutex<Option<String>>,
    /// Whether the session's uploads on disk outlive it, as those of a
    /// session evicted to the store do.
    keep_files: Arc<AtomicBool>,
    /// Resolves once the session's runs are over and the runner forgot it.
    ended: Mutex<Option<oneshot::Receiver<()>>>,
    /// What `bn.ext.sessions.evict()` asked of the session.
    eviction: Arc<EvictionRequest>,
    /// Whether the browser asked for the session's first run, and whether
    /// the session was resumed since, for the causes of runs
    /// (`docs/specs/speci_issue_9159.md`, FR-3).
    started: AtomicBool,
    resumed: AtomicBool,
    /// The app's main script, whose project the page's install of the skill
    /// for AI agents goes to.
    main_script_path: Arc<str>,
}

/// `bn.ext.sessions.evict()`, asked by a run: once the run is over, the
/// connection closes and the session goes to the store
/// (`docs/specs/speci_issue_6602.md`, FR-5).
#[derive(Default)]
pub(crate) struct EvictionRequest {
    requested: AtomicBool,
    due: Notify,
}

/// The sessions whose runs may ask to go to the store, by ID.
static EVICTION_REQUESTS: LazyLock<Mutex<HashMap<Arc<str>, Arc<EvictionRequest>>>> =
    LazyLock::new(Mutex::default);

/// Asks that the session go to the store once its run is over, for
/// `bn.ext.sessions.evict()`; `false` for a session no browser sees.
pub fn request_eviction(session_id: &str) -> bool {
    let request = EVICTION_REQUESTS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .get(session_id)
        .cloned();
    request.is_some_and(|request| {
        request.requested.store(true, Ordering::Relaxed);
        true
    })
}

impl Session {
    /// Starts a session that sends its messages, encoded, to `outbox`.
    pub(crate) fn start(
        app: Arc<App>,
        runner: Arc<dyn ScriptRunner>,
        outbox: mpsc::Sender<Bytes>,
    ) -> Self {
        Self::start_with_id(app, runner, outbox, None)
    }

    /// Starts a session, with the ID `id`, when it resumes one from the
    /// store, or a new one.
    pub(crate) fn start_with_id(
        app: Arc<App>,
        runner: Arc<dyn ScriptRunner>,
        outbox: mpsc::Sender<Bytes>,
        id: Option<Arc<str>>,
    ) -> Self {
        Self::start_output(app, runner, outbox.into(), id)
    }

    pub(crate) fn start_output(
        app: Arc<App>,
        runner: Arc<dyn ScriptRunner>,
        outbox: crate::session_output::Output,
        id: Option<Arc<str>>,
    ) -> Self {
        let pending: Pending = Arc::default();
        let (signal, signals) = mpsc::channel(1);
        let id: Arc<str> = id.unwrap_or_else(|| Uuid::new_v4().to_string().into());
        let stop = Arc::new(Stop::default());
        let client = Arc::new(Mutex::new(Arc::default()));
        let run_on_save = Arc::new(AtomicBool::new(app.run_on_save));
        let running = Arc::new(AtomicBool::new(false));
        let delivery: Arc<Delivery> = Arc::default();
        let context_info = Arc::new(Mutex::new(None));
        let pages: Arc<Mutex<SessionPages>> = Arc::default();
        let session_pages = Arc::clone(&pages);
        // The watch ends with the session's runs, whose end drops the sender.
        let (watch_stop, stopped) = oneshot::channel();
        tokio::spawn(watch_sources(SourceWatch {
            changes: SOURCE_CHANGES.subscribe(),
            pending: Arc::clone(&pending),
            // Weak: the session ends once its connection lets it go.
            signal: signal.downgrade(),
            outbox: outbox.clone(),
            run_on_save: Arc::clone(&run_on_save),
            pages: Arc::clone(&pages),
            context_info: Arc::clone(&context_info),
            stopped,
        }));
        app.shutdown.0.sessions.fetch_add(1, Ordering::Relaxed);
        app.shutdown.sessions_changed(1);
        let keep_files = Arc::new(AtomicBool::new(false));
        let eviction = Arc::new(EvictionRequest::default());
        let (ended_sender, ended) = oneshot::channel();
        let runs = Runs {
            _watch_stop: watch_stop,
            keep_files: Arc::clone(&keep_files),
            eviction: Arc::clone(&eviction),
            id: Arc::clone(&id),
            pages,
            app,
            runner: Arc::clone(&runner),
            outbox: outbox.clone(),
            stop: Arc::clone(&stop),
            client: Arc::clone(&client),
            run_on_save: Arc::clone(&run_on_save),
            running: Arc::clone(&running),
            delivery: Arc::clone(&delivery),
            texts: Arc::default(),
        };
        let inbox = RerunInbox {
            pending: Arc::clone(&pending),
            signals,
        };
        let main_script_path = Arc::from(runs.app.main_script_path.as_str());
        tokio::spawn(runs.serve(inbox, ended_sender));
        Self {
            main_script_path,
            id,
            reruns: Reruns { pending, signal },
            stop,
            runner,
            outbox,
            client,
            run_on_save,
            running,
            delivery,
            context_info,
            pages: session_pages,
            backend_operations: Arc::new(Semaphore::new(MAX_BACKEND_OPERATIONS)),
            pending_backend_operations: Arc::new(Semaphore::new(MAX_PENDING_BACKEND_OPERATIONS)),
            restored_page: Mutex::new(None),
            keep_files,
            ended: Mutex::new(Some(ended)),
            eviction,
            started: AtomicBool::new(false),
            resumed: AtomicBool::new(false),
        }
    }

    /// Whether a change to a source file reruns the session, without
    /// telling a browser: a session of the agent API reruns only when its
    /// client asks (Streamlit 1.67).
    pub(crate) fn set_run_on_save(&self, run_on_save: bool) {
        self.run_on_save.store(run_on_save, Ordering::Relaxed);
    }

    /// Stops the run in progress, and those to come: the session is closing.
    pub(crate) fn end_runs(&self) {
        self.stop.browser_gone();
    }

    /// The session was taken back by a reloaded page, or from the store:
    /// its next run is a resume.
    pub(crate) fn mark_resumed(&self) {
        self.resumed.store(true, Ordering::Relaxed);
    }

    /// Lets shared state rerun the session (`docs/specs/speci_issue_10067.md`):
    /// the sessions of browsers, not those of tests or exports, whose runs
    /// are their callers' to start.
    #[must_use]
    pub(crate) fn following_shared_state(self) -> Self {
        SHARED_STATE_RERUNS
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .insert(
                Arc::clone(&self.id),
                Arc::new(SharedStateReruns {
                    pending: Arc::clone(&self.reruns.pending),
                    signal: self.reruns.signal.downgrade(),
                    pages: Arc::clone(&self.pages),
                    context_info: Arc::clone(&self.context_info),
                    stop: Arc::clone(&self.stop),
                    client: Arc::clone(&self.client),
                    runtime: tokio::runtime::Handle::try_current().ok(),
                    limit: Mutex::default(),
                }),
            );
        EVICTION_REQUESTS
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .insert(Arc::clone(&self.id), Arc::clone(&self.eviction));
        self
    }

    /// Resolves once a run of the session asked, with
    /// `bn.ext.sessions.evict()`, that it go to the store, and is over.
    pub(crate) async fn eviction_due(&self) {
        self.eviction.due.notified().await;
    }

    pub(crate) const fn id(&self) -> &Arc<str> {
        &self.id
    }

    /// The request of the connection the browser uses now, which runs read.
    pub(crate) fn client_handle(&self) -> ClientHandle {
        Arc::clone(&self.client)
    }

    /// Who the session's viewer is, as a JSON object.
    pub(crate) fn protocol_runner(&self) -> Arc<dyn ScriptRunner> {
        Arc::clone(&self.runner)
    }
    pub(crate) fn protocol_restore_page(&self, page: String) {
        *self
            .restored_page
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Some(page).filter(|page| !page.is_empty());
    }
    pub(crate) async fn retire_protocol(self) -> bool {
        self.stop.browser_gone();
        let ended = self
            .ended
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        drop(self);
        match ended {
            Some(ended) => tokio::time::timeout(EVICTED_END_TIMEOUT, ended)
                .await
                .is_ok(),
            None => true,
        }
    }

    pub(crate) fn user_info(&self) -> String {
        self.client
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .user_info
            .clone()
    }

    /// Whether a later connection may resume the session: not once its
    /// viewer signed out (Streamlit 1.67, #17310).
    pub(crate) fn resumable(&self) -> bool {
        !self
            .client
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .logged_out
    }

    /// Records the request of the connection the browser uses now: as in
    /// Streamlit, a browser that comes back brings its new request.
    pub(crate) fn set_client(&self, client: ClientContext) {
        *self.client.lock().unwrap_or_else(PoisonError::into_inner) = Arc::new(client);
        self.stop.browser_back();
        // A replicated session kept its runtime while away: the reruns it
        // was owed arrive now, coalesced into one. The sessions of the agent
        // API and of tests rerun when their client asks.
        let owed = self.stop.take_owed();
        if let Some(target) = owed.filter(|_| self.outbox.replica().is_some()) {
            let reruns = SHARED_STATE_RERUNS
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .get(self.id.as_ref())
                .cloned();
            if let Some(reruns) = reruns {
                reruns.request(target, Duration::ZERO);
            }
        }
    }

    /// The browser went away: periodic and shared-state work waits for it,
    /// while the run under way finishes into the session's replicated state.
    pub(crate) fn disconnected(&self) {
        self.stop.gone.store(true, Ordering::Relaxed);
    }

    pub(crate) const fn replica(&self) -> Option<&Arc<crate::session_replica::Replica>> {
        self.outbox.replica()
    }

    pub(crate) fn protocol_stop(&self) {
        self.stop.interrupt_current();
    }
    pub(crate) fn protocol_running(&self) -> bool {
        self.running.load(Ordering::Relaxed)
    }
    /// Whether a rerun the browser sent still waits for a script to take it.
    pub(crate) fn protocol_rerun_waits(&self) -> bool {
        self.delivery.waits()
    }

    /// Handles `msg`, returning the reply to send right away, if there is one.
    pub(crate) fn handle(&self, mut msg: BackMsg) -> Option<ForwardMsg> {
        // What the patched frontend reports of browser storage, before what
        // the message asks: the snapshot it sends with its first rerun is
        // then in place for that run (docs/specs/speci_issue_5105.md, FR-4).
        let storage_rerun = msg.blitnoi_client_storage.take().is_some_and(|report| {
            crate::client_storage::client_storage().receive(&self.id, report)
        });
        // A rerun the message asks for anyway carries the storage's: queuing
        // another would run the app twice.
        if storage_rerun && !matches!(msg.r#type, Some(back_msg::Type::RerunScript(_))) {
            self.rerun_keeping_widgets();
        }
        match msg.r#type {
            Some(back_msg::Type::RerunScript(client_state)) => {
                // A widget in a fragment reruns the fragment alone, unless the
                // storage asks for the app: as in Streamlit's coalescing, the
                // full-app rerun takes the fragment's in, with its widgets.
                let fragment_ids: Vec<String> = Some(client_state.fragment_id)
                    .filter(|fragment_id| !storage_rerun && !fragment_id.is_empty())
                    .into_iter()
                    .collect();
                let context_info = client_state.context_info.unwrap_or_default();
                *self
                    .context_info
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner) = Some(context_info.clone());
                // A session resumed from the store goes back to its page,
                // unless the browser names one (docs/specs/speci_issue_6602.md).
                let mut page_script_hash = client_state.page_script_hash;
                let restored = self
                    .restored_page
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner)
                    .take();
                if let Some(restored) = restored
                    && page_script_hash.is_empty()
                    && client_state.page_name.is_empty()
                {
                    page_script_hash = restored;
                }
                // Why the run is asked for (docs/specs/speci_issue_9159.md,
                // FR-3): the session's first run, the first after a resume,
                // another page, or an interaction.
                let first = !self.started.swap(true, Ordering::Relaxed);
                let resumed = self.resumed.swap(false, Ordering::Relaxed);
                let cause = if resumed {
                    RunCause::Resume
                } else if first {
                    RunCause::Start
                } else if !page_script_hash.is_empty()
                    && page_script_hash
                        != self
                            .pages
                            .lock()
                            .unwrap_or_else(PoisonError::into_inner)
                            .current_page_script_hash
                {
                    RunCause::Navigation
                } else {
                    RunCause::Interaction
                };
                let request = RerunRequest {
                    serial: self.delivery.queue(),
                    widget_states: Some(
                        client_state
                            .widget_states
                            .map(|states| states.widgets)
                            .unwrap_or_default(),
                    ),
                    query_string: Some(client_state.query_string),
                    page_script_hash,
                    page_name: client_state.page_name,
                    from_browser: !fragment_ids.is_empty(),
                    fragment_ids,
                    fragment_scoped: false,
                    // As in Streamlit, what the browser leaves out reads empty.
                    context_info: Some(context_info),
                    replay_trigger_states: None,
                    is_history_navigation: client_state.is_history_navigation,
                    is_auto_rerun: client_state.is_auto_rerun,
                    cause,
                    requested_at: Some(Instant::now()),
                };
                // This only fails once the run loop has ended, which happens
                // after the browser is gone.
                self.reruns.send(request);
                None
            }
            // The toolbar's Stop, and `st.chat_input(submit_mode="stop")`: as
            // in Streamlit, the run in progress stops at its next yield.
            Some(back_msg::Type::StopScript(_)) => {
                self.stop.interrupt_current();
                None
            }
            // The browser's "Always rerun": as in Streamlit, it gets the new
            // status back.
            Some(back_msg::Type::SetRunOnSave(run_on_save)) => {
                self.run_on_save.store(run_on_save, Ordering::Relaxed);
                Some(status_changed(
                    self.running.load(Ordering::Relaxed),
                    run_on_save,
                ))
            }
            Some(back_msg::Type::FileUrlsRequest(request)) => Some(forward(
                forward_msg::Type::FileUrlsResponse(file_urls(&self.id, request)),
            )),
            Some(back_msg::Type::BackendOperationRequest(request)) => self
                .backend_operation(request)
                .map(|response| forward(forward_msg::Type::BackendOperationResponse(response))),
            // Nothing else is supported yet.
            _ => None,
        }
    }

    /// Reruns the page the session shows, as a rerun the script asks for:
    /// widget values and query parameters stay as they are.
    fn rerun_keeping_widgets(&self) {
        let page_script_hash = self
            .pages
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .current_page_script_hash
            .clone();
        let context_info = self
            .context_info
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone();
        self.reruns.send(RerunRequest {
            page_script_hash,
            context_info,
            cause: RunCause::External,
            requested_at: Some(Instant::now()),
            ..Default::default()
        });
    }

    /// Answers a request the frontend makes outside script runs; those that
    /// take time are answered later, through the outbox.
    fn backend_operation(
        &self,
        request: BackendOperationRequest,
    ) -> Option<BackendOperationResponse> {
        use backend_operation_request::Payload;

        let request_id = request.request_id;
        let failed = |error_msg: String| BackendOperationResponse {
            request_id: request_id.clone(),
            error_msg,
            ..Default::default()
        };
        if request.session_id != *self.id {
            return Some(failed(
                "Invalid session ID for backend operation request".to_owned(),
            ));
        }
        let pending = || {
            Arc::clone(&self.pending_backend_operations)
                .try_acquire_owned()
                .ok()
        };
        let too_many = || failed("Too many requests are waiting for this session".to_owned());
        match request.payload {
            None => Some(failed("No payload specified in request".to_owned())),
            Some(Payload::DeferredFile(deferred)) => {
                let Some(pending) = pending() else {
                    return Some(too_many());
                };
                self.make_deferred_file(request_id, deferred.file_id, pending);
                None
            }
            Some(Payload::DataframeChunk(chunk)) => {
                let Some(pending) = pending() else {
                    return Some(too_many());
                };
                self.load_dataframe_chunk(request_id, chunk, pending);
                None
            }
            Some(Payload::InstallSkills(_)) => {
                let Some(pending) = pending() else {
                    return Some(too_many());
                };
                self.install_skills(request_id, pending);
                None
            }
            Some(Payload::DismissSkillsNudge(_)) => {
                let Some(pending) = pending() else {
                    return Some(too_many());
                };
                self.dismiss_skills_nudge(request_id, pending);
                None
            }
        }
    }

    /// The class of the browser's address, which the page's offer to
    /// install the skill for AI agents depends on.
    fn locality(&self) -> &'static str {
        locality(&self.client.lock().unwrap_or_else(PoisonError::into_inner))
    }

    /// The page's one-click install of the skill for AI agents, as
    /// Streamlit's `InstallSkillsHandler`: the runner installs it, and the
    /// browser learns where, or why not.
    fn install_skills(&self, request_id: String, pending: OwnedSemaphorePermit) {
        let runner = Arc::clone(&self.runner);
        let outbox = self.outbox.clone();
        let operations = Arc::clone(&self.backend_operations);
        let main_script_path = Arc::clone(&self.main_script_path);
        let locality = self.locality();
        tokio::spawn(async move {
            let _pending = pending;
            // Never closed: the permit comes.
            let _turn = operations.acquire_owned().await;
            let result = tokio::task::spawn_blocking(move || {
                runner.install_skills(&main_script_path, locality)
            })
            .await;
            let response = match result {
                Ok(Ok(detail)) => BackendOperationResponse {
                    request_id,
                    payload: Some(backend_operation_response::Payload::InstallSkills(
                        InstallSkillsResponsePayload {
                            detail,
                            fallback_reason: String::new(),
                        },
                    )),
                    ..Default::default()
                },
                Ok(Err((error_msg, error_reason))) => BackendOperationResponse {
                    request_id,
                    error_msg,
                    error_reason,
                    ..Default::default()
                },
                Err(_) => BackendOperationResponse {
                    request_id,
                    error_msg: "Failed to install skills.".to_owned(),
                    ..Default::default()
                },
            };
            let message = forward(forward_msg::Type::BackendOperationResponse(response));
            // The browser may be gone: then nobody waits for the answer.
            drop(outbox.send(Bytes::from(message.encode_to_vec())).await);
        });
    }

    /// The page's "Don't show again", as Streamlit's
    /// `DismissSkillsNudgeHandler`: the page no longer offers the skill.
    fn dismiss_skills_nudge(&self, request_id: String, pending: OwnedSemaphorePermit) {
        let runner = Arc::clone(&self.runner);
        let outbox = self.outbox.clone();
        let operations = Arc::clone(&self.backend_operations);
        let locality = self.locality();
        tokio::spawn(async move {
            let _pending = pending;
            // Never closed: the permit comes.
            let _turn = operations.acquire_owned().await;
            let result =
                tokio::task::spawn_blocking(move || runner.dismiss_skills_nudge(locality)).await;
            let response = match result {
                Ok(Ok(())) => BackendOperationResponse {
                    request_id,
                    payload: Some(backend_operation_response::Payload::DismissSkillsNudge(
                        DismissSkillsNudgeResponsePayload {},
                    )),
                    ..Default::default()
                },
                Ok(Err(error_msg)) => BackendOperationResponse {
                    request_id,
                    error_msg,
                    ..Default::default()
                },
                Err(_) => BackendOperationResponse {
                    request_id,
                    error_msg: "Failed to save your preference.".to_owned(),
                    ..Default::default()
                },
            };
            let message = forward(forward_msg::Type::BackendOperationResponse(response));
            // The browser may be gone: then nobody waits for the answer.
            drop(outbox.send(Bytes::from(message.encode_to_vec())).await);
        });
    }

    /// Makes the file of a download that a function gives, then sends the
    /// browser its URL.
    fn make_deferred_file(
        &self,
        request_id: String,
        file_id: String,
        pending: OwnedSemaphorePermit,
    ) {
        let runner = Arc::clone(&self.runner);
        let outbox = self.outbox.clone();
        let session_id = Arc::clone(&self.id);
        let operations = Arc::clone(&self.backend_operations);
        tokio::spawn(async move {
            let _pending = pending;
            // Never closed: the permit comes.
            let _turn = operations.acquire_owned().await;
            let result =
                tokio::task::spawn_blocking(move || runner.execute_deferred(&session_id, &file_id))
                    .await;
            let response = match result {
                Ok(Ok(url)) => BackendOperationResponse {
                    request_id,
                    payload: Some(backend_operation_response::Payload::DeferredFile(
                        DeferredFileResponsePayload { url },
                    )),
                    ..Default::default()
                },
                _ => BackendOperationResponse {
                    request_id,
                    error_msg: "Failed to generate file for download".to_owned(),
                    ..Default::default()
                },
            };
            let message = forward(forward_msg::Type::BackendOperationResponse(response));
            // The browser may be gone: then nobody waits for the file.
            drop(outbox.send(Bytes::from(message.encode_to_vec())).await);
        });
    }

    /// Reads the rows of a lazy dataframe the browser asks for, then sends
    /// them.
    fn load_dataframe_chunk(
        &self,
        request_id: String,
        chunk: DataframeChunkRequestPayload,
        pending: OwnedSemaphorePermit,
    ) {
        let runner = Arc::clone(&self.runner);
        let outbox = self.outbox.clone();
        let session_id = self.id.to_string();
        let operations = Arc::clone(&self.backend_operations);
        tokio::spawn(async move {
            let _pending = pending;
            // Never closed: the permit comes.
            let _turn = operations.acquire_owned().await;
            let source_id = chunk.source_id;
            let sort = chunk
                .sort
                .filter(|sort| !sort.column.is_empty())
                .map(|sort| {
                    let descending =
                        sort.direction == i32::from(sort_state::SortDirection::Descending);
                    (sort.column, descending)
                });
            let requested = source_id.clone();
            let result = tokio::task::spawn_blocking(move || {
                runner.load_dataframe_chunk(
                    &session_id,
                    &requested,
                    chunk.offset,
                    chunk.limit,
                    sort,
                )
            })
            .await;
            let response = match result {
                Ok(Ok((data, offset))) => BackendOperationResponse {
                    request_id,
                    payload: Some(backend_operation_response::Payload::DataframeChunk(
                        DataframeChunkResponsePayload {
                            source_id,
                            offset,
                            end_of_stream: false,
                            arrow_data: Some(ArrowData {
                                data: data.into(),
                                styler: None,
                            }),
                        },
                    )),
                    ..Default::default()
                },
                Ok(Err(error_msg)) => BackendOperationResponse {
                    request_id,
                    error_msg,
                    ..Default::default()
                },
                Err(_) => BackendOperationResponse {
                    request_id,
                    error_msg: "Failed to load dataframe chunk.".to_owned(),
                    ..Default::default()
                },
            };
            let message = forward(forward_msg::Type::BackendOperationResponse(response));
            // The browser may be gone: then nobody waits for the rows.
            drop(outbox.send(Bytes::from(message.encode_to_vec())).await);
        });
    }
}

/// The messages a [`LocalSession`] holds at most, which it reads as the
/// script sends them.
const LOCAL_OUTBOX_CAPACITY: usize = 64;
/// How often a [`LocalSession`] asks a run that ran out of time to stop,
/// and the reruns it asked for.
const LOCAL_STOP_TICK: Duration = Duration::from_millis(50);
/// How long a closing [`LocalSession`] waits for its runner to forget it.
const LOCAL_CLOSE_TIMEOUT: Duration = Duration::from_secs(5);

/// A session no browser sees, whose runs a test drives, as Streamlit's
/// `AppTest` runs scripts: a run's messages come back once it is over.
pub struct LocalSession {
    session: Option<Session>,
    messages: mpsc::Receiver<Bytes>,
    runtime: Option<tokio::runtime::Runtime>,
}

impl std::fmt::Debug for LocalSession {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LocalSession").finish_non_exhaustive()
    }
}

/// What a run of a [`LocalSession`] sent, as encoded `ForwardMsg`s, with the
/// reruns the script asked for; and whether it was still going when its time
/// ran out.
pub struct LocalRun {
    pub messages: Vec<Bytes>,
    pub timed_out: bool,
}

impl std::fmt::Debug for LocalRun {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LocalRun")
            .field("messages", &self.messages.len())
            .field("timed_out", &self.timed_out)
            .finish()
    }
}

impl LocalSession {
    /// Starts a session of the script at `main_script_path`, whose viewer is
    /// `user_info`, a JSON object.
    ///
    /// # Errors
    ///
    /// When the runtime that serves the session cannot start.
    pub fn start(
        main_script_path: impl Into<String>,
        runner: impl ScriptRunner,
        user_info: String,
    ) -> std::io::Result<Self> {
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_time()
            .build()?;
        let (outbox, messages) = mpsc::channel(LOCAL_OUTBOX_CAPACITY);
        let session = {
            let _entered = runtime.enter();
            Session::start(
                Arc::new(App::new(main_script_path)),
                Arc::new(runner),
                outbox,
            )
        };
        session.set_client(ClientContext {
            user_info,
            ..ClientContext::default()
        });
        Ok(Self {
            session: Some(session),
            messages,
            runtime: Some(runtime),
        })
    }

    /// The session's ID.
    pub fn session_id(&self) -> &str {
        self.session.as_ref().map_or("", |session| &**session.id())
    }

    /// Runs the script as a browser asks for it: with `widget_states` (`None`
    /// keeps the values as they are), the page's `query_string`, on the page
    /// `page_script_hash` names ("" for the main page); then the reruns the
    /// script asks for. With a `fragment_id`, only that fragment runs, as
    /// when a browser's widget inside it changes, unless the session no
    /// longer has it, when nothing runs. A run still going after `timeout`
    /// stops at its next command, as for a newer run.
    pub fn run(
        &mut self,
        widget_states: Option<Vec<WidgetState>>,
        query_string: String,
        page_script_hash: String,
        timeout: Duration,
        locale: Option<String>,
        fragment_id: Option<String>,
    ) -> LocalRun {
        let Self {
            session: Some(session),
            messages,
            runtime: Some(runtime),
        } = self
        else {
            return LocalRun {
                messages: Vec::new(),
                timed_out: false,
            };
        };
        // The language a simulated browser tells (AppTest's `locale`).
        let fragment_ids: Vec<String> = fragment_id.into_iter().collect();
        let request = RerunRequest {
            widget_states,
            query_string: Some(query_string),
            page_script_hash,
            from_browser: !fragment_ids.is_empty(),
            fragment_ids,
            context_info: locale.map(|locale| ContextInfo {
                locale: Some(locale),
                ..ContextInfo::default()
            }),
            cause: if session.started.swap(true, Ordering::Relaxed) {
                RunCause::Interaction
            } else {
                RunCause::Start
            },
            requested_at: Some(Instant::now()),
            ..RerunRequest::default()
        };
        let mut run = LocalRun {
            messages: Vec::new(),
            timed_out: false,
        };
        if !session.reruns.send(request) {
            return run;
        }
        let stop = Arc::clone(&session.stop);
        runtime.block_on(async {
            // A timeout past the clock's range waits the century it can count.
            let start = tokio::time::Instant::now();
            let deadline = start
                .checked_add(timeout)
                .or_else(|| start.checked_add(crate::session_checkpoint::CENTURY))
                .unwrap_or(start);
            // Whether the last run that started is over, rather than rerun.
            let mut over = false;
            loop {
                let received = if run.timed_out {
                    stop.interrupt_current();
                    let Ok(received) = tokio::time::timeout(LOCAL_STOP_TICK, messages.recv()).await
                    else {
                        continue;
                    };
                    received
                } else {
                    let Ok(received) = tokio::time::timeout_at(deadline, messages.recv()).await
                    else {
                        run.timed_out = true;
                        continue;
                    };
                    received
                };
                let Some(message) = received else {
                    break;
                };
                // Skip full protobuf decoding for Delta (0x2a) and NewSession
                // (0x22) messages: LocalSession only checks ScriptFinished and
                // SessionStatusChanged.
                let kind = if matches!(message.first(), Some(0x2a | 0x22)) {
                    None
                } else {
                    ForwardMsg::decode(&*message)
                        .ok()
                        .and_then(|decoded| decoded.r#type)
                };
                run.messages.push(message);
                match kind {
                    Some(forward_msg::Type::ScriptFinished(status)) => {
                        over = status
                            != i32::from(forward_msg::ScriptFinishedStatus::FinishedEarlyForRerun);
                    }
                    // The browser learns that the script stopped once it is over.
                    Some(forward_msg::Type::SessionStatusChanged(status))
                        if over && !status.script_is_running =>
                    {
                        break;
                    }
                    _ => {}
                }
            }
        });
        run
    }

    /// Ends the session, once its runner has forgotten it.
    pub fn close(mut self) {
        drop(self.session.take());
        if let Some(runtime) = &self.runtime {
            let messages = &mut self.messages;
            runtime.block_on(async {
                // The session's tasks are over once they dropped their outboxes.
                let drained = async { while messages.recv().await.is_some() {} };
                #[expect(
                    clippy::let_underscore_must_use,
                    reason = "the session closes after the deadline whether its tasks are over or not"
                )]
                let _: Result<_, tokio::time::error::Elapsed> =
                    tokio::time::timeout(LOCAL_CLOSE_TIMEOUT, drained).await;
            });
        }
    }
}

impl Drop for LocalSession {
    fn drop(&mut self) {
        drop(self.session.take());
        // Without waiting: the runner may wait for the thread dropping this.
        if let Some(runtime) = self.runtime.take() {
            runtime.shutdown_background();
        }
    }
}

/// The browser went away: the session has nothing left to do.
struct Disconnected;

/// Runs the script for one session, one run at a time.
struct Runs {
    /// The session's pages, which its runs report.
    pages: Arc<Mutex<SessionPages>>,
    id: Arc<str>,
    app: Arc<App>,
    runner: Arc<dyn ScriptRunner>,
    outbox: crate::session_output::Output,
    stop: Arc<Stop>,
    client: Arc<Mutex<Arc<ClientContext>>>,
    run_on_save: Arc<AtomicBool>,
    /// Whether the browser was last told that a script is running.
    running: Arc<AtomicBool>,
    /// The browser's reruns that a script took.
    delivery: Arc<Delivery>,
    /// The built-in texts a run gave for the browser, which the session's
    /// next message carries, if no message of the run did (Blitnoï extension).
    texts: PendingTexts,
    /// Dropped with the runs, which ends the session's watch of its sources.
    _watch_stop: oneshot::Sender<()>,
    /// Whether the session's uploads on disk outlive it.
    keep_files: Arc<AtomicBool>,
    /// What `bn.ext.sessions.evict()` asked.
    eviction: Arc<EvictionRequest>,
}

/// What ends a session once its runs are over, however they ended: a run
/// that panicked included, which would otherwise leave it in the tables,
/// counted among the live sessions, and its end in Python not run.
struct SessionEnd {
    id: Arc<str>,
    app: Arc<App>,
    runner: Arc<dyn ScriptRunner>,
    keep_files: Arc<AtomicBool>,
    eviction: Arc<EvictionRequest>,
    /// Told once the runner forgot the session.
    ended: oneshot::Sender<()>,
    /// Dropped last: whoever waits for the session's outboxes to close,
    /// as a test's session does, waits for its end in Python too.
    outbox: crate::session_output::Output,
}

impl SessionEnd {
    async fn finish(self) {
        SHARED_STATE_RERUNS
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .remove(&self.id);
        crate::snapshots::pages().remove(&self.id);
        crate::client_storage::client_storage().forget(&self.id);
        {
            let mut evictions = EVICTION_REQUESTS
                .lock()
                .unwrap_or_else(PoisonError::into_inner);
            if evictions
                .get(&self.id)
                .is_some_and(|request| Arc::ptr_eq(request, &self.eviction))
            {
                evictions.remove(&self.id);
            }
        }
        let runner = Arc::clone(&self.runner);
        let id = Arc::clone(&self.id);
        // Files on disk go with the session, but for one in the store,
        // whose files wait for it: off the runtime's threads.
        let keep_files = self.keep_files.load(Ordering::Relaxed);
        // A session that ends because the server stops says so to its
        // on_end functions (docs/specs/speci_issue_7688.md, FR-4).
        let reason = (*self.app.shutdown.0.requested.borrow()).then_some("shutdown");
        // The session ends whether its end in Python ran to its end or not.
        drop(
            tokio::task::spawn_blocking(move || {
                if !keep_files {
                    uploaded_files().remove_session_files(&id);
                }
                runner.end_session(&id, reason);
            })
            .await,
        );
        #[expect(
            clippy::let_underscore_must_use,
            reason = "nobody may wait for the end of the session"
        )]
        let _: Result<(), ()> = self.ended.send(());
        self.app.shutdown.0.sessions.fetch_sub(1, Ordering::Release);
        self.app.shutdown.sessions_changed(-1);
        self.app.shutdown.0.finished.notify_one();
        drop(self.outbox);
    }
}

/// What a session's watch of its sources needs.
struct SourceWatch {
    changes: broadcast::Receiver<SourceChange>,
    pending: Pending,
    signal: mpsc::WeakSender<()>,
    outbox: crate::session_output::Output,
    run_on_save: Arc<AtomicBool>,
    pages: Arc<Mutex<SessionPages>>,
    context_info: Arc<Mutex<Option<ContextInfo>>>,
    /// Resolves when the session's runs end.
    stopped: oneshot::Receiver<()>,
}

/// Reacts to changes to the sources until the session ends, as Streamlit's
/// sessions do: reruns the script when the browser asked to rerun on save,
/// else tells the browser, which offers to rerun. A change to another page's
/// script concerns only the sessions on that page.
async fn watch_sources(mut watch: SourceWatch) {
    loop {
        let change = tokio::select! {
            _ = &mut watch.stopped => return,
            change = watch.changes.recv() => match change {
                Ok(change) => change,
                // Changes were missed: some file changed, which may
                // concern any page.
                Err(broadcast::error::RecvError::Lagged(_)) => SourceChange {
                    page_script_hashes: None,
                },
                Err(broadcast::error::RecvError::Closed) => return,
            },
        };
        let current_page_script_hash = watch
            .pages
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .current_page_script_hash
            .clone();
        if let Some(hashes) = &change.page_script_hashes
            && !hashes.contains(&current_page_script_hash)
        {
            continue;
        }
        if watch.run_on_save.load(Ordering::Relaxed) {
            // As a rerun the script asks for, which keeps widget values.
            let context_info = watch
                .context_info
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .clone();
            let Some(signal) = watch.signal.upgrade() else {
                return;
            };
            queue_rerun(
                &watch.pending,
                &signal,
                RerunRequest {
                    page_script_hash: current_page_script_hash,
                    context_info,
                    cause: RunCause::FileChange,
                    requested_at: Some(Instant::now()),
                    ..Default::default()
                },
            );
        } else {
            let message = forward(forward_msg::Type::SessionEvent(SessionEvent {
                r#type: Some(session_event::Type::ScriptChangedOnDisk(true)),
            }));
            if watch
                .outbox
                .send(Bytes::from(message.encode_to_vec()))
                .await
                .is_err()
            {
                return;
            }
        }
    }
}

impl Runs {
    fn run_on_save(&self) -> bool {
        self.run_on_save.load(Ordering::Relaxed)
    }

    /// The browser's rerun numbered `serial` is a script's, or dropped: the
    /// session protocol may send the next one.
    fn hand(&self, serial: u64) {
        if serial == 0 {
            return;
        }
        self.delivery.hand(serial);
        if let Some(replica) = self.outbox.replica() {
            replica.changed.notify_waiters();
        }
    }

    async fn serve(self, requests: RerunInbox, ended: oneshot::Sender<()>) {
        let end = SessionEnd {
            id: Arc::clone(&self.id),
            app: Arc::clone(&self.app),
            runner: Arc::clone(&self.runner),
            keep_files: Arc::clone(&self.keep_files),
            eviction: Arc::clone(&self.eviction),
            ended,
            outbox: self.outbox.clone(),
        };
        // On a task of their own: one that panics ends there, and the
        // session still ends below.
        drop(tokio::spawn(self.serve_runs(requests)).await);
        end.finish().await;
    }

    async fn serve_runs(self, mut requests: RerunInbox) {
        // Whether the browser was last told that a script is running.
        let mut running = false;
        let mut next = None;
        loop {
            if *self.app.shutdown.0.requested.borrow() {
                break;
            }
            // Reruns requested in the meantime collapsed into one as they
            // came.
            let request = if let Some(request) = next.take() {
                request
            } else {
                tokio::select! {
                    () = self.app.shutdown.requested() => break,
                    request = requests.recv() => match request {
                        Some(request) => request,
                        None => break,
                    },
                }
            };
            match self.run(request, &mut requests, &mut running).await {
                Ok(following) => next = following,
                Err(Disconnected) => break,
            }
        }
    }

    /// Runs the script once. Returns the request for the run that must
    /// follow, if any: one the browser sent meanwhile, or the script's own.
    #[expect(
        clippy::too_many_lines,
        reason = "the steps of a run, in the order Streamlit takes them"
    )]
    async fn run(
        &self,
        request: RerunRequest,
        requests: &mut RerunInbox,
        running: &mut bool,
    ) -> Result<Option<RerunRequest>, Disconnected> {
        // Why the run happens, and since when the viewer waits for it
        // (docs/specs/speci_issue_9159.md, FR-3).
        let cause = request.cause;
        let requested_at = request.requested_at.unwrap_or_else(Instant::now);
        let serial = request.serial;
        // A fragment run runs the fragments the runner still has, outer
        // ones first.
        let fragment_ids = if request.fragment_ids.is_empty() {
            Vec::new()
        } else {
            let runner = Arc::clone(&self.runner);
            let session_id = Arc::clone(&self.id);
            let (fragment_ids, from_browser) = (request.fragment_ids, request.from_browser);
            let plan = tokio::task::spawn_blocking(move || {
                runner.plan_fragment_run(&session_id, &fragment_ids, from_browser)
            })
            .await;
            let Ok(Some(planned)) = plan else {
                // As in Streamlit, the request is dropped.
                self.hand(serial);
                return Ok(None);
            };
            planned
        };
        // The run starts on the page the browser asked for by hash, else on
        // the main page, which st.navigation may leave for another.
        let page_script_hash = if request.page_script_hash.is_empty() {
            self.app.main_script_hash.clone()
        } else {
            request.page_script_hash.clone()
        };
        self.pages
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .current_page_script_hash
            .clone_from(&page_script_hash);
        let skills_nudge = self.skills_nudge().await;
        // The run's identity travels in the metadata of its start and of its
        // finish, as Streamlit 1.67 sends it (#17825).
        let identity = blitnoi_proto::RunIdentity {
            script_run_id: Uuid::new_v4().to_string(),
            fragment_ids: fragment_ids.clone(),
        };
        let new_session = with_run(
            forward(forward_msg::Type::NewSession(self.new_session(
                &page_script_hash,
                &request.page_name,
                skills_nudge,
            ))),
            &identity,
        );
        crate::snapshots::pages().start_run(&self.id, !fragment_ids.is_empty());
        self.send(new_session).await?;
        if !*running {
            self.send(status_changed(true, self.run_on_save())).await?;
            *running = true;
            self.running.store(true, Ordering::Relaxed);
        }

        let control = Arc::new(RunControl::default());
        self.stop.set_current(Some(Arc::clone(&control)));
        if self.stop.is_gone() {
            // The browser is away: the run stops before the script's body.
            control.interrupt();
        }
        let mut newer: Option<RerunRequest> = None;
        let mut interrupted = false;
        let mut ownership_ticks = tokio::time::interval(Duration::from_secs(1));
        let queued_at = Instant::now();
        // Whether the session may still send requests: once it is dropped,
        // its inbox answers at once, and is not asked again.
        let mut inbox_open = true;
        // The run waits for its turn; the browser may move on meanwhile.
        let slot = {
            let turn = self.app.run_slots.acquire();
            tokio::pin!(turn);
            loop {
                if control.is_interrupted() {
                    // The browser went away: the run stops before the
                    // script's body, without waiting its turn.
                    break None;
                }
                tokio::select! {
                    slot = &mut turn => break slot,
                    _ = ownership_ticks.tick(), if self.outbox.replica().is_some() => {
                        if self.outbox.replica().is_some_and(|replica| !replica.owner_active()) {
                            self.stop.set_current(None);
                            return Err(Disconnected);
                        }
                    }
                    () = self.app.shutdown.requested() => {
                        self.stop.set_current(None);
                        return Err(Disconnected);
                    }
                    () = self.stop.wake.notified() => {
                        if self.stop.is_gone() {
                            control.interrupt();
                        }
                    }
                    incoming = requests.recv(), if inbox_open => {
                        // The session was dropped: it expired or ended, and
                        // the run stops as for a browser gone.
                        let Some(incoming) = incoming else {
                            inbox_open = false;
                            self.stop.browser_gone();
                            control.interrupt();
                            continue;
                        };
                        let preempts = incoming.preempts();
                        newer = Some(match newer.take() {
                            Some(pending) => pending.coalesce(incoming),
                            None => incoming,
                        });
                        if preempts {
                            // As a newer request replaces a run that has not
                            // started in Streamlit: this one is not reported,
                            // and what it brought, a click among it, goes
                            // with the newer one.
                            self.stop.set_current(None);
                            let waiting = RerunRequest { fragment_ids, ..request };
                            return Ok(newer.map(|newer| waiting.coalesce(newer)));
                        }
                    }
                }
            }
            // Drop an interrupted acquisition before the runner unwinds, so
            // it neither reports overload nor holds a subsequently assigned slot.
        };
        let run = ScriptRun::new(
            self.outbox.clone(),
            Arc::clone(&self.id),
            self.app.main_script_hash.clone(),
            request.widget_states,
            request.query_string,
            Arc::clone(&control),
            fragment_ids.clone(),
        )
        .with_page(
            page_script_hash,
            request.page_script_hash,
            request.page_name,
            Arc::clone(&self.pages),
        )
        .with_client(Arc::clone(&self.client), request.context_info.clone())
        .with_texts(Arc::clone(&self.texts))
        .with_replay_trigger_states(request.replay_trigger_states.clone())
        .with_history_navigation(request.is_history_navigation);
        // The script takes the request from here on: superseded, it still
        // calls the callbacks of the events it brought.
        self.hand(serial);
        let admitted_at = Instant::now();
        // The run counts as activity until it ends (FR-14).
        let _executing = self.app.activity.run_started();
        let kind = if fragment_ids.is_empty() {
            RunKind::Script
        } else {
            RunKind::Fragment
        };
        // Only a run that waited in the scheduler's line waited for its turn.
        let waited = slot.as_ref().is_some_and(|slot| slot.waited());
        let executing = self.app.observer().map(|observer| {
            observer.start_run(
                kind,
                if waited {
                    admitted_at.saturating_duration_since(queued_at)
                } else {
                    Duration::ZERO
                },
            )
        });
        let run = run.with_observation(
            cause,
            requested_at,
            waited.then_some(queued_at),
            admitted_at,
        );
        let runner = Arc::clone(&self.runner);
        // The dedicated script thread can dispatch interrupt work to the
        // runtime's blocking pool without ever blocking its reactor on Python.
        let runtime = tokio::runtime::Handle::current();
        let replica = self.outbox.replica().cloned();
        // Infrastructure failures still end the run in the browser.
        let script = self.app.script_threads.run(move || {
            let _runtime = runtime.enter();
            // Admission can precede an arbitrarily long scheduler/thread wait.
            // Check ownership at execution, before invoking any Python callback.
            if replica
                .as_ref()
                .is_some_and(|replica| !replica.owner_active())
            {
                return;
            }
            if let Some(slot) = &slot {
                slot.enter();
            }
            runner.run(run);
            // The next run may go.
            drop(slot);
        });
        tokio::pin!(script);
        let mut shutting_down = false;
        let result = loop {
            tokio::select! {
                result = &mut script => break result,
                _ = ownership_ticks.tick(), if self.outbox.replica().is_some() => {
                    if self.outbox.replica().is_some_and(|current| !current.owner_active()) {
                        control.interrupt();
                    }
                }
                () = self.app.shutdown.requested(), if !shutting_down => {
                    shutting_down = true;
                    self.stop.browser_gone();
                    control.interrupt();
                }
                () = self.stop.wake.notified() => {
                    if self.stop.is_gone() {
                        control.interrupt();
                    }
                }
                incoming = requests.recv(), if inbox_open => {
                    // The session was dropped: it expired or ended. A
                    // replicated session lets its run go on while the
                    // browser is away (`disconnected`), but not past the
                    // session: a script that never ends would hold its
                    // thread and its state for the life of the process.
                    let Some(incoming) = incoming else {
                        inbox_open = false;
                        self.stop.browser_gone();
                        control.interrupt();
                        continue;
                    };
                    // The browser moved on: the script stops at its next
                    // command, unless the incoming waits for it to end.
                    if incoming.preempts() {
                        control.supersede();
                        interrupted = true;
                    }
                    newer = Some(match newer.take() {
                        Some(pending) => pending.coalesce(incoming),
                        None => incoming,
                    });
                }
            }
        };
        self.stop.set_current(None);
        let outcome = control.take_outcome();
        if let Some(current) = self.outbox.replica() {
            let mut state = current.lock();
            if state.recovering
                && (result.is_err()
                    || control.has_compile_error()
                    || outcome.as_ref().is_some_and(|(status, _)| {
                        matches!(status, RunStatus::Error | RunStatus::CompileError)
                    }))
            {
                state.fault = Some(blitnoi_delta::Error::RecoveryFailed);
                drop(state);
                current.changed.notify_waiters();
            }
        }
        if let Some(observer) = self.app.observer() {
            let status = if shutting_down {
                RunStatus::Stopped
            } else if interrupted || control.requested_rerun().is_some() {
                RunStatus::Rerun
            } else if result.is_err() || control.has_compile_error() {
                RunStatus::CompileError
            } else {
                outcome
                    .as_ref()
                    .map_or(RunStatus::Success, |(status, _)| *status)
            };
            let page = outcome.as_ref().map_or("/", |(_, page)| page.as_str());
            observer.end_run(page, kind, cause, status, requested_at.elapsed());
        }
        drop(executing);
        if shutting_down {
            return Err(Disconnected);
        }
        if interrupted {
            // As in Streamlit, the stopped run is not reported: the next one
            // starts right away, and the browser still sees a running script.
            return Ok(newer);
        }

        if let Some(exception) = control.take_compile_error().or_else(|| {
            result.err().map(|error| blitnoi_proto::Exception {
                r#type: "ScriptRunnerError".to_owned(),
                message: error.to_string(),
                is_streamlit_exception: true,
                ..Default::default()
            })
        }) {
            // Use the failed-run dialog for compilation and infrastructure
            // errors: neither should leave a spinner or publish a snapshot.
            let status = forward_msg::ScriptFinishedStatus::FinishedWithCompileError;
            let finished = with_run(
                forward(forward_msg::Type::ScriptFinished(status.into())),
                &identity,
            );
            self.send(finished).await?;
            let event = forward(forward_msg::Type::SessionEvent(SessionEvent {
                r#type: Some(session_event::Type::ScriptCompilationException(exception)),
            }));
            self.send(event).await?;
            crate::snapshots::pages().finish_run(&self.id, false);
            self.send(status_changed(false, self.run_on_save())).await?;
            *running = false;
            self.running.store(false, Ordering::Relaxed);
            return Ok(newer);
        }
        let rerun = control.requested_rerun();
        let status = if rerun.is_some() {
            forward_msg::ScriptFinishedStatus::FinishedEarlyForRerun
        } else if !fragment_ids.is_empty() {
            forward_msg::ScriptFinishedStatus::FinishedFragmentRunSuccessfully
        } else {
            forward_msg::ScriptFinishedStatus::FinishedSuccessfully
        };
        let finished = with_run(
            forward(forward_msg::Type::ScriptFinished(status.into())),
            &identity,
        );
        self.send(finished).await?;
        let pages = crate::snapshots::pages();
        let widgets = if rerun.is_none() && pages.is_recording(&self.id) {
            self.outbox
                .replica()
                .map(|current| current.lock().tree.widget_states().encode_to_vec().into())
                .unwrap_or_default()
        } else {
            Bytes::new()
        };
        pages.finish_run_with_widgets(&self.id, rerun.is_none(), widgets);
        // Streamlit stops tagging messages once script_finished is queued.
        self.send(status_changed(false, self.run_on_save())).await?;
        *running = false;
        self.running.store(false, Ordering::Relaxed);
        // The run asked that the session go to the store: now that it is
        // over, its connection lets it go (docs/specs/speci_issue_6602.md).
        if self.eviction.requested.swap(false, Ordering::Relaxed) {
            self.eviction.due.notify_one();
        }
        // The script's rerun, and what the browser asked for meanwhile.
        let following = rerun.map(|rerun| RerunRequest {
            fragment_ids: rerun.fragment_ids,
            fragment_scoped: rerun.fragment_scoped,
            // As in Streamlit, the script's rerun stays on the session's
            // page, unless st.switch_page asked for another.
            page_script_hash: rerun.page_script_hash.unwrap_or_else(|| {
                self.pages
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner)
                    .current_page_script_hash
                    .clone()
            }),
            // As in Streamlit, st.rerun() keeps what the browser told of
            // itself.
            context_info: request.context_info,
            widget_states: rerun.widget_states,
            // The events of the interaction a rerun replays, if any.
            replay_trigger_states: rerun.replay_trigger_states,
            cause: RunCause::Rerun,
            requested_at: Some(Instant::now()),
            ..Default::default()
        });
        Ok(match (following, newer) {
            (Some(following), Some(newer)) => Some(following.coalesce(newer)),
            (following, newer) => following.or(newer),
        })
    }

    async fn send(&self, mut message: ForwardMsg) -> Result<(), Disconnected> {
        if let Some(texts) = take_texts(&self.texts) {
            message.blitnoi_texts = Some(texts);
        }
        let pages = crate::snapshots::pages();
        // The operations on browser storage the runs issued (Blitnoï
        // extension, docs/specs/speci_issue_5105.md, FR-5). A snapshot of
        // the page keeps the message without them: an exported page writes
        // nothing in the browser (FR-12).
        let encoded = if let Some(operations) =
            crate::client_storage::client_storage().take_outgoing(&self.id)
        {
            if pages.is_recording(&self.id) {
                pages.record(&self.id, &Bytes::from(message.encode_to_vec()));
            }
            message.blitnoi_client_storage = Some(operations);
            Bytes::from(message.encode_to_vec())
        } else {
            let encoded = Bytes::from(message.encode_to_vec());
            pages.record(&self.id, &encoded);
            encoded
        };
        // A full outbox waits for its browser, but not past the server's
        // stop: a session parked with its outbox full has no browser to
        // read it, and its end must still run. A message that has room goes
        // first, so the last ones of a run stopped by the shutdown still go.
        let sent = tokio::select! {
            biased;
            sent = self.outbox.send(encoded) => sent.is_ok(),
            () = self.app.shutdown.requested() => false,
        };
        if sent { Ok(()) } else { Err(Disconnected) }
    }

    /// The pages browsers get with a run: those `st.navigation` registered
    /// in an earlier run, or else the main page, named after the page the
    /// browser asked for, as Streamlit's pages manager lists them.
    fn app_pages(&self, page_name: &str) -> Vec<AppPage> {
        let pages = self.pages.lock().unwrap_or_else(PoisonError::into_inner);
        pages.pages.clone().unwrap_or_else(|| {
            vec![AppPage {
                page_script_hash: self.app.main_script_hash.clone(),
                page_name: page_name.replace('_', " "),
                url_pathname: page_name.to_owned(),
                ..Default::default()
            }]
        })
    }

    /// Whether the page offers to install the skill for AI agents, and why
    /// it does not when the reason tells something, as Streamlit's
    /// `_compute_skills_nudge_state`: only to a browser on the server's
    /// machine. Asked of the runner at each run, as Streamlit does, unless
    /// it said the server never offers it; and for a browser on the
    /// server's machine alone, so the reason another gets is empty.
    async fn skills_nudge(&self) -> (bool, String) {
        if self.app.skills_nudge_off.load(Ordering::Relaxed)
            || locality(&self.client.lock().unwrap_or_else(PoisonError::into_inner)) != "loopback"
        {
            return (false, String::new());
        }
        let runner = Arc::clone(&self.runner);
        let main_script_path = self.app.main_script_path.clone();
        let reason = tokio::task::spawn_blocking(move || runner.skills_nudge(&main_script_path))
            .await
            .unwrap_or_else(|_| "check_failed".to_owned());
        match reason.as_str() {
            "" => (true, reason),
            "hello" | "headless" | "welcome_hidden" | "unsupported" => {
                self.app.skills_nudge_off.store(true, Ordering::Relaxed);
                (false, String::new())
            }
            // What tells something of the offer's reach, as in Streamlit.
            "conflict" | "check_failed" | "check_unreadable" => (false, reason),
            _ => (false, String::new()),
        }
    }

    fn new_session(
        &self,
        page_script_hash: &str,
        page_name: &str,
        (recommend_skills_install, skills_nudge_suppressed_reason): (bool, String),
    ) -> NewSession {
        static HAS_DISPLAY: LazyLock<bool> = LazyLock::new(|| {
            env::var_os("DISPLAY").is_some() || env::var_os("WAYLAND_DISPLAY").is_some()
        });
        let app = &self.app;
        NewSession {
            initialize: Some(Initialize {
                user_info: Some(UserInfo::default()),
                environment_info: Some(EnvironmentInfo {
                    streamlit_version: STREAMLIT_VERSION.to_owned(),
                    python_version: String::new(),
                    server_os: env::consts::OS.to_owned(),
                    has_display: *HAS_DISPLAY,
                    // What the page shows as the version (policy, P-4).
                    blitnoi_version: Some(env!("CARGO_PKG_VERSION").to_owned()),
                }),
                session_status: Some(SessionStatus {
                    run_on_save: self.run_on_save(),
                    script_is_running: true,
                }),
                session_id: self.id.to_string(),
                recommend_skills_install,
                skills_nudge_suppressed_reason,
                ..Default::default()
            }),
            name: app.name.clone(),
            main_script_path: app.main_script_path.clone(),
            config: Some(client_config()),
            custom_theme: CUSTOM_THEME
                .read()
                .unwrap_or_else(PoisonError::into_inner)
                .clone(),
            app_pages: self.app_pages(page_name),
            page_script_hash: page_script_hash.to_owned(),
            main_script_hash: app.main_script_hash.clone(),
        }
    }
}

/// The class of the browser's address, as Streamlit's
/// `connection_locality`: `"loopback"` for the server's machine,
/// `"private"` for a private network, `"other"` beyond, `"unknown"` without
/// one.
fn locality(client: &ClientContext) -> &'static str {
    use std::net::IpAddr;

    let Some(ip) = client
        .remote_ip
        .as_deref()
        .and_then(|ip| ip.parse::<IpAddr>().ok())
    else {
        return "unknown";
    };
    let private = match ip.to_canonical() {
        ip if ip.is_loopback() => return "loopback",
        IpAddr::V4(ip) => ip.is_private() || ip.is_link_local(),
        IpAddr::V6(ip) => ip.is_unique_local() || ip.is_unicast_link_local(),
    };
    if private { "private" } else { "other" }
}

fn forward(r#type: forward_msg::Type) -> ForwardMsg {
    ForwardMsg {
        r#type: Some(r#type),
        ..Default::default()
    }
}

/// `message`, naming the run it starts or ends in its metadata.
fn with_run(mut message: ForwardMsg, identity: &blitnoi_proto::RunIdentity) -> ForwardMsg {
    message.metadata.get_or_insert_default().run = Some(identity.clone());
    message
}

fn status_changed(script_is_running: bool, run_on_save: bool) -> ForwardMsg {
    forward(forward_msg::Type::SessionStatusChanged(SessionStatus {
        run_on_save,
        script_is_running,
    }))
}

/// Where the browser uploads each file it names, as Streamlit's uploaded
/// file manager names them; too many files at once get an error instead.
/// The session takes uploads under these IDs alone.
fn file_urls(session_id: &str, request: FileUrLsRequest) -> FileUrLsResponse {
    if request.file_names.len() > MAX_FILE_URLS {
        return FileUrLsResponse {
            response_id: request.request_id,
            file_urls: Vec::new(),
            error_msg: format!("At most {MAX_FILE_URLS} files can be uploaded at once."),
        };
    }
    let file_urls = request
        .file_names
        .iter()
        .map(|_| {
            let file_id = Uuid::new_v4().to_string();
            let url = format!("{UPLOAD_ENDPOINT}/{session_id}/{file_id}");
            FileUrLs {
                file_id,
                upload_url: url.clone(),
                delete_url: url,
            }
        })
        .collect::<Vec<_>>();
    uploaded_files().issue(
        session_id,
        file_urls.iter().map(|urls| urls.file_id.clone()),
    );
    FileUrLsResponse {
        response_id: request.request_id,
        file_urls,
        error_msg: String::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `idle_for` counts from the start, and again from the last session's
    /// end (`docs/specs/speci_issue_7688.md`, FR-6).
    #[tokio::test(start_paused = true)]
    async fn a_server_is_idle_once_it_has_had_no_session_for_a_while() {
        let idle = Duration::from_secs(10);
        let shutdown = AppShutdown::default();
        let waited = tokio::time::timeout(Duration::from_secs(11), shutdown.idle_for(idle)).await;
        assert!(waited.is_ok(), "no session at all: idle after 10 s");

        let busy = AppShutdown::default();
        busy.sessions_changed(1);
        let kept_up = tokio::time::timeout(Duration::from_secs(60), busy.idle_for(idle)).await;
        assert!(kept_up.is_err(), "a session keeps the server up");

        let leaving = AppShutdown::default();
        leaving.sessions_changed(1);
        let timer = tokio::spawn({
            let leaving = leaving.clone();
            async move {
                let started = tokio::time::Instant::now();
                leaving.idle_for(idle).await;
                started.elapsed()
            }
        });
        tokio::time::sleep(Duration::from_secs(30)).await;
        leaving.sessions_changed(-1);
        tokio::time::sleep(Duration::from_secs(3)).await;
        leaving.sessions_changed(1);
        tokio::time::sleep(Duration::from_secs(30)).await;
        leaving.sessions_changed(-1);
        let elapsed = timer.await.expect("the timer task");
        assert_eq!(elapsed, Duration::from_secs(73), "10 s after the last end");
    }

    #[test]
    #[ignore = "microbenchmark; run in release mode with --ignored --nocapture"]
    fn benchmark_user_event_accounting() {
        use std::hint::black_box;

        println!("past viewers | median per reconnect/disconnect pair (5 × 1,000 pairs)");
        for viewers in [1, 1_000, 10_000] {
            let app = App::new("app.py").with_http_options(HttpOptions {
                metrics_user_attributes: vec!["email".to_owned()],
                ..Default::default()
            });
            let session_id: Arc<str> = "session".into();
            for viewer in 0..viewers {
                let info = format!(r#"{{"email":"user-{viewer:05}@example.test"}}"#);
                app.record_connect(&session_id, false, &info);
                app.record_disconnect(&session_id);
            }
            let info = format!(r#"{{"email":"user-{:05}@example.test"}}"#, viewers - 1);
            let pair = || {
                app.record_connect(&session_id, true, black_box(&info));
                app.record_disconnect(&session_id);
            };
            for _ in 0..100 {
                pair();
            }
            let mut samples = Vec::new();
            for _ in 0..5 {
                let started = Instant::now();
                for _ in 0..1_000 {
                    pair();
                }
                samples.push(started.elapsed() / 1_000);
            }
            samples.sort_unstable();
            println!("{viewers:>12} | {:?}", samples[2]);
            let counts = app.session_event_counts(true);
            assert_eq!(counts.user_events.len(), viewers);
            assert_eq!(counts.reconnects, 5_100);
            assert_eq!(counts.disconnects, u64::try_from(viewers).unwrap() + 5_100);
        }
    }

    #[tokio::test]
    async fn shutdown_interrupts_running_sessions_and_finalizes_idle_ones() {
        use super::*;
        struct Closing {
            started: mpsc::UnboundedSender<()>,
            closed: mpsc::UnboundedSender<String>,
        }
        impl ScriptRunner for Closing {
            fn run(&self, run: ScriptRun) {
                self.started.send(()).unwrap();
                while !run.interrupted() {
                    std::thread::sleep(Duration::from_millis(1));
                }
            }
            fn end_session(&self, id: &str, _reason: Option<&str>) {
                self.closed.send(id.to_owned()).unwrap();
            }
        }
        let app = Arc::new(App::new("app.py").with_max_concurrent_runs(1));
        let shutdown = app.shutdown_handle();
        let (started, mut starts) = mpsc::unbounded_channel();
        let (closed, mut closings) = mpsc::unbounded_channel();
        let runner: Arc<dyn ScriptRunner> = Arc::new(Closing { started, closed });
        let (outbox, _messages) = mpsc::channel(32);
        let idle = Session::start(Arc::clone(&app), Arc::clone(&runner), outbox.clone());
        let busy = Session::start(Arc::clone(&app), Arc::clone(&runner), outbox.clone());
        let queued = Session::start(app, runner, outbox);
        busy.reruns.send(RerunRequest::default());
        tokio::time::timeout(Duration::from_secs(2), starts.recv())
            .await
            .unwrap();
        queued.reruns.send(RerunRequest::default());
        tokio::task::yield_now().await;
        tokio::time::timeout(Duration::from_secs(1), shutdown.shutdown())
            .await
            .unwrap();
        let ids = [
            closings.recv().await.unwrap(),
            closings.recv().await.unwrap(),
            closings.recv().await.unwrap(),
        ];
        assert!(ids.contains(&idle.id.to_string()));
        assert!(ids.contains(&busy.id.to_string()));
        assert!(ids.contains(&queued.id.to_string()));
    }

    #[tokio::test]
    async fn shutdown_ends_a_session_whose_outbox_nobody_reads() {
        use super::*;
        // A parked session's outbox: its browser is gone, nobody drains it.
        struct Ending(mpsc::UnboundedSender<Option<String>>);
        impl ScriptRunner for Ending {
            fn run(&self, _: ScriptRun) {}
            fn end_session(&self, _: &str, reason: Option<&str>) {
                self.0.send(reason.map(str::to_owned)).unwrap();
            }
        }
        let app = Arc::new(App::new("app.py"));
        let shutdown = app.shutdown_handle();
        let (ended, mut ends) = mpsc::unbounded_channel();
        let (outbox, _unread) = mpsc::channel(1);
        let session = Session::start(app, Arc::new(Ending(ended)), outbox);
        session.reruns.send(RerunRequest::default());
        // The run's first message fills the outbox; the next one waits.
        tokio::time::sleep(Duration::from_millis(50)).await;

        tokio::time::timeout(Duration::from_secs(2), shutdown.shutdown())
            .await
            .unwrap();

        let reason = tokio::time::timeout(Duration::from_millis(100), ends.recv())
            .await
            .expect("the session's end ran within the shutdown");
        assert_eq!(reason.unwrap().as_deref(), Some("shutdown"));
        drop(session);
    }

    #[test]
    fn a_burst_of_connections_stays_within_max_sessions() {
        let app = Arc::new(App::new("app.py").with_overload(None, 2));
        // Admitted, their sessions not connected yet.
        let first = app.admit().expect("room for one");
        let second = app.admit().expect("room for two");
        assert!(app.admit().is_none(), "the places are taken");
        assert!(app.overloaded());
        // A connection that fails gives its place back.
        drop(second);
        let third = app.admit().expect("the place given back");
        assert!(app.admit().is_none());
        drop((first, third));
        assert!(!app.overloaded());
        assert!(app.admit().is_some());
    }

    #[tokio::test]
    async fn an_app_whose_runs_wait_too_long_is_overloaded() {
        let app = App::new("app.py")
            .with_max_concurrent_runs(1)
            .with_overload(Some(Duration::from_millis(20)), 0);
        let _running = app.run_slots.acquire().await.unwrap();
        assert!(!app.overloaded(), "no run waits yet");

        let app = Arc::new(app);
        let waiting = tokio::spawn({
            let app = Arc::clone(&app);
            async move { app.run_slots.acquire().await }
        });
        tokio::time::sleep(Duration::from_millis(50)).await;

        assert!(app.overloaded());
        assert!(app.turns_sessions_away());
        waiting.abort();
        assert!(matches!(waiting.await, Err(error) if error.is_cancelled()));
        assert!(!app.overloaded(), "the only waiting run was cancelled");
    }

    #[test]
    fn an_app_without_limits_turns_no_session_away() {
        let app = App::new("app.py");
        assert!(!app.turns_sessions_away());
        assert!(!app.overloaded());
    }

    #[test]
    fn too_many_upload_urls_get_an_error() {
        let request = |count| FileUrLsRequest {
            request_id: "request".to_owned(),
            file_names: vec![String::new(); count],
            ..Default::default()
        };
        let response = file_urls("session", request(2));
        assert_eq!(response.response_id, "request");
        assert_eq!(response.file_urls.len(), 2);
        assert_eq!(response.error_msg, "");
        assert!(response.file_urls[0].upload_url.contains("/session/"));
        let refused = file_urls("session", request(MAX_FILE_URLS + 1));
        assert_eq!(refused.response_id, "request");
        assert_eq!(refused.file_urls, Vec::<FileUrLs>::new());
        assert_ne!(refused.error_msg, "");
    }

    #[test]
    fn viewers_are_known_by_their_email() {
        let identity = r#"{"email": "ada@example.com", "is_logged_in": true}"#;
        assert_eq!(viewer_email(identity).as_deref(), Some("ada@example.com"));
        assert_eq!(viewer_email(""), None);
        assert_eq!(viewer_email(r#"{"name": "Ada"}"#), None);
    }

    #[tokio::test]
    async fn shared_state_reruns_keep_their_interval() {
        let pending: Pending = Arc::default();
        let (signal, _signals) = mpsc::channel(1);
        let reruns = Arc::new(SharedStateReruns {
            pending: Arc::clone(&pending),
            signal: signal.downgrade(),
            pages: Arc::default(),
            context_info: Arc::default(),
            stop: Arc::default(),
            client: Arc::default(),
            runtime: tokio::runtime::Handle::try_current().ok(),
            limit: Mutex::default(),
        });
        let interval = Duration::from_millis(100);
        let take = || pending.lock().unwrap().take();

        reruns.request(RerunTarget::Fragments(["a".to_owned()].into()), interval);
        let first = take().expect("the first rerun goes at once");
        assert_eq!(first.fragment_ids, vec!["a".to_owned()]);
        assert!(first.fragment_scoped);

        reruns.request(RerunTarget::Fragments(["b".to_owned()].into()), interval);
        reruns.request(RerunTarget::Page, interval);
        assert!(take().is_none());
        tokio::time::sleep(Duration::from_millis(200)).await;
        let merged = take().expect("the others wait for the interval");
        assert_eq!(merged.fragment_ids, Vec::<String>::new());
        drop(signal);
    }
    use blitnoi_proto::{ClientState, Element, WidgetStates};
    use forward_msg::Type;
    use widget_state::Value;

    fn start(runner: impl ScriptRunner) -> (Session, mpsc::Receiver<Bytes>) {
        let (outbox, messages) = mpsc::channel(64);
        let app = Arc::new(App::new("/apps/my_app.py"));
        (Session::start(app, Arc::new(runner), outbox), messages)
    }

    fn no_output(_: ScriptRun) {}

    #[tokio::test(flavor = "multi_thread")]
    async fn a_session_holds_a_bounded_number_of_backend_operations() {
        use blitnoi_proto::DeferredFileRequestPayload;

        /// Makes no file until it is let go.
        struct Stuck(Arc<(Mutex<bool>, std::sync::Condvar)>);
        impl ScriptRunner for Stuck {
            fn run(&self, _: ScriptRun) {}
            #[expect(
                clippy::significant_drop_tightening,
                reason = "the wait takes the guard"
            )]
            #[expect(
                clippy::unwrap_in_result,
                reason = "a test: a poisoned lock is the report"
            )]
            fn execute_deferred(&self, _: &str, _: &str) -> Result<String, String> {
                let (released, wake) = &*self.0;
                let mut released = released.lock().unwrap();
                while !*released {
                    released = wake.wait(released).unwrap();
                }
                Err("released".to_owned())
            }
        }

        let gate = Arc::new((Mutex::new(false), std::sync::Condvar::new()));
        let (session, _messages) = start(Stuck(Arc::clone(&gate)));
        let request = |id: usize| BackMsg {
            r#type: Some(back_msg::Type::BackendOperationRequest(
                BackendOperationRequest {
                    request_id: id.to_string(),
                    session_id: session.id().to_string(),
                    payload: Some(backend_operation_request::Payload::DeferredFile(
                        DeferredFileRequestPayload {
                            file_id: "f".to_owned(),
                        },
                    )),
                },
            )),
            ..Default::default()
        };
        let refused = (0..MAX_PENDING_BACKEND_OPERATIONS + 3)
            .filter_map(|id| session.handle(request(id)))
            .count();
        assert_eq!(refused, 3);

        let (released, wake) = &*gate;
        *released.lock().unwrap() = true;
        wake.notify_all();
    }

    fn from_address(address: &str) -> ClientContext {
        ClientContext {
            remote_ip: Some(address.to_owned()),
            ..Default::default()
        }
    }

    #[test]
    fn the_class_of_an_address_is_streamlits() {
        for (address, class) in [
            ("127.0.0.1", "loopback"),
            ("::1", "loopback"),
            ("::ffff:127.0.0.1", "loopback"),
            ("192.168.1.5", "private"),
            ("10.0.0.2", "private"),
            ("169.254.0.1", "private"),
            ("fd00::1", "private"),
            ("fe80::1", "private"),
            ("8.8.8.8", "other"),
            ("2001:4860::1", "other"),
            ("not an address", "unknown"),
        ] {
            assert_eq!(locality(&from_address(address)), class, "{address}");
        }
        assert_eq!(locality(&ClientContext::default()), "unknown");
    }

    /// Offers the skills, or does not, as `reason` says, and counts the
    /// times it was asked.
    struct Nudging {
        reason: &'static str,
        asked: Arc<AtomicUsize>,
    }
    impl ScriptRunner for Nudging {
        fn run(&self, _: ScriptRun) {}
        fn skills_nudge(&self, main_script_path: &str) -> String {
            assert_eq!(main_script_path, "/apps/my_app.py");
            self.asked.fetch_add(1, Ordering::Relaxed);
            self.reason.to_owned()
        }
        fn install_skills(
            &self,
            main_script_path: &str,
            locality: &str,
        ) -> Result<String, (String, String)> {
            if locality == "loopback" {
                Ok(format!("Installed for {main_script_path}."))
            } else {
                Err((
                    "Skills install is not available in this environment.".to_owned(),
                    format!("refused:non_{locality}"),
                ))
            }
        }
        fn dismiss_skills_nudge(&self, locality: &str) -> Result<(), String> {
            (locality == "loopback")
                .then_some(())
                .ok_or_else(|| "Skills nudge is not available in this environment.".to_owned())
        }
    }

    async fn skills_offer(
        session: &Session,
        messages: &mut mpsc::Receiver<Bytes>,
    ) -> (bool, String) {
        session.handle(rerun(""));
        let run = receive_run(messages).await;
        let initialize = new_session(&run).initialize.clone().unwrap();
        (
            initialize.recommend_skills_install,
            initialize.skills_nudge_suppressed_reason,
        )
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn the_page_offers_the_skills_to_a_browser_on_the_servers_machine_alone() {
        let asked = Arc::new(AtomicUsize::new(0));
        let runner = Nudging {
            reason: "",
            asked: Arc::clone(&asked),
        };
        let (session, mut messages) = start(runner);

        session.set_client(from_address("127.0.0.1"));
        assert_eq!(
            skills_offer(&session, &mut messages).await,
            (true, String::new())
        );
        // Asked at each run, as Streamlit does: an install or a dismissal
        // since takes effect.
        assert_eq!(
            skills_offer(&session, &mut messages).await,
            (true, String::new())
        );
        assert_eq!(asked.load(Ordering::Relaxed), 2);

        // Never to another machine, which the runner is not asked about.
        session.set_client(from_address("192.168.1.5"));
        assert_eq!(
            skills_offer(&session, &mut messages).await,
            (false, String::new())
        );
        session.set_client(ClientContext::default());
        assert_eq!(
            skills_offer(&session, &mut messages).await,
            (false, String::new())
        );
        assert_eq!(asked.load(Ordering::Relaxed), 2);
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn a_headless_server_never_offers_the_skills_nor_asks_again() {
        let asked = Arc::new(AtomicUsize::new(0));
        let runner = Nudging {
            reason: "headless",
            asked: Arc::clone(&asked),
        };
        let (session, mut messages) = start(runner);
        session.set_client(from_address("127.0.0.1"));

        assert_eq!(
            skills_offer(&session, &mut messages).await,
            (false, String::new())
        );
        assert_eq!(
            skills_offer(&session, &mut messages).await,
            (false, String::new())
        );
        assert_eq!(asked.load(Ordering::Relaxed), 1);
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn a_reason_that_tells_something_reaches_the_page() {
        let runner = Nudging {
            reason: "conflict",
            asked: Arc::default(),
        };
        let (session, mut messages) = start(runner);
        session.set_client(from_address("::1"));

        let offer = skills_offer(&session, &mut messages).await;

        assert_eq!(offer, (false, "conflict".to_owned()));
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn the_page_installs_the_skills_and_dismisses_their_offer() {
        use blitnoi_proto::{DismissSkillsNudgeRequestPayload, InstallSkillsRequestPayload};

        let runner = Nudging {
            reason: "",
            asked: Arc::default(),
        };
        let (session, mut messages) = start(runner);
        let operation = |payload| BackMsg {
            r#type: Some(back_msg::Type::BackendOperationRequest(
                BackendOperationRequest {
                    request_id: "r".to_owned(),
                    session_id: session.id().to_string(),
                    payload: Some(payload),
                },
            )),
            ..Default::default()
        };
        let mut answer = async |payload| {
            assert!(session.handle(operation(payload)).is_none());
            match ForwardMsg::decode(messages.recv().await.unwrap())
                .unwrap()
                .r#type
            {
                Some(Type::BackendOperationResponse(response)) => response,
                other => panic!("expected a backend operation response, got {other:?}"),
            }
        };
        let install =
            || backend_operation_request::Payload::InstallSkills(InstallSkillsRequestPayload {});
        let dismiss = || {
            backend_operation_request::Payload::DismissSkillsNudge(
                DismissSkillsNudgeRequestPayload {},
            )
        };

        session.set_client(from_address("127.0.0.1"));
        let installed = answer(install()).await;
        assert_eq!(installed.error_msg, "");
        assert_eq!(
            installed.payload,
            Some(backend_operation_response::Payload::InstallSkills(
                InstallSkillsResponsePayload {
                    detail: "Installed for /apps/my_app.py.".to_owned(),
                    fallback_reason: String::new(),
                }
            ))
        );
        let dismissed = answer(dismiss()).await;
        assert_eq!(
            dismissed.payload,
            Some(backend_operation_response::Payload::DismissSkillsNudge(
                DismissSkillsNudgeResponsePayload {}
            ))
        );

        session.set_client(from_address("8.8.8.8"));
        let refused = answer(install()).await;
        assert_eq!(refused.payload, None);
        assert_eq!(refused.error_reason, "refused:non_other");
        let not_dismissed = answer(dismiss()).await;
        assert_eq!(
            not_dismissed.error_msg,
            "Skills nudge is not available in this environment."
        );
    }

    fn parked(app: &Arc<App>) -> Parked {
        let (outbox, outgoing) = mpsc::channel(64);
        Parked {
            session: Session::start(Arc::clone(app), Arc::new(no_output), outbox),
            outgoing,
        }
    }

    #[tokio::test]
    async fn an_expired_session_cannot_reconnect_before_cleanup_runs() {
        let app = Arc::new(App::new("app.py").with_disconnected_session_ttl(Duration::ZERO));
        let parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        app.park(parked);
        // No yield: the cleanup task has not run yet.
        assert!(app.reconnect(&id, "").await.is_none());
        assert!(app.sessions().disconnected.is_empty());
    }

    #[tokio::test]
    async fn a_reconnection_looks_past_a_write_whose_writer_is_gone() {
        let app = Arc::new(App::new("app.py"));
        let parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        app.park(parked);
        // A write that ended without taking its entry, as one that panicked
        // before its guard did.
        let (finished, waiting) = tokio::sync::watch::channel(());
        app.sessions().writing.insert(Arc::clone(&id), waiting);
        drop(finished);
        let resumed = tokio::time::timeout(Duration::from_secs(1), app.reconnect(&id, ""))
            .await
            .expect("the reconnection spun on the stale entry");
        assert!(resumed.is_some());
        assert!(app.sessions().writing.is_empty());
    }

    #[expect(
        clippy::significant_drop_tightening,
        reason = "the lock covers the entry it changes"
    )]
    fn mark_writing(app: &App, id: &Arc<str>, waiting: tokio::sync::watch::Receiver<()>) -> u64 {
        let mut sessions = app.sessions();
        sessions.writing.insert(Arc::clone(id), waiting);
        let entry = sessions.disconnected.get_mut(id).unwrap();
        entry.evicting = true;
        entry.generation
    }

    #[tokio::test]
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the permit lives as long as the write it stands for"
    )]
    async fn a_write_that_panics_leaves_the_session_to_be_evicted_again() {
        let app = Arc::new(App::new("app.py"));
        let parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        app.park(parked);
        let permit = Arc::new(Semaphore::new(1)).acquire_owned().await.unwrap();
        let (finished, waiting) = tokio::sync::watch::channel(());
        // As `evict` leaves the session while its write runs.
        let generation = mark_writing(&app, &id, waiting);
        let done = WriteDone {
            app: Arc::clone(&app),
            id: Arc::clone(&id),
            generation,
            finished: Some(finished),
            _permit: permit,
        };
        let write = tokio::spawn(async move {
            let _done = done;
            panic!("the write failed");
        });
        assert!(write.await.is_err());
        assert!(
            app.sessions().writing.is_empty(),
            "the entry went with the guard"
        );
        assert!(!app.sessions().disconnected[&id].evicting);
    }

    #[tokio::test]
    async fn reconnecting_cancels_obsolete_expiration_tasks() {
        let app = Arc::new(App::new("app.py"));
        let mut parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        // The session's own tasks start first: its runs, on a task of their own.
        for _ in 0..4 {
            tokio::task::yield_now().await;
        }
        let metrics = tokio::runtime::Handle::current().metrics();
        let baseline = metrics.num_alive_tasks();
        for _ in 0..32 {
            app.park(parked);
            parked = app.reconnect(&id, "").await.unwrap();
            tokio::task::yield_now().await;
        }
        assert_eq!(
            metrics.num_alive_tasks(),
            baseline,
            "obsolete timers remain alive"
        );
    }

    #[tokio::test]
    async fn a_signed_out_session_is_never_resumed() {
        // Streamlit 1.67 (#17310): after `st.logout()` the session's viewer
        // is no one, which an anonymous browser holding its ID must not
        // become.
        let app = Arc::new(App::new("app.py"));
        let parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        parked.session.set_client(ClientContext {
            user_info: "{}".to_owned(),
            logged_out: true,
            ..ClientContext::default()
        });
        app.park(parked);
        assert!(!app.sessions().disconnected.contains_key(&id));
        assert!(app.reconnect(&id, "").await.is_none());
        assert!(app.reconnect(&id, "{}").await.is_none());
    }

    #[tokio::test]
    async fn a_session_that_did_not_sign_out_is_resumed() {
        let app = Arc::new(App::new("app.py"));
        let parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        assert!(parked.session.resumable());
        app.park(parked);
        assert!(app.reconnect(&id, "").await.is_some());
    }

    #[tokio::test(start_paused = true)]
    async fn a_new_disconnection_gets_its_own_full_lifetime() {
        let app =
            Arc::new(App::new("app.py").with_disconnected_session_ttl(Duration::from_secs(10)));
        let first = parked(&app);
        let id = Arc::clone(first.session.id());
        app.park(first);
        tokio::time::advance(Duration::from_secs(6)).await;
        let reconnected = app.reconnect(&id, "").await.unwrap();
        app.park(reconnected);

        tokio::time::advance(Duration::from_secs(5)).await;
        assert!(app.sessions().disconnected.contains_key(&id));
        tokio::time::advance(Duration::from_secs(6)).await;
        assert!(app.reconnect(&id, "").await.is_none());
    }

    #[tokio::test]
    #[expect(
        clippy::used_underscore_binding,
        reason = "the session's expiry is held for its drop, and read only here"
    )]
    async fn evicting_a_disconnected_session_cancels_its_timer() {
        let app = Arc::new(App::new("app.py"));
        let first = parked(&app);
        let first_id = Arc::clone(first.session.id());
        app.park(first);
        let expiry = app.sessions().disconnected[&first_id]._expiry.0.clone();
        for _ in 0..MAX_DISCONNECTED_SESSIONS {
            app.park(parked(&app));
        }
        assert_eq!(app.sessions().disconnected.len(), MAX_DISCONNECTED_SESSIONS);
        assert!(app.reconnect(&first_id, "").await.is_none());
        tokio::time::timeout(Duration::from_secs(2), async {
            while !expiry.is_finished() {
                tokio::task::yield_now().await;
            }
        })
        .await
        .expect("the evicted session's timer stayed alive");
    }

    #[tokio::test]
    async fn a_foreign_viewer_does_not_remove_a_parked_session() {
        let app = Arc::new(App::new("app.py"));
        let parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        let owner = r#"{"email":"owner@example.com"}"#;
        parked.session.set_client(ClientContext {
            user_info: owner.to_owned(),
            ..Default::default()
        });
        app.park(parked);
        assert!(
            app.reconnect(&id, r#"{"email":"other@example.com"}"#)
                .await
                .is_none()
        );
        assert!(app.reconnect(&id, owner).await.is_some());
    }

    #[tokio::test]
    async fn a_failed_takeover_rechecks_the_parked_viewer() {
        let app = Arc::new(App::new("app.py"));
        let parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        let owner = r#"{"email":"owner@example.com"}"#;
        let other = r#"{"email":"other@example.com"}"#;
        parked.session.set_client(ClientContext {
            user_info: owner.to_owned(),
            ..Default::default()
        });
        let mut takeovers = app.activate(Arc::clone(&id), parked.session.client_handle());
        let reconnect = tokio::spawn({
            let app = Arc::clone(&app);
            let id = Arc::clone(&id);
            async move { app.reconnect(&id, owner).await }
        });
        let reply = takeovers.recv().await.unwrap();
        // The session's viewer changed after the initial identity check.
        parked.session.set_client(ClientContext {
            user_info: other.to_owned(),
            ..Default::default()
        });
        app.park(parked);
        drop(reply);
        assert!(reconnect.await.unwrap().is_none());
        assert!(app.reconnect(&id, other).await.is_some());
    }

    #[test]
    #[ignore = "microbenchmark; run in release mode with --ignored --nocapture"]
    fn benchmark_session_expiry_tasks() {
        println!("reconnections | obsolete expiration tasks | time per reconnect");
        for reconnects in [100, 1_000, 10_000] {
            // Isolate samples: neither old timers nor session cleanup from
            // the previous sample should affect the live-task count.
            let runtime = tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
                .unwrap();
            runtime.block_on(async {
                let app = Arc::new(App::new("app.py"));
                let mut parked = parked(&app);
                let id = Arc::clone(parked.session.id());
                let metrics = tokio::runtime::Handle::current().metrics();
                let baseline = metrics.num_alive_tasks();
                let start = Instant::now();
                for _ in 0..reconnects {
                    app.park(parked);
                    parked = app.reconnect(&id, "").await.unwrap();
                    tokio::task::yield_now().await;
                }
                println!(
                    "{reconnects:>13} | {:>25} | {:?}",
                    metrics.num_alive_tasks().saturating_sub(baseline),
                    start.elapsed() / reconnects
                );
            });
        }
    }

    #[tokio::test]
    async fn a_runner_panic_is_reported_and_the_next_run_succeeds() {
        let calls = AtomicUsize::new(0);
        let (session, mut messages) = start(move |_: ScriptRun| {
            assert_ne!(calls.fetch_add(1, Ordering::Relaxed), 0, "runner failed");
        });
        session.handle(rerun("failed"));
        let failed = tokio::time::timeout(Duration::from_secs(2), receive_run(&mut messages))
            .await
            .unwrap();
        assert_eq!(
            finished_status(&failed),
            forward_msg::ScriptFinishedStatus::FinishedWithCompileError
        );
        assert!(failed.iter().any(|message| matches!(
            &message.r#type,
            Some(Type::SessionEvent(SessionEvent {
                r#type: Some(session_event::Type::ScriptCompilationException(exception))
            })) if exception.r#type == "ScriptRunnerError" && exception.message.contains("panicked")
        )));
        session.handle(rerun("recovered"));
        let recovered = tokio::time::timeout(Duration::from_secs(2), receive_run(&mut messages))
            .await
            .unwrap();
        assert_eq!(
            finished_status(&recovered),
            forward_msg::ScriptFinishedStatus::FinishedSuccessfully
        );
    }

    fn state(id: &str, value: Value) -> WidgetState {
        WidgetState {
            id: id.to_owned(),
            value: Some(value),
        }
    }

    /// A browser's rerun request, which its query string tells apart.
    fn rerun_with(query_string: &str, widgets: Vec<WidgetState>) -> BackMsg {
        BackMsg {
            r#type: Some(back_msg::Type::RerunScript(ClientState {
                widget_states: Some(WidgetStates { widgets }),
                query_string: query_string.to_owned(),
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    fn rerun(query_string: &str) -> BackMsg {
        rerun_with(query_string, Vec::new())
    }

    fn request(widget_states: Vec<WidgetState>) -> RerunRequest {
        RerunRequest {
            widget_states: Some(widget_states),
            ..Default::default()
        }
    }

    fn finished_status(run: &[ForwardMsg]) -> forward_msg::ScriptFinishedStatus {
        run.iter()
            .find_map(|message| match message.r#type {
                Some(Type::ScriptFinished(status)) => status.try_into().ok(),
                _ => None,
            })
            .expect("the run has no script_finished")
    }

    /// Receives the messages of one run, up to its final status change.
    async fn receive_run(messages: &mut mpsc::Receiver<Bytes>) -> Vec<ForwardMsg> {
        let mut run = Vec::new();
        loop {
            let message = ForwardMsg::decode(messages.recv().await.unwrap()).unwrap();
            let last = matches!(
                message.r#type,
                Some(Type::SessionStatusChanged(SessionStatus {
                    script_is_running: false,
                    ..
                }))
            );
            run.push(message);
            if last {
                return run;
            }
        }
    }

    fn new_session(run: &[ForwardMsg]) -> &NewSession {
        match &run[0].r#type {
            Some(Type::NewSession(new_session)) => new_session,
            other => panic!("expected new_session, got {other:?}"),
        }
    }

    #[test]
    fn main_script_hash_is_streamlits() {
        // Streamlit's hash for this path, from streamlit.util.calc_hash.
        let path = "/srv/apps/elements_app.py";

        let app = App::new(path);

        assert_eq!(app.main_script_hash, "234dc6e0616a0df9178c01781b9cee7e");
    }

    #[tokio::test]
    async fn runs_are_measured_with_their_cause_status_and_page() {
        let (outbox, mut messages) = mpsc::channel(64);
        let app = Arc::new(App::new("/apps/my_app.py").with_http_options(HttpOptions {
            run_metrics: true,
            ..Default::default()
        }));
        // As the Python runner does: the run's page, and how it ended.
        let runner = |run: ScriptRun| {
            let page = if run.requested_page_script_hash() == "other" {
                "/other"
            } else {
                "/"
            };
            let outcome = if run.widget_states().is_some_and(|states| !states.is_empty()) {
                "error"
            } else {
                "success"
            };
            assert_eq!(run.set_outcome(outcome, page.to_owned()), None);
        };
        let session = Session::start(Arc::clone(&app), Arc::new(runner), outbox);
        let navigate = BackMsg {
            r#type: Some(back_msg::Type::RerunScript(ClientState {
                page_script_hash: "other".to_owned(),
                ..Default::default()
            })),
            ..Default::default()
        };
        for message in [
            rerun(""),
            rerun_with(
                "",
                vec![WidgetState {
                    id: "w".to_owned(),
                    ..Default::default()
                }],
            ),
            navigate,
        ] {
            session.handle(message);
            receive_run(&mut messages).await;
        }
        // A session taken back by a reloaded page, or from the store.
        session.mark_resumed();
        session.handle(rerun(""));
        receive_run(&mut messages).await;
        let observer = app.observer().unwrap();
        let scraped = crate::metrics::text_metrics(&observer.run_families(app.scheduler_gauges()));
        for line in [
            "blitnoi_runs_total{cause=\"start\",kind=\"script\",page=\"/\",status=\"success\"} 1\n",
            "blitnoi_runs_total{cause=\"interaction\",kind=\"script\",page=\"/\",status=\"error\"} 1\n",
            "blitnoi_runs_total{cause=\"navigation\",kind=\"script\",page=\"/other\",status=\"success\"} 1\n",
            "blitnoi_runs_total{cause=\"resume\",kind=\"script\",page=\"/\",status=\"success\"} 1\n",
            "blitnoi_run_duration_seconds_count{kind=\"script\",page=\"/\"} 3\n",
            "blitnoi_run_wait_seconds_count{kind=\"script\"} 4\n",
            "blitnoi_runs_executing 0\n",
        ] {
            assert!(scraped.contains(line), "{line} not in\n{scraped}");
        }
    }

    #[tokio::test]
    async fn without_the_option_nothing_is_measured() {
        let (session, mut messages) = start(no_output);
        session.handle(rerun(""));
        receive_run(&mut messages).await;
        assert!(App::new("/apps/my_app.py").observer().is_none());
    }

    #[tokio::test]
    async fn rerun_sends_the_streamlit_run_sequence() {
        let (session, mut messages) = start(|run: ScriptRun| {
            run.add_element(vec![0, 0], Element::default());
        });

        assert!(session.handle(rerun("")).is_none());

        let types: Vec<_> = receive_run(&mut messages)
            .await
            .into_iter()
            .map(|m| m.r#type.unwrap())
            .collect();
        match types.as_slice() {
            [
                Type::NewSession(new_session),
                Type::SessionStatusChanged(running),
                Type::Delta(_),
                Type::ScriptFinished(status),
                Type::SessionStatusChanged(_),
            ] => {
                let initialize = new_session.initialize.as_ref().unwrap();
                assert!(initialize.session_status.unwrap().script_is_running);
                assert!(running.script_is_running);
                assert_eq!(
                    *status,
                    i32::from(forward_msg::ScriptFinishedStatus::FinishedSuccessfully)
                );
            }
            other => panic!("unexpected messages: {other:?}"),
        }
    }

    #[tokio::test]
    async fn a_run_s_storage_operations_ride_on_its_finish() {
        // docs/specs/speci_issue_5105.md, FR-5: the batch a run gives goes
        // with the session's next message, once.
        let (session, mut messages) = start(|run: ScriptRun| {
            crate::client_storage::client_storage().send(
                run.session_id(),
                r#"{"seq":1}"#.to_owned(),
                1,
            );
        });
        session.handle(rerun(""));
        let run = receive_run(&mut messages).await;
        let carried: Vec<_> = run
            .iter()
            .filter_map(|m| m.blitnoi_client_storage.clone())
            .collect();
        assert_eq!(carried, vec![r#"[{"seq":1}]"#.to_owned()]);
        assert!(matches!(
            run.iter()
                .find(|m| m.blitnoi_client_storage.is_some())
                .and_then(|m| m.r#type.as_ref()),
            Some(Type::ScriptFinished(_))
        ));
    }

    #[tokio::test]
    async fn a_browser_report_asking_for_a_rerun_reruns_the_session() {
        // FR-4, FR-8: a report alone, on a message without a type, reruns
        // the session when it asks to, and waits for the run otherwise.
        let (seen, mut runs) = mpsc::unbounded_channel();
        let (session, mut messages) = start(move |run: ScriptRun| {
            let reports = crate::client_storage::client_storage().take_reports(run.session_id());
            seen.send((run.widget_states().is_none(), reports)).unwrap();
        });
        let quiet = BackMsg {
            blitnoi_client_storage: Some(r#"{"seq":0,"local":{}}"#.to_owned()),
            ..Default::default()
        };
        assert!(session.handle(quiet).is_none());
        session.handle(rerun(""));
        receive_run(&mut messages).await;
        let (_, reports) = runs.recv().await.unwrap();
        assert_eq!(reports, vec![r#"{"seq":0,"local":{}}"#.to_owned()]);

        let asking = BackMsg {
            blitnoi_client_storage: Some(r#"{"seq":1,"rerun":true}"#.to_owned()),
            ..Default::default()
        };
        assert!(session.handle(asking).is_none());
        receive_run(&mut messages).await;
        let (kept_widgets, asked) = runs.recv().await.unwrap();
        // As a rerun the script asks for: widget values stay as they are.
        assert!(kept_widgets);
        assert_eq!(asked, vec![r#"{"seq":1,"rerun":true}"#.to_owned()]);
    }

    #[tokio::test]
    async fn runs_get_the_session_page_and_widget_values() {
        let (seen, mut runs) = mpsc::unbounded_channel();
        let (session, mut messages) = start(move |run: ScriptRun| {
            let widgets = run.widget_states().unwrap().to_vec();
            let ids = (
                run.session_id().to_owned(),
                run.page_script_hash().to_owned(),
            );
            seen.send((ids, widgets)).unwrap();
        });
        let slider = state("slider", Value::DoubleValue(7.0));

        session.handle(rerun_with("", vec![slider.clone()]));

        let first = receive_run(&mut messages).await;
        let ((session_id, page), widgets) = runs.recv().await.unwrap();
        let new_session = new_session(&first);
        assert_eq!(
            session_id,
            new_session.initialize.as_ref().unwrap().session_id
        );
        assert_eq!(page, new_session.page_script_hash);
        assert_eq!(widgets, [slider]);
    }

    #[test]
    fn a_browser_rerun_waits_until_a_script_takes_it() {
        let delivery = Delivery::default();
        assert!(!delivery.waits());

        let first = RerunRequest {
            serial: delivery.queue(),
            ..Default::default()
        };
        let second = RerunRequest {
            serial: delivery.queue(),
            ..Default::default()
        };
        delivery.hand(first.serial);
        assert!(delivery.waits());

        // Merged, a request is the latest of the browser's reruns it holds,
        // whichever came first, and one of the server's own changes nothing.
        let merged = second.coalesce(first).coalesce(RerunRequest::default());
        delivery.hand(merged.serial);
        assert!(!delivery.waits());
        // Late, the news of an older one takes nothing back.
        delivery.hand(1);
        assert!(!delivery.waits());
    }

    /// The events a rerun replays, apart from its widget values.
    fn replaying(replay_trigger_states: Vec<WidgetState>) -> RerunRequest {
        RerunRequest {
            replay_trigger_states: Some(replay_trigger_states),
            ..Default::default()
        }
    }

    #[test]
    fn the_events_a_rerun_replays_survive_a_newer_request() {
        // Why they travel apart from the widget values: an interaction the
        // browser sends before the run that replays them must not take the
        // click of the interaction before it.
        let pending = replaying(vec![state("clicked", Value::TriggerValue(true))]);
        let from_browser = request(vec![state("typed", Value::StringValue("x".into()))]);

        let merged = pending.coalesce(from_browser);

        assert_eq!(
            merged.replay_trigger_states.unwrap(),
            [state("clicked", Value::TriggerValue(true))]
        );
        assert_eq!(
            merged.widget_states.unwrap(),
            [state("typed", Value::StringValue("x".into()))]
        );
    }

    #[test]
    fn replayed_events_are_the_union_of_both_requests() {
        let older = replaying(vec![
            state("a", Value::TriggerValue(true)),
            state("b", Value::TriggerValue(true)),
        ]);
        let newer = replaying(vec![
            // An event holding nothing is no event at all: it is left out,
            // and does not take out the "b" no body has seen yet.
            state("b", Value::TriggerValue(false)),
            state("c", Value::TriggerValue(true)),
        ]);

        let merged = older.coalesce(newer);

        assert_eq!(
            merged.replay_trigger_states.unwrap(),
            [
                state("a", Value::TriggerValue(true)),
                state("b", Value::TriggerValue(true)),
                state("c", Value::TriggerValue(true)),
            ]
        );
    }

    #[test]
    fn newer_widget_values_win_when_coalescing() {
        let old = request(vec![state("slider", Value::DoubleValue(1.0))]);
        let new = request(vec![state("slider", Value::DoubleValue(2.0))]);

        let merged = old.coalesce(new);

        assert_eq!(
            merged.widget_states.unwrap(),
            [state("slider", Value::DoubleValue(2.0))]
        );
    }

    #[test]
    #[ignore = "microbenchmark; run in release mode with --ignored --nocapture"]
    fn benchmark_widget_coalescing() {
        use std::hint::black_box;

        println!("widgets | pending events | median merge time (5 batches)");
        for (widgets, iterations) in [(17, 10_000), (200, 1_000), (2_000, 100)] {
            for events in [0, 1, widgets] {
                let states = |old: bool| {
                    (0..widgets)
                        .map(|index| {
                            let value = if index >= widgets - events {
                                Value::TriggerValue(old)
                            } else {
                                Value::DoubleValue(if old { 1.0 } else { 2.0 })
                            };
                            state(&format!("widget-{index:032x}"), value)
                        })
                        .collect::<Vec<_>>()
                };
                let older = states(true);
                let newer = states(false);
                let merge = || request(older.clone()).coalesce(request(newer.clone()));
                for _ in 0..20 {
                    black_box(merge());
                }
                let mut samples = Vec::new();
                for _ in 0..5 {
                    let started = Instant::now();
                    for _ in 0..iterations {
                        black_box(merge());
                    }
                    samples.push(started.elapsed() / iterations);
                }
                samples.sort_unstable();
                println!("{widgets:>7} | {events:>14} | {:?}", samples[2]);
                let merged = merge().widget_states.unwrap();
                assert_eq!(merged.len(), widgets);
                assert_eq!(
                    merged.iter().filter(|state| is_event(state)).count(),
                    events
                );
            }
        }
    }

    #[test]
    fn pending_clicks_survive_coalescing() {
        let old = request(vec![
            state("clicked", Value::TriggerValue(true)),
            state("reset", Value::TriggerValue(true)),
        ]);
        let new = request(vec![
            state("reset", Value::TriggerValue(false)),
            state("slider", Value::DoubleValue(2.0)),
        ]);

        let merged = old.coalesce(new);

        assert_eq!(
            merged.widget_states.unwrap(),
            [
                state("reset", Value::TriggerValue(true)),
                state("slider", Value::DoubleValue(2.0)),
                state("clicked", Value::TriggerValue(true)),
            ]
        );
    }

    #[test]
    fn indexed_widget_merges_match_linear_merges_with_duplicates_and_mixed_values() {
        fn states(count: usize, mut seed: u64) -> Vec<WidgetState> {
            std::iter::repeat_with(|| {
                seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1);
                let value = match (seed >> 16) % 12 {
                    0 => None,
                    1 => Some(Value::DoubleValue(2.0)),
                    2 => Some(Value::TriggerValue(false)),
                    3 | 11 => Some(Value::TriggerValue(true)),
                    4 => Some(Value::StringTriggerValue(
                        blitnoi_proto::StringTriggerValue::default(),
                    )),
                    5 => Some(Value::StringTriggerValue(
                        blitnoi_proto::StringTriggerValue {
                            data: Some(seed.to_string()),
                        },
                    )),
                    6 => Some(Value::JsonTriggerValue(String::new())),
                    7 => Some(Value::JsonTriggerValue(format!("{{\"value\":{seed}}}"))),
                    8 => Some(Value::ChatInputValue(ChatInputValue::default())),
                    9 => Some(Value::ChatInputValue(ChatInputValue {
                        data: Some(seed.to_string()),
                        ..Default::default()
                    })),
                    _ => Some(Value::BoolValue(true)),
                };
                WidgetState {
                    id: format!("widget-{}", (seed >> 32) % 97),
                    value,
                }
            })
            .take(count)
            .collect()
        }

        // Use the original scan as an oracle on both sides of the indexing
        // thresholds, including an initially empty list that grows past them.
        for older_count in [0, 1, 8, 9, 64, 256] {
            for newer_count in [0, 17, 31, 32, 65, 256] {
                for seed in 0..8 {
                    let older = states(older_count, seed);
                    let newer = states(newer_count, seed + 19);
                    let mut expected = newer.clone();
                    for old in older.iter().filter(|state| is_event(state)) {
                        match expected.iter_mut().find(|state| state.id == old.id) {
                            Some(state) if is_no_event(state) => *state = old.clone(),
                            Some(_) => {}
                            None => expected.push(old.clone()),
                        }
                    }
                    let merged = request(older).coalesce(request(newer));
                    assert_eq!(
                        merged.widget_states.unwrap(),
                        expected,
                        "old={older_count}, new={newer_count}, seed={seed}"
                    );
                }
            }
        }
    }

    #[tokio::test]
    async fn new_session_describes_the_main_page() {
        let (session, mut messages) = start(no_output);

        session.handle(rerun(""));

        let run = receive_run(&mut messages).await;
        let new_session = new_session(&run);
        assert_eq!(new_session.name, "my_app");
        assert_eq!(new_session.main_script_path, "/apps/my_app.py");
        let [page] = new_session.app_pages.as_slice() else {
            panic!("expected one page, got {:?}", new_session.app_pages);
        };
        assert_eq!(page.page_script_hash, new_session.main_script_hash);
        assert!(page.page_name.is_empty() && page.url_pathname.is_empty());
    }

    #[tokio::test]
    async fn new_session_disables_usage_statistics() {
        let (session, mut messages) = start(no_output);

        session.handle(rerun(""));

        let run = receive_run(&mut messages).await;
        assert!(
            !new_session(&run)
                .config
                .as_ref()
                .unwrap()
                .gather_usage_stats
        );
    }

    #[tokio::test]
    async fn each_run_has_its_own_id_within_the_session() {
        let (session, mut messages) = start(no_output);

        session.handle(rerun(""));
        let first = receive_run(&mut messages).await;
        session.handle(rerun(""));
        let second = receive_run(&mut messages).await;

        let run_id = |run: &[ForwardMsg]| {
            run.iter()
                .find(|message| matches!(message.r#type, Some(Type::NewSession(_))))
                .and_then(|message| message.metadata.as_ref()?.run.as_ref())
                .map(|run| run.script_run_id.clone())
                .unwrap()
        };
        let (first_id, second_id) = (run_id(&first), run_id(&second));
        let (first, second) = (new_session(&first), new_session(&second));
        assert_eq!(
            first.initialize.as_ref().unwrap().session_id,
            second.initialize.as_ref().unwrap().session_id
        );
        // A UUID, as Streamlit's.
        assert_eq!(first_id.len(), 36);
        assert_ne!(first_id, second_id);
    }

    #[tokio::test]
    async fn newer_reruns_interrupt_the_script_and_collapse_into_one() {
        let (started, mut starts) = mpsc::unbounded_channel();
        let (seen, mut query_strings) = mpsc::unbounded_channel();
        let calls = AtomicUsize::new(0);
        let (session, mut messages) = start(move |run: ScriptRun| {
            seen.send(run.query_string().map(str::to_owned)).unwrap();
            if calls.fetch_add(1, Ordering::Relaxed) == 0 {
                started.send(()).unwrap();
                while !run.interrupted() {
                    std::thread::sleep(Duration::from_millis(1));
                }
            } else {
                run.add_element(vec![0, 0], Element::default());
            }
        });

        session.handle(rerun("1"));
        starts.recv().await.unwrap();
        session.handle(rerun("2"));
        session.handle(rerun("3"));

        // As in Streamlit, the interrupted run is not reported as finished.
        let run = receive_run(&mut messages).await;
        let types: Vec<_> = run.iter().map(|m| m.r#type.clone().unwrap()).collect();
        match types.as_slice() {
            [
                Type::NewSession(_),
                Type::SessionStatusChanged(_),
                Type::NewSession(_),
                Type::Delta(_),
                Type::ScriptFinished(_),
                Type::SessionStatusChanged(_),
            ] => {}
            other => panic!("unexpected messages: {other:?}"),
        }
        // The first request ran, then the newest of the two that came
        // during it.
        assert_eq!(query_strings.recv().await.unwrap().as_deref(), Some("1"));
        assert_eq!(query_strings.recv().await.unwrap().as_deref(), Some("3"));
        query_strings.try_recv().unwrap_err();
        assert_eq!(
            finished_status(&run),
            forward_msg::ScriptFinishedStatus::FinishedSuccessfully
        );
        let third = tokio::time::timeout(Duration::from_millis(100), messages.recv()).await;
        assert!(third.is_err(), "unexpected third run");
    }

    #[tokio::test]
    async fn a_rerun_requested_by_the_script_follows_without_widget_values() {
        let (seen, mut widget_values) = mpsc::unbounded_channel();
        let calls = AtomicUsize::new(0);
        let (session, mut messages) = start(move |run: ScriptRun| {
            seen.send((
                run.widget_states().map(<[_]>::to_vec),
                run.query_string().map(str::to_owned),
            ))
            .unwrap();
            if calls.fetch_add(1, Ordering::Relaxed) == 0 {
                run.request_rerun(Vec::new(), false, None, None, None);
            }
        });

        session.handle(rerun("1"));

        let first = receive_run(&mut messages).await;
        let second = receive_run(&mut messages).await;
        assert_eq!(
            finished_status(&first),
            forward_msg::ScriptFinishedStatus::FinishedEarlyForRerun
        );
        assert_eq!(
            finished_status(&second),
            forward_msg::ScriptFinishedStatus::FinishedSuccessfully
        );
        assert_eq!(
            widget_values.recv().await.unwrap(),
            (Some(Vec::new()), Some("1".to_owned()))
        );
        // The browser did not ask for the second run.
        assert_eq!(widget_values.recv().await.unwrap(), (None, None));
        let third = tokio::time::timeout(Duration::from_millis(100), messages.recv()).await;
        assert!(third.is_err(), "unexpected third run");
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    #[cfg_attr(miri, ignore = "orders its messages with sleeps, too short under Miri")]
    async fn a_run_waiting_its_turn_gives_way_to_a_newer_one() {
        let app = Arc::new(App::new("/apps/my_app.py").with_max_concurrent_runs(1));
        // The first session's run works until released, and holds the turn.
        let release = Arc::new(AtomicBool::new(false));
        let (started, mut starts) = mpsc::unbounded_channel();
        let busy = {
            let release = Arc::clone(&release);
            move |_: ScriptRun| {
                started.send(()).unwrap();
                while !release.load(Ordering::Relaxed) {
                    std::hint::spin_loop();
                }
            }
        };
        let (outbox, mut first_messages) = mpsc::channel(64);
        let first = Session::start(Arc::clone(&app), Arc::new(busy), outbox);
        let runs = Arc::new(AtomicUsize::new(0));
        let (seen, mut query_strings) = mpsc::unbounded_channel();
        let counted = {
            let runs = Arc::clone(&runs);
            move |run: ScriptRun| {
                runs.fetch_add(1, Ordering::Relaxed);
                seen.send(run.query_string().map(str::to_owned)).unwrap();
                run.add_element(vec![0, 0], Element::default());
            }
        };
        let (second_outbox, mut second_messages) = mpsc::channel(64);
        let second = Session::start(Arc::clone(&app), Arc::new(counted), second_outbox);

        first.handle(rerun(""));
        starts.recv().await.unwrap();
        second.handle(rerun("1"));
        tokio::time::sleep(Duration::from_millis(50)).await;
        second.handle(rerun("2"));
        tokio::time::sleep(Duration::from_millis(50)).await;
        assert_eq!(runs.load(Ordering::Relaxed), 0, "a run went out of turn");
        release.store(true, Ordering::Relaxed);

        let run = receive_run(&mut second_messages).await;
        let types: Vec<_> = run.iter().map(|m| m.r#type.clone().unwrap()).collect();
        match types.as_slice() {
            [
                Type::NewSession(_),
                Type::SessionStatusChanged(_),
                Type::NewSession(_),
                Type::Delta(_),
                Type::ScriptFinished(_),
                Type::SessionStatusChanged(_),
            ] => {}
            other => panic!("unexpected second_messages: {other:?}"),
        }
        assert_eq!(query_strings.recv().await.unwrap().as_deref(), Some("2"));
        assert_eq!(runs.load(Ordering::Relaxed), 1);
        receive_run(&mut first_messages).await;
    }

    struct EndTracker(mpsc::UnboundedSender<String>);

    impl ScriptRunner for EndTracker {
        fn run(&self, _: ScriptRun) {}

        fn end_session(&self, session_id: &str, _reason: Option<&str>) {
            self.0.send(session_id.to_owned()).unwrap();
        }
    }

    #[tokio::test]
    async fn the_runner_learns_when_a_session_ends() {
        let (ended, mut ends) = mpsc::unbounded_channel();
        let (session, mut messages) = start(EndTracker(ended));
        session.handle(rerun(""));
        let run = receive_run(&mut messages).await;

        drop(session);

        let session_id = ends.recv().await.unwrap();
        assert_eq!(
            session_id,
            new_session(&run).initialize.as_ref().unwrap().session_id
        );
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn a_dropped_session_stops_a_script_that_never_ends() {
        // As a replicated session's run, which `disconnected` lets go on:
        // the session expires, and the script must not outlive it.
        struct Endless {
            started: mpsc::UnboundedSender<()>,
            ended: mpsc::UnboundedSender<String>,
        }
        impl ScriptRunner for Endless {
            fn run(&self, run: ScriptRun) {
                self.started.send(()).unwrap();
                while !run.interrupted() {
                    std::thread::sleep(Duration::from_millis(5));
                }
            }

            fn end_session(&self, session_id: &str, _reason: Option<&str>) {
                self.ended.send(session_id.to_owned()).unwrap();
            }
        }

        let (started, mut starts) = mpsc::unbounded_channel();
        let (ended, mut ends) = mpsc::unbounded_channel();
        let (session, _messages) = start(Endless { started, ended });
        session.handle(rerun("1"));
        starts.recv().await.unwrap();
        let id = session.id().to_string();

        drop(session);

        let ended_id = tokio::time::timeout(Duration::from_secs(5), ends.recv())
            .await
            .expect("the run went on after its session")
            .unwrap();
        assert_eq!(ended_id, id);
    }

    #[tokio::test]
    async fn runs_stop_at_once_while_the_browser_is_away() {
        let (seen, mut interruptions) = mpsc::unbounded_channel();
        let (session, mut messages) = start(move |run: ScriptRun| {
            seen.send(run.interrupted()).unwrap();
        });

        // Away: whether the run starts before or after, it stops.
        session.disconnected();
        session.handle(rerun("1"));
        assert!(interruptions.recv().await.unwrap());
        receive_run(&mut messages).await;

        // Back: the runs go on.
        session.set_client(ClientContext::default());
        session.handle(rerun("2"));
        assert!(!interruptions.recv().await.unwrap());
        receive_run(&mut messages).await;
    }

    #[tokio::test]
    async fn requests_collapse_as_they_come() {
        let pending: Pending = Arc::default();
        let (signal, mut signals) = mpsc::channel(1);
        let request = |id: &str, clicked: bool| RerunRequest {
            query_string: Some(id.to_owned()),
            widget_states: Some(vec![state("button", Value::TriggerValue(clicked))]),
            ..Default::default()
        };

        // Many requests while nobody takes them: one waits, the newest,
        // with the click of the earlier one; and one signal.
        assert!(queue_rerun(&pending, &signal, request("1", true)));
        assert!(queue_rerun(&pending, &signal, request("2", false)));
        assert!(queue_rerun(&pending, &signal, request("3", false)));

        let waiting = pending.lock().unwrap().take().unwrap();
        assert_eq!(waiting.query_string.as_deref(), Some("3"));
        assert_eq!(
            waiting.widget_states.unwrap(),
            [state("button", Value::TriggerValue(true))]
        );
        signals.try_recv().unwrap();
        assert!(signals.try_recv().is_err());

        // Once the runs are gone, requests go nowhere.
        drop(signals);
        assert!(!queue_rerun(&pending, &signal, request("4", false)));
    }

    #[tokio::test]
    async fn stop_script_interrupts_the_run() {
        let (started, mut starts) = mpsc::unbounded_channel();
        let (stopped, mut stops) = mpsc::unbounded_channel();
        let (session, _messages) = start(move |run: ScriptRun| {
            started.send(()).unwrap();
            while !run.interrupted() {
                std::thread::sleep(Duration::from_millis(1));
            }
            stopped.send(()).unwrap();
        });

        session.handle(rerun("1"));
        starts.recv().await.unwrap();
        let stop = BackMsg {
            r#type: Some(back_msg::Type::StopScript(true)),
            ..Default::default()
        };

        assert!(session.handle(stop).is_none());
        tokio::time::timeout(Duration::from_secs(5), stops.recv())
            .await
            .expect("the run was not interrupted")
            .unwrap();
    }

    #[tokio::test]
    async fn other_messages_are_ignored() {
        let (session, _messages) = start(no_output);
        let git_info = BackMsg {
            r#type: Some(back_msg::Type::LoadGitInfo(true)),
            ..Default::default()
        };

        assert!(session.handle(git_info).is_none());
    }

    /// An app whose sessions go to a store, as durable sessions configure it
    /// (`docs/specs/speci_issue_6602.md`); its runner writes nothing: only a
    /// session of the session protocol has a checkpoint.
    fn durable_app(ttl: Duration, evict_after: Duration) -> Arc<App> {
        let app = Arc::new(
            App::new("app.py")
                .with_disconnected_session_ttl(ttl)
                .with_durable_sessions(DurableSessions {
                    store: true,
                    evict_after,
                }),
        );
        app.attach_runner(Arc::new(no_output));
        app
    }

    async fn until(condition: impl Fn() -> bool + Sync) {
        // Miri interprets a hundredfold slower.
        let limit = Duration::from_secs(if cfg!(miri) { 500 } else { 5 });
        tokio::time::timeout(limit, async {
            while !condition() {
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
        })
        .await
        .expect("timed out");
    }

    #[tokio::test]
    async fn expiry_does_not_wait_for_a_script_that_has_not_stopped() {
        let app = durable_app(Duration::from_millis(50), Duration::ZERO);
        let parked = parked(&app);
        parked.session.running.store(true, Ordering::Relaxed);
        app.park(parked);
        until(|| app.durable_counts().parked == 0).await;
        assert_eq!(app.durable_counts().evictions, 0);
    }

    /// The generation of the parked session `id`.
    fn generation_of(app: &App, id: &str) -> u64 {
        app.sessions().disconnected[id].generation
    }

    #[tokio::test]
    async fn a_written_checkpoint_drops_the_session_until_it_expires() {
        // Evicted for as long as it lives: long enough to be seen, Miri's
        // slowness included.
        let ttl = Duration::from_millis(if cfg!(miri) { 20_000 } else { 200 });
        let app = durable_app(ttl, Duration::from_secs(60));
        let parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        app.park(parked);
        let generation = generation_of(&app, &id);
        app.complete_eviction(&id, generation, EvictOutcome::Stored { bytes: 10 });
        let counts = app.durable_counts();
        assert_eq!(
            (
                counts.parked,
                counts.evicted,
                counts.evictions,
                counts.bytes_written
            ),
            (0, 1, 1, 10)
        );
        // Dropped from memory: no longer counts against occupancy (FR-2).
        assert_eq!(app.session_state(&id), Some("evicted"));
        assert!(
            app.reconnect(&id, "").await.is_none(),
            "it comes back from its checkpoint"
        );
        until(|| app.durable_counts().evicted == 0).await;
        assert_eq!(app.session_state(&id), None);
    }

    #[tokio::test]
    async fn a_checkpoint_too_large_ends_the_session_and_a_failure_keeps_it() {
        let app = durable_app(Duration::from_secs(60), Duration::from_secs(60));
        let large = parked(&app);
        let id = Arc::clone(large.session.id());
        app.park(large);
        let generation = generation_of(&app, &id);
        app.complete_eviction(&id, generation, EvictOutcome::TooLarge { bytes: 99 });
        assert_eq!(app.durable_counts().too_large, 1);
        assert!(app.reconnect(&id, "").await.is_none());

        let kept = parked(&app);
        let kept_id = Arc::clone(kept.session.id());
        app.park(kept);
        let kept_generation = generation_of(&app, &kept_id);
        app.complete_eviction(&kept_id, kept_generation, EvictOutcome::Failed);
        // The store failed: the session waits in memory, as without one.
        assert_eq!(app.durable_counts().parked, 1);
        assert!(app.reconnect(&kept_id, "").await.is_some());
        // A write that outlived the session's generation changes nothing.
        let again = parked(&app);
        let again_id = Arc::clone(again.session.id());
        app.park(again);
        let stale = generation_of(&app, &again_id) + 1;
        app.complete_eviction(&again_id, stale, EvictOutcome::Stored { bytes: 1 });
        assert_eq!(app.durable_counts().evictions, 0);
        assert_eq!(app.durable_counts().parked, 1);
    }

    #[tokio::test]
    async fn restores_and_their_refusals_are_counted() {
        let app = durable_app(Duration::from_secs(60), Duration::from_secs(60));
        app.count_resume(10);
        app.count_resume(5);
        app.count_resume_refused("signature".to_owned());
        let counts = app.durable_counts();
        assert_eq!(counts.resumes.get("store"), Some(&2));
        assert_eq!(counts.bytes_read, 15);
        assert_eq!(counts.refused.get("signature"), Some(&1));
    }

    #[tokio::test(start_paused = true)]
    async fn a_slow_finalizer_must_finish_before_the_state_is_restored() {
        let app = durable_app(Duration::from_secs(60), Duration::ZERO);
        let id: Arc<str> = "finalizing".into();
        let (finish, ended) = oneshot::channel();
        let expires_at = tokio::time::Instant::now() + Duration::from_secs(60);
        let expiry = app.expire_evicted(&id, expires_at);
        app.sessions().evicted.insert(
            Arc::clone(&id),
            EvictedSession {
                ended: Some(ended),
                _expiry: SessionExpiry(expiry.abort_handle()),
            },
        );
        assert!(!app.protocol_wait_ended(&id).await);
        assert_eq!(app.session_state(&id), Some("evicted"));
        finish.send(()).unwrap();
        assert!(app.protocol_wait_ended(&id).await);
        assert_eq!(app.session_state(&id), None);
    }

    #[tokio::test]
    async fn a_restored_reply_abandoned_in_the_channel_parks_its_session() {
        let app = Arc::new(App::new("app.py"));
        let parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        let (reply, received) = oneshot::channel();
        assert!(
            reply
                .send(ResumeDelivery {
                    app: Arc::clone(&app),
                    parked: Some(parked)
                })
                .is_ok()
        );
        drop(received);
        assert!(app.reconnect(&id, "").await.is_some());
    }

    #[tokio::test]
    async fn a_session_that_ends_with_its_connection_is_forgotten() {
        let app = Arc::new(App::new("app.py"));
        let connected = parked(&app);
        let id = Arc::clone(connected.session.id());
        let _takeovers = app.activate(Arc::clone(&id), connected.session.client_handle());
        assert!(app.is_active_session(&id));
        app.end_connected(&id);
        assert!(!app.is_active_session(&id));
    }

    #[tokio::test]
    async fn without_a_store_nothing_is_written() {
        let app =
            Arc::new(App::new("app.py").with_disconnected_session_ttl(Duration::from_secs(60)));
        app.attach_runner(Arc::new(no_output));
        let parked = parked(&app);
        let id = Arc::clone(parked.session.id());
        app.park(parked);
        tokio::time::sleep(Duration::from_millis(50)).await;
        app.shutdown_handle().shutdown().await;
        assert!(!app.reports_durable_sessions());
        assert_eq!(app.durable_counts().evictions, 0);
        assert!(app.reconnect(&id, "").await.is_none() || app.durable_counts().evictions == 0);
    }

    #[test]
    fn coalescing_background_rerun_preserves_pending_navigation_and_context() {
        let navigation = RerunRequest {
            page_script_hash: "target_page_hash".to_owned(),
            page_name: "target_page".to_owned(),
            context_info: Some(ContextInfo {
                timezone: Some("Europe/Paris".to_owned()),
                ..Default::default()
            }),
            cause: RunCause::Navigation,
            ..Default::default()
        };
        let external = RerunRequest {
            page_script_hash: String::new(),
            page_name: String::new(),
            context_info: None,
            cause: RunCause::External,
            ..Default::default()
        };
        let merged = navigation.coalesce(external);
        assert_eq!(merged.page_script_hash, "target_page_hash");
        assert_eq!(merged.page_name, "target_page");
        assert_eq!(
            merged
                .context_info
                .as_ref()
                .and_then(|c| c.timezone.as_deref()),
            Some("Europe/Paris")
        );
        assert_eq!(merged.cause, RunCause::Navigation);
    }

    /// The runs a fragment's `RerunScript` starts when it carries a storage
    /// report, by cause, fragments and how many widget values they got.
    async fn runs_of_fragment_rerun_with_storage(
        rerun: bool,
    ) -> Vec<(Option<RunCause>, Vec<String>, Option<usize>)> {
        let runs = Arc::new(Mutex::new(Vec::new()));
        let recorded = Arc::clone(&runs);
        let app = Arc::new(App::new("app.py"));
        let (outbox, mut messages) = mpsc::channel(32);
        let session = Session::start(
            app,
            Arc::new(move |run: ScriptRun| {
                recorded.lock().unwrap().push((
                    run.observation().map(|o| o.cause),
                    run.fragment_ids().to_vec(),
                    run.widget_states().map(<[WidgetState]>::len),
                ));
            }),
            outbox,
        );
        let msg = BackMsg {
            blitnoi_client_storage: Some(format!(
                r#"{{"local":{{"k":"v"}},"session":{{}},"rerun":{rerun}}}"#
            )),
            r#type: Some(back_msg::Type::RerunScript(ClientState {
                fragment_id: "frag_1".to_owned(),
                widget_states: Some(WidgetStates {
                    widgets: vec![WidgetState {
                        id: "w1".to_owned(),
                        ..Default::default()
                    }],
                }),
                ..Default::default()
            })),
        };
        session.handle(msg);
        while let Some(bytes) = messages.recv().await {
            if let Ok(decoded) = ForwardMsg::decode(&*bytes)
                && let Some(Type::SessionStatusChanged(status)) = decoded.r#type
                && !status.script_is_running
            {
                break;
            }
        }
        // Long enough for a second, queued run to start, were there one.
        tokio::time::sleep(Duration::from_millis(20)).await;
        runs.lock().unwrap().clone()
    }

    #[tokio::test]
    async fn client_storage_rerun_on_fragment_rerun_script_runs_the_app_once() {
        // The storage asks for the app: one full-app run, with the widgets
        // the browser sent, and no second run queued beside it.
        assert_eq!(
            runs_of_fragment_rerun_with_storage(true).await,
            vec![(Some(RunCause::Start), Vec::new(), Some(1))]
        );
        // A report that asks for nothing leaves the fragment run alone.
        assert_eq!(
            runs_of_fragment_rerun_with_storage(false).await,
            vec![(Some(RunCause::Start), vec!["frag_1".to_owned()], Some(1))]
        );
    }
}
