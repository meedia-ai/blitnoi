// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Browser storage, a Blitnoï extension (`docs/specs/speci_issue_5105.md`):
//! what `blitnoi._client_storage` hands the server, and takes from it.

use blitnoi_server::client_storage;
use pyo3::prelude::*;

/// Sets the prefix of the app's keys in local storage, and whether browsers
/// always send their snapshot as they connect (`blitnoi.clientstorage.preload`).
#[pyfunction]
fn client_storage_configure(prefix: String, preload: bool) {
    client_storage().configure(prefix, preload);
}

/// Records that a run used local storage: browsers send their snapshot as
/// they connect from now on (FR-4).
#[pyfunction]
fn client_storage_mark_used() {
    client_storage().mark_used();
}

/// Queues a batch of `operations` operations, as JSON, for the session's
/// next message.
#[pyfunction]
fn client_storage_send(session_id: &str, batch: String, operations: u64) {
    client_storage().send(session_id, batch, operations);
}

/// What the session's browser reported since the last call, in order, as
/// JSON objects.
#[pyfunction]
fn client_storage_take_reports(session_id: &str) -> Vec<String> {
    client_storage().take_reports(session_id)
}

/// Keeps a `Set-Cookie` value for the session's browser to fetch at
/// `/_blitnoi/cookies`; returns the token that fetches it.
#[pyfunction]
fn client_storage_grant(session_id: &str, set_cookie: String) -> String {
    client_storage().grant(session_id, set_cookie)
}

/// Adds a report as though the session's browser had sent it, for tests.
#[pyfunction]
fn client_storage_report(session_id: &str, report: String) {
    client_storage().report(session_id, report);
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(client_storage_configure, m)?)?;
    m.add_function(wrap_pyfunction!(client_storage_mark_used, m)?)?;
    m.add_function(wrap_pyfunction!(client_storage_send, m)?)?;
    m.add_function(wrap_pyfunction!(client_storage_take_reports, m)?)?;
    m.add_function(wrap_pyfunction!(client_storage_grant, m)?)?;
    m.add_function(wrap_pyfunction!(client_storage_report, m)?)
}
