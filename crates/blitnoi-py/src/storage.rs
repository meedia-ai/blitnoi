// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The native side of `blitnoi.ext.storage` (`docs/specs/speci_issue_10827.md`):
//! the stores that locations name, read and written without the interpreter
//! lock.

use std::sync::{Mutex, PoisonError};
use std::time::Duration;

use blitnoi_storage::{Credentials, ErrorClass, Location, ObjectWriter, StorageError, Store};
use bytes::Bytes;
use pyo3::exceptions::{
    PyFileExistsError, PyFileNotFoundError, PyOSError, PyPermissionError, PyValueError,
};
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::types::PyBytes;

/// Keep immutable Python bytes alive for as long as the store needs them,
/// including buffered multipart writes. Other inputs retain Vec extraction
/// so mutable buffers are snapshotted before releasing the interpreter lock.
fn storage_bytes(data: &Bound<'_, PyAny>) -> PyResult<Bytes> {
    data.cast::<PyBytes>().map_or_else(
        |_| data.extract::<Vec<u8>>().map(Bytes::from),
        |bytes| Ok(Bytes::from_owner(PyBackedBytes::from(bytes.clone()))),
    )
}

/// The exception Python raises for a storage error; `blitnoi.ext.storage`
/// turns it into its own.
fn to_python(error: StorageError) -> PyErr {
    match error.class {
        ErrorClass::NotFound => PyFileNotFoundError::new_err(error.message),
        ErrorClass::AlreadyExists => PyFileExistsError::new_err(error.message),
        ErrorClass::PermissionDenied => PyPermissionError::new_err(error.message),
        ErrorClass::Invalid => PyValueError::new_err(error.message),
        ErrorClass::Unsupported | ErrorClass::Other => PyOSError::new_err(error.message),
    }
}

/// What `stat` gives Python: size, content type, last modified time in
/// milliseconds, and `ETag`.
type Stat = (u64, Option<String>, Option<i64>, Option<String>);

/// A location and the store it names: its objects' paths are relative to
/// the location.
#[pyclass(frozen, module = "blitnoi._blitnoi")]
pub(crate) struct StorageClient {
    store: Store,
}

#[pymethods]
impl StorageClient {
    #[new]
    #[pyo3(signature = (url, access_key_id=None, secret_access_key=None, session_token=None))]
    fn new(
        py: Python<'_>,
        url: &str,
        access_key_id: Option<String>,
        secret_access_key: Option<String>,
        session_token: Option<String>,
    ) -> PyResult<Self> {
        let location = Location::parse(url).map_err(|error| PyValueError::new_err(error.0))?;
        let credentials = Credentials {
            access_key_id,
            secret_access_key,
            session_token,
        };
        let store = py
            .detach(|| Store::open(&location, &credentials))
            .map_err(to_python)?;
        Ok(Self { store })
    }

    /// The location's URL, without credentials.
    #[getter]
    fn url(&self) -> String {
        self.store.location().url()
    }

    /// The URL of the object at `path`.
    fn url_of(&self, path: &str) -> String {
        self.store.url_of(path)
    }

    /// The location of `path` under this one, with the same credentials.
    fn join(&self, path: &str) -> Self {
        Self {
            store: self.store.join(path),
        }
    }

    fn read<'py>(&self, py: Python<'py>, path: &str) -> PyResult<Bound<'py, PyBytes>> {
        let data = py.detach(|| self.store.read(path)).map_err(to_python)?;
        Ok(PyBytes::new(py, &data))
    }

    fn read_range<'py>(
        &self,
        py: Python<'py>,
        path: &str,
        start: u64,
        length: u64,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let data = py
            .detach(|| self.store.read_range(path, start, length))
            .map_err(to_python)?;
        Ok(PyBytes::new(py, &data))
    }

    fn read_start<'py>(
        &self,
        py: Python<'py>,
        path: &str,
        length: u64,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let data = py
            .detach(|| self.store.read_start(path, length))
            .map_err(to_python)?;
        Ok(PyBytes::new(py, &data))
    }

    #[pyo3(signature = (path, data, content_type=None, if_not_exists=false))]
    fn write(
        &self,
        py: Python<'_>,
        path: &str,
        data: &Bound<'_, PyAny>,
        content_type: Option<&str>,
        if_not_exists: bool,
    ) -> PyResult<()> {
        let data = storage_bytes(data)?;
        py.detach(|| self.store.write(path, data, content_type, if_not_exists))
            .map_err(to_python)
    }

    #[pyo3(signature = (path, expected, value))]
    fn compare_exchange(
        &self,
        py: Python<'_>,
        path: &str,
        expected: Option<&[u8]>,
        value: &[u8],
    ) -> PyResult<bool> {
        py.detach(|| {
            self.store
                .compare_exchange(path, expected, Bytes::copy_from_slice(value))
        })
        .map_err(to_python)
    }

    fn replace_fenced(&self, py: Python<'_>, path: &str, value: &[u8]) -> PyResult<()> {
        py.detach(|| {
            self.store
                .replace_fenced(path, Bytes::copy_from_slice(value))
        })
        .map_err(to_python)
    }

    fn compare_delete(&self, py: Python<'_>, path: &str, expected: &[u8]) -> PyResult<bool> {
        py.detach(|| self.store.compare_delete(path, expected))
            .map_err(to_python)
    }

    #[pyo3(signature = (path, content_type=None, chunk=8 << 20, concurrent=2))]
    fn writer(
        &self,
        py: Python<'_>,
        path: &str,
        content_type: Option<&str>,
        chunk: usize,
        concurrent: usize,
    ) -> PyResult<StorageWriter> {
        let writer = py
            .detach(|| self.store.writer(path, content_type, chunk, concurrent))
            .map_err(to_python)?;
        Ok(StorageWriter {
            writer: Mutex::new(writer),
        })
    }

    /// `(size, content_type, last_modified in milliseconds, etag)`.
    fn stat(&self, py: Python<'_>, path: &str) -> PyResult<Stat> {
        let meta = py.detach(|| self.store.stat(path)).map_err(to_python)?;
        Ok((meta.size, meta.content_type, meta.last_modified, meta.etag))
    }

    fn exists(&self, py: Python<'_>, path: &str) -> PyResult<bool> {
        py.detach(|| self.store.exists(path)).map_err(to_python)
    }

    fn delete(&self, py: Python<'_>, path: &str) -> PyResult<()> {
        py.detach(|| self.store.delete(path)).map_err(to_python)
    }

    #[pyo3(signature = (prefix=""))]
    fn list(&self, py: Python<'_>, prefix: &str) -> PyResult<Vec<String>> {
        py.detach(|| self.store.list(prefix)).map_err(to_python)
    }

    #[pyo3(signature = (path, expires, content_disposition=None, content_type=None))]
    fn presign(
        &self,
        py: Python<'_>,
        path: &str,
        expires: u64,
        content_disposition: Option<&str>,
        content_type: Option<&str>,
    ) -> PyResult<String> {
        py.detach(|| {
            self.store.presign_read_as(
                path,
                Duration::from_secs(expires),
                content_disposition,
                content_type,
            )
        })
        .map_err(to_python)
    }
}

/// Sets `blitnoi.storage.timeout`, in seconds, for the stores opened from
/// now on.
#[pyfunction]
pub(crate) fn set_storage_timeout(seconds: f64) -> PyResult<()> {
    if !(seconds.is_finite() && seconds > 0.0) {
        return Err(PyValueError::new_err(format!(
            "A storage timeout is a number of seconds above 0, not {seconds}."
        )));
    }
    blitnoi_storage::set_timeout(crate::seconds(seconds));
    Ok(())
}

#[expect(
    clippy::multiple_inherent_impl,
    reason = "#[pymethods] takes the methods Python sees, this block the crate's own"
)]
impl StorageClient {
    /// The location's store, for the media files the server reads from it.
    pub(crate) const fn store(&self) -> &Store {
        &self.store
    }
}

/// An object being written, part by part.
#[pyclass(frozen, module = "blitnoi._blitnoi")]
pub(crate) struct StorageWriter {
    writer: Mutex<ObjectWriter>,
}

#[pymethods]
impl StorageWriter {
    fn write(&self, py: Python<'_>, data: &Bound<'_, PyAny>) -> PyResult<()> {
        let data = storage_bytes(data)?;
        py.detach(|| {
            self.writer
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .write(data)
        })
        .map_err(to_python)
    }

    /// Commits the object.
    fn close(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            self.writer
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .close()
        })
        .map_err(to_python)
    }

    /// Discards what was written.
    fn abort(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            self.writer
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .abort()
        })
        .map_err(to_python)
    }
}
