// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! WebAssembly and host bindings for the worker-local session peer.
use blitnoi_delta::{LocalSession, default_limits, wire};
use blitnoi_proto::{Delta, ForwardMsg, ForwardMsgMetadata, forward_msg};
use prost::Message as _;
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

fn error(value: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(value.to_string())
}

#[pyclass(module = "blitnoi._blitnoi")]
pub(crate) struct BrowserProtocol(LocalSession);

#[pymethods]
impl BrowserProtocol {
    #[new]
    fn new(session_id: String) -> PyResult<Self> {
        LocalSession::new(session_id, default_limits())
            .map(Self)
            .map_err(error)
    }

    fn receive(&mut self, data: &[u8], now: u64) -> PyResult<()> {
        if u64::try_from(data.len()).unwrap_or(u64::MAX) > default_limits().pending_command_bytes {
            return Err(error("resource_exhausted"));
        }
        let frame = wire::ClientFrame::decode(data).map_err(error)?;
        self.0.receive(frame, now).map_err(error)
    }

    fn ingest(&mut self, data: &[u8], now: u64) -> PyResult<()> {
        if u64::try_from(data.len()).unwrap_or(u64::MAX) > default_limits().state_bytes {
            return Err(error("resource_exhausted"));
        }
        self.0
            .ingest(ForwardMsg::decode(data).map_err(error)?, now)
            .map_err(error)
    }

    /// Reuse the Rust delta directly; large Arrow bodies never pass through
    /// Python's protobuf encoder/decoder on the replicated output path.
    #[pyo3(signature = (delta, path, fragment, active_script_hash, texts, now))]
    #[expect(
        clippy::needless_pass_by_value,
        reason = "PyO3 borrows a Python object's Rust value as a `PyRef`"
    )]
    fn delta(
        &mut self,
        delta: PyRef<'_, crate::delta::Delta>,
        path: Vec<u32>,
        fragment: String,
        active_script_hash: String,
        texts: Option<String>,
        now: u64,
    ) -> PyResult<()> {
        let value = delta
            .0
            .clone()
            .ok_or_else(|| error("delta_already_enqueued"))?;
        self.0
            .ingest(
                ForwardMsg {
                    metadata: Some(ForwardMsgMetadata {
                        delta_path: path,
                        active_script_hash,
                        ..Default::default()
                    }),
                    r#type: Some(forward_msg::Type::Delta(Delta {
                        r#type: Some(value),
                        fragment_id: fragment,
                    })),
                    blitnoi_texts: texts,
                    ..Default::default()
                },
                now,
            )
            .map_err(error)
    }

    fn next_frame<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyBytes>>> {
        self.0
            .next_frame()
            .map(|bytes| bytes.map(|bytes| PyBytes::new(py, &bytes)))
            .map_err(error)
    }

    fn next_request<'py>(
        &mut self,
        py: Python<'py>,
        now: u64,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        self.0
            .next_request(now)
            .map(|request| request.map(|request| PyBytes::new(py, &request.encode_to_vec())))
            .map_err(error)
    }

    fn finish_request(&mut self, success: bool, now: u64) -> PyResult<()> {
        self.0.finish_request(success, now).map_err(error)
    }
}
