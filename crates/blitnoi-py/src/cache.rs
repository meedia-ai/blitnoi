// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The native side of the shared cache's Redis backend
//! (`docs/specs/speci_issue_5849.md`, step 3): operations that wait on the
//! network without the interpreter lock.

use std::time::Duration;

use blitnoi_cache::{
    CacheError, ErrorKind, ObjectStore, RedisStore, StateStore, StateSubscription,
};
use bytes::Bytes;
use pyo3::exceptions::{PyConnectionError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::types::PyBytes;

use crate::seconds;

/// The exception Python raises: `ValueError(("url" or "ca", message))` for
/// what the configuration gets wrong.
fn to_python(error: CacheError) -> PyErr {
    match error.kind {
        ErrorKind::InvalidUrl => PyValueError::new_err(("url", error.message)),
        ErrorKind::InvalidCa => PyValueError::new_err(("ca", error.message)),
        ErrorKind::Timeout => PyTimeoutError::new_err(error.message),
        ErrorKind::Unavailable => PyConnectionError::new_err(error.message),
    }
}

/// What `fetch` gives Python: the entry or None, the milliseconds it has
/// left, and the generations it was read under.
type Fetch<'py> = (Option<Bound<'py, PyBytes>>, i64, (String, String));

/// A Redis server that keeps the entries of one namespace.
#[pyclass(frozen, module = "blitnoi._blitnoi")]
pub(crate) struct RedisCacheStore {
    store: RedisStore,
}

#[pymethods]
impl RedisCacheStore {
    #[new]
    #[pyo3(signature = (url, prefix, timeout, ca_pem=None))]
    fn new(url: &str, prefix: &str, timeout: f64, ca_pem: Option<&[u8]>) -> PyResult<Self> {
        if !(timeout.is_finite() && timeout > 0.0) {
            return Err(PyValueError::new_err((
                "timeout",
                format!("a timeout is a positive number of seconds, not {timeout}"),
            )));
        }
        RedisStore::new(url, ca_pem, prefix, seconds(timeout))
            .map(|store| Self { store })
            .map_err(to_python)
    }

    /// The server's host and port, or its socket.
    #[getter]
    fn location(&self) -> &str {
        self.store.location()
    }

    /// `(entry or None, milliseconds left, generations)`.
    fn fetch<'py>(&self, py: Python<'py>, function: &str, key: &str) -> PyResult<Fetch<'py>> {
        let fetched = py
            .detach(|| self.store.fetch(function, key))
            .map_err(to_python)?;
        Ok((
            fetched.value.map(|value| PyBytes::new(py, &value)),
            fetched.ttl_left_ms,
            fetched.generations,
        ))
    }

    #[pyo3(signature = (function, key, value, ttl_ms, max_entries, generations=None))]
    #[expect(
        clippy::too_many_arguments,
        clippy::needless_pass_by_value,
        reason = "the keywords Python passes"
    )]
    fn store(
        &self,
        py: Python<'_>,
        function: &str,
        key: &str,
        value: &[u8],
        ttl_ms: u64,
        max_entries: u64,
        generations: Option<(String, String)>,
    ) -> PyResult<()> {
        let ttl = (ttl_ms > 0).then(|| Duration::from_millis(ttl_ms));
        let limit = (max_entries > 0).then_some(max_entries);
        let generations = generations
            .as_ref()
            .map(|(namespace, own)| (namespace.as_str(), own.as_str()));
        py.detach(|| {
            self.store
                .store(function, key, value, ttl, limit, generations)
        })
        .map_err(to_python)
    }

    fn delete(&self, py: Python<'_>, function: &str, key: &str) -> PyResult<()> {
        py.detach(|| self.store.delete(function, key))
            .map_err(to_python)
    }

    fn clear(&self, py: Python<'_>, function: &str) -> PyResult<u64> {
        py.detach(|| self.store.clear(function)).map_err(to_python)
    }

    fn clear_all(&self, py: Python<'_>) -> PyResult<u64> {
        py.detach(|| self.store.clear_all()).map_err(to_python)
    }

    fn ping(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| self.store.ping()).map_err(to_python)
    }
}

/// What `fetch` of an object store gives Python: the entry or None, its age
/// in milliseconds, and the generations it was read under.
type ObjectFetch<'py> = (Option<Bound<'py, PyBytes>>, Option<u64>, (String, String));

/// A bucket that keeps the entries of one namespace.
#[pyclass(frozen, module = "blitnoi._blitnoi")]
pub(crate) struct ObjectCacheStore {
    store: ObjectStore,
}

#[pymethods]
impl ObjectCacheStore {
    #[new]
    fn new(url: &str, path: &str, timeout: f64) -> PyResult<Self> {
        if !(timeout.is_finite() && timeout > 0.0) {
            return Err(PyValueError::new_err((
                "timeout",
                format!("a timeout is a positive number of seconds, not {timeout}"),
            )));
        }
        ObjectStore::new(url, path, seconds(timeout))
            .map(|store| Self { store })
            .map_err(to_python)
    }

    /// The location's URL, which holds no credentials.
    #[getter]
    fn location(&self) -> &str {
        self.store.location()
    }

    fn fetch<'py>(
        &self,
        py: Python<'py>,
        function: &str,
        key: &str,
        ttl_ms: u64,
    ) -> PyResult<ObjectFetch<'py>> {
        let ttl = (ttl_ms > 0).then(|| Duration::from_millis(ttl_ms));
        let fetched = py
            .detach(|| self.store.fetch(function, key, ttl))
            .map_err(to_python)?;
        Ok((
            fetched.value.map(|value| PyBytes::new(py, &value)),
            fetched.age_ms,
            fetched.generations,
        ))
    }

    #[pyo3(signature = (function, key, value, max_entries, generations=None))]
    #[expect(clippy::needless_pass_by_value, reason = "the keywords Python passes")]
    fn store(
        &self,
        py: Python<'_>,
        function: &str,
        key: &str,
        value: &Bound<'_, PyBytes>,
        max_entries: u64,
        generations: Option<(String, String)>,
    ) -> PyResult<()> {
        let value = Bytes::from_owner(PyBackedBytes::from(value.clone()));
        let limit = (max_entries > 0).then_some(max_entries);
        let generations = generations
            .as_ref()
            .map(|(namespace, own)| (namespace.as_str(), own.as_str()));
        py.detach(|| {
            self.store
                .store_bytes(function, key, value, limit, generations)
        })
        .map_err(to_python)
    }

    fn delete(&self, py: Python<'_>, function: &str, key: &str) -> PyResult<()> {
        py.detach(|| self.store.delete(function, key))
            .map_err(to_python)
    }

    fn clear(&self, py: Python<'_>, function: &str) -> PyResult<u64> {
        py.detach(|| self.store.clear(function)).map_err(to_python)
    }

    fn clear_all(&self, py: Python<'_>) -> PyResult<u64> {
        py.detach(|| self.store.clear_all()).map_err(to_python)
    }

    fn ping(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| self.store.ping()).map_err(to_python)
    }
}

/// The values of `bn.ext.server_state` in Redis, and their channel
/// (`docs/specs/speci_issue_10067.md`, FR-10).
#[pyclass(frozen, module = "blitnoi._blitnoi")]
pub(crate) struct RedisStateStore {
    store: StateStore,
}

#[pymethods]
impl RedisStateStore {
    #[new]
    #[pyo3(signature = (url, prefix, timeout, ca_pem=None))]
    fn new(url: &str, prefix: &str, timeout: f64, ca_pem: Option<&[u8]>) -> PyResult<Self> {
        if !(timeout.is_finite() && timeout > 0.0) {
            return Err(PyValueError::new_err((
                "timeout",
                format!("a timeout is a positive number of seconds, not {timeout}"),
            )));
        }
        StateStore::new(url, ca_pem, prefix, seconds(timeout))
            .map(|store| Self { store })
            .map_err(to_python)
    }

    /// The server's host and port, or its socket.
    #[getter]
    fn location(&self) -> &str {
        self.store.location()
    }

    fn get<'py>(&self, py: Python<'py>, key: &str) -> PyResult<Option<Bound<'py, PyBytes>>> {
        let value = py.detach(|| self.store.get(key)).map_err(to_python)?;
        Ok(value.map(|value| PyBytes::new(py, &value)))
    }

    fn get_bounded<'py>(
        &self,
        py: Python<'py>,
        key: &str,
        max_bytes: usize,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        let value = py
            .detach(|| self.store.get_bounded(key, max_bytes))
            .map_err(to_python)?;
        Ok(value.map(|value| PyBytes::new(py, &value)))
    }

    /// A key's value and the seconds Redis keeps it still, `None` for a
    /// value without expiry; `None` for no value.
    fn get_expiring<'py>(
        &self,
        py: Python<'py>,
        key: &str,
    ) -> PyResult<Option<(Bound<'py, PyBytes>, Option<f64>)>> {
        let value = py
            .detach(|| self.store.get_expiring(key))
            .map_err(to_python)?;
        Ok(value.map(|(value, ttl)| (PyBytes::new(py, &value), ttl.map(|ttl| ttl.as_secs_f64()))))
    }

    fn set(
        &self,
        py: Python<'_>,
        key: &str,
        value: &[u8],
        ttl_ms: u64,
        message: &str,
    ) -> PyResult<()> {
        let ttl = (ttl_ms > 0).then(|| Duration::from_millis(ttl_ms));
        py.detach(|| self.store.set(key, value, ttl, message))
            .map_err(to_python)
    }

    fn delete(&self, py: Python<'_>, key: &str, message: &str) -> PyResult<bool> {
        py.detach(|| self.store.delete(key, message))
            .map_err(to_python)
    }

    fn claim(&self, py: Python<'_>, key: &str, value: &[u8]) -> PyResult<bool> {
        py.detach(|| self.store.claim(key, value))
            .map_err(to_python)
    }

    #[pyo3(signature = (key, expected, value, ttl_ms))]
    fn compare_exchange(
        &self,
        py: Python<'_>,
        key: &str,
        expected: Option<&[u8]>,
        value: &[u8],
        ttl_ms: u64,
    ) -> PyResult<bool> {
        let ttl = (ttl_ms > 0).then(|| Duration::from_millis(ttl_ms));
        py.detach(|| self.store.compare_exchange(key, expected, value, ttl))
            .map_err(to_python)
    }

    fn publish(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        py.detach(|| self.store.publish(message)).map_err(to_python)
    }

    fn keys(&self, py: Python<'_>) -> PyResult<Vec<String>> {
        py.detach(|| self.store.keys()).map_err(to_python)
    }

    fn acquire(&self, py: Python<'_>, key: &str, token: &str, lease_ms: u64) -> PyResult<bool> {
        py.detach(|| {
            self.store
                .acquire(key, token, Duration::from_millis(lease_ms))
        })
        .map_err(to_python)
    }

    fn renew(&self, py: Python<'_>, key: &str, token: &str, lease_ms: u64) -> PyResult<bool> {
        py.detach(|| {
            self.store
                .renew(key, token, Duration::from_millis(lease_ms))
        })
        .map_err(to_python)
    }

    fn release(&self, py: Python<'_>, key: &str, token: &str) -> PyResult<()> {
        py.detach(|| self.store.release(key, token))
            .map_err(to_python)
    }

    fn ping(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| self.store.ping()).map_err(to_python)
    }

    fn subscribe(&self, py: Python<'_>) -> PyResult<RedisStateSubscription> {
        py.detach(|| self.store.subscribe())
            .map(|subscription| RedisStateSubscription { subscription })
            .map_err(to_python)
    }
}

/// The channel of `bn.ext.server_state`'s changes.
#[pyclass(frozen, module = "blitnoi._blitnoi")]
pub(crate) struct RedisStateSubscription {
    subscription: StateSubscription,
}

#[pymethods]
impl RedisStateSubscription {
    /// The next message, or None when none came within `timeout` seconds;
    /// `ConnectionError` once the channel is lost.
    fn next<'py>(&self, py: Python<'py>, timeout: f64) -> PyResult<Option<Bound<'py, PyBytes>>> {
        let timeout = seconds(if timeout.is_finite() { timeout } else { 0.0 });
        let message = py
            .detach(|| self.subscription.next(timeout))
            .map_err(to_python)?;
        Ok(message.map(|message| PyBytes::new(py, &message)))
    }
}
