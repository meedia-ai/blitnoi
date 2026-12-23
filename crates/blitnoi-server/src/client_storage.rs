// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Storage in the browser, a Blitnoï extension (`docs/specs/speci_issue_5105.md`):
//! `bn.ext.local_storage` and `bn.ext.cookies`.
//!
//! Python keeps each session's view of the two stores. The server carries
//! what goes between that view and the browser:
//!
//! - the operations a run issued, in batches, which the session's next
//!   message carries to the patched frontend (`ForwardMsg` field 1003);
//! - what the browser reports back (`BackMsg` field 1003): its snapshot of
//!   the app's keys, and the operations it could not apply, which the
//!   session's next run reads, and which rerun the session when the browser
//!   asks (FR-4, FR-8);
//! - the `Set-Cookie` headers of the cookies only a response can set, those
//!   with `HttpOnly` and the removals, behind one-time tokens that the
//!   patched frontend redeems at `/_blitnoi/cookies` (FR-5, FR-10).
//!
//! Nothing here runs until a script uses browser storage, or
//! `blitnoi.clientstorage.preload` is on (C-1).

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::{Duration, Instant};

use axum::body::Bytes;
use axum::extract::State;
use axum::http::header::{CACHE_CONTROL, HOST, ORIGIN, SET_COOKIE};
use axum::http::{HeaderMap, HeaderValue, StatusCode};
use axum::response::{IntoResponse as _, Response};

use crate::session::App;
use crate::xsrf::{self, hex};

/// The path of the endpoint that sets cookies, below `server.baseUrlPath`.
pub(crate) const COOKIES_ENDPOINT: &str = "/_blitnoi/cookies";

/// How long a cookie waits for the browser to fetch it.
const GRANT_LIFETIME: Duration = Duration::from_secs(60);
/// The cookies a session may have waiting at once; the oldest go first.
const MAX_GRANTS_PER_SESSION: usize = 256;
/// The reports a session may have waiting at once, which a browser that
/// sends many cannot grow: the oldest go first.
const MAX_REPORTS_PER_SESSION: usize = 16;

/// Why a browser may fail to apply an operation, as the patched frontend
/// reports it (FR-8): a full quota, storage the browser blocks, or a cookie
/// the server did not set.
const REASONS: [&str; 3] = ["quota", "blocked", "refused"];

/// A cookie waiting for the browser to fetch it: its `Set-Cookie` value.
struct Grant {
    set_cookie: String,
    expires: Instant,
}

/// The server's part of browser storage: one per process, as the sessions.
#[derive(Default)]
pub struct ClientStorage {
    /// Whether browsers send their snapshot as they connect: set by
    /// `blitnoi.clientstorage.preload`, or once a run used local storage.
    preload: AtomicBool,
    /// The prefix of the app's keys in local storage, as `blitnoi_ls_<id>_`.
    prefix: Mutex<String>,
    /// Whether any session has a batch waiting, which spares every other
    /// message the lock.
    any_outgoing: AtomicBool,
    /// The batches of operations each session's next message carries.
    outgoing: Mutex<HashMap<Arc<str>, Vec<String>>>,
    /// What each session's browser reported, for its next run.
    reports: Mutex<HashMap<Arc<str>, Vec<String>>>,
    /// The cookies waiting for their browser, by session then token. Grant
    /// creation only scans this session's bounded set, not every browser's.
    grants: Mutex<HashMap<Arc<str>, HashMap<String, Grant>>>,
    /// For `/_stcore/metrics` (FR-12): the operations sent, and the
    /// failures browsers reported, by reason.
    operations: AtomicU64,
    failures: Mutex<HashMap<String, u64>>,
}

impl std::fmt::Debug for ClientStorage {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ClientStorage")
            .field("preload", &self.preload)
            .field("any_outgoing", &self.any_outgoing)
            .finish_non_exhaustive()
    }
}

/// The process's browser storage.
#[must_use]
pub fn client_storage() -> &'static ClientStorage {
    static STORAGE: LazyLock<ClientStorage> = LazyLock::new(ClientStorage::default);
    &STORAGE
}

fn lock<T>(mutex: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

fn acknowledgement(report: &serde_json::Map<String, serde_json::Value>) -> Option<u64> {
    (report.get("ack")?.as_bool()?
        && !report.contains_key("local")
        && report.get("failed")?.as_array()?.is_empty()
        && !report.get("rerun")?.as_bool()?)
    .then(|| report.get("seq")?.as_u64())
    .flatten()
}

impl ClientStorage {
    /// Sets the prefix of the app's keys, and whether browsers always send
    /// their snapshot as they connect (FR-4, FR-9).
    pub fn configure(&self, prefix: String, preload: bool) {
        *lock(&self.prefix) = prefix;
        if preload {
            self.preload.store(true, Ordering::Relaxed);
        }
    }

    /// Records that a run used local storage: from now on, browsers send
    /// their snapshot as they connect, for the first run of their session
    /// (FR-4, the spec's Q1).
    pub fn mark_used(&self) {
        self.preload.store(true, Ordering::Relaxed);
    }

    /// What `/_stcore/host-config` tells the patched frontend, which then
    /// sends its snapshot with its first message; `None` until then (C-1).
    pub(crate) fn host_config(&self) -> Option<serde_json::Value> {
        if !self.preload.load(Ordering::Relaxed) {
            return None;
        }
        Some(serde_json::json!({ "prefix": *lock(&self.prefix) }))
    }

    /// Queues a batch of operations, as JSON, for the session's next
    /// message; `operations` counts them, for the metrics.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the flag is set under the lock that take_outgoing clears it under"
    )]
    pub fn send(&self, session_id: &str, batch: String, operations: u64) {
        let mut outgoing = lock(&self.outgoing);
        match outgoing.get_mut(session_id) {
            Some(batches) => batches.push(batch),
            None => {
                outgoing.insert(Arc::from(session_id), vec![batch]);
            }
        }
        self.any_outgoing.store(true, Ordering::Release);
        self.operations.fetch_add(operations, Ordering::Relaxed);
    }

    /// The batches waiting for the session's next message, as a JSON array,
    /// which that message then carries: once.
    pub(crate) fn take_outgoing(&self, session_id: &str) -> Option<String> {
        if !self.any_outgoing.load(Ordering::Acquire) {
            return None;
        }
        let mut outgoing = lock(&self.outgoing);
        let batches = outgoing.remove(session_id)?;
        if outgoing.is_empty() {
            self.any_outgoing.store(false, Ordering::Release);
        }
        drop(outgoing);
        Some(format!("[{}]", batches.join(",")))
    }

    /// Takes in what the session's browser reported; returns whether the
    /// browser asks for a rerun, which it does when it reports a snapshot
    /// the server asked for, or a failure (FR-6, FR-8). A report that is
    /// not a JSON object is dropped.
    pub(crate) fn receive(&self, session_id: &Arc<str>, report: String) -> bool {
        let Ok(serde_json::Value::Object(parsed)) = serde_json::from_str(&report) else {
            return false;
        };
        if let Some(serde_json::Value::Array(failed)) = parsed.get("failed")
            && !failed.is_empty()
        {
            let mut failures = lock(&self.failures);
            for failure in failed {
                let reason = failure
                    .get("reason")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or("unknown");
                // Only the reasons the patched frontend gives: a browser
                // cannot grow the metrics without bound.
                let reason = REASONS
                    .iter()
                    .find(|known| **known == reason)
                    .unwrap_or(&"unknown");
                let count = failures.entry((*reason).to_owned()).or_default();
                *count = count.saturating_add(1);
            }
            drop(failures);
        }
        let mut reports = lock(&self.reports);
        let queued = reports.entry(Arc::clone(session_id)).or_default();
        // Successful local writes send small acknowledgements. Collapse
        // consecutive ones so a busy browser does not evict an earlier
        // snapshot or failure before Python has read it.
        if let Some(seq) = acknowledgement(&parsed)
            && let Some(last) = queued.last_mut()
            && let Ok(serde_json::Value::Object(previous)) = serde_json::from_str(last)
            && acknowledgement(&previous).is_some_and(|previous| previous <= seq)
        {
            *last = report;
            return false;
        }
        if queued.len() >= MAX_REPORTS_PER_SESSION {
            queued.remove(0);
        }
        queued.push(report);
        drop(reports);
        parsed
            .get("rerun")
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(false)
    }

    /// Adds a report as though the session's browser had sent it, for tests.
    pub fn report(&self, session_id: &str, report: String) {
        self.receive(&Arc::from(session_id), report);
    }

    /// What the session's browser reported since the last call, in order.
    pub fn take_reports(&self, session_id: &str) -> Vec<String> {
        lock(&self.reports).remove(session_id).unwrap_or_default()
    }

    /// Keeps `set_cookie`, a `Set-Cookie` value, for the session's browser
    /// to fetch at `/_blitnoi/cookies`; returns the token that fetches it.
    pub fn grant(&self, session_id: &str, set_cookie: String) -> String {
        let token = hex(&random::<16>());
        let now = Instant::now();
        let mut all = lock(&self.grants);
        let grants = all.entry(Arc::from(session_id)).or_default();
        grants.retain(|_, grant| grant.expires > now);
        if grants.len() >= MAX_GRANTS_PER_SESSION {
            let oldest = grants
                .iter()
                .min_by_key(|(_, grant)| grant.expires)
                .map(|(key, _)| key.clone());
            if let Some(oldest) = oldest {
                grants.remove(&oldest);
            }
        }
        grants.insert(
            token.clone(),
            Grant {
                set_cookie,
                #[expect(
                    clippy::arithmetic_side_effects,
                    reason = "a clock's now plus a minute is far from the end of its range"
                )]
                expires: now + GRANT_LIFETIME,
            },
        );
        drop(all);
        token
    }

    /// The `Set-Cookie` value `token` fetches for `session_id`, once.
    fn redeem(&self, session_id: &str, token: &str) -> Option<String> {
        let mut grants = lock(&self.grants);
        let session = grants.get_mut(session_id)?;
        let grant = session.remove(token)?;
        if session.is_empty() {
            grants.remove(session_id);
        }
        drop(grants);
        (grant.expires > Instant::now()).then_some(grant.set_cookie)
    }

    /// Forgets an ended session.
    pub(crate) fn forget(&self, session_id: &str) {
        lock(&self.reports).remove(session_id);
        if self.any_outgoing.load(Ordering::Acquire) {
            let mut outgoing = lock(&self.outgoing);
            outgoing.remove(session_id);
            if outgoing.is_empty() {
                self.any_outgoing.store(false, Ordering::Release);
            }
        }
        lock(&self.grants).remove(session_id);
    }

    /// The operations sent so far, and the failures browsers reported, by
    /// reason; `None` while no script used browser storage (FR-12).
    pub(crate) fn metrics(&self) -> Option<(u64, Vec<(String, u64)>)> {
        let operations = self.operations.load(Ordering::Relaxed);
        let mut failures: Vec<(String, u64)> = lock(&self.failures)
            .iter()
            .map(|(reason, count)| (reason.clone(), *count))
            .collect();
        if operations == 0 && failures.is_empty() {
            return None;
        }
        failures.sort();
        Some((operations, failures))
    }
}

fn random<const N: usize>() -> [u8; N] {
    let mut bytes = [0; N];
    #[expect(
        clippy::expect_used,
        reason = "a token needs random bytes; without a source the server cannot go on"
    )]
    getrandom::fill(&mut bytes).expect("the system has no source of random bytes");
    bytes
}

/// `POST /_blitnoi/cookies`: sets the cookie a run asked for, with the
/// `Set-Cookie` header only a response can give (FR-5). The body is the
/// session's ID and the token, as `<session id> <token>`. The request must
/// come from the page itself, with the XSRF token when XSRF protection is on,
/// for a session that exists (FR-10, AC-11).
pub(crate) async fn set_cookies(
    State(app): State<Arc<App>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if !same_origin(&headers) {
        return StatusCode::FORBIDDEN.into_response();
    }
    if app.xsrf_protection() && !xsrf::is_valid_request(&headers) {
        return StatusCode::FORBIDDEN.into_response();
    }
    let Some((session_id, token)) = std::str::from_utf8(&body)
        .ok()
        .and_then(|body| body.trim().split_once(' '))
    else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    if !app.is_active_session(session_id) {
        return StatusCode::FORBIDDEN.into_response();
    }
    let Some(set_cookie) = client_storage().redeem(session_id, token) else {
        return StatusCode::FORBIDDEN.into_response();
    };
    let Ok(set_cookie) = HeaderValue::from_str(&set_cookie) else {
        return StatusCode::INTERNAL_SERVER_ERROR.into_response();
    };
    (
        StatusCode::NO_CONTENT,
        [
            (SET_COOKIE, set_cookie),
            (CACHE_CONTROL, HeaderValue::from_static("no-store")),
        ],
    )
        .into_response()
}

/// Whether a request comes from a page of this server: its `Origin`, which
/// browsers send with every `POST`, names the host it went to, and the
/// browser does not call it cross-site.
fn same_origin(headers: &HeaderMap) -> bool {
    if headers
        .get("sec-fetch-site")
        .and_then(|value| value.to_str().ok())
        .is_some_and(|site| site != "same-origin")
    {
        return false;
    }
    let Some(origin) = headers.get(ORIGIN).and_then(|value| value.to_str().ok()) else {
        // A browser always sends it with a POST; its absence means no
        // browser page made the request.
        return false;
    };
    let Some((_, authority)) = origin.split_once("://") else {
        return false;
    };
    // The host the browser asked for; behind a proxy that rewrites `Host`,
    // the one the proxy forwards.
    [HOST.as_str(), "x-forwarded-host"]
        .iter()
        .filter_map(|name| headers.get(*name)?.to_str().ok())
        .flat_map(|hosts| hosts.split(','))
        .any(|host| authority.eq_ignore_ascii_case(host.trim()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_batch_goes_with_the_next_message_once() {
        let storage = ClientStorage::default();
        assert_eq!(storage.take_outgoing("a"), None);
        storage.send("a", r#"{"seq":1}"#.to_owned(), 2);
        storage.send("a", r#"{"seq":2}"#.to_owned(), 1);
        assert_eq!(storage.take_outgoing("b"), None);
        assert_eq!(
            storage.take_outgoing("a").as_deref(),
            Some(r#"[{"seq":1},{"seq":2}]"#)
        );
        assert_eq!(storage.take_outgoing("a"), None);
        assert_eq!(storage.metrics(), Some((3, Vec::new())));
    }

    #[test]
    fn reports_wait_for_the_next_run() {
        let storage = ClientStorage::default();
        let id: Arc<str> = Arc::from("a");
        assert!(!storage.receive(&id, r#"{"seq":0,"local":{}}"#.to_owned()));
        assert!(
            storage.receive(
                &id,
                r#"{"seq":1,"rerun":true,"failed":[{"reason":"quota"},{"reason":"<script>"}]}"#
                    .to_owned()
            )
        );
        // Not an object: dropped.
        assert!(!storage.receive(&id, "[]".to_owned()));
        assert_eq!(storage.take_reports("a").len(), 2);
        assert_eq!(storage.take_reports("a"), Vec::<String>::new());
        let (_, failures) = storage.metrics().unwrap();
        assert_eq!(
            failures,
            vec![("quota".to_owned(), 1), ("unknown".to_owned(), 1)]
        );
    }

    #[test]
    fn a_browser_cannot_pile_up_reports() {
        let storage = ClientStorage::default();
        for seq in 0..100 {
            storage.report("a", format!(r#"{{"seq":{seq}}}"#));
        }
        let reports = storage.take_reports("a");
        assert_eq!(reports.len(), MAX_REPORTS_PER_SESSION);
        assert_eq!(reports.last().unwrap(), r#"{"seq":99}"#);
    }

    #[test]
    fn acknowledgements_do_not_evict_a_pending_snapshot() {
        let storage = ClientStorage::default();
        let snapshot = r#"{"seq":0,"local":{},"failed":[{"reason":"quota"}]}"#;
        storage.report("a", snapshot.to_owned());
        for seq in 1..100 {
            storage.report(
                "a",
                format!(r#"{{"seq":{seq},"ack":true,"failed":[],"rerun":false}}"#),
            );
        }
        let reports = storage.take_reports("a");
        assert_eq!(reports.len(), 2);
        assert_eq!(reports[0], snapshot);
        assert!(reports[1].contains(r#""seq":99"#));
    }

    #[test]
    fn a_grant_serves_its_session_once() {
        let storage = ClientStorage::default();
        let token = storage.grant("a", "k=v; HttpOnly".to_owned());
        assert_eq!(storage.redeem("b", &token), None);
        assert_eq!(storage.redeem("a", "nope"), None);
        assert_eq!(
            storage.redeem("a", &token).as_deref(),
            Some("k=v; HttpOnly")
        );
        assert_eq!(storage.redeem("a", &token), None);
    }

    #[test]
    fn grants_are_bounded_per_session_and_expired_grants_are_rejected() {
        let storage = ClientStorage::default();
        let other = storage.grant("b", "other=value".to_owned());
        let oldest = storage.grant("a", "old=value".to_owned());
        // Force a distinct oldest time, even on a coarse system clock.
        lock(&storage.grants)
            .get_mut("a")
            .unwrap()
            .get_mut(&oldest)
            .unwrap()
            .expires = Instant::now() + Duration::from_secs(30);
        for _ in 0..MAX_GRANTS_PER_SESSION {
            storage.grant("a", "k=v".to_owned());
        }
        assert_eq!(
            lock(&storage.grants).get("a").unwrap().len(),
            MAX_GRANTS_PER_SESSION
        );
        assert_eq!(storage.redeem("a", &oldest), None);
        assert_eq!(storage.redeem("b", &other).as_deref(), Some("other=value"));
        assert!(!lock(&storage.grants).contains_key("b"));

        let expired = storage.grant("b", "expired=value".to_owned());
        lock(&storage.grants)
            .get_mut("b")
            .unwrap()
            .get_mut(&expired)
            .unwrap()
            .expires = Instant::now();
        assert_eq!(storage.redeem("b", &expired), None);
        assert!(!lock(&storage.grants).contains_key("b"));
    }

    #[test]
    fn an_ended_session_leaves_nothing() {
        let storage = ClientStorage::default();
        let token = storage.grant("a", "k=v".to_owned());
        storage.send("a", "{}".to_owned(), 1);
        storage.report("a", "{}".to_owned());
        storage.forget("a");
        assert_eq!(storage.redeem("a", &token), None);
        assert_eq!(storage.take_outgoing("a"), None);
        assert_eq!(storage.take_reports("a"), Vec::<String>::new());
    }

    #[test]
    fn host_config_says_nothing_until_needed() {
        let storage = ClientStorage::default();
        storage.configure("blitnoi_ls_x_".to_owned(), false);
        assert_eq!(storage.host_config(), None);
        storage.mark_used();
        assert_eq!(
            storage.host_config(),
            Some(serde_json::json!({"prefix": "blitnoi_ls_x_"}))
        );
    }

    fn headers(pairs: &[(&'static str, &str)]) -> HeaderMap {
        let mut headers = HeaderMap::new();
        for (name, value) in pairs {
            headers.insert(*name, HeaderValue::from_str(value).unwrap());
        }
        headers
    }

    #[test]
    fn only_the_page_itself_may_ask() {
        assert!(same_origin(&headers(&[
            ("host", "app.example:8501"),
            ("origin", "https://app.example:8501"),
            ("sec-fetch-site", "same-origin"),
        ])));
        assert!(same_origin(&headers(&[
            ("host", "app.example"),
            ("origin", "http://APP.example"),
        ])));
        assert!(same_origin(&headers(&[
            ("host", "127.0.0.1:8501"),
            ("x-forwarded-host", "app.example"),
            ("origin", "https://app.example"),
        ])));
        assert!(!same_origin(&headers(&[("host", "app.example")])));
        assert!(!same_origin(&headers(&[
            ("host", "app.example"),
            ("origin", "https://evil.example"),
        ])));
        assert!(!same_origin(&headers(&[
            ("host", "app.example"),
            ("origin", "https://app.example"),
            ("sec-fetch-site", "cross-site"),
        ])));
    }
}
