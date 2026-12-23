// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The sessions of Streamlit 1.67's agent API, which `blitnoi._agent` drives:
//! sessions without a browser, whose runs the API's requests ask for.

use std::sync::Arc;

use blitnoi_server::{
    AgentCancel, AgentWait, agent_session_close, agent_session_exists, agent_session_messages,
    agent_session_rerun, agent_session_settled, agent_session_start, agent_session_wait,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::seconds;

/// Whether the client of an agent request went away, which its waits look at.
#[pyclass(module = "blitnoi._blitnoi", frozen)]
pub(crate) struct AgentRequestCancel(pub(crate) Arc<AgentCancel>);

#[pymethods]
impl AgentRequestCancel {
    /// Whether the client went away.
    fn is_set(&self) -> bool {
        self.0.is_set()
    }
}

/// Starts a session of the agent API whose viewer is `user_info`, a JSON
/// object; returns its ID, or None when no server runs.
#[pyfunction]
fn agent_start(user_info: String) -> Option<String> {
    agent_session_start(user_info)
}

/// Reruns a session as a browser asks for it: `client_state` is an encoded
/// `ClientState`, `headers` the request's, which its runs see as
/// `st.context.headers`; False for a session that is gone.
#[pyfunction]
fn agent_rerun(
    py: Python<'_>,
    session_id: &str,
    client_state: &[u8],
    headers: Vec<(String, String)>,
    user_info: String,
) -> PyResult<bool> {
    py.detach(|| agent_session_rerun(session_id, client_state, headers, user_info))
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Waits at most `timeout` seconds until a session has settled: "settled",
/// "timeout", or "cancelled" once the request's client went away.
#[pyfunction]
#[pyo3(signature = (session_id, timeout, cancel=None))]
fn agent_wait(
    py: Python<'_>,
    session_id: &str,
    timeout: f64,
    cancel: Option<PyRef<'_, AgentRequestCancel>>,
) -> &'static str {
    let cancel = cancel.map(|cancel| Arc::clone(&cancel.0));
    let outcome = py.detach(|| agent_session_wait(session_id, seconds(timeout), cancel.as_deref()));
    match outcome {
        AgentWait::Settled => "settled",
        AgentWait::TimedOut => "timeout",
        AgentWait::Cancelled => "cancelled",
    }
}

/// Whether a session has settled.
#[pyfunction]
fn agent_settled(session_id: &str) -> bool {
    agent_session_settled(session_id)
}

/// Whether a session still runs.
#[pyfunction]
fn agent_exists(session_id: &str) -> bool {
    agent_session_exists(session_id)
}

/// The encoded `ForwardMsg`s a session sent since the last call.
#[pyfunction]
fn agent_messages<'py>(py: Python<'py>, session_id: &str) -> Vec<Bound<'py, PyBytes>> {
    agent_session_messages(session_id)
        .iter()
        .map(|message| PyBytes::new(py, message))
        .collect()
}

/// Ends a session: its run stops, and the runner forgets it.
#[pyfunction]
fn agent_close(py: Python<'_>, session_id: &str) {
    py.detach(|| agent_session_close(session_id));
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<AgentRequestCancel>()?;
    m.add_function(wrap_pyfunction!(agent_start, m)?)?;
    m.add_function(wrap_pyfunction!(agent_rerun, m)?)?;
    m.add_function(wrap_pyfunction!(agent_wait, m)?)?;
    m.add_function(wrap_pyfunction!(agent_settled, m)?)?;
    m.add_function(wrap_pyfunction!(agent_exists, m)?)?;
    m.add_function(wrap_pyfunction!(agent_messages, m)?)?;
    m.add_function(wrap_pyfunction!(agent_close, m)?)
}
