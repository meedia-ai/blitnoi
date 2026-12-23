// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Media files that elements show by URL, such as `st.image`'s, and the
//! files of `st.download_button`, kept in memory and served at `/media`, as
//! Streamlit's media file manager does.
//!
//! Each session refers to its files by the place of the element showing
//! them. A run drops its session's references when it starts and makes new
//! ones as it goes; when it ends, the files nothing refers to are deleted.
//! Downloads get one more cleanup, so that a click just after a rerun still
//! finds its file.
//!
//! Files of sessions that are not replicated (the agent API's, and downloads
//! made outside a session) are served at their unscoped URL, with Streamlit's
//! viewer/anonymous access behavior. Replicated sessions use scoped URLs with per-media possession proofs and recheck the
//! viewer, live session grant and cache policy before serving or validating.

use std::collections::{HashMap, HashSet};
use std::fmt::Write as _;
use std::io::{self, Read as _, Seek as _};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard, PoisonError};

use axum::body::Body;
use axum::extract::Query;
use axum::extract::{Path, State};
use axum::http::header::{
    ACCEPT_RANGES, ACCESS_CONTROL_ALLOW_ORIGIN, CACHE_CONTROL, CONTENT_DISPOSITION, CONTENT_LENGTH,
    CONTENT_RANGE, CONTENT_TYPE, ORIGIN, RANGE,
};

use crate::script::ScriptRunner;
use crate::session::App;
use axum::http::Method;
use axum::http::{HeaderMap, HeaderValue, StatusCode};
use axum::response::{IntoResponse as _, Response};
use blitnoi_delta::media_content_id as content_id;
use blitnoi_storage::Store;
use bytes::Bytes;
use futures_util::{StreamExt as _, stream};

/// Where a media file's bytes are.
#[derive(Clone)]
pub enum MediaSource {
    /// In memory, as Streamlit keeps every media file.
    Bytes(Bytes),
    /// A file on disk, read as it is served: a `DiskUploadedFile` (Blitnoï
    /// extension, `docs/specs/speci_issue_10827.md`, FR-11).
    File(PathBuf),
    /// An immutable private spool file; transfers retain its lifetime.
    Snapshot(Arc<MediaSnapshot>),
    /// An object of a store, read as it is served (Blitnoï extension).
    Object { store: Store, path: String },
}

impl std::fmt::Debug for MediaSource {
    /// Where the bytes are, not the bytes.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Bytes(content) => f.debug_tuple("Bytes").field(&content.len()).finish(),
            Self::File(path) => f.debug_tuple("File").field(path).finish(),
            Self::Snapshot(snapshot) => f.debug_tuple("Snapshot").field(snapshot).finish(),
            Self::Object { path, .. } => f
                .debug_struct("Object")
                .field("path", path)
                .finish_non_exhaustive(),
        }
    }
}

impl MediaSource {
    /// The whole content, as a snapshot of the page holds it; reading a file
    /// or an object blocks.
    ///
    /// # Errors
    ///
    /// When the file or the object cannot be read.
    pub fn read_all(&self) -> io::Result<Bytes> {
        match self {
            Self::Bytes(content) => Ok(content.clone()),
            Self::File(path) => std::fs::read(path).map(Bytes::from),
            Self::Snapshot(snapshot) => std::fs::read(&snapshot.path).map(Bytes::from),
            Self::Object { store, path } => store
                .read(path)
                .map_err(|error| io::Error::other(error.message)),
        }
    }
}

/// A process-local captured source, deleted after its last reference/transfer.
/// Fields remain private so a published file cannot be modified by callers.
pub struct MediaSnapshot {
    path: PathBuf,
    size: u64,
    /// Taken by a failed deletion, which keeps the charge until the file goes.
    reservation: Option<SnapshotReservation>,
}

impl std::fmt::Debug for MediaSnapshot {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("MediaSnapshot")
            .field("path", &self.path)
            .field("size", &self.size)
            .finish_non_exhaustive()
    }
}

/// This process's spool folder, `<temp>/blitnoi-media-<uid>/<pid>-<uuid>/`
/// (`<temp>/blitnoi-media/<pid>-<uuid>/` on Windows), held by
/// an exclusive lock on its `.lock` file for as long as the process lives. A
/// folder whose lock can be taken belongs to a process that died: starting a
/// server, or capturing, sweeps those leftovers.
struct SpoolDir {
    path: PathBuf,
    _lock: std::fs::File,
}

static SPOOL_DIR: Mutex<Option<Arc<SpoolDir>>> = Mutex::new(None);
/// Snapshots whose deletion failed, still charged to the budget.
static PENDING_DELETIONS: Mutex<Vec<(PathBuf, SnapshotReservation)>> = Mutex::new(Vec::new());

/// The user the process runs as.
#[cfg(unix)]
fn effective_user() -> u32 {
    // SAFETY: geteuid takes nothing, touches no memory and cannot fail.
    unsafe { libc::geteuid() }
}

/// `<temp>/blitnoi-media-<uid>`: on Unix the temporary folder is shared by
/// every user, and a folder of one name for all would let a user who made it
/// first reach the spools of another. Windows gives each user a temporary
/// folder of their own.
fn spool_root() -> PathBuf {
    #[cfg(unix)]
    let name = format!("blitnoi-media-{}", effective_user());
    #[cfg(not(unix))]
    let name = "blitnoi-media".to_owned();
    std::env::temp_dir().join(name)
}

/// Makes the spool root, or checks the one there: on Unix, a folder (not a
/// link) that this user owns, which no one else may enter; a mode another
/// user may enter is narrowed to the owner's.
fn private_root(root: &std::path::Path) -> io::Result<()> {
    #[cfg_attr(not(unix), expect(unused_mut, reason = "only Unix sets the mode"))]
    let mut builder = std::fs::DirBuilder::new();
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(&mut builder, 0o700);
    if let Err(error) = builder.create(root)
        && error.kind() != io::ErrorKind::AlreadyExists
    {
        return Err(error);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::{MetadataExt as _, PermissionsExt as _};
        let metadata = std::fs::symlink_metadata(root)?;
        if !metadata.is_dir() || metadata.uid() != effective_user() {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                format!(
                    "the media spool {} is not a folder of this user's",
                    root.display()
                ),
            ));
        }
        if metadata.mode() & 0o077 != 0 {
            std::fs::set_permissions(root, std::fs::Permissions::from_mode(0o700))?;
        }
    }
    Ok(())
}

/// Opens `path` as a lock file held exclusively by this process, or fails if
/// another live process holds it. A link in its place is refused.
fn lock_file(path: &std::path::Path) -> io::Result<std::fs::File> {
    let mut options = std::fs::OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    {
        std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
        std::os::unix::fs::OpenOptionsExt::custom_flags(&mut options, libc::O_NOFOLLOW);
    }
    #[cfg(windows)]
    std::os::windows::fs::OpenOptionsExt::share_mode(&mut options, 0);
    let file = options.open(path)?;
    // Held for as long as the file stays open.
    file.try_lock().map_err(|error| match error {
        std::fs::TryLockError::Error(error) => error,
        std::fs::TryLockError::WouldBlock => io::ErrorKind::WouldBlock.into(),
    })?;
    Ok(file)
}

/// Deletes the spool folders of dead processes under `root`: those whose lock
/// is free. A folder without a lock file is an interrupted creation.
fn sweep_spool(root: &std::path::Path, keep: Option<&std::path::Path>) -> usize {
    let Ok(entries) = std::fs::read_dir(root) else {
        return 0;
    };
    let mut removed = 0_usize;
    for entry in entries.flatten() {
        let path = entry.path();
        if keep.is_some_and(|own| own == path) || !path.is_dir() {
            continue;
        }
        let lock = path.join(".lock");
        let taken = if lock.is_file() {
            lock_file(&lock).ok()
        } else {
            None
        };
        if lock.is_file() && taken.is_none() {
            continue;
        }
        // Windows deletes no file that is open: the lock is let go first
        // there, and a sweeper that takes it meanwhile deletes the same.
        #[cfg(windows)]
        drop(taken);
        if std::fs::remove_dir_all(&path).is_ok() {
            removed = removed.saturating_add(1);
        } else {
            crate::log::log(
                crate::log::Level::Warning,
                &format!(
                    "media spool leftover could not be deleted: {}",
                    path.display()
                ),
            );
        }
        #[cfg(not(windows))]
        drop(taken);
    }
    removed
}

/// Retries the deletions that failed; each success releases its charge.
fn retry_pending_deletions() {
    let mut pending = PENDING_DELETIONS
        .lock()
        .unwrap_or_else(PoisonError::into_inner);
    pending.retain(|(path, _)| match std::fs::remove_file(path) {
        Ok(()) => false,
        Err(error) => error.kind() != io::ErrorKind::NotFound,
    });
}

/// Bytes charged for captured media spools, and the admission limit.
pub(crate) fn snapshot_budget_stats() -> (u64, u64) {
    let usage = SNAPSHOT_BUDGET
        .0
        .lock()
        .unwrap_or_else(PoisonError::into_inner);
    (usage.used, usage.limit)
}

/// How many spool files wait for a retried deletion while still charged.
pub fn pending_spool_deletions() -> usize {
    PENDING_DELETIONS
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .len()
}

fn spool_dir() -> io::Result<Arc<SpoolDir>> {
    let mut current = SPOOL_DIR.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some(dir) = current.as_ref() {
        return Ok(Arc::clone(dir));
    }
    let root = spool_root();
    private_root(&root)?;
    let path = root.join(format!("{}-{}", std::process::id(), uuid::Uuid::new_v4()));
    #[cfg_attr(not(unix), expect(unused_mut, reason = "only Unix sets the mode"))]
    let mut builder = std::fs::DirBuilder::new();
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(&mut builder, 0o700);
    builder.create(&path)?;
    let lock = lock_file(&path.join(".lock"))?;
    sweep_spool(&root, Some(&path));
    let dir = Arc::new(SpoolDir { path, _lock: lock });
    *current = Some(Arc::clone(&dir));
    drop(current);
    Ok(dir)
}

/// Deletes the spool leftovers of dead processes and retries failed
/// deletions. Servers call it at startup; captures call it as they go.
pub fn sweep_media_spool() -> usize {
    retry_pending_deletions();
    let own = SPOOL_DIR
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .as_ref()
        .map(|dir| dir.path.clone());
    sweep_spool(&spool_root(), own.as_deref())
}

/// Default process-wide admission limit for immutable media spool files (1 GiB).
pub const DEFAULT_MEDIA_SNAPSHOT_MAX_BYTES: u64 = 1024 * 1024 * 1024;
const MIN_SNAPSHOT_CHARGE: u64 = 4096;
static SNAPSHOT_BUDGET: LazyLock<Arc<SnapshotBudget>> = LazyLock::new(|| {
    Arc::new(SnapshotBudget(Mutex::new(SnapshotUsage {
        limit: DEFAULT_MEDIA_SNAPSHOT_MAX_BYTES,
        used: 0,
    })))
});

struct SnapshotUsage {
    limit: u64,
    used: u64,
}

struct SnapshotBudget(Mutex<SnapshotUsage>);

impl SnapshotBudget {
    fn configure(&self, limit: u64) -> io::Result<()> {
        let mut usage = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        if limit < MIN_SNAPSHOT_CHARGE {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "mediaSnapshotMaxBytes must be at least 4096 bytes",
            ));
        }
        if limit < usage.used {
            return Err(io::Error::other(
                "mediaSnapshotMaxBytes is below the media snapshots already retained",
            ));
        }
        usage.limit = limit;
        drop(usage);
        Ok(())
    }

    fn reserve(self: &Arc<Self>, size: u64) -> io::Result<SnapshotReservation> {
        let charge = size.max(MIN_SNAPSHOT_CHARGE);
        let mut usage = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        usage.used = usage
            .used
            .checked_add(charge)
            .filter(|total| *total <= usage.limit)
            .ok_or_else(|| {
                crate::session_metrics::count(crate::session_metrics::REFUSALS, "media_snapshot");
                io::Error::other("media_snapshot_budget_exhausted")
            })?;
        drop(usage);
        Ok(SnapshotReservation {
            budget: Arc::clone(self),
            charge,
        })
    }
}

struct SnapshotReservation {
    budget: Arc<SnapshotBudget>,
    charge: u64,
}

impl Drop for SnapshotReservation {
    fn drop(&mut self) {
        let mut budget = self.budget.0.lock().unwrap_or_else(PoisonError::into_inner);
        // A reservation charged `charge` to `used`: it never underflows.
        budget.used = budget.used.saturating_sub(self.charge);
    }
}

/// Set the process-wide admission limit for immutable file/object captures.
///
/// Captures, cached sources and active responses keep their reservation until
/// the last reference is dropped. Reconfiguration never resets their charge.
///
/// # Errors
///
/// Rejects limits below 4096 bytes or below currently reserved bytes.
pub fn configure_media_snapshots(max_bytes: u64) -> io::Result<()> {
    SNAPSHOT_BUDGET.configure(max_bytes)?;
    sweep_media_spool();
    Ok(())
}

impl Drop for MediaSnapshot {
    fn drop(&mut self) {
        match std::fs::remove_file(&self.path) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => {
                // The bytes are still on disk: keep them charged until a retry
                // or the next sweep deletes them, so the budget bounds disk use.
                crate::log::log(
                    crate::log::Level::Warning,
                    &format!(
                        "media spool file could not be deleted, retrying later: {} ({error})",
                        self.path.display()
                    ),
                );
                if let Some(reservation) = self.reservation.take() {
                    PENDING_DELETIONS
                        .lock()
                        .unwrap_or_else(PoisonError::into_inner)
                        .push((self.path.clone(), reservation));
                }
            }
        }
    }
}

impl MediaSnapshot {
    fn create(size: u64) -> io::Result<(Self, std::fs::File)> {
        retry_pending_deletions();
        let dir = spool_dir()?;
        let path = dir.path.join(uuid::Uuid::new_v4().to_string());
        Self::create_at(size, path, &SNAPSHOT_BUDGET)
    }

    fn create_at(
        size: u64,
        path: PathBuf,
        budget: &Arc<SnapshotBudget>,
    ) -> io::Result<(Self, std::fs::File)> {
        let reservation = budget.reserve(size)?;
        let mut options = std::fs::OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
        let file = options.open(&path)?;
        Ok((
            Self {
                path,
                size,
                reservation: Some(reservation),
            },
            file,
        ))
    }
}

/// Read a source once into a private spool file, hashing exactly the bytes that
/// will be served. File/object reads and writes happen outside the media lock.
fn capture_source(
    source: MediaSource,
    mimetype: &str,
    name: Option<&str>,
) -> io::Result<(String, MediaSource, String)> {
    use std::io::Write as _;
    let mut object_meta = None;
    let (size, mimetype) = match &source {
        MediaSource::Bytes(bytes) => {
            return Ok((
                content_id(bytes, mimetype, name),
                source,
                mimetype.to_owned(),
            ));
        }
        MediaSource::File(path) => (std::fs::metadata(path)?.len(), mimetype.to_owned()),
        MediaSource::Snapshot(snapshot) => (snapshot.size, mimetype.to_owned()),
        MediaSource::Object { store, path } => {
            let meta =
                object_meta.insert(store.stat(path).map_err(|e| io::Error::other(e.message))?);
            let mime = if mimetype.is_empty() {
                meta.content_type.clone().unwrap_or_else(|| {
                    mime_guess::from_path(path)
                        .first_or_octet_stream()
                        .to_string()
                })
            } else {
                mimetype.to_owned()
            };
            (meta.size, mime)
        }
    };
    let (snapshot, mut output) = MediaSnapshot::create(size)?;
    let mut hash = blitnoi_delta::media_content_hasher(size, &mimetype, name);
    let mut file = match &source {
        MediaSource::File(path) => Some(std::fs::File::open(path)?),
        MediaSource::Snapshot(captured) => Some(std::fs::File::open(&captured.path)?),
        MediaSource::Bytes(_) | MediaSource::Object { .. } => None,
    };
    let file_modified = file
        .as_ref()
        .map(|file| file.metadata()?.modified())
        .transpose()?;
    let mut offset = 0;
    let mut buffer = vec![0; FILE_CHUNK];
    while offset < size {
        let length = usize::try_from(size.saturating_sub(offset))
            .map_or(FILE_CHUNK, |rest| rest.min(FILE_CHUNK));
        let advance = u64::try_from(length).unwrap_or(u64::MAX);
        #[expect(
            clippy::indexing_slicing,
            reason = "a chunk is at most the buffer's length"
        )]
        let bytes = if let Some(file) = &mut file {
            file.read_exact(&mut buffer[..length])?;
            Bytes::copy_from_slice(&buffer[..length])
        } else if let MediaSource::Object { store, path } = &source {
            store
                .read_range(path, offset, advance)
                .map_err(|e| io::Error::other(e.message))?
        } else {
            return Err(io::Error::other("non-byte source"));
        };
        if bytes.len() != length {
            return Err(io::Error::other("media_source_changed"));
        }
        hash.update(&bytes);
        output.write_all(&bytes)?;
        offset = offset.saturating_add(advance);
    }
    if let Some(file) = &mut file
        && let Some(file_modified) = file_modified
        && (file.read(&mut [0; 1])? != 0 || file.metadata()?.modified()? != file_modified)
    {
        return Err(io::Error::other("media_source_changed"));
    }
    if let MediaSource::Object { store, path } = &source
        && Some(store.stat(path).map_err(|e| io::Error::other(e.message))?) != object_meta
    {
        return Err(io::Error::other("media_source_changed"));
    }
    output.flush()?;
    drop(output);
    Ok((
        hash.finalize().to_hex().to_string(),
        MediaSource::Snapshot(Arc::new(snapshot)),
        mimetype,
    ))
}

struct MediaFile {
    unscoped: AtomicBool,
    source: MediaSource,
    mimetype: String,
    /// The name a download is saved as; `None` for the files elements show.
    download_name: Option<String>,
}

impl MediaFile {
    fn new(
        source: MediaSource,
        mimetype: &str,
        download_name: Option<&str>,
        unscoped: bool,
    ) -> Self {
        Self {
            unscoped: AtomicBool::new(unscoped),
            source,
            mimetype: mimetype.to_owned(),
            download_name: download_name.map(str::to_owned),
        }
    }
}

#[derive(Default)]
struct Files {
    by_id: HashMap<Arc<str>, Arc<MediaFile>>,
    /// Files with no references, so cleanup need not visit active sessions.
    orphaned: HashSet<Arc<str>>,
    /// Downloads nothing referred to at the last cleanup: the next one
    /// deletes them.
    marked_for_delete: HashSet<Arc<str>>,
    /// The file each session shows at each place.
    refs: HashMap<String, HashMap<String, Arc<str>>>,
    /// How many places show each file, over every session: what the
    /// cleanup and `is_shown` ask, without walking the references.
    shown: HashMap<Arc<str>, usize>,
    /// Who each file was shown to, while it is kept.
    viewers: HashMap<Arc<str>, Viewers>,
}

/// The viewers of the sessions a file was shown in.
#[derive(Default)]
struct Viewers {
    /// Replicated sessions the file was granted to, with the viewer each
    /// one had at that moment: a grant made for a signed-in viewer does not
    /// serve whoever holds the session after a sign-out, until the app shows
    /// the file to that viewer again.
    sessions: HashMap<String, Option<Arc<str>>>,
    /// Whether a session of no one showed it: anyone with its URL gets it.
    anyone: bool,
    keys: HashSet<Arc<str>>,
}

impl Viewers {
    fn add(&mut self, viewer: Option<Arc<str>>) {
        match viewer {
            Some(key) => {
                self.keys.insert(key);
            }
            None => self.anyone = true,
        }
    }
}

impl Files {
    /// Keeps `file` as `file_id`, unless a file of that ID is kept already:
    /// the ID identifies the content. The caller holds the file even if a
    /// concurrent cleanup removed it since it was found.
    fn insert(&mut self, file_id: &str, file: Arc<MediaFile>) {
        let identifier = if let Some((identifier, kept)) = self.by_id.get_key_value(file_id) {
            if file.unscoped.load(Ordering::Relaxed) {
                kept.unscoped.store(true, Ordering::Relaxed);
            }
            Arc::clone(identifier)
        } else {
            // Deferred downloads may already have references before their
            // content is registered. Reuse their identifier as well.
            let identifier = self.shown.get_key_value(file_id).map_or_else(
                || Arc::from(file_id),
                |(identifier, _)| Arc::clone(identifier),
            );
            self.by_id.insert(Arc::clone(&identifier), file);
            identifier
        };
        if !self.shown.contains_key(file_id) {
            self.orphaned.insert(identifier);
        }
        self.marked_for_delete.remove(file_id);
    }

    fn refer(
        &mut self,
        file_id: &str,
        session_id: &str,
        coordinates: &str,
        viewer: Option<Arc<str>>,
    ) {
        self.refer_with_identifier(file_id, session_id, coordinates, None, viewer);
    }

    /// Records that `viewer` was shown `file_id`; `None` for no one.
    fn show_to(&mut self, file_id: &str, viewer: Option<Arc<str>>) {
        if let Some(viewers) = self.viewers.get_mut(file_id) {
            viewers.add(viewer);
            return;
        }
        let mut viewers = Viewers::default();
        viewers.add(viewer);
        self.viewers.insert(Arc::from(file_id), viewers);
    }

    fn show_to_session(&mut self, file_id: &str, session: &str, viewer: Option<Arc<str>>) {
        if crate::session_replica::is_replicated(session) {
            self.viewers
                .entry(Arc::from(file_id))
                .or_default()
                .sessions
                .insert(session.to_owned(), viewer);
        } else {
            self.show_to(file_id, viewer);
        }
    }

    fn refer_with_identifier(
        &mut self,
        file_id: &str,
        session_id: &str,
        coordinates: &str,
        mut known: Option<Arc<str>>,
        viewer: Option<Arc<str>>,
    ) {
        self.show_to_session(file_id, session_id, viewer);
        // Each place owns only a shared identifier, rather than another
        // allocation and copy of the same content hash for every viewer.
        // Borrow disjoint fields so repeated references still return before
        // looking up or cloning an identifier.
        let mut identifier = || {
            known.take().unwrap_or_else(|| {
                self.shown
                    .get_key_value(file_id)
                    .map(|(identifier, _)| Arc::clone(identifier))
                    .or_else(|| {
                        self.by_id
                            .get_key_value(file_id)
                            .map(|(id, _)| Arc::clone(id))
                    })
                    .unwrap_or_else(|| Arc::from(file_id))
            })
        };
        let shared;
        #[expect(
            clippy::option_if_let_else,
            reason = "`current` borrows `places`, which the other branch inserts into"
        )]
        let replaced = if let Some(places) = self.refs.get_mut(session_id) {
            let current = places.get_mut(coordinates);
            if current.as_deref().is_some_and(|id| id.as_ref() == file_id) {
                return;
            }
            shared = identifier();
            match current {
                Some(current) => Some(std::mem::replace(current, Arc::clone(&shared))),
                None => places.insert(coordinates.to_owned(), Arc::clone(&shared)),
            }
        } else {
            shared = identifier();
            self.refs.insert(
                session_id.to_owned(),
                HashMap::from([(coordinates.to_owned(), Arc::clone(&shared))]),
            );
            None
        };
        if let Some(replaced) = replaced {
            self.unshow(&replaced);
        }
        if let Some(count) = self.shown.get_mut(file_id) {
            *count = count.saturating_add(1);
        } else {
            self.shown.insert(shared, 1);
        }
        self.orphaned.remove(file_id);
        self.marked_for_delete.remove(file_id);
    }

    /// One place fewer shows `file_id`.
    fn unshow(&mut self, file_id: &str) {
        if let Some(count) = self.shown.get_mut(file_id) {
            // Every place counted was added once: the count is at least 1.
            *count = count.saturating_sub(1);
            if *count == 0
                && let Some((identifier, _)) = self.shown.remove_entry(file_id)
            {
                if self.by_id.contains_key(file_id) {
                    self.orphaned.insert(identifier);
                } else {
                    // A download never made: no file keeps its viewers.
                    self.viewers.remove(file_id);
                }
            }
        }
    }

    fn clear_session_refs(&mut self, session_id: &str) {
        if let Some(places) = self.refs.remove(session_id) {
            for file_id in places.into_values() {
                self.unshow(&file_id);
            }
        }
    }
}

/// The media files of the process, shared by its sessions.
#[derive(Default)]
pub struct MediaFiles(Mutex<Files>);

impl std::fmt::Debug for MediaFiles {
    /// How many files, not their contents.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("MediaFiles")
            .field("files", &self.lock().by_id.len())
            .finish_non_exhaustive()
    }
}

static MEDIA_FILES: LazyLock<MediaFiles> = LazyLock::new(MediaFiles::default);

/// The media files the server serves.
#[must_use]
pub fn media_files() -> &'static MediaFiles {
    &MEDIA_FILES
}

/// Media DOM requests cannot carry protocol headers. Give them a proof limited
/// to this media, session, epoch and tab; never expose the session resume ticket.
#[must_use]
pub fn media_url(session: Option<&str>, id: &str, extension: &str) -> String {
    let Some((session, replica)) = session.and_then(|session_id| {
        crate::session_replica::registered(session_id).map(|r| (session_id, r))
    }) else {
        return format!("/media/{id}{extension}");
    };
    let state = replica.lock();
    if state.tab.is_empty() || state.fault.is_some() {
        return String::new();
    }
    let scope = state.tree.revision().epoch;
    if replica.app.upgrade().is_some_and(|app| {
        app.http_options().payload_cache_policy == crate::PayloadCachePolicy::Public
    }) {
        return format!("/media/{scope}/{id}{extension}?s={session}");
    }
    let proof = media_proof(&replica.ticket, &scope, session, &state.tab, id);
    drop(state);
    format!("/media/{scope}/{id}{extension}?s={session}&g={proof}")
}

fn media_proof(ticket: &str, scope: &str, session: &str, tab: &str, id: &str) -> String {
    let key = blake3::derive_key("blitnoi media access proof v1", ticket.as_bytes());
    let mut hash = blake3::Hasher::new_keyed(&key);
    for value in [scope, session, tab, id] {
        hash.update(&u64::try_from(value.len()).unwrap_or(u64::MAX).to_le_bytes());
        hash.update(value.as_bytes());
    }
    hash.finalize().to_hex().to_string()
}

fn unavailable() -> Response {
    (
        StatusCode::NOT_FOUND,
        [(CACHE_CONTROL, "no-store")],
        "File not found",
    )
        .into_response()
}

/// Whether the page of `session` shows `scope`, and `proof` is the one its
/// URLs carry unless payloads are public.
fn scope_granted(
    replica: &crate::session_replica::Replica,
    scope: &str,
    session: &str,
    id: &str,
    proof: Option<&str>,
    policy: crate::PayloadCachePolicy,
) -> bool {
    let state = replica.lock();
    // A restored page keeps the URLs of the epoch its checkpoint was
    // saved in until its runtime's rebuild run replaces them; the same
    // session, ticket, tab, viewer and grants authorize them.
    let current = state.tree.revision().epoch;
    if (current != scope && state.previous_epoch.as_deref() != Some(scope))
        || state.fault.is_some()
        || state.tab.is_empty()
    {
        return false;
    }
    if policy == crate::PayloadCachePolicy::Public {
        return true;
    }
    let expected = media_proof(&replica.ticket, scope, session, &state.tab, id);
    drop(state);
    proof.is_some_and(|given| {
        constant_time_eq::constant_time_eq(given.as_bytes(), expected.as_bytes())
    })
}

/// Whether the request's `If-None-Match` names `etag`.
fn none_match(headers: &HeaderMap, etag: &str) -> bool {
    headers
        .get(axum::http::header::IF_NONE_MATCH)
        .and_then(|h| h.to_str().ok())
        .is_some_and(|value| {
            value.split(',').any(|tag| {
                let tag = tag.trim();
                tag == "*" || tag.strip_prefix("W/").unwrap_or(tag) == etag
            })
        })
}

async fn scoped_media(
    app: &Arc<App>,
    runner: &Arc<dyn ScriptRunner>,
    scope: &str,
    name: &str,
    query: &HashMap<String, String>,
    method: &Method,
    headers: &HeaderMap,
) -> Response {
    let id = file_id(name);
    let Some(session) = query.get("s") else {
        return unavailable();
    };
    if scope.len() > 128
        || session.len() > 128
        || id.len() != 64
        || !id.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return unavailable();
    }
    let Some(replica) = crate::session_replica::for_session(app, session) else {
        return unavailable();
    };
    let policy = app.http_options().payload_cache_policy;
    if policy != crate::PayloadCachePolicy::Public {
        let expected = crate::session::viewer_key_of_session(session);
        let viewer = crate::auth::viewer_of_request(
            runner,
            app.http_options().gateway.as_deref(),
            app.http_options().trusted_user_headers,
            headers,
        )
        .await;
        if viewer != expected || (app.http_options().auth_required && viewer.is_none()) {
            return unavailable();
        }
    }
    if !replica.owner_active() {
        return unavailable();
    }
    if !scope_granted(
        &replica,
        scope,
        session,
        id,
        query.get("g").map(String::as_str),
        policy,
    ) {
        return unavailable();
    }
    let viewer = if policy == crate::PayloadCachePolicy::Public {
        None
    } else {
        Some(crate::session::viewer_key_of_session(session))
    };
    if !media_files().granted(id, session, viewer.as_ref()) {
        return unavailable();
    }
    let etag = format!("\"{id}\"");
    let mut response = if none_match(headers, &etag) {
        StatusCode::NOT_MODIFIED.into_response()
    } else {
        let mut request = headers.clone();
        if method == Method::HEAD
            || headers
                .get(axum::http::header::IF_RANGE)
                .is_some_and(|h| h.as_bytes() != etag.as_bytes())
        {
            request.remove(RANGE);
        }
        let mut response = serve_file(media_files(), name, &request).await;
        if response.status() == StatusCode::NOT_FOUND {
            return unavailable();
        }
        if method == Method::HEAD {
            *response.body_mut() = Body::empty();
        }
        response
    };
    let cache = match policy {
        crate::PayloadCachePolicy::Private => "private, no-cache".to_owned(),
        crate::PayloadCachePolicy::Sensitive => "no-store".to_owned(),
        crate::PayloadCachePolicy::Public => format!(
            "public, max-age={}, immutable",
            app.http_options().payload_cache_max_age_secs
        ),
        crate::PayloadCachePolicy::PrivateFresh => format!(
            "private, max-age={}, immutable",
            app.http_options().payload_cache_max_age_secs
        ),
    };
    let h = response.headers_mut();
    h.insert(CACHE_CONTROL, header_value(&cache));
    h.insert(axum::http::header::ETAG, header_value(&etag));
    h.insert("referrer-policy", HeaderValue::from_static("no-referrer"));
    h.insert(
        "x-content-type-options",
        HeaderValue::from_static("nosniff"),
    );
    if policy != crate::PayloadCachePolicy::Public {
        h.insert(
            axum::http::header::VARY,
            HeaderValue::from_static("Cookie, Authorization"),
        );
    }
    response
}

/// A media file of a session's page, with its body, as a durable checkpoint
/// carries it (`docs/specs/session_protocol.md`, S-28 and S-31).
#[derive(Clone, prost::Message)]
pub(crate) struct CheckpointMedia {
    #[prost(string, tag = "1")]
    pub(crate) id: String,
    #[prost(string, tag = "2")]
    pub(crate) mimetype: String,
    #[prost(string, optional, tag = "3")]
    pub(crate) download_name: Option<String>,
    #[prost(string, repeated, tag = "4")]
    pub(crate) coordinates: Vec<String>,
    #[prost(bytes = "bytes", tag = "5")]
    pub(crate) data: Bytes,
}

impl MediaFiles {
    /// The media files the page of `session_id` shows, with their bodies,
    /// within `budget` bytes in all, in a stable order. A body that cannot be
    /// read, or that does not fit, is left out: the restored page then shows
    /// that file once its rebuilt runtime registers it again. Reads files and
    /// objects, outside the media lock: call it on a blocking thread.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "`places` borrows the files to the end of the block"
    )]
    pub(crate) fn checkpoint_media(&self, session_id: &str, budget: usize) -> Vec<CheckpointMedia> {
        let mut sources: Vec<(Arc<str>, Vec<String>, Arc<MediaFile>)> = {
            let files = self.lock();
            let Some(places) = files.refs.get(session_id) else {
                return Vec::new();
            };
            let mut by_id: HashMap<Arc<str>, Vec<String>> = HashMap::new();
            #[expect(clippy::iter_over_hash_type, reason = "the sources are sorted below")]
            for (coordinates, id) in places {
                by_id
                    .entry(Arc::clone(id))
                    .or_default()
                    .push(coordinates.clone());
            }
            by_id
                .into_iter()
                .filter_map(|(id, coordinates)| {
                    let file = Arc::clone(files.by_id.get(&id)?);
                    Some((id, coordinates, file))
                })
                .collect()
        };
        sources.sort_by(|a, b| a.0.cmp(&b.0));
        let mut used = 0_usize;
        let mut media = Vec::new();
        for (id, mut coordinates, file) in sources {
            coordinates.sort();
            let Ok(data) = file.source.read_all() else {
                continue;
            };
            if data.len() > budget.saturating_sub(used) {
                continue;
            }
            used = used.saturating_add(data.len());
            media.push(CheckpointMedia {
                id: id.to_string(),
                mimetype: file.mimetype.clone(),
                download_name: file.download_name.clone(),
                coordinates,
                data,
            });
        }
        media
    }

    /// Registers the media a checkpoint carried for the restored, replicated
    /// `session_id`, at the places that showed them: each body must have the
    /// identity it claims. Returns how many were kept.
    pub(crate) fn restore_media(&self, session_id: &str, media: Vec<CheckpointMedia>) -> usize {
        let viewer = crate::session::viewer_key_of_session(session_id);
        let mut kept = 0_usize;
        for item in media {
            if item.coordinates.is_empty()
                || item.coordinates.len() > 1024
                || item.id
                    != blitnoi_delta::media_content_id(
                        &item.data,
                        &item.mimetype,
                        item.download_name.as_deref(),
                    )
            {
                continue;
            }
            let file = Arc::new(MediaFile::new(
                MediaSource::Bytes(item.data),
                &item.mimetype,
                item.download_name.as_deref(),
                false,
            ));
            let mut files = self.lock();
            files.insert(&item.id, file);
            for coordinates in &item.coordinates {
                files.refer(&item.id, session_id, coordinates, viewer.clone());
            }
            drop(files);
            kept = kept.saturating_add(1);
        }
        kept
    }

    /// Keeps `content` as the file `file_id`, which `session_id` shows at
    /// `coordinates`. A `download_name` makes it a download saved under
    /// that name. Replicated sessions use a full content/serving-metadata hash;
    /// other sessions keep `file_id` unless it collides (see [`Self::kept_id`]).
    pub fn add(
        &self,
        file_id: &str,
        content: &[u8],
        mimetype: &str,
        download_name: Option<&str>,
        session_id: &str,
        coordinates: &str,
    ) -> String {
        let viewer = crate::session::viewer_key_of_session(session_id);
        let hashed;
        let file_id = if crate::session_replica::is_replicated(session_id) {
            hashed = content_id(content, mimetype, download_name);
            &hashed
        } else {
            file_id
        };
        let (file_id, kept) = self.kept_id(file_id, content, mimetype, download_name);
        if let Some(kept) = kept {
            if !crate::session_replica::is_replicated(session_id) {
                kept.unscoped.store(true, Ordering::Relaxed);
            }
            let mut files = self.lock();
            // Reference the file found under the same lock as a lookup, so
            // concurrent cleanup cannot remove it between the two; one
            // removed since the comparison is kept again.
            let identifier = files
                .by_id
                .get_key_value(file_id.as_str())
                .filter(|(_, file)| Arc::ptr_eq(file, &kept))
                .map(|(identifier, _)| Arc::clone(identifier));
            if identifier.is_none() {
                files.insert(&file_id, kept);
            }
            files.refer_with_identifier(&file_id, session_id, coordinates, identifier, viewer);
            drop(files);
            return file_id;
        }
        // Only a cache miss copies the content, outside the shared lock.
        let file = Arc::new(MediaFile::new(
            MediaSource::Bytes(Bytes::copy_from_slice(content)),
            mimetype,
            download_name,
            !crate::session_replica::is_replicated(session_id),
        ));
        let mut files = self.lock();
        files.insert(&file_id, file);
        files.refer(&file_id, session_id, coordinates, viewer);
        file_id
    }

    /// Keeps a download made on request, which no element refers to: it
    /// lasts until the second cleanup after. Returns the ID it is kept
    /// under, as [`Self::add`] does.
    pub fn add_unreferenced(
        &self,
        file_id: &str,
        content: &[u8],
        mimetype: &str,
        download_name: Option<&str>,
    ) -> String {
        self.keep_unreferenced(file_id, content, mimetype, download_name, true)
    }

    fn keep_unreferenced(
        &self,
        file_id: &str,
        content: &[u8],
        mimetype: &str,
        download_name: Option<&str>,
        unscoped: bool,
    ) -> String {
        let (file_id, kept) = self.kept_id(file_id, content, mimetype, download_name);
        // A large content is copied out of the lock: under it, it would
        // hold up every other session's media, and every request for one.
        let file = kept.unwrap_or_else(|| {
            Arc::new(MediaFile::new(
                MediaSource::Bytes(Bytes::copy_from_slice(content)),
                mimetype,
                download_name,
                unscoped,
            ))
        });
        if unscoped {
            file.unscoped.store(true, Ordering::Relaxed);
        }
        self.lock().insert(&file_id, file);
        file_id
    }

    /// Register a deferred result with the producing session's identity policy.
    /// The callable's random handle remains separate from its immutable result.
    pub fn add_unreferenced_for_session(
        &self,
        file_id: &str,
        content: &[u8],
        mimetype: &str,
        download_name: Option<&str>,
        session_id: &str,
    ) -> String {
        let hashed;
        let file_id = if crate::session_replica::is_replicated(session_id) {
            hashed = content_id(content, mimetype, download_name);
            &hashed
        } else {
            file_id
        };
        let id = self.keep_unreferenced(
            file_id,
            content,
            mimetype,
            download_name,
            !crate::session_replica::is_replicated(session_id),
        );
        self.show_to_session(&id, session_id);
        id
    }

    /// The ID `content` is kept under, and the file kept with that content
    /// already, if any. The ID is `file_id`, which the content's sample
    /// identifies, as in Streamlit: a large file's bytes outside the sample
    /// do not count (`_calculate_file_id`), so another content can have its
    /// ID. Each file is compared with what is kept: a content that differs
    /// gets an ID of its whole bytes and serving metadata instead, so that no
    /// file is ever served for another. The comparison is made out of the lock, on the file
    /// found, which it keeps alive.
    fn kept_id(
        &self,
        file_id: &str,
        content: &[u8],
        mimetype: &str,
        download_name: Option<&str>,
    ) -> (String, Option<Arc<MediaFile>>) {
        let found = self.lock().by_id.get(file_id).cloned();
        let Some(found) = found else {
            return (file_id.to_owned(), None);
        };
        if has_content(&found, content, mimetype, download_name) {
            return (file_id.to_owned(), Some(found));
        }
        let whole_id = content_id(content, mimetype, download_name);
        let whole = self.lock().by_id.get(whole_id.as_str()).cloned();
        let kept = whole.filter(|file| has_content(file, content, mimetype, download_name));
        (whole_id, kept)
    }

    /// Keeps a file whose bytes stay where `source` says, which `session_id`
    /// shows at `coordinates` (Blitnoï extension).
    pub fn add_source(
        &self,
        file_id: &str,
        source: MediaSource,
        mimetype: &str,
        download_name: Option<&str>,
        session_id: &str,
        coordinates: &str,
    ) {
        let viewer = crate::session::viewer_key_of_session(session_id);
        let mut files = self.lock();
        files.insert(
            file_id,
            Arc::new(MediaFile::new(
                source,
                mimetype,
                download_name,
                !crate::session_replica::is_replicated(session_id),
            )),
        );
        files.refer(file_id, session_id, coordinates, viewer);
    }

    /// Capture file/object sources for replicated sessions before publishing.
    /// Other sessions keep streaming from their original source.
    ///
    /// # Errors
    /// Returns source I/O or snapshot admission failures without registration.
    pub fn add_source_for_session(
        &self,
        file_id: &str,
        source: MediaSource,
        mimetype: &str,
        download_name: Option<&str>,
        session_id: &str,
        coordinates: &str,
    ) -> io::Result<String> {
        let (id, source, mime) = if crate::session_replica::is_replicated(session_id) {
            capture_source(source, mimetype, download_name)?
        } else {
            (file_id.to_owned(), source, mimetype.to_owned())
        };
        self.add_source(&id, source, &mime, download_name, session_id, coordinates);
        Ok(id)
    }

    /// Capture and register a deferred source under its producing session.
    ///
    /// # Errors
    /// Returns source I/O or snapshot admission failures without registration.
    pub fn add_unreferenced_source_for_session(
        &self,
        file_id: &str,
        source: MediaSource,
        mimetype: &str,
        download_name: Option<&str>,
        session_id: Option<&str>,
    ) -> io::Result<String> {
        let (id, source, mime) = if session_id.is_some_and(crate::session_replica::is_replicated) {
            capture_source(source, mimetype, download_name)?
        } else {
            (file_id.to_owned(), source, mimetype.to_owned())
        };
        if let Some(session) = session_id {
            self.show_to_session(&id, session);
        }
        self.lock().insert(
            &id,
            Arc::new(MediaFile::new(
                source,
                &mime,
                download_name,
                !session_id.is_some_and(crate::session_replica::is_replicated),
            )),
        );
        Ok(id)
    }

    /// Keeps a download made on request whose bytes stay where `source`
    /// says, which no element refers to (Blitnoï extension).
    pub fn add_unreferenced_source(
        &self,
        file_id: &str,
        source: MediaSource,
        mimetype: &str,
        download_name: Option<&str>,
    ) {
        self.lock().insert(
            file_id,
            Arc::new(MediaFile::new(source, mimetype, download_name, true)),
        );
    }

    /// Records that `session_id` shows `file_id` at `coordinates`, for a
    /// download whose file is only made when clicked.
    pub fn add_reference(&self, file_id: &str, session_id: &str, coordinates: &str) {
        let viewer = crate::session::viewer_key_of_session(session_id);
        self.lock().refer(file_id, session_id, coordinates, viewer);
    }

    /// Records that the viewer of `session_id` was given `file_id`, a
    /// download made on request, which no element refers to.
    pub fn show_to_session(&self, file_id: &str, session_id: &str) {
        let viewer = crate::session::viewer_key_of_session(session_id);
        self.lock().show_to_session(file_id, session_id, viewer);
    }

    /// Who may get `file_id`: `None` for anyone with its URL, as a session
    /// of no one showed it, or none recorded who saw it; else the keys of
    /// the viewers it was shown to.
    pub fn viewers(&self, file_id: &str) -> Option<HashSet<Arc<str>>> {
        self.lock()
            .viewers
            .get(file_id)
            .and_then(|viewers| (!viewers.anyone).then(|| viewers.keys.clone()))
    }

    fn served_unscoped(&self, id: &str) -> bool {
        self.lock()
            .by_id
            .get(id)
            .is_some_and(|file| file.unscoped.load(Ordering::Relaxed))
    }

    /// Whether `session` was granted `id`, for `viewer` when one is checked:
    /// the grant must have been made for that same viewer.
    fn granted(&self, id: &str, session: &str, viewer: Option<&Option<Arc<str>>>) -> bool {
        let files = self.lock();
        files.by_id.contains_key(id)
            && files.viewers.get(id).is_some_and(|viewers| {
                viewers
                    .sessions
                    .get(session)
                    .is_some_and(|granted| viewer.is_none_or(|viewer| granted == viewer))
            })
    }

    /// Whether a session refers to `file_id`.
    pub fn is_shown(&self, file_id: &str) -> bool {
        self.lock().shown.contains_key(file_id)
    }

    /// Forgets which files `session_id` shows, for a new run or a session
    /// that ended. The files stay until [`Self::remove_orphaned_files`].
    pub fn clear_session_refs(&self, session_id: &str) {
        self.lock().clear_session_refs(session_id);
    }

    /// Deletes the files no session shows; downloads go at the second time.
    pub fn remove_orphaned_files(&self) {
        let mut files = self.lock();
        if files.orphaned.is_empty() {
            return;
        }
        let Files {
            by_id,
            orphaned,
            marked_for_delete,
            viewers,
            ..
        } = &mut *files;
        let mut removed = Vec::new();
        // Replace the set so its capacity does not grow with past sessions.
        #[expect(
            clippy::iter_over_hash_type,
            reason = "each file is decided on its own, in any order"
        )]
        for id in std::mem::take(orphaned) {
            let Some(file) = by_id.get(&id) else {
                continue;
            };
            if file.download_name.is_none() || marked_for_delete.remove(&id) {
                viewers.remove(&id);
                removed.push(by_id.remove(&id));
            } else {
                marked_for_delete.insert(Arc::clone(&id));
                orphaned.insert(id);
            }
        }
        // Large buffers and object stores are released outside the shared lock.
        drop(files);
        drop(removed);
    }

    /// The memory each file takes, for `/_stcore/metrics`.
    pub(crate) fn memory_stats(&self) -> Vec<crate::metrics::CacheStat> {
        self.lock()
            .by_id
            .values()
            .filter_map(|file| match &file.source {
                MediaSource::Bytes(content) => Some(crate::metrics::CacheStat {
                    category_name: "st_memory_media_file_storage".to_owned(),
                    cache_name: String::new(),
                    byte_length: u64::try_from(content.len()).unwrap_or(u64::MAX),
                }),
                // Files and objects stay where they are.
                MediaSource::File(_) | MediaSource::Snapshot(_) | MediaSource::Object { .. } => {
                    None
                }
            })
            .collect()
    }

    /// The source, type and download name of the file `file_id`, as the
    /// media endpoint serves it and a snapshot of a page holds it.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the fields are cloned under the lock"
    )]
    pub fn get(&self, file_id: &str) -> Option<(MediaSource, String, Option<String>)> {
        let files = self.lock();
        let file = files.by_id.get(file_id)?;
        Some((
            file.source.clone(),
            file.mimetype.clone(),
            file.download_name.clone(),
        ))
    }

    fn lock(&self) -> MutexGuard<'_, Files> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// Whether `file` holds `content`, in memory: a file on disk or in a
/// store is never one of bytes given.
fn has_content(
    file: &MediaFile,
    content: &[u8],
    mimetype: &str,
    download_name: Option<&str>,
) -> bool {
    file.mimetype == mimetype
        && file.download_name.as_deref() == download_name
        && matches!(&file.source, MediaSource::Bytes(kept) if kept.as_ref() == content)
}

/// Serves a media file, whole or the range of bytes the browser asks for,
/// as Streamlit does for audio and video; downloads come as attachments.
pub(crate) async fn serve(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    Path(name): Path<String>,
    query: Result<Query<HashMap<String, String>>, axum::extract::rejection::QueryRejection>,
    method: Method,
    headers: HeaderMap,
) -> Response {
    if let Some((scope, file)) = name.split_once('/') {
        let Ok(Query(query)) = query else {
            return unavailable();
        };
        let mut response =
            scoped_media(&app, &runner, scope, file, &query, &method, &headers).await;
        if (response.status().is_success() || response.status() == StatusCode::NOT_MODIFIED)
            && let Some(origin) = app.http_options().cors_origin(headers.get(ORIGIN))
        {
            response
                .headers_mut()
                .insert(ACCESS_CONTROL_ALLOW_ORIGIN, origin);
        }
        return response;
    }
    if !media_files().served_unscoped(file_id(&name)) {
        return unavailable();
    }
    // A file shown to viewers who signed in is theirs alone: anyone else
    // finds nothing there.
    let viewers = media_files().viewers(file_id(&name));
    if let Some(viewers) = &viewers
        && !crate::auth::viewer_of_request(
            &runner,
            app.http_options().gateway.as_deref(),
            app.http_options().trusted_user_headers,
            &headers,
        )
        .await
        .is_some_and(|viewer| viewers.contains(&viewer))
    {
        return (StatusCode::NOT_FOUND, "File not found").into_response();
    }
    let mut response = serve_file(media_files(), &name, &headers).await;
    // Nor does a cache between give it to anyone else: the cookie that
    // names the viewer keeps no shared cache from storing it.
    if viewers.is_some() {
        response
            .headers_mut()
            .insert(CACHE_CONTROL, HeaderValue::from_static("private, no-store"));
    }
    // As in Streamlit, files found get the CORS header its options call for.
    if response.status().is_success()
        && let Some(origin) = app.http_options().cors_origin(headers.get(ORIGIN))
    {
        response
            .headers_mut()
            .insert(ACCESS_CONTROL_ALLOW_ORIGIN, origin);
    }
    response
}

async fn serve_file(files: &MediaFiles, name: &str, headers: &HeaderMap) -> Response {
    let not_found = || (StatusCode::NOT_FOUND, "File not found").into_response();
    let Some((source, mimetype, download_name)) = files.get(file_id(name)) else {
        return not_found();
    };
    let Some((total, mimetype)) = describe(&source, mimetype).await else {
        return not_found();
    };
    let mut response_headers = HeaderMap::new();
    if let Some(saved_as) = download_name {
        response_headers.insert(CONTENT_DISPOSITION, content_disposition(&saved_as));
    }
    // The type is the app's: the browser does not guess another.
    response_headers.insert(
        axum::http::header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    response_headers.insert(ACCEPT_RANGES, HeaderValue::from_static("bytes"));
    let range = headers.get(RANGE).map(|value| value.to_str().unwrap_or(""));
    let (status, start, stop) = match range {
        None => (StatusCode::OK, 0, total),
        Some(range) => {
            let Some((start, end)) = parse_range(range, total) else {
                return (
                    StatusCode::RANGE_NOT_SATISFIABLE,
                    [(CONTENT_RANGE, format!("bytes */{total}"))],
                    "Invalid range",
                )
                    .into_response();
            };
            let content_range = format!("bytes {start}-{end}/{total}");
            response_headers.insert(CONTENT_RANGE, header_value(&content_range));
            // parse_range keeps `end` below `total`: the stop never saturates.
            (StatusCode::PARTIAL_CONTENT, start, end.saturating_add(1))
        }
    };
    let body = match source {
        MediaSource::Bytes(content) => Body::from(content.slice(start..stop)),
        MediaSource::File(path) => file_body(path, start, stop),
        MediaSource::Snapshot(snapshot) => {
            let body = file_body(snapshot.path.clone(), start, stop);
            Body::from_stream(body.into_data_stream().map(move |chunk| {
                // Retain the private spool even if all page references vanish.
                let _lease = &snapshot;
                chunk
            }))
        }
        MediaSource::Object { store, path } => object_body(store, path, start, stop).await,
    };
    response_headers.insert(
        CONTENT_LENGTH,
        header_value(&stop.saturating_sub(start).to_string()),
    );
    response_headers.insert(CONTENT_TYPE, header_value(&content_type(&mimetype)));
    (status, response_headers, body).into_response()
}

/// The size of a file's content, and its type: the one given, or for an
/// object given none, the store's or its name's. `None` when the file or
/// the object is gone.
async fn describe(source: &MediaSource, mimetype: String) -> Option<(usize, String)> {
    match source {
        MediaSource::Bytes(content) => Some((content.len(), mimetype)),
        MediaSource::File(path) => {
            let size = tokio::fs::metadata(path).await.ok()?.len();
            Some((usize::try_from(size).ok()?, mimetype))
        }
        MediaSource::Snapshot(snapshot) => Some((usize::try_from(snapshot.size).ok()?, mimetype)),
        MediaSource::Object { store, path } => {
            let meta = store.stat_async(path).await.ok()?;
            let mimetype = if mimetype.is_empty() {
                meta.content_type.unwrap_or_else(|| {
                    mime_guess::from_path(path)
                        .first_or_octet_stream()
                        .to_string()
                })
            } else {
                mimetype
            };
            Some((usize::try_from(meta.size).ok()?, mimetype))
        }
    }
}

/// How much of a file on disk one read takes, as the response goes out.
const FILE_CHUNK: usize = 1 << 20;

/// The bytes of a file from `start` to `stop`, read as they are sent.
fn file_body(path: PathBuf, start: usize, stop: usize) -> Body {
    let state = (path, None::<std::fs::File>, start, stop);
    Body::from_stream(stream::unfold(
        state,
        |(file_path, open_file, position, end)| async move {
            if position >= end {
                return None;
            }
            // Read directly into the response buffer on a blocking worker:
            // tokio::fs::File would first fill its own buffer and copy it.
            // One bounded read per poll preserves backpressure and releases
            // the worker between chunks, even when the browser reads slowly.
            let read_path = file_path.clone();
            let read = tokio::task::spawn_blocking(move || {
                let mut file = if let Some(open) = open_file {
                    open
                } else {
                    let mut opened = std::fs::File::open(read_path)?;
                    if position != 0 {
                        opened.seek(io::SeekFrom::Start(
                            u64::try_from(position).unwrap_or(u64::MAX),
                        ))?;
                    }
                    opened
                };
                // Below `end`, checked above: the subtraction never saturates.
                let length = FILE_CHUNK.min(end.saturating_sub(position));
                let mut buffer = vec![0; length];
                let read = loop {
                    match file.read(&mut buffer) {
                        Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                        result => break result?,
                    }
                };
                buffer.truncate(read);
                if buffer.is_empty() {
                    return Err(io::Error::new(
                        io::ErrorKind::UnexpectedEof,
                        "the file got shorter",
                    ));
                }
                Ok((file, Bytes::from(buffer)))
            })
            .await
            .unwrap_or_else(|error| Err(io::Error::other(error)));
            match read {
                Ok((file, buffer)) => {
                    let next = position.saturating_add(buffer.len());
                    Some((Ok(buffer), (file_path, Some(file), next, end)))
                }
                Err(error) => Some((Err(error), (file_path, None, end, end))),
            }
        },
    ))
}

/// Streams the requested range through one storage read. Polling follows the
/// HTTP consumer, so a slow browser does not collect the object in memory.
async fn object_body(store: Store, path: String, start: usize, stop: usize) -> Body {
    if start == stop {
        return Body::empty();
    }
    let offset = u64::try_from(start).unwrap_or(u64::MAX);
    let wanted = stop.saturating_sub(start);
    let length = u64::try_from(wanted).unwrap_or(u64::MAX);
    let reader = match store.stream_range_async(&path, offset, length).await {
        Ok(reader) => reader,
        Err(error) => {
            return Body::from_stream(stream::once(async move {
                Err::<Bytes, _>(io::Error::other(error.message))
            }));
        }
    };
    Body::from_stream(stream::unfold(
        (reader, wanted),
        |(mut reader, remaining)| async move {
            if remaining == 0 {
                return None;
            }
            loop {
                match reader.next().await {
                    Some(Ok(chunk)) if chunk.is_empty() => {}
                    Some(Ok(chunk)) => {
                        let taken = chunk.len().min(remaining);
                        return Some((
                            Ok(chunk.slice(..taken)),
                            (reader, remaining.saturating_sub(taken)),
                        ));
                    }
                    None => {
                        return Some((
                            Err(io::Error::new(
                                io::ErrorKind::UnexpectedEof,
                                "the object got shorter",
                            )),
                            (reader, 0),
                        ));
                    }
                    // Do not expose the transport's request context or credentials.
                    Some(Err(_)) => {
                        return Some((
                            Err(io::Error::other("Reading the object failed")),
                            (reader, 0),
                        ));
                    }
                }
            }
        },
    ))
}

pub(crate) async fn preflight(State(app): State<Arc<App>>, headers: HeaderMap) -> Response {
    let mut response = StatusCode::NO_CONTENT.into_response();
    if let Some(origin) = app.http_options().cors_origin(headers.get(ORIGIN)) {
        response
            .headers_mut()
            .insert(ACCESS_CONTROL_ALLOW_ORIGIN, origin);
    }
    response
}

fn header_value(value: &str) -> HeaderValue {
    HeaderValue::from_str(value).unwrap_or_else(|_| HeaderValue::from_static(""))
}

/// Whether `byte` goes as is in a quoted `filename`: printable Latin-1,
/// without the quote and the backslash that would end or escape the string.
const fn quotable(byte: u8) -> bool {
    matches!(byte, b' '..=b'~' | 0xA0..=0xFF) && byte != b'"' && byte != b'\\'
}

/// `attachment` with the file's name: as is if Latin-1 can write it, which
/// is how headers go out, and percent-encoded UTF-8 otherwise.
///
/// The name comes from the app, and maybe from a viewer through it: a
/// control character, a quote or a backslash sends it percent-encoded, and
/// the header always says `attachment`, so that no name can have the
/// browser show the file in the page instead of saving it.
fn content_disposition(name: &str) -> HeaderValue {
    // Each character is one Latin-1 byte.
    if let Ok(latin1) = name
        .chars()
        .map(u8::try_from)
        .collect::<Result<Vec<u8>, _>>()
        && latin1.iter().copied().all(quotable)
    {
        let mut value = b"attachment; filename=\"".to_vec();
        value.extend(latin1);
        value.push(b'"');
        return HeaderValue::from_bytes(&value)
            .unwrap_or_else(|_| HeaderValue::from_static("attachment"));
    }
    let mut quoted = String::new();
    for byte in name.bytes() {
        // Python's `urllib.parse.quote` keeps these.
        if byte.is_ascii_alphanumeric() || b"_.-~/".contains(&byte) {
            quoted.push(char::from(byte));
        } else {
            #[expect(
                clippy::let_underscore_must_use,
                reason = "writing to a String cannot fail"
            )]
            let _ = write!(quoted, "%{byte:02X}");
        }
    }
    HeaderValue::from_str(&format!("attachment; filename*=utf-8''{quoted}"))
        .unwrap_or_else(|_| HeaderValue::from_static("attachment"))
}

/// The file ID in a file name: the name without its extension, as Python's
/// `os.path.splitext` takes it.
fn file_id(name: &str) -> &str {
    let base = name.rsplit_once('/').map_or(name, |(_, base)| base);
    let stripped = base.trim_start_matches('.');
    stripped
        .rsplit_once('.')
        .and_then(|(_, extension)| name.strip_suffix(extension)?.strip_suffix('.'))
        .unwrap_or(name)
}

/// The `Content-Type` Starlette gives a file of this type.
fn content_type(mimetype: &str) -> String {
    if mimetype.is_empty() {
        "text/plain; charset=utf-8".to_owned()
    } else if mimetype.starts_with("text/") && !mimetype.contains("charset=") {
        format!("{mimetype}; charset=utf-8")
    } else {
        mimetype.to_owned()
    }
}

/// The first and last bytes a `Range` header asks for, as Streamlit reads
/// it; `None` when the range cannot be served.
fn parse_range(header: &str, total: usize) -> Option<(usize, usize)> {
    // An empty file has no last byte, and no range of it can be served.
    let last = total.checked_sub(1)?;
    let (units, spec) = header.split_once('=')?;
    if !units.trim().eq_ignore_ascii_case("bytes") || spec.contains(',') {
        return None;
    }
    let spec = spec.trim();
    if let Some(suffix) = spec.strip_prefix('-') {
        let suffix: usize = suffix.trim().parse().ok()?;
        if suffix == 0 {
            return None;
        }
        return Some((total.saturating_sub(suffix), last));
    }
    let (start, end) = spec.split_once('-').unwrap_or((spec, ""));
    let start: usize = start.trim().parse().ok()?;
    if start >= total {
        return None;
    }
    if end.is_empty() {
        return Some((start, last));
    }
    let end: usize = end.trim().parse().ok()?;
    if end < start {
        return None;
    }
    Some((start, end.min(last)))
}

#[cfg(test)]
mod tests {
    use axum::body::to_bytes;

    use super::*;

    fn range_headers(range: Option<&str>) -> HeaderMap {
        let mut headers = HeaderMap::new();
        if let Some(range) = range {
            headers.insert(RANGE, HeaderValue::from_str(range).unwrap());
        }
        headers
    }

    /// A file kept in memory, which is served at once.
    fn fetch(files: &MediaFiles, name: &str, range: Option<&str>) -> Response {
        futures_util::FutureExt::now_or_never(serve_file(files, name, &range_headers(range)))
            .expect("files in memory are served at once")
    }

    async fn fetch_async(files: &MediaFiles, name: &str, range: Option<&str>) -> Response {
        serve_file(files, name, &range_headers(range)).await
    }

    fn header<'a>(response: &'a Response, name: &str) -> &'a [u8] {
        response.headers()[name].as_bytes()
    }

    async fn body(response: Response) -> Bytes {
        to_bytes(response.into_body(), usize::MAX).await.unwrap()
    }

    #[tokio::test]
    async fn serves_files_whole_or_by_range() {
        let files = &MediaFiles::default();
        files.add("whole", b"0123456789", "video/mp4", None, "s1", "[0, 0]");

        let response = fetch(files, "whole.mp4", None);
        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(header(&response, "content-type"), b"video/mp4");
        assert_eq!(header(&response, "accept-ranges"), b"bytes");
        assert!(response.headers().get(CONTENT_DISPOSITION).is_none());
        assert_eq!(body(response).await, "0123456789");

        let partial = fetch(files, "whole.mp4", Some("bytes=2-4"));
        assert_eq!(partial.status(), StatusCode::PARTIAL_CONTENT);
        assert_eq!(header(&partial, "content-range"), b"bytes 2-4/10");
        assert_eq!(body(partial).await, "234");

        let suffix = fetch(files, "whole.mp4", Some("bytes=-3"));
        assert_eq!(body(suffix).await, "789");
        let open_ended = fetch(files, "whole.mp4", Some("bytes=8-"));
        assert_eq!(body(open_ended).await, "89");

        let unsatisfiable = fetch(files, "whole.mp4", Some("bytes=20-30"));
        assert_eq!(unsatisfiable.status(), StatusCode::RANGE_NOT_SATISFIABLE);
        assert_eq!(header(&unsatisfiable, "content-range"), b"bytes */10");
    }

    #[tokio::test]
    async fn text_files_get_a_charset() {
        let files = &MediaFiles::default();
        files.add("subs", b"WEBVTT", "text/vtt", None, "s2", "[0, 0]");

        let response = fetch(files, "subs.vtt", None);

        assert_eq!(
            header(&response, "content-type"),
            b"text/vtt; charset=utf-8"
        );
    }

    #[tokio::test]
    async fn downloads_come_as_attachments() {
        let files = &MediaFiles::default();
        files.add(
            "latin",
            b"a",
            "text/csv",
            Some("résumé.csv"),
            "s3",
            "[0, 0]",
        );
        files.add("utf8", b"b", "text/csv", Some("данные.csv"), "s3", "[0, 1]");

        let response = fetch(files, "latin.csv", None);
        assert_eq!(
            header(&response, "content-disposition"),
            b"attachment; filename=\"r\xe9sum\xe9.csv\""
        );
        let utf8 = fetch(files, "utf8.csv", None);
        assert_eq!(
            header(&utf8, "content-disposition"),
            b"attachment; filename*=utf-8''%D0%B4%D0%B0%D0%BD%D0%BD%D1%8B%D0%B5.csv"
        );
        assert_eq!(header(&response, "x-content-type-options"), b"nosniff");
    }

    #[test]
    fn no_name_turns_a_download_into_a_page() {
        // A control character used to make the header invalid, and the
        // empty one sent instead let the browser show the file inline.
        for (name, expected) in [
            ("a\n.html", "attachment; filename*=utf-8''a%0A.html"),
            (
                "a\r\nX-Evil: 1",
                "attachment; filename*=utf-8''a%0D%0AX-Evil%3A%201",
            ),
            ("a\0b", "attachment; filename*=utf-8''a%00b"),
            ("a\u{7f}b", "attachment; filename*=utf-8''a%7Fb"),
            ("a\u{85}b", "attachment; filename*=utf-8''a%C2%85b"),
            (
                "x\"; filename=\"evil.html",
                "attachment; filename*=utf-8''x%22%3B%20filename%3D%22evil.html",
            ),
            ("a\\b.txt", "attachment; filename*=utf-8''a%5Cb.txt"),
            ("plain name.txt", "attachment; filename=\"plain name.txt\""),
        ] {
            assert_eq!(content_disposition(name), expected, "{name:?}");
        }
    }

    #[tokio::test]
    async fn files_go_once_no_session_shows_them() {
        let files = &MediaFiles::default();
        files.add("kept", b"a", "image/png", None, "s4", "[0, 0]");
        files.add("dropped", b"b", "image/png", None, "s4", "[0, 1]");
        files.add(
            "download",
            b"c",
            "text/plain",
            Some("c.txt"),
            "s4",
            "[0, 2]",
        );

        // A new run shows only the first file.
        files.clear_session_refs("s4");
        files.add("kept", b"a", "image/png", None, "s4", "[0, 0]");
        assert_eq!(fetch(files, "dropped.png", None).status(), StatusCode::OK);
        files.remove_orphaned_files();

        assert_eq!(fetch(files, "kept.png", None).status(), StatusCode::OK);
        assert_eq!(
            fetch(files, "dropped.png", None).status(),
            StatusCode::NOT_FOUND
        );
        // Downloads last one more cleanup.
        assert_eq!(fetch(files, "download.txt", None).status(), StatusCode::OK);
        files.remove_orphaned_files();
        assert_eq!(
            fetch(files, "download.txt", None).status(),
            StatusCode::NOT_FOUND
        );

        files.clear_session_refs("s4");
        files.remove_orphaned_files();
        assert_eq!(
            fetch(files, "kept.png", None).status(),
            StatusCode::NOT_FOUND
        );
    }

    #[test]
    fn a_place_showing_another_file_lets_the_first_go() {
        let files = &MediaFiles::default();
        files.add("first", b"a", "image/png", None, "s6", "[0, 0]");
        files.add("first", b"a", "image/png", None, "s6", "[0, 1]");

        files.add("second", b"b", "image/png", None, "s6", "[0, 0]");
        assert!(files.is_shown("first"));
        files.add("second", b"b", "image/png", None, "s6", "[0, 1]");

        assert!(!files.is_shown("first"));
        assert!(files.is_shown("second"));
        files.clear_session_refs("s6");
        assert!(!files.is_shown("second"));
    }

    #[expect(
        clippy::significant_drop_tightening,
        reason = "the identifiers borrow the maps under the lock"
    )]
    #[test]
    fn media_identifiers_share_storage_and_leave_with_their_last_owner() {
        let files = MediaFiles::default();
        files.add_reference("deferred", "first", "[0]");
        files.add_reference("deferred", "second", "[0]");
        files.add("deferred", b"pixels", "image/png", None, "second", "[1]");
        let weak = {
            let locked = files.lock();
            let (identifier, _) = locked.by_id.get_key_value("deferred").unwrap();
            assert!(Arc::ptr_eq(identifier, &locked.refs["first"]["[0]"]));
            assert!(Arc::ptr_eq(identifier, &locked.refs["second"]["[0]"]));
            assert!(Arc::ptr_eq(identifier, &locked.refs["second"]["[1]"]));
            Arc::downgrade(identifier)
        };
        files.clear_session_refs("first");
        files.remove_orphaned_files();
        assert!(weak.upgrade().is_some());
        files.clear_session_refs("second");
        files.remove_orphaned_files();
        assert!(weak.upgrade().is_none());

        files.add_unreferenced("download", b"report", "text/plain", Some("report.txt"));
        let download = {
            let locked = files.lock();
            Arc::downgrade(locked.by_id.get_key_value("download").unwrap().0)
        };
        files.remove_orphaned_files();
        {
            let locked = files.lock();
            let identifier = download.upgrade().unwrap();
            assert!(Arc::ptr_eq(
                &identifier,
                locked.orphaned.get("download").unwrap()
            ));
            assert!(Arc::ptr_eq(
                &identifier,
                locked.marked_for_delete.get("download").unwrap()
            ));
        }
        files.remove_orphaned_files();
        assert!(download.upgrade().is_none());
    }

    #[test]
    fn references_can_come_before_files() {
        let files = &MediaFiles::default();
        files.add_reference("deferred", "s5", "[0, 0]");

        assert!(files.is_shown("deferred"));
        files.clear_session_refs("s5");
        assert!(!files.is_shown("deferred"));
    }

    #[test]
    fn an_existing_file_survives_cleanup_between_lookup_and_insertion() {
        let files = MediaFiles::default();
        files.add("image", b"pixels", "image/png", None, "old", "[0]");

        // Additions compare existing files outside the lock, while another
        // session may clean them up.
        let (id, prepared) = files.kept_id("image", b"pixels", "image/png", None);
        assert_eq!(id, "image");
        let prepared = prepared.expect("the same content");
        files.clear_session_refs("old");
        files.remove_orphaned_files();
        assert!(files.get("image").is_none());
        {
            let mut locked = files.lock();
            locked.insert("image", prepared);
            locked.refer("image", "new", "[0]", None);
        }
        files.remove_orphaned_files();

        let (source, _, _) = files.get("image").expect("the new session's file survived");
        assert_eq!(source.read_all().unwrap(), "pixels");
    }

    #[test]
    fn shared_files_last_until_the_final_reference_goes() {
        let files = MediaFiles::default();
        files.add("image", b"pixels", "image/png", None, "first", "[0]");
        files.add("image", b"pixels", "image/png", None, "second", "[0]");
        files.add_reference("image", "second", "[1]");
        files.clear_session_refs("first");
        files.add("other", b"other", "image/png", None, "second", "[0]");
        files.remove_orphaned_files();
        assert!(files.get("image").is_some());

        files.add("other", b"other", "image/png", None, "second", "[1]");
        files.remove_orphaned_files();
        assert!(files.get("image").is_none());
        assert!(files.get("other").is_some());
    }

    #[test]
    fn repeated_references_to_one_place_do_not_keep_a_file_alive() {
        let files = MediaFiles::default();
        // Deferred references and cached replays both repeat registrations.
        for _ in 0..10 {
            files.add_reference("image", "first", "[0]");
        }
        for _ in 0..10 {
            files.add("image", b"pixels", "image/png", None, "first", "[0]");
        }
        files.add("image", b"pixels", "image/png", None, "second", "[0]");
        files.clear_session_refs("first");
        files.remove_orphaned_files();
        assert!(files.get("image").is_some());
        files.clear_session_refs("second");
        files.remove_orphaned_files();
        assert!(!files.is_shown("image"));
        assert!(files.get("image").is_none());
    }

    #[test]
    fn a_cached_download_is_revived_without_replacing_its_content() {
        let files = MediaFiles::default();
        files.add_unreferenced("download", b"report", "text/plain", Some("report.txt"));
        files.remove_orphaned_files();

        // Re-registering the same content and serving metadata revives it.
        let kept = files.add(
            "download",
            b"report",
            "text/plain",
            Some("report.txt"),
            "session",
            "[0]",
        );
        assert_eq!(kept, "download");
        files.remove_orphaned_files();
        let (source, mimetype, name) = files.get("download").unwrap();
        assert_eq!(source.read_all().unwrap(), "report");
        assert_eq!(mimetype, "text/plain");
        assert_eq!(name.as_deref(), Some("report.txt"));

        files.clear_session_refs("session");
        files.remove_orphaned_files();
        assert!(files.get("download").is_some());
        files.remove_orphaned_files();
        assert!(files.get("download").is_none());
    }

    #[test]
    fn a_file_is_served_to_whom_it_was_shown() {
        let files = MediaFiles::default();
        files.add("private", b"a", "image/png", None, "s1", "[0]");
        let alice: Arc<str> = Arc::from("alice");
        let bob: Arc<str> = Arc::from("bob");
        {
            let mut locked = files.lock();
            // Sessions that no browser opened have no viewer: shown alike.
            locked.viewers.clear();
            locked.refer("private", "alice", "[0]", Some(Arc::clone(&alice)));
            locked.refer("private", "bob", "[1]", Some(Arc::clone(&bob)));
        }
        assert_eq!(
            files.viewers("private"),
            Some(HashSet::from([Arc::clone(&alice), bob]))
        );
        // Once a session of no one showed it, it is anyone's.
        files.add_reference("private", "anonymous", "[0]");
        assert_eq!(files.viewers("private"), None);

        // A download made on request is its session's viewer's.
        files.add_unreferenced("download", b"r", "text/plain", Some("r.txt"));
        assert_eq!(files.viewers("download"), None);
        files.lock().show_to("download", Some(Arc::clone(&alice)));
        assert_eq!(files.viewers("download"), Some(HashSet::from([alice])));

        // Who saw a file is forgotten with it.
        for session in ["s1", "alice", "bob", "anonymous"] {
            files.clear_session_refs(session);
        }
        files.remove_orphaned_files();
        files.remove_orphaned_files();
        assert!(files.lock().viewers.is_empty());
    }

    #[test]
    fn a_deferred_download_never_made_leaves_no_viewers() {
        let files = MediaFiles::default();
        files
            .lock()
            .refer("deferred", "s", "[0]", Some(Arc::from("alice")));
        files.clear_session_refs("s");
        assert!(files.lock().viewers.is_empty());
    }

    #[test]
    fn another_content_under_a_kept_id_gets_an_id_of_its_own() {
        let files = MediaFiles::default();
        assert_eq!(
            files.add("sampled", b"first", "video/mp4", None, "alice", "[0]"),
            "sampled"
        );

        // A content whose sample matches is never served for the other.
        let other = files.add("sampled", b"other", "video/mp4", None, "bob", "[0]");
        assert_ne!(other, "sampled");
        let read = |id: &str| files.get(id).unwrap().0.read_all().unwrap();
        assert_eq!(read("sampled"), "first");
        assert_eq!(read(&other), "other");
        // The same content again finds the ID it got.
        assert_eq!(
            files.add("sampled", b"other", "video/mp4", None, "carol", "[0]"),
            other
        );
        assert_ne!(
            files.add_unreferenced("sampled", b"other", "video/mp4", Some("o.mp4")),
            other
        );
        assert_ne!(
            files.add_unreferenced("sampled", b"third", "video/mp4", Some("t.mp4")),
            files.add("sampled", b"third", "video/mp4", None, "dave", "[0]")
        );
        assert_eq!(read("sampled"), "first");
    }

    #[test]
    fn protocol_media_ids_include_full_content_and_serving_metadata() {
        let app = Arc::new(App::new("app.py"));
        let replica = Arc::new(crate::session_replica::Replica::new(&app).unwrap());
        let session: Arc<str> = Arc::from(uuid::Uuid::new_v4().to_string());
        crate::session_replica::register(Arc::clone(&session), &replica);
        let files = MediaFiles::default();
        let content = vec![0; 3_000_000];
        let original = files.add("sampled", &content, "video/mp4", None, &session, "[0]");
        assert_eq!(original.len(), 64);
        assert_eq!(
            original,
            files.add(
                "different-sample",
                &content,
                "video/mp4",
                None,
                &session,
                "[1]"
            )
        );
        let mut changed = content.clone();
        changed[500_000] = 1;
        let different = files.add("sampled", &changed, "video/mp4", None, &session, "[2]");
        assert_ne!(original, different);
        // Registering in reverse order in an empty store gives the same IDs.
        let fresh = MediaFiles::default();
        assert_eq!(
            different,
            fresh.add("sampled", &changed, "video/mp4", None, &session, "[0]")
        );
        assert_eq!(
            original,
            fresh.add("sampled", &content, "video/mp4", None, &session, "[1]")
        );
        let attachment = files.add(
            "sampled",
            &content,
            "video/mp4",
            Some("movie.mp4"),
            &session,
            "[3]",
        );
        assert_ne!(original, attachment);
        assert_ne!(
            attachment,
            files.add(
                "sampled",
                &content,
                "video/mp4",
                Some("other.mp4"),
                &session,
                "[4]"
            )
        );
        assert_ne!(
            original,
            files.add(
                "sampled",
                &content,
                "application/octet-stream",
                None,
                &session,
                "[5]"
            )
        );
        assert_ne!(
            original,
            files.add("sampled", &content, "video/mp4", Some(""), &session, "[6]")
        );
        assert_eq!(
            attachment,
            files.add_unreferenced_for_session(
                "random-handle",
                &content,
                "video/mp4",
                Some("movie.mp4"),
                &session
            )
        );
        assert_eq!(
            files.get(&attachment).unwrap().2.as_deref(),
            Some("movie.mp4")
        );
        let first = files.lock().by_id.get(original.as_str()).cloned().unwrap();
        let second = files
            .lock()
            .by_id
            .get(attachment.as_str())
            .cloned()
            .unwrap();
        assert!(!Arc::ptr_eq(&first, &second));
    }

    #[tokio::test]
    async fn metadata_collisions_do_not_reuse_the_wrong_response_headers() {
        let files = MediaFiles::default();
        files.add("same", b"data", "image/png", None, "s", "[0]");
        let download = files.add(
            "same",
            b"data",
            "text/plain",
            Some("report.txt"),
            "s",
            "[1]",
        );
        let second = files.add("same", b"data", "text/plain", Some("other.txt"), "s", "[2]");
        assert_ne!(download, "same");
        assert_ne!(download, second);
        let response = serve_file(&files, &download, &HeaderMap::new()).await;
        assert_eq!(
            response.headers()[CONTENT_TYPE],
            "text/plain; charset=utf-8"
        );
        assert_eq!(
            response.headers()[CONTENT_DISPOSITION],
            content_disposition("report.txt")
        );
        let other = serve_file(&files, &second, &HeaderMap::new()).await;
        assert_eq!(
            other.headers()[CONTENT_DISPOSITION],
            content_disposition("other.txt")
        );
        let image = serve_file(&files, "same", &HeaderMap::new()).await;
        assert_eq!(image.headers()[CONTENT_TYPE], "image/png");
        assert!(!image.headers().contains_key(CONTENT_DISPOSITION));
    }

    #[test]
    fn media_hash_metadata_boundaries_are_unambiguous() {
        assert_ne!(
            content_id(b"c", "a", Some("b")),
            content_id(b"bc", "a", Some(""))
        );
        assert_ne!(
            content_id(b"c", "a", Some("b")),
            content_id(b"c", "ab", Some(""))
        );
        assert_ne!(
            content_id(b"data", "text/plain", None),
            content_id(b"data", "text/plain", Some(""))
        );
    }

    #[test]
    fn concurrent_registrations_and_cleanup_keep_referenced_files() {
        let files = MediaFiles::default();
        std::thread::scope(|scope| {
            for worker in 0..4 {
                let files = &files;
                scope.spawn(move || {
                    let session = worker.to_string();
                    for _ in 0..100 {
                        files.add("image", b"pixels", "image/png", None, &session, "[0]");
                        std::thread::yield_now();
                        let (source, _, _) = files
                            .get("image")
                            .expect("this session still refers to the image");
                        assert_eq!(source.read_all().unwrap(), "pixels");
                        files.clear_session_refs(&session);
                    }
                });
            }
            scope.spawn(|| {
                for _ in 0..1_000 {
                    files.remove_orphaned_files();
                    std::thread::yield_now();
                }
            });
        });
        files.remove_orphaned_files();
        assert!(files.get("image").is_none());
    }

    #[test]
    fn referencing_a_download_restarts_its_cleanup_grace_period() {
        let files = MediaFiles::default();
        files.add_unreferenced("download", b"report", "text/plain", Some("report.txt"));
        files.remove_orphaned_files();
        assert!(files.get("download").is_some());

        files.add_reference("download", "session", "[0]");
        files.remove_orphaned_files();
        assert!(files.get("download").is_some());
        files.clear_session_refs("session");
        files.remove_orphaned_files();
        assert!(files.get("download").is_some());
        files.remove_orphaned_files();
        assert!(files.get("download").is_none());
    }

    #[test]
    fn deferred_sources_follow_their_references_and_download_grace_period() {
        let files = MediaFiles::default();
        files.add_reference("deferred", "session", "[0]");
        files.add_unreferenced_source(
            "deferred",
            MediaSource::Bytes(Bytes::from_static(b"report")),
            "text/plain",
            Some("report.txt"),
        );
        files.remove_orphaned_files();
        files.remove_orphaned_files();
        assert!(files.get("deferred").is_some());

        files.clear_session_refs("session");
        files.remove_orphaned_files();
        assert!(files.get("deferred").is_some());
        files.remove_orphaned_files();
        assert!(files.get("deferred").is_none());

        files.add_unreferenced_source(
            "plain",
            MediaSource::Bytes(Bytes::from_static(b"pixels")),
            "image/png",
            None,
        );
        files.remove_orphaned_files();
        assert!(files.get("plain").is_none());
    }

    #[tokio::test]
    async fn disk_stream_bounds_chunks_and_handles_truncation() {
        let path = std::env::temp_dir().join(format!("blitnoi-stream-{}", uuid::Uuid::new_v4()));
        let content: Vec<u8> = (0..3 * FILE_CHUNK + 123)
            .map(|i| u8::try_from(i % 251).unwrap())
            .collect();
        std::fs::write(&path, &content).unwrap();
        let start = 123;
        let stop = content.len() - 321;
        let mut stream = file_body(path.clone(), start, stop).into_data_stream();
        let mut position = start;
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.unwrap();
            assert!(chunk.len() <= FILE_CHUNK);
            assert_eq!(&*chunk, &content[position..position + chunk.len()]);
            position += chunk.len();
        }
        assert_eq!(position, stop);
        let mut shrinking = file_body(path.clone(), 0, content.len()).into_data_stream();
        // A read may return fewer bytes than asked, as Miri's do at random.
        let first = shrinking.next().await.unwrap().unwrap().len();
        assert!(
            first > 0 && first <= FILE_CHUNK,
            "a first chunk of {first} bytes"
        );
        std::fs::OpenOptions::new()
            .write(true)
            .open(&path)
            .unwrap()
            .set_len(0)
            .unwrap();
        shrinking.next().await.unwrap().unwrap_err();
        assert!(shrinking.next().await.is_none());
        let empty = file_body(path.clone(), 0, 0);
        assert!(to_bytes(empty, 0).await.unwrap().is_empty());
        std::fs::remove_file(&path).unwrap();
        let missing = file_body(path, 0, 1);
        to_bytes(missing, 1).await.unwrap_err();
    }

    #[tokio::test]
    async fn serves_files_on_disk_by_range_and_leaves_them_there() {
        let dir = std::env::temp_dir().join(format!("blitnoi-media-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("clip.bin");
        std::fs::write(&path, b"0123456789").unwrap();
        let files = &MediaFiles::default();
        let source = MediaSource::File(path.clone());
        files.add_source("on-disk", source, "video/mp4", None, "s7", "[0, 0]");

        let response = fetch_async(files, "on-disk.mp4", None).await;
        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(header(&response, "content-length"), b"10");
        assert_eq!(body(response).await, "0123456789");
        let partial = fetch_async(files, "on-disk.mp4", Some("bytes=3-5")).await;
        assert_eq!(partial.status(), StatusCode::PARTIAL_CONTENT);
        assert_eq!(header(&partial, "content-range"), b"bytes 3-5/10");
        assert_eq!(body(partial).await, "345");

        files.clear_session_refs("s7");
        files.remove_orphaned_files();
        let orphaned = fetch_async(files, "on-disk.mp4", None).await;
        assert_eq!(orphaned.status(), StatusCode::NOT_FOUND);
        assert!(path.exists());
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[tokio::test]
    async fn object_stream_preserves_large_ranges_and_reports_truncation() {
        let location = blitnoi_storage::Location::parse("memory://stream-ranges").unwrap();
        let store = Store::open(&location, &blitnoi_storage::Credentials::default()).unwrap();
        let content = Bytes::from(
            (0..9 * 1024 * 1024)
                .map(|i: u32| u8::try_from(i.rem_euclid(251)).unwrap())
                .collect::<Vec<_>>(),
        );
        store.write("large", content.clone(), None, false).unwrap();
        let start = 123;
        let stop = content.len() - 321;
        let streamed = object_body(store.clone(), "large".into(), start, stop).await;
        assert_eq!(
            to_bytes(streamed, content.len()).await.unwrap(),
            content.slice(start..stop)
        );
        let empty = object_body(store.clone(), "large".into(), 0, 0).await;
        assert!(to_bytes(empty, 0).await.unwrap().is_empty());
        let truncated = object_body(store.clone(), "large".into(), 0, content.len() + 1).await;
        to_bytes(truncated, content.len() + 1).await.unwrap_err();
        let missing = object_body(store, "missing".into(), 0, 1).await;
        to_bytes(missing, 1).await.unwrap_err();
    }

    #[tokio::test]
    async fn serves_objects_by_range_as_downloads() {
        let location = blitnoi_storage::Location::parse("memory://media-tests").unwrap();
        let store = Store::open(&location, &blitnoi_storage::Credentials::default()).unwrap();
        store
            .write(
                "reports/q3.csv",
                Bytes::from_static(b"a,b\n1,2\n"),
                None,
                false,
            )
            .unwrap();
        let files = &MediaFiles::default();
        let source = MediaSource::Object {
            store: store.clone(),
            path: "reports/q3.csv".to_owned(),
        };
        files.add_source("object", source, "text/csv", Some("q3.csv"), "s8", "[0, 0]");

        let response = fetch_async(files, "object.csv", None).await;
        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(
            header(&response, "content-disposition"),
            b"attachment; filename=\"q3.csv\""
        );
        assert_eq!(
            header(&response, "content-type"),
            b"text/csv; charset=utf-8"
        );
        assert_eq!(body(response).await, "a,b\n1,2\n");
        let partial = fetch_async(files, "object.csv", Some("bytes=4-")).await;
        assert_eq!(header(&partial, "content-range"), b"bytes 4-7/8");
        assert_eq!(body(partial).await, "1,2\n");

        let missing = MediaSource::Object {
            store,
            path: "nope".to_owned(),
        };
        files.add_source("gone", missing, "text/csv", None, "s8", "[0, 1]");
        let gone = fetch_async(files, "gone.csv", None).await;
        assert_eq!(gone.status(), StatusCode::NOT_FOUND);
        assert_eq!(
            MediaSource::Bytes(Bytes::from_static(b"x"))
                .read_all()
                .unwrap(),
            "x"
        );
    }

    #[test]
    fn file_ids_drop_the_extension() {
        assert_eq!(file_id("abc.png"), "abc");
        assert_eq!(file_id("abc"), "abc");
        assert_eq!(file_id(".png"), ".png");
        assert_eq!(file_id("a.b/c"), "a.b/c");
    }

    struct MediaRunner;
    impl ScriptRunner for MediaRunner {
        fn run(&self, _: crate::ScriptRun) {}
        fn request_user_info(&self, headers: &[(String, String)]) -> String {
            if headers.iter().any(|(key, _)| key == "x-media-test-user") {
                "{\"sub\":\"other-viewer\"}".into()
            } else {
                "{}".into()
            }
        }
    }

    #[tokio::test]
    #[expect(
        clippy::too_many_lines,
        reason = "one request per case, each on the state the one before left"
    )]
    async fn scoped_media_authorizes_before_ranges_heads_and_conditions() {
        use crate::PayloadCachePolicy as Policy;
        for policy in [
            Policy::Private,
            Policy::Sensitive,
            Policy::PrivateFresh,
            Policy::Public,
        ] {
            let app = Arc::new(App::new("app.py").with_http_options(crate::HttpOptions {
                payload_cache_policy: policy,
                payload_cache_max_age_secs: 77,
                ..Default::default()
            }));
            let replica = Arc::new(crate::session_replica::Replica::new(&app).unwrap());
            let session: Arc<str> = Arc::from(uuid::Uuid::new_v4().to_string());
            replica.lock().tab = "tab-a".into();
            crate::session_replica::register(Arc::clone(&session), &replica);
            let scope = replica.lock().tree.revision().epoch;
            let content = format!("content-{session}");
            let id = media_files().add(
                "sample",
                content.as_bytes(),
                "text/plain",
                Some("report.txt"),
                &session,
                "[0]",
            );
            let proof = media_proof(&replica.ticket, &scope, &session, "tab-a", &id);
            let query = HashMap::from([("s".into(), session.to_string()), ("g".into(), proof)]);
            let runner: Arc<dyn ScriptRunner> = Arc::new(MediaRunner);
            let name = format!("{id}.txt");
            let mut headers = HeaderMap::new();
            headers.insert("x-media-test-request", header_value(&session));
            let response =
                scoped_media(&app, &runner, &scope, &name, &query, &Method::GET, &headers).await;
            assert_eq!(response.status(), StatusCode::OK);
            let cache = match policy {
                Policy::Private => "private, no-cache",
                Policy::Sensitive => "no-store",
                Policy::PrivateFresh => "private, max-age=77, immutable",
                Policy::Public => "public, max-age=77, immutable",
            };
            assert_eq!(response.headers()[CACHE_CONTROL], cache);
            assert_eq!(
                response.headers()[CONTENT_DISPOSITION],
                content_disposition("report.txt")
            );
            let etag = response.headers()[axum::http::header::ETAG].clone();
            assert_eq!(body(response).await, content);
            headers.insert(RANGE, HeaderValue::from_static("bytes=1-3"));
            let ranged =
                scoped_media(&app, &runner, &scope, &name, &query, &Method::GET, &headers).await;
            assert_eq!(ranged.status(), StatusCode::PARTIAL_CONTENT);
            assert_eq!(body(ranged).await, &content.as_bytes()[1..4]);
            let head = scoped_media(
                &app,
                &runner,
                &scope,
                &name,
                &query,
                &Method::HEAD,
                &headers,
            )
            .await;
            assert_eq!(head.status(), StatusCode::OK);
            assert_eq!(head.headers()[CONTENT_LENGTH], content.len().to_string());
            assert!(body(head).await.is_empty());
            headers.insert(
                axum::http::header::IF_RANGE,
                HeaderValue::from_static("\"another-revision\""),
            );
            assert_eq!(
                scoped_media(&app, &runner, &scope, &name, &query, &Method::GET, &headers)
                    .await
                    .status(),
                StatusCode::OK
            );
            headers.insert(axum::http::header::IF_NONE_MATCH, etag);
            assert_eq!(
                scoped_media(&app, &runner, &scope, &name, &query, &Method::GET, &headers)
                    .await
                    .status(),
                StatusCode::NOT_MODIFIED
            );
            let mut wrong = query.clone();
            wrong.insert("g".into(), "invalid".into());
            for method in [Method::GET, Method::HEAD] {
                let denied =
                    scoped_media(&app, &runner, &scope, &name, &wrong, &method, &headers).await;
                if policy == Policy::Public {
                    assert_eq!(denied.status(), StatusCode::NOT_MODIFIED);
                } else {
                    assert_eq!(denied.status(), StatusCode::NOT_FOUND);
                    assert_eq!(denied.headers()[CACHE_CONTROL], "no-store");
                }
            }
            if policy != Policy::Public {
                headers.insert("x-media-test-user", HeaderValue::from_static("other"));
                assert_eq!(
                    scoped_media(&app, &runner, &scope, &name, &query, &Method::GET, &headers)
                        .await
                        .status(),
                    StatusCode::NOT_FOUND
                );
                headers.remove("x-media-test-user");
                replica.lock().tab = "tab-b".into();
                assert_eq!(
                    scoped_media(&app, &runner, &scope, &name, &query, &Method::GET, &headers)
                        .await
                        .status(),
                    StatusCode::NOT_FOUND
                );
                replica.lock().tab = "tab-a".into();
            }
            // A valid proof from another session cannot authorize a file that
            // session never registered, even when the physical body exists.
            let stranger = Arc::new(crate::session_replica::Replica::new(&app).unwrap());
            let stranger_id: Arc<str> = Arc::from(uuid::Uuid::new_v4().to_string());
            stranger.lock().tab = "tab-a".into();
            crate::session_replica::register(Arc::clone(&stranger_id), &stranger);
            let stranger_scope = stranger.lock().tree.revision().epoch;
            let stranger_query = HashMap::from([
                ("s".into(), stranger_id.to_string()),
                (
                    "g".into(),
                    media_proof(
                        &stranger.ticket,
                        &stranger_scope,
                        &stranger_id,
                        "tab-a",
                        &id,
                    ),
                ),
            ]);
            assert_eq!(
                scoped_media(
                    &app,
                    &runner,
                    &stranger_scope,
                    &name,
                    &stranger_query,
                    &Method::GET,
                    &headers,
                )
                .await
                .status(),
                StatusCode::NOT_FOUND
            );
            // The unscoped endpoint must never bypass the grant.
            assert_eq!(
                serve(
                    State(Arc::clone(&app)),
                    State(Arc::clone(&runner)),
                    Path(name.clone()),
                    Ok(Query(HashMap::new())),
                    Method::GET,
                    headers.clone()
                )
                .await
                .status(),
                StatusCode::NOT_FOUND
            );
            let other =
                Arc::new(App::new("other.py").with_http_options(crate::HttpOptions::default()));
            assert_eq!(
                scoped_media(
                    &other,
                    &runner,
                    &scope,
                    &name,
                    &query,
                    &Method::GET,
                    &headers
                )
                .await
                .status(),
                StatusCode::NOT_FOUND
            );
            replica.lock().lease_deadline = Some(std::time::Instant::now());
            assert_eq!(
                scoped_media(&app, &runner, &scope, &name, &query, &Method::GET, &headers)
                    .await
                    .status(),
                StatusCode::NOT_FOUND
            );
            media_files().clear_session_refs(&session);
            media_files().remove_orphaned_files();
            media_files().remove_orphaned_files();
        }
    }

    #[tokio::test]
    async fn captured_file_survives_source_changes_and_cleanup_during_transfer() {
        let path =
            std::env::temp_dir().join(format!("blitnoi-capture-test-{}", uuid::Uuid::new_v4()));
        let content = vec![42; FILE_CHUNK * 2 + 17];
        std::fs::write(&path, &content).unwrap();
        let app = Arc::new(App::new("app.py"));
        let replica = Arc::new(crate::session_replica::Replica::new(&app).unwrap());
        let session: Arc<str> = Arc::from(uuid::Uuid::new_v4().to_string());
        crate::session_replica::register(Arc::clone(&session), &replica);
        let files = MediaFiles::default();
        let id = files
            .add_source_for_session(
                "old-id",
                MediaSource::File(path.clone()),
                "video/mp4",
                None,
                &session,
                "[0]",
            )
            .unwrap();
        assert_eq!(id, content_id(&content, "video/mp4", None));
        let spool = {
            let MediaSource::Snapshot(snapshot) = files.get(&id).unwrap().0 else {
                panic!("expected disk capture");
            };
            snapshot.path.clone()
        };
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt as _;
            assert_eq!(
                std::fs::metadata(&spool).unwrap().permissions().mode() & 0o777,
                0o600
            );
        }
        std::fs::write(&path, b"changed").unwrap();
        let changed = files
            .add_source_for_session(
                "old-id",
                MediaSource::File(path.clone()),
                "video/mp4",
                None,
                &session,
                "[1]",
            )
            .unwrap();
        assert_ne!(id, changed);
        assert_eq!(
            files.get(&changed).unwrap().0.read_all().unwrap(),
            "changed"
        );
        std::fs::remove_file(&path).unwrap();
        let mut headers = HeaderMap::new();
        headers.insert(RANGE, HeaderValue::from_static("bytes=123-"));
        let response = serve_file(&files, &id, &headers).await;
        assert_eq!(response.status(), StatusCode::PARTIAL_CONTENT);
        files.clear_session_refs(&session);
        files.remove_orphaned_files();
        assert!(files.get(&id).is_none());
        assert!(spool.exists(), "an unpolled response pins the spool");
        let mut stream = response.into_body().into_data_stream();
        let mut received = Vec::new();
        while let Some(bytes) = stream.next().await {
            let bytes = bytes.unwrap();
            assert!(bytes.len() <= FILE_CHUNK);
            received.extend_from_slice(&bytes);
        }
        assert_eq!(received, content[123..]);
        drop(stream);
        assert!(!spool.exists());
    }

    #[test]
    fn captured_objects_and_deferred_files_share_complete_identity() {
        let location =
            blitnoi_storage::Location::parse(&format!("memory://capture-{}", uuid::Uuid::new_v4()))
                .unwrap();
        let store = Store::open(&location, &blitnoi_storage::Credentials::default()).unwrap();
        let content = Bytes::from(vec![19; FILE_CHUNK + 31]);
        store
            .write("report.txt", content.clone(), Some("text/plain"), false)
            .unwrap();
        let (id, source, mime) = capture_source(
            MediaSource::Object {
                store: store.clone(),
                path: "report.txt".into(),
            },
            "",
            Some("report.txt"),
        )
        .unwrap();
        assert_eq!(mime, "text/plain");
        assert_eq!(id, content_id(&content, &mime, Some("report.txt")));
        store
            .write(
                "report.txt",
                Bytes::from_static(b"replacement"),
                None,
                false,
            )
            .unwrap();
        assert_eq!(source.read_all().unwrap(), content);
        let (changed, _, _) = capture_source(
            MediaSource::Object {
                store,
                path: "report.txt".into(),
            },
            &mime,
            Some("report.txt"),
        )
        .unwrap();
        assert_ne!(id, changed);
        let app = Arc::new(App::new("app.py"));
        let replica = Arc::new(crate::session_replica::Replica::new(&app).unwrap());
        let session: Arc<str> = Arc::from(uuid::Uuid::new_v4().to_string());
        crate::session_replica::register(Arc::clone(&session), &replica);
        let files = MediaFiles::default();
        let deferred = files
            .add_unreferenced_source_for_session(
                "callable-id",
                source,
                &mime,
                Some("report.txt"),
                Some(&session),
            )
            .unwrap();
        assert_eq!(id, deferred);
        assert_eq!(files.get(&deferred).unwrap().0.read_all().unwrap(), content);
    }

    #[test]
    fn capture_admission_rejects_large_files_without_registration() {
        let path =
            std::env::temp_dir().join(format!("blitnoi-large-capture-{}", uuid::Uuid::new_v4()));
        let file = std::fs::File::create(&path).unwrap();
        file.set_len(DEFAULT_MEDIA_SNAPSHOT_MAX_BYTES + 1).unwrap();
        drop(file);
        let result = capture_source(MediaSource::File(path.clone()), "video/mp4", None);
        assert!(
            matches!(result, Err(error) if error.to_string() == "media_snapshot_budget_exhausted")
        );
        std::fs::remove_file(&path).unwrap();
        capture_source(MediaSource::File(path), "video/mp4", None).unwrap_err();
    }

    fn snapshot_budget(limit: u64) -> Arc<SnapshotBudget> {
        Arc::new(SnapshotBudget(Mutex::new(SnapshotUsage { limit, used: 0 })))
    }

    #[test]
    fn snapshot_budget_reconfiguration_preserves_live_reservations() {
        let budget = snapshot_budget(8192);
        let first = budget.reserve(0).unwrap();
        let second = budget.reserve(4096).unwrap();
        assert!(budget.reserve(1).is_err());
        assert!(budget.configure(4096).is_err());
        assert!(budget.configure(0).is_err());
        assert_eq!(budget.0.lock().unwrap().limit, 8192);
        budget.configure(12288).unwrap();
        let third = budget.reserve(1).unwrap();
        assert!(budget.reserve(1).is_err());
        drop((first, second));
        budget.configure(4096).unwrap();
        assert!(budget.reserve(1).is_err());
        drop(third);
        budget.reserve(4096).unwrap();
        assert_eq!(budget.0.lock().unwrap().used, 0);
    }

    #[test]
    fn snapshot_budget_rejects_arithmetic_overflow() {
        let budget = snapshot_budget(u64::MAX);
        let reservation = budget.reserve(u64::MAX).unwrap();
        assert!(budget.reserve(1).is_err());
        assert_eq!(budget.0.lock().unwrap().used, u64::MAX);
        drop(reservation);
        assert_eq!(budget.0.lock().unwrap().used, 0);
    }

    #[test]
    fn concurrent_snapshot_admission_never_exceeds_the_budget() {
        let budget = snapshot_budget(8192);
        let barrier = std::sync::Barrier::new(16);
        std::thread::scope(|scope| {
            let threads: Vec<_> = std::iter::repeat_with(|| {
                scope.spawn(|| {
                    barrier.wait();
                    let reservation = budget.reserve(1);
                    // Keep all successful reservations until every admission
                    // has been attempted, independently of scheduling order.
                    barrier.wait();
                    reservation.is_ok()
                })
            })
            .take(16)
            .collect();
            assert_eq!(
                threads
                    .into_iter()
                    .map(|t| t.join().unwrap())
                    .filter(|admitted| *admitted)
                    .count(),
                2
            );
        });
        assert_eq!(budget.0.lock().unwrap().used, 0);
    }

    #[test]
    fn grants_belong_to_the_viewer_the_session_had() {
        let mut files = Files::default();
        files.insert(
            "f",
            Arc::new(MediaFile::new(
                MediaSource::Bytes(Bytes::from_static(b"x")),
                "text/plain",
                None,
                false,
            )),
        );
        let alice: Option<Arc<str>> = Some(Arc::from("alice"));
        let nobody: Option<Arc<str>> = None;
        let bob: Option<Arc<str>> = Some(Arc::from("bob"));
        files
            .viewers
            .entry(Arc::from("f"))
            .or_default()
            .sessions
            .insert("s".into(), alice.clone());
        let files = MediaFiles(Mutex::new(files));
        assert!(files.granted("f", "s", Some(&alice)));
        assert!(
            !files.granted("f", "s", Some(&nobody)),
            "a signed-out holder is not the grantee"
        );
        assert!(!files.granted("f", "s", Some(&bob)));
        assert!(!files.granted("f", "other", Some(&alice)));
        assert!(
            files.granted("f", "s", None),
            "public policy checks the session only"
        );
        // Showing the file again, to the session's new viewer, regrants it.
        files
            .lock()
            .viewers
            .get_mut("f")
            .unwrap()
            .sessions
            .insert("s".into(), None);
        assert!(files.granted("f", "s", Some(&nobody)));
        assert!(!files.granted("f", "s", Some(&alice)));
    }

    #[test]
    fn spool_sweep_removes_dead_folders_and_keeps_locked_ones() {
        let root =
            std::env::temp_dir().join(format!("blitnoi-spool-test-{}", uuid::Uuid::new_v4()));
        let dead = root.join("1-dead");
        let partial = root.join("2-partial");
        let live = root.join("3-live");
        for folder in [&dead, &partial, &live] {
            std::fs::create_dir_all(folder).unwrap();
            std::fs::write(folder.join("file"), b"spooled").unwrap();
        }
        std::fs::write(dead.join(".lock"), b"").unwrap();
        let lock = lock_file(&live.join(".lock")).unwrap();
        assert!(
            lock_file(&live.join(".lock")).is_err(),
            "held locks are exclusive"
        );
        assert_eq!(sweep_spool(&root, None), 2);
        assert!(!dead.exists() && !partial.exists());
        assert!(live.join("file").exists(), "a live process keeps its spool");
        drop(lock);
        assert_eq!(sweep_spool(&root, None), 1);
        assert!(!live.exists());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn the_spool_root_is_private_to_its_user() {
        use std::os::unix::fs::PermissionsExt as _;
        let base = std::env::temp_dir().join(format!("blitnoi-root-test-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&base).unwrap();
        let mode = |path: &std::path::Path| {
            std::fs::symlink_metadata(path)
                .unwrap()
                .permissions()
                .mode()
                & 0o777
        };

        let fresh = base.join("fresh");
        private_root(&fresh).unwrap();
        assert_eq!(mode(&fresh), 0o700, "made for its user alone");

        let open = base.join("open");
        std::fs::create_dir_all(&open).unwrap();
        std::fs::set_permissions(&open, std::fs::Permissions::from_mode(0o777)).unwrap();
        private_root(&open).unwrap();
        assert_eq!(mode(&open), 0o700, "narrowed when others could enter");

        let target = base.join("target");
        std::fs::create_dir_all(&target).unwrap();
        let link = base.join("link");
        std::os::unix::fs::symlink(&target, &link).unwrap();
        assert_eq!(
            private_root(&link).unwrap_err().kind(),
            io::ErrorKind::PermissionDenied,
            "a link is not the spool"
        );

        let file = base.join("file");
        std::fs::write(&file, b"").unwrap();
        private_root(&file).unwrap_err();

        // A link planted as the lock file is not followed.
        let planted = base.join("planted");
        std::os::unix::fs::symlink(base.join("elsewhere"), &planted).unwrap();
        lock_file(&planted).unwrap_err();
        assert!(!base.join("elsewhere").exists());

        std::fs::remove_dir_all(base).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn failed_deletion_keeps_the_charge_until_a_retry_succeeds() {
        use std::io::Write as _;
        use std::os::unix::fs::PermissionsExt as _;
        // SAFETY: a plain libc query.
        if unsafe { libc::geteuid() } == 0 {
            return; // root deletes regardless of permissions
        }
        let budget = snapshot_budget(8192);
        let dir =
            std::env::temp_dir().join(format!("blitnoi-undeletable-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();
        let (snapshot, mut output) =
            MediaSnapshot::create_at(4, dir.join("file"), &budget).unwrap();
        output.write_all(b"data").unwrap();
        drop(output);
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o500)).unwrap();
        drop(snapshot);
        assert!(dir.join("file").exists(), "the deletion failed as arranged");
        assert_eq!(
            budget.0.lock().unwrap().used,
            4096,
            "bytes still on disk stay charged"
        );
        assert!(pending_spool_deletions() >= 1);
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700)).unwrap();
        retry_pending_deletions();
        assert!(!dir.join("file").exists());
        assert_eq!(budget.0.lock().unwrap().used, 0);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn snapshot_creation_failure_releases_admission_without_deleting_existing_files() {
        let budget = snapshot_budget(4096);
        let path = std::env::temp_dir().join(format!("blitnoi-collision-{}", uuid::Uuid::new_v4()));
        std::fs::write(&path, b"existing").unwrap();
        MediaSnapshot::create_at(1, path.clone(), &budget).unwrap_err();
        assert_eq!(budget.0.lock().unwrap().used, 0);
        assert_eq!(std::fs::read(&path).unwrap(), b"existing");
        std::fs::remove_file(path).unwrap();
        budget.reserve(4096).unwrap();
    }

    #[tokio::test]
    async fn snapshot_budget_remains_charged_until_cache_and_response_release() {
        use std::io::Write as _;
        let budget = snapshot_budget(4096);
        let path = std::env::temp_dir().join(format!("blitnoi-lease-{}", uuid::Uuid::new_v4()));
        let (snapshot, mut output) = MediaSnapshot::create_at(4, path.clone(), &budget).unwrap();
        assert!(
            budget.reserve(1).is_err(),
            "in-progress capture reserves space"
        );
        output.write_all(b"data").unwrap();
        drop(output);
        let source = MediaSource::Snapshot(Arc::new(snapshot));
        let cached = source.clone();
        let files = MediaFiles::default();
        files.add_source("snapshot", source, "text/plain", None, "session", "[0]");
        let response = fetch_async(&files, "snapshot", Some("bytes=1-2")).await;
        assert_eq!(response.status(), StatusCode::PARTIAL_CONTENT);
        files.clear_session_refs("session");
        files.remove_orphaned_files();
        assert!(files.get("snapshot").is_none());
        assert!(
            budget.reserve(1).is_err(),
            "cache and response keep the charge"
        );
        drop(cached);
        assert!(
            budget.reserve(1).is_err(),
            "an unpolled response keeps the charge"
        );
        assert!(path.exists());
        drop(response);
        assert!(!path.exists());
        assert_eq!(budget.0.lock().unwrap().used, 0);
        budget.reserve(4096).unwrap();
    }
}
