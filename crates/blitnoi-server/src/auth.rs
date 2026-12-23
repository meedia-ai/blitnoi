// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Signing in with managed passwords and a directory, a Blitnoï extension
//! (`docs/specs/speci_issue_8518.md`): the sign-in pages Blitnoï serves below
//! `/_blitnoi/auth/`, the gate of `blitnoi.auth.required`, which refuses
//! everything else to a visitor with no identity, and how a session whose
//! sign-in ended is closed, or gets its new `st.user`.
//!
//! Who a visitor is, the runner says: it reads the signed cookie and the
//! user store.

use std::collections::HashMap;
use std::fmt::Write as _;
use std::net::SocketAddr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::{Duration, Instant};

use axum::body::Bytes;
use axum::extract::{ConnectInfo, Path, RawQuery, State};
use axum::http::header::{
    ACCEPT, CACHE_CONTROL, CONTENT_TYPE, COOKIE, ETAG, IF_NONE_MATCH, LOCATION, WWW_AUTHENTICATE,
};
use axum::http::{Extensions, HeaderMap, HeaderValue, Method, StatusCode};
use axum::response::{IntoResponse as _, Response};
use blake2::digest::consts::U16;
use blake2::{Blake2b, Digest as _};
use tokio::sync::Notify;

use crate::assets::Assets;
use crate::options::FORWARDED_CLIENT_IP;
use crate::script::{AuthResponse, ScriptRunner};
use crate::session::App;

/// Where the sign-in pages are, below `server.baseUrlPath`.
pub(crate) const PAGES_PREFIX: &str = "/_blitnoi/auth/";
/// The largest form a sign-in page takes.
pub(crate) const MAX_FORM_BYTES: usize = 64 * 1024;
/// The cookie `st.login` and the sign-in pages keep the identity in.
const USER_COOKIE: &str = "_streamlit_user";
/// The key of an identity that names its sign-in, by the SHA-256 of its
/// identifier, which `st.user` does not show.
pub(crate) const SIGN_IN_KEY: &str = "_sign_in";
/// How long the gate remembers what the runner said of a cookie: a media
/// file asks no store. A change made in this process is forgotten at once.
const IDENTITY_TTL: Duration = Duration::from_secs(2);
/// The answers the gate remembers at most.
const MAX_REMEMBERED: usize = 4096;

/// The requests the gate refused, for `/_stcore/metrics`.
static GATE_REFUSALS: AtomicU64 = AtomicU64::new(0);

pub(crate) fn gate_refusals() -> u64 {
    GATE_REFUSALS.load(Ordering::Relaxed)
}

/// Revocations invalidate each gate's private cache, including checks in flight.
static IDENTITY_GENERATION: AtomicU64 = AtomicU64::new(0);

struct IdentityCache<T> {
    generation: u64,
    /// By a digest of the request's cookies: their size is the client's to
    /// choose, and entries stay a few seconds.
    entries: HashMap<[u8; 16], (T, Instant)>,
}

impl<T> Default for IdentityCache<T> {
    fn default() -> Self {
        Self {
            generation: 0,
            entries: HashMap::new(),
        }
    }
}

impl<T: Clone> IdentityCache<T> {
    fn refresh(&mut self) {
        let generation = IDENTITY_GENERATION.load(Ordering::Acquire);
        if self.generation != generation {
            self.entries.clear();
            self.generation = generation;
        }
    }

    /// What was said of `key` a moment ago, or the generation to remember
    /// a new answer in.
    fn recall(&mut self, key: &[u8; 16]) -> Result<T, u64> {
        self.refresh();
        self.entries
            .get(key)
            .filter(|(_, since)| since.elapsed() < IDENTITY_TTL)
            .map(|(known, _)| known.clone())
            .ok_or(self.generation)
    }

    /// Remembers `known` of `key`, unless identities were forgotten since
    /// `generation`: a revoked identity must not be reinserted by an older
    /// check. Returns whether it is still what holds.
    fn remember(&mut self, key: [u8; 16], known: T, since: Instant, generation: u64) -> bool {
        self.refresh();
        if self.generation != generation {
            return false;
        }
        if self.entries.len() >= MAX_REMEMBERED {
            self.entries
                .retain(|_, (_, remembered)| remembered.elapsed() < IDENTITY_TTL);
            if self.entries.len() >= MAX_REMEMBERED {
                self.entries.clear();
            }
        }
        self.entries.insert(key, (known, since));
        true
    }
}

/// Who sent the requests for media files a moment ago.
static REQUEST_VIEWERS: LazyLock<Mutex<IdentityCache<Option<Arc<str>>>>> =
    LazyLock::new(Mutex::default);

/// The headers that may differ between two requests of one viewer, which
/// a digest of who sent a request leaves out.
const VARYING_HEADERS: [&str; 14] = [
    "accept",
    "accept-encoding",
    "cache-control",
    "connection",
    "content-length",
    "content-type",
    "if-modified-since",
    "if-none-match",
    "if-range",
    "pragma",
    "priority",
    "range",
    "referer",
    "x-xsrftoken",
];

/// Whether any `Cookie` header on `headers` carries the identity cookie name.
pub(crate) fn has_user_cookie(headers: &HeaderMap) -> bool {
    headers.get_all(COOKIE).iter().any(|value| {
        value
            .as_bytes()
            .windows(USER_COOKIE.len())
            .any(|window| window == USER_COOKIE.as_bytes())
    })
}

/// The key of the viewer who sent a request, as [`crate::script::viewer_key`]
/// gives it of a session's: the runner reads the auth cookie and the trusted
/// headers. What it said is remembered for a moment, by a digest of the
/// headers that tell it, as the gate remembers.
pub(crate) async fn viewer_of_request(
    runner: &Arc<dyn ScriptRunner>,
    gateway: Option<&crate::gateway::Gateway>,
    trusted_user_headers: bool,
    headers: &HeaderMap,
) -> Option<Arc<str>> {
    // The viewer the gateway signed, whose token the server verified before
    // the router: the runner is not asked (docs/specs/gateway_contract.md,
    // FR-2).
    if let Some(viewer) = gateway.and_then(|gateway| gateway.viewer_of(headers)) {
        return crate::script::viewer_key(&viewer.ok()?.user_info);
    }
    if !trusted_user_headers && !has_user_cookie(headers) {
        return None;
    }
    let mut hasher = Blake2b::<U16>::new();
    for (name, value) in headers {
        if VARYING_HEADERS.contains(&name.as_str()) || name.as_str().starts_with("sec-fetch-") {
            continue;
        }
        for part in [name.as_str().as_bytes(), value.as_bytes()] {
            hasher.update(length_bytes(part.len()));
            hasher.update(part);
        }
    }
    let key: [u8; 16] = hasher.finalize().into();
    let recalled = REQUEST_VIEWERS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .recall(&key);
    let generation = match recalled {
        Ok(viewer) => return viewer,
        Err(generation) => generation,
    };
    let runner = Arc::clone(runner);
    let pairs = header_pairs(headers);
    let since = Instant::now();
    let viewer = tokio::task::spawn_blocking(move || {
        crate::script::viewer_key(&runner.request_user_info(&pairs))
    })
    .await
    .unwrap_or(None);
    let current = REQUEST_VIEWERS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .remember(key, viewer.clone(), since, generation);
    // Identities were forgotten meanwhile: this one may be among them.
    if current { viewer } else { None }
}

/// Forgets what the gates remember: a sign-in ended, or an account changed.
pub fn forget_identities() {
    IDENTITY_GENERATION.fetch_add(1, Ordering::AcqRel);
}

/// Whether an answer of the sign-in routes sets or clears the identity
/// cookie: only then does it change who a cookie names. A request that
/// changed nothing, as anyone may send, leaves what the gates remember.
pub(crate) fn sets_identity_cookie(answer: &AuthResponse) -> bool {
    answer.headers.iter().any(|(name, value)| {
        name.eq_ignore_ascii_case("set-cookie") && value.trim_start().starts_with(USER_COOKIE)
    })
}

/// A digest of the Cookie headers, which keeps their boundaries: the
/// runner may tell separate headers apart.
fn cookies_digest(cookies: &[&str]) -> [u8; 16] {
    let mut hasher = Blake2b::<U16>::new();
    for cookie in cookies {
        hasher.update(length_bytes(cookie.len()));
        hasher.update(cookie.as_bytes());
    }
    hasher.finalize().into()
}

/// A length as the digests take it: eight bytes, little-endian.
fn length_bytes(length: usize) -> [u8; 8] {
    u64::try_from(length).unwrap_or(u64::MAX).to_le_bytes()
}

/// The request's headers, with their values as Latin-1, as the runner
/// takes them.
fn header_pairs(headers: &HeaderMap) -> Vec<(String, String)> {
    headers
        .iter()
        .map(|(name, value)| {
            let value = value.as_bytes().iter().copied().map(char::from).collect();
            (name.as_str().to_owned(), value)
        })
        .collect()
}

/// An endpoint of the sign-in pages: `login`, `password` or `reset`. The
/// runner answers; without providers nor the gate there is no such page.
#[expect(
    clippy::too_many_arguments,
    reason = "an extractor per part of the request the runner reads"
)]
pub(crate) async fn page(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    Path(route): Path<String>,
    method: Method,
    RawQuery(query): RawQuery,
    extensions: Extensions,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let options = app.http_options();
    if !options.auth_pages || !matches!(route.as_str(), "login" | "password" | "reset") {
        return (StatusCode::NOT_FOUND, "Not Found").into_response();
    }
    // Throttling counts the browser's address, not the loopback's of the
    // proxy of `st.App`; behind a gateway, the one it signed
    // (`docs/specs/gateway_contract.md`, FR-3).
    let signed_address = extensions
        .get::<crate::gateway::GatewayViewer>()
        .and_then(|viewer| viewer.0.addr.clone());
    let remote_ip = if signed_address.is_some() {
        signed_address
    } else if options.forwarded_client_ip {
        headers
            .get(FORWARDED_CLIENT_IP)
            .and_then(|value| value.to_str().ok())
            .map(str::to_owned)
    } else {
        extensions
            .get::<ConnectInfo<SocketAddr>>()
            .map(|ConnectInfo(address)| address.ip().to_string())
    }
    .unwrap_or_default();
    let pairs = header_pairs(&headers);
    let query = query.unwrap_or_default();
    let method = method.as_str().to_owned();
    let answer = tokio::task::spawn_blocking(move || {
        runner.auth_page(&route, &method, &query, &pairs, &body, &remote_ip)
    })
    .await
    .unwrap_or_else(|_| AuthResponse {
        status: 500,
        ..AuthResponse::default()
    });
    // A sign-in changes who a cookie names. The runner forgets itself what
    // changes an account or ends a sign-in.
    if sets_identity_cookie(&answer) {
        forget_identities();
    }
    into_response(answer)
}

/// The fonts of the app's theme, which the sign-in pages show their texts
/// in: a name of `theme.font`, and how the frontend bundle names its file.
const FONTS: [(&str, &str); 3] = [
    ("sans-serif", "static/media/SourceSansVF-Upright.ttf."),
    ("serif", "static/media/SourceSerifVariable-Roman.ttf."),
    ("monospace", "static/media/SourceCodeVF-Upright.ttf."),
];
/// The bundle names a font by its content, the pages by its family: a
/// browser asks again after a week.
const FONT_CACHE_CONTROL: &str = "public, max-age=604800";

/// A font of the sign-in pages, from the frontend bundle, which the gate
/// keeps from a visitor with no identity: `sans-serif`, `serif` or
/// `monospace`. Without the pages there is no such font.
pub(crate) async fn font(
    State(app): State<Arc<App>>,
    State(assets): State<Arc<Assets>>,
    Path(family): Path<String>,
    headers: HeaderMap,
) -> Response {
    let not_found = || (StatusCode::NOT_FOUND, "Not Found").into_response();
    if !app.http_options().auth_pages {
        return not_found();
    }
    let Some(asset) = FONTS
        .iter()
        .find(|(name, _)| *name == family)
        .and_then(|(_, prefix)| assets.find(prefix, ".woff2"))
    else {
        return not_found();
    };
    let representation = asset.representation(None);
    let cache_headers = [
        (ETAG, representation.etag.clone()),
        (CACHE_CONTROL, HeaderValue::from_static(FONT_CACHE_CONTROL)),
    ];
    if headers
        .get(IF_NONE_MATCH)
        .is_some_and(|value| crate::etag_matches(value, asset))
    {
        return (StatusCode::NOT_MODIFIED, cache_headers).into_response();
    }
    (
        cache_headers,
        [(CONTENT_TYPE, asset.content_type.clone())],
        representation.body,
    )
        .into_response()
}

/// The runner's answer, as a response with its headers only.
pub(crate) fn into_response(answer: AuthResponse) -> Response {
    let mut response = answer.body.into_response();
    *response.status_mut() =
        StatusCode::from_u16(answer.status).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR);
    let response_headers = response.headers_mut();
    response_headers.remove(CONTENT_TYPE);
    for (name, value) in answer.headers {
        if let (Ok(name), Ok(value)) = (
            axum::http::HeaderName::try_from(name),
            HeaderValue::try_from(value),
        ) {
            response_headers.append(name, value);
        }
    }
    response
}

/// The gate of `blitnoi.auth.required` (FR-24).
pub(crate) struct Gate {
    /// `server.baseUrlPath`, as `/path`, or empty.
    base: String,
    /// The prefixes that are served as without the gate, below the base.
    open: Vec<String>,
    /// The paths that are, whole.
    open_paths: Vec<String>,
    runner: Arc<dyn ScriptRunner>,
    identities: Mutex<IdentityCache<bool>>,
    /// Where a viewer the gateway did not sign in goes, instead of the
    /// sign-in page (`docs/specs/gateway_contract.md`, FR-7).
    login_url: Option<String>,
}

impl Gate {
    pub(crate) fn new(
        base_url_path: &str,
        public_paths: &[String],
        runner: Arc<dyn ScriptRunner>,
        login_url: Option<String>,
    ) -> Self {
        let base = if base_url_path.is_empty() {
            String::new()
        } else {
            format!("/{base_url_path}")
        };
        // `blitnoi.auth.publicPaths`: prefixes of whole segments, the
        // operator's to choose, in the form browsers send them.
        let open = public_paths
            .iter()
            .map(|path| crate::path_form(&format!("/{}", path.trim_matches('/'))))
            .filter(|path| path != "/")
            .collect();
        Self {
            base,
            open,
            // The endpoints themselves, not what lies beside them: any other
            // path below `/auth/` is the page's fallback, which is a page.
            // Monitoring reads the health checks and the metrics without a
            // cookie.
            open_paths: [
                "/_blitnoi/auth/login",
                "/_blitnoi/auth/password",
                "/_blitnoi/auth/reset",
                "/_blitnoi/auth/font/sans-serif",
                "/_blitnoi/auth/font/serif",
                "/_blitnoi/auth/font/monospace",
                "/auth/login",
                "/auth/logout",
                "/oauth2callback",
                "/_stcore/health",
                "/healthz",
                "/_stcore/script-health-check",
                "/_stcore/metrics",
            ]
            .map(str::to_owned)
            .to_vec(),
            runner,
            identities: Mutex::default(),
            login_url,
        }
    }

    /// Whether `path`, as the request has it and the router matches it, is
    /// served as without the gate. Not decoded: `/_stcore/%68ealth` is no
    /// open path, and the router would not serve it as one either.
    fn is_open(&self, path: &str) -> bool {
        let Some(path) = path.strip_prefix(&self.base) else {
            // Not the app's: the router answers 404.
            return true;
        };
        self.open_paths.iter().any(|open| path == open)
            || self.open.iter().any(|open| {
                path.strip_prefix(open.as_str())
                    .is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
            })
            // Its token guards it (docs/specs/gateway_contract.md, FR-13).
            || path.starts_with(crate::gateway::CONTROL_PREFIX)
            // This handler performs its own viewer AND session-possession
            // authorization, before HEAD/range/304 responses. Delegating here
            // also preserves its non-cacheable 404 instead of a login redirect.
            || path.strip_prefix("/_blitnoi/blob/").is_some_and(|rest| {
                rest.split_once('/').is_some_and(|(scope, hash)|
                    !scope.is_empty() && !hash.is_empty() && !hash.contains('/'))
            })
            || path.strip_prefix("/media/").is_some_and(|rest| {
                rest.split_once('/').is_some_and(|(scope, name)|
                    !scope.is_empty() && !name.is_empty() && !name.contains('/'))
            })
    }

    /// Whether the request's cookies name a viewer who signed in.
    async fn has_identity(&self, headers: &HeaderMap) -> bool {
        let cookies: Vec<&str> = headers
            .get_all(COOKIE)
            .iter()
            .filter_map(|value| value.to_str().ok())
            .collect();
        // No cookie of an identity: the runner is not asked.
        if !cookies.iter().any(|cookie| cookie.contains(USER_COOKIE)) {
            return false;
        }
        let key = cookies_digest(&cookies);
        let recalled = self
            .identities
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .recall(&key);
        let generation = match recalled {
            Ok(known) => return known,
            Err(generation) => generation,
        };
        let runner = Arc::clone(&self.runner);
        let pairs = header_pairs(headers);
        let since = Instant::now();
        let known = tokio::task::spawn_blocking(move || runner.has_identity(&pairs))
            .await
            .unwrap_or(false);
        // A revoked identity must not be reinserted by an older check.
        let current = self
            .identities
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .remember(key, known, since, generation);
        known && current
    }

    /// The answer to a visitor with no identity: a page is sent to the
    /// sign-in page, which brings it back; anything else gets 401.
    fn refuse(&self, request: &axum::extract::Request, path: &str) -> Response {
        GATE_REFUSALS.fetch_add(1, Ordering::Relaxed);
        let wants_page = request.method() == Method::GET
            && !path.ends_with("/_blitnoi/session")
            && request
                .headers()
                .get(ACCEPT)
                .and_then(|accept| accept.to_str().ok())
                .is_some_and(|accept| accept.contains("text/html"));
        if !wants_page {
            return (
                StatusCode::UNAUTHORIZED,
                [(WWW_AUTHENTICATE, "Cookie")],
                "Unauthorized",
            )
                .into_response();
        }
        let asked = request
            .uri()
            .path_and_query()
            .map_or_else(|| request.uri().path(), |asked| asked.as_str());
        let location = self.login_url.as_ref().map_or_else(
            || {
                format!(
                    "{}{PAGES_PREFIX}login?next={}",
                    self.base,
                    percent_encode(asked)
                )
            },
            |login_url| {
                let separator = if login_url.contains('?') { '&' } else { '?' };
                format!("{login_url}{separator}next={}", percent_encode(asked))
            },
        );
        let mut response = StatusCode::SEE_OTHER.into_response();
        if let Ok(location) = HeaderValue::try_from(location) {
            response.headers_mut().insert(LOCATION, location);
        }
        response
    }
}

/// `text` as a query parameter's value.
fn percent_encode(text: &str) -> String {
    let mut encoded = String::with_capacity(text.len());
    for byte in text.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'.' | b'_' | b'~' | b'/') {
            encoded.push(char::from(byte));
        } else {
            #[expect(
                clippy::let_underscore_must_use,
                reason = "writing to a String cannot fail"
            )]
            let _ = write!(encoded, "%{byte:02X}");
        }
    }
    encoded
}

/// The gate's middleware, before the router.
pub(crate) async fn gate(
    State(gate): State<Arc<Gate>>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let path = crate::percent_decode(request.uri().path());
    // A preflight carries no cookie, and says nothing of the app. A viewer
    // the gateway signed in is proven (docs/specs/gateway_contract.md,
    // FR-7); one it did not, with the gateway's assertion, the cookie
    // cannot make one.
    let gateway_viewer = request
        .extensions()
        .get::<crate::gateway::GatewayViewer>()
        .map(|viewer| viewer.0.signed_in());
    if request.method() == Method::OPTIONS
        || gate.is_open(request.uri().path())
        || gateway_viewer == Some(true)
        || (gateway_viewer.is_none() && gate.has_identity(request.headers()).await)
    {
        return next.run(request).await;
    }
    gate.refuse(&request, &path)
}

/// A session's sign-in ended: where its browser goes.
#[derive(Default)]
pub(crate) struct SignInEnd {
    url: Mutex<Option<String>>,
    due: Notify,
}

impl SignInEnd {
    /// Resolves once the session's sign-in ended, with where to send its
    /// browser.
    pub(crate) async fn ended(&self) -> String {
        loop {
            let url = self
                .url
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .take();
            if let Some(url) = url {
                return url;
            }
            self.due.notified().await;
        }
    }
}

/// The connected sessions, by ID.
static SIGN_IN_ENDS: LazyLock<Mutex<HashMap<Arc<str>, Arc<SignInEnd>>>> =
    LazyLock::new(Mutex::default);

/// A connection's place among those whose sign-in may end.
pub(crate) struct Watch {
    session_id: Arc<str>,
    pub(crate) end: Arc<SignInEnd>,
}

/// Watches the sign-in of the session a connection serves.
pub(crate) fn watch(session_id: &Arc<str>) -> Watch {
    let end = Arc::new(SignInEnd::default());
    SIGN_IN_ENDS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .insert(Arc::clone(session_id), Arc::clone(&end));
    Watch {
        session_id: Arc::clone(session_id),
        end,
    }
}

impl Drop for Watch {
    fn drop(&mut self) {
        let mut ends = SIGN_IN_ENDS.lock().unwrap_or_else(PoisonError::into_inner);
        // Another connection may have taken the session over since.
        if ends
            .get(&self.session_id)
            .is_some_and(|end| Arc::ptr_eq(end, &self.end))
        {
            ends.remove(&self.session_id);
        }
    }
}

/// Closes the session's connection and sends its browser to `url`, the
/// sign-in page (FR-20); `false` for a session no browser is connected to.
pub fn close_session(session_id: &str, url: String) -> bool {
    let end = SIGN_IN_ENDS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .get(session_id)
        .cloned();
    end.is_some_and(|end| {
        *end.url.lock().unwrap_or_else(PoisonError::into_inner) = Some(url);
        end.due.notify_one();
        true
    })
}

/// What the sign-in providers count, for `/_stcore/metrics` (FR-26).
#[derive(Debug, Default)]
pub struct AuthStats {
    /// Sign-ins by provider and result.
    pub sign_ins: Vec<(String, String, u64)>,
    pub throttled: u64,
    pub active_sign_ins: u64,
    pub hash_waiting: u64,
    /// The seconds spent asking the directory, in all.
    pub ldap_seconds: f64,
}

#[cfg(test)]
mod tests {
    use super::*;

    struct NoRunner;
    impl ScriptRunner for NoRunner {
        fn run(&self, _: crate::ScriptRun) {}
    }

    fn gate(base: &str, public: &[&str]) -> Gate {
        let public: Vec<String> = public.iter().map(|path| (*path).to_owned()).collect();
        Gate::new(base, &public, Arc::new(NoRunner), None)
    }

    #[test]
    fn only_answers_that_set_the_identity_cookie_change_identities() {
        let answer = |headers: &[(&str, &str)]| AuthResponse {
            status: 200,
            headers: headers
                .iter()
                .map(|(name, value)| ((*name).to_owned(), (*value).to_owned()))
                .collect(),
            body: Vec::new(),
        };
        assert!(sets_identity_cookie(&answer(&[(
            "Set-Cookie",
            "_streamlit_user=signed; Path=/; HttpOnly"
        )])));
        assert!(sets_identity_cookie(&answer(&[(
            "set-cookie",
            "_streamlit_user=; Max-Age=0"
        )])));
        // A refused sign-in, or one that sets only its CSRF cookie.
        assert!(!sets_identity_cookie(&answer(&[])));
        assert!(!sets_identity_cookie(&answer(&[(
            "Set-Cookie",
            "_blitnoi_csrf=x; Path=/"
        )])));
        assert!(!sets_identity_cookie(&answer(&[(
            "Location",
            "/?_streamlit_user=x"
        )])));
    }

    #[test]
    fn cookie_digests_keep_header_boundaries() {
        assert_eq!(
            cookies_digest(&["a=1", "b=2"]),
            cookies_digest(&["a=1", "b=2"])
        );
        assert_ne!(cookies_digest(&["a=1", "b=2"]), cookies_digest(&["a=1b=2"]));
        assert_ne!(
            cookies_digest(&["a=1", "b=2"]),
            cookies_digest(&["a=1b", "=2"])
        );
    }

    struct IdentityRunner {
        accepted: bool,
        revoke: bool,
        calls: AtomicU64,
    }

    impl ScriptRunner for IdentityRunner {
        fn run(&self, _: crate::ScriptRun) {}

        fn has_identity(&self, _: &[(String, String)]) -> bool {
            self.calls.fetch_add(1, Ordering::Relaxed);
            if self.revoke {
                forget_identities();
            }
            self.accepted
        }
    }

    #[tokio::test]
    async fn identity_caches_are_isolated_and_revocation_wins_over_in_flight_checks() {
        let runner = Arc::new(IdentityRunner {
            accepted: true,
            revoke: false,
            calls: AtomicU64::new(0),
        });
        let accepted = Gate::new("", &[], Arc::<IdentityRunner>::clone(&runner), None);
        let refused = Gate::new("", &[], Arc::new(NoRunner), None);
        let mut headers = HeaderMap::new();
        headers.insert(COOKIE, HeaderValue::from_static("_streamlit_user=signed"));
        assert!(accepted.has_identity(&headers).await);
        assert!(accepted.has_identity(&headers).await);
        assert_eq!(runner.calls.load(Ordering::Relaxed), 1);
        assert!(!refused.has_identity(&headers).await);
        forget_identities();
        assert!(accepted.has_identity(&headers).await);
        assert_eq!(runner.calls.load(Ordering::Relaxed), 2);

        let revoking = Gate::new(
            "",
            &[],
            Arc::new(IdentityRunner {
                accepted: true,
                revoke: true,
                calls: AtomicU64::new(0),
            }),
            None,
        );
        assert!(!revoking.has_identity(&headers).await);
        assert!(revoking.identities.lock().unwrap().entries.is_empty());

        // These headers used to collide after joining with "; ".
        headers.insert(
            COOKIE,
            HeaderValue::from_static("_streamlit_user=signed; extra=value"),
        );
        assert!(accepted.has_identity(&headers).await);
        headers.insert(COOKIE, HeaderValue::from_static("_streamlit_user=signed"));
        headers.append(COOKIE, HeaderValue::from_static("extra=value"));
        assert!(accepted.has_identity(&headers).await);
        assert_eq!(runner.calls.load(Ordering::Relaxed), 4);
    }

    #[test]
    fn the_sign_in_pages_and_the_health_checks_stay_open() {
        let gate = gate("", &[]);
        for path in [
            "/_blitnoi/auth/login",
            "/_blitnoi/auth/font/sans-serif",
            "/auth/logout",
            "/oauth2callback",
            "/_stcore/health",
            "/healthz",
            "/_stcore/metrics",
        ] {
            assert!(gate.is_open(path), "{path}");
        }
        for path in [
            "/",
            "/page",
            // The page's fallback, which is a page.
            "/auth/anything",
            "/auth/",
            "/_blitnoi/auth/anything",
            "/_blitnoi/auth/font/anything",
            "/_blitnoi/session",
            "/_stcore/host-config",
            "/media/abc.png",
            "/static/js/index.js",
            "/_blitnoi/cookies",
            "/_stcore/healthz",
            "/authentic",
        ] {
            assert!(!gate.is_open(path), "{path}");
        }
    }

    #[test]
    fn public_paths_are_prefixes_below_the_base() {
        let gate = gate("app", &["/public/", "status"]);
        assert!(gate.is_open("/app/public/logo.png"));
        assert!(gate.is_open("/app/status"));
        assert!(gate.is_open("/app/_blitnoi/auth/login"));
        assert!(!gate.is_open("/app/"));
        assert!(!gate.is_open("/app/media/a.png"));
        // Not the app's: the router answers.
        assert!(gate.is_open("/elsewhere"));
    }

    #[test]
    fn public_paths_open_whole_segments_as_browsers_send_them() {
        let gate = gate("", &["pub", "données"]);
        assert!(gate.is_open("/pub"));
        assert!(gate.is_open("/pub/logo.png"));
        assert!(!gate.is_open("/public-admin"), "a prefix of a segment");
        assert!(!gate.is_open("/pubx/logo.png"));
        // Browsers send the path percent-encoded.
        assert!(gate.is_open("/donn%C3%A9es/rapport.csv"));
    }

    #[test]
    fn an_open_path_written_otherwise_is_not_open() {
        // The router would serve none of these as the open path: an
        // exemption for them would hand the page's fallback to anyone.
        let gate = gate("", &["pub"]);
        for path in [
            "/_stcore/%68ealth",
            "/%5Fstcore/health",
            "/_blitnoi/auth/%6Cogin",
            "/%70ub/logo.png",
        ] {
            assert!(!gate.is_open(path), "{path}");
        }
    }

    #[test]
    fn a_public_path_of_a_slash_opens_nothing() {
        assert!(!gate("", &["/"]).is_open("/media/a.png"));
    }

    #[test]
    fn next_is_encoded_as_a_value() {
        assert_eq!(
            percent_encode("/page?a=1&b=é"),
            "/page%3Fa%3D1%26b%3D%C3%A9"
        );
    }

    #[test]
    fn closing_reaches_the_connection_that_watches() {
        let id: Arc<str> = "session".into();
        assert!(!close_session(&id, "/login".to_owned()));
        let watch = watch(&id);
        assert!(close_session(&id, "/login".to_owned()));
        drop(watch);
        assert!(!close_session(&id, "/login".to_owned()));
    }
}
