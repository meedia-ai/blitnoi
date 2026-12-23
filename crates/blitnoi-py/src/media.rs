// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The files of media elements, which go to the server, which serves them
//! at the URLs the elements carry (`media_elements` builds the elements).

use std::path::PathBuf;

use blitnoi_server::{MediaSource, UploadLimits, UploadTarget, media_files, uploaded_files};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::runner::current_session_id;
use crate::storage::StorageClient;

#[pyfunction]
fn media_file_url(file_id: &str, extension: &str) -> String {
    blitnoi_server::media_url(current_session_id().as_deref(), file_id, extension)
}

/// A cached element owns its captured media independently of page references.
/// Resource caches retain the spool lease; data caches pickle its actual bytes.
#[pyclass(module = "blitnoi._blitnoi", frozen)]
struct CachedMedia {
    id: String,
    source: MediaSource,
    mimetype: String,
    download_name: Option<String>,
}

#[pymethods]
impl CachedMedia {
    #[new]
    #[pyo3(signature = (data, mimetype, download_name=None))]
    fn new(py: Python<'_>, data: &[u8], mimetype: String, download_name: Option<String>) -> Self {
        let (id, source) = py.detach(|| {
            (
                blitnoi_delta::media_content_id(data, &mimetype, download_name.as_deref()),
                MediaSource::Bytes(bytes::Bytes::copy_from_slice(data)),
            )
        });
        Self {
            id,
            source,
            mimetype,
            download_name,
        }
    }

    /// Reinsert the immutable source and grant only the replaying session access.
    fn register(&self, coordinates: &str) -> Option<String> {
        let session = current_session_id()?;
        media_files().add_source(
            &self.id,
            self.source.clone(),
            &self.mimetype,
            self.download_name.as_deref(),
            &session,
            coordinates,
        );
        Some(self.id.clone())
    }

    #[expect(
        clippy::type_complexity,
        reason = "pickle's protocol: the constructor and its arguments"
    )]
    fn __reduce__<'py>(
        &self,
        py: Python<'py>,
    ) -> PyResult<(
        Bound<'py, PyAny>,
        (Bound<'py, PyBytes>, String, Option<String>),
    )> {
        let data = py.detach(|| self.source.read_all())?;
        let constructor = py.import("blitnoi._blitnoi")?.getattr("CachedMedia")?;
        Ok((
            constructor,
            (
                PyBytes::new(py, &data),
                self.mimetype.clone(),
                self.download_name.clone(),
            ),
        ))
    }
}

/// Only immutable sources can outlive registration in a cached element.
#[pyfunction]
fn retain_media_file(py: Python<'_>, file_id: &str) -> Option<CachedMedia> {
    let (source, mimetype, download_name) = media_files().get(file_id)?;
    let id = match &source {
        MediaSource::Snapshot(_) => file_id.to_owned(),
        MediaSource::Bytes(bytes) => py
            .detach(|| blitnoi_delta::media_content_id(bytes, &mimetype, download_name.as_deref())),
        MediaSource::File(_) | MediaSource::Object { .. } => return None,
    };
    Some(CachedMedia {
        id,
        source,
        mimetype,
        download_name,
    })
}

/// Keeps `data` as the media file `file_id`, shown at `coordinates` by the
/// session of the script running on this thread; a `download_name` makes it
/// a download. Returns the ID the file is kept under, which another content
/// kept under `file_id` changes; `None` outside a script run, where there is
/// no server to serve it.
#[pyfunction]
#[pyo3(signature = (file_id, data, mimetype, coordinates, download_name=None))]
fn add_media_file(
    py: Python<'_>,
    file_id: &str,
    data: &[u8],
    mimetype: &str,
    coordinates: &str,
    download_name: Option<&str>,
) -> Option<String> {
    let session_id = current_session_id()?;
    Some(py.detach(|| {
        media_files().add(
            file_id,
            data,
            mimetype,
            download_name,
            &session_id,
            coordinates,
        )
    }))
}

/// Records that the running script's session shows the download `file_id`
/// at `coordinates`, before its file exists.
#[pyfunction]
fn add_media_reference(file_id: &str, coordinates: &str) -> bool {
    let Some(session_id) = current_session_id() else {
        return false;
    };
    media_files().add_reference(file_id, &session_id, coordinates);
    true
}

/// Keeps a download made when its button was clicked, which no element
/// refers to. Returns the ID it is kept under, as `add_media_file` does.
#[pyfunction]
fn add_unreferenced_media_file(
    py: Python<'_>,
    file_id: &str,
    data: &[u8],
    mimetype: &str,
    download_name: Option<&str>,
) -> String {
    py.detach(|| {
        current_session_id().map_or_else(
            || media_files().add_unreferenced(file_id, data, mimetype, download_name),
            |session_id| {
                media_files().add_unreferenced_for_session(
                    file_id,
                    data,
                    mimetype,
                    download_name,
                    &session_id,
                )
            },
        )
    })
}

/// Keeps the file at `path` as the media file `file_id`, read from the disk
/// as it is served, which the running script's session shows at
/// `coordinates`; a `download_name` makes it a download. Replicated sessions
/// capture immutable bytes and return their content ID; `None` outside a run.
#[pyfunction]
#[pyo3(signature = (file_id, path, mimetype, coordinates, download_name=None))]
fn add_media_path(
    py: Python<'_>,
    file_id: &str,
    path: PathBuf,
    mimetype: &str,
    coordinates: &str,
    download_name: Option<&str>,
) -> PyResult<Option<String>> {
    let Some(session_id) = current_session_id() else {
        return Ok(None);
    };
    let source = MediaSource::File(path);
    let id = py.detach(|| {
        media_files().add_source_for_session(
            file_id,
            source,
            mimetype,
            download_name,
            &session_id,
            coordinates,
        )
    })?;
    Ok(Some(id))
}

/// Keeps the object at `path` of `client`'s location as the media file
/// `file_id`, read from its store as it is served (Blitnoï extension).
#[pyfunction]
#[pyo3(signature = (file_id, client, path, mimetype, coordinates, download_name=None))]
fn add_media_object(
    py: Python<'_>,
    file_id: &str,
    client: &Bound<'_, StorageClient>,
    path: String,
    mimetype: &str,
    coordinates: &str,
    download_name: Option<&str>,
) -> PyResult<Option<String>> {
    let Some(session_id) = current_session_id() else {
        return Ok(None);
    };
    let source = MediaSource::Object {
        store: client.get().store().clone(),
        path,
    };
    let id = py.detach(|| {
        media_files().add_source_for_session(
            file_id,
            source,
            mimetype,
            download_name,
            &session_id,
            coordinates,
        )
    })?;
    Ok(Some(id))
}

/// A download made when its button was clicked, from a file on disk
/// (Blitnoï extension).
#[pyfunction]
fn add_unreferenced_media_path(
    py: Python<'_>,
    file_id: &str,
    path: PathBuf,
    mimetype: &str,
    download_name: Option<&str>,
) -> PyResult<String> {
    let session = current_session_id();
    Ok(py.detach(|| {
        media_files().add_unreferenced_source_for_session(
            file_id,
            MediaSource::File(path),
            mimetype,
            download_name,
            session.as_deref(),
        )
    })?)
}

/// A download made when its button was clicked, from an object of a store
/// (Blitnoï extension).
#[pyfunction]
fn add_unreferenced_media_object(
    py: Python<'_>,
    file_id: &str,
    client: &Bound<'_, StorageClient>,
    path: String,
    mimetype: &str,
    download_name: Option<&str>,
) -> PyResult<String> {
    let source = MediaSource::Object {
        store: client.get().store().clone(),
        path,
    };
    let session = current_session_id();
    Ok(py.detach(|| {
        media_files().add_unreferenced_source_for_session(
            file_id,
            source,
            mimetype,
            download_name,
            session.as_deref(),
        )
    })?)
}

/// Whether a session refers to the media file `file_id`.
#[pyfunction]
fn media_file_shown(file_id: &str) -> bool {
    media_files().is_shown(file_id)
}

/// The content and type of the media file `file_id`, for a snapshot of the
/// page (Blitnoï extension).
#[pyfunction]
fn media_file<'py>(
    py: Python<'py>,
    file_id: &str,
) -> PyResult<Option<(Bound<'py, PyBytes>, String)>> {
    let Some((source, mimetype, _)) = media_files().get(file_id) else {
        return Ok(None);
    };
    // A file on disk or an object is read whole, for the snapshot.
    let content = py.detach(|| source.read_all())?;
    Ok(Some((PyBytes::new(py, &content), mimetype)))
}

/// Forgets files the running script's session uploaded, once a chat
/// message took them, as Streamlit does.
#[pyfunction]
fn remove_uploaded_files(file_ids: Vec<String>) {
    if let Some(session_id) = current_session_id() {
        for file_id in file_ids {
            uploaded_files().remove(&session_id, &file_id);
        }
    }
}

/// An uploaded file as Python gets it: `(file_id, name, mimetype, data)`.
type UploadedFileRow<'py> = (String, String, String, Bound<'py, PyBytes>);

/// The files with these IDs that the running script's session uploaded, as
/// `(file_id, name, mimetype, data)` tuples.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "PyO3 extracts a list as a `Vec`, not a slice"
)]
fn uploaded_files_of_session(
    py: Python<'_>,
    file_ids: Vec<String>,
) -> PyResult<Vec<UploadedFileRow<'_>>> {
    let Some(session_id) = current_session_id() else {
        return Ok(Vec::new());
    };
    uploaded_files()
        .get(&session_id, &file_ids)
        .into_iter()
        .map(|file| {
            // A file that went to disk as it arrived is read back.
            let content = py.detach(|| file.content())?;
            Ok((
                file.file_id.clone(),
                file.name.clone(),
                file.mimetype.clone(),
                PyBytes::new(py, &content),
            ))
        })
        .collect()
}

/// The files with these IDs that the running script's session uploaded, as
/// `(file_id, name, mimetype, size)` tuples, without their content.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "PyO3 extracts arguments by value"
)]
fn uploaded_files_info(file_ids: Vec<String>) -> Vec<(String, String, String, u64)> {
    let Some(session_id) = current_session_id() else {
        return Vec::new();
    };
    uploaded_files()
        .get(&session_id, &file_ids)
        .into_iter()
        .map(|file| {
            (
                file.file_id.clone(),
                file.name.clone(),
                file.mimetype.clone(),
                file.size(),
            )
        })
        .collect()
}

/// A file of the running script's session on disk, in the value root
/// `root`, at `components` under it, as `(path, size, digest)`; `None` when
/// the session no longer has it (Blitnoï extension).
#[pyfunction]
#[pyo3(signature = (file_id, root, components, base = None))]
#[expect(
    clippy::needless_pass_by_value,
    reason = "PyO3 extracts arguments by value"
)]
fn place_uploaded_file(
    py: Python<'_>,
    file_id: String,
    root: String,
    components: Vec<String>,
    base: Option<String>,
) -> PyResult<Option<(String, u64, String)>> {
    let Some(session_id) = current_session_id() else {
        return Ok(None);
    };
    let placed = py.detach(|| {
        uploaded_files().place(
            &session_id,
            &file_id,
            &root,
            &components,
            base.as_deref().map(std::path::Path::new),
        )
    })?;
    Ok(placed.map(|file| {
        (
            file.path.to_string_lossy().into_owned(),
            file.size,
            file.digest,
        )
    }))
}

/// The object of a file of the running script's session in `client`'s
/// location, under the prefix of the value root `root`, at `components`, as
/// `(path, size, digest)`, the path relative to the location; `None` when
/// the session no longer has the file (Blitnoï extension).
#[pyfunction]
#[pyo3(signature = (file_id, client, root, components, chunk, concurrent, delete_on_remove))]
#[expect(
    clippy::too_many_arguments,
    clippy::needless_pass_by_value,
    reason = "the keywords Python passes"
)]
fn store_uploaded_file(
    py: Python<'_>,
    file_id: String,
    client: &Bound<'_, StorageClient>,
    root: String,
    components: Vec<String>,
    chunk: usize,
    concurrent: usize,
    delete_on_remove: bool,
) -> PyResult<Option<(String, u64, String)>> {
    let Some(session_id) = current_session_id() else {
        return Ok(None);
    };
    let store = client.get().store().clone();
    let target = UploadTarget {
        store: &store,
        root: &root,
        components: &components,
        chunk,
        concurrent,
        delete_on_remove,
    };
    let stored = py.detach(|| uploaded_files().store(&session_id, &file_id, &target))?;
    Ok(stored.map(|file| (file.path, file.size, file.digest)))
}

/// How uploads go to disk, from the `blitnoi.uploads.*` options: over
/// `threshold_mb` megabytes (-1 for never), in the sessions whose script
/// used an `on_disk` uploader, or in every session with `spool_all`. With
/// `eager`, the upload directory is made at once (Blitnoï extension).
#[pyfunction]
#[pyo3(signature = (threshold_mb, spool_all, base = None, eager = false))]
fn configure_uploads(
    threshold_mb: i64,
    spool_all: bool,
    base: Option<String>,
    eager: bool,
) -> PyResult<()> {
    let threshold = u64::try_from(threshold_mb)
        .ok()
        .map(|megabytes| megabytes.saturating_mul(1024 * 1024));
    uploaded_files().configure(threshold, spool_all, base.map(PathBuf::from), eager)?;
    Ok(())
}

/// Sets how much uploads may hold: the megabytes and the files of a
/// session, and the megabytes of every session's; 0 for no limit.
#[pyfunction]
fn configure_upload_limits(session_mb: u64, session_files: usize, total_mb: u64) {
    let bytes = |megabytes: u64| (megabytes > 0).then(|| megabytes.saturating_mul(1024 * 1024));
    uploaded_files().set_limits(UploadLimits {
        session_bytes: bytes(session_mb),
        session_files: (session_files > 0).then_some(session_files),
        total_bytes: bytes(total_mb),
    });
}

/// The running script's session used an `on_disk` uploader: its uploads over
/// the threshold go to disk as they arrive.
#[pyfunction]
fn spool_uploads_of_session() {
    if let Some(session_id) = current_session_id() {
        uploaded_files().spool_session(&session_id);
    }
}

/// The process's upload directory, once made.
#[pyfunction]
fn upload_directory() -> Option<String> {
    uploaded_files()
        .directory()
        .map(|directory| directory.to_string_lossy().into_owned())
}

/// Deletes the upload directory, as the server stops.
#[pyfunction]
fn remove_upload_directory() {
    uploaded_files().remove_directory();
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_file_url, m)?)?;
    m.add_class::<CachedMedia>()?;
    m.add_function(wrap_pyfunction!(retain_media_file, m)?)?;
    m.add_function(wrap_pyfunction!(add_media_file, m)?)?;
    m.add_function(wrap_pyfunction!(add_media_reference, m)?)?;
    m.add_function(wrap_pyfunction!(add_unreferenced_media_file, m)?)?;
    m.add_function(wrap_pyfunction!(add_media_path, m)?)?;
    m.add_function(wrap_pyfunction!(add_media_object, m)?)?;
    m.add_function(wrap_pyfunction!(add_unreferenced_media_path, m)?)?;
    m.add_function(wrap_pyfunction!(add_unreferenced_media_object, m)?)?;
    m.add_function(wrap_pyfunction!(media_file_shown, m)?)?;
    m.add_function(wrap_pyfunction!(media_file, m)?)?;
    m.add_function(wrap_pyfunction!(uploaded_files_of_session, m)?)?;
    m.add_function(wrap_pyfunction!(remove_uploaded_files, m)?)?;
    m.add_function(wrap_pyfunction!(uploaded_files_info, m)?)?;
    m.add_function(wrap_pyfunction!(place_uploaded_file, m)?)?;
    m.add_function(wrap_pyfunction!(store_uploaded_file, m)?)?;
    m.add_function(wrap_pyfunction!(upload_directory, m)?)?;
    m.add_function(wrap_pyfunction!(configure_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(configure_upload_limits, m)?)?;
    m.add_function(wrap_pyfunction!(spool_uploads_of_session, m)?)?;
    m.add_function(wrap_pyfunction!(remove_upload_directory, m)?)
}
