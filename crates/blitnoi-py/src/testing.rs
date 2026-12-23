// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Runs app scripts without a browser, for `blitnoi.testing`, as Streamlit's
//! `AppTest` does.

use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use blitnoi_proto::WidgetStates;
use blitnoi_server::{LocalSession, UploadedFile, uploaded_files};
use bytes::Bytes;
use prost::Message as _;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::runner::PythonRunner;

/// A session of an app script that no browser sees, whose runs `AppTest`
/// drives.
#[pyclass(module = "blitnoi._blitnoi", frozen)]
pub(crate) struct TestSession(Mutex<Option<LocalSession>>);

#[expect(
    clippy::multiple_inherent_impl,
    reason = "#[pymethods] takes the methods Python sees, this block the crate's own"
)]
impl TestSession {
    fn session(&self) -> MutexGuard<'_, Option<LocalSession>> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

#[pymethods]
impl TestSession {
    /// A session of the script at `script_path`, whose viewer is
    /// `user_info`, a JSON object.
    #[new]
    fn new(script_path: String, user_info: String) -> PyResult<Self> {
        let runner = PythonRunner {
            script_path: script_path.clone(),
        };
        LocalSession::start(script_path, runner, user_info)
            .map(|session| Self(Mutex::new(Some(session))))
            .map_err(|error| PyRuntimeError::new_err(error.to_string()))
    }

    #[getter]
    fn session_id(&self, py: Python<'_>) -> String {
        // Without the interpreter: a run holds the lock for as long as it
        // takes, and needs the interpreter to end.
        py.detach(|| {
            self.session()
                .as_ref()
                .map(|session| session.session_id().to_owned())
                .unwrap_or_default()
        })
    }

    /// Runs the script with `widget_states`, an encoded `WidgetStates`
    /// (`None` keeps the values as they are), the page's `query_string`, on
    /// the page `page_script_hash` names; then the reruns it asks for.
    /// Returns the encoded `ForwardMsg`s of the run, and whether it was
    /// still going after `timeout` seconds, when it was stopped. `locale` is
    /// the language the simulated browser tells, as `st.context.locale`.
    /// With a `fragment_id`, only that fragment runs, as when a widget
    /// inside it changes in a browser.
    #[pyo3(signature = (
        widget_states, query_string, page_script_hash, timeout, locale=None, fragment_id=None
    ))]
    #[expect(
        clippy::too_many_arguments,
        reason = "the arguments of a browser's rerun"
    )]
    fn run<'py>(
        &self,
        py: Python<'py>,
        widget_states: Option<&[u8]>,
        query_string: String,
        page_script_hash: String,
        timeout: f64,
        locale: Option<String>,
        fragment_id: Option<String>,
    ) -> PyResult<(Vec<Bound<'py, PyBytes>>, bool)> {
        let widget_states = widget_states
            .map(|states| WidgetStates::decode(states).map(|states| states.widgets))
            .transpose()
            .map_err(|error| PyValueError::new_err(error.to_string()))?;
        let timeout = Duration::try_from_secs_f64(timeout)
            .map_err(|error| PyValueError::new_err(error.to_string()))?;
        let run = py
            .detach(|| {
                self.session().as_mut().map(|session| {
                    session.run(
                        widget_states,
                        query_string,
                        page_script_hash,
                        timeout,
                        locale,
                        fragment_id,
                    )
                })
            })
            .ok_or_else(|| PyRuntimeError::new_err("the session is closed"))?;
        let messages = run
            .messages
            .iter()
            .map(|message| PyBytes::new(py, message))
            .collect();
        Ok((messages, run.timed_out))
    }

    /// Ends the session, once the runner has forgotten it.
    fn close(&self, py: Python<'_>) {
        py.detach(|| {
            // Closed outside the lock.
            let session = self.session().take();
            if let Some(session) = session {
                session.close();
            }
        });
    }
}

/// Adds a file to those `session_id` uploaded, as `AppTest` registers the
/// files of its uploaders.
#[pyfunction]
fn add_uploaded_file(
    session_id: &str,
    file_id: String,
    name: String,
    mimetype: String,
    data: &[u8],
) {
    uploaded_files().add(
        session_id,
        UploadedFile {
            file_id,
            name,
            mimetype,
            data: Bytes::copy_from_slice(data),
            spooled: None,
        },
    );
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<TestSession>()?;
    m.add_function(wrap_pyfunction!(add_uploaded_file, m)?)
}
