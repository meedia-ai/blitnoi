// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The control endpoint of a supervisor, a Blitnoï extension
//! (`docs/specs/gateway_contract.md`, §4): where the process listens, what
//! state it is in, draining it before a replacement, and ending or
//! updating the sessions of a viewer. Only its token opens it.

use std::io::{self, Write as _};
use std::path::Path as FilePath;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::time::{Duration, Instant, SystemTime};

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::http::header::WWW_AUTHENTICATE;
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse as _, Response};
use serde_json::{Value, json};

use crate::script::ScriptRunner;
use crate::session::App;

/// The contract's version (FR-18).
pub(crate) const CONTRACT: u64 = 1;
/// The largest body a route takes: an assertion, at most.
pub(crate) const MAX_BODY_BYTES: usize = 16 * 1024;
/// How long `check` waits for the script, unless its body says, and the
/// longest it may be told to wait.
const CHECK_SECONDS: u64 = 60;
const MAX_CHECK_SECONDS: u64 = 600;
/// The version of Blitnoï the process runs.
const VERSION: &str = env!("CARGO_PKG_VERSION");

/// When the app was last used, and the runs executing now (FR-14).
///
/// Times are measured on the monotonic clock, from the start: a step of the
/// system's clock, as NTP makes, neither makes a used app look idle nor an
/// idle one look used. The wall clock only names the start, and the last
/// use as so long after it.
pub(crate) struct Activity {
    started: SystemTime,
    since: Instant,
    /// Milliseconds after `since`.
    last: AtomicU64,
    executing: Arc<AtomicUsize>,
}

impl Default for Activity {
    fn default() -> Self {
        Self {
            started: SystemTime::now(),
            since: Instant::now(),
            last: AtomicU64::new(0),
            executing: Arc::default(),
        }
    }
}

impl Activity {
    /// A browser sent a message, or a run started.
    pub(crate) fn touch(&self) {
        self.last.fetch_max(self.elapsed(), Ordering::Relaxed);
    }

    /// Milliseconds since the start.
    fn elapsed(&self) -> u64 {
        u64::try_from(self.since.elapsed().as_millis()).unwrap_or(u64::MAX)
    }

    /// How long since the last use.
    fn idle(&self) -> Duration {
        Duration::from_millis(
            self.elapsed()
                .saturating_sub(self.last.load(Ordering::Relaxed)),
        )
    }

    /// A run started: it counts until the guard is dropped.
    pub(crate) fn run_started(&self) -> Executing {
        self.touch();
        self.executing.fetch_add(1, Ordering::Relaxed);
        Executing(Arc::clone(&self.executing))
    }

    fn executing(&self) -> usize {
        self.executing.load(Ordering::Relaxed)
    }

    /// When the last use was, on the wall clock: so long after the start.
    fn last(&self) -> SystemTime {
        self.started
            .checked_add(Duration::from_millis(self.last.load(Ordering::Relaxed)))
            .unwrap_or(self.started)
    }
}

/// A run that executes.
pub(crate) struct Executing(Arc<AtomicUsize>);

impl Drop for Executing {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

/// The answer to a request the token does not open: 404 without a token,
/// as for any path Blitnoï does not serve, and 401 with another (FR-13).
fn refused(app: &App, headers: &HeaderMap) -> Option<Response> {
    let Some(token) = app
        .http_options()
        .gateway
        .as_ref()
        .and_then(|gateway| gateway.control_token())
    else {
        return Some((StatusCode::NOT_FOUND, "Not Found").into_response());
    };
    (!crate::metrics::authorized(headers, token)).then(|| {
        (
            StatusCode::UNAUTHORIZED,
            [(WWW_AUTHENTICATE, "Bearer")],
            "Unauthorized",
        )
            .into_response()
    })
}

fn bad_request(why: &str) -> Response {
    (StatusCode::BAD_REQUEST, axum::Json(json!({ "error": why }))).into_response()
}

/// The body of a route, a JSON object; an empty body is an empty object.
/// `None` for anything else, which gets 400.
fn object(body: &Bytes) -> Option<serde_json::Map<String, Value>> {
    if body.iter().all(u8::is_ascii_whitespace) {
        return Some(serde_json::Map::new());
    }
    match serde_json::from_slice(body) {
        Ok(Value::Object(object)) => Some(object),
        Ok(_) | Err(_) => None,
    }
}

/// The answer to a body that is not a JSON object.
fn not_an_object() -> Response {
    bad_request("The body is not a JSON object.")
}

/// Writes an event of the audit log, through the runner (FR-19).
async fn audit(runner: &Arc<dyn ScriptRunner>, event: &'static str, fields: Value) {
    let runner = Arc::clone(runner);
    // An audit line that could not be written does not undo the action.
    drop(tokio::task::spawn_blocking(move || runner.audit(event, &fields.to_string())).await);
}

/// `GET /_blitnoi/control/status` (FR-14).
pub(crate) async fn status(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    headers: HeaderMap,
) -> Response {
    if let Some(refused) = refused(&app, &headers) {
        return refused;
    }
    let tasks = tokio::task::spawn_blocking(move || runner.task_stats())
        .await
        .ok()
        .flatten()
        .map_or(0, |stats| stats.running);
    let (connected, parked, evicted) = app.session_counts();
    let activity = app.activity();
    let executing = activity.executing();
    let last = activity.last();
    let idle_seconds = if executing > 0 || tasks > 0 {
        0
    } else {
        activity.idle().as_secs()
    };
    let mut sessions = json!({ "connected": connected, "parked": parked });
    if app.has_session_store()
        && let Some(sessions) = sessions.as_object_mut()
    {
        sessions.insert("evicted".to_owned(), Value::from(evicted));
    }
    axum::Json(json!({
        "contract": CONTRACT,
        "pid": std::process::id(),
        "version": VERSION,
        "started": crate::log::utc_seconds(activity.started),
        "draining": app.draining(),
        "sessions": sessions,
        "runs": {
            "executing": executing,
            "waiting": app.scheduler_gauges().waiting,
        },
        "tasks": tasks,
        "last_activity": crate::log::utc_seconds(last),
        "idle_seconds": idle_seconds,
    }))
    .into_response()
}

/// `POST /_blitnoi/control/drain` (FR-15).
pub(crate) async fn drain(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    set_draining(&app, &runner, &headers, &body, true).await
}

/// `POST /_blitnoi/control/undrain` (FR-15).
pub(crate) async fn undrain(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    set_draining(&app, &runner, &headers, &body, false).await
}

async fn set_draining(
    app: &App,
    runner: &Arc<dyn ScriptRunner>,
    headers: &HeaderMap,
    body: &Bytes,
    draining: bool,
) -> Response {
    if let Some(refused) = refused(app, headers) {
        return refused;
    }
    if object(body).is_none() {
        return not_an_object();
    }
    app.set_draining(draining);
    let action = if draining { "drain" } else { "undrain" };
    audit(runner, "control", json!({ "action": action })).await;
    axum::Json(json!({ "draining": draining })).into_response()
}

/// Which sessions a route is about: a viewer's, or every one.
enum Whose {
    Sub(String),
    All,
}

impl Whose {
    fn of(body: &serde_json::Map<String, Value>) -> Option<Self> {
        match (body.get("sub"), body.get("all")) {
            (Some(Value::String(sub)), None) if !sub.is_empty() => Some(Self::Sub(sub.clone())),
            (None, Some(Value::Bool(true))) => Some(Self::All),
            _ => None,
        }
    }

    fn holds(&self, user_info: &str) -> bool {
        match self {
            Self::All => true,
            Self::Sub(sub) => gateway_sub(user_info).as_deref() == Some(sub.as_str()),
        }
    }

    fn fields(&self) -> Value {
        match self {
            Self::All => json!({ "action": "sessions-end", "all": true }),
            Self::Sub(sub) => json!({ "action": "sessions-end", "sub": sub }),
        }
    }
}

/// The `sub` of a viewer a gateway signed.
fn gateway_sub(user_info: &str) -> Option<String> {
    let identity: Value = serde_json::from_str(user_info).ok()?;
    (identity.get("provider")?.as_str()? == "gateway")
        .then(|| identity.get("sub")?.as_str().map(str::to_owned))
        .flatten()
}

/// A path the browser may be sent to: below the host, and nowhere else.
fn is_local_path(url: &str) -> bool {
    url.starts_with('/')
        && !url.starts_with("//")
        && !url.contains('\\')
        && !url.chars().any(char::is_control)
}

/// `GET /_blitnoi/control/sessions/{id}` (FR-14): whether this process has
/// the session, which tells a supervisor of several processes of one app
/// where a session's uploads and its reconnection go.
pub(crate) async fn session(
    State(app): State<Arc<App>>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Response {
    if let Some(refused) = refused(&app, &headers) {
        return refused;
    }
    app.session_state(&id).map_or_else(
        || {
            (
                StatusCode::NOT_FOUND,
                axum::Json(json!({ "error": "This process has no such session." })),
            )
                .into_response()
        },
        |state| axum::Json(json!({ "session": id, "state": state })).into_response(),
    )
}

/// `POST /_blitnoi/control/sessions/end` (FR-16).
pub(crate) async fn end_sessions(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if let Some(refused) = refused(&app, &headers) {
        return refused;
    }
    let Some(body) = object(&body) else {
        return not_an_object();
    };
    let Some(whose) = Whose::of(&body) else {
        return bad_request("Give \"sub\", a string, or \"all\": true.");
    };
    let url = match body.get("url") {
        None => {
            let base = &app.http_options().base_url_path;
            if base.is_empty() {
                "/".to_owned()
            } else {
                format!("/{base}/")
            }
        }
        Some(Value::String(url)) if is_local_path(url) => url.clone(),
        Some(_) => return bad_request("\"url\" must be a path, starting with a single /."),
    };
    // Written before the sessions end: each end writes its own line, from
    // another thread, and the log has the request before what it did.
    audit(&runner, "control", whose.fields()).await;
    let mut ended = 0_usize;
    // The connected browsers are sent to `url`, and their sessions end, as
    // when a sign-in ends (docs/specs/speci_issue_8518.md, FR-20).
    for (id, user_info) in crate::session::viewer_sessions() {
        if whose.holds(&user_info)
            && app.is_connected(&id)
            && crate::auth::close_session(&id, url.clone())
        {
            ended = ended.saturating_add(1);
        }
    }
    // The sessions waiting for their browser end as when they expire.
    ended = ended.saturating_add(app.end_parked(|user_info| whose.holds(user_info)));
    axum::Json(json!({ "ended": ended })).into_response()
}

/// `POST /_blitnoi/control/sessions/identity` (FR-17): the connected
/// sessions of the viewer an assertion names get their new `st.user`, and
/// one rerun.
pub(crate) async fn update_identity(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if let Some(refused) = refused(&app, &headers) {
        return refused;
    }
    let Some(body) = object(&body) else {
        return not_an_object();
    };
    let Some(gateway) = app
        .http_options()
        .gateway
        .as_ref()
        .filter(|gateway| gateway.checks_identity())
    else {
        return bad_request("No gateway key is configured: no assertion can be verified.");
    };
    let Some(Value::String(assertion)) = body.get("assertion") else {
        return bad_request("Give \"assertion\", a token the gateway signed.");
    };
    let viewer = match gateway.verify(assertion) {
        Ok(viewer) => viewer,
        Err(reason) => {
            return bad_request(&format!("The assertion is refused: {}.", reason.name()));
        }
    };
    let Some(sub) = viewer.sub.clone() else {
        return bad_request("The assertion names no viewer: it has no \"sub\".");
    };
    let mut updated = Vec::new();
    for (id, user_info) in crate::session::viewer_sessions() {
        if gateway_sub(&user_info).as_deref() == Some(sub.as_str())
            && user_info != viewer.user_info
            && app.is_connected(&id)
            && crate::session::set_viewer(&id, viewer.user_info.clone())
        {
            updated.push(id);
        }
    }
    let identity: Value = serde_json::from_str(&viewer.user_info).unwrap_or_default();
    for id in &updated {
        audit(
            &runner,
            "identity",
            json!({
                "session_id": id,
                "user": sub,
                "username": identity.get("preferred_username"),
                "roles": identity.get("roles"),
            }),
        )
        .await;
    }
    audit(
        &runner,
        "control",
        json!({ "action": "sessions-identity", "sub": sub }),
    )
    .await;
    axum::Json(json!({ "updated": updated.len() })).into_response()
}

/// `POST /_blitnoi/control/check` (FR-24): runs the script once, in a
/// session no browser sees, as the viewer of the assertion the body has,
/// or as a viewer who is not signed in; says whether the run ended without
/// an uncaught exception. One such run at a time, the script health
/// check's included.
pub(crate) async fn check(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if let Some(refused) = refused(&app, &headers) {
        return refused;
    }
    let Some(body) = object(&body) else {
        return not_an_object();
    };
    let (user_info, addr) = match body.get("assertion") {
        None => ("{}".to_owned(), None),
        Some(Value::String(assertion)) => {
            let Some(gateway) = app
                .http_options()
                .gateway
                .as_ref()
                .filter(|gateway| gateway.checks_identity())
            else {
                return bad_request("No gateway key is configured: no assertion can be verified.");
            };
            match gateway.verify(assertion) {
                Ok(viewer) => (viewer.user_info.clone(), viewer.addr.clone()),
                Err(reason) => {
                    return bad_request(&format!("The assertion is refused: {}.", reason.name()));
                }
            }
        }
        Some(_) => return bad_request("\"assertion\" is a token the gateway signed."),
    };
    let seconds = match body.get("timeout") {
        None => CHECK_SECONDS,
        Some(value) => match value.as_u64() {
            Some(seconds) if (1..=MAX_CHECK_SECONDS).contains(&seconds) => seconds,
            _ => {
                return bad_request(&format!(
                    "\"timeout\" is a number of seconds, from 1 to {MAX_CHECK_SECONDS}."
                ));
            }
        },
    };
    let run = {
        let lock = app.health_check();
        async move {
            let running = lock.lock_owned().await;
            // The lock is held until the script is over, whether or not
            // the supervisor still waits.
            tokio::spawn(async move {
                let _running = running;
                tokio::task::spawn_blocking(move || {
                    runner.check_script_as(&user_info, addr.as_deref())
                })
                .await
            })
            .await
        }
    };
    let failed = |error: String| json!({ "ok": false, "error": error });
    let answer = match tokio::time::timeout(Duration::from_secs(seconds), run).await {
        Ok(Ok(Ok(Ok(())))) => json!({ "ok": true }),
        Ok(Ok(Ok(Err(failure)))) => failed(failure),
        Ok(Ok(Err(_)) | Err(_)) => failed("the run could not be followed to its end".to_owned()),
        Err(_) => failed(format!("the run did not end in {seconds} seconds")),
    };
    axum::Json(answer).into_response()
}

/// Writes the ready file once the server listens (FR-12): atomically, a
/// file beside it renamed, readable by its owner alone.
///
/// # Errors
///
/// The error of the file system, when the file could not be written.
pub fn write_ready_file(path: &FilePath, contents: &str) -> io::Result<()> {
    let name = path
        .file_name()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "not a file path"))?;
    let mut temporary_name = name.to_os_string();
    temporary_name.push(format!(".{}.tmp", std::process::id()));
    let temporary = path.with_file_name(temporary_name);
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let written = options.open(&temporary).and_then(|mut file| {
        file.write_all(contents.as_bytes())?;
        file.write_all(b"\n")?;
        file.sync_all()
    });
    match written.and_then(|()| std::fs::rename(&temporary, path)) {
        Ok(()) => Ok(()),
        Err(error) => {
            // The temporary file may not exist; the error that matters is returned.
            drop(std::fs::remove_file(&temporary));
            Err(error)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn idle_time_is_measured_on_the_monotonic_clock() {
        let activity = Activity::default();
        std::thread::sleep(Duration::from_millis(30));
        assert!(activity.idle() >= Duration::from_millis(30));
        activity.touch();
        assert!(activity.idle() < Duration::from_millis(30), "used just now");
        assert!(
            activity.last() >= activity.started + Duration::from_millis(30),
            "the last use is named after the start"
        );
    }

    #[test]
    fn the_ready_file_is_written_whole() {
        let folder = std::env::temp_dir().join(format!("blitnoi-ready-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&folder).unwrap();
        let path = folder.join("ready.json");
        std::fs::write(&path, "stale").unwrap();
        write_ready_file(&path, r#"{"port":1}"#).unwrap();
        assert_eq!(
            std::fs::read_to_string(&path).unwrap(),
            "{\"port\":1}\n",
            "replaced whole"
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt as _;
            let mode = std::fs::metadata(&path).unwrap().permissions().mode();
            assert_eq!(mode & 0o777, 0o600, "its owner's alone");
        }
        assert_eq!(
            std::fs::read_dir(&folder).unwrap().count(),
            1,
            "no temporary file left"
        );
        std::fs::remove_dir_all(&folder).unwrap();
    }

    #[test]
    fn paths_to_send_a_browser_to_are_local() {
        assert!(is_local_path("/"), "the root");
        assert!(is_local_path("/sales/?x=1"), "a path and a query");
        assert!(!is_local_path("//evil.example/"), "another host");
        assert!(!is_local_path("https://evil.example/"), "a URL");
        assert!(!is_local_path("/\\evil"), "a backslash");
        assert!(!is_local_path("/a\nb"), "a control character");
    }

    #[test]
    fn a_viewer_is_found_by_the_sub_the_gateway_signed() {
        let signed = r#"{"is_logged_in":true,"provider":"gateway","sub":"alice"}"#;
        let other = r#"{"is_logged_in":true,"provider":"google","sub":"alice"}"#;
        let alice = Whose::Sub("alice".to_owned());
        assert!(alice.holds(signed), "the gateway's alice");
        assert!(!alice.holds(other), "another provider's");
        assert!(!alice.holds("{}"), "nobody");
        assert!(Whose::All.holds("{}"), "all, anonymous included");
    }

    #[test]
    fn activity_counts_runs() {
        let activity = Activity::default();
        let before = activity.last();
        let run = activity.run_started();
        assert_eq!(activity.executing(), 1, "a run");
        drop(run);
        assert_eq!(activity.executing(), 0, "none");
        assert!(activity.last() >= before, "touched");
    }
}
