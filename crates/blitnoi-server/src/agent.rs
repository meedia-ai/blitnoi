// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Streamlit 1.67's agent API: `POST /_stcore/agent/interact`,
//! `GET /_stcore/agent/openapi.json` and `POST /_stcore/agent/mcp`, and the
//! sessions without a browser they drive.
//!
//! The routes are always registered, as Streamlit's are, so that none falls
//! through to the app's page; the runner answers them
//! ([`ScriptRunner::agent_request`]), with the API on or off. Every response
//! links the protocol's description (RFC 8631).
//!
//! A session of the agent API is an ordinary [`Session`] whose messages go
//! to a buffer instead of a WebSocket. The runner creates it, reruns it as a
//! browser would, waits until its run chain has settled, and reads what it
//! sent, through the functions below.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, LazyLock, Mutex, OnceLock, PoisonError, Weak};
use std::time::{Duration, Instant};

use axum::body::Body;
use axum::extract::State;
use axum::http::header::{CONTENT_LENGTH, HOST};
use axum::http::{Extensions, HeaderMap, HeaderValue, Method, StatusCode};
use axum::response::{IntoResponse as _, Response};
use blitnoi_proto::{BackMsg, ClientState, ForwardMsg, back_msg, forward_msg};
use bytes::Bytes;
use futures_core::Stream as _;
use prost::Message as _;
use tokio::sync::mpsc;

use crate::options::FORWARDED_HOST;
use crate::script::{AuthResponse, ClientContext, ScriptRunner};
use crate::session::{App, Session};

/// The agent API's routes below the app's root, which the static files
/// never answer.
pub(crate) const ROUTES: [&str; 3] = [
    "/_stcore/agent/interact",
    "/_stcore/agent/openapi.json",
    "/_stcore/agent/mcp",
];

/// Every path below this one is the agent API's, a 404 when it serves none.
pub(crate) const RESERVED_SEGMENT: &str = "/_stcore/agent/";

/// Points a caller at the protocol's description from every response,
/// relative to the request, as Streamlit's routes do.
const SERVICE_DESC_LINK: &str = "<openapi.json>; rel=\"service-desc\"";

/// How many messages of a session wait for its buffer at most, as a
/// browser's outbox: the buffer takes them as they come.
const OUTBOX_CAPACITY: usize = 64;

/// How often a wait looks at whether its client went away.
const WAIT_TICK: Duration = Duration::from_millis(50);

/// A request to one of the agent API's routes, for the runner.
#[derive(Debug)]
pub struct AgentRequest {
    /// "interact", "openapi.json" or "mcp".
    pub route: &'static str,
    pub method: String,
    /// The request's headers, but the gateway's assertion, which the app
    /// never sees.
    pub headers: Vec<(String, String)>,
    /// Whether the request's `Host` is one `server.allowedHosts` allows.
    pub host_allowed: bool,
    /// The body, read when the route takes one: `None` when it was larger
    /// than `server.maxWidgetStateSize`, or not read.
    pub body: Option<Bytes>,
    /// Whether the body was larger than `server.maxWidgetStateSize`.
    pub body_too_large: bool,
    /// Who the gateway signed the request for, as a JSON object, behind a
    /// gateway that asserts identities (`docs/specs/gateway_contract.md`).
    pub signed_user_info: Option<String>,
    /// Set once the client has gone away, which a wait looks at.
    pub cancel: Arc<AgentCancel>,
}

/// Whether the client of a request went away, which ends the waits of its
/// interaction, as Streamlit cancels them.
#[derive(Debug, Default)]
pub struct AgentCancel(AtomicBool);

impl AgentCancel {
    /// Whether the client went away.
    pub fn is_set(&self) -> bool {
        self.0.load(Ordering::Relaxed)
    }
}

/// Sets the request's [`AgentCancel`] when the response is dropped before
/// it was given back: the client went away, and the server dropped its
/// request.
struct CancelOnDrop(Arc<AgentCancel>, bool);

impl Drop for CancelOnDrop {
    fn drop(&mut self) {
        if !self.1 {
            self.0.0.store(true, Ordering::Relaxed);
        }
    }
}

/// Answers one of the agent API's routes: the runner does, off the async
/// threads, as Streamlit's routes would answer.
pub(crate) async fn endpoint(
    route: &'static str,
    app: Arc<App>,
    runner: Arc<dyn ScriptRunner>,
    method: Method,
    headers: HeaderMap,
    extensions: Extensions,
    body: Body,
) -> Response {
    install(&app, &runner);
    let options = app.http_options();
    let host_name = if options.forwarded_client_ip {
        FORWARDED_HOST
    } else {
        HOST.as_str()
    };
    let host = headers.get(host_name).and_then(|value| value.to_str().ok());
    let host_allowed = options.host_allowed(host);
    // Only a route that takes a body reads it, and only with the API on,
    // as Streamlit's does.
    let reads_body = options.agent_api && method == Method::POST && route != "openapi.json";
    let limit = options.max_widget_state_bytes;
    let (body, body_too_large) = if reads_body {
        match read_body(&headers, body, limit).await {
            Ok(body) => (Some(body), false),
            Err(BodyError::TooLarge) => (None, true),
            // The client left while sending it: nobody reads the answer.
            Err(BodyError::Gone) => return with_link(StatusCode::BAD_REQUEST.into_response()),
        }
    } else {
        (None, false)
    };
    let gateway = options.gateway.as_ref();
    let pairs = headers
        .iter()
        .filter(|(name, _)| gateway.is_none_or(|gateway| *name != gateway.header()))
        .map(|(name, value)| {
            let value = value.as_bytes().iter().copied().map(char::from).collect();
            (name.as_str().to_owned(), value)
        })
        .collect();
    let signed_user_info = extensions
        .get::<crate::gateway::GatewayViewer>()
        .map(|viewer| viewer.0.user_info.clone());
    let cancel = Arc::new(AgentCancel::default());
    let mut guard = CancelOnDrop(Arc::clone(&cancel), false);
    let request = AgentRequest {
        route,
        method: method.as_str().to_owned(),
        headers: pairs,
        host_allowed,
        body,
        body_too_large,
        signed_user_info,
        cancel,
    };
    let answer = tokio::task::spawn_blocking(move || runner.agent_request(&request))
        .await
        .unwrap_or_else(|_| AuthResponse {
            status: 500,
            ..AuthResponse::default()
        });
    guard.1 = true;
    with_link(crate::auth::into_response(answer))
}

fn with_link(mut response: Response) -> Response {
    response
        .headers_mut()
        .insert("link", HeaderValue::from_static(SERVICE_DESC_LINK));
    response
}

enum BodyError {
    TooLarge,
    Gone,
}

/// The body, refused once it is larger than `limit`, before it is all
/// read: by its declared length first, then as it arrives.
async fn read_body(headers: &HeaderMap, body: Body, limit: usize) -> Result<Bytes, BodyError> {
    let declared = headers
        .get(CONTENT_LENGTH)
        .and_then(|value| value.to_str().ok())
        .unwrap_or_default();
    // Compared by length first: a number of thousands of digits parses to
    // nothing.
    if !declared.is_empty()
        && declared.bytes().all(|byte| byte.is_ascii_digit())
        && (declared.len() > limit.to_string().len()
            || declared.parse::<usize>().is_ok_and(|length| length > limit))
    {
        return Err(BodyError::TooLarge);
    }
    let mut stream = std::pin::pin!(body.into_data_stream());
    let mut read = Vec::new();
    loop {
        match std::future::poll_fn(|cx| stream.as_mut().poll_next(cx)).await {
            None => return Ok(Bytes::from(read)),
            Some(Ok(chunk)) => {
                if read.len().saturating_add(chunk.len()) > limit {
                    return Err(BodyError::TooLarge);
                }
                read.extend_from_slice(&chunk);
            }
            Some(Err(_)) => return Err(BodyError::Gone),
        }
    }
}

/// What the agent API's sessions run in: the app, its runner and the
/// runtime that serves them.
struct Host {
    app: Weak<App>,
    runner: Arc<dyn ScriptRunner>,
    runtime: tokio::runtime::Handle,
}

static SERVER: OnceLock<Host> = OnceLock::new();

fn install(app: &Arc<App>, runner: &Arc<dyn ScriptRunner>) {
    if SERVER.get().is_some() {
        return;
    }
    if let Ok(runtime) = tokio::runtime::Handle::try_current() {
        drop(SERVER.set(Host {
            app: Arc::downgrade(app),
            runner: Arc::clone(runner),
            runtime,
        }));
    }
}

/// What a session's run chain sent, and whether it is over.
#[derive(Default)]
struct Buffer {
    messages: Vec<Bytes>,
    /// Whether no run is going or asked for, and the last one's messages
    /// are all here.
    settled: bool,
    /// Whether the last run that finished did not end for a rerun.
    over: bool,
    /// Whether the session's runs are over for good.
    closed: bool,
}

struct AgentSession {
    session: Mutex<Option<Session>>,
    buffer: Mutex<Buffer>,
    changed: Condvar,
}

impl AgentSession {
    fn buffer(&self) -> std::sync::MutexGuard<'_, Buffer> {
        self.buffer.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

static SESSIONS: LazyLock<Mutex<HashMap<String, Arc<AgentSession>>>> =
    LazyLock::new(Mutex::default);

fn agent_session(id: &str) -> Option<Arc<AgentSession>> {
    SESSIONS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .get(id)
        .cloned()
}

/// Starts a session of the agent API, whose viewer is `user_info`, a JSON
/// object; returns its ID, or `None` when no server runs.
pub fn agent_session_start(user_info: String) -> Option<String> {
    let host = SERVER.get()?;
    let app = host.app.upgrade()?;
    let (outbox, mut messages) = mpsc::channel::<Bytes>(OUTBOX_CAPACITY);
    let session = {
        let _entered = host.runtime.enter();
        Session::start(app, Arc::clone(&host.runner), outbox)
    };
    // An edit applies on the next interaction, as with `runOnSave` off.
    session.set_run_on_save(false);
    session.set_client(ClientContext {
        user_info,
        ..ClientContext::default()
    });
    let id = session.id().to_string();
    let agent = Arc::new(AgentSession {
        session: Mutex::new(Some(session)),
        buffer: Mutex::new(Buffer {
            settled: true,
            ..Buffer::default()
        }),
        changed: Condvar::new(),
    });
    let pump = Arc::clone(&agent);
    host.runtime.spawn(async move {
        while let Some(message) = messages.recv().await {
            // Only the end of a run is looked at: deltas and the start of a
            // run are not decoded.
            let kind = if matches!(message.first(), Some(0x2a | 0x22)) {
                None
            } else {
                ForwardMsg::decode(&*message)
                    .ok()
                    .and_then(|decoded| decoded.r#type)
            };
            let mut buffer = pump.buffer();
            buffer.messages.push(message);
            match kind {
                Some(forward_msg::Type::ScriptFinished(status)) => {
                    buffer.over = status
                        != i32::from(forward_msg::ScriptFinishedStatus::FinishedEarlyForRerun);
                }
                // A run chain is over once the browser would learn that the
                // script stopped.
                Some(forward_msg::Type::SessionStatusChanged(status))
                    if buffer.over && !status.script_is_running =>
                {
                    buffer.settled = true;
                    drop(buffer);
                    pump.changed.notify_all();
                }
                _ => {}
            }
        }
        {
            let mut buffer = pump.buffer();
            buffer.closed = true;
            buffer.settled = true;
        }
        pump.changed.notify_all();
    });
    SESSIONS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .insert(id.clone(), agent);
    Some(id)
}

/// Reruns the session `id` as a browser asks for it, with `client_state`,
/// an encoded `ClientState`, the request's `headers` and its viewer
/// `user_info`, which its runs see; false for a session that is gone.
///
/// # Errors
///
/// When `client_state` is not an encoded `ClientState`.
pub fn agent_session_rerun(
    id: &str,
    client_state: &[u8],
    headers: Vec<(String, String)>,
    user_info: String,
) -> Result<bool, prost::DecodeError> {
    let client_state = ClientState::decode(client_state)?;
    let Some(agent) = agent_session(id) else {
        return Ok(false);
    };
    let Some(host) = SERVER.get() else {
        return Ok(false);
    };
    let guard = agent.session.lock().unwrap_or_else(PoisonError::into_inner);
    let Some(session) = guard.as_ref() else {
        return Ok(false);
    };
    {
        let mut buffer = agent.buffer();
        buffer.settled = false;
        buffer.over = false;
    }
    session.set_client(ClientContext {
        headers,
        remote_ip: None,
        user_info,
        logged_out: false,
    });
    let message = BackMsg {
        r#type: Some(back_msg::Type::RerunScript(client_state)),
        ..BackMsg::default()
    };
    let _entered = host.runtime.enter();
    drop(session.handle(message));
    drop(guard);
    Ok(true)
}

/// How a wait for a session ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AgentWait {
    /// The run chain is over, and its messages all buffered.
    Settled,
    /// It was still going after the time the wait was given.
    TimedOut,
    /// The client of the request went away.
    Cancelled,
}

/// Waits until the session `id` has settled, for at most `timeout`, or until
/// `cancel` is set. A session that is gone has settled.
pub fn agent_session_wait(id: &str, timeout: Duration, cancel: Option<&AgentCancel>) -> AgentWait {
    let Some(agent) = agent_session(id) else {
        return AgentWait::Settled;
    };
    let deadline = Instant::now().checked_add(timeout);
    let mut buffer = agent.buffer();
    loop {
        if buffer.settled {
            return AgentWait::Settled;
        }
        if cancel.is_some_and(AgentCancel::is_set) {
            return AgentWait::Cancelled;
        }
        let now = Instant::now();
        let left = match deadline {
            Some(deadline) if deadline <= now => return AgentWait::TimedOut,
            Some(deadline) => deadline.saturating_duration_since(now),
            None => WAIT_TICK,
        };
        buffer = agent
            .changed
            .wait_timeout(buffer, left.min(WAIT_TICK))
            .unwrap_or_else(PoisonError::into_inner)
            .0;
    }
}

/// Whether the session `id` has settled; a session that is gone has.
#[must_use]
pub fn agent_session_settled(id: &str) -> bool {
    agent_session(id).is_none_or(|agent| agent.buffer().settled)
}

/// The encoded messages the session `id` sent since the last call.
pub fn agent_session_messages(id: &str) -> Vec<Bytes> {
    agent_session(id).map_or_else(Vec::new, |agent| {
        std::mem::take(&mut agent.buffer().messages)
    })
}

/// Whether the session `id` still runs.
#[must_use]
pub fn agent_session_exists(id: &str) -> bool {
    agent_session(id).is_some_and(|agent| !agent.buffer().closed)
}

/// Ends the session `id`: its run stops, and the runner forgets it.
pub fn agent_session_close(id: &str) {
    let removed = SESSIONS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .remove(id);
    let Some(agent) = removed else {
        return;
    };
    let session = agent
        .session
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .take();
    if let Some(session) = session {
        session.end_runs();
        match SERVER.get() {
            Some(host) => {
                host.runtime.spawn(async move { drop(session) });
            }
            None => drop(session),
        }
    }
}

/// Whether a path below the app's root is the agent API's and serves
/// nothing: one of its routes after a page's path, or a path below its
/// prefix that is none of them.
pub(crate) fn is_reserved(path: &str) -> bool {
    format!("/{}/", path.trim_matches('/')).contains(RESERVED_SEGMENT)
        || ROUTES
            .iter()
            .any(|route| path.ends_with(route.trim_start_matches('/')))
}

/// The answer of an agent route's path with trailing slashes to a method
/// other than GET and HEAD: a 308, which keeps the method and the body, to
/// a location relative to the request, as Streamlit 1.67's.
pub(crate) fn permanent_redirect(path: &str, query: Option<&str>) -> Response {
    let trimmed = path.trim_end_matches('/');
    let slashes = path.len().saturating_sub(trimmed.len());
    let last = trimmed.rsplit('/').next().unwrap_or_default();
    let mut location = "../".repeat(slashes);
    location.push_str(last);
    if let Some(query) = query {
        location.push('?');
        location.push_str(query);
    }
    let mut response = StatusCode::PERMANENT_REDIRECT.into_response();
    if let Ok(location) = HeaderValue::from_str(&location) {
        response
            .headers_mut()
            .insert(axum::http::header::LOCATION, location);
    }
    response.headers_mut().insert(
        axum::http::header::CACHE_CONTROL,
        HeaderValue::from_static("no-cache"),
    );
    response
}

/// A route of the agent API, for the router.
pub(crate) fn route<S>(route: &'static str) -> axum::routing::MethodRouter<S>
where
    S: Clone + Send + Sync + 'static,
    Arc<App>: axum::extract::FromRef<S>,
    Arc<dyn ScriptRunner>: axum::extract::FromRef<S>,
{
    axum::routing::any(
        move |State(app): State<Arc<App>>,
              State(runner): State<Arc<dyn ScriptRunner>>,
              method: Method,
              headers: HeaderMap,
              extensions: Extensions,
              body: Body| async move {
            endpoint(route, app, runner, method, headers, extensions, body).await
        },
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reserved_paths_are_the_routes_after_a_page_and_anything_below_the_prefix() {
        assert!(is_reserved("/page2/_stcore/agent/mcp"));
        assert!(is_reserved("/_stcore/agent/foo"));
        assert!(is_reserved("/_stcore/agent/"));
        assert!(!is_reserved("/page2"));
        assert!(!is_reserved("/my_stcore/agentx"));
    }

    #[test]
    fn a_post_with_a_trailing_slash_is_sent_back_relative() {
        let response = permanent_redirect("/_stcore/agent/mcp/", Some("a=1"));
        assert_eq!(response.status(), StatusCode::PERMANENT_REDIRECT);
        assert_eq!(response.headers()["location"], "../mcp?a=1");
        let nested = permanent_redirect("/x//", None);
        assert_eq!(nested.headers()["location"], "../../x");
    }
}
