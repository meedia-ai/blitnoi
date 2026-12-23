// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The boundary between the server and the runtime that executes scripts.
//!
//! The server decides when the script runs. A [`ScriptRunner`] (the Python
//! runtime, in `blitnoi-py`) executes it and reports its elements through a
//! [`ScriptRun`], which streams them to the browser as they are produced.

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::time::{Duration, Instant, SystemTime};

use blitnoi_proto::element;
use blitnoi_proto::streamlit::WidthConfig;
use blitnoi_proto::streamlit::width_config::WidthSpec;
use std::sync::{Arc, Mutex, PoisonError};

use blake2::digest::consts::U16;
use blake2::{Blake2b, Digest as _};
use blitnoi_proto::ContextInfo;

use crate::observe::{RunCause, RunStatus};
use crate::xsrf::hex;
use blitnoi_proto::{
    AppPage, Delta, Element, Exception, ForwardMsg, ForwardMsgMetadata, WidgetState, delta,
    forward_msg,
};
use bytes::Bytes;
use prost::Message as _;
use tokio::sync::mpsc;
use tokio::sync::mpsc::error::TrySendError;

/// Executes the app script.
pub trait ScriptRunner: Send + Sync + 'static {
    /// Runs the script once. Called on a thread where blocking is allowed.
    fn run(&self, run: ScriptRun);

    /// Called once a session has ended and its last run is over, on a thread
    /// where blocking is allowed, so that the runner can forget the session.
    /// `reason` is `Some("shutdown")` when the session ends because the
    /// server stops (`docs/specs/speci_issue_7688.md`, FR-4), `None` when the
    /// runner knows why on its own: its browser gone, or an eviction.
    fn end_session(&self, _session_id: &str, _reason: Option<&str>) {}

    /// The fragments to run, in the order to run them, for a run of
    /// `fragment_ids`; `None` when the browser asked for a single fragment
    /// (`from_browser`) the session no longer has, which drops the request,
    /// as in Streamlit. Called on a thread where blocking is allowed.
    fn plan_fragment_run(
        &self,
        _session_id: &str,
        fragment_ids: &[String],
        _from_browser: bool,
    ) -> Option<Vec<String>> {
        Some(fragment_ids.to_vec())
    }

    /// Makes the file of a download whose data a function gives, when its
    /// button is clicked; returns the file's URL. Called on a thread where
    /// blocking is allowed.
    ///
    /// # Errors
    ///
    /// The message to log when the file cannot be made.
    fn execute_deferred(&self, _session_id: &str, file_id: &str) -> Result<String, String> {
        Err(format!("Deferred file {file_id} not found"))
    }

    /// Rows of a lazy dataframe a session shows, as the browser asks for
    /// them: `limit` rows from `offset`, sorted by a column first when `sort`
    /// names one (and whether it is descending). Returns them as an Arrow IPC
    /// stream, with the offset of the first. Called on a thread where
    /// blocking is allowed.
    ///
    /// # Errors
    ///
    /// The error to tell the browser when the rows cannot be read.
    fn load_dataframe_chunk(
        &self,
        _session_id: &str,
        _source_id: &str,
        _offset: u64,
        _limit: u32,
        _sort: Option<(String, bool)>,
    ) -> Result<(Vec<u8>, u64), String> {
        Err("Dataframe source not found or expired.".to_owned())
    }

    /// Why the page does not offer to install the skill for AI agents, by
    /// Streamlit's names for the reasons; empty when it does, the browser
    /// being on the server's machine. `"hello"`, `"headless"`,
    /// `"welcome_hidden"` and `"unsupported"` hold for as long as the server
    /// runs. Called on a thread where blocking is allowed.
    fn skills_nudge(&self, _main_script_path: &str) -> String {
        "unsupported".to_owned()
    }

    /// The page's one-click install of the skill for AI agents, for a
    /// browser whose address is of class `locality` (`"loopback"`,
    /// `"private"`, `"other"` or `"unknown"`): what to tell of the install.
    /// Called on a thread where blocking is allowed.
    ///
    /// # Errors
    ///
    /// The message the page shows, and its cause by Streamlit's name for it.
    fn install_skills(
        &self,
        _main_script_path: &str,
        _locality: &str,
    ) -> Result<String, (String, String)> {
        Err((
            "No handler registered for payload type: install_skills".to_owned(),
            String::new(),
        ))
    }

    /// The page's "Don't show again" of the offer to install the skill, for
    /// a browser whose address is of class `locality`. Called on a thread
    /// where blocking is allowed.
    ///
    /// # Errors
    ///
    /// The message the page shows.
    fn dismiss_skills_nudge(&self, _locality: &str) -> Result<(), String> {
        Err("No handler registered for payload type: dismiss_skills_nudge".to_owned())
    }

    /// Resolve an immutable registration. Implementations must reject sources
    /// whose revision can no longer be verified, including after runtime loss.
    /// `columns` projects the chunk; empty means every column.
    ///
    /// # Errors
    ///
    /// One of the resolver's outcome codes (`dataframe_revision_changed`,
    /// `dataframe_revision_unavailable`, `dataframe_source_unavailable`,
    /// `invalid_selection`, `resource_exhausted`).
    fn load_dataframe_chunk_revision(
        &self,
        _session_id: &str,
        _source_id: &str,
        _offset: u64,
        _limit: u32,
        _sort: Option<(String, bool)>,
        _columns: Vec<String>,
    ) -> Result<(Vec<u8>, u64), String> {
        Err("dataframe_revision_unavailable".into())
    }

    /// Runs the script once in a session of its own, which no browser sees,
    /// for `server.scriptHealthCheckEnabled`; returns whether it ran without
    /// an uncaught exception. Called on a thread where blocking is allowed.
    fn check_script(&self) -> bool {
        true
    }

    /// Runs the script once in a session of its own, which no browser sees,
    /// as the viewer `user_info`, for the control endpoint's `check`
    /// (`docs/specs/gateway_contract.md`, FR-24). Called on a thread where
    /// blocking is allowed.
    ///
    /// # Errors
    ///
    /// What went wrong, in a line, when the run ended with an uncaught
    /// exception.
    fn check_script_as(&self, _user_info: &str, _remote_ip: Option<&str>) -> Result<(), String> {
        Ok(())
    }

    /// The memory of the caches the runner keeps and of the session states
    /// of `active_session_ids`, for `/_stcore/metrics`. Called on a thread
    /// where blocking is allowed.
    fn cache_stats(&self, _active_session_ids: &[String]) -> crate::metrics::CacheStats {
        crate::metrics::CacheStats::default()
    }

    /// The requests of the shared cache to its store, and whether it
    /// bypasses the store, for `/_stcore/metrics`; `None` without a shared
    /// cache. Called on a thread where blocking is allowed.
    fn storage_stats(&self) -> Option<crate::metrics::StorageStats> {
        None
    }

    /// The background tasks that ended, by status, how many run now, and
    /// the seconds they have run in all, for `/_stcore/metrics`; `None`
    /// until an app starts one (`docs/specs/speci_issue_6687.md`, FR-12).
    /// Called on a thread where blocking is allowed.
    fn task_stats(&self) -> Option<crate::metrics::TaskStats> {
        None
    }

    /// The metrics of each cached function: its lookups, the time it ran,
    /// its evictions and background refreshes, for Streamlit's families, and
    /// its shared-store hits and entries, for the run metrics
    /// (`docs/specs/speci_issue_9159.md`, FR-5). Called on a thread where
    /// blocking is allowed.
    fn cache_metrics(&self) -> Vec<crate::metrics::CacheMetric> {
        Vec::new()
    }

    /// The families of the registries the app gave `bn.ext.metrics`
    /// (`docs/specs/speci_issue_9159.md`, FR-10 to FR-12). Called on a
    /// thread where blocking is allowed, once the app registered one.
    fn app_metric_families(&self) -> Vec<crate::metrics::AppFamily> {
        Vec::new()
    }

    /// Who the viewer of a new connection is, which `st.user` shows, as a
    /// JSON object: from the auth cookie among `headers` when
    /// `cookie_trusted` (the connection carried the XSRF token), and from
    /// the headers of `server.trustedUserHeaders`. Called on a thread where
    /// blocking is allowed.
    fn user_info(&self, _headers: &[(String, String)], _cookie_trusted: bool) -> String {
        "{}".to_owned()
    }

    /// Writes an event of the audit log, with its fields as a JSON object
    /// (`docs/specs/gateway_contract.md`, FR-19): the control endpoint's.
    /// Called on a thread where blocking is allowed.
    fn audit(&self, _event: &str, _fields: &str) {}

    /// Who sent a request of the page, such as one for a media file, as
    /// [`Self::user_info`] tells it of a connection: the request comes from
    /// the page's origin, which it may not name. Called on a thread where
    /// blocking is allowed.
    fn request_user_info(&self, _headers: &[(String, String)]) -> String {
        "{}".to_owned()
    }

    /// The file `filename` of the custom component `name`, which the
    /// browser loads in the component's iframe. Called on a thread where
    /// blocking is allowed.
    fn component_file(&self, _name: &str, _filename: &str) -> ComponentFile {
        ComponentFile::NotFound
    }

    /// The file `filename` of the asset folder of the component v2 `name`.
    /// Called on a thread where blocking is allowed.
    fn bidi_component_file(&self, _name: &str, _filename: &str) -> ComponentFile {
        ComponentFile::NotFound
    }

    /// Answers a request to the agent API's routes (Streamlit 1.67), on a
    /// thread where blocking is allowed: `request.route` is "interact",
    /// "openapi.json" or "mcp". A runner without the API answers 404.
    fn agent_request(&self, _request: &crate::agent::AgentRequest) -> AuthResponse {
        AuthResponse {
            status: 404,
            ..AuthResponse::default()
        }
    }

    /// Answers a request to an endpoint of `st.login`: `route` is `login`,
    /// `logout` or `callback`, `query` the request's query string. Called on
    /// a thread where blocking is allowed.
    fn auth_request(
        &self,
        _route: &str,
        _query: &str,
        _headers: &[(String, String)],
    ) -> AuthResponse {
        AuthResponse {
            status: 404,
            headers: Vec::new(),
            body: b"Not Found".to_vec(),
        }
    }

    /// Answers a request to a sign-in page of Blitnoï's own, below
    /// `/_blitnoi/auth/` (`docs/specs/speci_issue_8518.md`, FR-6): `route` is
    /// `login`, `password` or `reset`, `body` the form a `POST` carries, and
    /// `remote_ip` the browser's address, which throttling counts. Called
    /// on a thread where blocking is allowed.
    fn auth_page(
        &self,
        _route: &str,
        _method: &str,
        _query: &str,
        _headers: &[(String, String)],
        _body: &[u8],
        _remote_ip: &str,
    ) -> AuthResponse {
        AuthResponse {
            status: 404,
            headers: Vec::new(),
            body: b"Not Found".to_vec(),
        }
    }

    /// Whether the cookies among `headers` name a viewer who signed in,
    /// which the gate of `blitnoi.auth.required` asks (FR-24). Called on a
    /// thread where blocking is allowed.
    fn has_identity(&self, _headers: &[(String, String)]) -> bool {
        false
    }

    /// What the sign-in providers count, for `/_stcore/metrics`; `None`
    /// until a provider is in use (FR-26). Called on a thread where
    /// blocking is allowed.
    fn auth_stats(&self) -> Option<crate::auth::AuthStats> {
        None
    }

    /// Acquire a durable protocol lease. Called on a blocking worker, before
    /// a new stored session accepts work. The duration is a local deadline.
    ///
    /// # Errors
    ///
    /// Whether the lease is refused, or the store does not answer.
    fn protocol_begin(
        &self,
        _id: &str,
        _viewer: &str,
        _ticket: &str,
        _tab: &str,
        _build: &str,
    ) -> Result<(u64, Duration), LeaseRefused> {
        Err(LeaseRefused::Lost)
    }

    /// Renew the lease, whose new duration it returns.
    ///
    /// # Errors
    ///
    /// Whether the lease is lost, or the store does not answer, which leaves
    /// the lease as it was, to renew again until its deadline.
    fn protocol_renew(&self, _id: &str, _fence: u64) -> Result<Duration, LeaseRefused> {
        Err(LeaseRefused::Lost)
    }

    /// Capture permitted Python state at the caller's idle runtime barrier and
    /// atomically publish it with this self-contained protocol checkpoint.
    fn protocol_save(
        &self,
        _id: &str,
        _fence: u64,
        _checkpoint: &[u8],
        _release: bool,
        _ttl: Duration,
    ) -> EvictOutcome {
        EvictOutcome::Failed
    }

    /// Verify possession and atomically acquire ownership before installing
    /// Python state. Callback registries are rebuilt by the following run.
    ///
    /// # Errors
    ///
    /// Why the session does not come back.
    fn protocol_restore(
        &self,
        _id: &str,
        _viewer: &str,
        _ticket: &str,
        _tab: &str,
        _build: &str,
    ) -> Result<ProtocolResume, RestoreRefused> {
        Err(RestoreRefused::Missing)
    }

    /// A new session replaces one its browser named, which no longer
    /// exists: its first run tells the app the viewer's state was lost
    /// (`docs/specs/speci_issue_1628.md`, FR-1). Called on a thread where
    /// blocking is allowed.
    fn mark_expired(&self, _session_id: &str) {}
}

pub struct ProtocolResume {
    pub checkpoint: Bytes,
    pub fence: u64,
    pub lease: Duration,
    pub page_script_hash: String,
}

impl std::fmt::Debug for ProtocolResume {
    /// The checkpoint's size, not its bytes.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ProtocolResume")
            .field("checkpoint", &self.checkpoint.len())
            .field("fence", &self.fence)
            .field("lease", &self.lease)
            .field("page_script_hash", &self.page_script_hash)
            .finish()
    }
}

/// What writing a session to the store did.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EvictOutcome {
    /// The state is in the store, in `bytes`.
    Stored { bytes: u64 },
    /// The state is larger than the store may take: the session ends.
    TooLarge { bytes: u64 },
    /// The store failed, or refused a value: the session stays in memory.
    Failed,
}

/// Why a session has no new lease (`docs/specs/session_protocol.md`, S-25).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LeaseRefused {
    /// Another owner has the session, or its lease ended: it must stop.
    Lost,
    /// The store did not answer: a lease that has not ended still holds.
    Unavailable,
}

/// Why a session does not come back from its checkpoint
/// (`docs/specs/speci_issue_6602.md`, FR-9).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RestoreRefused {
    /// The store holds nothing current for the session.
    Missing,
    /// The checkpoint was there, but may not be restored, for `reason`.
    Refused { reason: String },
}

/// The file of a custom component a browser asks for.
#[derive(Clone, Debug)]
pub enum ComponentFile {
    /// No component of that name serves files.
    NotFound,
    /// The path could reach outside the component's folder.
    BadRequest,
    /// The file, and its content type, as Python's `mimetypes` guesses it.
    File { path: String, content_type: String },
}

/// The response to a request to an endpoint of `st.login`.
#[derive(Clone, Debug, Default)]
pub struct AuthResponse {
    pub status: u16,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

impl<F> ScriptRunner for F
where
    F: Fn(ScriptRun) + Send + Sync + 'static,
{
    fn run(&self, run: ScriptRun) {
        self(run);
    }
}

/// A rerun the script asked for, with `st.rerun()`: of the whole app, or of
/// fragments.
#[derive(Clone, Debug, Default, PartialEq)]
pub(crate) struct ScriptRerun {
    /// The fragments to run; none for the whole app.
    pub(crate) fragment_ids: Vec<String>,
    /// Whether the rerun targets fragments, which then stop the run in
    /// progress as a whole-app rerun does.
    pub(crate) fragment_scoped: bool,
    /// The page `st.switch_page` asked for; none to stay on the page.
    pub(crate) page_script_hash: Option<String>,
    /// The widget values to run with; none to keep the values as they are.
    pub(crate) widget_states: Option<Vec<WidgetState>>,
    /// The events of an interaction whose callbacks have already run, which
    /// the run applies on top of its widget values without calling them
    /// again, so that the script body still sees them.
    pub(crate) replay_trigger_states: Option<Vec<WidgetState>>,
}

impl ScriptRerun {
    /// Both reruns in one, as Streamlit merges them: the whole app if either
    /// is, else the fragments of both.
    pub(crate) fn merge(self, newer: Self) -> Self {
        let full_app = self.is_full_app() || newer.is_full_app();
        let page_script_hash = newer.page_script_hash.or(self.page_script_hash);
        // The widget values of the rerun that has them.
        let widget_states = newer.widget_states.or(self.widget_states);
        let replay_trigger_states =
            merge_replay_triggers(self.replay_trigger_states, newer.replay_trigger_states);
        if full_app {
            return Self {
                page_script_hash,
                widget_states,
                replay_trigger_states,
                ..Self::default()
            };
        }
        let mut fragment_ids = self.fragment_ids;
        for fragment_id in newer.fragment_ids {
            if !fragment_ids.contains(&fragment_id) {
                fragment_ids.push(fragment_id);
            }
        }
        Self {
            fragment_ids,
            fragment_scoped: self.fragment_scoped || newer.fragment_scoped,
            page_script_hash,
            widget_states,
            replay_trigger_states,
        }
    }

    pub(crate) const fn is_full_app(&self) -> bool {
        self.fragment_ids.is_empty() && !self.fragment_scoped
    }
}

/// The events to replay of both reruns: their union, where the newer value
/// of an event wins. Only events that hold something are kept: the others
/// have nothing for the script body to see.
pub(crate) fn merge_replay_triggers(
    older: Option<Vec<WidgetState>>,
    newer: Option<Vec<WidgetState>>,
) -> Option<Vec<WidgetState>> {
    let mut merged: Vec<WidgetState> = Vec::new();
    for states in [older, newer] {
        for state in states.into_iter().flatten() {
            if !crate::session::is_event(&state) {
                continue;
            }
            match merged.iter_mut().find(|kept| kept.id == state.id) {
                Some(kept) => *kept = state,
                None => merged.push(state),
            }
        }
    }
    (!merged.is_empty()).then_some(merged)
}

/// Waits for `future` on the calling thread, which parks meanwhile: as a
/// blocking channel send does, without a runtime.
fn block_on<F>(future: F) -> F::Output
where
    F: Future,
{
    struct Unpark(std::thread::Thread);
    impl std::task::Wake for Unpark {
        fn wake(self: Arc<Self>) {
            self.0.unpark();
        }
        fn wake_by_ref(self: &Arc<Self>) {
            self.0.unpark();
        }
    }
    let waker = std::task::Waker::from(Arc::new(Unpark(std::thread::current())));
    let mut context = std::task::Context::from_waker(&waker);
    let mut future = std::pin::pin!(future);
    loop {
        if let std::task::Poll::Ready(output) = future.as_mut().poll(&mut context) {
            return output;
        }
        std::thread::park();
    }
}

/// Why a run happened and when, on the wall clock, for its trace.
#[derive(Clone, Copy, Debug)]
pub struct RunObservation {
    pub cause: RunCause,
    /// When the run was asked for.
    pub requested: SystemTime,
    /// When it started waiting in the scheduler's line, if it had to.
    pub queued: Option<SystemTime>,
    /// When it got its turn.
    pub admitted: SystemTime,
}

/// Signals between a run in progress and its session.
#[derive(Default)]
pub(crate) struct RunControl {
    /// The browser asked for a newer run: this one should stop.
    interrupted: AtomicBool,
    /// Wakes a run that waits for room in the browser's queue once it is
    /// interrupted.
    interrupts: tokio::sync::Notify,
    /// Optional wakeup of a native async run. Never called with this lock held.
    async_interrupt: Mutex<Option<Arc<dyn Fn() + Send + Sync>>>,
    /// The rerun the script asked for, if it did.
    rerun: Mutex<Option<ScriptRerun>>,
    /// Why the script did not compile, if it did not: the run stops before
    /// it starts, and the browser shows the exception in a dialog.
    compile_error: Mutex<Option<Exception>>,
    /// Whether a newer run interrupted this one, rather than the browser's
    /// departure or the server's shutdown.
    superseded: AtomicBool,
    /// Whether something other than a newer run interrupted this one.
    forced: AtomicBool,
    /// Whether the run is calling the callbacks of the events it brought.
    callbacks: AtomicBool,
    /// How the runner says the run ended, and the URL path of the page it
    /// ran, for the run metrics (`docs/specs/speci_issue_9159.md`, FR-3).
    outcome: Mutex<Option<(RunStatus, String)>>,
}

impl RunControl {
    pub(crate) fn take_compile_error(&self) -> Option<Exception> {
        self.compile_error
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take()
    }

    pub(crate) fn interrupt(&self) {
        self.forced.store(true, Ordering::Release);
        self.raise();
    }

    fn raise(&self) {
        self.interrupted.store(true, Ordering::Release);
        self.interrupts.notify_waiters();
        let wake = self
            .async_interrupt
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        if let Some(wake) = wake {
            wake();
        }
    }

    fn set_async_interrupt(&self, wake: Option<Arc<dyn Fn() + Send + Sync>>) {
        let mut slot = self
            .async_interrupt
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        *slot = wake;
        let pending = if self.interrupted.load(Ordering::Acquire) {
            slot.take()
        } else {
            None
        };
        drop(slot);
        if let Some(interrupt) = pending {
            interrupt();
        }
    }

    pub(crate) fn is_interrupted(&self) -> bool {
        self.interrupted.load(Ordering::Relaxed)
    }

    /// A newer run interrupts this one.
    pub(crate) fn supersede(&self) {
        self.superseded.store(true, Ordering::Relaxed);
        self.raise();
    }

    /// Whether the script stops at its next command or use of the session's
    /// state. A run that a newer one replaces first finishes the callbacks
    /// of the events it brought: the newer run brings its own events, not
    /// these, and a click cut short there would be lost (S-19).
    pub(crate) fn stops(&self) -> bool {
        self.interrupted.load(Ordering::Acquire)
            && (self.forced.load(Ordering::Acquire) || !self.callbacks.load(Ordering::Acquire))
    }

    /// The run starts, or has finished, calling its callbacks.
    fn set_callbacks(&self, running: bool) {
        self.callbacks.store(running, Ordering::Release);
    }

    /// How the runner said the run ended, and its page; `None` when it did
    /// not say.
    pub(crate) fn take_outcome(&self) -> Option<(RunStatus, String)> {
        self.outcome
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take()
    }

    /// Whether the script's compilation failed.
    pub(crate) fn has_compile_error(&self) -> bool {
        self.compile_error
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .is_some()
    }

    /// Queues `encoded` once the browser made room for it, unless the run
    /// is interrupted first: a browser that went away reads nothing until
    /// it comes back, and the run would wait for it that long. Returns
    /// whether the message went out.
    fn send_unless_interrupted(&self, outbox: &mpsc::Sender<Bytes>, encoded: Bytes) -> bool {
        block_on(async {
            loop {
                let interrupted = self.interrupts.notified();
                tokio::pin!(interrupted);
                // Registered before the check: an interruption in between
                // wakes it.
                interrupted.as_mut().enable();
                if self.stops() {
                    return false;
                }
                tokio::select! {
                    biased;
                    // One that does not stop the run yet is checked again.
                    () = interrupted => {}
                    permit = outbox.reserve() => {
                        return permit.map(|permit| permit.send(encoded)).is_ok();
                    }
                }
            }
        })
    }

    pub(crate) fn requested_rerun(&self) -> Option<ScriptRerun> {
        self.rerun
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }
}

/// The largest message for the browser, `server.maxMessageSize`.
static MAX_MESSAGE_BYTES: AtomicUsize = AtomicUsize::new(crate::DEFAULT_MAX_MESSAGE_BYTES);

/// Sets the largest message for the browser: larger deltas become an error.
pub(crate) fn set_max_message_size(bytes: usize) {
    MAX_MESSAGE_BYTES.store(bytes, Ordering::Relaxed);
}

/// Python's `str` of a float, as Streamlit's message writes the limit.
fn python_float(value: f64) -> String {
    if value.fract() == 0.0 && value.abs() < 1e16 {
        format!("{value:.1}")
    } else {
        format!("{value}")
    }
}

/// `element` showing Streamlit's `MessageSizeError`, instead of a delta too
/// large to send, with Blitnoï where it names the framework
/// (`extensions_policy.md`, P-4).
fn message_size_error(mut element: Element, size: usize, max_size: usize) -> Element {
    #[expect(
        clippy::cast_precision_loss,
        clippy::as_conversions,
        reason = "megabytes shown with one decimal"
    )]
    let (size_mb, max_mb) = (size as f64 / 1e6, max_size as f64 / 1e6);
    let message = format!(
        "**Data of size {size_mb:.1} MB exceeds the message size limit of\n{} MB.**\n\n\
         This is often caused by a large chart or dataframe. Please decrease the amount of \
         data sent\nto the browser, or increase the limit by setting the config option \
         `server.maxMessageSize`.\n[Click here to learn more about config options]\
         (https://docs.streamlit.io/develop/api-reference/configuration/config.toml).\n\n\
         _Note that increasing the limit may lead to long loading times and large memory \
         consumption\nof the client's browser and the Blitnoï server._",
        python_float(max_mb)
    );
    element.r#type = Some(element::Type::Exception(Exception {
        r#type: "MessageSizeError".to_owned(),
        message,
        message_is_markdown: true,
        is_streamlit_exception: true,
        width_config: Some(WidthConfig {
            width_spec: Some(WidthSpec::UseStretch(true)),
        }),
        ..Default::default()
    }));
    element
}

/// What a session knows of its pages, which `st.navigation` tells it: the
/// pages browsers get with its runs, and the page it is on.
#[derive(Default)]
pub(crate) struct SessionPages {
    /// The pages `st.navigation` registered, if it ran.
    pub(crate) pages: Option<Vec<AppPage>>,
    pub(crate) current_page_script_hash: String,
}

/// What became of a delta a replicated session's run handed over
/// ([`RunSender::hand_delta_for_page_sized`]).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Handed {
    Taken,
    /// Taken, and the replica holds enough: ingest it
    /// ([`RunSender::take_up_handed`]), the interpreter detached.
    Full,
    /// Refused, as a publication is: the session has failed, or the run
    /// spent its budget; the script stops.
    Refused,
}

/// What a run needs to send deltas. Unlike the run itself, it can go to
/// another thread, such as the one that shows a spinner after a delay.
#[derive(Clone)]
pub struct RunSender {
    /// Encoded `ForwardMsg`s for the browser.
    outbox: crate::session_output::Output,
    /// The page whose elements the script sends now, which tags them.
    active_script_hash: Arc<Mutex<Arc<str>>>,
    control: Arc<RunControl>,
    /// The session, whose page an in-app snapshot may keep.
    session_id: Arc<str>,
    /// The session's built-in texts waiting for a message to carry them.
    texts: PendingTexts,
}

/// Streamlit's built-in texts in a session's language, as a JSON object from
/// each English text to its translation, which the next message to the
/// browser carries to the patched frontend (Blitnoï extension,
/// `docs/specs/speci_issue_1353.md`, FR-21). The session and its runs share it.
pub(crate) type PendingTexts = Arc<Mutex<Option<String>>>;

/// The built-in texts waiting for a message, which the caller's message
/// then carries: once.
pub(crate) fn take_texts(texts: &PendingTexts) -> Option<String> {
    texts.lock().unwrap_or_else(PoisonError::into_inner).take()
}

fn to_u64(value: usize) -> u64 {
    u64::try_from(value).unwrap_or(u64::MAX)
}

fn varint_len(value: usize) -> usize {
    prost::encoding::encoded_len_varint(to_u64(value))
}

fn str_field_len(tag: u32, value: &str) -> usize {
    prost::encoding::key_len(tag)
        .saturating_add(varint_len(value.len()))
        .saturating_add(value.len())
}

impl std::fmt::Debug for RunSender {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RunSender")
            .field("session_id", &self.session_id)
            .finish_non_exhaustive()
    }
}

impl RunSender {
    fn active_script_hash_arc(&self) -> Arc<str> {
        Arc::clone(
            &self
                .active_script_hash
                .lock()
                .unwrap_or_else(PoisonError::into_inner),
        )
    }

    fn active_script_hash(&self) -> String {
        self.active_script_hash_arc().to_string()
    }

    /// Sets the page whose elements the script sends now: the main
    /// script's, or that of the page it runs.
    pub fn set_active_script_hash(&self, page_script_hash: String) {
        *self
            .active_script_hash
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Arc::from(page_script_hash);
    }

    /// Installs the async run's wakeup, including an interruption that raced registration.
    pub fn set_async_interrupt(&self, wake: Option<Arc<dyn Fn() + Send + Sync>>) {
        self.control.set_async_interrupt(wake);
    }

    /// Whether the script stops now: the browser asked for a newer run,
    /// once the callbacks of this one's events are over, or left.
    #[must_use]
    pub fn interrupted(&self) -> bool {
        self.control.stops()
    }

    /// The run starts, or has finished, calling the callbacks of the events
    /// it brought, which a newer run waits for.
    pub fn set_callbacks(&self, running: bool) {
        self.control.set_callbacks(running);
    }

    /// Asks for another run once this one has ended, for `st.rerun()`: of
    /// `fragment_ids`, or of the whole app when there are none.
    /// `fragment_scoped` reruns of fragments stop the run in progress. The
    /// run gets `widget_states`, if any, and replays `replay_trigger_states`
    /// on top of them without calling their callbacks again.
    pub fn request_rerun(
        &self,
        fragment_ids: Vec<String>,
        fragment_scoped: bool,
        page_script_hash: Option<String>,
        widget_states: Option<Vec<WidgetState>>,
        replay_trigger_states: Option<Vec<WidgetState>>,
    ) {
        let requested = ScriptRerun {
            fragment_ids,
            fragment_scoped,
            page_script_hash,
            widget_states,
            replay_trigger_states,
        };
        let mut rerun = self
            .control
            .rerun
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        *rerun = Some(match rerun.take() {
            Some(earlier) => earlier.merge(requested),
            None => requested,
        });
    }

    /// Sends `delta` to the browser, for the place `delta_path` names: the
    /// root container (0 for the main area), the indices of the blocks that
    /// contain it, then its own index, as Streamlit's cursors compute them.
    ///
    /// Blocks while the browser is behind, so that a fast script cannot pile
    /// up output. Returns `false` once the browser has disconnected, after
    /// which the script should stop.
    ///
    /// # Panics
    ///
    /// When called from an async context, like any blocking channel send.
    /// A delta sent by a fragment carries its ID, which tells the browser
    /// what a fragment run replaces.
    pub fn add_delta(&self, delta_path: Vec<u32>, delta: delta::Type, fragment_id: &str) -> bool {
        self.add_delta_for_page(delta_path, delta, fragment_id, None)
    }

    /// Whether the session consumes typed state instead of encoded messages on a channel.
    #[must_use]
    pub const fn is_replicated(&self) -> bool {
        self.outbox.replica().is_some()
    }

    /// Publish a typed delta directly into replication, avoiding the otherwise
    /// redundant `ForwardMsg` encode/decode of large tables and documents.
    pub fn add_delta_for_page(
        &self,
        path: Vec<u32>,
        delta: delta::Type,
        fragment: &str,
        page: Option<&str>,
    ) -> bool {
        self.add_delta_for_page_sized(path, delta, fragment, page, None)
    }

    /// Like [`Self::add_delta_for_page`], reusing `delta_type_len` when the
    /// caller has already measured `delta.encoded_len()`.
    pub fn add_delta_for_page_sized(
        &self,
        path: Vec<u32>,
        delta: delta::Type,
        fragment: &str,
        page: Option<&str>,
        delta_type_len: Option<usize>,
    ) -> bool {
        if self.is_replicated() {
            let (message, size) =
                self.delta_message_for_page_sized(path, delta, fragment, page, delta_type_len);
            self.publish_replicated(message, Some(size))
        } else {
            self.send_encoded(self.encode_delta_for_page_sized(
                path,
                delta,
                fragment,
                page,
                delta_type_len,
            ))
        }
    }

    /// Like [`Self::add_delta_for_page`], with the command's description for
    /// the agent API in the message's metadata (`agent_props`), as Streamlit
    /// 1.67 sends it: only sessions of the agent API describe their
    /// elements, which therefore go through the plain encoding.
    pub fn add_described_delta_for_page(
        &self,
        path: Vec<u32>,
        delta: delta::Type,
        fragment: &str,
        page: Option<&str>,
        agent_props: String,
    ) -> bool {
        let (mut message, _) = self.delta_message_for_page_sized(path, delta, fragment, page, None);
        if let Some(metadata) = message.metadata.as_mut() {
            metadata.agent_props = Some(agent_props);
        }
        if self.is_replicated() {
            self.publish_replicated(message, None)
        } else {
            self.send_encoded(self.encode(message))
        }
    }

    /// Publishes `message`, whose encoded size is `size` when the caller
    /// measured it already: the replica reserves by it, and measuring a
    /// message again is a walk of its element.
    fn publish_replicated(&self, message: ForwardMsg, size: Option<usize>) -> bool {
        let (message, size) = self.replicated_message(message, size);
        self.outbox
            .replica()
            .is_some_and(|replica| replica.publish_sized(message, size))
    }

    /// `message` with what goes along with the session's output, and its
    /// size when that left it unchanged.
    fn replicated_message(
        &self,
        mut message: ForwardMsg,
        size: Option<usize>,
    ) -> (ForwardMsg, Option<usize>) {
        message.blitnoi_texts = take_texts(&self.texts);
        message.blitnoi_client_storage =
            crate::client_storage::client_storage().take_outgoing(&self.session_id);
        let size = size.filter(|_| {
            message.blitnoi_texts.is_none() && message.blitnoi_client_storage.is_none()
        });
        let pages = crate::snapshots::pages();
        if pages.is_recording(&self.session_id) {
            pages.record(&self.session_id, &message.encode_to_vec().into());
        }
        (message, size)
    }

    /// Hands a delta to a replicated session without ingesting it, as
    /// [`Self::add_delta_for_page_sized`] would: the replica's next lock
    /// does, on the connection's thread most often. What the run does with
    /// the interpreter attached stays the cost of building the message.
    pub fn hand_delta_for_page_sized(
        &self,
        path: Vec<u32>,
        delta: delta::Type,
        fragment: &str,
        page: Option<&str>,
        delta_type_len: Option<usize>,
    ) -> Handed {
        let Some(replica) = self.outbox.replica() else {
            return Handed::Refused;
        };
        let (message, size) =
            self.delta_message_for_page_sized(path, delta, fragment, page, delta_type_len);
        let (message, size) = self.replicated_message(message, Some(size));
        replica.hand(message, size)
    }

    /// Ingests the deltas this run handed over; whether its output is
    /// still taken.
    #[must_use]
    pub fn take_up_handed(&self) -> bool {
        self.outbox
            .replica()
            .is_some_and(|replica| replica.take_up())
    }

    /// The message [`Self::add_delta`] sends, encoded: `delta` for the place
    /// `delta_path` names, or an error in its place when it is too large.
    #[must_use]
    pub fn encode_delta(
        &self,
        delta_path: Vec<u32>,
        delta: delta::Type,
        fragment_id: &str,
    ) -> Bytes {
        self.encode_delta_for_page_sized(delta_path, delta, fragment_id, None, None)
    }

    /// Encodes a delta using task-local page identity when supplied by the runner.
    #[must_use]
    pub fn encode_delta_for_page(
        &self,
        delta_path: Vec<u32>,
        delta: delta::Type,
        fragment_id: &str,
        page_script_hash: Option<&str>,
    ) -> Bytes {
        self.encode_delta_for_page_sized(delta_path, delta, fragment_id, page_script_hash, None)
    }

    /// Like [`Self::encode_delta_for_page`], reusing `delta_type_len` when the
    /// caller has already measured `delta.encoded_len()`.
    #[must_use]
    pub fn encode_delta_for_page_sized(
        &self,
        delta_path: Vec<u32>,
        delta: delta::Type,
        fragment_id: &str,
        page_script_hash: Option<&str>,
        delta_type_len: Option<usize>,
    ) -> Bytes {
        self.encode(
            self.delta_message_for_page_sized(
                delta_path,
                delta,
                fragment_id,
                page_script_hash,
                delta_type_len,
            )
            .0,
        )
    }

    /// The message [`Self::add_delta`] sends and its encoded size.
    fn delta_message_for_page_sized(
        &self,
        delta_path: Vec<u32>,
        delta: delta::Type,
        fragment_id: &str,
        page_script_hash: Option<&str>,
        delta_type_len: Option<usize>,
    ) -> (ForwardMsg, usize) {
        let active_script_hash =
            page_script_hash.map_or_else(|| self.active_script_hash(), str::to_owned);
        let delta_type_len = delta_type_len.unwrap_or_else(|| delta.encoded_len());
        let fragment_len = if fragment_id.is_empty() {
            0
        } else {
            str_field_len(8, fragment_id)
        };
        let delta_len = delta_type_len.saturating_add(fragment_len);
        let payload_len = 1_usize
            .saturating_add(varint_len(delta_len))
            .saturating_add(delta_len);
        let path_len = prost::encoding::uint32::encoded_len_packed(2, &delta_path);
        let active_hash_len = if active_script_hash.is_empty() {
            0
        } else {
            str_field_len(4, active_script_hash.as_str())
        };
        let meta_body_len = path_len.saturating_add(active_hash_len);
        let meta_len = 1_usize
            .saturating_add(varint_len(meta_body_len))
            .saturating_add(meta_body_len);
        let size = payload_len.saturating_add(meta_len);
        let mut message = ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                delta_path,
                active_script_hash,
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::Delta(Delta {
                r#type: Some(delta),
                fragment_id: fragment_id.to_owned(),
            })),
            ..Default::default()
        };
        let max_size = MAX_MESSAGE_BYTES.load(Ordering::Relaxed);
        if size > max_size {
            // As in Streamlit, the browser gets an error in its place.
            crate::log::log(
                crate::log::Level::Warning,
                &format!(
                    "Websocket message size limit exceeded. Showing error to the user: \
                     {size} bytes over {max_size}."
                ),
            );
            // Streamlit writes the error into the delta's element, which
            // keeps its other fields; any other delta becomes an element.
            let element = match message.r#type.take() {
                Some(forward_msg::Type::Delta(Delta {
                    r#type: Some(delta::Type::NewElement(element)),
                    ..
                })) => element,
                _ => Element::default(),
            };
            message.r#type = Some(forward_msg::Type::Delta(Delta {
                r#type: Some(delta::Type::NewElement(message_size_error(
                    element, size, max_size,
                ))),
                fragment_id: fragment_id.to_owned(),
            }));
            let error_size = message.encoded_len();
            return (message, error_size);
        }
        (message, size)
    }

    /// Encodes a message of the run, with what goes along with the
    /// session's output. For the sessions of the agent API and of tests, its
    /// type comes first, as Streamlit's run context encodes it: their readers
    /// tell a delta from its first byte without decoding it, and protobuf
    /// lets fields come in any order.
    fn encode(&self, mut message: ForwardMsg) -> Bytes {
        message.blitnoi_texts = take_texts(&self.texts);
        if self.outbox.replica().is_some() {
            message.blitnoi_client_storage =
                crate::client_storage::client_storage().take_outgoing(&self.session_id);
            return message.encode_to_vec().into();
        }
        let payload = ForwardMsg {
            r#type: message.r#type.take(),
            ..Default::default()
        };
        let mut encoded =
            Vec::with_capacity(payload.encoded_len().saturating_add(message.encoded_len()));
        payload.encode_raw(&mut encoded);
        message.encode_raw(&mut encoded);
        let encoded = Bytes::from(encoded);
        crate::snapshots::pages().record(&self.session_id, &encoded);
        encoded
    }

    /// Queues an encoded message for the browser if there is room: `Ok`
    /// with whether it went out, which it does not once the browser is
    /// gone, or `Err` with the message while the browser is behind.
    ///
    /// # Errors
    ///
    /// The message, when the queue is full.
    pub fn try_send_encoded(&self, encoded: Bytes) -> Result<bool, Bytes> {
        match self.outbox.try_send(encoded) {
            Ok(()) => Ok(true),
            Err(TrySendError::Closed(_)) => Ok(false),
            Err(TrySendError::Full(encoded)) => Err(encoded),
        }
    }

    /// Queues an encoded message for the browser, waiting while it is
    /// behind; returns `false` once it is gone.
    ///
    /// # Panics
    ///
    /// When called from an async context, like any blocking channel send.
    #[must_use]
    pub fn send_encoded(&self, encoded: Bytes) -> bool {
        match self.try_send_encoded(encoded) {
            Ok(sent) => sent,
            Err(encoded) => {
                // The run waits on the browser, and lets another go.
                let _outside = crate::scheduler::waiting_outside();
                self.control.send_unless_interrupted(&self.outbox, encoded)
            }
        }
    }

    /// Gives Streamlit's built-in texts in the session's language, as a JSON
    /// object, to the next message the browser gets (Blitnoï extension,
    /// `docs/specs/speci_issue_1353.md`, FR-21).
    pub fn set_texts(&self, texts: String) {
        *self.texts.lock().unwrap_or_else(PoisonError::into_inner) = Some(texts);
    }

    /// Sends a message that is not a delta, such as the timer of a fragment
    /// that reruns on its own; blocks and fails as [`Self::add_delta`] does.
    pub fn send_message(&self, message: forward_msg::Type) -> bool {
        let message = ForwardMsg {
            // As Streamlit's script run context tags every message it sends.
            metadata: Some(ForwardMsgMetadata {
                active_script_hash: self.active_script_hash(),
                ..Default::default()
            }),
            r#type: Some(message),
            ..Default::default()
        };
        if self.is_replicated() {
            return self.publish_replicated(message, None);
        }
        // Encoding here spreads the work over the threads running scripts.
        let encoded = self.encode(message);
        self.send_encoded(encoded)
    }
}

/// One execution of the script, as the browser sees it.
pub struct ScriptRun {
    sender: RunSender,
    /// Why the run happened, and when, for its trace
    /// (`docs/specs/speci_issue_9159.md`, FR-15).
    observation: Option<RunObservation>,
    session_id: Arc<str>,
    widget_states: Option<Vec<WidgetState>>,
    query_string: Option<String>,
    fragment_ids: Vec<String>,
    main_script_hash: String,
    /// The page the run starts on, and the page the browser asked for, by
    /// hash or URL path.
    page_script_hash: String,
    requested_page_script_hash: String,
    page_name: String,
    pages: Arc<Mutex<SessionPages>>,
    client: Arc<ClientContext>,
    /// The session's, which `st.logout()` changes; none outside sessions.
    session_client: Option<ClientHandle>,
    context_info: Option<ContextInfo>,
    /// The events of an interaction whose callbacks have already run, which
    /// the run applies without calling them again.
    replay_trigger_states: Option<Vec<WidgetState>>,
    /// Whether the browser's back or forward button asked for the run.
    is_history_navigation: bool,
}

/// The request that opened a session's connection, which `st.context`
/// shows: its headers, as `(name, value)` pairs in the order the browser
/// sent them, and the browser's address.
#[derive(Clone, Debug, Default)]
pub(crate) struct ClientContext {
    pub(crate) headers: Vec<(String, String)>,
    pub(crate) remote_ip: Option<String>,
    /// Who the viewer is, which `st.user` shows, as a JSON object: the
    /// identity of the connection that started the session, as in
    /// Streamlit; empty for none.
    pub(crate) user_info: String,
    /// The viewer signed out (`st.logout()`), or the server ended their
    /// sign-in: no later connection resumes the session, whoever it is
    /// (Streamlit 1.67, #17310).
    pub(crate) logged_out: bool,
}

/// The request of the connection a session's browser uses now, which runs
/// read, and `st.logout()` changes.
pub(crate) type ClientHandle = Arc<Mutex<Arc<ClientContext>>>;

/// Whether two identities, as JSON objects, are the same viewer.
pub(crate) fn same_viewer(a: &str, b: &str) -> bool {
    let parse = |text: &str| {
        if text.is_empty() {
            Some(serde_json::Value::Object(serde_json::Map::new()))
        } else {
            serde_json::from_str::<serde_json::Value>(text).ok()
        }
    };
    // A sign-in the server knows (docs/specs/speci_issue_8518.md, FR-29),
    // and a viewer a gateway signed (docs/specs/gateway_contract.md, FR-4),
    // is the same viewer while its account is: its name and roles may change.
    let account = |identity: &serde_json::Value| {
        is_account(identity).then_some(())?;
        Some((
            identity.get("provider")?.clone(),
            identity.get("sub")?.clone(),
        ))
    };
    match (parse(a), parse(b)) {
        (Some(a), Some(b)) => match (account(&a), account(&b)) {
            (Some(a), Some(b)) => a == b,
            _ => a == b,
        },
        _ => false,
    }
}

/// Whether an identity is an account, which `provider` and `sub` name: a
/// sign-in the server knows, or a viewer a gateway signed.
fn is_account(identity: &serde_json::Value) -> bool {
    identity.get(crate::auth::SIGN_IN_KEY).is_some()
        || identity.get("provider").and_then(serde_json::Value::as_str) == Some("gateway")
}

/// What tells a viewer from another, as [`same_viewer`] compares them, as a
/// digest; `None` for no one, an empty identity.
#[must_use]
pub(crate) fn viewer_key(user_info: &str) -> Option<Arc<str>> {
    let identity: serde_json::Value = serde_json::from_str(user_info).ok()?;
    if identity.as_object().is_none_or(serde_json::Map::is_empty) {
        return None;
    }
    let account = is_account(&identity)
        .then(|| {
            Some(serde_json::json!([
                identity.get("provider")?,
                identity.get("sub")?
            ]))
        })
        .flatten();
    let text = account.unwrap_or(identity).to_string();
    Some(Arc::from(hex(&Blake2b::<U16>::digest(text.as_bytes()))))
}

impl std::fmt::Debug for ScriptRun {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ScriptRun")
            .field("session_id", &self.session_id)
            .field("page_script_hash", &self.page_script_hash)
            .field("fragment_ids", &self.fragment_ids)
            .finish_non_exhaustive()
    }
}

impl ScriptRun {
    pub(crate) fn new(
        outbox: impl Into<crate::session_output::Output>,
        session_id: Arc<str>,
        page_script_hash: String,
        widget_states: Option<Vec<WidgetState>>,
        query_string: Option<String>,
        control: Arc<RunControl>,
        fragment_ids: Vec<String>,
    ) -> Self {
        Self {
            observation: None,
            main_script_hash: page_script_hash.clone(),
            page_script_hash: page_script_hash.clone(),
            requested_page_script_hash: String::new(),
            page_name: String::new(),
            pages: Arc::default(),
            sender: RunSender {
                outbox: outbox.into(),
                active_script_hash: Arc::new(Mutex::new(Arc::from(page_script_hash))),
                control,
                session_id: Arc::clone(&session_id),
                texts: Arc::default(),
            },
            session_id,
            widget_states,
            query_string,
            fragment_ids,
            client: Arc::default(),
            session_client: None,
            context_info: None,
            replay_trigger_states: None,
            is_history_navigation: false,
        }
    }

    /// The run, asked for `cause` at `requested`, which waited in the
    /// scheduler's line from `queued` if it did, and got its turn at
    /// `admitted`.
    pub(crate) fn with_observation(
        mut self,
        cause: RunCause,
        requested: Instant,
        queued: Option<Instant>,
        admitted: Instant,
    ) -> Self {
        // The instants as the wall clock tells them, which traces take.
        let (now, wall) = (Instant::now(), SystemTime::now());
        // A wall clock before the epoch, by the time a run takes, stays as it is.
        let wall_clock = |at: Instant| {
            wall.checked_sub(now.saturating_duration_since(at))
                .unwrap_or(wall)
        };
        self.observation = Some(RunObservation {
            cause,
            requested: wall_clock(requested),
            queued: queued.map(wall_clock),
            admitted: wall_clock(admitted),
        });
        self
    }

    /// Why the run happened, and when.
    #[must_use]
    pub const fn observation(&self) -> Option<&RunObservation> {
        self.observation.as_ref()
    }

    /// Records how the run ended, `"success"`, `"error"`, `"stopped"` or
    /// `"rerun"`, and the URL path of the page it ran, for the run metrics
    /// (`docs/specs/speci_issue_9159.md`, FR-3). Returns what stopped the
    /// run, if something did: `"rerun"` for a newer run, `"stopped"` for the
    /// browser's departure or the server's shutdown.
    pub fn set_outcome(&self, outcome: &str, page: String) -> Option<&'static str> {
        let status = match outcome {
            "error" => RunStatus::Error,
            "stopped" => RunStatus::Stopped,
            "rerun" => RunStatus::Rerun,
            _ => RunStatus::Success,
        };
        let control = &self.sender.control;
        *control
            .outcome
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Some((status, page));
        if control.superseded.load(Ordering::Relaxed) {
            Some("rerun")
        } else if control.is_interrupted() {
            Some("stopped")
        } else {
            None
        }
    }

    /// The run, for a browser connected with the session's `client`, which
    /// sent `context_info` with its request; `None` for a run the script
    /// asked for.
    pub(crate) fn with_client(
        mut self,
        client: ClientHandle,
        context_info: Option<ContextInfo>,
    ) -> Self {
        self.client = Arc::clone(&client.lock().unwrap_or_else(PoisonError::into_inner));
        self.session_client = Some(client);
        self.context_info = context_info;
        self
    }

    /// The run, replaying the events of an interaction whose callbacks have
    /// already run, on top of its widget values and without calling them
    /// again.
    #[must_use]
    pub(crate) fn with_replay_trigger_states(
        mut self,
        replay_trigger_states: Option<Vec<WidgetState>>,
    ) -> Self {
        self.replay_trigger_states = replay_trigger_states;
        self
    }

    /// The run, asked for by the browser's back or forward button: the
    /// widgets bound to the URL take their values from it again.
    #[must_use]
    pub(crate) const fn with_history_navigation(mut self, is_history_navigation: bool) -> Self {
        self.is_history_navigation = is_history_navigation;
        self
    }

    /// Who the viewer is, which `st.user` shows, as a JSON object; empty
    /// for none.
    #[must_use]
    pub fn user_info(&self) -> &str {
        &self.client.user_info
    }

    /// Forgets who the session's viewer is, for `st.logout()`: as in
    /// Streamlit, a browser that comes back as someone no longer gets the
    /// session.
    pub fn clear_user_info(&self) {
        if let Some(client) = &self.session_client {
            let mut client = client.lock().unwrap_or_else(PoisonError::into_inner);
            *client = Arc::new(ClientContext {
                user_info: "{}".to_owned(),
                logged_out: true,
                ..(**client).clone()
            });
        }
    }

    /// The headers of the request that opened the browser's connection.
    #[must_use]
    pub fn client_headers(&self) -> &[(String, String)] {
        &self.client.headers
    }

    /// The address of the browser.
    #[must_use]
    pub fn remote_ip(&self) -> Option<&str> {
        self.client.remote_ip.as_deref()
    }

    /// What the browser told of itself with its request, such as its time
    /// zone; `None` for a run the script asked for.
    #[must_use]
    pub const fn context_info(&self) -> Option<&ContextInfo> {
        self.context_info.as_ref()
    }

    /// The fragments this run runs, in order; none when it runs the script.
    #[must_use]
    pub fn fragment_ids(&self) -> &[String] {
        &self.fragment_ids
    }

    /// The session this run belongs to.
    #[must_use]
    pub fn session_id(&self) -> &str {
        &self.session_id
    }

    /// Streamlit's hash of the page's script, which widget IDs include.
    #[must_use]
    pub fn page_script_hash(&self) -> &str {
        &self.page_script_hash
    }

    /// The widget values the browser sent with its rerun request, or `None`
    /// for a run the script asked for with `st.rerun()`, which keeps the
    /// values as they are.
    #[must_use]
    pub fn widget_states(&self) -> Option<&[WidgetState]> {
        self.widget_states.as_deref()
    }

    /// The events of an interaction whose callbacks have already run, which
    /// the run applies without calling them again.
    #[must_use]
    pub fn replay_trigger_states(&self) -> Option<&[WidgetState]> {
        self.replay_trigger_states.as_deref()
    }

    /// Whether the browser's back or forward button asked for the run.
    #[must_use]
    pub const fn is_history_navigation(&self) -> bool {
        self.is_history_navigation
    }

    /// The page's query string the browser sent with its rerun request, or
    /// `None` for a run the script asked for.
    #[must_use]
    pub fn query_string(&self) -> Option<&str> {
        self.query_string.as_deref()
    }

    /// The run on `page_script_hash`, for the page the browser asked for
    /// with `requested_page_script_hash` or `page_name`, in a session whose
    /// pages are `pages`.
    #[must_use]
    pub(crate) fn with_page(
        mut self,
        page_script_hash: String,
        requested_page_script_hash: String,
        page_name: String,
        pages: Arc<Mutex<SessionPages>>,
    ) -> Self {
        self.page_script_hash = page_script_hash;
        self.requested_page_script_hash = requested_page_script_hash;
        self.page_name = page_name;
        self.pages = pages;
        self
    }

    /// The hash of the main script, which widget IDs include.
    #[must_use]
    pub fn main_script_hash(&self) -> &str {
        &self.main_script_hash
    }

    /// The page the browser asked for by hash, or "".
    #[must_use]
    pub fn requested_page_script_hash(&self) -> &str {
        &self.requested_page_script_hash
    }

    /// The page the browser asked for by URL path, or "".
    #[must_use]
    pub fn page_name(&self) -> &str {
        &self.page_name
    }

    /// Records the pages `st.navigation` registered, which browsers get
    /// with the session's next runs.
    pub fn set_pages(&self, pages: Vec<AppPage>) {
        self.pages
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .pages = Some(pages);
    }

    /// Records the page the session is on, where `st.rerun` stays.
    pub fn set_current_page(&self, page_script_hash: String) {
        self.pages
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .current_page_script_hash = page_script_hash;
    }

    /// Sets the page whose elements the script sends now.
    pub fn set_active_script_hash(&self, page_script_hash: String) {
        self.sender.set_active_script_hash(page_script_hash);
    }

    /// Whether the browser asked for a newer run. The script should then stop
    /// at its next command, as Streamlit scripts do.
    #[must_use]
    pub fn interrupted(&self) -> bool {
        self.sender.interrupted()
    }

    /// Asks for another run once this one has ended, as
    /// [`RunSender::request_rerun`] does.
    pub fn request_rerun(
        &self,
        fragment_ids: Vec<String>,
        fragment_scoped: bool,
        page_script_hash: Option<String>,
        widget_states: Option<Vec<WidgetState>>,
        replay_trigger_states: Option<Vec<WidgetState>>,
    ) {
        self.sender.request_rerun(
            fragment_ids,
            fragment_scoped,
            page_script_hash,
            widget_states,
            replay_trigger_states,
        );
    }

    /// A sender for this run's deltas, for other threads.
    #[must_use]
    pub fn sender(&self) -> RunSender {
        self.sender.clone()
    }

    /// The run, whose messages carry the built-in texts the session has
    /// waiting (Blitnoï extension).
    #[must_use]
    pub(crate) fn with_texts(mut self, texts: PendingTexts) -> Self {
        self.sender.texts = texts;
        self
    }

    /// What sends this run's deltas, from the thread that runs it.
    #[must_use]
    pub const fn as_sender(&self) -> &RunSender {
        &self.sender
    }

    /// Sends `delta`, as [`RunSender::add_delta`] does.
    pub fn add_delta(&self, delta_path: Vec<u32>, delta: delta::Type, fragment_id: &str) -> bool {
        self.sender.add_delta(delta_path, delta, fragment_id)
    }

    /// Sends `element` for the place `delta_path` names, outside fragments.
    pub fn add_element(&self, delta_path: Vec<u32>, element: Element) -> bool {
        self.add_delta(delta_path, delta::Type::NewElement(element), "")
    }

    /// Sends a message that is not a delta, as [`RunSender::send_message`] does.
    pub fn send_message(&self, message: forward_msg::Type) -> bool {
        self.sender.send_message(message)
    }

    /// Records that the script does not compile, with the exception to show:
    /// the run ends with Streamlit's compile error status.
    pub fn set_compile_error(&self, exception: Exception) {
        *self
            .sender
            .control
            .compile_error
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Some(exception);
    }
}

#[cfg(test)]
mod tests {
    use blitnoi_proto::Block;

    use super::*;

    #[test]
    fn a_run_a_newer_one_replaces_finishes_its_callbacks_first() {
        let control = RunControl::default();
        control.set_callbacks(true);
        control.supersede();
        assert!(control.is_interrupted());
        assert!(!control.stops());
        control.set_callbacks(false);
        assert!(control.stops());

        // The browser's departure, or its Stop, does not wait for them.
        let stopped = RunControl::default();
        stopped.set_callbacks(true);
        stopped.supersede();
        stopped.interrupt();
        assert!(stopped.stops());
    }

    #[test]
    fn a_sign_in_the_server_knows_is_the_same_viewer_while_its_account_is() {
        let before = r#"{"provider":"ldap","sub":"uid=a","_sign_in":"1","roles":[]}"#;
        let granted = r#"{"provider":"ldap","sub":"uid=a","_sign_in":"2","roles":["admin"]}"#;
        let another = r#"{"provider":"ldap","sub":"uid=b","_sign_in":"1","roles":[]}"#;
        assert!(same_viewer(before, granted));
        assert!(!same_viewer(before, another));
        assert!(!same_viewer(before, "{}"));
        // An identity of st.login is compared whole, as before.
        let oidc = r#"{"provider":"google","sub":"1","email":"a@example.org"}"#;
        let renamed = r#"{"provider":"google","sub":"1","email":"b@example.org"}"#;
        assert!(same_viewer(oidc, oidc));
        assert!(!same_viewer(oidc, renamed));
        assert!(same_viewer("", "{}"));
    }

    #[test]
    fn a_viewer_a_gateway_signed_is_the_same_while_its_sub_is() {
        let before = r#"{"is_logged_in":true,"provider":"gateway","sub":"alice","roles":[]}"#;
        let granted =
            r#"{"is_logged_in":true,"provider":"gateway","sub":"alice","roles":["admin"]}"#;
        let another = r#"{"is_logged_in":true,"provider":"gateway","sub":"bob","roles":[]}"#;
        assert!(same_viewer(before, granted), "new roles, same viewer");
        assert!(!same_viewer(before, another), "another sub");
        assert!(!same_viewer(before, "{}"), "nobody");
        assert_eq!(viewer_key(before), viewer_key(granted), "one key");
        assert_ne!(viewer_key(before), viewer_key(another), "two keys");
    }

    #[test]
    fn viewer_keys_tell_viewers_apart_as_same_viewer_does() {
        let before = r#"{"provider":"ldap","sub":"uid=a","_sign_in":"1","roles":[]}"#;
        let granted = r#"{"provider":"ldap","sub":"uid=a","_sign_in":"2","roles":["admin"]}"#;
        let another = r#"{"provider":"ldap","sub":"uid=b","_sign_in":"1","roles":[]}"#;
        assert_eq!(viewer_key(before), viewer_key(granted));
        assert_ne!(viewer_key(before), viewer_key(another));
        let oidc = r#"{"provider":"google","sub":"1","email":"a@example.org"}"#;
        let renamed = r#"{"provider":"google","sub":"1","email":"b@example.org"}"#;
        assert!(viewer_key(oidc).is_some());
        assert_ne!(viewer_key(oidc), viewer_key(renamed));
        // No one.
        for nobody in ["", "{}", "null", "not json"] {
            assert_eq!(viewer_key(nobody), None, "{nobody}");
        }
    }

    #[test]
    fn async_interrupt_wakes_once_and_handles_registration_races() {
        for interrupt_first in [false, true] {
            let control = RunControl::default();
            let calls = Arc::new(AtomicUsize::new(0));
            if interrupt_first {
                control.interrupt();
            }
            let counted = Arc::clone(&calls);
            control.set_async_interrupt(Some(Arc::new(move || {
                counted.fetch_add(1, Ordering::Relaxed);
            })));
            control.interrupt();
            control.interrupt();
            assert_eq!(calls.load(Ordering::Relaxed), 1);
            control.set_async_interrupt(None);
        }
    }

    #[test]
    fn a_run_waiting_on_a_full_queue_stops_when_interrupted() {
        let (outbox, _messages) = mpsc::channel(1);
        let control = Arc::new(RunControl::default());
        let run = ScriptRun::new(
            outbox,
            "session".into(),
            "page".into(),
            None,
            None,
            Arc::clone(&control),
            Vec::new(),
        )
        .sender();
        assert!(run.send_encoded(Bytes::from_static(b"first")));
        // Nobody reads the queue, as for a browser that went away.
        let waiting = std::thread::spawn(move || run.send_encoded(Bytes::from_static(b"second")));
        std::thread::sleep(Duration::from_millis(50));
        assert!(!waiting.is_finished());
        control.interrupt();
        assert!(!waiting.join().unwrap());
    }

    #[test]
    fn a_run_waiting_on_a_full_queue_sends_once_there_is_room() {
        let (outbox, mut messages) = mpsc::channel(1);
        let run = script_run(outbox).sender();
        assert!(run.send_encoded(Bytes::from_static(b"first")));
        let waiting = std::thread::spawn(move || run.send_encoded(Bytes::from_static(b"second")));
        std::thread::sleep(Duration::from_millis(50));
        assert_eq!(&*messages.blocking_recv().unwrap(), b"first");
        assert!(waiting.join().unwrap());
        assert_eq!(&*messages.blocking_recv().unwrap(), b"second");
    }

    #[test]
    fn async_interrupt_releases_its_lock_before_waking() {
        let control = Arc::new(RunControl::default());
        let weak = Arc::downgrade(&control);
        control.set_async_interrupt(Some(Arc::new(move || {
            weak.upgrade().unwrap().set_async_interrupt(None);
        })));
        control.interrupt();
    }

    fn script_run(outbox: mpsc::Sender<Bytes>) -> ScriptRun {
        ScriptRun::new(
            outbox,
            "session".into(),
            "page".into(),
            None,
            None,
            Arc::default(),
            Vec::new(),
        )
    }

    #[test]
    fn deltas_go_where_their_paths_say() {
        let (outbox, mut messages) = mpsc::channel(8);
        let run = script_run(outbox);

        assert!(run.add_element(vec![0, 0], Element::default()));
        assert!(run.add_delta(vec![0, 1], delta::Type::AddBlock(Block::default()), ""));
        // Another thread can send for the run too.
        let sender = run.sender();
        std::thread::spawn(move || {
            sender.add_delta(
                vec![0, 1, 0],
                delta::Type::NewElement(Element::default()),
                "f",
            )
        })
        .join()
        .unwrap();

        let deltas: Vec<_> = std::iter::repeat_with(|| {
            let message = ForwardMsg::decode(messages.blocking_recv().unwrap()).unwrap();
            let metadata = message.metadata.unwrap();
            assert_eq!(metadata.active_script_hash, "page");
            let Some(forward_msg::Type::Delta(delta)) = message.r#type else {
                panic!("expected a delta");
            };
            let is_block = matches!(delta.r#type, Some(delta::Type::AddBlock(_)));
            (metadata.delta_path, is_block)
        })
        .take(3)
        .collect();
        assert_eq!(
            deltas,
            [
                (vec![0, 0], false),
                (vec![0, 1], true),
                (vec![0, 1, 0], false)
            ]
        );
    }

    #[test]
    fn reports_a_disconnected_browser() {
        let (outbox, messages) = mpsc::channel(1);
        drop(messages);

        let run = script_run(outbox);

        assert!(!run.add_element(vec![0, 0], Element::default()));
    }

    fn element_of(bytes: usize) -> Element {
        Element {
            r#type: Some(element::Type::Exception(Exception {
                message: "x".repeat(bytes),
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    fn received(messages: &mut mpsc::Receiver<Bytes>) -> ForwardMsg {
        ForwardMsg::decode(messages.blocking_recv().unwrap()).unwrap()
    }

    #[test]
    fn the_next_message_carries_the_built_in_texts_once() {
        let (outbox, mut messages) = mpsc::channel(8);
        let run = script_run(outbox).with_texts(Arc::default());
        run.as_sender()
            .set_texts(r#"{"Rerun":"Relancer"}"#.to_owned());

        run.add_element(vec![0, 0], element_of(10));
        run.add_element(vec![0, 1], element_of(10));

        let first = received(&mut messages);
        assert_eq!(
            first.blitnoi_texts.as_deref(),
            Some(r#"{"Rerun":"Relancer"}"#)
        );
        assert_eq!(received(&mut messages).blitnoi_texts, None);
    }

    #[test]
    fn sized_delta_encoding_matches_full_message_encoding() {
        let (outbox, _messages) = mpsc::channel(1);
        let run = script_run(outbox);
        let sender = run.sender();
        let deltas = [
            delta::Type::NewElement(element_of(64)),
            delta::Type::AddBlock(Block::default()),
            delta::Type::NewTransient(blitnoi_proto::Transient {
                elements: vec![element_of(32)],
            }),
        ];
        for delta in deltas {
            let delta_len = delta.encoded_len();
            let sized = sender.encode_delta_for_page_sized(
                vec![0, 2, 5],
                delta.clone(),
                "frag_1",
                Some("page_hash"),
                Some(delta_len),
            );
            let fallback = sender.encode(
                sender
                    .delta_message_for_page_sized(
                        vec![0, 2, 5],
                        delta,
                        "frag_1",
                        Some("page_hash"),
                        None,
                    )
                    .0,
            );
            assert_eq!(sized, fallback);
            // The type first, which the readers of these messages look at.
            assert_eq!(sized.first(), Some(&0x2a));
        }
    }
}
