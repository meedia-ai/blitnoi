// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! HTTP and WebSocket server for Blitnoï.
//!
//! Owns client connections, per-session state (widget values, last rendered
//! element tree) and the script scheduler that coalesces, cancels and queues
//! script reruns.
//!
//! For now it serves the frontend bundle from memory, the `/_stcore`
//! endpoints the frontend queries at startup, the `/_blitnoi/session`
//! WebSocket of Blitnoï's session protocol, the media files elements show
//! at `/media`, and the uploads of `st.file_uploader`, with the same paths,
//! status codes and headers as Streamlit. A [`ScriptRunner`] executes the
//! app script; the Python one lives in `blitnoi-py`.

mod agent;
mod assets;
mod auth;
mod client_storage;
mod control;
mod gateway;
mod log;
mod media;
mod metrics;
mod observe;
mod options;
pub mod remembered;
mod scheduler;
mod script;
mod security;
mod session;
mod session_checkpoint;
mod session_dataframe;
mod session_limits;
mod session_metrics;
mod session_output;
mod session_payload;
mod session_replica;
mod session_values;
mod session_ws;
mod snapshots;
mod threads;
mod uploads;
mod ws;
mod ws_deflate;
mod xsrf;

use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll, ready};

use axum::body::Body;
use axum::extract::DefaultBodyLimit;
use axum::extract::{FromRef, OriginalUri, RawQuery, State};
use axum::http::header::{
    ACCEPT_ENCODING, ACCEPT_LANGUAGE, ACCESS_CONTROL_ALLOW_HEADERS, ACCESS_CONTROL_ALLOW_METHODS,
    ACCESS_CONTROL_ALLOW_ORIGIN, CACHE_CONTROL, CONTENT_ENCODING, CONTENT_LENGTH, CONTENT_TYPE,
    ETAG, HOST, IF_NONE_MATCH, LOCATION, ORIGIN, SET_COOKIE, VARY, X_CONTENT_TYPE_OPTIONS,
};
use axum::http::{HeaderMap, HeaderName, HeaderValue, StatusCode, Uri};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, put};
use axum::{Json, Router};
use bytes::Bytes;
use futures_core::Stream;
use serde_json::json;
use tokio::io::{AsyncRead as _, ReadBuf};

pub use agent::{
    AgentCancel, AgentRequest, AgentWait, agent_session_close, agent_session_exists,
    agent_session_messages, agent_session_rerun, agent_session_settled, agent_session_start,
    agent_session_wait,
};
use assets::INDEX;
pub use assets::{Assets, PageLangs, RELOAD_ON_CHUNK_ERROR};
pub use auth::{AuthStats, close_session, forget_identities};
pub use client_storage::{ClientStorage, client_storage};
pub use control::write_ready_file;
pub use gateway::{Gateway, GatewayConfig, Refusal, Viewer, parse_public_keys};
pub use log::{Level, json_logs, log, set_json_logs};
pub use media::{
    DEFAULT_MEDIA_SNAPSHOT_MAX_BYTES, MediaFiles, MediaSnapshot, MediaSource,
    configure_media_snapshots, media_files, media_url, pending_spool_deletions, sweep_media_spool,
};
pub use metrics::{
    AppFamily, AppMetric, CacheMetric, CacheStat, CacheStats, StorageStats, TaskStats,
    enable_app_metrics,
};
pub use observe::{BUCKETS, RunCause};
pub use options::{
    DEFAULT_CHECKPOINT_MEDIA_MAX_BYTES, DEFAULT_MAX_MESSAGE_BYTES, HttpOptions, PayloadCachePolicy,
};
use options::{StaticFileError, static_content_type};
pub use script::{
    AuthResponse, ComponentFile, EvictOutcome, Handed, LeaseRefused, ProtocolResume,
    RestoreRefused, RunObservation, RunSender, ScriptRun, ScriptRunner,
};
pub use session::{
    App, AppShutdown, DurableSessions, LocalRun, LocalSession, is_event, notify_source_changed,
    request_eviction, rerun_all_sessions, rerun_sessions, set_client_config, set_custom_theme,
    set_viewer, viewer_sessions,
};
pub use session_limits::{
    OPTIONS as PROTOCOL_LIMIT_OPTIONS, ProtocolLimits, configure_protocol_limits,
};
pub use session_ws::configure_frontend_build;
pub use snapshots::{Pages, pages};
pub use uploads::{
    PlacedFile, Spooled, StoredFile, UploadLimits, UploadTarget, UploadedFile, UploadedFiles,
    uploaded_files,
};

/// Waits up to `timeout` for the script runs of the process to end.
///
/// Whether none is under way any more: whoever ends the process once the
/// server stopped asks this first, and ends it without finalizing the
/// interpreter when a run is left (see the script threads' module).
#[must_use]
pub fn script_runs_ended(timeout: std::time::Duration) -> bool {
    threads::script_runs_ended(timeout)
}

/// Paths that get a 404 instead of the `index.html` fallback, as in Streamlit,
/// and Streamlit's WebSocket, which Blitnoï does not serve: a page of
/// Streamlit's frontend learns it has no server here, rather than getting
/// the app shell.
const RESERVED_SUFFIXES: [&str; 3] = ["_stcore/health", "_stcore/host-config", "_stcore/stream"];

#[derive(Clone)]
struct ServerState {
    assets: Arc<Assets>,
    app: Arc<App>,
    runner: Arc<dyn ScriptRunner>,
}

impl FromRef<ServerState> for Arc<Assets> {
    fn from_ref(input: &ServerState) -> Self {
        Self::clone(&input.assets)
    }
}

impl FromRef<ServerState> for Arc<App> {
    fn from_ref(input: &ServerState) -> Self {
        Self::clone(&input.app)
    }
}

impl FromRef<ServerState> for Arc<dyn ScriptRunner> {
    fn from_ref(input: &ServerState) -> Self {
        Arc::clone(&input.runner)
    }
}

/// Builds the HTTP router serving the frontend `assets` and running `app`
/// with `runner`.
#[expect(clippy::too_many_lines, reason = "one route per line")]
pub fn router(assets: Assets, app: App, runner: impl ScriptRunner) -> Router {
    let body_limit = app
        .max_upload_bytes()
        .saturating_add(uploads::MULTIPART_OVERHEAD_BYTES);
    // A widget value sent apart is bounded as a browser's message is.
    let value_limit = session_values::max_value_bytes(&app);
    let base_url_path = app.http_options().base_url_path.clone();
    let static_serving = app.http_options().app_static_dir.is_some();
    let script_health_check = app.http_options().script_health_check;
    let observer = app.observer().cloned();
    let app = Arc::new(app);
    let runner: Arc<dyn ScriptRunner> = Arc::new(runner);
    app.attach_runner(Arc::clone(&runner));
    let gate = app.http_options().auth_required.then(|| {
        Arc::new(auth::Gate::new(
            &base_url_path,
            &app.http_options().auth_public_paths,
            Arc::clone(&runner),
            app.http_options()
                .gateway
                .as_ref()
                .and_then(|gateway| gateway.login_url().map(str::to_owned)),
        ))
    });
    let state = ServerState {
        assets: Arc::new(assets),
        app,
        runner,
    };
    let mut routes = Router::new()
        .route("/_stcore/health", get(health).options(preflight))
        // The health check's path before Streamlit moved it under `_stcore`,
        // which probes written for those versions still ask (Blitnoï
        // extension: Streamlit 1.66 answers it with the page).
        .route("/healthz", get(health).options(preflight))
        .route("/_stcore/host-config", get(host_config))
        // The agent API (Streamlit 1.67), every method of each, on or off.
        .route("/_stcore/agent/interact", agent::route("interact"))
        .route("/_stcore/agent/openapi.json", agent::route("openapi.json"))
        .route("/_stcore/agent/mcp", agent::route("mcp"))
        .route(
            "/_stcore/metrics",
            get(metrics::serve).options(metrics::preflight),
        )
        // The endpoints of `st.login`, as in Streamlit, with or without
        // authentication configured.
        .route("/auth/login", get(auth_login))
        .route("/auth/logout", get(auth_logout))
        .route("/oauth2callback", get(auth_callback))
        // The sign-in pages of Blitnoï's own, 404 unless a provider or the
        // gate is in use (docs/specs/speci_issue_8518.md, FR-6).
        .route(
            "/_blitnoi/auth/{route}",
            get(auth::page)
                .post(auth::page)
                .layer(DefaultBodyLimit::max(auth::MAX_FORM_BYTES)),
        )
        // The font of the app's theme, which the pages show their texts in.
        .route("/_blitnoi/auth/font/{family}", get(auth::font))
        // The control endpoint of a supervisor, 404 without its token
        // (docs/specs/gateway_contract.md, §4).
        .route("/_blitnoi/control/status", get(control::status))
        .route(
            "/_blitnoi/control/drain",
            axum::routing::post(control::drain)
                .layer(DefaultBodyLimit::max(control::MAX_BODY_BYTES)),
        )
        .route(
            "/_blitnoi/control/undrain",
            axum::routing::post(control::undrain)
                .layer(DefaultBodyLimit::max(control::MAX_BODY_BYTES)),
        )
        .route(
            "/_blitnoi/control/sessions/end",
            axum::routing::post(control::end_sessions)
                .layer(DefaultBodyLimit::max(control::MAX_BODY_BYTES)),
        )
        .route(
            "/_blitnoi/control/check",
            axum::routing::post(control::check)
                .layer(DefaultBodyLimit::max(control::MAX_BODY_BYTES)),
        )
        .route("/_blitnoi/control/sessions/{id}", get(control::session))
        .route(
            "/_blitnoi/control/sessions/identity",
            axum::routing::post(control::update_identity)
                .layer(DefaultBodyLimit::max(control::MAX_BODY_BYTES)),
        )
        // The files of custom components.
        .route(
            "/component/",
            get(component_not_found).options(component_preflight),
        )
        .route(
            "/component/{*path}",
            get(component_file).options(component_preflight),
        )
        .route(
            "/_stcore/bidi-components/{*path}",
            get(bidi_component_file).options(component_preflight),
        )
        .route("/_blitnoi/session", get(ws::stream))
        .route(
            "/_blitnoi/blob/{scope}/{hash}",
            get(session_payload::payload)
                .merge(put(session_values::put).layer(DefaultBodyLimit::max(value_limit))),
        )
        .route(
            "/_blitnoi/blob/{scope}/dataframe",
            axum::routing::post(session_dataframe::resolve).layer(DefaultBodyLimit::max(8192)),
        )
        // Blitnoï's own endpoints (docs/specs/speci_issue_5105.md, Q6).
        .route(
            client_storage::COOKIES_ENDPOINT,
            axum::routing::post(client_storage::set_cookies),
        )
        .route(
            "/media/{*file}",
            get(media::serve).options(media::preflight),
        )
        .route(
            "/_stcore/upload_file/{session_id}/{file_id}",
            put(uploads::put)
                .delete(uploads::delete)
                .options(uploads::preflight)
                .layer(DefaultBodyLimit::max(body_limit)),
        );
    if static_serving {
        routes = routes.route(
            "/app/static/{*path}",
            get(app_static_file).options(app_static_preflight),
        );
    }
    if script_health_check {
        routes = routes.route(
            "/_stcore/script-health-check",
            get(script_health).options(preflight),
        );
    }
    let gateway = state
        .app
        .http_options()
        .gateway
        .as_ref()
        .filter(|gateway| gateway.checks_identity())
        .map(|gateway| Arc::new(gateway::Checks::new(Arc::clone(gateway), &base_url_path)));
    let forwarded_app = Arc::clone(&state.app);
    let host_check = (!state.app.http_options().allowed_hosts.is_empty())
        .then(|| Arc::new(HostCheck::new(Arc::clone(&state.app), &base_url_path)));
    let isolated = state.app.http_options().cross_origin_isolation;
    let security = Arc::new(security::SecurityHeaders::new(state.app.http_options()));
    let page_state = state.clone();
    let routes = routes.fallback(static_any_method).with_state(state);
    // As in Streamlit, the app is only served below `server.baseUrlPath`.
    let app_router = if base_url_path.is_empty() {
        routes
    } else {
        // A nested router takes `/base` and what lies below `/base/`, not
        // `/base/` itself, where the app's page is: that path goes to the
        // routes as their `/`, which the page answers.
        Router::new()
            .route(&format!("/{base_url_path}/"), get(base_page))
            .with_state(page_state)
            .nest(&format!("/{base_url_path}"), routes)
            .fallback(|| async { (StatusCode::NOT_FOUND, "Not Found") })
    };
    // The gate comes after path security, and before everything else.
    let app_router = match gate {
        Some(gate) => app_router.layer(axum::middleware::from_fn_with_state(gate, auth::gate)),
        None => app_router,
    };
    // The gateway's assertion before the gate, which it opens
    // (docs/specs/gateway_contract.md, FR-5 to FR-7).
    let app_router = match gateway {
        Some(checks) => {
            app_router.layer(axum::middleware::from_fn_with_state(checks, gateway::check))
        }
        None => app_router,
    };
    let app_router = app_router.layer(axum::middleware::from_fn_with_state(
        Arc::new(PathSecurity::new(&base_url_path)),
        path_security,
    ));
    // `server.allowedHosts` holds for every request, not only the
    // WebSocket's handshake: a page that DNS rebinding brought to this
    // server reads none of its answers.
    let app_router = match host_check {
        Some(check) => app_router.layer(axum::middleware::from_fn_with_state(check, host_allowed)),
        None => app_router,
    };
    // Before anything reads them: the headers by which the proxy of
    // `st.App` speaks for the browser, believed only from the proxy.
    let app_router = app_router.layer(axum::middleware::from_fn_with_state(
        forwarded_app,
        forwarded_headers,
    ));
    // `blitnoi.protocol.crossOriginIsolation`: the page, its scripts and
    // workers, its components' pages and what else this server answers all
    // carry the policies that isolate the page, so that the session frontend
    // may share memory with the worker that holds its socket
    // (docs/specs/ui-latency.md). `credentialless` rather than
    // `require-corp`: cross-origin images and scripts still load, without
    // credentials; a browser that does not know it is simply not isolated.
    let app_router = if isolated {
        app_router.layer(axum::middleware::from_fn(cross_origin_isolation))
    } else {
        app_router
    };
    // `nosniff`, the pages that may frame the app, and HSTS over HTTPS, on
    // every response, refusals included (docs/security.md).
    let app_router = app_router.layer(axum::middleware::from_fn_with_state(
        security,
        security::security_headers,
    ));
    // The HTTP requests are counted outside everything else, those refused
    // included (docs/specs/speci_issue_9159.md, FR-6).
    match observer {
        Some(observer) => app_router.layer(axum::middleware::from_fn_with_state(
            observer,
            observe::record_http,
        )),
        None => app_router,
    }
}

/// Removes the headers by which the proxy of `st.App` speaks for the
/// browser, its address and `Host`, unless the request carries the proxy's
/// secret: behind the proxy, a process of the machine could reach the
/// server's loopback port and name any address, to escape the throttling of
/// sign-ins, or any host, to pass `server.allowedHosts`. The secret itself
/// goes no further.
async fn forwarded_headers(
    State(app): State<Arc<App>>,
    mut request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let options = app.http_options();
    let headers = request.headers_mut();
    let trusted = options.forwarded_client_ip
        && options
            .forwarded_token
            .as_deref()
            .zip(headers.get(options::FORWARDED_TOKEN))
            .is_some_and(|(expected, given)| {
                constant_time_eq::constant_time_eq(expected.as_bytes(), given.as_bytes())
            });
    headers.remove(options::FORWARDED_TOKEN);
    if !trusted {
        headers.remove(options::FORWARDED_CLIENT_IP);
        headers.remove(options::FORWARDED_HOST);
    }
    next.run(request).await
}

/// The response headers of a cross-origin isolated page, on every response.
async fn cross_origin_isolation(
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let mut response = next.run(request).await;
    let headers = response.headers_mut();
    headers.insert(
        HeaderName::from_static("cross-origin-opener-policy"),
        HeaderValue::from_static("same-origin"),
    );
    headers.insert(
        HeaderName::from_static("cross-origin-embedder-policy"),
        HeaderValue::from_static("credentialless"),
    );
    response
}

/// The paths Streamlit's path security lets through as they are, computed
/// once: the middleware sees every request.
struct PathSecurity {
    safe_paths: Vec<String>,
    upload_prefix: String,
}

impl PathSecurity {
    fn new(base_url_path: &str) -> Self {
        let base = if base_url_path.is_empty() {
            String::new()
        } else {
            format!("/{base_url_path}")
        };
        Self {
            safe_paths: ["health", "script-health-check", "metrics", "host-config"]
                .iter()
                .map(|route| format!("{base}/_stcore/{route}"))
                .collect(),
            upload_prefix: format!("{base}/_stcore/upload_file/"),
        }
    }

    fn is_safe(&self, path: &str) -> bool {
        self.safe_paths.iter().any(|safe| path == safe) || path.starts_with(&self.upload_prefix)
    }
}

/// Streamlit's path security middleware: paths that could reach outside
/// the app's folders get a bare 400, but for the endpoints that take none.
async fn path_security(
    State(security): State<Arc<PathSecurity>>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    // Starlette sees the path percent-decoded.
    let path = percent_decode(request.uri().path());
    let safe = security.is_safe(&path);
    let unsafe_path = path.starts_with("//")
        || path.starts_with("\\\\")
        || (!safe && {
            let relative = path.trim_start_matches('/');
            !relative.is_empty() && options::is_unsafe_path_pattern(relative)
        });
    if unsafe_path {
        return bad_request();
    }
    next.run(request).await
}

/// The check of `server.allowedHosts` on HTTP requests.
struct HostCheck {
    app: Arc<App>,
    /// The paths of probes, which load balancers and Prometheus ask by the
    /// server's address, not by the app's host name.
    probes: Vec<String>,
    /// The control endpoint's prefix, which a supervisor asks by the
    /// process's address (`docs/specs/gateway_contract.md`, FR-13).
    control: String,
    /// The agent API's routes, which refuse a disallowed `Host` with their
    /// own answer (Streamlit 1.67).
    agent: Vec<String>,
}

impl HostCheck {
    fn new(app: Arc<App>, base_url_path: &str) -> Self {
        let base = if base_url_path.is_empty() {
            String::new()
        } else {
            format!("/{base_url_path}")
        };
        let probes = [
            "/_stcore/health",
            "/_stcore/script-health-check",
            "/_stcore/metrics",
            "/healthz",
        ]
        .iter()
        .map(|route| format!("{base}{route}"))
        .collect();
        let control = format!("{base}{}", gateway::CONTROL_PREFIX);
        let agent = agent::ROUTES
            .iter()
            .map(|route| format!("{base}{route}"))
            .collect();
        Self {
            app,
            probes,
            control,
            agent,
        }
    }
}

async fn host_allowed(
    State(check): State<Arc<HostCheck>>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let http = check.app.http_options();
    // Behind the proxy of `st.App`, the `Host` the browser sent; over
    // HTTP/2, the authority of the URI.
    let name = if http.forwarded_client_ip {
        options::FORWARDED_HOST
    } else {
        HOST.as_str()
    };
    let host = request
        .headers()
        .get(name)
        .and_then(|value| value.to_str().ok())
        .or_else(|| {
            request
                .uri()
                .authority()
                .map(axum::http::uri::Authority::as_str)
        });
    let path = request.uri().path();
    if http.host_allowed(host)
        || check.probes.iter().any(|probe| path == probe)
        || check.agent.iter().any(|route| path == route)
        || path.starts_with(&check.control)
    {
        return next.run(request).await;
    }
    (StatusCode::FORBIDDEN, "Forbidden").into_response()
}

/// Starlette's bare 400: a body, but no content type.
fn bad_request() -> Response {
    let mut response = (StatusCode::BAD_REQUEST, "Bad Request").into_response();
    response.headers_mut().remove(CONTENT_TYPE);
    response
}

/// `path` as browsers send it: UTF-8, its bytes outside printable ASCII,
/// and those the URL standard escapes in a path, percent-encoded.
fn path_form(path: &str) -> String {
    let mut encoded = String::with_capacity(path.len());
    for byte in path.bytes() {
        if byte.is_ascii_graphic() && !b"\"#<>?`{}".contains(&byte) {
            encoded.push(char::from(byte));
        } else {
            #[expect(
                clippy::let_underscore_must_use,
                reason = "writing to a String cannot fail"
            )]
            let _: std::fmt::Result =
                std::fmt::Write::write_fmt(&mut encoded, format_args!("%{byte:02X}"));
        }
    }
    encoded
}

/// A URL path, percent-decoded as ASGI servers give it.
#[expect(
    clippy::arithmetic_side_effects,
    reason = "each arm of `hex` takes off the start of its own range, and two hex digits make at most 0xff"
)]
fn percent_decode(path: &str) -> String {
    let hex = |b: u8| match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    };
    let mut rest = path.as_bytes();
    let mut decoded = Vec::with_capacity(rest.len());
    while let Some((&byte, tail)) = rest.split_first() {
        if byte == b'%'
            && let [high, low, after @ ..] = tail
            && let (Some(high), Some(low)) = (hex(*high), hex(*low))
        {
            decoded.push(high * 16 + low);
            rest = after;
        } else {
            decoded.push(byte);
            rest = tail;
        }
    }
    String::from_utf8_lossy(&decoded).into_owned()
}

/// Sets the CORS header Streamlit's options call for, if any.
fn allow_origin(response: &mut Response, app: &App, request: &HeaderMap) {
    if let Some(origin) = app.http_options().cors_origin(request.get(ORIGIN)) {
        response
            .headers_mut()
            .insert(ACCESS_CONTROL_ALLOW_ORIGIN, origin);
    }
}

async fn health(State(app): State<Arc<App>>, headers: HeaderMap) -> Response {
    let mut response = ([(CACHE_CONTROL, "no-cache")], "ok").into_response();
    // As in Streamlit, the frontend gets its XSRF cookie here, before it
    // connects.
    if app.xsrf_protection() {
        let cookie = xsrf::set_cookie(&headers, app.http_options());
        response.headers_mut().insert(SET_COOKIE, cookie);
    }
    allow_origin(&mut response, &app, &headers);
    response
}

/// How long `/_stcore/script-health-check` waits for the script.
const SCRIPT_HEALTH_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(60);

/// Streamlit's `server.scriptHealthCheckEnabled` endpoint: runs the script
/// in a session of its own, and says whether it ran without an error.
/// One run at a time: probes that overlap a run, or come while a run that
/// ran out of time still goes, wait for it rather than start their own.
async fn script_health(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    headers: HeaderMap,
) -> Response {
    let check = {
        let lock = app.health_check();
        async move {
            let running = lock.lock_owned().await;
            // The lock is held until the script is over, whether or not
            // the probe still waits.
            tokio::spawn(async move {
                let _running = running;
                tokio::task::spawn_blocking(move || runner.check_script())
                    .await
                    .unwrap_or(false)
            })
            .await
        }
    };
    let (status, message) = match tokio::time::timeout(SCRIPT_HEALTH_TIMEOUT, check).await {
        Ok(Ok(true)) => (StatusCode::OK, "ok"),
        Ok(_) => (StatusCode::SERVICE_UNAVAILABLE, "error"),
        Err(_) => (StatusCode::SERVICE_UNAVAILABLE, "timeout"),
    };
    let mut response = (status, [(CACHE_CONTROL, "no-cache")], message).into_response();
    allow_origin(&mut response, &app, &headers);
    if app.xsrf_protection() {
        let cookie = xsrf::set_cookie(&headers, app.http_options());
        response.headers_mut().insert(SET_COOKIE, cookie);
    }
    response
}

/// Starlette's answer to an `HTTPException`: its detail, as plain text.
fn http_exception(status: StatusCode, detail: &'static str) -> Response {
    (status, detail).into_response()
}

async fn component_not_found() -> Response {
    http_exception(StatusCode::NOT_FOUND, "Component not found")
}

/// A file of a custom component, which the browser loads in its iframe.
async fn component_file(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    axum::extract::Path(request_path): axum::extract::Path<String>,
    headers: HeaderMap,
) -> Response {
    let (name, filename) = match request_path.split_once('/') {
        Some((name, filename)) => (name.to_owned(), filename.to_owned()),
        None => (request_path, String::new()),
    };
    if name.is_empty() {
        return component_not_found().await;
    }
    #[expect(
        clippy::case_sensitive_file_extension_comparisons,
        reason = "case-sensitive, as Streamlit's `str.endswith`"
    )]
    let no_cache = filename.is_empty() || filename.ends_with(".html");
    let found = tokio::task::spawn_blocking(move || runner.component_file(&name, &filename))
        .await
        .unwrap_or(ComponentFile::NotFound);
    let (path, content_type) = match found {
        ComponentFile::NotFound => return component_not_found().await,
        ComponentFile::BadRequest => {
            return http_exception(StatusCode::BAD_REQUEST, "Bad Request");
        }
        ComponentFile::File { path, content_type } => (path, content_type),
    };
    let Ok((data, size)) = file_body(path).await else {
        return http_exception(StatusCode::NOT_FOUND, "read error");
    };
    // As Starlette writes the types of text.
    let content_type = if content_type.starts_with("text/") && !content_type.contains("charset=") {
        format!("{content_type}; charset=utf-8")
    } else {
        content_type
    };
    let cache_control = if no_cache { "no-cache" } else { "public" };
    let mut response = (
        [
            (CONTENT_TYPE, content_type),
            (CACHE_CONTROL, cache_control.to_owned()),
            (CONTENT_LENGTH, size.to_string()),
        ],
        data,
    )
        .into_response();
    allow_origin(&mut response, &app, &headers);
    response
}

/// How much of a file on disk goes to the browser at a time.
const FILE_CHUNK_BYTES: usize = 64 * 1024;

/// The file at `path` as a response body, streamed, with its size: a large
/// file never sits whole in memory, once per request. Fails when the file
/// cannot be opened, or is no file.
async fn file_body(path: impl AsRef<std::path::Path>) -> std::io::Result<(Body, u64)> {
    let file = tokio::fs::File::open(path).await?;
    let metadata = file.metadata().await?;
    if metadata.is_dir() {
        return Err(std::io::Error::other("a directory"));
    }
    let body = Body::from_stream(FileStream {
        file,
        buffer: vec![0; FILE_CHUNK_BYTES],
    });
    Ok((body, metadata.len()))
}

/// A file read chunk by chunk, as a stream of bytes.
struct FileStream {
    file: tokio::fs::File,
    buffer: Vec<u8>,
}

impl Stream for FileStream {
    type Item = std::io::Result<Bytes>;

    fn poll_next(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        let this = self.get_mut();
        let mut buffer = ReadBuf::new(&mut this.buffer);
        if let Err(error) = ready!(Pin::new(&mut this.file).poll_read(cx, &mut buffer)) {
            return Poll::Ready(Some(Err(error)));
        }
        let read = buffer.filled();
        if read.is_empty() {
            return Poll::Ready(None);
        }
        Poll::Ready(Some(Ok(Bytes::copy_from_slice(read))))
    }
}

/// A file of the asset folder of a component v2, which the frontend loads.
async fn bidi_component_file(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    axum::extract::Path(request_path): axum::extract::Path<String>,
    headers: HeaderMap,
) -> Response {
    // As Streamlit answers, with CORS headers.
    let text = |status: StatusCode, body: &'static str| {
        let mut response = (status, body).into_response();
        allow_origin(&mut response, &app, &headers);
        response
    };
    let (name, filename) = match request_path.split_once('/') {
        Some((name, filename)) => (name.to_owned(), filename.to_owned()),
        None => (request_path, String::new()),
    };
    #[expect(
        clippy::case_sensitive_file_extension_comparisons,
        reason = "case-sensitive, as Streamlit's `str.endswith`"
    )]
    let html = filename.ends_with(".html");
    let found = tokio::task::spawn_blocking(move || runner.bidi_component_file(&name, &filename))
        .await
        .unwrap_or(ComponentFile::NotFound);
    let (path, content_type) = match found {
        ComponentFile::NotFound => return text(StatusCode::NOT_FOUND, "not found"),
        ComponentFile::BadRequest => return text(StatusCode::BAD_REQUEST, "Bad Request"),
        ComponentFile::File { path, content_type } => (path, content_type),
    };
    let Ok((data, size)) = file_body(path).await else {
        return text(StatusCode::NOT_FOUND, "read error");
    };
    let content_type = if content_type.starts_with("text/") && !content_type.contains("charset=") {
        format!("{content_type}; charset=utf-8")
    } else {
        content_type
    };
    let cache_control = if html { "no-cache" } else { "public" };
    let mut response = (
        [
            (CONTENT_TYPE, content_type),
            (CACHE_CONTROL, cache_control.to_owned()),
            (CONTENT_LENGTH, size.to_string()),
        ],
        data,
    )
        .into_response();
    allow_origin(&mut response, &app, &headers);
    response
}

async fn component_preflight(State(app): State<Arc<App>>, headers: HeaderMap) -> Response {
    let mut response = StatusCode::NO_CONTENT.into_response();
    allow_origin(&mut response, &app, &headers);
    response
}

async fn auth_login(
    State(runner): State<Arc<dyn ScriptRunner>>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
) -> Response {
    auth_endpoint("login", runner, query, headers).await
}

async fn auth_logout(
    State(runner): State<Arc<dyn ScriptRunner>>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
) -> Response {
    let mut response = auth_endpoint("logout", runner, query, headers).await;
    response
        .headers_mut()
        .insert("clear-site-data", HeaderValue::from_static("\"cache\""));
    response
}

async fn auth_callback(
    State(runner): State<Arc<dyn ScriptRunner>>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
) -> Response {
    auth_endpoint("callback", runner, query, headers).await
}

/// Hands a request to an endpoint of `st.login` to the runner, which
/// talks to the identity provider.
async fn auth_endpoint(
    route: &'static str,
    runner: Arc<dyn ScriptRunner>,
    query: Option<String>,
    headers: HeaderMap,
) -> Response {
    let headers: Vec<(String, String)> = headers
        .iter()
        .map(|(name, value)| {
            let value = value.as_bytes().iter().copied().map(char::from).collect();
            (name.as_str().to_owned(), value)
        })
        .collect();
    let query = query.unwrap_or_default();
    let answer = tokio::task::spawn_blocking(move || runner.auth_request(route, &query, &headers))
        .await
        .unwrap_or_else(|_| AuthResponse {
            status: 500,
            ..AuthResponse::default()
        });
    // Signing in or out changes who a cookie names, for the gate too.
    if auth::sets_identity_cookie(&answer) {
        forget_identities();
    }
    auth::into_response(answer)
}

async fn preflight(State(app): State<Arc<App>>, headers: HeaderMap) -> Response {
    let mut response = (StatusCode::NO_CONTENT, [(CACHE_CONTROL, "no-cache")]).into_response();
    allow_origin(&mut response, &app, &headers);
    response
}

/// A file of the app's `static` folder, which `server.enableStaticServing`
/// serves, to any origin, as Streamlit does.
async fn app_static_file(
    State(app): State<Arc<App>>,
    axum::extract::Path(path): axum::extract::Path<String>,
) -> Response {
    let file = match app.http_options().app_static_file(&path) {
        Ok(file) => file,
        Err(StaticFileError::Unsafe) => return bad_request(),
        Err(StaticFileError::NotFound) => {
            return (StatusCode::NOT_FOUND, "File not found").into_response();
        }
        Err(StaticFileError::TooLarge) => {
            return (StatusCode::NOT_FOUND, "File is too large").into_response();
        }
    };
    let Ok((body, size)) = file_body(&file).await else {
        return (StatusCode::NOT_FOUND, "File not found").into_response();
    };
    // As Starlette writes them: text in UTF-8.
    let mut content_type = static_content_type(&file);
    if content_type.starts_with("text/") {
        content_type.push_str("; charset=utf-8");
    }
    let content_type = HeaderValue::from_str(&content_type)
        .unwrap_or(HeaderValue::from_static("application/octet-stream"));
    (
        [
            (CONTENT_TYPE, content_type),
            (CONTENT_LENGTH, HeaderValue::from(size)),
            (ACCESS_CONTROL_ALLOW_ORIGIN, HeaderValue::from_static("*")),
            (X_CONTENT_TYPE_OPTIONS, HeaderValue::from_static("nosniff")),
        ],
        body,
    )
        .into_response()
}

async fn app_static_preflight() -> impl IntoResponse {
    (
        StatusCode::NO_CONTENT,
        [
            (ACCESS_CONTROL_ALLOW_ORIGIN, "*"),
            (ACCESS_CONTROL_ALLOW_METHODS, "GET, OPTIONS"),
            (ACCESS_CONTROL_ALLOW_HEADERS, "Content-Type"),
        ],
    )
}

async fn host_config(State(app): State<Arc<App>>) -> impl IntoResponse {
    // Streamlit's default origins are Community Cloud domains, which have no
    // business controlling a self-hosted Blitnoï app, so the list holds only
    // the origins the user sets (`client.allowedOrigins`).
    let mut config = json!({
        "allowedOrigins": app.http_options().host_allowed_origins,
        "useExternalAuthToken": false,
        "enableCustomParentMessages": false,
        "enforceDownloadInNewTab": false,
        "metricsUrl": "",
        "blockErrorDialogs": false,
        "resourceCrossOriginMode": null,
        "blitnoiSessionProtocol": true,
    });
    // Once browser storage is in use, the patched frontend sends its
    // snapshot with its first message (docs/specs/speci_issue_5105.md,
    // FR-4); the stock one ignores the key.
    if let Some(storage) = client_storage().host_config()
        && let Some(config) = config.as_object_mut()
    {
        config.insert("blitnoiClientStorage".to_owned(), storage);
    }
    ([(CACHE_CONTROL, "no-cache")], Json(config))
}

fn static_file(
    assets: &Assets,
    app: &App,
    original: &Uri,
    uri: &Uri,
    headers: &HeaderMap,
) -> Response {
    // Below `server.baseUrlPath`, the path the app sees.
    let path = uri.path();

    // A path like //example.com could be taken for a protocol-relative URL.
    if original.path().starts_with("//") {
        return (StatusCode::BAD_REQUEST, "Bad Request").into_response();
    }

    let redirect = |mut location: String| {
        if let Some(query) = original.query() {
            location.push('?');
            location.push_str(query);
        }
        (
            StatusCode::MOVED_PERMANENTLY,
            [(LOCATION, location), (CACHE_CONTROL, "no-cache".to_owned())],
        )
            .into_response()
    };
    // The app's own path gets its trailing slash, which its relative asset
    // URLs need, as Starlette's mount gives it: temporarily, to the full URL.
    let base_url_path = &app.http_options().base_url_path;
    if !base_url_path.is_empty() && original.path() == format!("/{base_url_path}") {
        let scheme = if app.http_options().secure_cookies {
            "https"
        } else {
            "http"
        };
        let host = headers
            .get(HOST)
            .and_then(|host| host.to_str().ok())
            .unwrap_or("localhost");
        let mut location = format!("{scheme}://{host}/{base_url_path}/");
        if let Some(query) = original.query() {
            location.push('?');
            location.push_str(query);
        }
        return (StatusCode::TEMPORARY_REDIRECT, [(LOCATION, location)]).into_response();
    }
    if path.len() > 1 && path.ends_with('/') {
        return redirect(original.path().trim_end_matches('/').to_owned());
    }

    let key = match path.strip_prefix('/').unwrap_or(path) {
        "" => INDEX,
        key => key,
    };
    let asset = match assets.get(key) {
        Some(asset) => asset,
        None if RESERVED_SUFFIXES
            .iter()
            .any(|suffix| path.ends_with(suffix))
            || agent::is_reserved(path) =>
        {
            // Starlette's own 404.
            return (StatusCode::NOT_FOUND, "Not Found").into_response();
        }
        // Client-side routing: unknown paths get the app shell.
        None => match assets.get(INDEX) {
            Some(index) => index,
            None => return StatusCode::NOT_FOUND.into_response(),
        },
    };

    // The page declares the request's language, when blitnoi.i18n.setHtmlLang
    // asks for it (docs/specs/speci_issue_1353.md, FR-18).
    let accept_language = headers
        .get(ACCEPT_LANGUAGE)
        .and_then(|value| value.to_str().ok());
    let localized = assets.localized_index(asset, original.query(), accept_language);
    let asset = localized.as_ref().unwrap_or(asset);

    let accept_encoding = headers
        .get(ACCEPT_ENCODING)
        .and_then(|value| value.to_str().ok());
    // The server compresses its files as it starts (Assets::compress_in_background):
    // a file asked for before its turn, or a localized page, is compressed
    // for the next browsers, meanwhile it goes as it is.
    if asset.wants_compressing(accept_encoding) {
        asset.compress_in_background();
    }
    let representation = asset.representation(accept_encoding);
    let cache_headers = [
        (ETAG, representation.etag.clone()),
        (CACHE_CONTROL, asset.cache_control.clone()),
    ];
    if headers
        .get(IF_NONE_MATCH)
        .is_some_and(|value| etag_matches(value, asset))
    {
        return (StatusCode::NOT_MODIFIED, cache_headers).into_response();
    }

    // The representation shares the file's buffer: the body is never copied.
    let mut response = (
        cache_headers,
        [(CONTENT_TYPE, asset.content_type.clone())],
        representation.body,
    )
        .into_response();
    if asset.compressible {
        let response_headers = response.headers_mut();
        response_headers.insert(VARY, HeaderValue::from_static("Accept-Encoding"));
        if let Some(encoding) = representation.encoding {
            response_headers.insert(CONTENT_ENCODING, HeaderValue::from_static(encoding.name()));
        }
    }
    response
}

/// What lies below the app's root and no route serves, for every method:
/// the app's files and page for GET and HEAD. Any other method gets a 405,
/// but for a path with trailing slashes, sent back without them with its
/// method and body (a 308, as Streamlit 1.67 does for a pasted MCP URL),
/// and for the agent API's reserved paths, which are a 404.
async fn static_any_method(
    method: axum::http::Method,
    State(assets): State<Arc<Assets>>,
    State(app): State<Arc<App>>,
    OriginalUri(original): OriginalUri,
    uri: Uri,
    headers: HeaderMap,
) -> Response {
    if method == axum::http::Method::GET || method == axum::http::Method::HEAD {
        return static_file(&assets, &app, &original, &uri, &headers);
    }
    let path = uri.path();
    if original.path().starts_with("//") {
        return (StatusCode::BAD_REQUEST, "Bad Request").into_response();
    }
    if path.len() > 1 && path.ends_with('/') {
        return agent::permanent_redirect(original.path(), original.query());
    }
    if agent::is_reserved(path) {
        return (StatusCode::NOT_FOUND, "Not Found").into_response();
    }
    (
        StatusCode::METHOD_NOT_ALLOWED,
        [(axum::http::header::ALLOW, "GET,HEAD")],
    )
        .into_response()
}

/// The app's page at `/base/`, which the routes nested below
/// `server.baseUrlPath` do not take: their `/`.
async fn base_page(
    State(assets): State<Arc<Assets>>,
    State(app): State<Arc<App>>,
    OriginalUri(original): OriginalUri,
    headers: HeaderMap,
) -> Response {
    static_file(&assets, &app, &original, &Uri::from_static("/"), &headers)
}

/// Weak comparison, which is what `If-None-Match` uses (RFC 9110, 13.1.2),
/// with the tag of the file in any of its encodings.
fn etag_matches(if_none_match: &HeaderValue, asset: &assets::Asset) -> bool {
    let Ok(value) = if_none_match.to_str() else {
        return false;
    };
    value
        .split(',')
        .map(str::trim)
        .any(|tag| tag == "*" || asset.has_etag(tag.strip_prefix("W/").unwrap_or(tag).as_bytes()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::body::to_bytes;
    use axum::http::header::{CONTENT_SECURITY_POLICY, STRICT_TRANSPORT_SECURITY, X_FRAME_OPTIONS};
    use axum::http::{Method, Request};
    use tower::ServiceExt as _;

    const JS: &str = "/static/js/index.abc123.js";

    async fn send(request: Request<Body>) -> Response {
        let assets = Assets::from_files([
            (
                "index.html".to_owned(),
                Bytes::from_static(b"<html>app</html>"),
            ),
            ("manifest.json".to_owned(), Bytes::from_static(b"{}")),
            (
                JS.trim_start_matches('/').to_owned(),
                Bytes::from_static(b"console.log(1)"),
            ),
        ]);
        router(assets, App::new("app.py"), |_: ScriptRun| {})
            .oneshot(request)
            .await
            .unwrap()
    }

    async fn fetch(uri: &str) -> Response {
        send(Request::get(uri).body(Body::empty()).unwrap()).await
    }

    #[tokio::test]
    async fn forwarded_headers_count_only_from_the_proxy() {
        let options = HttpOptions {
            forwarded_client_ip: true,
            forwarded_token: Some("secret".to_owned()),
            allowed_hosts: vec!["app.example".to_owned()],
            ..HttpOptions::default()
        };
        let assets = Assets::from_files([(
            "index.html".to_owned(),
            Bytes::from_static(b"<html>app</html>"),
        )]);
        let app = router(
            assets,
            App::new("app.py").with_http_options(options),
            |_: ScriptRun| {},
        );
        let status = |token: Option<&'static str>| {
            let app = app.clone();
            async move {
                let mut request = Request::get("/").header("x-blitnoi-host", "app.example");
                if let Some(token) = token {
                    request = request.header("x-blitnoi-proxy", token);
                }
                app.oneshot(request.body(Body::empty()).unwrap())
                    .await
                    .unwrap()
                    .status()
            }
        };
        assert_eq!(status(Some("secret")).await, StatusCode::OK);
        // A process that reached the port names the host it likes: it is
        // not believed.
        assert_ne!(status(None).await, StatusCode::OK);
        assert_ne!(status(Some("guess")).await, StatusCode::OK);
    }

    fn header(response: &Response, name: HeaderName) -> &str {
        response.headers()[name].to_str().unwrap()
    }

    async fn body(response: Response) -> Bytes {
        to_bytes(response.into_body(), usize::MAX).await.unwrap()
    }

    #[tokio::test]
    async fn serves_index_at_root_without_caching() {
        let response = fetch("/").await;

        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(header(&response, CONTENT_TYPE), "text/html; charset=utf-8");
        assert_eq!(header(&response, CACHE_CONTROL), "no-cache");
        assert_eq!(body(response).await, "<html>app</html>");
    }

    #[tokio::test]
    async fn isolates_the_page_and_everything_it_loads_when_asked() {
        let assets = Assets::from_files([
            (
                "index.html".to_owned(),
                Bytes::from_static(b"<html>app</html>"),
            ),
            (
                JS.trim_start_matches('/').to_owned(),
                Bytes::from_static(b"console.log(1)"),
            ),
        ]);
        let app = App::new("app.py").with_http_options(HttpOptions {
            cross_origin_isolation: true,
            ..HttpOptions::default()
        });
        let routes = router(assets, app, |_: ScriptRun| {});
        for uri in ["/", JS, "/_stcore/health"] {
            let response = routes
                .clone()
                .oneshot(Request::get(uri).body(Body::empty()).unwrap())
                .await
                .unwrap();
            assert_eq!(
                response.headers()["cross-origin-opener-policy"],
                "same-origin",
                "{uri}"
            );
            assert_eq!(
                response.headers()["cross-origin-embedder-policy"],
                "credentialless",
                "{uri}"
            );
        }
        // Without the option, nothing isolates the page.
        let plain = fetch("/").await;
        assert!(!plain.headers().contains_key("cross-origin-opener-policy"));
        assert!(!plain.headers().contains_key("cross-origin-embedder-policy"));
    }

    #[tokio::test]
    async fn protects_every_response_in_the_browser() {
        for uri in ["/", JS, "/_stcore/health", "/missing.js"] {
            let response = fetch(uri).await;
            assert_eq!(
                header(&response, X_CONTENT_TYPE_OPTIONS),
                "nosniff",
                "{uri}"
            );
            assert_eq!(
                header(&response, CONTENT_SECURITY_POLICY),
                "frame-ancestors 'self'",
                "{uri}"
            );
            assert_eq!(header(&response, X_FRAME_OPTIONS), "SAMEORIGIN", "{uri}");
            // HSTS is off by default.
            assert!(!response.headers().contains_key(STRICT_TRANSPORT_SECURITY));
        }

        let assets = Assets::from_files([(
            "index.html".to_owned(),
            Bytes::from_static(b"<html>app</html>"),
        )]);
        let app = App::new("app.py").with_http_options(HttpOptions {
            frame_ancestors: Vec::new(),
            hsts_max_age_secs: 600,
            ..HttpOptions::default()
        });
        let routes = router(assets, app, |_: ScriptRun| {});
        let get = |proto: Option<&str>| {
            let mut request = Request::get("/");
            if let Some(proto) = proto {
                request = request.header("x-forwarded-proto", proto);
            }
            routes.clone().oneshot(request.body(Body::empty()).unwrap())
        };
        // No source: any page may frame the app, as on Streamlit.
        let plain = get(None).await.unwrap();
        assert!(!plain.headers().contains_key(CONTENT_SECURITY_POLICY));
        assert!(!plain.headers().contains_key(X_FRAME_OPTIONS));
        // HSTS over HTTPS only.
        assert!(!plain.headers().contains_key(STRICT_TRANSPORT_SECURITY));
        let proxied = get(Some("https")).await.unwrap();
        assert_eq!(header(&proxied, STRICT_TRANSPORT_SECURITY), "max-age=600");
    }

    #[tokio::test]
    async fn serves_the_page_below_the_base_url_path() {
        let assets = Assets::from_files([(
            "index.html".to_owned(),
            Bytes::from_static(b"<html>app</html>"),
        )])
        .with_file(
            "_blitnoi/manifest.webmanifest",
            Bytes::from_static(b"{\"name\":\"app\"}"),
        );
        let app = App::new("app.py").with_http_options(HttpOptions {
            base_url_path: "team/app".to_owned(),
            ..HttpOptions::default()
        });
        let routes = router(assets, app, |_: ScriptRun| {});
        let get = |uri: &str| {
            routes
                .clone()
                .oneshot(Request::get(uri).body(Body::empty()).unwrap())
        };

        let redirect = get("/team/app?x=1").await.unwrap();
        assert_eq!(redirect.status(), StatusCode::TEMPORARY_REDIRECT);
        assert_eq!(
            header(&redirect, LOCATION),
            "http://localhost/team/app/?x=1"
        );
        let page = get("/team/app/?x=1").await.unwrap();
        assert_eq!(page.status(), StatusCode::OK);
        assert_eq!(body(page).await, "<html>app</html>");
        let manifest = get("/team/app/_blitnoi/manifest.webmanifest")
            .await
            .unwrap();
        assert_eq!(header(&manifest, CONTENT_TYPE), "application/manifest+json");
        assert_eq!(header(&manifest, CACHE_CONTROL), "no-cache");
        assert_eq!(get("/").await.unwrap().status(), StatusCode::NOT_FOUND);
    }

    #[tokio::test]
    async fn serves_hashed_bundle_as_immutable() {
        let response = fetch(JS).await;

        assert_eq!(response.status(), StatusCode::OK);
        assert!(header(&response, CONTENT_TYPE).contains("javascript"));
        assert_eq!(
            header(&response, CACHE_CONTROL),
            "public, immutable, max-age=31536000"
        );
        assert_eq!(body(response).await, "console.log(1)");
    }

    #[tokio::test]
    async fn does_not_cache_manifest() {
        let response = fetch("/manifest.json").await;

        assert_eq!(header(&response, CACHE_CONTROL), "no-cache");
    }

    #[tokio::test]
    async fn falls_back_to_index_for_unknown_paths() {
        let response = fetch("/some_page").await;

        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(header(&response, CACHE_CONTROL), "no-cache");
        assert_eq!(body(response).await, "<html>app</html>");
    }

    #[tokio::test]
    async fn reserved_paths_do_not_fall_back() {
        let response = fetch("/prefix/_stcore/host-config").await;

        assert_eq!(response.status(), StatusCode::NOT_FOUND);
    }

    #[tokio::test]
    async fn matching_etag_returns_not_modified() {
        let etag = header(&fetch(JS).await, ETAG).to_owned();
        let request = Request::get(JS)
            .header(IF_NONE_MATCH, format!("\"other\", W/{etag}"))
            .body(Body::empty())
            .unwrap();

        let response = send(request).await;

        assert_eq!(response.status(), StatusCode::NOT_MODIFIED);
        assert_eq!(header(&response, ETAG), etag);
        assert!(body(response).await.is_empty());
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn text_files_go_compressed_once_ready() {
        let script = "console.log('blitnoi');\n".repeat(500);
        let assets = Assets::from_files([
            (
                "index.html".to_owned(),
                Bytes::from_static(b"<html></html>"),
            ),
            (
                JS.trim_start_matches('/').to_owned(),
                Bytes::from(script.clone()),
            ),
        ]);
        let app = router(assets, App::new("app.py"), |_: ScriptRun| {});
        let get = |accept: &'static str| {
            Request::get(JS)
                .header(ACCEPT_ENCODING, accept)
                .body(Body::empty())
                .unwrap()
        };

        let first = app.clone().oneshot(get("gzip, deflate, br")).await.unwrap();
        assert_eq!(header(&first, VARY), "Accept-Encoding");
        let mut compressed = None;
        for _ in 0..200 {
            let response = app.clone().oneshot(get("gzip, deflate, br")).await.unwrap();
            if response.headers().contains_key(CONTENT_ENCODING) {
                compressed = Some(response);
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
        let compressed = compressed.expect("the file was never compressed");
        assert_eq!(header(&compressed, CONTENT_ENCODING), "br");
        let etag = header(&compressed, ETAG).to_owned();
        assert!(body(compressed).await.len().saturating_mul(4) < script.len());

        // A browser that takes no compression gets the file as it is.
        let plain = app.clone().oneshot(get("identity")).await.unwrap();
        assert!(!plain.headers().contains_key(CONTENT_ENCODING));
        assert_eq!(body(plain).await, script);

        // The tag of the compressed file revalidates it.
        let revalidate = Request::get(JS)
            .header(ACCEPT_ENCODING, "br")
            .header(IF_NONE_MATCH, etag)
            .body(Body::empty())
            .unwrap();
        let response = app.oneshot(revalidate).await.unwrap();
        assert_eq!(response.status(), StatusCode::NOT_MODIFIED);
    }

    #[tokio::test]
    async fn redirects_trailing_slash_keeping_query() {
        let response = fetch("/some_page/?a=1").await;

        assert_eq!(response.status(), StatusCode::MOVED_PERMANENTLY);
        assert_eq!(header(&response, LOCATION), "/some_page?a=1");
    }

    #[tokio::test]
    async fn rejects_protocol_relative_paths() {
        let response = fetch("//example.com").await;

        assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    }

    #[tokio::test]
    async fn head_returns_headers_without_body() {
        let request = Request::head("/").body(Body::empty()).unwrap();

        let response = send(request).await;

        assert_eq!(response.status(), StatusCode::OK);
        assert!(body(response).await.is_empty());
    }

    #[tokio::test]
    async fn rejects_other_methods_on_static_files() {
        let request = Request::post("/").body(Body::empty()).unwrap();

        let response = send(request).await;

        assert_eq!(response.status(), StatusCode::METHOD_NOT_ALLOWED);
    }

    #[tokio::test]
    async fn agent_routes_answer_every_method_and_link_their_description() {
        for method in ["GET", "POST", "PUT", "DELETE"] {
            for route in agent::ROUTES {
                let request = Request::builder()
                    .method(method)
                    .uri(route)
                    .body(Body::empty())
                    .unwrap();
                let response = send(request).await;
                // A runner without the API answers 404, never the page.
                assert_eq!(response.status(), StatusCode::NOT_FOUND, "{method} {route}");
                assert_eq!(
                    header(&response, HeaderName::from_static("link")),
                    "<openapi.json>; rel=\"service-desc\""
                );
            }
        }
    }

    #[tokio::test]
    async fn other_methods_get_a_308_with_a_trailing_slash_and_a_404_on_reserved_paths() {
        let request = Request::post("/_stcore/agent/mcp/?a=1")
            .body(Body::empty())
            .unwrap();
        let response = send(request).await;
        assert_eq!(response.status(), StatusCode::PERMANENT_REDIRECT);
        assert_eq!(header(&response, LOCATION), "../mcp?a=1");

        for path in ["/page2/_stcore/agent/mcp", "/_stcore/agent/foo"] {
            let post = Request::post(path).body(Body::empty()).unwrap();
            assert_eq!(send(post).await.status(), StatusCode::NOT_FOUND, "{path}");
            assert_eq!(fetch(path).await.status(), StatusCode::NOT_FOUND, "{path}");
        }
        // A GET with a trailing slash still goes to the path without it.
        assert_eq!(
            fetch("/page2/").await.status(),
            StatusCode::MOVED_PERMANENTLY
        );
    }

    #[tokio::test]
    async fn health_reports_ok() {
        let response = fetch("/_stcore/health").await;

        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(header(&response, CACHE_CONTROL), "no-cache");
        assert_eq!(body(response).await, "ok");
    }

    #[tokio::test]
    async fn health_answers_on_its_former_path_too() {
        let response = fetch("/healthz").await;

        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(body(response).await, "ok");
    }

    #[tokio::test]
    async fn health_sets_the_xsrf_cookie() {
        let response = fetch("/_stcore/health").await;

        let cookie = header(&response, SET_COOKIE);
        assert!(cookie.starts_with("_streamlit_xsrf=2|"));
        assert!(cookie.ends_with("; Path=/; SameSite=Lax"));
    }

    #[tokio::test]
    async fn health_answers_preflight() {
        let request = Request::builder()
            .method(Method::OPTIONS)
            .uri("/_stcore/health")
            .body(Body::empty())
            .unwrap();

        let response = send(request).await;

        assert_eq!(response.status(), StatusCode::NO_CONTENT);
    }

    #[tokio::test]
    async fn app_static_files_are_streamed_with_their_size() {
        let dir = std::env::temp_dir().join(format!("blitnoi-static-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();
        let content = "hello ".repeat(100_000);
        std::fs::write(dir.join("big.txt"), &content).unwrap();
        let app = App::new("app.py").with_http_options(HttpOptions {
            app_static_dir: Some(dir.clone()),
            ..HttpOptions::default()
        });
        let router = router(Assets::from_files([]), app, |_: ScriptRun| {});

        let response = router
            .clone()
            .oneshot(
                Request::get("/app/static/big.txt")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(header(&response, CONTENT_LENGTH), content.len().to_string());
        assert_eq!(header(&response, CONTENT_TYPE), "text/plain; charset=utf-8");
        assert_eq!(body(response).await, content);

        let missing = router
            .oneshot(
                Request::get("/app/static/missing.txt")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(missing.status(), StatusCode::NOT_FOUND);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[tokio::test]
    async fn allowed_hosts_hold_for_every_request_but_probes() {
        let assets = Assets::from_files([(
            "index.html".to_owned(),
            Bytes::from_static(b"<html>app</html>"),
        )]);
        let app = App::new("app.py").with_http_options(HttpOptions {
            allowed_hosts: vec!["app.example.com".to_owned()],
            ..HttpOptions::default()
        });
        let router = router(assets, app, |_: ScriptRun| {});
        let get = |path: &str, host: &str| {
            router.clone().oneshot(
                Request::get(path)
                    .header(HOST, host)
                    .body(Body::empty())
                    .unwrap(),
            )
        };

        // The page, as DNS rebinding would bring it to another site.
        assert_eq!(
            get("/", "evil.example").await.unwrap().status(),
            StatusCode::FORBIDDEN
        );
        assert_eq!(
            get("/_stcore/host-config", "evil.example")
                .await
                .unwrap()
                .status(),
            StatusCode::FORBIDDEN
        );
        assert_eq!(
            get("/", "app.example.com:8501").await.unwrap().status(),
            StatusCode::OK
        );
        // A load balancer asks by the server's address.
        assert_eq!(
            get("/_stcore/health", "10.0.0.7:8501")
                .await
                .unwrap()
                .status(),
            StatusCode::OK
        );
        assert_eq!(
            get("/healthz", "10.0.0.7:8501").await.unwrap().status(),
            StatusCode::OK
        );
    }

    #[tokio::test]
    async fn the_sign_in_pages_get_the_font_of_the_theme_through_the_gate() {
        const FONT: &str = "static/media/SourceSansVF-Upright.ttf.abc123.woff2";
        let assets = || Assets::from_files([(FONT.to_owned(), Bytes::from_static(b"wOF2"))]);
        let app = App::new("app.py").with_http_options(HttpOptions {
            auth_pages: true,
            auth_required: true,
            ..HttpOptions::default()
        });
        let router = router(assets(), app, |_: ScriptRun| {});
        let get = |path: &str| {
            router
                .clone()
                .oneshot(Request::get(path).body(Body::empty()).unwrap())
        };

        let response = get("/_blitnoi/auth/font/sans-serif").await.unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(header(&response, CONTENT_TYPE), "font/woff2");
        assert_eq!(header(&response, CACHE_CONTROL), "public, max-age=604800");
        let etag = header(&response, ETAG).to_owned();
        assert_eq!(body(response).await, "wOF2");
        let again = router
            .clone()
            .oneshot(
                Request::get("/_blitnoi/auth/font/sans-serif")
                    .header(IF_NONE_MATCH, etag)
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(again.status(), StatusCode::NOT_MODIFIED);

        // A font the bundle has not, and the file where the app asks for it.
        let serif = get("/_blitnoi/auth/font/serif").await.unwrap();
        assert_eq!(serif.status(), StatusCode::NOT_FOUND);
        let font_file = get(&format!("/{FONT}")).await.unwrap();
        assert_eq!(font_file.status(), StatusCode::UNAUTHORIZED);

        // Without the pages there is no such font.
        let bare_router = super::router(assets(), App::new("app.py"), |_: ScriptRun| {});
        let without_pages = bare_router
            .oneshot(
                Request::get("/_blitnoi/auth/font/sans-serif")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(without_pages.status(), StatusCode::NOT_FOUND);
    }

    #[tokio::test]
    async fn host_config_has_no_allowed_origins_by_default() {
        let response = fetch("/_stcore/host-config").await;

        assert_eq!(response.status(), StatusCode::OK);
        let config: serde_json::Value = serde_json::from_slice(&body(response).await).unwrap();
        assert_eq!(config["allowedOrigins"], json!([]));
        assert_eq!(config["useExternalAuthToken"], json!(false));
    }

    #[tokio::test]
    async fn host_config_gives_the_allowed_origins_set() {
        let app = App::new("app.py").with_http_options(HttpOptions {
            host_allowed_origins: vec!["https://host.example".to_owned()],
            ..HttpOptions::default()
        });
        let router = router(Assets::from_files([]), app, |_: ScriptRun| {});

        let response = router
            .oneshot(
                Request::get("/_stcore/host-config")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();

        let config: serde_json::Value = serde_json::from_slice(&body(response).await).unwrap();
        assert_eq!(config["allowedOrigins"], json!(["https://host.example"]));
    }
}
