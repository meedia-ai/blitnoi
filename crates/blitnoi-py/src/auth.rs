// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Signing in with managed passwords and a directory, a Blitnoï extension
//! (`docs/specs/speci_issue_8518.md`): what `blitnoi._auth_local` and
//! `blitnoi._auth_directory` ask of Rust. Hashing and the directory client
//! run without the interpreter lock.

use std::collections::HashMap;
use std::sync::OnceLock;

use blitnoi_auth::ldap::{self, Outcome, Trace};
use blitnoi_auth::password::{self, HashParams, Limiter, Verdict};
use pyo3::exceptions::{PyTimeoutError, PyValueError};
use pyo3::prelude::*;

use crate::seconds;

/// The hashes that run at once, `blitnoi.users.maxConcurrentHashes` at most.
fn limiter() -> &'static Limiter {
    static LIMITER: OnceLock<Limiter> = OnceLock::new();
    LIMITER.get_or_init(|| Limiter::new(4))
}

fn to_python(error: password::Error) -> PyErr {
    match error {
        password::Error::Busy => PyTimeoutError::new_err("too many password hashes at once"),
        password::Error::Params => PyValueError::new_err("invalid Argon2id parameters"),
    }
}

/// Sets how many password hashes run at once.
#[pyfunction]
fn auth_set_max_hashes(max: usize) {
    limiter().set_max(max);
}

/// The password hashes that wait for their turn.
pub(crate) fn hash_waiting() -> u64 {
    u64::try_from(limiter().waiting()).unwrap_or(u64::MAX)
}

/// The password hashes that wait for their turn.
#[pyfunction]
fn auth_hash_waiting() -> u64 {
    hash_waiting()
}

/// The Argon2id PHC string of `password`. Raises `TimeoutError` when no
/// place among the running hashes came within `wait` seconds.
#[pyfunction]
fn auth_hash_password(
    py: Python<'_>,
    password: &str,
    memory_kib: u32,
    time: u32,
    wait: f64,
) -> PyResult<String> {
    let params = HashParams { memory_kib, time };
    py.detach(|| {
        let _permit = limiter().acquire(seconds(wait))?;
        password::hash(password.as_bytes(), params)
    })
    .map_err(to_python)
}

/// Checks `password` against `stored`, an Argon2id PHC string or a bcrypt
/// hash: whether it matches, and whether the hash is to be remade with the
/// parameters given. Raises `TimeoutError` as `auth_hash_password`.
#[pyfunction]
fn auth_verify_password(
    py: Python<'_>,
    password: &str,
    stored: &str,
    memory_kib: u32,
    time: u32,
    wait: f64,
) -> PyResult<(bool, bool)> {
    let params = HashParams { memory_kib, time };
    let verdict = py
        .detach(|| {
            let _permit = limiter().acquire(seconds(wait))?;
            Ok(password::verify(password.as_bytes(), stored, params))
        })
        .map_err(to_python)?;
    Ok(match verdict {
        Verdict::Match { rehash } => (true, rehash),
        Verdict::Mismatch | Verdict::Invalid => (false, false),
    })
}

/// The `[blitnoi.ldap]` options, as the keys of a dict.
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct LdapConfigArgs {
    urls: Vec<String>,
    start_tls: bool,
    allow_plaintext: bool,
    ca_file: Option<String>,
    timeout: f64,
    bind_dn: String,
    bind_password: String,
    user_base: String,
    user_filter: String,
    user_dn_template: String,
    attributes: Vec<(String, String)>,
    group_base: String,
    group_filter: String,
    nested_groups: bool,
}

impl From<LdapConfigArgs> for ldap::Config {
    fn from(args: LdapConfigArgs) -> Self {
        Self {
            urls: args.urls,
            start_tls: args.start_tls,
            allow_plaintext: args.allow_plaintext,
            ca_file: args.ca_file.filter(|path| !path.is_empty()),
            timeout: seconds(args.timeout.max(0.1)),
            bind_dn: args.bind_dn,
            bind_password: args.bind_password,
            user_base: args.user_base,
            user_filter: args.user_filter,
            user_dn_template: args.user_dn_template,
            attributes: args.attributes,
            group_base: args.group_base,
            group_filter: args.group_filter,
            nested_groups: args.nested_groups,
        }
    }
}

/// An entry, as `(dn, attributes, groups)`.
type EntryTuple = (String, HashMap<String, String>, Vec<String>);
/// What the directory answered: "accepted" with the entry, "refused" or
/// "unavailable" with why, and the steps taken, as `(ok, text)`.
type Answer = (String, Option<EntryTuple>, String, Vec<(bool, String)>);

fn answer(result: Result<Outcome, ldap::Unavailable>, trace: Trace) -> Answer {
    let steps = trace
        .0
        .into_iter()
        .map(|step| (step.ok, step.text))
        .collect();
    match result {
        Ok(Outcome::Accepted(entry)) => (
            "accepted".to_owned(),
            Some((entry.dn, entry.attributes, entry.groups)),
            String::new(),
            steps,
        ),
        Ok(Outcome::Refused(why)) => ("refused".to_owned(), None, why.to_owned(), steps),
        Err(ldap::Unavailable(why)) => ("unavailable".to_owned(), None, why, steps),
    }
}

/// Finds `username` in the directory and checks `password` by binding as
/// them (FR-15).
#[pyfunction]
fn ldap_authenticate(
    py: Python<'_>,
    config: LdapConfigArgs,
    username: &str,
    password: &str,
) -> Answer {
    let config = ldap::Config::from(config);
    py.detach(|| {
        let mut trace = Trace::default();
        let result = ldap::authenticate(&config, username, password, &mut trace);
        answer(result, trace)
    })
}

/// Looks `username` up again with the service account (FR-17).
#[pyfunction]
fn ldap_lookup(py: Python<'_>, config: LdapConfigArgs, username: &str) -> Answer {
    let config = ldap::Config::from(config);
    py.detach(|| {
        let mut trace = Trace::default();
        let result = ldap::lookup(&config, username, &mut trace);
        answer(result, trace)
    })
}

/// Connects, and binds the service account when there is one: why the
/// directory cannot be asked, or nothing, and the steps taken.
#[pyfunction]
fn ldap_probe(py: Python<'_>, config: LdapConfigArgs) -> (String, Vec<(bool, String)>) {
    let config = ldap::Config::from(config);
    py.detach(|| {
        let mut trace = Trace::default();
        let problem = ldap::probe(&config, &mut trace)
            .err()
            .map(|ldap::Unavailable(why)| why)
            .unwrap_or_default();
        let steps = trace
            .0
            .into_iter()
            .map(|step| (step.ok, step.text))
            .collect();
        (problem, steps)
    })
}

/// The sessions a browser is connected to, as `(session_id, user_info)`,
/// the second a JSON object.
#[pyfunction]
fn auth_viewer_sessions() -> Vec<(String, String)> {
    blitnoi_server::viewer_sessions()
}

/// Gives a session's viewer a new identity, and one rerun (FR-20).
#[pyfunction]
fn auth_set_viewer(session_id: &str, user_info: String) -> bool {
    blitnoi_server::set_viewer(session_id, user_info)
}

/// Closes a session whose sign-in ended, and sends its browser to `url`.
#[pyfunction]
fn auth_close_session(session_id: &str, url: String) -> bool {
    blitnoi_server::close_session(session_id, url)
}

/// Forgets what the gate remembers of the cookies it saw.
#[pyfunction]
fn auth_forget_identities() {
    blitnoi_server::forget_identities();
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(auth_set_max_hashes, m)?)?;
    m.add_function(wrap_pyfunction!(auth_hash_waiting, m)?)?;
    m.add_function(wrap_pyfunction!(auth_hash_password, m)?)?;
    m.add_function(wrap_pyfunction!(auth_verify_password, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_authenticate, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_probe, m)?)?;
    m.add_function(wrap_pyfunction!(auth_viewer_sessions, m)?)?;
    m.add_function(wrap_pyfunction!(auth_set_viewer, m)?)?;
    m.add_function(wrap_pyfunction!(auth_close_session, m)?)?;
    m.add_function(wrap_pyfunction!(auth_forget_identities, m)?)
}
