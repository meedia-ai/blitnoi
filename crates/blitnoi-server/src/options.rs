// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The `server.*` options of Streamlit's config that shape HTTP and the
//! WebSocket: the path the app lives under, which origins and hosts may
//! connect, the files `server.enableStaticServing` serves, cookies and
//! message sizes. `blitnoi run` reads them from the config.

use std::path::{Path, PathBuf};

use axum::http::HeaderValue;
use axum::http::uri::Authority;

/// Streamlit's `server.maxMessageSize` and `server.maxWidgetStateSize`
/// defaults: 200 MB.
pub const DEFAULT_MAX_MESSAGE_BYTES: usize = 200 * 1_000_000;
/// The largest file `server.enableStaticServing` serves, as in Streamlit.
const MAX_APP_STATIC_FILE_BYTES: u64 = 200 * 1024 * 1024;

/// Explicit deployment policy for replicated payloads. Public is appropriate
/// only when every payload produced by this app may be shared with any viewer.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum PayloadCachePolicy {
    #[default]
    Private,
    Sensitive,
    Public,
    PrivateFresh,
}

#[expect(
    clippy::struct_excessive_bools,
    reason = "Streamlit's config options, flag for flag"
)]
#[derive(Clone, Debug)]
pub struct HttpOptions {
    /// `blitnoi.protocol.crossOriginIsolation`: every response carries the
    /// opener and embedder policies that make the page cross-origin
    /// isolated, which lets the session frontend share memory with the
    /// worker that holds its socket and paint a reply in the frame that
    /// follows the click (docs/specs/ui-latency.md). Cross-origin iframes
    /// without a compatible embedder policy of their own no longer load.
    pub cross_origin_isolation: bool,
    /// `blitnoi.security.frameAncestors`, with the origins of
    /// `client.allowedOrigins`: the sources of the `frame-ancestors`
    /// directive every response carries, so that only these pages may show
    /// the app in a frame (`X-Frame-Options` too, for `'self'` or `'none'`
    /// alone). Empty: any page may, as on Streamlit, and neither is sent.
    pub frame_ancestors: Vec<String>,
    /// `blitnoi.security.hstsMaxAge`: the `max-age` of the
    /// `Strict-Transport-Security` a response to a request over HTTPS
    /// carries; 0 for none.
    pub hsts_max_age_secs: u64,
    /// `blitnoi.security.hstsIncludeSubDomains`.
    pub hsts_include_subdomains: bool,
    pub payload_cache_policy: PayloadCachePolicy,
    pub payload_cache_max_age_secs: u32,
    /// How many bytes of a session's media bodies a durable checkpoint
    /// carries, so a restored page shows them before its runtime is rebuilt;
    /// 0 for none.
    pub checkpoint_media_max_bytes: u64,
    /// `server.baseUrlPath`, without leading or trailing slashes: the app is
    /// served below it.
    pub base_url_path: String,
    /// Whether any origin may make requests, as with `server.enableCORS`
    /// off.
    pub allow_all_origins: bool,
    /// `server.corsAllowedOrigins`.
    pub cors_allowed_origins: Vec<String>,
    /// `server.allowedHosts`: the hosts the WebSocket accepts; any when empty.
    pub allowed_hosts: Vec<String>,
    /// The host names WebSocket origins may have besides the local ones: the
    /// machine's internal address, and `browser.serverAddress`.
    pub allowed_origin_hosts: Vec<String>,
    /// The folder `server.enableStaticServing` serves at `app/static`.
    pub app_static_dir: Option<PathBuf>,
    /// The `SameSite` attribute of the XSRF cookie: "Lax", "Strict" or "None".
    pub xsrf_cookie_same_site: String,
    /// `server.xsrfCookiePartitioned`: the XSRF cookie is `Partitioned`
    /// (CHIPS), and therefore `Secure`.
    pub xsrf_cookie_partitioned: bool,
    /// Whether cookies go over HTTPS only.
    pub secure_cookies: bool,
    /// The URL uploads come from, which their CORS headers name; empty for
    /// `http://localhost:<port>`.
    pub browser_url: String,
    /// The largest message for the browser: larger deltas become an error.
    pub max_message_bytes: usize,
    /// The largest message the browser may send.
    pub max_widget_state_bytes: usize,
    /// How often the WebSocket pings the browser, in seconds; 0 for never.
    pub websocket_ping_interval_secs: u64,
    /// How long a ping waits for its pong before the connection is closed.
    pub websocket_ping_timeout_secs: u64,
    /// `server.enableWebsocketCompression`: permessage-deflate for the
    /// browsers that offer it.
    pub websocket_compression: bool,
    /// Whether a browser on the server's own machine is compressed for
    /// too: when the option was set, not by its default, since there
    /// compression costs time and saves no network.
    pub websocket_compression_local: bool,
    /// Whether `/_stcore/script-health-check` runs the script, as with
    /// `server.scriptHealthCheckEnabled`.
    pub script_health_check: bool,
    /// The origins whose `postMessage`s the frontend takes from an
    /// embedding page, as `/_stcore/host-config` gives them: the
    /// `client.allowedOrigins` the user sets, and `http://localhost` in
    /// development mode, as in Streamlit.
    pub host_allowed_origins: Vec<String>,
    /// `global.developmentMode` or `global.e2eTest`: the browser may close
    /// its socket with `debug_disconnect_websocket`, as Streamlit's e2e
    /// tests do.
    pub debug_messages: bool,
    /// The attributes of `st.user` that label the session events of
    /// `/_stcore/metrics`, as with `server.unsafeMetricsUserAttributes`.
    pub metrics_user_attributes: Vec<String>,
    /// Whether connections come through the proxy of `st.App`, which gives
    /// the browser's address in [`FORWARDED_CLIENT_IP`].
    pub forwarded_client_ip: bool,
    /// The secret the proxy of `st.App` sends in [`FORWARDED_TOKEN`]: only
    /// a request that carries it has its forwarded headers believed.
    pub forwarded_token: Option<String>,
    /// Whether the sign-in pages are served below `/_blitnoi/auth/`: a
    /// provider of `blitnoi.auth.providers` is in use, or the gate is
    /// (`docs/specs/speci_issue_8518.md`).
    pub auth_pages: bool,
    /// `blitnoi.auth.required`: nothing but the sign-in pages for a visitor
    /// who has not signed in.
    pub auth_required: bool,
    /// `blitnoi.auth.publicPaths`: the prefixes the gate lets through.
    pub auth_public_paths: Vec<String>,
    /// `blitnoi.observability.metrics`: the run metrics on
    /// `/_stcore/metrics` (`docs/specs/speci_issue_9159.md`, FR-2).
    pub run_metrics: bool,
    /// The labels of `blitnoi_info`: the versions of Blitnoï, Streamlit and
    /// Python (FR-7).
    pub metrics_info: Vec<(String, String)>,
    /// `blitnoi.observability.metricsToken`: the bearer token
    /// `/_stcore/metrics` requires, if any (FR-25).
    pub metrics_token: Option<String>,
    /// `[blitnoi.gateway]`: the gateway whose assertions say who the viewer
    /// is, and the token of the control endpoint
    /// (`docs/specs/gateway_contract.md`).
    pub gateway: Option<std::sync::Arc<crate::gateway::Gateway>>,
    /// `server.enableAgentApi`: the agent API's routes run the app for
    /// clients without a browser (Streamlit 1.67).
    pub agent_api: bool,
    /// Whether `server.trustedUserHeaders` maps any request header to
    /// `st.user`: when `false`, requests without an auth cookie need not call
    /// into Python to resolve an anonymous viewer.
    pub trusted_user_headers: bool,
}

/// The header in which the proxy of `st.App` gives the browser's address.
/// Default media bytes carried by a durable checkpoint (16 MiB).
pub const DEFAULT_CHECKPOINT_MEDIA_MAX_BYTES: u64 = 16 * 1024 * 1024;
pub(crate) const FORWARDED_CLIENT_IP: &str = "x-blitnoi-client-ip";
/// The header in which the proxy of `st.App` gives the `Host` the browser
/// sent, which its WebSocket client cannot.
pub(crate) const FORWARDED_HOST: &str = "x-blitnoi-host";
/// The header in which the proxy of `st.App` proves that it sent the two
/// above.
pub(crate) const FORWARDED_TOKEN: &str = "x-blitnoi-proxy";

impl Default for HttpOptions {
    fn default() -> Self {
        Self {
            cross_origin_isolation: false,
            // Blitnoï's own: the app's origin alone may frame it.
            frame_ancestors: vec!["'self'".to_owned()],
            hsts_max_age_secs: 0,
            hsts_include_subdomains: false,
            payload_cache_policy: PayloadCachePolicy::Private,
            payload_cache_max_age_secs: 300,
            checkpoint_media_max_bytes: DEFAULT_CHECKPOINT_MEDIA_MAX_BYTES,
            base_url_path: String::new(),
            allow_all_origins: false,
            cors_allowed_origins: Vec::new(),
            allowed_hosts: Vec::new(),
            allowed_origin_hosts: Vec::new(),
            app_static_dir: None,
            xsrf_cookie_same_site: "Lax".to_owned(),
            xsrf_cookie_partitioned: false,
            secure_cookies: false,
            browser_url: String::new(),
            max_message_bytes: DEFAULT_MAX_MESSAGE_BYTES,
            max_widget_state_bytes: DEFAULT_MAX_MESSAGE_BYTES,
            // Streamlit's defaults.
            websocket_ping_interval_secs: 30,
            websocket_ping_timeout_secs: 30,
            // Blitnoï's own: on, for the browsers that are not beside it.
            websocket_compression: true,
            websocket_compression_local: false,
            script_health_check: false,
            host_allowed_origins: Vec::new(),
            debug_messages: false,
            metrics_user_attributes: Vec::new(),
            forwarded_client_ip: false,
            forwarded_token: None,
            auth_pages: false,
            auth_required: false,
            auth_public_paths: Vec::new(),
            run_metrics: false,
            metrics_info: Vec::new(),
            metrics_token: None,
            gateway: None,
            agent_api: false,
            trusted_user_headers: true,
        }
    }
}

/// Whether the proxy says the browser's request came over HTTPS, with
/// `X-Forwarded-Proto: https`.
pub(crate) fn forwarded_https(headers: &axum::http::HeaderMap) -> bool {
    headers
        .get("x-forwarded-proto")
        .and_then(|value| value.to_str().ok())
        .is_some_and(|proto| proto.trim().eq_ignore_ascii_case("https"))
}

/// Why a file of `server.enableStaticServing` is not served.
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum StaticFileError {
    /// A path that could leave the folder: 400.
    Unsafe,
    NotFound,
    TooLarge,
}

impl HttpOptions {
    /// The largest message the browser may send: maxMessageSize, as
    /// Uvicorn's `ws_max_size`, which Streamlit sets to it; and a larger
    /// widget state closes the connection, as in Streamlit, before the
    /// server holds, or inflates, more of it.
    pub(crate) fn max_received_bytes(&self) -> usize {
        self.max_message_bytes.min(self.max_widget_state_bytes)
    }

    /// The `Access-Control-Allow-Origin` Streamlit sends: any origin when
    /// CORS is off, else the request's origin if it is an allowed one.
    pub(crate) fn cors_origin(&self, origin: Option<&HeaderValue>) -> Option<HeaderValue> {
        if self.allow_all_origins {
            return Some(HeaderValue::from_static("*"));
        }
        let origin = origin?;
        let text = origin.to_str().ok()?;
        self.cors_allowed_origins
            .iter()
            .any(|allowed| allowed.trim() == text)
            .then(|| origin.clone())
    }

    /// Whether the WebSocket accepts a request for `host`, the `Host`
    /// header: any, unless `server.allowedHosts` names some, which may start
    /// with a `*.` wildcard.
    pub(crate) fn host_allowed(&self, host: Option<&str>) -> bool {
        if self.allowed_hosts.is_empty() {
            return true;
        }
        let Some(hostname) = host.and_then(hostname_of_host) else {
            return false;
        };
        self.allowed_hosts.iter().any(|allowed| {
            let pattern = allowed.trim().to_lowercase();
            let pattern = pattern.trim_end_matches('.');
            match pattern.strip_prefix('*') {
                Some("") => true,
                Some(suffix) if suffix.starts_with('.') => hostname.ends_with(suffix),
                _ => hostname == pattern,
            }
        })
    }

    /// Streamlit's check of WebSocket origins: the host must be allowed;
    /// then clients that send no origin, the same origin, any origin with
    /// CORS off, and origins on this machine or in the allowed ones pass.
    pub(crate) fn origin_allowed(&self, origin: Option<&str>, host: Option<&str>) -> bool {
        if !self.host_allowed(host) {
            return false;
        }
        let Some(origin) = origin else {
            return true;
        };
        let authority = authority_of_url(origin);
        if authority.as_ref().map(Authority::as_str) == host {
            return true;
        }
        if self.allow_all_origins {
            return true;
        }
        let Some(hostname) = authority.as_ref().map(hostname_of_authority) else {
            return false;
        };
        // Blitnoï extension: an origin of `server.corsAllowedOrigins` allows
        // itself alone, scheme and port included, where Streamlit lets in
        // any origin of its host name. One written without a scheme still
        // names a host.
        let listed = normalized_origin(origin).is_some_and(|origin| {
            self.cors_allowed_origins.iter().any(|allowed| {
                let allowed = allowed.trim();
                if allowed.contains("://") {
                    normalized_origin(allowed).as_ref() == Some(&origin)
                } else {
                    hostname_of_url(allowed).as_ref() == Some(&hostname)
                }
            })
        });
        listed
            || ["localhost", "0.0.0.0", "127.0.0.1"]
                .into_iter()
                .map(str::to_owned)
                .chain(
                    self.allowed_origin_hosts
                        .iter()
                        .map(|allowed_host| allowed_host.to_lowercase()),
                )
                .any(|allowed| allowed == hostname)
    }

    /// The file of `server.enableStaticServing` at `relative`, below its
    /// folder, and its size; as Streamlit serves them.
    pub(crate) fn app_static_file(&self, relative: &str) -> Result<PathBuf, StaticFileError> {
        let root = self
            .app_static_dir
            .as_deref()
            .ok_or(StaticFileError::NotFound)?;
        if is_unsafe_path_pattern(relative) {
            return Err(StaticFileError::Unsafe);
        }
        let Ok(root) = root.canonicalize() else {
            return Err(StaticFileError::NotFound);
        };
        let candidate = root.join(relative);
        let Ok(path) = candidate.canonicalize() else {
            return Err(StaticFileError::NotFound);
        };
        // A link out of the folder.
        if !path.starts_with(&root) {
            return Err(StaticFileError::Unsafe);
        }
        let Ok(metadata) = path.metadata() else {
            return Err(StaticFileError::NotFound);
        };
        if metadata.is_dir() {
            return Err(StaticFileError::NotFound);
        }
        if metadata.len() > MAX_APP_STATIC_FILE_BYTES {
            return Err(StaticFileError::TooLarge);
        }
        Ok(path)
    }
}

/// Streamlit's `is_unsafe_path_pattern`: null bytes, absolute paths, drive
/// letters, UNC paths and `..` segments.
pub(crate) fn is_unsafe_path_pattern(path: &str) -> bool {
    path.contains('\0')
        || path.starts_with("\\\\")
        || path.starts_with("//")
        || matches!(path.as_bytes(), [letter, b':', ..] if letter.is_ascii_alphabetic())
        || path.starts_with(['/', '\\'])
        || Path::new(path).is_absolute()
        || path
            .replace('\\', "/")
            .split('/')
            .any(|segment| segment == "..")
}

/// The content type Streamlit gives a static file, from its name, as
/// Python's `mimetypes` guesses it: compressed files as such.
#[expect(
    clippy::case_sensitive_file_extension_comparisons,
    reason = "the name is lowercased first"
)]
pub(crate) fn static_content_type(path: &Path) -> String {
    let name = path
        .file_name()
        .map(|name| name.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    if name.ends_with(".gz") {
        return "application/gzip".to_owned();
    }
    if [".bz2", ".xz", ".br", ".z"]
        .iter()
        .any(|suffix| name.ends_with(suffix))
    {
        return "application/octet-stream".to_owned();
    }
    mime_guess::from_path(path)
        .first_or_octet_stream()
        .essence_str()
        .to_owned()
}

/// The authority of a URL, as Python's `urlparse(url).netloc` reads it.
fn authority_of_url(url: &str) -> Option<Authority> {
    let rest = url.split_once("://").map(|(_, rest)| rest)?;
    rest.split(['/', '?', '#']).next()?.parse().ok()
}

/// An origin as scheme, host name and port, the scheme's default port
/// when it names none; `None` for one that is not HTTP's.
fn normalized_origin(url: &str) -> Option<(String, String, u16)> {
    let (scheme, _) = url.split_once("://")?;
    let scheme = scheme.to_lowercase();
    let default_port = match scheme.as_str() {
        "http" => 80,
        "https" => 443,
        _ => return None,
    };
    let authority = authority_of_url(url)?;
    let port = match authority.port() {
        Some(port) => port.as_str().parse().ok()?,
        None => default_port,
    };
    let hostname = hostname_of_authority(&authority);
    Some((scheme, hostname.trim_end_matches('.').to_owned(), port))
}

/// Streamlit's `url_util.get_hostname`: the host name of a URL, which may
/// lack its scheme.
fn hostname_of_url(url: &str) -> Option<String> {
    let url = if url.contains("://") {
        url.to_owned()
    } else {
        format!("http://{url}")
    };
    authority_of_url(&url).map(|authority| hostname_of_authority(&authority))
}

/// A host name, lowercase and without brackets, as `urlparse` gives it.
fn hostname_of_authority(authority: &Authority) -> String {
    authority
        .host()
        .trim_start_matches('[')
        .trim_end_matches(']')
        .to_lowercase()
}

/// The host name of a `Host` header, which must hold nothing but a host and
/// maybe a valid port; lowercase, without a trailing dot.
fn hostname_of_host(host: &str) -> Option<String> {
    let authority: Authority = host.parse().ok()?;
    if authority.as_str().contains('@') {
        return None;
    }
    if let Some(port) = authority.port()
        && port.as_str().parse::<u16>().is_err()
    {
        return None;
    }
    let hostname = hostname_of_authority(&authority);
    Some(hostname.trim_end_matches('.').to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn options() -> HttpOptions {
        HttpOptions::default()
    }

    #[test]
    fn origins_are_allowed_as_in_streamlit() {
        let local = options();
        assert!(local.origin_allowed(None, Some("example.com")));
        assert!(local.origin_allowed(Some("https://example.com:8501"), Some("example.com:8501")));
        assert!(local.origin_allowed(Some("http://localhost:3000"), Some("example.com")));
        assert!(!local.origin_allowed(Some("https://evil.example"), Some("example.com")));
        assert!(!local.origin_allowed(Some("null"), Some("example.com")));
        let open = HttpOptions {
            allow_all_origins: true,
            ..options()
        };
        assert!(open.origin_allowed(Some("https://evil.example"), Some("example.com")));
        let listed = HttpOptions {
            cors_allowed_origins: vec!["https://trusted.example".to_owned()],
            ..options()
        };
        assert!(listed.origin_allowed(Some("https://trusted.example"), Some("x")));
        assert!(listed.origin_allowed(Some("https://TRUSTED.example:443"), Some("x")));
    }

    #[test]
    fn a_listed_origin_allows_its_scheme_and_port_alone() {
        let listed = HttpOptions {
            cors_allowed_origins: vec!["https://trusted.example:443".to_owned()],
            ..options()
        };
        assert!(listed.origin_allowed(Some("https://trusted.example"), Some("x")));
        assert!(!listed.origin_allowed(Some("http://trusted.example"), Some("x")));
        assert!(!listed.origin_allowed(Some("https://trusted.example:8443"), Some("x")));
        assert!(!listed.origin_allowed(Some("http://trusted.example:8765"), Some("x")));
        let bare = HttpOptions {
            cors_allowed_origins: vec!["trusted.example".to_owned()],
            ..options()
        };
        assert!(bare.origin_allowed(Some("http://trusted.example:8765"), Some("x")));
    }

    #[test]
    fn hosts_are_allowed_as_in_streamlit() {
        let hosts = HttpOptions {
            allowed_hosts: vec!["app.example.com".to_owned(), "*.corp.example".to_owned()],
            ..options()
        };
        assert!(hosts.host_allowed(Some("app.example.com:8501")));
        assert!(hosts.host_allowed(Some("a.corp.example")));
        assert!(!hosts.host_allowed(Some("corp.example")));
        assert!(!hosts.host_allowed(Some("evil.example")));
        assert!(!hosts.host_allowed(None));
        assert!(!hosts.host_allowed(Some("user@app.example.com")));
        assert!(options().host_allowed(None));
    }

    #[test]
    fn cors_headers_are_set_as_in_streamlit() {
        let origin = HeaderValue::from_static("https://trusted.example");
        assert_eq!(options().cors_origin(Some(&origin)), None);
        let listed = HttpOptions {
            cors_allowed_origins: vec!["https://trusted.example".to_owned()],
            ..options()
        };
        assert_eq!(listed.cors_origin(Some(&origin)), Some(origin.clone()));
        let open = HttpOptions {
            allow_all_origins: true,
            ..options()
        };
        assert_eq!(open.cors_origin(None), Some(HeaderValue::from_static("*")));
    }

    #[test]
    fn unsafe_static_paths_are_refused() {
        for path in [
            "../secret",
            "a/../../b",
            "/etc/passwd",
            "C:x",
            "\\\\server\\x",
            "a\0",
        ] {
            assert!(is_unsafe_path_pattern(path), "{path}");
        }
        assert!(!is_unsafe_path_pattern("css/app.css"));
    }

    /// Streamlit 1.68 (#17767): a static folder whose path starts with
    /// `//`, as Python puts on `sys.path` when started from `/`, serves its
    /// files.
    #[test]
    fn a_static_folder_named_with_two_slashes_serves_its_files() {
        let dir = std::env::temp_dir().join(format!("blitnoi-static-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("a.txt"), "a").unwrap();
        let expected = dir.join("a.txt").canonicalize().unwrap();
        let doubled = PathBuf::from(format!("/{}", dir.display()));
        let options = HttpOptions {
            app_static_dir: Some(doubled),
            ..options()
        };

        let served = options.app_static_file("a.txt").ok();
        std::fs::remove_dir_all(&dir).unwrap();

        assert_eq!(served, Some(expected));
    }
}
