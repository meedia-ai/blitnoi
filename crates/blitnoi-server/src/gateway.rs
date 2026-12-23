// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The runtime behind a gateway, a Blitnoï extension
//! (`docs/specs/gateway_contract.md`, §3): the gateway signs, on every
//! request, who the viewer is, as a JSON Web Token over Ed25519, and the
//! server believes nothing else. The token is checked here, before the
//! router, without the interpreter: a refused request costs no turn, and an
//! accepted one gives the identity the runner would otherwise be asked for.

use std::collections::HashMap;
use std::fmt;
use std::net::IpAddr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use axum::extract::State;
use axum::http::{HeaderMap, HeaderName, StatusCode};
use axum::response::{IntoResponse as _, Response};
use base64::Engine as _;
use base64::engine::general_purpose::{STANDARD, URL_SAFE_NO_PAD};
use blake2::digest::consts::U16;
use blake2::{Blake2b, Digest as _};
use ring::signature::{ED25519, UnparsedPublicKey};
use serde_json::{Map, Value};

/// The longest token believed (FR-1).
pub(crate) const MAX_TOKEN_BYTES: usize = 8192;
/// How far clocks may differ, in seconds (FR-1).
const LEEWAY_SECONDS: f64 = 30.0;
/// The longest an assertion may live, in seconds (FR-1).
const MAX_LIFETIME_SECONDS: f64 = 300.0;
/// The tokens remembered at most: a gateway reuses each for minutes.
const MAX_REMEMBERED: usize = 4096;
/// How often each reason of refusal is logged at most, in seconds (FR-11).
const LOG_INTERVAL_SECONDS: u64 = 60;
/// The DER prefix of an Ed25519 `SubjectPublicKeyInfo` (RFC 8410): the
/// key's 32 bytes follow it.
const ED25519_SPKI_PREFIX: [u8; 12] = [
    0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00,
];
/// The routes that need no assertion, below the base (FR-6).
const EXEMPT_PATHS: [&str; 4] = [
    "/_stcore/health",
    "/_stcore/script-health-check",
    "/healthz",
    "/_stcore/metrics",
];
/// The prefix of the control endpoint (§4), which its token guards.
pub(crate) const CONTROL_PREFIX: &str = "/_blitnoi/control/";
/// The header that carries the assertion, unless configured otherwise.
pub(crate) const DEFAULT_HEADER: &str = "x-blitnoi-assertion";
/// The logger the refusals are written as (FR-11).
const LOGGER: &str = "blitnoi.gateway";

/// Why an assertion was refused (FR-11), the label of
/// `blitnoi_gateway_refusals_total`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refusal {
    Missing,
    Malformed,
    Signature,
    Issuer,
    Audience,
    Expired,
    NotYetValid,
}

impl Refusal {
    /// Every reason, in the order the metrics write them.
    pub const ALL: [Self; 7] = [
        Self::Missing,
        Self::Malformed,
        Self::Signature,
        Self::Issuer,
        Self::Audience,
        Self::Expired,
        Self::NotYetValid,
    ];

    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::Missing => "missing",
            Self::Malformed => "malformed",
            Self::Signature => "signature",
            Self::Issuer => "issuer",
            Self::Audience => "audience",
            Self::Expired => "expired",
            Self::NotYetValid => "not-yet-valid",
        }
    }

    const fn index(self) -> usize {
        match self {
            Self::Missing => 0,
            Self::Malformed => 1,
            Self::Signature => 2,
            Self::Issuer => 3,
            Self::Audience => 4,
            Self::Expired => 5,
            Self::NotYetValid => 6,
        }
    }
}

/// The options of `[blitnoi.gateway]` the server acts on.
#[derive(Clone, Default)]
pub struct GatewayConfig {
    /// The PEM `PUBLIC KEY` blocks of the gateway's keys, one or more.
    pub public_keys: String,
    pub issuer: String,
    pub audience: String,
    /// The header that carries the assertion.
    pub header: String,
    /// Whether a request without a valid assertion is refused (FR-6).
    pub required: bool,
    /// The bearer token of the control endpoint, if any (FR-13).
    pub control_token: Option<String>,
    /// Where the gate sends a viewer the gateway did not sign in (FR-7).
    pub login_url: Option<String>,
}

impl fmt::Debug for GatewayConfig {
    /// Everything but the control endpoint's bearer token.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("GatewayConfig")
            .field("public_keys", &self.public_keys)
            .field("issuer", &self.issuer)
            .field("audience", &self.audience)
            .field("header", &self.header)
            .field("required", &self.required)
            .field(
                "control_token",
                &self.control_token.as_ref().map(|_| "<hidden>"),
            )
            .field("login_url", &self.login_url)
            .finish()
    }
}

/// A viewer the gateway vouched for.
#[derive(Debug, PartialEq, Eq)]
pub struct Viewer {
    /// The identity, as the runner gives it: a JSON object, `{}` for an
    /// anonymous viewer (FR-3).
    pub user_info: String,
    /// `sub`, when the viewer signed in.
    pub sub: Option<String>,
    /// The viewer's address, as the gateway saw it.
    pub addr: Option<String>,
    /// When the assertion expires, in seconds since the epoch.
    pub expires: u64,
}

impl Viewer {
    /// Whether the gateway signed the viewer in.
    #[must_use]
    pub const fn signed_in(&self) -> bool {
        self.sub.is_some()
    }
}

/// The viewer of a request whose assertion the server verified, as a
/// request extension: what no header can forge.
#[derive(Clone, Debug)]
pub(crate) struct GatewayViewer(pub Arc<Viewer>);

/// The gateway's keys and claims, and what the server remembers of the
/// tokens it verified.
pub struct Gateway {
    keys: Vec<[u8; 32]>,
    issuer: String,
    audience: String,
    header: HeaderName,
    required: bool,
    control_token: Option<String>,
    login_url: Option<String>,
    verified: Mutex<HashMap<[u8; 16], Arc<Viewer>>>,
    refusals: [AtomicU64; 7],
    logged: Mutex<[Option<Instant>; 7]>,
}

impl fmt::Debug for Gateway {
    // The control token is a secret: it is never written.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Gateway")
            .field("keys", &self.keys.len())
            .field("issuer", &self.issuer)
            .field("audience", &self.audience)
            .field("header", &self.header)
            .field("required", &self.required)
            .field("control", &self.control_token.is_some())
            .finish_non_exhaustive()
    }
}

impl Gateway {
    /// The gateway of `config`.
    ///
    /// # Errors
    ///
    /// Why the configuration is wrong, which stops the server at startup.
    pub fn new(config: GatewayConfig) -> Result<Self, String> {
        // Without a key, the control endpoint alone (FR-13).
        let keys = if config.public_keys.trim().is_empty() {
            if config.required {
                return Err("blitnoi.gateway.required needs blitnoi.gateway.publicKey.".to_owned());
            }
            Vec::new()
        } else {
            parse_public_keys(&config.public_keys)?
        };
        if !keys.is_empty() && config.issuer.is_empty() {
            return Err("blitnoi.gateway.issuer is required with a public key.".to_owned());
        }
        if !keys.is_empty() && config.audience.is_empty() {
            return Err("blitnoi.gateway.audience is required with a public key.".to_owned());
        }
        let name = if config.header.is_empty() {
            DEFAULT_HEADER.to_owned()
        } else {
            config.header.to_ascii_lowercase()
        };
        let header = HeaderName::try_from(name).map_err(|error| {
            format!(
                "blitnoi.gateway.header is not a header name ({}): {error}",
                config.header
            )
        })?;
        if config.control_token.as_deref() == Some("") {
            return Err("blitnoi.gateway.controlToken is empty.".to_owned());
        }
        Ok(Self {
            keys,
            issuer: config.issuer,
            audience: config.audience,
            header,
            required: config.required,
            control_token: config.control_token,
            login_url: config.login_url.filter(|url| !url.is_empty()),
            verified: Mutex::default(),
            refusals: Default::default(),
            logged: Mutex::default(),
        })
    }

    /// Whether the gateway has keys, and requests their assertions: without
    /// one, the gateway is the control endpoint's token alone.
    #[must_use]
    pub const fn checks_identity(&self) -> bool {
        !self.keys.is_empty()
    }

    /// The header that carries the assertion, which the script never sees
    /// (FR-2).
    #[must_use]
    pub const fn header(&self) -> &HeaderName {
        &self.header
    }

    #[must_use]
    pub const fn required(&self) -> bool {
        self.required
    }

    #[must_use]
    pub fn control_token(&self) -> Option<&str> {
        self.control_token.as_deref()
    }

    #[must_use]
    pub fn login_url(&self) -> Option<&str> {
        self.login_url.as_deref()
    }

    /// The requests refused for `reason` so far.
    #[must_use]
    pub fn refusals(&self, reason: Refusal) -> u64 {
        self.refusals
            .get(reason.index())
            .map_or(0, |count| count.load(Ordering::Relaxed))
    }

    /// The viewer of a request: `None` without the header, the refusal for
    /// a header that does not hold a valid assertion. The header given
    /// twice is malformed: which of the two to believe is no one's to say.
    pub fn viewer_of(&self, headers: &HeaderMap) -> Option<Result<Arc<Viewer>, Refusal>> {
        if !self.checks_identity() {
            return None;
        }
        let mut values = headers.get_all(&self.header).iter();
        let value = values.next()?;
        if values.next().is_some() {
            return Some(Err(Refusal::Malformed));
        }
        Some(
            value
                .to_str()
                .map_err(|_invalid| Refusal::Malformed)
                .and_then(|token| self.verify(token)),
        )
    }

    /// The viewer an assertion names, once its signature and claims hold
    /// (FR-1). A token verified before is remembered until it expires: a
    /// static file costs a digest and a lookup.
    ///
    /// # Errors
    ///
    /// Why the assertion is refused.
    pub fn verify(&self, token: &str) -> Result<Arc<Viewer>, Refusal> {
        if token.len() > MAX_TOKEN_BYTES {
            return Err(Refusal::Malformed);
        }
        let now = now_seconds();
        let key: [u8; 16] = Blake2b::<U16>::digest(token.as_bytes()).into();
        let remembered = self
            .verified
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .get(&key)
            .cloned();
        if let Some(viewer) = remembered {
            if expired(viewer.expires, now) {
                self.verified
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner)
                    .remove(&key);
                return Err(Refusal::Expired);
            }
            return Ok(viewer);
        }
        let viewer = Arc::new(self.check(token, now)?);
        let mut verified = self.verified.lock().unwrap_or_else(PoisonError::into_inner);
        if verified.len() >= MAX_REMEMBERED {
            verified.retain(|_, kept| !expired(kept.expires, now));
            if verified.len() >= MAX_REMEMBERED {
                verified.clear();
            }
        }
        verified.insert(key, Arc::clone(&viewer));
        drop(verified);
        Ok(viewer)
    }

    /// Checks a token that was not remembered.
    fn check(&self, token: &str, now: f64) -> Result<Viewer, Refusal> {
        let mut parts = token.split('.');
        let (Some(header), Some(payload), Some(signature), None) =
            (parts.next(), parts.next(), parts.next(), parts.next())
        else {
            return Err(Refusal::Malformed);
        };
        let header: Value = decode_json(header)?;
        let header = header.as_object().ok_or(Refusal::Malformed)?;
        // EdDSA alone: `none`, HMAC and the rest are refused, whatever key
        // the token names. A critical extension is one the server does not
        // understand (RFC 7515, 4.1.11).
        if header.get("alg").and_then(Value::as_str) != Some("EdDSA") || header.contains_key("crit")
        {
            return Err(Refusal::Malformed);
        }
        let signature = URL_SAFE_NO_PAD
            .decode(signature)
            .map_err(|_invalid| Refusal::Malformed)?;
        let signed_len = token
            .len()
            .checked_sub(signature_text_len(token))
            .ok_or(Refusal::Malformed)?;
        let signed = token
            .as_bytes()
            .get(..signed_len)
            .ok_or(Refusal::Malformed)?;
        if !self.keys.iter().any(|key| {
            UnparsedPublicKey::new(&ED25519, key)
                .verify(signed, &signature)
                .is_ok()
        }) {
            return Err(Refusal::Signature);
        }
        let claims: Value = decode_json(payload)?;
        let claims = claims.as_object().ok_or(Refusal::Malformed)?;
        self.viewer_of_claims(claims, now)
    }

    /// The viewer of verified claims, once their types and times hold.
    fn viewer_of_claims(&self, claims: &Map<String, Value>, now: f64) -> Result<Viewer, Refusal> {
        let issuer = claims
            .get("iss")
            .map(|iss| iss.as_str().ok_or(Refusal::Malformed))
            .transpose()?
            .ok_or(Refusal::Malformed)?;
        let audience_matches = match claims.get("aud") {
            Some(Value::String(audience)) => audience == &self.audience,
            Some(Value::Array(audiences)) => {
                let mut matches = false;
                for audience in audiences {
                    let audience = audience.as_str().ok_or(Refusal::Malformed)?;
                    matches |= audience == self.audience;
                }
                matches
            }
            _ => return Err(Refusal::Malformed),
        };
        let issued_at = time_claim(claims, "iat")?;
        let expires_at = time_claim(claims, "exp")?;
        if expires_at < issued_at || expires_at - issued_at > MAX_LIFETIME_SECONDS {
            return Err(Refusal::Malformed);
        }
        let sub = optional_string(claims, "sub")?;
        if sub.is_some_and(str::is_empty) {
            return Err(Refusal::Malformed);
        }
        let mut identity = Map::new();
        if let Some(sub) = sub {
            identity.insert("is_logged_in".to_owned(), Value::Bool(true));
            identity.insert("provider".to_owned(), Value::from("gateway"));
            identity.insert("sub".to_owned(), Value::from(sub));
        }
        for key in ["preferred_username", "name", "email"] {
            let value = optional_string(claims, key)?;
            if let (Some(value), Some(_)) = (value, sub) {
                identity.insert(key.to_owned(), Value::from(value));
            }
        }
        let roles = roles_claim(claims)?;
        if let (Some(roles), Some(_)) = (roles, sub) {
            identity.insert(
                "roles".to_owned(),
                Value::Array(roles.into_iter().map(Value::from).collect()),
            );
        }
        let addr = optional_string(claims, "addr")?
            .map(|addr| {
                addr.parse::<IpAddr>()
                    .map(|addr| addr.to_string())
                    .map_err(|_invalid| Refusal::Malformed)
            })
            .transpose()?;
        // The claims are well formed: what they say is checked last, so that
        // the reason names what a gateway got wrong.
        if issuer != self.issuer {
            return Err(Refusal::Issuer);
        }
        if !audience_matches {
            return Err(Refusal::Audience);
        }
        if now > expires_at + LEEWAY_SECONDS {
            return Err(Refusal::Expired);
        }
        if issued_at > now + LEEWAY_SECONDS {
            return Err(Refusal::NotYetValid);
        }
        Ok(Viewer {
            user_info: Value::Object(identity).to_string(),
            sub: sub.map(str::to_owned),
            addr,
            expires: whole_seconds(expires_at),
        })
    }

    /// Counts and logs a refusal, at most once a minute per reason, with
    /// the path it was for; never the token (FR-11).
    pub fn note_refusal(&self, reason: Refusal, path: &str) {
        if let Some(count) = self.refusals.get(reason.index()) {
            count.fetch_add(1, Ordering::Relaxed);
        }
        let due = {
            let mut logged = self.logged.lock().unwrap_or_else(PoisonError::into_inner);
            match logged.get_mut(reason.index()) {
                Some(last)
                    if last.is_none_or(|last| last.elapsed().as_secs() >= LOG_INTERVAL_SECONDS) =>
                {
                    *last = Some(Instant::now());
                    true
                }
                _ => false,
            }
        };
        if due {
            crate::log::log_as(
                LOGGER,
                crate::log::Level::Warning,
                &format!(
                    "Refused a request without a valid gateway assertion ({}): {path}",
                    reason.name()
                ),
            );
        }
    }
}

/// The checks of `[blitnoi.gateway]` before the router, below the base:
/// a request with a valid assertion carries its viewer on, one with an
/// invalid one gets 401, and so does one without, when `required` (FR-5,
/// FR-6). The probes, the metrics and the control endpoint need none.
pub(crate) async fn check(
    State(checks): State<Arc<Checks>>,
    mut request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let path = crate::percent_decode(request.uri().path());
    // As the router matches it: an exemption written otherwise is none.
    if checks.is_exempt(request.uri().path()) {
        return next.run(request).await;
    }
    let gateway = &checks.gateway;
    match gateway.viewer_of(request.headers()) {
        Some(Ok(viewer)) => {
            request.extensions_mut().insert(GatewayViewer(viewer));
            next.run(request).await
        }
        Some(Err(reason)) => refuse(gateway, reason, &path),
        None if gateway.required => refuse(gateway, Refusal::Missing, &path),
        // Only with `required = false`, set on purpose: the cookie and the
        // trusted headers say who the viewer is, as without a gateway.
        None => next.run(request).await,
    }
}

/// The 401 of a refused request: one line, nothing of why.
fn refuse(gateway: &Gateway, reason: Refusal, path: &str) -> Response {
    gateway.note_refusal(reason, path);
    (StatusCode::UNAUTHORIZED, "Unauthorized").into_response()
}

/// The gateway, and the paths below the base that need no assertion.
pub(crate) struct Checks {
    pub(crate) gateway: Arc<Gateway>,
    exempt: Vec<String>,
    control: String,
}

impl Checks {
    pub(crate) fn new(gateway: Arc<Gateway>, base_url_path: &str) -> Self {
        let base = if base_url_path.is_empty() {
            String::new()
        } else {
            format!("/{base_url_path}")
        };
        Self {
            gateway,
            exempt: EXEMPT_PATHS
                .iter()
                .map(|path| format!("{base}{path}"))
                .collect(),
            control: format!("{base}{CONTROL_PREFIX}"),
        }
    }

    fn is_exempt(&self, path: &str) -> bool {
        self.exempt.iter().any(|exempt| path == exempt) || path.starts_with(&self.control)
    }
}

/// The keys of PEM `PUBLIC KEY` blocks: Ed25519 ones, each the 32 bytes
/// after a fixed DER prefix.
///
/// # Errors
///
/// Why the blocks are no Ed25519 keys, which stops the server at startup.
pub fn parse_public_keys(pem: &str) -> Result<Vec<[u8; 32]>, String> {
    const BEGIN: &str = "-----BEGIN PUBLIC KEY-----";
    const END: &str = "-----END PUBLIC KEY-----";
    let mut keys = Vec::new();
    let mut rest = pem;
    while let Some(start) = rest.find(BEGIN) {
        let body = start
            .checked_add(BEGIN.len())
            .and_then(|from| rest.get(from..))
            .ok_or("blitnoi.gateway.publicKey has a block without its end.")?;
        let end = body
            .find(END)
            .ok_or("blitnoi.gateway.publicKey has a block without its end.")?;
        let text: String = body
            .get(..end)
            .unwrap_or_default()
            .chars()
            .filter(|c| !c.is_ascii_whitespace())
            .collect();
        let der = STANDARD.decode(text).map_err(|error| {
            format!("blitnoi.gateway.publicKey has a block that is not base64: {error}")
        })?;
        let key = der
            .strip_prefix(&ED25519_SPKI_PREFIX)
            .and_then(|key| <[u8; 32]>::try_from(key).ok())
            .ok_or("blitnoi.gateway.publicKey has a key that is not an Ed25519 public key.")?;
        keys.push(key);
        rest = end
            .checked_add(END.len())
            .and_then(|from| body.get(from..))
            .unwrap_or_default();
    }
    if keys.is_empty() {
        return Err(
            "blitnoi.gateway.publicKey holds no PEM PUBLIC KEY block of an Ed25519 key.".to_owned(),
        );
    }
    Ok(keys)
}

/// The JSON object a part of the token encodes.
fn decode_json(part: &str) -> Result<Value, Refusal> {
    let bytes = URL_SAFE_NO_PAD
        .decode(part)
        .map_err(|_invalid| Refusal::Malformed)?;
    serde_json::from_slice(&bytes).map_err(|_invalid| Refusal::Malformed)
}

/// The length of the signature's text, after the last dot.
fn signature_text_len(token: &str) -> usize {
    token
        .rsplit('.')
        .next()
        .map_or(0, |signature| signature.len().saturating_add(1))
}

/// A time claim, a finite number of seconds.
fn time_claim(claims: &Map<String, Value>, name: &str) -> Result<f64, Refusal> {
    claims
        .get(name)
        .and_then(Value::as_f64)
        .filter(|seconds| seconds.is_finite())
        .ok_or(Refusal::Malformed)
}

/// A claim that is a string when it is there.
fn optional_string<'a>(
    claims: &'a Map<String, Value>,
    name: &str,
) -> Result<Option<&'a str>, Refusal> {
    claims
        .get(name)
        .map(|value| value.as_str().ok_or(Refusal::Malformed))
        .transpose()
}

/// The roles, sorted and once each, when the claim is there; a role that
/// is not one makes the token malformed (FR-1).
fn roles_claim(claims: &Map<String, Value>) -> Result<Option<Vec<String>>, Refusal> {
    let Some(roles) = claims.get("roles") else {
        return Ok(None);
    };
    let roles = roles.as_array().ok_or(Refusal::Malformed)?;
    let mut checked = Vec::with_capacity(roles.len());
    for role in roles {
        let role = role.as_str().ok_or(Refusal::Malformed)?;
        if !is_role(role) {
            return Err(Refusal::Malformed);
        }
        checked.push(role.to_owned());
    }
    checked.sort();
    checked.dedup();
    Ok(Some(checked))
}

/// A role of 8518: 1 to 64 characters among letters, digits, `-`, `_`, `.`
/// and `:`.
fn is_role(role: &str) -> bool {
    (1..=64).contains(&role.len())
        && role
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b':'))
}

fn now_seconds() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

#[expect(
    clippy::as_conversions,
    reason = "u64 seconds since the epoch fit an f64 exactly for millions of years"
)]
#[expect(clippy::cast_precision_loss, reason = "see above")]
fn expired(expires: u64, now: f64) -> bool {
    now > expires as f64 + LEEWAY_SECONDS
}

/// The whole seconds of a time, rounded down; 0 for one before the epoch.
#[expect(
    clippy::as_conversions,
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    reason = "a saturating cast is the meaning"
)]
const fn whole_seconds(seconds: f64) -> u64 {
    seconds as u64
}

#[cfg(test)]
mod tests {
    use super::*;
    use ring::rand::SystemRandom;
    use ring::signature::{Ed25519KeyPair, KeyPair as _};

    /// A key pair, and the gateway that trusts it.
    fn key_pair() -> (Ed25519KeyPair, String) {
        let document = Ed25519KeyPair::generate_pkcs8(&SystemRandom::new()).unwrap();
        let pair = Ed25519KeyPair::from_pkcs8(document.as_ref()).unwrap();
        let mut der = ED25519_SPKI_PREFIX.to_vec();
        der.extend_from_slice(pair.public_key().as_ref());
        let pem = format!(
            "-----BEGIN PUBLIC KEY-----\n{}\n-----END PUBLIC KEY-----\n",
            STANDARD.encode(der)
        );
        (pair, pem)
    }

    fn gateway(pem: &str) -> Gateway {
        Gateway::new(GatewayConfig {
            public_keys: pem.to_owned(),
            issuer: "https://gateway.example".to_owned(),
            audience: "sales".to_owned(),
            header: "X-Blitnoi-Assertion".to_owned(),
            required: true,
            control_token: None,
            login_url: None,
        })
        .unwrap()
    }

    fn sign(pair: &Ed25519KeyPair, header: &Value, claims: &Value) -> String {
        let signed = format!(
            "{}.{}",
            URL_SAFE_NO_PAD.encode(header.to_string()),
            URL_SAFE_NO_PAD.encode(claims.to_string())
        );
        let signature = pair.sign(signed.as_bytes());
        format!("{signed}.{}", URL_SAFE_NO_PAD.encode(signature.as_ref()))
    }

    fn claims(now: f64) -> Value {
        serde_json::json!({
            "iss": "https://gateway.example",
            "aud": "sales",
            "iat": now.floor(),
            "exp": now.floor() + 120.0,
            "sub": "alice",
            "preferred_username": "alice",
            "name": "Alice",
            "email": "alice@example.org",
            "roles": ["sales", "admin", "sales"],
            "addr": "10.0.4.17",
        })
    }

    fn eddsa() -> Value {
        serde_json::json!({"alg": "EdDSA", "typ": "JWT"})
    }

    #[test]
    fn an_exempt_path_written_otherwise_needs_an_assertion() {
        let (_, pem) = key_pair();
        let checks = Checks::new(Arc::new(gateway(&pem)), "");
        assert!(checks.is_exempt("/_stcore/health"));
        assert!(!checks.is_exempt("/_stcore/%68ealth"));
        assert!(!checks.is_exempt("/%5Fblitnoi/control/status"));
    }

    #[test]
    fn a_valid_assertion_names_its_viewer() {
        let (pair, pem) = key_pair();
        let gateway = gateway(&pem);
        let token = sign(&pair, &eddsa(), &claims(now_seconds()));
        let viewer = gateway.verify(&token).unwrap();
        let identity: Value = serde_json::from_str(&viewer.user_info).unwrap();
        assert_eq!(
            identity,
            serde_json::json!({
                "is_logged_in": true,
                "provider": "gateway",
                "sub": "alice",
                "preferred_username": "alice",
                "name": "Alice",
                "email": "alice@example.org",
                "roles": ["admin", "sales"],
            }),
            "the identity of FR-3, roles sorted once each"
        );
        assert_eq!(viewer.addr.as_deref(), Some("10.0.4.17"), "addr is kept");
        assert!(viewer.signed_in(), "a sub signs in");
        // Remembered: the same token is the same viewer.
        assert!(
            Arc::ptr_eq(&viewer, &gateway.verify(&token).unwrap()),
            "remembered"
        );
    }

    #[test]
    fn an_assertion_without_sub_is_anonymous() {
        let (pair, pem) = key_pair();
        let mut anonymous = claims(now_seconds());
        anonymous.as_object_mut().unwrap().remove("sub");
        let viewer = gateway(&pem)
            .verify(&sign(&pair, &eddsa(), &anonymous))
            .unwrap();
        assert_eq!(viewer.user_info, "{}", "nothing of an anonymous viewer");
        assert!(!viewer.signed_in(), "no sub, no sign-in");
        assert_eq!(viewer.addr.as_deref(), Some("10.0.4.17"), "addr still");
    }

    #[test]
    #[expect(clippy::too_many_lines, reason = "one case per failure, in a table")]
    fn each_failure_has_its_reason() {
        let (pair, pem) = key_pair();
        let (other, _) = key_pair();
        let gateway = gateway(&pem);
        let now = now_seconds();
        let with = |edit: &dyn Fn(&mut Map<String, Value>)| {
            let mut claims = claims(now);
            edit(claims.as_object_mut().unwrap());
            sign(&pair, &eddsa(), &claims)
        };
        let cases: Vec<(String, Option<Refusal>)> = vec![
            (
                sign(&other, &eddsa(), &claims(now)),
                Some(Refusal::Signature),
            ),
            (
                sign(&pair, &serde_json::json!({"alg": "HS256"}), &claims(now)),
                Some(Refusal::Malformed),
            ),
            (
                sign(&pair, &serde_json::json!({"alg": "none"}), &claims(now)),
                Some(Refusal::Malformed),
            ),
            (
                sign(
                    &pair,
                    &serde_json::json!({"alg": "EdDSA", "crit": ["exp"]}),
                    &claims(now),
                ),
                Some(Refusal::Malformed),
            ),
            (
                with(&|c| {
                    c.insert("iss".into(), "https://elsewhere".into());
                }),
                Some(Refusal::Issuer),
            ),
            (
                with(&|c| {
                    c.insert("aud".into(), "stock".into());
                }),
                Some(Refusal::Audience),
            ),
            (
                with(&|c| {
                    c.insert("aud".into(), serde_json::json!(["stock", "sales"]));
                }),
                // An audience among others is accepted.
                None,
            ),
            (
                with(&|c| {
                    c.insert("iat".into(), (now - 400.0).into());
                    c.insert("exp".into(), (now - 300.0).into());
                }),
                Some(Refusal::Expired),
            ),
            (
                with(&|c| {
                    c.insert("iat".into(), (now + 120.0).into());
                    c.insert("exp".into(), (now + 240.0).into());
                }),
                Some(Refusal::NotYetValid),
            ),
            (
                with(&|c| {
                    c.insert("exp".into(), (now + 600.0).into());
                }),
                Some(Refusal::Malformed),
            ),
            (
                with(&|c| {
                    c.insert("roles".into(), serde_json::json!(["a b"]));
                }),
                Some(Refusal::Malformed),
            ),
            (
                with(&|c| {
                    c.insert("sub".into(), serde_json::json!(7));
                }),
                Some(Refusal::Malformed),
            ),
            (
                with(&|c| {
                    c.insert("sub".into(), "".into());
                }),
                Some(Refusal::Malformed),
            ),
            (
                with(&|c| {
                    c.insert("addr".into(), "somewhere".into());
                }),
                Some(Refusal::Malformed),
            ),
            (
                with(&|c| {
                    c.remove("iat");
                }),
                Some(Refusal::Malformed),
            ),
            ("a.b".to_owned(), Some(Refusal::Malformed)),
            ("a.b.c.d".to_owned(), Some(Refusal::Malformed)),
            ("x".repeat(MAX_TOKEN_BYTES + 1), Some(Refusal::Malformed)),
        ];
        for (token, reason) in cases {
            assert_eq!(gateway.verify(&token).err(), reason, "{reason:?}");
        }
        // Within the leeway, a token that just expired still holds.
        let late = with(&|c| {
            c.insert("iat".into(), (now - 130.0).into());
            c.insert("exp".into(), (now - 10.0).into());
        });
        assert!(gateway.verify(&late).is_ok(), "30 seconds of leeway");
    }

    #[test]
    fn a_rotation_takes_both_keys() {
        let (old, old_pem) = key_pair();
        let (new, new_pem) = key_pair();
        let gateway = gateway(&format!("{old_pem}\n{new_pem}"));
        for pair in [&old, &new] {
            assert!(
                gateway
                    .verify(&sign(pair, &eddsa(), &claims(now_seconds())))
                    .is_ok(),
                "either key"
            );
        }
    }

    #[test]
    fn keys_that_are_not_ed25519_are_refused() {
        assert!(parse_public_keys("").is_err(), "no block");
        assert!(
            parse_public_keys("-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----")
                .is_err(),
            "not an Ed25519 key"
        );
        assert!(
            parse_public_keys("-----BEGIN PUBLIC KEY-----\nAAAA").is_err(),
            "no end"
        );
    }

    #[test]
    fn a_gateway_without_keys_is_its_control_token_alone() {
        let config = |required: bool| GatewayConfig {
            required,
            control_token: Some("secret".to_owned()),
            ..GatewayConfig::default()
        };
        let control = Gateway::new(config(false)).unwrap();
        assert!(!control.checks_identity(), "no identity to check");
        let mut headers = HeaderMap::new();
        headers.insert("x-blitnoi-assertion", "a.b.c".parse().unwrap());
        assert!(
            control.viewer_of(&headers).is_none(),
            "the header means nothing"
        );
        assert!(Gateway::new(config(true)).is_err(), "required needs a key");
    }

    #[test]
    fn two_headers_are_malformed() {
        let (pair, pem) = key_pair();
        let gateway = gateway(&pem);
        let token = sign(&pair, &eddsa(), &claims(now_seconds()));
        let mut headers = HeaderMap::new();
        assert!(gateway.viewer_of(&headers).is_none(), "no header");
        headers.append("x-blitnoi-assertion", token.parse().unwrap());
        assert!(matches!(gateway.viewer_of(&headers), Some(Ok(_))), "one");
        headers.append("x-blitnoi-assertion", token.parse().unwrap());
        assert_eq!(
            gateway.viewer_of(&headers).map(Result::err),
            Some(Some(Refusal::Malformed)),
            "two"
        );
    }

    #[test]
    fn refusals_are_counted() {
        let (_, pem) = key_pair();
        let gateway = gateway(&pem);
        gateway.note_refusal(Refusal::Signature, "/");
        gateway.note_refusal(Refusal::Signature, "/");
        assert_eq!(gateway.refusals(Refusal::Signature), 2, "counted");
        assert_eq!(gateway.refusals(Refusal::Missing), 0, "by reason");
    }
}
