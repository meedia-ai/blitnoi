// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The gateway of `[blitnoi.gateway]` (`docs/specs/gateway_contract.md`):
//! configured once by `blitnoi run`, shared by the server and by the front
//! of an `st.App`, which checks the requests of its own routes (FR-10).

use std::sync::{Arc, Mutex, PoisonError};

use blitnoi_server::{Gateway, GatewayConfig};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// The gateway the process trusts, once configured.
static GATEWAY: Mutex<Option<Arc<Gateway>>> = Mutex::new(None);

/// The gateway the server checks assertions with, if configured.
pub(crate) fn configured() -> Option<Arc<Gateway>> {
    GATEWAY
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .clone()
}

/// Configures the gateway from the options of `[blitnoi.gateway]`, the
/// keys as PEM text; a wrong configuration raises `ValueError`, which
/// stops the server. `None` for the keys forgets the gateway.
#[pyfunction]
#[pyo3(signature = (
    public_keys, *, issuer = String::new(), audience = String::new(),
    header = "X-Blitnoi-Assertion".to_owned(), required = true, control_token = None,
    login_url = None
))]
pub(crate) fn gateway_configure(
    public_keys: Option<String>,
    issuer: String,
    audience: String,
    header: String,
    required: bool,
    control_token: Option<String>,
    login_url: Option<String>,
) -> PyResult<()> {
    let gateway = public_keys
        .map(|public_keys| {
            Gateway::new(GatewayConfig {
                public_keys,
                issuer,
                audience,
                header,
                required,
                control_token,
                login_url,
            })
            .map(Arc::new)
            .map_err(PyValueError::new_err)
        })
        .transpose()?;
    *GATEWAY.lock().unwrap_or_else(PoisonError::into_inner) = gateway;
    Ok(())
}

/// The viewer an assertion names, as `(user_info, addr)`: the identity as
/// a JSON object, `{}` for an anonymous viewer, and the address the gateway
/// saw. Raises `ValueError` with the reason of a refusal, which it counts
/// and logs as the server does (FR-11); `LookupError` without a gateway.
#[pyfunction]
#[pyo3(signature = (token, path = "/"))]
pub(crate) fn gateway_verify(token: &str, path: &str) -> PyResult<(String, Option<String>)> {
    let gateway =
        configured().ok_or_else(|| pyo3::exceptions::PyLookupError::new_err("no gateway"))?;
    gateway
        .verify(token)
        .map(|viewer| (viewer.user_info.clone(), viewer.addr.clone()))
        .map_err(|reason| {
            gateway.note_refusal(reason, path);
            PyValueError::new_err(reason.name())
        })
}

/// Counts and logs a request the front of an `st.App` refused for the
/// lack of an assertion (FR-10, FR-11).
#[pyfunction]
pub(crate) fn gateway_refuse_missing(path: &str) {
    if let Some(gateway) = configured() {
        gateway.note_refusal(blitnoi_server::Refusal::Missing, path);
    }
}

/// Writes the ready file once the server listens (FR-12).
#[pyfunction]
pub(crate) fn write_ready_file(path: &str, contents: &str) -> PyResult<()> {
    blitnoi_server::write_ready_file(std::path::Path::new(path), contents)
        .map_err(|error| pyo3::exceptions::PyOSError::new_err(format!("{path}: {error}")))
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(gateway_configure, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_verify, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_refuse_missing, m)?)?;
    m.add_function(wrap_pyfunction!(write_ready_file, m)?)?;
    Ok(())
}
