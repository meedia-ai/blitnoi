// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The server behind `blitnoi run`.

use std::io;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use tokio::sync::{OwnedSemaphorePermit, Semaphore, mpsc, oneshot};

use axum::Router;
use axum::serve::ListenerExt as _;
use blitnoi_server::{
    App, AppShutdown, Assets, DurableSessions, HttpOptions, PageLangs, RELOAD_ON_CHUNK_ERROR,
    router,
};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use rustls::pki_types::pem::{self, PemObject as _};
use rustls::pki_types::{CertificateDer, PrivateKeyDer};
use socket2::{Domain, Protocol, Socket, Type};
use tokio::net::{TcpListener, TcpStream};
use tokio_rustls::TlsAcceptor;
use tokio_rustls::server::TlsStream;

use crate::runner::PythonRunner;
use crate::seconds;

/// Serves the app at `script_path` on `address` until interrupted, with the
/// server options of Streamlit's config; on `fallback_address` when
/// `address` is IPv6 and the machine has none.
#[pyfunction]
#[pyo3(signature = (
    script_path, frontend_dir, address, *, fallback_address = None,
    max_upload_size_mb = 200, xsrf_protection = true, disconnected_session_ttl = 120.0,
    run_on_save = false, http_options = None, ssl_cert_file = None, ssl_key_file = None,
    max_concurrent_runs = 0, overload_max_wait = 0.0, overload_max_sessions = 0,
    page_style = None, page_files = None, page_title = None, page_langs = None,
    durable_sessions = None, exit_when_idle = 0.0, listener = None, ready_file = None
))]
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
pub(crate) fn run(
    py: Python<'_>,
    script_path: String,
    frontend_dir: &str,
    address: &str,
    fallback_address: Option<&str>,
    max_upload_size_mb: usize,
    xsrf_protection: bool,
    disconnected_session_ttl: f64,
    run_on_save: bool,
    http_options: Option<HttpOptionsArgs>,
    ssl_cert_file: Option<String>,
    ssl_key_file: Option<String>,
    max_concurrent_runs: usize,
    overload_max_wait: f64,
    overload_max_sessions: usize,
    page_style: Option<String>,
    page_files: Option<Vec<(String, Vec<u8>)>>,
    page_title: Option<String>,
    page_langs: Option<(Vec<String>, String, String, bool)>,
    durable_sessions: Option<(bool, f64)>,
    exit_when_idle: f64,
    listener: Option<&Bound<'_, PyAny>>,
    ready_file: Option<(String, String)>,
) -> PyResult<()> {
    // The socket the caller bound, taken over first: from here on, it closes
    // with the server, or as soon as `run` fails.
    let listener = listener.map(adopt).transpose()?;
    // HTTPS with `server.sslCertFile` and `server.sslKeyFile`, as in Streamlit.
    let tls = match (ssl_cert_file, ssl_key_file) {
        (Some(cert), Some(key)) => Some(tls_acceptor(&cert, &key).map_err(|error| {
            PyOSError::new_err(format!(
                "cannot use the TLS certificate {cert} and key {key}: {error}"
            ))
        })?),
        _ => None,
    };
    // The port also goes in the headers of uploads, as in Streamlit.
    let port = address
        .rsplit_once(':')
        .and_then(|(_, port)| port.parse().ok())
        .unwrap_or(8501);
    let (router, shutdown) = build_router(
        script_path,
        frontend_dir,
        port,
        max_upload_size_mb,
        xsrf_protection,
        disconnected_session_ttl,
        run_on_save,
        http_options,
        max_concurrent_runs,
        overload_max_wait,
        overload_max_sessions,
        page_style,
        page_files,
        page_title,
        page_langs,
        durable_sessions,
    )?;
    // A server that exits once it has had no session for a while
    // (docs/specs/speci_issue_7688.md, FR-6); never, at zero.
    let exit_when_idle = (exit_when_idle > 0.0).then(|| seconds(exit_when_idle));
    // Scripts take the interpreter on their own threads while the server runs.
    py.detach(|| {
        serve(
            address,
            fallback_address,
            listener,
            tls,
            router,
            &shutdown,
            exit_when_idle,
            ready_file,
        )
    })?;
    // Deliver a pending Python SIGINT here, inside the CLI's handler. On
    // free-threaded Python it can otherwise surface after the CLI returns.
    py.check_signals()
}

/// The app's router, with the server options of Streamlit's config, the
/// style Blitnoï adds to the page, if any, and the languages it declares.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
fn build_router(
    script_path: String,
    frontend_dir: &str,
    port: u16,
    max_upload_size_mb: usize,
    xsrf_protection: bool,
    disconnected_session_ttl: f64,
    run_on_save: bool,
    http_options: Option<HttpOptionsArgs>,
    max_concurrent_runs: usize,
    overload_max_wait: f64,
    overload_max_sessions: usize,
    page_style: Option<String>,
    page_files: Option<Vec<(String, Vec<u8>)>>,
    page_title: Option<String>,
    page_langs: Option<(Vec<String>, String, String, bool)>,
    durable_sessions: Option<(bool, f64)>,
) -> PyResult<(Router, AppShutdown)> {
    if let Some(options) = &http_options {
        let limits = blitnoi_server::ProtocolLimits::from_options(
            &options.protocol_limits.clone().unwrap_or_default(),
        )
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
        blitnoi_server::configure_protocol_limits(&limits)
            .map_err(|error| PyValueError::new_err(error.to_string()))?;
        blitnoi_server::configure_media_snapshots(options.media_snapshot_max_bytes)
            .map_err(|error| PyValueError::new_err(error.to_string()))?;
    }
    let mut assets = Assets::load(frontend_dir).map_err(|e| {
        PyOSError::new_err(format!("cannot load the frontend from {frontend_dir}: {e}"))
    })?;
    // A page left blank by a chunk a proxy refused reloads itself, at any
    // time: a reload resumes the session.
    assets = assets.with_head_start_html(RELOAD_ON_CHUNK_ERROR);
    // The served build's identity, echoed by the browser in Hello: a page
    // from another build is refused with a typed response and reloads.
    let manifest = std::fs::read_to_string(std::path::Path::new(frontend_dir).join("BUILD.json"))
        .ok()
        .and_then(|text| serde_json::from_str::<serde_json::Value>(&text).ok());
    if let Some(source) = manifest
        .as_ref()
        .and_then(|manifest| manifest.get("source"))
        .and_then(serde_json::Value::as_str)
        .filter(|source| source.len() <= 128 && source.bytes().all(|b| b.is_ascii_hexdigit()))
    {
        blitnoi_server::configure_frontend_build(source.to_owned());
        assets = assets.with_head_start_html(&format!(
            "<meta name=\"blitnoi-session-build\" content=\"{source}\">"
        ));
    }
    if let Some(style) = page_style {
        assets = assets.with_head_html(&style);
    }
    // The page's title for crawlers and link previews
    // (docs/specs/speci_issue_7648.md, FR-3).
    if let Some(title) = page_title {
        assets = assets.with_title(&title);
    }
    // Blitnoï's own files, below `_blitnoi/`: the web app manifest and its
    // icon (docs/specs/speci_issue_16157.md, FR-3).
    for (path, body) in page_files.unwrap_or_default() {
        if !path.starts_with("_blitnoi/") || path.contains("..") {
            return Err(PyValueError::new_err(format!(
                "Blitnoï's files go below _blitnoi/, not at {path}"
            )));
        }
        assets = assets.with_file(&path, body.into());
    }
    // The page's language, per request (docs/specs/speci_issue_1353.md,
    // FR-18), and its direction (docs/specs/speci_issue_552.md, FR-3).
    if let Some((available, default, query_param, set_dir)) = page_langs {
        assets = assets.with_page_langs(PageLangs {
            available,
            default,
            query_param,
            set_dir,
        });
    }
    // Compressed now rather than on the first visit, which would get the
    // frontend's scripts as they are.
    assets.compress_in_background();
    let app = App::new(script_path.clone())
        .with_server_port(port)
        .with_max_upload_size(max_upload_size_mb.saturating_mul(1024 * 1024))
        .with_xsrf_protection(xsrf_protection)
        .with_disconnected_session_ttl(seconds(disconnected_session_ttl))
        // Durable sessions (docs/specs/speci_issue_6602.md): whether parked
        // sessions go to the store, and after how long.
        .with_durable_sessions(durable_sessions.map_or_else(
            DurableSessions::default,
            |(store, evict_after)| DurableSessions {
                store,
                evict_after: seconds(evict_after),
            },
        ))
        .with_run_on_save(run_on_save)
        .with_max_concurrent_runs(max_concurrent_runs)
        .with_overload(
            (overload_max_wait > 0.0).then(|| seconds(overload_max_wait)),
            overload_max_sessions,
        )
        .with_http_options(http_options.map(HttpOptions::from).unwrap_or_default());
    let shutdown = app.shutdown_handle();
    Ok((router(assets, app, PythonRunner { script_path }), shutdown))
}

/// A server running on a thread of its own, on a port of the loopback
/// interface: the one `st.App` hands requests to.
#[pyclass(module = "blitnoi._blitnoi")]
pub(crate) struct BackgroundServer {
    #[pyo3(get)]
    port: u16,
    stop: Mutex<Option<oneshot::Sender<()>>>,
    thread: Mutex<Option<std::thread::JoinHandle<io::Result<()>>>>,
}

#[pymethods]
impl BackgroundServer {
    /// Stops the server, and waits for it to close its connections.
    fn stop(&self, py: Python<'_>) -> PyResult<()> {
        let stop = self
            .stop
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        if let Some(stop) = stop {
            #[expect(
                clippy::let_underscore_must_use,
                reason = "a server thread that has already ended needs no stop"
            )]
            let _: Result<(), _> = stop.send(());
        }
        let thread = self
            .thread
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        if let Some(thread) = thread {
            #[expect(
                clippy::map_err_ignore,
                reason = "a panic's payload is no error to pass on"
            )]
            py.detach(move || thread.join())
                .map_err(|_| PyOSError::new_err("the server thread panicked"))??;
        }
        Ok(())
    }
}

/// Starts serving the app at `script_path` on a free port of the loopback
/// interface, on a thread of its own; returns once it listens.
#[pyfunction]
#[pyo3(signature = (
    script_path, frontend_dir, *, port = 8501, max_upload_size_mb = 200,
    xsrf_protection = true, disconnected_session_ttl = 120.0, run_on_save = false,
    http_options = None, max_concurrent_runs = 0, overload_max_wait = 0.0,
    overload_max_sessions = 0, page_style = None, page_files = None, page_title = None,
    page_langs = None, durable_sessions = None
))]
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
pub(crate) fn start(
    py: Python<'_>,
    script_path: String,
    frontend_dir: &str,
    port: u16,
    max_upload_size_mb: usize,
    xsrf_protection: bool,
    disconnected_session_ttl: f64,
    run_on_save: bool,
    http_options: Option<HttpOptionsArgs>,
    max_concurrent_runs: usize,
    overload_max_wait: f64,
    overload_max_sessions: usize,
    page_style: Option<String>,
    page_files: Option<Vec<(String, Vec<u8>)>>,
    page_title: Option<String>,
    page_langs: Option<(Vec<String>, String, String, bool)>,
    durable_sessions: Option<(bool, f64)>,
) -> PyResult<BackgroundServer> {
    let (router, shutdown) = build_router(
        script_path,
        frontend_dir,
        port,
        max_upload_size_mb,
        xsrf_protection,
        disconnected_session_ttl,
        run_on_save,
        http_options,
        max_concurrent_runs,
        overload_max_wait,
        overload_max_sessions,
        page_style,
        page_files,
        page_title,
        page_langs,
        durable_sessions,
    )?;
    let (ready, listening) = std::sync::mpsc::channel();
    let (stop, stopped) = oneshot::channel::<()>();
    let thread = std::thread::spawn(move || {
        let runtime = runtime()?;
        let result = runtime.block_on(async {
            let listener = listen("127.0.0.1:0").await?;
            // The caller that stopped waiting needs no port.
            drop(ready.send(listener.local_addr().map(|address| address.port())));
            let service = router.into_make_service_with_connect_info::<SocketAddr>();
            let listener = listener.tap_io(|tcp| {
                // Nagle's algorithm only delays frames: the socket works without the option.
                drop(tcp.set_nodelay(true));
            });
            let result = tokio::select! {
                result = axum::serve(listener, service) => result,
                _ = stopped => Ok(()),
            };
            shutdown.shutdown().await;
            result
        });
        runtime.shutdown_background();
        result
    });
    match py.detach(move || listening.recv()) {
        Ok(Ok(bound)) => Ok(BackgroundServer {
            port: bound,
            stop: Mutex::new(Some(stop)),
            thread: Mutex::new(Some(thread)),
        }),
        Ok(Err(error)) => Err(PyOSError::new_err(error.to_string())),
        // The thread ended before it listened: its error says why.
        Err(_) => {
            let error = py
                .detach(move || thread.join())
                .ok()
                .and_then(Result::err)
                .map_or_else(|| "the server did not start".to_owned(), |e| e.to_string());
            Err(PyOSError::new_err(error))
        }
    }
}

/// A PEM file's error as an I/O error: the file's own when it could not be
/// read, invalid data otherwise.
fn pem_error(error: pem::Error) -> io::Error {
    #[expect(
        clippy::wildcard_enum_match_arm,
        reason = "every error but the file's own is invalid data, those of later versions included"
    )]
    match error {
        pem::Error::Io(error) => error,
        error => io::Error::new(io::ErrorKind::InvalidData, error),
    }
}

/// What serves HTTPS: the certificate chain and private key of PEM files.
fn tls_acceptor(cert: &str, key: &str) -> io::Result<TlsAcceptor> {
    let certs = CertificateDer::pem_file_iter(cert)
        .map_err(pem_error)?
        .collect::<Result<Vec<_>, _>>()
        .map_err(pem_error)?;
    #[expect(
        clippy::wildcard_enum_match_arm,
        reason = "only a missing key has its own message; pem_error says the rest"
    )]
    let key = PrivateKeyDer::from_pem_file(key).map_err(|error| match error {
        pem::Error::NoItemsFound => {
            io::Error::new(io::ErrorKind::InvalidData, "no private key found")
        }
        error => pem_error(error),
    })?;
    #[expect(
        deprecated,
        reason = "rustls deprecates ring for having no post-quantum key exchange; \
                  Blitnoï keeps it, as aws-lc needs a C toolchain to build"
    )]
    let provider = Arc::new(rustls::crypto::ring::default_provider());
    let mut config = rustls::ServerConfig::builder_with_provider(provider)
        .with_safe_default_protocol_versions()
        .map_err(io::Error::other)?
        .with_no_client_auth()
        .with_single_cert(certs, key)
        .map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))?;
    // WebSockets upgrade HTTP/1.1 connections.
    config.alpn_protocols = vec![b"http/1.1".to_vec()];
    Ok(TlsAcceptor::from(Arc::new(config)))
}

/// How long a client has to complete its TLS handshake.
const TLS_HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(10);
/// The connections whose handshake is over, waiting to be served, before
/// the handshakes wait.
const TLS_READY_CAPACITY: usize = 64;

/// How many TLS handshakes run at once. Beyond, the listener accepts no
/// more connections until one ends, and the system's backlog holds them:
/// clients that open connections and never finish their handshake cannot
/// take every descriptor of the process.
const TLS_HANDSHAKES: usize = 512;

/// Accepts TCP connections and speaks TLS on them. Each handshake runs in
/// a task of its own: a client that is slow to start, or never does, holds
/// up no other connection.
struct TlsListener {
    tcp: TcpListener,
    acceptor: TlsAcceptor,
    ready: mpsc::Sender<(TlsStream<TcpStream>, SocketAddr)>,
    handshaken: mpsc::Receiver<(TlsStream<TcpStream>, SocketAddr)>,
    /// The handshakes that may still start, of [`TLS_HANDSHAKES`].
    handshakes: Arc<Semaphore>,
    /// The place of the next handshake, taken before its connection is.
    place: Option<OwnedSemaphorePermit>,
}

impl TlsListener {
    fn new(tcp: TcpListener, acceptor: TlsAcceptor) -> Self {
        let (ready, handshaken) = mpsc::channel(TLS_READY_CAPACITY);
        Self {
            tcp,
            acceptor,
            ready,
            handshaken,
            handshakes: Arc::new(Semaphore::new(TLS_HANDSHAKES)),
            place: None,
        }
    }
}

impl axum::serve::Listener for TlsListener {
    type Io = TlsStream<TcpStream>;
    type Addr = SocketAddr;

    async fn accept(&mut self) -> (Self::Io, Self::Addr) {
        loop {
            tokio::select! {
                // Never closed: the listener holds a sender.
                Some(connection) = self.handshaken.recv() => return connection,
                // Never closed: the listener holds the semaphore.
                place = Arc::clone(&self.handshakes).acquire_owned(), if self.place.is_none() => {
                    self.place = place.ok();
                }
                accepted = self.tcp.accept(), if self.place.is_some() => {
                    let Ok((tcp, address)) = accepted else {
                        // Such as too many open files: the next accept may
                        // do better.
                        tokio::time::sleep(Duration::from_millis(100)).await;
                        continue;
                    };
                    // Nagle's algorithm only delays frames: the socket works without the option.
                    drop(tcp.set_nodelay(true));
                    let acceptor = self.acceptor.clone();
                    let ready = self.ready.clone();
                    let place = self.place.take();
                    tokio::spawn(async move {
                        // A client that does not complete its handshake in
                        // time is dropped.
                        let handshake =
                            tokio::time::timeout(TLS_HANDSHAKE_TIMEOUT, acceptor.accept(tcp));
                        let handshaken = handshake.await;
                        // The handshake is over, whatever its outcome.
                        drop(place);
                        if let Ok(Ok(tls)) = handshaken {
                            // A listener that is gone takes no more connections.
                            drop(ready.send((tls, address)).await);
                        }
                    });
                }
            }
        }
    }

    fn local_addr(&self) -> io::Result<SocketAddr> {
        self.tcp.local_addr()
    }
}

/// The HTTP options of Streamlit's `server.*` config, which `blitnoi run`
/// computes, as the keys of a dict.
#[expect(
    clippy::struct_excessive_bools,
    reason = "Streamlit's config options, flag for flag"
)]
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(crate) struct HttpOptionsArgs {
    #[pyo3(default)]
    cross_origin_isolation: bool,
    /// `blitnoi.security.frameAncestors`; the app's origin when left out.
    #[pyo3(default = vec!["'self'".to_owned()])]
    frame_ancestors: Vec<String>,
    #[pyo3(default)]
    hsts_max_age_secs: u64,
    #[pyo3(default)]
    hsts_include_subdomains: bool,
    #[pyo3(default)]
    payload_cache_policy: String,
    #[pyo3(default = 300)]
    payload_cache_max_age_secs: u32,
    #[pyo3(default = blitnoi_server::DEFAULT_MEDIA_SNAPSHOT_MAX_BYTES)]
    media_snapshot_max_bytes: u64,
    #[pyo3(default = blitnoi_server::DEFAULT_CHECKPOINT_MEDIA_MAX_BYTES)]
    checkpoint_media_max_bytes: u64,
    /// `blitnoi.protocol.*` limits by option name, validated by the server.
    #[pyo3(default)]
    protocol_limits: Option<std::collections::HashMap<String, u64>>,
    base_url_path: String,
    allow_all_origins: bool,
    cors_allowed_origins: Vec<String>,
    allowed_hosts: Vec<String>,
    allowed_origin_hosts: Vec<String>,
    app_static_dir: Option<String>,
    xsrf_cookie_same_site: String,
    #[pyo3(default)]
    xsrf_cookie_partitioned: bool,
    secure_cookies: bool,
    browser_url: String,
    max_message_bytes: usize,
    max_widget_state_bytes: usize,
    websocket_ping_interval_secs: u64,
    websocket_ping_timeout_secs: u64,
    script_health_check: bool,
    metrics_user_attributes: Vec<String>,
    forwarded_client_ip: bool,
    #[pyo3(default)]
    forwarded_token: Option<String>,
    auth_pages: bool,
    auth_required: bool,
    auth_public_paths: Vec<String>,
    // The run metrics (docs/specs/speci_issue_9159.md), which callers that
    // predate them leave out.
    #[pyo3(default)]
    run_metrics: bool,
    #[pyo3(default)]
    metrics_info: Vec<(String, String)>,
    #[pyo3(default)]
    metrics_token: Option<String>,
    #[pyo3(default)]
    websocket_compression: bool,
    #[pyo3(default)]
    websocket_compression_local: bool,
    #[pyo3(default)]
    host_allowed_origins: Vec<String>,
    #[pyo3(default)]
    debug_messages: bool,
    /// Whether the server checks the assertions of the gateway that
    /// `gateway_configure` configured (`docs/specs/gateway_contract.md`).
    #[pyo3(default)]
    gateway: bool,
    /// `server.enableAgentApi` (Streamlit 1.67).
    #[pyo3(default)]
    agent_api: bool,
    /// Whether `server.trustedUserHeaders` maps any request header.
    #[pyo3(default = true)]
    trusted_user_headers: bool,
}

impl From<HttpOptionsArgs> for HttpOptions {
    fn from(args: HttpOptionsArgs) -> Self {
        Self {
            cross_origin_isolation: args.cross_origin_isolation,
            frame_ancestors: args.frame_ancestors,
            hsts_max_age_secs: args.hsts_max_age_secs,
            hsts_include_subdomains: args.hsts_include_subdomains,
            payload_cache_policy: match args.payload_cache_policy.as_str() {
                "sensitive" => blitnoi_server::PayloadCachePolicy::Sensitive,
                "public" => blitnoi_server::PayloadCachePolicy::Public,
                "private-fresh" => blitnoi_server::PayloadCachePolicy::PrivateFresh,
                _ => blitnoi_server::PayloadCachePolicy::Private,
            },
            payload_cache_max_age_secs: args.payload_cache_max_age_secs,
            checkpoint_media_max_bytes: args.checkpoint_media_max_bytes,
            base_url_path: args.base_url_path,
            allow_all_origins: args.allow_all_origins,
            cors_allowed_origins: args.cors_allowed_origins,
            allowed_hosts: args.allowed_hosts,
            allowed_origin_hosts: args.allowed_origin_hosts,
            app_static_dir: args.app_static_dir.map(PathBuf::from),
            xsrf_cookie_same_site: args.xsrf_cookie_same_site,
            xsrf_cookie_partitioned: args.xsrf_cookie_partitioned,
            secure_cookies: args.secure_cookies,
            browser_url: args.browser_url,
            max_message_bytes: args.max_message_bytes,
            max_widget_state_bytes: args.max_widget_state_bytes,
            websocket_ping_interval_secs: args.websocket_ping_interval_secs,
            websocket_ping_timeout_secs: args.websocket_ping_timeout_secs,
            websocket_compression: args.websocket_compression,
            websocket_compression_local: args.websocket_compression_local,
            script_health_check: args.script_health_check,
            host_allowed_origins: args.host_allowed_origins,
            debug_messages: args.debug_messages,
            metrics_user_attributes: args.metrics_user_attributes,
            forwarded_client_ip: args.forwarded_client_ip,
            forwarded_token: args.forwarded_token,
            auth_pages: args.auth_pages,
            auth_required: args.auth_required,
            auth_public_paths: args.auth_public_paths,
            run_metrics: args.run_metrics,
            metrics_info: args.metrics_info,
            metrics_token: args.metrics_token,
            gateway: if args.gateway {
                crate::gateway::configured()
            } else {
                None
            },
            agent_api: args.agent_api,
            trusted_user_headers: args.trusted_user_headers,
        }
    }
}

/// The connections waiting to be accepted at most, as Uvicorn's `backlog`,
/// which Streamlit serves with. Tokio's default of 128 drops the connections
/// of a burst of browsers beyond it, such as a class opening the app at
/// once, which then retry a second later.
const LISTEN_BACKLOG: i32 = 2048;

/// Listens on `address`, or on `fallback` when `address` is IPv6 and the
/// machine has none, as Streamlit falls back from its IPv6 wildcard.
async fn bind(address: &str, fallback: Option<&str>) -> io::Result<TcpListener> {
    match listen(address).await {
        Err(error) => match fallback.filter(|_| ipv6_unavailable(&error)) {
            Some(fallback) => {
                blitnoi_server::log(
                    blitnoi_server::Level::Warning,
                    &format!(
                        "Could not bind IPv6 wildcard address {address}; falling back to \
                         {fallback}."
                    ),
                );
                listen(fallback).await
            }
            None => Err(error),
        },
        listener => listener,
    }
}

/// A listener on `address`, with [`LISTEN_BACKLOG`]; as tokio binds one
/// otherwise, the address reusable, but on Windows, where that would let
/// a second server take a port another one listens on. An IPv6 one takes
/// IPv4 too, as Streamlit's does: the IPv6 wildcard, which is the default,
/// then answers on `127.0.0.1` on Windows as well, where such a socket is
/// IPv6 only unless told.
async fn listen(address: &str) -> io::Result<TcpListener> {
    let address = tokio::net::lookup_host(address)
        .await?
        .next()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "no address to listen on"))?;
    let domain = if address.is_ipv6() {
        Domain::IPV6
    } else {
        Domain::IPV4
    };
    let socket = Socket::new(domain, Type::STREAM, Some(Protocol::TCP))?;
    #[cfg(not(windows))]
    socket.set_reuse_address(true)?;
    if address.is_ipv6() {
        socket.set_only_v6(false)?;
    }
    socket.bind(&address.into())?;
    socket.listen(LISTEN_BACKLOG)?;
    socket.set_nonblocking(true)?;
    TcpListener::from_std(socket.into())
}

/// The listener of a socket the caller bound and listens on, a Python
/// `socket.socket`, which hands it over: `server.port = 0` takes the port
/// the system chose, with no moment where another process could take it
/// (`docs/specs/speci_issue_1370.md`, FR-10).
///
/// The socket gives its descriptor up (`detach`), so that Python never
/// closes it again; one that is not a TCP socket listening is refused, and
/// closed.
fn adopt(socket: &Bound<'_, PyAny>) -> PyResult<std::net::TcpListener> {
    let raw: i64 = socket.call_method0("detach")?.extract()?;
    owned_listener(raw).map_err(|error| {
        PyOSError::new_err(format!("cannot serve on the socket handed over: {error}"))
    })
}

fn owned_listener(raw: i64) -> io::Result<std::net::TcpListener> {
    #[cfg(unix)]
    let socket = {
        use std::os::fd::{FromRawFd as _, OwnedFd};
        let fd = i32::try_from(raw)
            .ok()
            .filter(|fd| *fd >= 0)
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "a closed socket"))?;
        // SAFETY: `detach` gave the descriptor up: the Python socket no
        // longer owns it, and nothing else closes it.
        Socket::from(unsafe { OwnedFd::from_raw_fd(fd) })
    };
    #[cfg(windows)]
    let socket = {
        use std::os::windows::io::{FromRawSocket as _, OwnedSocket};
        let handle = u64::try_from(raw)
            .ok()
            .filter(|handle| *handle != u64::MAX)
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "a closed socket"))?;
        // SAFETY: `detach` gave the handle up: the Python socket no longer
        // owns it, and nothing else closes it.
        Socket::from(unsafe { OwnedSocket::from_raw_socket(handle) })
    };
    if socket.r#type()? != Type::STREAM {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "not a stream socket",
        ));
    }
    #[cfg(any(target_os = "linux", target_os = "android", target_os = "freebsd"))]
    if !socket.is_listener()? {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "a socket that does not listen",
        ));
    }
    Ok(socket.into())
}

/// Waits up to `timeout` seconds for the script runs still under way once
/// the server stopped: whether none is left, and the interpreter may end.
#[pyfunction]
pub(crate) fn script_runs_ended(py: Python<'_>, timeout: f64) -> bool {
    let timeout = seconds(timeout);
    // Without the interpreter: the runs need it to end.
    py.detach(|| blitnoi_server::script_runs_ended(timeout))
}

fn ipv6_unavailable(error: &io::Error) -> bool {
    matches!(
        error.kind(),
        io::ErrorKind::AddrNotAvailable | io::ErrorKind::Unsupported | io::ErrorKind::InvalidInput
    )
}

/// Tells the sessions that a source file changed: `page_script_hashes` are
/// the pages it is the script of, if any.
#[pyfunction]
#[pyo3(signature = (page_script_hashes = None))]
pub(crate) fn notify_source_changed(page_script_hashes: Option<Vec<String>>) {
    blitnoi_server::notify_source_changed(page_script_hashes);
}

/// Sets the client options browsers get, from the fields of a `Config`
/// message as JSON.
#[pyfunction]
pub(crate) fn set_client_config(config: &str) -> PyResult<()> {
    let config = serde_json::from_str(config)
        .map_err(|error| PyValueError::new_err(format!("invalid client config: {error}")))?;
    blitnoi_server::set_client_config(config);
    Ok(())
}

/// Sets the custom theme browsers get, from the fields of a
/// `CustomThemeConfig` message as JSON; `None` for Streamlit's own.
#[pyfunction]
#[pyo3(signature = (theme = None))]
pub(crate) fn set_custom_theme(theme: Option<&str>) -> PyResult<()> {
    let theme = theme
        .map(serde_json::from_str)
        .transpose()
        .map_err(|error| PyValueError::new_err(format!("invalid theme: {error}")))?;
    blitnoi_server::set_custom_theme(theme);
    Ok(())
}

/// How long a thread of the runtime's blocking pool waits for work before
/// it ends. Those threads call into the interpreter, which attaches to
/// each new thread at a cost; kept longer, they serve call after call.
const BLOCKING_THREAD_KEEP_ALIVE: Duration = Duration::from_secs(300);

/// The runtime the server runs on.
fn runtime() -> io::Result<tokio::runtime::Runtime> {
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .thread_keep_alive(BLOCKING_THREAD_KEEP_ALIVE)
        .build()
}

#[expect(
    clippy::too_many_arguments,
    reason = "what serving takes, as `run` hands it over"
)]
fn serve(
    address: &str,
    fallback: Option<&str>,
    listener: Option<std::net::TcpListener>,
    tls: Option<TlsAcceptor>,
    router: Router,
    shutdown: &AppShutdown,
    exit_when_idle: Option<Duration>,
    ready_file: Option<(String, String)>,
) -> io::Result<()> {
    let runtime = runtime()?;
    let result = runtime.block_on(async {
        let listener = match listener {
            Some(listener) => {
                listener.set_nonblocking(true)?;
                TcpListener::from_std(listener)?
            }
            None => bind(address, fallback).await?,
        };
        // Where the server listens, for a supervisor, once it does
        // (docs/specs/gateway_contract.md, FR-12).
        if let Some((path, contents)) = &ready_file {
            blitnoi_server::write_ready_file(std::path::Path::new(path), contents).map_err(
                |error| {
                    io::Error::new(
                        error.kind(),
                        format!("blitnoi.gateway.readyFile {path}: {error}"),
                    )
                },
            )?;
        }
        // With the peer's address, which `st.context.ip_address` shows.
        let service = router.into_make_service_with_connect_info::<SocketAddr>();
        let served = async {
            if let Some(acceptor) = tls {
                // `tap_io` lets axum give the peer's address.
                let listener = TlsListener::new(listener, acceptor);
                axum::serve(listener.tap_io(|_: &mut TlsStream<TcpStream>| {}), service).await
            } else {
                // A run sends several small WebSocket frames: without this,
                // Nagle's algorithm holds them back until the browser
                // acknowledges the first.
                let listener = listener.tap_io(|tcp| {
                    // Nagle's algorithm only delays frames: the socket works without the option.
                    drop(tcp.set_nodelay(true));
                });
                axum::serve(listener, service).await
            }
        };
        // The server stops as on SIGTERM once it has had no session for
        // `exit_when_idle` (docs/specs/speci_issue_7688.md, FR-6).
        let idle = async {
            match exit_when_idle {
                Some(idle) => shutdown.idle_for(idle).await,
                None => std::future::pending().await,
            }
        };
        let result = tokio::select! {
            outcome = served => outcome,
            () = shutdown_signal() => Ok(()),
            () = idle => {
                let seconds = exit_when_idle.unwrap_or_default().as_secs_f64();
                blitnoi_server::log(
                    blitnoi_server::Level::Info,
                    &format!(
                        "Blitnoï stopped: no session for {seconds} seconds \
                         (blitnoi.server.exitWhenIdle)."
                    ),
                );
                Ok(())
            }
        };
        shutdown.shutdown().await;
        result
    });
    // Scripts still running would hold up an orderly shutdown.
    runtime.shutdown_background();
    // An orderly exit takes its ready file with it (FR-12).
    if let Some((path, _)) = ready_file {
        // A file someone else removed is gone all the same.
        drop(std::fs::remove_file(path));
    }
    result
}

/// Drain session resources on interactive interruption and service shutdown.
async fn shutdown_signal() {
    #[cfg(unix)]
    if let Ok(mut terminate) =
        tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
    {
        tokio::select! {
            _ = tokio::signal::ctrl_c() => {},
            _ = terminate.recv() => {},
        }
        return;
    }
    // Without a handler, the wait ends as the signal would end it.
    drop(tokio::signal::ctrl_c().await);
}

/// Reruns the sessions that follow a key of `bn.ext.server_state` that
/// changed: each its page, or its fragments alone, at most once per
/// `min_interval` seconds (`docs/specs/speci_issue_10067.md`, FR-5).
#[pyfunction]
pub(crate) fn rerun_sessions(
    py: Python<'_>,
    targets: Vec<(String, Option<Vec<String>>)>,
    min_interval: f64,
) {
    let interval = seconds(min_interval);
    py.detach(|| blitnoi_server::rerun_sessions(targets, interval));
}

/// Reruns every session, or those whose viewer has `user` as email, but
/// `except_session`, for `bn.ext.request_rerun()`
/// (`docs/specs/speci_issue_10067.md`, FR-8).
#[pyfunction]
#[pyo3(signature = (user, except_session, min_interval))]
pub(crate) fn rerun_all_sessions(
    py: Python<'_>,
    user: Option<&str>,
    except_session: Option<&str>,
    min_interval: f64,
) {
    let interval = seconds(min_interval);
    py.detach(|| {
        blitnoi_server::rerun_all_sessions(user, except_session, interval);
    });
}
