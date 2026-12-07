//! Files uploaded with `st.file_uploader`, kept in memory per session, as
//! Streamlit's uploaded file manager keeps them.
//!
//! The browser asks the session for upload URLs over the WebSocket, puts
//! each file at its URL, then sends the files' IDs as the widget's value.
//! The files go when the browser deletes them or the session ends. Uploads
//! and deletions must carry the token of the XSRF cookie, as in Streamlit.
//!
//! Unlike Streamlit, a session takes files only under the IDs it was given
//! over its WebSocket, which nobody else sees, and only as much as its
//! quota leaves (`blitnoi.uploads.maxSessionSize`, `maxSessionFiles` and
//! `maxTotalSize`): an upload reserves its bytes before it is received.
//!
//! An `on_disk` uploader, a Blitnoï extension (`docs/specs/speci_issue_904.md`),
//! gets its files on disk: each is written the first time the widget returns
//! it, into a private directory, and goes with the file or the session.

use std::collections::{HashMap, HashSet, VecDeque};
use std::fs;
use std::io::{self, Write as _};
use std::path::{Path as FsPath, PathBuf};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard, PoisonError};

use tokio::io::AsyncWriteExt as _;

use axum::extract::multipart::{Field, MultipartRejection};
use axum::extract::{Multipart, Path, State};
use axum::http::header::{
    ACCESS_CONTROL_ALLOW_CREDENTIALS, ACCESS_CONTROL_ALLOW_HEADERS, ACCESS_CONTROL_ALLOW_METHODS,
    ACCESS_CONTROL_ALLOW_ORIGIN, CONTENT_LENGTH, CONTENT_TYPE, ORIGIN, VARY,
};
use axum::http::{HeaderMap, HeaderValue, StatusCode};
use axum::response::{IntoResponse as _, Response};
use blake2::digest::consts::U16;
use blake2::{Blake2b, Digest as _};
use blitnoi_storage::Store;
use bytes::Bytes;

use crate::script::ScriptRunner;
use crate::session::App;
use crate::xsrf::{self, hex};

/// Where the browser uploads files, followed by the session and file IDs.
pub(crate) const UPLOAD_ENDPOINT: &str = "/_stcore/upload_file";
/// Streamlit's `server.maxUploadSize` default: 200 MB.
pub(crate) const MAX_UPLOAD_BYTES: usize = 200 * 1024 * 1024;
/// Room for the multipart framing around a file of the largest size.
pub(crate) const MULTIPART_OVERHEAD_BYTES: usize = 1024 * 1024;

/// A file a session uploaded.
pub struct UploadedFile {
    pub file_id: String,
    pub name: String,
    pub mimetype: String,
    /// The content, empty when it went to disk as it arrived.
    pub data: Bytes,
    /// Where the content is when it went to disk as it arrived.
    pub spooled: Option<Spooled>,
}

impl std::fmt::Debug for UploadedFile {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("UploadedFile")
            .field("file_id", &self.file_id)
            .field("name", &self.name)
            .field("mimetype", &self.mimetype)
            .field("data", &self.data.len())
            .field("spooled", &self.spooled)
            .finish()
    }
}

/// An upload written to disk as it arrived, in a spooling session (Blitnoï
/// extension).
#[derive(Debug)]
pub struct Spooled {
    pub path: PathBuf,
    pub size: u64,
    pub digest: String,
}

impl UploadedFile {
    /// The size of the content.
    #[must_use]
    pub fn size(&self) -> u64 {
        self.spooled.as_ref().map_or_else(
            || u64::try_from(self.data.len()).unwrap_or(u64::MAX),
            |spooled| spooled.size,
        )
    }

    /// The content, read back from disk when it went there.
    ///
    /// # Errors
    ///
    /// When a spooled file cannot be read back.
    pub fn content(&self) -> io::Result<Bytes> {
        self.spooled.as_ref().map_or_else(
            || Ok(self.data.clone()),
            |spooled| fs::read(&spooled.path).map(Bytes::from),
        )
    }
}

type Sessions = HashMap<String, HashMap<String, Arc<UploadedFile>>>;

/// The uploaded files of the process, by session and file ID, and the
/// places on disk of those `on_disk` uploaders return.
#[derive(Default)]
pub struct UploadedFiles {
    files: Mutex<Sessions>,
    disk: Mutex<Disk>,
    /// The objects uploaders with a storage destination returned, by
    /// session (Blitnoï extension).
    stored: Mutex<HashMap<String, SessionStored>>,
    /// The IDs each session may upload to, and the uploads under way.
    admission: Mutex<Admission>,
}

impl std::fmt::Debug for UploadedFiles {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("UploadedFiles").finish_non_exhaustive()
    }
}

/// How much the uploads of a session, and of the process, may hold
/// (Blitnoï extension); `None` for no limit.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct UploadLimits {
    /// The bytes of a session's files, and of its uploads under way.
    pub session_bytes: Option<u64>,
    /// How many files a session holds, and uploads under way.
    pub session_files: Option<usize>,
    /// The bytes of every session's files and uploads.
    pub total_bytes: Option<u64>,
}

/// The file IDs issued to each session, which alone it takes uploads
/// under, and what the uploads under way reserved.
#[derive(Default)]
struct Admission {
    limits: UploadLimits,
    sessions: HashMap<String, SessionAdmission>,
}

#[derive(Default)]
struct SessionAdmission {
    issued: HashSet<String>,
    /// The IDs in the order they were issued: past [`MAX_ISSUED`], the
    /// oldest are forgotten.
    order: VecDeque<String>,
    reserved_bytes: u64,
    reserved_files: usize,
}

/// The file IDs a session keeps at most: a browser asking for URLs again
/// and again holds no more memory.
const MAX_ISSUED: usize = 20_000;

/// Why an upload is refused before it is received.
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Refusal {
    /// The session was not given this file ID.
    NotIssued,
    /// The upload would take the session, or the process, over its quota.
    OverQuota,
}

/// The bytes and the file an upload under way counts for, until it is
/// stored or fails.
pub(crate) struct Reservation<'a> {
    files: &'a UploadedFiles,
    session_id: String,
    bytes: u64,
}

impl Drop for Reservation<'_> {
    fn drop(&mut self) {
        let mut admission = self.files.admission();
        if let Some(session) = admission.sessions.get_mut(&self.session_id) {
            session.reserved_bytes = session.reserved_bytes.saturating_sub(self.bytes);
            session.reserved_files = session.reserved_files.saturating_sub(1);
        }
    }
}

/// Where the files `on_disk` uploaders return are, and how uploads go to
/// disk as they arrive.
struct Disk {
    /// The process's private upload directory, once made.
    directory: Option<PathBuf>,
    /// Where it is made: the system's temporary directory by default.
    base: Option<PathBuf>,
    /// Whether it could not be made: uploads then stay in memory.
    unavailable: bool,
    /// Above how many bytes an upload of a spooling session goes to disk
    /// as it arrives; `None` for never.
    threshold: Option<u64>,
    /// Whether every session spools.
    all_sessions: bool,
    /// The sessions whose script used an `on_disk` uploader.
    spooling: HashSet<String>,
    sessions: HashMap<String, SessionDisk>,
}

impl Default for Disk {
    fn default() -> Self {
        Self {
            directory: None,
            base: None,
            unavailable: false,
            threshold: Some(1024 * 1024),
            all_sessions: false,
            spooling: HashSet::new(),
            sessions: HashMap::new(),
        }
    }
}

impl Disk {
    /// The upload directory, made the first time.
    fn directory(&mut self, base: Option<&FsPath>) -> io::Result<PathBuf> {
        if self.unavailable {
            return Err(io::Error::other("the upload directory could not be made"));
        }
        if let Some(directory) = &self.directory {
            return Ok(directory.clone());
        }
        let base = base
            .map(FsPath::to_path_buf)
            .or_else(|| self.base.clone())
            .unwrap_or_else(std::env::temp_dir);
        let directory = base.join(format!("blitnoi-uploads-{}", hex(&random::<8>())));
        private_directory(&directory, false)?;
        self.directory = Some(directory.clone());
        Ok(directory)
    }

    /// The session's directory, made the first time.
    fn session_directory(
        &mut self,
        session_id: &str,
        base: Option<&FsPath>,
    ) -> io::Result<PathBuf> {
        if let Some(session) = self.sessions.get(session_id) {
            return Ok(session.directory.clone());
        }
        let directory = self.directory(base)?.join(hex(&random::<8>()));
        private_directory(&directory, false)?;
        self.sessions.insert(
            session_id.to_owned(),
            SessionDisk {
                directory: directory.clone(),
                files: HashMap::new(),
                reserved: HashSet::new(),
            },
        );
        Ok(directory)
    }
}

/// A session's files on disk, in a directory of its own.
struct SessionDisk {
    directory: PathBuf,
    /// By file ID.
    files: HashMap<String, Placed>,
    /// The paths of the files being written, which no other file takes.
    reserved: HashSet<PathBuf>,
}

/// A file's digest, and its path in each value root it was placed in.
struct Placed {
    digest: String,
    paths: HashMap<String, PathBuf>,
}

/// A file on disk, as an `on_disk` uploader returns it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PlacedFile {
    pub path: PathBuf,
    pub size: u64,
    /// A digest of the content, which caches hash instead of reading it.
    pub digest: String,
}

/// Where an uploader with a storage destination puts a file (Blitnoï
/// extension, `docs/specs/speci_issue_10827.md`, FR-6 and FR-7).
pub struct UploadTarget<'a> {
    /// The destination's store and location.
    pub store: &'a Store,
    /// The widget value the file belongs to, as `place` takes it.
    pub root: &'a str,
    /// The file's path under the value's prefix, as plain names.
    pub components: &'a [String],
    /// How large each part of the object is, and how many go at once.
    pub chunk: usize,
    pub concurrent: usize,
    /// Whether removing the file from its uploader deletes the object.
    pub delete_on_remove: bool,
}

impl std::fmt::Debug for UploadTarget<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("UploadTarget")
            .field("root", &self.root)
            .field("components", &self.components)
            .field("chunk", &self.chunk)
            .field("concurrent", &self.concurrent)
            .field("delete_on_remove", &self.delete_on_remove)
            .finish_non_exhaustive()
    }
}

/// A file in its store, as an uploader with a destination returns it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StoredFile {
    /// Its path, relative to the destination's location.
    pub path: String,
    pub size: u64,
    /// A digest of the content, which caches hash instead of reading it.
    pub digest: String,
}

/// A session's files in stores: the random prefix of each value root, and
/// each file's objects.
#[derive(Default)]
struct SessionStored {
    prefixes: HashMap<String, String>,
    /// By file ID.
    files: HashMap<String, StoredObjects>,
    /// Paths being written outside the lock, including superseded uploads.
    reserved: HashSet<String>,
}

struct StoredReservation<'a> {
    files: &'a UploadedFiles,
    session_id: &'a str,
    path: &'a str,
}

impl Drop for StoredReservation<'_> {
    fn drop(&mut self) {
        if let Some(session) = self.files.stored().get_mut(self.session_id) {
            session.reserved.remove(self.path);
        }
    }
}

/// A file's digest, its object in each value root, and whether removing
/// the file deletes them.
struct StoredObjects {
    digest: String,
    objects: HashMap<String, (Store, String)>,
    delete_on_remove: bool,
}

impl StoredObjects {
    fn remove(self) {
        if self.delete_on_remove {
            for (store, path) in self.objects.into_values() {
                // Best effort: a file that cannot be removed is left behind.
                drop(store.delete(&path));
            }
        }
    }
}

static UPLOADED_FILES: LazyLock<UploadedFiles> = LazyLock::new(UploadedFiles::default);

/// The files sessions uploaded.
#[must_use]
pub fn uploaded_files() -> &'static UploadedFiles {
    &UPLOADED_FILES
}

impl UploadedFiles {
    /// The files of `session_id` with these IDs, in their order, without
    /// those it does not have.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the files are cloned under the lock"
    )]
    pub fn get(&self, session_id: &str, file_ids: &[String]) -> Vec<Arc<UploadedFile>> {
        let sessions = self.lock();
        let Some(files) = sessions.get(session_id) else {
            return Vec::new();
        };
        file_ids
            .iter()
            .filter_map(|file_id| files.get(file_id).cloned())
            .collect()
    }

    /// Lets `session_id` upload files under `file_ids`, the IDs its
    /// WebSocket gave the browser.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the IDs are added and bounded under the lock"
    )]
    pub fn issue(&self, session_id: &str, file_ids: impl IntoIterator<Item = String>) {
        let mut admission = self.admission();
        let session = admission.sessions.entry(session_id.to_owned()).or_default();
        for file_id in file_ids {
            if session.issued.insert(file_id.clone()) {
                session.order.push_back(file_id);
            }
        }
        while session.order.len() > MAX_ISSUED {
            if let Some(oldest) = session.order.pop_front() {
                session.issued.remove(&oldest);
            }
        }
    }

    /// Sets how much uploads may hold.
    pub fn set_limits(&self, limits: UploadLimits) {
        self.admission().limits = limits;
    }

    /// Reserves `bytes` and a file for an upload of `session_id` under
    /// `file_id`, before it is received, as long as it lasts: what the
    /// session's files hold, those of every session, and the uploads under
    /// way, stay within the limits. A file the upload replaces no longer
    /// counts.
    ///
    /// # Errors
    ///
    /// When the session was not given `file_id`, or the upload would go
    /// over a limit.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the quota is checked and reserved under the locks"
    )]
    pub(crate) fn reserve(
        &self,
        session_id: &str,
        file_id: &str,
        bytes: u64,
    ) -> Result<Reservation<'_>, Refusal> {
        // As everywhere, the files before the admission.
        let files = self.lock();
        let mut admission = self.admission();
        let limits = admission.limits;
        let Some(session) = admission.sessions.get(session_id) else {
            return Err(Refusal::NotIssued);
        };
        if !session.issued.contains(file_id) {
            return Err(Refusal::NotIssued);
        }
        let kept = files.get(session_id);
        let replaced = kept.and_then(|kept| kept.get(file_id));
        let replaced_bytes = replaced.map_or(0, |file| file.size());
        // The replaced file is one of the kept ones.
        let session_bytes = kept
            .map_or(0, |kept| kept.values().map(|file| file.size()).sum::<u64>())
            .saturating_sub(replaced_bytes)
            .saturating_add(session.reserved_bytes);
        let session_files = kept
            .map_or(0, HashMap::len)
            .saturating_sub(usize::from(replaced.is_some()))
            .saturating_add(session.reserved_files);
        let over = |used: u64, limit: Option<u64>| {
            limit.is_some_and(|limit| used.saturating_add(bytes) > limit)
        };
        if over(session_bytes, limits.session_bytes)
            || limits
                .session_files
                .is_some_and(|limit| session_files >= limit)
        {
            return Err(Refusal::OverQuota);
        }
        if limits.total_bytes.is_some() {
            let stored: u64 = files
                .values()
                .flat_map(HashMap::values)
                .map(|file| file.size())
                .sum();
            let reserved: u64 = admission
                .sessions
                .values()
                .map(|other| other.reserved_bytes)
                .sum();
            if over(
                stored
                    .saturating_sub(replaced_bytes)
                    .saturating_add(reserved),
                limits.total_bytes,
            ) {
                return Err(Refusal::OverQuota);
            }
        }
        let Some(reserving) = admission.sessions.get_mut(session_id) else {
            return Err(Refusal::NotIssued);
        };
        reserving.reserved_bytes = reserving.reserved_bytes.saturating_add(bytes);
        reserving.reserved_files = reserving.reserved_files.saturating_add(1);
        Ok(Reservation {
            files: self,
            session_id: session_id.to_owned(),
            bytes,
        })
    }

    /// Adds a file `session_id` uploaded, as `AppTest` registers the files
    /// of its uploaders.
    pub fn add(&self, session_id: &str, file: UploadedFile) {
        let files = self.lock();
        // AppTest registers unchanged in-memory uploads again on each run.
        // Keep their placements, as an unchanged browser upload would.
        if files
            .get(session_id)
            .and_then(|files| files.get(&file.file_id))
            .is_some_and(|previous| {
                previous.spooled.is_none()
                    && file.spooled.is_none()
                    && previous.name == file.name
                    && previous.mimetype == file.mimetype
                    && previous.data == file.data
            })
        {
            return;
        }
        self.insert(files, session_id, file);
    }

    /// Adds a file the upload endpoint received, if a browser is still
    /// connected to its session. An upload that arrived slowly may outlive
    /// the session: its files were removed already, and nothing would
    /// remove this one. Checked under the files' lock, which removing the
    /// session's files takes after the session left `connected`.
    fn add_while_connected(&self, app: &App, session_id: &str, file: UploadedFile) -> bool {
        let files = self.lock();
        if !app.is_active_session(session_id) {
            drop(files);
            if let Some(spooled) = &file.spooled {
                // Best effort: a file that cannot be removed is left behind.
                drop(fs::remove_file(&spooled.path));
            }
            return false;
        }
        self.insert(files, session_id, file);
        true
    }

    fn insert(&self, mut files: MutexGuard<'_, Sessions>, session_id: &str, file: UploadedFile) {
        let file_id = file.file_id.clone();
        let replaced = files
            .entry(session_id.to_owned())
            .or_default()
            .insert(file.file_id.clone(), Arc::new(file));
        let placed = replaced.as_ref().and_then(|_| {
            self.disk()
                .sessions
                .get_mut(session_id)
                .and_then(|session| session.files.remove(&file_id))
        });
        let stored = replaced.as_ref().and_then(|_| {
            let mut stored = self.stored();
            let session = stored.get_mut(session_id)?;
            let objects = session.files.remove(&file_id)?;
            // Never reuse an old object's path: it may be retained by policy
            // or still awaiting deletion while the replacement is stored.
            session
                .prefixes
                .retain(|root, _| !objects.objects.contains_key(root));
            drop(stored);
            Some(objects)
        });
        drop(files);
        if let Some(stored) = stored {
            stored.remove();
        }
        // A file uploaded again under the same ID: the one it replaces
        // leaves nothing on disk.
        if let Some(spooled) = replaced.as_ref().and_then(|old| old.spooled.as_ref()) {
            // Best effort: a file that cannot be removed is left behind.
            drop(fs::remove_file(&spooled.path));
        }
        for path in placed
            .into_iter()
            .flat_map(|placed| placed.paths.into_values())
        {
            // Best effort: a file that cannot be removed is left behind.
            drop(fs::remove_file(path));
        }
    }

    /// Forgets a file of `session_id`, as a chat message takes it, or the
    /// browser deletes it, with its places on disk.
    pub fn remove(&self, session_id: &str, file_id: &str) {
        // Forget both records before another upload can reuse this ID.
        // As in placement and metrics, acquire files before disk.
        let mut files = self.lock();
        let removed = files
            .get_mut(session_id)
            .and_then(|files| files.remove(file_id));
        let mut disk = self.disk();
        let placed = disk
            .sessions
            .get_mut(session_id)
            .and_then(|session| session.files.remove(file_id));
        drop(disk);
        let stored = self
            .stored()
            .get_mut(session_id)
            .and_then(|session| session.files.remove(file_id));
        drop(files);
        if let Some(spooled) = removed.as_ref().and_then(|file| file.spooled.as_ref()) {
            // Best effort: a file that cannot be removed is left behind.
            drop(fs::remove_file(&spooled.path));
        }
        for path in placed
            .into_iter()
            .flat_map(|placed| placed.paths.into_values())
        {
            // Best effort: a file that cannot be removed is left behind.
            drop(fs::remove_file(path));
        }
        if let Some(stored) = stored {
            stored.remove();
        }
    }

    /// The object of a file of `session_id` in `target`'s store, under the
    /// random prefix of its value root, with a counter before the extension
    /// when another file of the root has that path. The file is written the
    /// first time, by parts from the disk when it went there as it arrived,
    /// and it then keeps its path. `None` when the session no longer has
    /// the file (Blitnoï extension).
    ///
    /// # Errors
    ///
    /// When a component is not one plain name, the file on disk cannot be
    /// read, or the store refuses the object.
    pub fn store(
        &self,
        session_id: &str,
        file_id: &str,
        target: &UploadTarget<'_>,
    ) -> io::Result<Option<StoredFile>> {
        self.store_with_writer(session_id, file_id, target, write_stored_file)
    }

    #[expect(
        clippy::significant_drop_tightening,
        reason = "the path is chosen and reserved under the lock"
    )]
    fn store_with_writer(
        &self,
        session_id: &str,
        file_id: &str,
        target: &UploadTarget<'_>,
        write: impl FnOnce(&UploadedFile, &UploadTarget<'_>, &str) -> io::Result<String>,
    ) -> io::Result<Option<StoredFile>> {
        let Some(file) = self.get(session_id, &[file_id.to_owned()]).pop() else {
            return Ok(None);
        };
        let components = target.components;
        let (Some(last), true) = (
            components.last(),
            components.iter().all(|part| is_plain_name(part)),
        ) else {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "an uploaded file's path must be plain names",
            ));
        };
        let size = file.size();
        let path = {
            let mut stored = self.stored();
            let session = stored.entry(session_id.to_owned()).or_default();
            if let Some(objects) = session.files.get(file_id)
                && let Some((_, path)) = objects.objects.get(target.root)
            {
                return Ok(Some(StoredFile {
                    path: path.clone(),
                    size,
                    digest: objects.digest.clone(),
                }));
            }
            let prefix = session
                .prefixes
                .entry(target.root.to_owned())
                .or_insert_with(|| hex(&random::<8>()))
                .clone();
            let taken: Vec<&String> = session
                .files
                .values()
                .filter_map(|objects| objects.objects.get(target.root).map(|(_, path)| path))
                .chain(session.reserved.iter())
                .collect();
            let mut parts = components.to_vec();
            let mut path = format!("{prefix}/{}", parts.join("/"));
            if taken.contains(&&path) {
                // Index only colliding names. Scanning every file again for
                // every suffix makes a batch of equal names cubic in size.
                let taken: HashSet<&String> = taken.into_iter().collect();
                let mut counter: u32 = 1;
                loop {
                    counter = counter
                        .checked_add(1)
                        .ok_or_else(|| io::Error::other("every numbered name is taken"))?;
                    if let Some(part) = parts.last_mut() {
                        *part = numbered(last, counter);
                    }
                    path = format!("{prefix}/{}", parts.join("/"));
                    if !taken.contains(&path) {
                        break;
                    }
                }
            }
            session.reserved.insert(path.clone());
            path
        };
        let reservation = StoredReservation {
            files: self,
            session_id,
            path: &path,
        };
        // Written out of the locks: a large file would hold up every
        // session's uploads. A session runs one script at a time.
        let digest = write(&file, target, &path)?;
        let files = self.lock();
        if !files
            .get(session_id)
            .and_then(|files| files.get(file_id))
            .is_some_and(|current| Arc::ptr_eq(current, &file))
        {
            drop(files);
            // A replacement or removal won while the object was written.
            // Do not publish its predecessor back into the placements.
            if target.delete_on_remove {
                // Best effort: a file that cannot be removed is left behind.
                drop(target.store.delete(&path));
            }
            return Ok(None);
        }
        self.stored()
            .entry(session_id.to_owned())
            .or_default()
            .files
            .entry(file_id.to_owned())
            .or_insert_with(|| StoredObjects {
                digest: digest.clone(),
                objects: HashMap::new(),
                delete_on_remove: target.delete_on_remove,
            })
            .objects
            .insert(target.root.to_owned(), (target.store.clone(), path.clone()));
        drop(files);
        drop(reservation);
        Ok(Some(StoredFile { path, size, digest }))
    }

    /// The path of a file of `session_id` in the value root named `root`:
    /// `components` under it, with a counter before the extension when
    /// another file of the root has that path. The file is written the first
    /// time, into the upload directory, made under `base` or the system's
    /// temporary directory, and it then keeps its path. `None` when the
    /// session no longer has the file.
    ///
    /// # Errors
    ///
    /// When a directory or the file cannot be made, or a component is not
    /// one plain name.
    pub fn place(
        &self,
        session_id: &str,
        file_id: &str,
        root: &str,
        components: &[String],
        base: Option<&FsPath>,
    ) -> io::Result<Option<PlacedFile>> {
        self.place_with_writer(
            session_id,
            file_id,
            root,
            components,
            base,
            write_placed_file,
        )
    }

    #[expect(
        clippy::too_many_lines,
        reason = "the steps of a placement, in the order they are taken"
    )]
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the file is checked and its path reserved under both locks"
    )]
    fn place_with_writer(
        &self,
        session_id: &str,
        file_id: &str,
        root: &str,
        components: &[String],
        base: Option<&FsPath>,
        write: impl FnOnce(&FsPath, Option<&FsPath>, &[u8]) -> io::Result<()>,
    ) -> io::Result<Option<PlacedFile>> {
        let Some(file) = self.get(session_id, &[file_id.to_owned()]).pop() else {
            return Ok(None);
        };
        let Some(name) = components
            .last()
            .filter(|_| components.iter().all(|part| is_plain_name(part)))
        else {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "an uploaded file's path must be plain names",
            ));
        };
        let size = file.size();
        // The path is chosen under the lock, and the file written without
        // it: a large file does not hold back the other sessions' uploads.
        let (session_directory, path, source, digest) = {
            let files = self.lock();
            if !files
                .get(session_id)
                .and_then(|files| files.get(file_id))
                .is_some_and(|current| Arc::ptr_eq(current, &file))
            {
                return Ok(None);
            }
            let mut disk = self.disk();
            if let Some(placed) = disk
                .sessions
                .get(session_id)
                .and_then(|session| session.files.get(file_id))
                && let Some(path) = placed.paths.get(root)
            {
                return Ok(Some(PlacedFile {
                    path: path.clone(),
                    size,
                    digest: placed.digest.clone(),
                }));
            }
            let session_directory = disk.session_directory(session_id, base)?;
            #[expect(clippy::expect_used, reason = "session_directory made the entry")]
            let session = disk.sessions.get_mut(session_id).expect("made above");
            let root_directory =
                session_directory.join(hex(&Blake2b::<U16>::digest(root.as_bytes())));
            let mut path = root_directory;
            path.extend(components);
            if session.reserved.contains(&path)
                || session
                    .files
                    .values()
                    .any(|placed| placed.paths.get(root) == Some(&path))
                || path.exists()
            {
                // Include in-flight writers, and keep checking the filesystem
                // for paths the manager does not know. No index is allocated
                // for the usual case of a name that is immediately available.
                let taken: HashSet<&PathBuf> = session
                    .files
                    .values()
                    .filter_map(|placed| placed.paths.get(root))
                    .chain(session.reserved.iter())
                    .collect();
                let mut counter: u32 = 1;
                loop {
                    counter = counter
                        .checked_add(1)
                        .ok_or_else(|| io::Error::other("every numbered name is taken"))?;
                    path.set_file_name(numbered(name, counter));
                    if !taken.contains(&path) && !path.exists() {
                        break;
                    }
                }
            }
            session.reserved.insert(path.clone());
            // Placed in another root already, or written as it arrived: the
            // same file, linked; else written now.
            let placed = session.files.get(file_id);
            let source = placed
                .and_then(|placed| placed.paths.values().next())
                .or_else(|| file.spooled.as_ref().map(|spooled| &spooled.path))
                .cloned();
            let digest = placed
                .map(|placed| placed.digest.clone())
                .or_else(|| file.spooled.as_ref().map(|spooled| spooled.digest.clone()));
            (session_directory, path, source, digest)
        };
        let written = write(&path, source.as_deref(), &file.data);
        let digest = digest.unwrap_or_else(|| hex(&Blake2b::<U16>::digest(&file.data)));
        let (current, recorded) = {
            // The identity check and recording are atomic with removal or
            // replacement. An old writer must never publish for a new upload
            // that happens to have the same ID.
            let files = self.lock();
            let current = files
                .get(session_id)
                .and_then(|files| files.get(file_id))
                .is_some_and(|current| Arc::ptr_eq(current, &file));
            let mut disk = self.disk();
            let Some(session) = disk
                .sessions
                .get_mut(session_id)
                .filter(|session| session.directory == session_directory)
            else {
                drop(disk);
                drop(files);
                // The session ended: remove anything the writer recreated.
                // Best effort: a file that cannot be removed is left behind.
                drop(fs::remove_dir_all(&session_directory));
                return Ok(None);
            };
            let recorded = (current && written.is_ok()).then(|| {
                let placed = session
                    .files
                    .entry(file_id.to_owned())
                    .or_insert_with(|| Placed {
                        digest: digest.clone(),
                        paths: HashMap::new(),
                    });
                // Another call may have placed this upload in the root first.
                placed
                    .paths
                    .entry(root.to_owned())
                    .or_insert_with(|| path.clone())
                    .clone()
            });
            (current, recorded)
        };
        // Keep the reservation until cleanup is done, so an old writer
        // cannot remove a path another upload has just claimed.
        if recorded.as_ref() != Some(&path)
            && !matches!(&written, Err(error) if error.kind() == io::ErrorKind::AlreadyExists)
        {
            // Best effort: a file that cannot be removed is left behind.
            drop(fs::remove_file(&path));
        }
        if let Some(session) = self.disk().sessions.get_mut(session_id)
            && session.directory == session_directory
        {
            session.reserved.remove(&path);
        }
        if !current {
            return Ok(None);
        }
        written?;
        Ok(recorded.map(|recorded_path| PlacedFile {
            path: recorded_path,
            size,
            digest,
        }))
    }

    /// Sets how uploads go to disk: over `threshold` bytes (`None` for
    /// never), in the sessions whose script used an `on_disk` uploader, or
    /// in every session with `all_sessions`, under `base`. With `eager`,
    /// the upload directory is made now.
    ///
    /// # Errors
    ///
    /// When `eager` and the directory cannot be made: uploads then stay in
    /// memory, and `on_disk` uploaders fail.
    pub fn configure(
        &self,
        threshold: Option<u64>,
        all_sessions: bool,
        base: Option<PathBuf>,
        eager: bool,
    ) -> io::Result<()> {
        let mut disk = self.disk();
        disk.threshold = threshold;
        disk.all_sessions = all_sessions;
        disk.base = base;
        disk.unavailable = false;
        if eager && let Err(error) = disk.directory(None) {
            disk.unavailable = true;
            drop(disk);
            return Err(error);
        }
        Ok(())
    }

    /// The session's script used an `on_disk` uploader: its uploads over the
    /// threshold go to disk as they arrive, until it ends.
    pub fn spool_session(&self, session_id: &str) {
        self.disk().spooling.insert(session_id.to_owned());
    }

    /// Above how many bytes an upload of the session goes to disk as it
    /// arrives; `None` when it stays in memory.
    pub(crate) fn spool_threshold(&self, session_id: &str) -> Option<u64> {
        let disk = self.disk();
        if disk.unavailable {
            return None;
        }
        let threshold = disk.threshold?;
        (disk.all_sessions || disk.spooling.contains(session_id)).then_some(threshold)
    }

    /// A new file for an upload of the session to go to as it arrives.
    /// Makes directories: for a thread where blocking is allowed. Not for a
    /// session no browser is connected to any more, whose directory would
    /// be made again after it was removed: checked under the lock that
    /// removing it takes.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "checked and made under the lock that removing it takes"
    )]
    fn partial(&self, app: &App, session_id: &str) -> io::Result<Partial> {
        let mut disk = self.disk();
        if !app.is_active_session(session_id) {
            return Err(io::Error::new(
                io::ErrorKind::NotConnected,
                "the session ended during the upload",
            ));
        }
        let directory = disk.session_directory(session_id, None)?.join("spool");
        private_directory(&directory, true)?;
        let path = directory.join(format!(".partial-{}", hex(&random::<8>())));
        let file = tokio::fs::File::from_std(private_open(&path)?);
        Ok(Partial {
            path,
            file,
            done: false,
        })
    }

    /// The upload arrived whole: its file takes its ID, and a random part,
    /// so that the file of an earlier upload under the same ID, which
    /// `insert` removes once it is replaced, is not this one.
    async fn commit(file_id: &str, mut partial: Partial) -> io::Result<PathBuf> {
        if !is_plain_name(file_id) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid file ID",
            ));
        }
        let path = partial
            .path
            .with_file_name(format!("{file_id}.{}", hex(&random::<8>())));
        partial.file.flush().await?;
        tokio::fs::rename(&partial.path, &path).await?;
        partial.done = true;
        Ok(path)
    }

    /// The process's upload directory, once made.
    pub fn directory(&self) -> Option<PathBuf> {
        self.disk().directory.clone()
    }

    /// Deletes the upload directory, as the server stops.
    pub fn remove_directory(&self) {
        let mut disk = self.disk();
        disk.sessions.clear();
        if let Some(directory) = disk.directory.take() {
            // Best effort: a file that cannot be removed is left behind.
            drop(fs::remove_dir_all(directory));
        }
    }

    /// The memory the files take, for `/_stcore/metrics`: none while there
    /// are no files, as in Streamlit; and the files on disk, apart, once
    /// there are some.
    pub(crate) fn memory_stats(&self) -> Vec<crate::metrics::CacheStat> {
        let sessions = self.lock();
        let disk = self.disk();
        let mut in_memory: u64 = 0;
        let mut on_disk = Vec::new();
        #[expect(
            clippy::iter_over_hash_type,
            reason = "the sizes are summed, in any order"
        )]
        for (session_id, files) in sessions.iter() {
            for file in files.values() {
                let placed = disk
                    .sessions
                    .get(session_id)
                    .is_some_and(|session| session.files.contains_key(&file.file_id));
                if file.spooled.is_some() || placed {
                    on_disk.push(file.size());
                }
                if file.spooled.is_none() {
                    in_memory = in_memory
                        .saturating_add(u64::try_from(file.data.len()).unwrap_or(u64::MAX));
                }
            }
        }
        drop(disk);
        if sessions.values().all(HashMap::is_empty) {
            return Vec::new();
        }
        drop(sessions);
        let stat = |category_name: &str, byte_length| crate::metrics::CacheStat {
            category_name: category_name.to_owned(),
            cache_name: String::new(),
            byte_length,
        };
        let mut stats = vec![stat("UploadedFileManager", in_memory)];
        if !on_disk.is_empty() {
            stats.push(stat("UploadedFileManager (disk)", on_disk.iter().sum()));
        }
        stats
    }

    pub(crate) fn remove_session_files(&self, session_id: &str) {
        let mut files = self.lock();
        files.remove(session_id);
        // Objects outlive their session (Blitnoï extension).
        self.stored().remove(session_id);
        let mut disk = self.disk();
        disk.spooling.remove(session_id);
        let session = disk.sessions.remove(session_id);
        drop(disk);
        self.admission().sessions.remove(session_id);
        drop(files);
        if let Some(session) = session {
            // Best effort: a file that cannot be removed is left behind.
            drop(fs::remove_dir_all(session.directory));
        }
    }

    fn lock(&self) -> MutexGuard<'_, Sessions> {
        self.files.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn stored(&self) -> MutexGuard<'_, HashMap<String, SessionStored>> {
        self.stored.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn disk(&self) -> MutexGuard<'_, Disk> {
        self.disk.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn admission(&self) -> MutexGuard<'_, Admission> {
        self.admission
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
    }
}

/// Whether a path component names one entry, and nothing above it.
fn is_plain_name(part: &str) -> bool {
    let mut components = std::path::Path::new(part).components();
    !part.contains(['/', '\\', '\0'])
        // On Windows, a colon names a drive (`C:x`, which a path joined to
        // it would replace the folder with) or a stream of a file.
        && (!cfg!(windows) || !part.contains(':'))
        // One name: not `.` or `..`, nor a root or a prefix.
        && matches!(
            (components.next(), components.next()),
            (Some(std::path::Component::Normal(_)), None)
        )
}

/// `name` with a counter before its extension: `data (2).csv`.
fn numbered(name: &str, counter: u32) -> String {
    match name.rsplit_once('.') {
        Some((stem, extension)) if !stem.is_empty() => format!("{stem} ({counter}).{extension}"),
        _ => format!("{name} ({counter})"),
    }
}

/// An upload going to disk as it arrives, deleted unless it completes.
struct Partial {
    path: PathBuf,
    file: tokio::fs::File,
    done: bool,
}

impl Drop for Partial {
    fn drop(&mut self) {
        if !self.done {
            // Best effort: a file that cannot be removed is left behind.
            drop(fs::remove_file(&self.path));
        }
    }
}

/// What an upload became: bytes, or a file on disk.
enum Received {
    Memory(Bytes),
    Disk {
        partial: Partial,
        size: u64,
        digest: String,
    },
}

/// Receives a file of a spooling session: in memory up to `threshold`
/// bytes, then on disk as it arrives, never over `max` bytes. The disk is
/// written off the runtime's threads: a slow disk holds up no other
/// connection.
#[expect(
    clippy::result_large_err,
    reason = "the error is the response the endpoint sends at once"
)]
async fn receive(
    field: &mut Field<'_>,
    app: &Arc<App>,
    threshold: u64,
    max: usize,
    session_id: &str,
) -> Result<Received, Response> {
    let mut memory = Vec::new();
    let mut hasher = Blake2b::<U16>::new();
    let mut size = 0_u64;
    let mut partial: Option<Partial> = None;
    let max = u64::try_from(max).unwrap_or(u64::MAX);
    loop {
        let chunk = match field.chunk().await {
            Ok(Some(chunk)) => chunk,
            Ok(None) => break,
            Err(error) => return Err(multipart_error(error.status(), error.body_text())),
        };
        size = size.saturating_add(u64::try_from(chunk.len()).unwrap_or(u64::MAX));
        if size > max {
            return Err(too_large());
        }
        hasher.update(&chunk);
        if partial.is_none() && size > threshold {
            let session_id = session_id.to_owned();
            let app = Arc::clone(app);
            let mut new =
                tokio::task::spawn_blocking(move || uploaded_files().partial(&app, &session_id))
                    .await
                    .unwrap_or_else(|_| Err(io::Error::other("the upload directory was not made")))
                    .map_err(|error| {
                        if error.kind() == io::ErrorKind::NotConnected {
                            invalid_session()
                        } else {
                            insufficient_storage(&error)
                        }
                    })?;
            // Taken, the buffer is freed once written, not kept: the rest of
            // the upload goes to the file.
            new.file
                .write_all(&std::mem::take(&mut memory))
                .await
                .map_err(|error| insufficient_storage(&error))?;
            partial = Some(new);
        }
        match &mut partial {
            Some(partial) => partial
                .file
                .write_all(&chunk)
                .await
                .map_err(|error| insufficient_storage(&error))?,
            None => memory.extend_from_slice(&chunk),
        }
    }
    Ok(partial.map_or_else(
        || Received::Memory(Bytes::from(memory)),
        |partial| Received::Disk {
            partial,
            size,
            digest: hex(&hasher.finalize()),
        },
    ))
}

fn insufficient_storage(error: &io::Error) -> Response {
    crate::log::log(
        crate::log::Level::Error,
        &format!("An upload could not be stored on disk: {error}"),
    );
    (StatusCode::INSUFFICIENT_STORAGE, "Insufficient storage").into_response()
}

fn write_stored_file(
    file: &UploadedFile,
    target: &UploadTarget<'_>,
    path: &str,
) -> io::Result<String> {
    let content_type = (!file.mimetype.is_empty()).then_some(file.mimetype.as_str());
    let failed = |error: blitnoi_storage::StorageError| io::Error::other(error.message);
    if let Some(spooled) = &file.spooled {
        let mut writer = target
            .store
            .writer(path, content_type, target.chunk, target.concurrent)
            .map_err(failed)?;
        let mut source = fs::File::open(&spooled.path)?;
        let mut buffer = vec![0; target.chunk.max(1)];
        loop {
            let read = io::Read::read(&mut source, &mut buffer)?;
            if read == 0 {
                break;
            }
            #[expect(
                clippy::indexing_slicing,
                reason = "a read returns at most the buffer's length"
            )]
            writer
                .write(Bytes::copy_from_slice(&buffer[..read]))
                .map_err(failed)?;
        }
        writer.close().map_err(failed)?;
        Ok(spooled.digest.clone())
    } else {
        target
            .store
            .write(path, file.data.clone(), content_type, true)
            .map_err(failed)?;
        Ok(hex(&Blake2b::<U16>::digest(&file.data)))
    }
}

fn write_placed_file(path: &FsPath, source: Option<&FsPath>, data: &[u8]) -> io::Result<()> {
    let Some(directory) = path.parent() else {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "a placed file has no directory",
        ));
    };
    private_directory(directory, true)?;
    source.map_or_else(
        || private_file(path, data),
        |existing| link_or_copy(existing, path),
    )
}

fn link_or_copy(from: &FsPath, to: &FsPath) -> io::Result<()> {
    if fs::hard_link(from, to).is_err() {
        fs::copy(from, to)?;
    }
    Ok(())
}

/// Makes a directory only its owner can enter.
fn private_directory(path: &FsPath, recursive: bool) -> io::Result<()> {
    let mut builder = fs::DirBuilder::new();
    builder.recursive(recursive);
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(&mut builder, 0o700);
    builder.create(path)
}

/// Writes a new file only its owner can read: never over another, nor
/// through a link.
fn private_file(path: &FsPath, data: &[u8]) -> io::Result<()> {
    let result = private_open(path).and_then(|mut file| file.write_all(data));
    if result.is_err() {
        // Best effort: a file that cannot be removed is left behind.
        drop(fs::remove_file(path));
    }
    result
}

/// Creates a new file only its owner can read: never over another, nor
/// through a link.
fn private_open(path: &FsPath) -> io::Result<fs::File> {
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    options.open(path)
}

fn random<const N: usize>() -> [u8; N] {
    let mut bytes = [0; N];
    #[expect(
        clippy::expect_used,
        reason = "a token needs random bytes; without a source the server cannot go on"
    )]
    getrandom::fill(&mut bytes).expect("the system has no source of random bytes");
    bytes
}

/// Receives one file, as a multipart form, for a session that exists.
#[expect(
    clippy::too_many_lines,
    reason = "the steps of an upload, in the order they are taken"
)]
pub(crate) async fn put(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    Path((session_id, file_id)): Path<(String, String)>,
    headers: HeaderMap,
    multipart: Result<Multipart, MultipartRejection>,
) -> Response {
    if app.xsrf_protection() && !xsrf::is_valid_request(&headers) {
        return forbidden();
    }
    if !app.is_active_session(&session_id) {
        return invalid_session();
    }
    if !is_sessions_viewer(
        &runner,
        app.http_options().gateway.as_deref(),
        &session_id,
        &headers,
    )
    .await
    {
        return anothers_session();
    }
    // The largest file in its multipart envelope; the file itself is
    // checked as it arrives. A body of unknown length may be as large.
    let limit = u64::try_from(
        app.max_upload_bytes()
            .saturating_add(MULTIPART_OVERHEAD_BYTES),
    )
    .unwrap_or(u64::MAX);
    let mut length = limit;
    if let Some(value) = headers
        .get(CONTENT_LENGTH)
        .filter(|value| !value.is_empty())
    {
        match value
            .to_str()
            .ok()
            .and_then(|value| value.trim().parse::<u64>().ok())
        {
            Some(value) if value > limit => {
                return too_large();
            }
            Some(value) => length = value,
            None => {
                return (StatusCode::BAD_REQUEST, "Invalid Content-Length header").into_response();
            }
        }
    }
    // The body can be no longer: its bytes are the session's until the
    // file is stored, or the upload fails.
    let _reservation = match uploaded_files().reserve(&session_id, &file_id, length) {
        Ok(reservation) => reservation,
        Err(Refusal::NotIssued) => {
            return (
                StatusCode::FORBIDDEN,
                "This file ID was not issued to the session",
            )
                .into_response();
        }
        Err(Refusal::OverQuota) => {
            return (
                StatusCode::PAYLOAD_TOO_LARGE,
                "The session's uploads would exceed their quota",
            )
                .into_response();
        }
    };
    // In a spooling session, a large upload goes to disk as it arrives.
    let threshold = uploaded_files().spool_threshold(&session_id);
    let mut uploads = Vec::new();
    // A body that is not a multipart form holds no file.
    if let Ok(mut multipart) = multipart {
        loop {
            match multipart.next_field().await {
                Ok(Some(mut field)) => {
                    let Some(name) = field.file_name().map(str::to_owned) else {
                        continue;
                    };
                    let mimetype = field
                        .headers()
                        .get(CONTENT_TYPE)
                        .and_then(|value| value.to_str().ok())
                        .unwrap_or("application/octet-stream")
                        .to_owned();
                    let received = match threshold {
                        None => match field.bytes().await {
                            Ok(data) => Received::Memory(data),
                            Err(error) => {
                                return multipart_error(error.status(), error.body_text());
                            }
                        },
                        Some(threshold) => {
                            match receive(
                                &mut field,
                                &app,
                                threshold,
                                app.max_upload_bytes(),
                                &session_id,
                            )
                            .await
                            {
                                Ok(received) => received,
                                Err(response) => return response,
                            }
                        }
                    };
                    uploads.push((name, mimetype, received));
                }
                Ok(None) => break,
                Err(error) => return multipart_error(error.status(), error.body_text()),
            }
        }
    }
    if uploads.len() != 1 {
        let message = format!("Expected 1 file, but got {}", uploads.len());
        return (StatusCode::BAD_REQUEST, message).into_response();
    }
    let (name, mimetype, received) = uploads.remove(0);
    let file = match received {
        Received::Memory(data) => {
            if data.len() > app.max_upload_bytes() {
                return too_large();
            }
            UploadedFile {
                file_id,
                name,
                mimetype,
                data,
                spooled: None,
            }
        }
        Received::Disk {
            partial,
            size,
            digest,
        } => match UploadedFiles::commit(&file_id, partial).await {
            Ok(path) => UploadedFile {
                file_id,
                name,
                mimetype,
                data: Bytes::new(),
                spooled: Some(Spooled { path, size, digest }),
            },
            Err(error) => return insufficient_storage(&error),
        },
    };
    let upload_app = Arc::clone(&app);
    // Replacement also cleans up stored objects, which may require network I/O.
    let added = tokio::task::spawn_blocking(move || {
        uploaded_files().add_while_connected(&upload_app, &session_id, file)
    })
    .await
    .unwrap_or(false);
    if !added {
        return invalid_session();
    }
    (StatusCode::NO_CONTENT, upload_headers(&app, &headers)).into_response()
}

/// The answer to an upload for a session no browser is connected to, as
/// Streamlit words it.
fn invalid_session() -> Response {
    (
        StatusCode::BAD_REQUEST,
        "Invalid session_id. This is likely caused by a multi-replica deployment \
         without sticky sessions / session affinity. See \
         https://docs.streamlit.io/develop/concepts/architecture/architecture\
         #websockets-and-session-management",
    )
        .into_response()
}

/// Whether a request comes from the viewer of `session_id`: anyone, for a
/// session of no one, as in Streamlit; else only a request of the same
/// identity, which the XSRF token, any browser's, does not tell.
async fn is_sessions_viewer(
    runner: &Arc<dyn ScriptRunner>,
    gateway: Option<&crate::gateway::Gateway>,
    session_id: &str,
    headers: &HeaderMap,
) -> bool {
    let Some(viewer) = crate::session::viewer_key_of_session(session_id) else {
        return true;
    };
    crate::auth::viewer_of_request(runner, gateway, true, headers)
        .await
        .is_some_and(|requester| requester == viewer)
}

fn anothers_session() -> Response {
    (
        StatusCode::FORBIDDEN,
        "This session belongs to another viewer",
    )
        .into_response()
}

/// Deletes a file the browser uploaded.
pub(crate) async fn delete(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    Path((session_id, file_id)): Path<(String, String)>,
    headers: HeaderMap,
) -> Response {
    if app.xsrf_protection() && !xsrf::is_valid_request(&headers) {
        return forbidden();
    }
    // A session in the store keeps its files but no longer says whose
    // they are: they wait for its viewer to come back.
    if !app.is_active_session(&session_id) {
        return invalid_session();
    }
    if !is_sessions_viewer(
        &runner,
        app.http_options().gateway.as_deref(),
        &session_id,
        &headers,
    )
    .await
    {
        return anothers_session();
    }
    // The file may be on disk: off the runtime's threads.
    // A removal that panicked leaves the file to the session's end.
    drop(tokio::task::spawn_blocking(move || uploaded_files().remove(&session_id, &file_id)).await);
    (StatusCode::NO_CONTENT, upload_headers(&app, &headers)).into_response()
}

pub(crate) async fn preflight(State(app): State<Arc<App>>, headers: HeaderMap) -> Response {
    (StatusCode::NO_CONTENT, upload_headers(&app, &headers)).into_response()
}

/// What Streamlit allows the page it serves to send: with XSRF protection,
/// credentials, from the page it serves; else what the CORS options allow.
fn upload_headers(app: &App, request: &HeaderMap) -> HeaderMap {
    let mut headers = HeaderMap::new();
    headers.insert(
        ACCESS_CONTROL_ALLOW_METHODS,
        HeaderValue::from_static("PUT, OPTIONS, DELETE"),
    );
    if !app.xsrf_protection() {
        headers.insert(
            ACCESS_CONTROL_ALLOW_HEADERS,
            HeaderValue::from_static("Content-Type"),
        );
        if let Some(origin) = app.http_options().cors_origin(request.get(ORIGIN)) {
            headers.insert(ACCESS_CONTROL_ALLOW_ORIGIN, origin);
        }
        return headers;
    }
    let pairs = [
        (
            ACCESS_CONTROL_ALLOW_HEADERS,
            "X-Xsrftoken, Content-Type".to_owned(),
        ),
        (ACCESS_CONTROL_ALLOW_ORIGIN, app.browser_url()),
        (VARY, "Origin".to_owned()),
        (ACCESS_CONTROL_ALLOW_CREDENTIALS, "true".to_owned()),
    ];
    for (name, value) in pairs {
        if let Ok(value) = HeaderValue::from_str(&value) {
            headers.insert(name, value);
        }
    }
    headers
}

fn forbidden() -> Response {
    (StatusCode::FORBIDDEN, "XSRF token missing or invalid").into_response()
}

fn too_large() -> Response {
    (StatusCode::PAYLOAD_TOO_LARGE, "File too large").into_response()
}

fn multipart_error(status: StatusCode, message: String) -> Response {
    if status == StatusCode::PAYLOAD_TOO_LARGE {
        too_large()
    } else {
        (StatusCode::BAD_REQUEST, message).into_response()
    }
}

#[cfg(test)]
mod tests {
    use std::fmt::Write as _;

    use axum::body::{Body, to_bytes};
    use axum::http::Request;
    use tower::ServiceExt as _;

    use super::*;
    use crate::{Assets, ScriptRun, router};

    const BOUNDARY: &str = "blitnoi-boundary";
    /// A token masked two ways, as a cookie and as the header.
    const COOKIE_TOKEN: &str = "2|00000000|0102030405060708090a0b0c0d0e0f10|1";
    const HEADER_TOKEN: &str = "2|01010101|0003020504070609080b0a0d0c0f0e11|1";

    fn multipart_body(parts: &[(&str, Option<&str>, &str)]) -> String {
        let mut body = String::new();
        for (name, filename, content) in parts {
            write!(body, "--{BOUNDARY}\r\n").unwrap();
            match filename {
                Some(filename) => write!(
                    body,
                    "Content-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n\
                     Content-Type: text/plain\r\n\r\n"
                ),
                None => write!(
                    body,
                    "Content-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                ),
            }
            .unwrap();
            body.push_str(content);
            body.push_str("\r\n");
        }
        write!(body, "--{BOUNDARY}--\r\n").unwrap();
        body
    }

    async fn send(
        app: App,
        method: &str,
        uri: &str,
        body: String,
        token: Option<&str>,
    ) -> (StatusCode, HeaderMap, String) {
        let mut request = Request::builder()
            .method(method)
            .uri(uri)
            .header(
                "content-type",
                format!("multipart/form-data; boundary={BOUNDARY}"),
            )
            .header("cookie", format!("{}={COOKIE_TOKEN}", xsrf::COOKIE_NAME));
        if let Some(token) = token {
            request = request.header("x-xsrftoken", token);
        }
        let response = router(Assets::from_files([]), app, |_: ScriptRun| {})
            .oneshot(request.body(Body::from(body)).unwrap())
            .await
            .unwrap();
        let status = response.status();
        let headers = response.headers().clone();
        let received = to_bytes(response.into_body(), usize::MAX).await.unwrap();
        (
            status,
            headers,
            String::from_utf8(received.to_vec()).unwrap(),
        )
    }

    fn app_with_session(session_id: &str) -> App {
        let app = App::new("app.py").with_server_port(8600);
        // A connected session, whose takeovers nobody listens to.
        drop(app.activate(session_id.into(), Arc::default()));
        app
    }

    fn memory_store(name: &str) -> Store {
        let location = blitnoi_storage::Location::parse(&format!("memory://{name}/in")).unwrap();
        Store::open(&location, &blitnoi_storage::Credentials::default()).unwrap()
    }

    fn csv(file_id: &str, data: &'static str) -> UploadedFile {
        UploadedFile {
            file_id: file_id.to_owned(),
            name: "data.csv".to_owned(),
            mimetype: "text/csv".to_owned(),
            data: Bytes::from_static(data.as_bytes()),
            spooled: None,
        }
    }

    fn target<'a>(store: &'a Store, root: &'a str, name: &'a [String]) -> UploadTarget<'a> {
        UploadTarget {
            store,
            root,
            components: name,
            chunk: 8 << 20,
            concurrent: 2,
            delete_on_remove: true,
        }
    }

    #[test]
    fn plain_names_are_one_name_each() {
        for name in ["data.csv", "a.", "report 10h30.csv", "..data", "été.txt"] {
            assert!(is_plain_name(name), "{name}");
        }
        for name in ["", ".", "..", "a/b", "a\\b", "a\0b", "/etc"] {
            assert!(!is_plain_name(name), "{name}");
        }
        assert_eq!(is_plain_name("C:x"), !cfg!(windows), "a drive, on Windows");
        assert_eq!(is_plain_name("a.txt:stream"), !cfg!(windows));
    }

    #[test]
    fn files_in_stores_keep_their_names_once_per_root() {
        let files = UploadedFiles::default();
        let store = memory_store("stored-names");
        let name = ["data.csv".to_owned()];
        files.add("st1", csv("f1", "one"));
        files.add("st1", csv("f2", "two"));

        let first = files
            .store("st1", "f1", &target(&store, "w", &name))
            .unwrap()
            .unwrap();
        let second = files
            .store("st1", "f2", &target(&store, "w", &name))
            .unwrap()
            .unwrap();

        let (prefix, first_name) = first.path.split_once('/').unwrap();
        assert_eq!(first_name, "data.csv");
        assert_eq!(second.path, format!("{prefix}/data (2).csv"));
        assert_eq!(store.read(&first.path).unwrap(), "one");
        assert_eq!(first.size, 3);
        let again = files
            .store("st1", "f1", &target(&store, "w", &name))
            .unwrap();
        assert_eq!(again, Some(first));
        let missing = files
            .store("st1", "nope", &target(&store, "w", &name))
            .unwrap();
        assert!(missing.is_none());
    }

    #[test]
    fn replacing_an_upload_invalidates_every_stored_root() {
        for delete_on_remove in [false, true] {
            let files = UploadedFiles::default();
            let store = memory_store("stored-replacements");
            let name = ["data.csv".to_owned()];
            files.add("s", csv("f", "old"));
            let targets = ["first", "second"].map(|root| UploadTarget {
                delete_on_remove,
                ..target(&store, root, &name)
            });
            let before: Vec<_> = targets
                .iter()
                .map(|target| files.store("s", "f", target).unwrap().unwrap())
                .collect();
            files.add("s", csv("f", "new content"));
            for (target, old) in targets.iter().zip(before) {
                assert_eq!(store.exists(&old.path).unwrap(), !delete_on_remove);
                let new = files.store("s", "f", target).unwrap().unwrap();
                assert_eq!(store.read(&new.path).unwrap(), "new content");
                assert_eq!(new.size, 11);
                assert_ne!(new.digest, old.digest);
                assert_ne!(new.path, old.path);
                if !delete_on_remove {
                    assert_eq!(store.read(&old.path).unwrap(), "old");
                }
                assert_eq!(files.store("s", "f", target).unwrap(), Some(new));
            }
            assert!(files.stored()["s"].reserved.is_empty());
        }
    }

    #[test]
    fn a_superseded_store_write_cannot_publish_or_delete_the_replacement() {
        for delete_on_remove in [false, true] {
            for end_session in [false, true] {
                let files = UploadedFiles::default();
                let store = memory_store("stored-race");
                let name = ["data.csv".to_owned()];
                let target = UploadTarget {
                    delete_on_remove,
                    ..target(&store, "w", &name)
                };
                files.add("s", csv("f", "old"));
                let mut old_path = None;
                let mut replacement = None;
                let old = files
                    .store_with_writer("s", "f", &target, |file, target, path| {
                        let digest = write_stored_file(file, target, path)?;
                        old_path = Some(path.to_owned());
                        if end_session {
                            files.remove_session_files("s");
                        }
                        files.add("s", csv("f", "new content"));
                        replacement = files.store("s", "f", target)?;
                        Ok(digest)
                    })
                    .unwrap();
                assert!(old.is_none());
                let replacement = replacement.unwrap();
                let old_path = old_path.unwrap();
                assert_ne!(old_path, replacement.path);
                assert_eq!(store.exists(&old_path).unwrap(), !delete_on_remove);
                assert_eq!(store.read(&replacement.path).unwrap(), "new content");
                assert_eq!(replacement.size, 11);
                assert_eq!(files.store("s", "f", &target).unwrap(), Some(replacement));
                assert!(files.stored()["s"].reserved.is_empty());
            }
        }
    }

    #[test]
    fn a_failed_store_write_releases_its_path_for_retry() {
        let files = UploadedFiles::default();
        let store = memory_store("stored-failed-write");
        let name = ["data.csv".to_owned()];
        let target = target(&store, "w", &name);
        files.add("s", csv("f", "content"));
        files
            .store_with_writer("s", "f", &target, |_, _, _| {
                Err(io::Error::other("store unavailable"))
            })
            .unwrap_err();
        assert!(files.stored()["s"].reserved.is_empty());
        let stored = files.store("s", "f", &target).unwrap().unwrap();
        assert!(stored.path.ends_with("/data.csv"));
        assert_eq!(store.read(&stored.path).unwrap(), "content");
    }

    #[test]
    fn removing_a_file_deletes_its_object_unless_asked_not_to() {
        let files = UploadedFiles::default();
        let store = memory_store("stored-removal");
        let name = ["data.csv".to_owned()];
        files.add("st2", csv("gone", "1"));
        files.add("st2", csv("kept", "2"));
        let gone = files
            .store("st2", "gone", &target(&store, "w", &name))
            .unwrap()
            .unwrap();
        let keep = UploadTarget {
            delete_on_remove: false,
            ..target(&store, "v", &name)
        };
        let kept = files.store("st2", "kept", &keep).unwrap().unwrap();

        files.remove("st2", "gone");
        files.remove("st2", "kept");

        assert!(!store.exists(&gone.path).unwrap());
        assert!(store.exists(&kept.path).unwrap());
    }

    #[test]
    fn objects_outlive_their_session() {
        let files = UploadedFiles::default();
        let store = memory_store("stored-session");
        files.add("st3", csv("f", "x"));
        let name = ["data.csv".to_owned()];
        let stored = files
            .store("st3", "f", &target(&store, "w", &name))
            .unwrap()
            .unwrap();

        files.remove_session_files("st3");

        assert_eq!(store.read(&stored.path).unwrap(), "x");
    }

    #[test]
    fn files_that_went_to_disk_go_to_the_store_by_parts() {
        let dir = std::env::temp_dir().join(format!("blitnoi-stored-{}", hex(&random::<4>())));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("spooled");
        fs::write(&path, "0123456789").unwrap();
        let files = UploadedFiles::default();
        files.add(
            "st4",
            UploadedFile {
                file_id: "big".to_owned(),
                name: "big.bin".to_owned(),
                mimetype: String::new(),
                data: Bytes::new(),
                spooled: Some(Spooled {
                    path,
                    size: 10,
                    digest: "d".to_owned(),
                }),
            },
        );
        let store = memory_store("stored-spooled");
        let name = ["big.bin".to_owned()];
        let by_parts = UploadTarget {
            chunk: 4,
            ..target(&store, "w", &name)
        };

        let stored = files.store("st4", "big", &by_parts).unwrap().unwrap();

        assert_eq!(store.read(&stored.path).unwrap(), "0123456789");
        assert_eq!((stored.size, stored.digest.as_str()), (10, "d"));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn files_on_disk_keep_their_names_and_go_with_them() {
        let files = UploadedFiles::default();
        let base = std::env::temp_dir().join(format!("blitnoi-test-{}", hex(&random::<4>())));
        fs::create_dir_all(&base).unwrap();
        for (file_id, data) in [("f1", "one"), ("f2", "two")] {
            files.add(
                "s1",
                UploadedFile {
                    file_id: file_id.to_owned(),
                    name: "data.csv".to_owned(),
                    mimetype: "text/csv".to_owned(),
                    data: Bytes::from_static(data.as_bytes()),
                    spooled: None,
                },
            );
        }
        let names = ["data.csv".to_owned()];

        let first = files
            .place("s1", "f1", "w", &names, Some(&base))
            .unwrap()
            .unwrap();
        let second = files
            .place("s1", "f2", "w", &names, Some(&base))
            .unwrap()
            .unwrap();
        let again = files
            .place("s1", "f1", "w", &names, Some(&base))
            .unwrap()
            .unwrap();

        assert_eq!(first, again);
        assert_eq!(first.path.file_name().unwrap(), "data.csv");
        assert_eq!(second.path.file_name().unwrap(), "data (2).csv");
        assert_eq!(first.path.parent(), second.path.parent());
        assert_eq!(fs::read(&second.path).unwrap(), b"two");
        assert_eq!(first.size, 3);
        assert_ne!(first.digest, second.digest);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt as _;
            let mode = |path: &FsPath| fs::metadata(path).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode(&first.path), 0o600);
            assert_eq!(mode(&files.directory().unwrap()), 0o700);
        }
        assert!(
            files
                .place("s1", "missing", "w", &names, Some(&base))
                .unwrap()
                .is_none()
        );
        let escape = ["..".to_owned(), "x".to_owned()];
        files
            .place("s1", "f1", "v", &escape, Some(&base))
            .unwrap_err();

        files.remove("s1", "f1");
        assert!(!first.path.exists());
        files.remove_session_files("s1");
        assert!(!second.path.exists());
        files.remove_directory();
        assert!(files.directory().is_none());
        fs::remove_dir_all(base).unwrap();
    }

    fn uploads_named(files: &UploadedFiles, session_id: &str, count: usize, size: usize) {
        for index in 0..count {
            files.add(
                session_id,
                UploadedFile {
                    file_id: format!("f{index}"),
                    name: "data.csv".to_owned(),
                    mimetype: "text/csv".to_owned(),
                    data: Bytes::from(vec![u8::try_from(index).unwrap(); size]),
                    spooled: None,
                },
            );
        }
    }

    #[test]
    fn an_old_placement_cannot_publish_or_delete_a_replacement_upload() {
        for remove_first in [false, true] {
            for place_replacement_first in [false, true] {
                for write_fails in [false, true] {
                    let files = UploadedFiles::default();
                    let base =
                        std::env::temp_dir().join(format!("blitnoi-test-{}", hex(&random::<4>())));
                    fs::create_dir_all(&base).unwrap();
                    uploads_named(&files, "s1", 1, 32);
                    let names = ["data.csv".to_owned()];
                    let mut old_path = None;
                    let mut replacement = None;

                    let old = files
                        .place_with_writer(
                            "s1",
                            "f0",
                            "w",
                            &names,
                            Some(&base),
                            |path, source, data| {
                                write_placed_file(path, source, data)?;
                                old_path = Some(path.to_owned());
                                // Pause the old placement after writing, before
                                // recording. No sleeps or scheduling assumptions.
                                if remove_first {
                                    files.remove("s1", "f0");
                                }
                                files.add(
                                    "s1",
                                    UploadedFile {
                                        file_id: "f0".to_owned(),
                                        name: "data.csv".to_owned(),
                                        mimetype: "text/csv".to_owned(),
                                        data: Bytes::from_static(b"new content"),
                                        spooled: None,
                                    },
                                );
                                if place_replacement_first {
                                    replacement =
                                        files.place("s1", "f0", "w", &names, Some(&base))?;
                                }
                                if write_fails {
                                    Err(io::Error::other("interrupted write"))
                                } else {
                                    Ok(())
                                }
                            },
                        )
                        .unwrap();

                    assert!(old.is_none());
                    assert!(!old_path.unwrap().exists());
                    let placed = files
                        .place("s1", "f0", "w", &names, Some(&base))
                        .unwrap()
                        .unwrap();
                    if let Some(replacement) = replacement {
                        assert_eq!(placed, replacement);
                    }
                    assert_eq!(fs::read(&placed.path).unwrap(), b"new content");
                    assert_eq!(placed.size, 11);
                    assert_eq!(placed.digest, hex(&Blake2b::<U16>::digest(b"new content")));
                    assert_eq!(
                        fs::read_dir(placed.path.parent().unwrap()).unwrap().count(),
                        1
                    );
                    assert!(files.disk().sessions["s1"].reserved.is_empty());
                    files.remove_directory();
                    fs::remove_dir_all(base).unwrap();
                }
            }
        }
    }

    #[test]
    fn replacing_an_upload_discards_its_previous_placement() {
        let files = UploadedFiles::default();
        let base = std::env::temp_dir().join(format!("blitnoi-test-{}", hex(&random::<4>())));
        fs::create_dir_all(&base).unwrap();
        let names = ["data.csv".to_owned()];
        uploads_named(&files, "s1", 1, 32);
        let old = files
            .place("s1", "f0", "w", &names, Some(&base))
            .unwrap()
            .unwrap();

        uploads_named(&files, "s1", 1, 64);
        assert!(!old.path.exists());
        let new = files
            .place("s1", "f0", "w", &names, Some(&base))
            .unwrap()
            .unwrap();
        assert_eq!(fs::read(&new.path).unwrap(), vec![0; 64]);
        assert_eq!(new.size, 64);
        assert_eq!(new.digest, hex(&Blake2b::<U16>::digest([0; 64])));
        files.remove_directory();
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn files_placed_at_once_each_get_a_path_of_their_own() {
        let files = Arc::new(UploadedFiles::default());
        let base = std::env::temp_dir().join(format!("blitnoi-test-{}", hex(&random::<4>())));
        fs::create_dir_all(&base).unwrap();
        uploads_named(&files, "s1", 16, 256 * 1024);
        let names = ["data.csv".to_owned()];

        let placed: Vec<PlacedFile> = std::thread::scope(|scope| {
            #[expect(
                clippy::needless_collect,
                reason = "every thread starts before the first is joined"
            )]
            let threads: Vec<_> = (0..16)
                .map(|index| {
                    let (files, base, names) = (&files, &base, &names);
                    scope.spawn(move || {
                        files
                            .place("s1", &format!("f{index}"), "w", names, Some(base))
                            .unwrap()
                            .unwrap()
                    })
                })
                .collect();
            threads
                .into_iter()
                .map(|thread| thread.join().unwrap())
                .collect()
        });

        let paths: HashSet<&PathBuf> = placed.iter().map(|file| &file.path).collect();
        assert_eq!(paths.len(), 16);
        for (index, file) in placed.iter().enumerate() {
            let content = fs::read(&file.path).unwrap();
            assert_eq!(content.len(), 256 * 1024);
            assert!(content.iter().all(|&byte| usize::from(byte) == index));
        }
        files.remove_directory();
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn a_file_placed_twice_at_once_keeps_one_path() {
        let files = Arc::new(UploadedFiles::default());
        let base = std::env::temp_dir().join(format!("blitnoi-test-{}", hex(&random::<4>())));
        fs::create_dir_all(&base).unwrap();
        uploads_named(&files, "s1", 1, 256 * 1024);
        let names = ["data.csv".to_owned()];

        let placed: Vec<PlacedFile> = std::thread::scope(|scope| {
            #[expect(
                clippy::needless_collect,
                reason = "every thread starts before the first is joined"
            )]
            let threads: Vec<_> = std::iter::repeat_with(|| {
                let (files, base, names) = (&files, &base, &names);
                scope.spawn(move || {
                    files
                        .place("s1", "f0", "w", names, Some(base))
                        .unwrap()
                        .unwrap()
                })
            })
            .take(8)
            .collect();
            threads
                .into_iter()
                .map(|thread| thread.join().unwrap())
                .collect()
        });

        assert!(placed.iter().all(|file| *file == placed[0]));
        let root = placed[0].path.parent().unwrap();
        assert_eq!(fs::read_dir(root).unwrap().count(), 1);
        files.remove_directory();
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn a_session_that_ends_while_its_file_is_placed_leaves_nothing() {
        let files = Arc::new(UploadedFiles::default());
        let base = std::env::temp_dir().join(format!("blitnoi-test-{}", hex(&random::<4>())));
        fs::create_dir_all(&base).unwrap();
        let names = ["data.csv".to_owned()];
        // The directory exists even if every session below ends first, as
        // under Miri, whose threads start slowly.
        uploads_named(&files, "first", 1, 16);
        files
            .place("first", "f0", "w", &names, Some(&base))
            .unwrap();
        files.remove_session_files("first");
        for round in 0..50 {
            let session_id = format!("s{round}");
            uploads_named(&files, &session_id, 1, 1024 * 1024);
            std::thread::scope(|scope| {
                let placing =
                    scope.spawn(|| files.place(&session_id, "f0", "w", &names, Some(&base)));
                std::thread::sleep(std::time::Duration::from_micros(50 * (round % 10)));
                files.remove_session_files(&session_id);
                // Placed before the end, or not at all: never an error.
                placing.join().unwrap().unwrap();
            });
        }

        let upload_directory = files.directory().unwrap();
        assert_eq!(fs::read_dir(&upload_directory).unwrap().count(), 0);
        files.remove_directory();
        fs::remove_dir_all(base).unwrap();
    }

    #[tokio::test]
    async fn keeps_one_uploaded_file_per_request() {
        let body = multipart_body(&[("file", Some("a.txt"), "hello")]);
        let url = "/_stcore/upload_file/up1/f1";
        uploaded_files().issue("up1", ["f1".to_owned()]);

        let (status, headers, _) = send(
            app_with_session("up1"),
            "PUT",
            url,
            body,
            Some(HEADER_TOKEN),
        )
        .await;

        assert_eq!(status, StatusCode::NO_CONTENT);
        assert_eq!(
            headers[ACCESS_CONTROL_ALLOW_ORIGIN],
            "http://localhost:8600"
        );
        let files = uploaded_files().get("up1", &["f1".to_owned(), "missing".to_owned()]);
        assert_eq!(files.len(), 1);
        assert_eq!(files[0].name, "a.txt");
        assert_eq!(files[0].mimetype, "text/plain");
        assert_eq!(files[0].data, "hello");

        let app = app_with_session("up1");
        let (deleted, _, _) = send(app, "DELETE", url, String::new(), Some(HEADER_TOKEN)).await;
        assert_eq!(deleted, StatusCode::NO_CONTENT);
        assert!(uploaded_files().get("up1", &["f1".to_owned()]).is_empty());
    }

    #[tokio::test]
    async fn spooling_sessions_write_large_uploads_to_disk() {
        let base = std::env::temp_dir().join(format!("blitnoi-spool-{}", hex(&random::<4>())));
        fs::create_dir_all(&base).unwrap();
        uploaded_files()
            .configure(Some(4), false, Some(base.clone()), false)
            .unwrap();
        uploaded_files().spool_session("sp1");
        uploaded_files().issue("sp1", ["f1".to_owned(), "f2".to_owned()]);
        let put = |name: &'static str, content: &'static str, file_id: &'static str| {
            let body = multipart_body(&[("file", Some(name), content)]);
            let url = format!("/_stcore/upload_file/sp1/{file_id}");
            async move {
                send(
                    app_with_session("sp1"),
                    "PUT",
                    &url,
                    body,
                    Some(HEADER_TOKEN),
                )
                .await
            }
        };

        assert_eq!(
            put("big.txt", "hello world", "f1").await.0,
            StatusCode::NO_CONTENT
        );
        assert_eq!(
            put("small.txt", "abc", "f2").await.0,
            StatusCode::NO_CONTENT
        );

        let files = uploaded_files().get("sp1", &["f1".to_owned(), "f2".to_owned()]);
        let spooled = files[0].spooled.as_ref().unwrap();
        assert!(spooled.path.starts_with(&base));
        assert_eq!(spooled.size, 11);
        assert_eq!(fs::read(&spooled.path).unwrap(), b"hello world");
        assert_eq!(files[0].content().unwrap(), "hello world");
        assert!(files[0].data.is_empty());
        assert!(files[1].spooled.is_none());
        assert_eq!(files[1].data, "abc");
        let stats = uploaded_files().memory_stats();
        assert!(
            stats
                .iter()
                .any(|stat| stat.category_name == "UploadedFileManager (disk)")
        );

        uploaded_files().remove("sp1", "f1");
        assert!(!spooled.path.exists());
        uploaded_files().remove_session_files("sp1");
        uploaded_files().remove_directory();
        uploaded_files()
            .configure(Some(1024 * 1024), false, None, false)
            .unwrap();
        fs::remove_dir_all(base).unwrap();
    }

    #[tokio::test]
    async fn an_upload_over_the_limit_leaves_no_file() {
        let base = std::env::temp_dir().join(format!("blitnoi-spool-{}", hex(&random::<4>())));
        fs::create_dir_all(&base).unwrap();
        let files = UploadedFiles::default();
        files
            .configure(Some(0), true, Some(base.clone()), false)
            .unwrap();
        let partial = files.partial(&app_with_session("sp2"), "sp2").unwrap();
        let path = partial.path.clone();
        assert!(path.exists());

        drop(partial);

        assert!(!path.exists());
        files.remove_directory();
        fs::remove_dir_all(base).unwrap();
    }

    #[tokio::test]
    async fn an_upload_that_outlives_its_session_leaves_nothing() {
        let base = std::env::temp_dir().join(format!("blitnoi-spool-{}", hex(&random::<4>())));
        fs::create_dir_all(&base).unwrap();
        let files = UploadedFiles::default();
        files
            .configure(Some(0), true, Some(base.clone()), false)
            .unwrap();
        let app = app_with_session("sp3");
        let partial = files.partial(&app, "sp3").unwrap();
        let path = UploadedFiles::commit("f1", partial).await.unwrap();

        // The browser went away and the session's files were removed while
        // the upload arrived.
        app.end_connected("sp3");
        files.remove_session_files("sp3");
        let spooled = Spooled {
            path: path.clone(),
            size: 0,
            digest: String::new(),
        };
        let file = UploadedFile {
            spooled: Some(spooled),
            ..csv("f1", "")
        };

        assert!(!files.add_while_connected(&app, "sp3", file));
        assert!(files.get("sp3", &["f1".to_owned()]).is_empty());
        assert!(!path.exists());
        let error = files.partial(&app, "sp3").err().unwrap();
        assert_eq!(error.kind(), io::ErrorKind::NotConnected);
        assert!(files.disk().sessions.is_empty());
        files.remove_directory();
        fs::remove_dir_all(base).unwrap();
    }

    #[tokio::test]
    async fn a_file_uploaded_again_under_its_id_keeps_its_content() {
        let base = std::env::temp_dir().join(format!("blitnoi-spool-{}", hex(&random::<4>())));
        fs::create_dir_all(&base).unwrap();
        let files = UploadedFiles::default();
        files
            .configure(Some(0), true, Some(base.clone()), false)
            .unwrap();
        let app = app_with_session("sp4");
        for content in ["first", "second"] {
            let mut partial = files.partial(&app, "sp4").unwrap();
            partial.file.write_all(content.as_bytes()).await.unwrap();
            let path = UploadedFiles::commit("f1", partial).await.unwrap();
            let spooled = Spooled {
                path,
                size: u64::try_from(content.len()).unwrap(),
                digest: String::new(),
            };
            let file = UploadedFile {
                spooled: Some(spooled),
                ..csv("f1", "")
            };
            assert!(files.add_while_connected(&app, "sp4", file));
        }

        let [file] = &*files.get("sp4", &["f1".to_owned()]) else {
            panic!("one file");
        };
        assert_eq!(&*file.content().unwrap(), b"second");
        files.remove_session_files("sp4");
        files.remove_directory();
        fs::remove_dir_all(base).unwrap();
    }

    #[tokio::test]
    async fn keeps_the_files_of_a_session_no_browser_is_connected_to() {
        let url = "/_stcore/upload_file/up9/f1";
        {
            let files = uploaded_files().lock();
            uploaded_files().insert(files, "up9", csv("f1", "kept"));
        }

        // As a session evicted to the store, which says whose it is no more.
        let app = App::new("app.py").with_server_port(8600);
        let (status, _, _) = send(app, "DELETE", url, String::new(), Some(HEADER_TOKEN)).await;

        assert_eq!(status, StatusCode::BAD_REQUEST);
        assert_eq!(uploaded_files().get("up9", &["f1".to_owned()]).len(), 1);
        uploaded_files().remove_session_files("up9");
    }

    #[tokio::test]
    async fn refuses_requests_without_the_xsrf_token() {
        let body = multipart_body(&[("file", Some("a.txt"), "hello")]);
        let url = "/_stcore/upload_file/up3/f1";

        let (status, _, message) = send(app_with_session("up3"), "PUT", url, body, None).await;
        assert_eq!(status, StatusCode::FORBIDDEN);
        assert_eq!(message, "XSRF token missing or invalid");

        let app = app_with_session("up3");
        let (deleted, _, _) = send(app, "DELETE", url, String::new(), Some("2|0|0|0")).await;
        assert_eq!(deleted, StatusCode::FORBIDDEN);
    }

    #[tokio::test]
    async fn refuses_file_ids_the_session_was_not_given() {
        let put = |url: &'static str| {
            let body = multipart_body(&[("file", Some("a.txt"), "hello")]);
            send(
                app_with_session("up4"),
                "PUT",
                url,
                body,
                Some(HEADER_TOKEN),
            )
        };
        let (status, _, message) = put("/_stcore/upload_file/up4/chosen").await;
        assert_eq!(status, StatusCode::FORBIDDEN);
        assert_eq!(message, "This file ID was not issued to the session");
        // Another session's ID is not this one's.
        uploaded_files().issue("other", ["theirs".to_owned()]);
        let (theirs, _, _) = put("/_stcore/upload_file/up4/theirs").await;
        assert_eq!(theirs, StatusCode::FORBIDDEN);
        assert!(
            uploaded_files()
                .get("up4", &["chosen".to_owned()])
                .is_empty()
        );

        uploaded_files().issue("up4", ["given".to_owned()]);
        let (given, _, _) = put("/_stcore/upload_file/up4/given").await;
        assert_eq!(given, StatusCode::NO_CONTENT);
    }

    fn upload(file_id: &str, size: usize) -> UploadedFile {
        UploadedFile {
            file_id: file_id.to_owned(),
            name: "a.bin".to_owned(),
            mimetype: "application/octet-stream".to_owned(),
            data: Bytes::from(vec![0; size]),
            spooled: None,
        }
    }

    #[test]
    fn uploads_reserve_their_bytes_within_the_sessions_quota() {
        let files = UploadedFiles::default();
        files.set_limits(UploadLimits {
            session_bytes: Some(100),
            session_files: Some(3),
            total_bytes: None,
        });
        files.issue("s", (0..5).map(|index| format!("f{index}")));

        // Under way, an upload counts as much as it may hold.
        let first = files.reserve("s", "f0", 60).unwrap();
        assert_eq!(files.reserve("s", "f1", 41).err(), Some(Refusal::OverQuota));
        let second = files.reserve("s", "f1", 40).unwrap();
        files.add("s", upload("f0", 60));
        drop(first);
        files.add("s", upload("f1", 30));
        drop(second);
        assert_eq!(files.reserve("s", "f2", 11).err(), Some(Refusal::OverQuota));
        // A file uploaded again under its ID no longer counts.
        files.reserve("s", "f0", 70).unwrap();
        let third = files.reserve("s", "f2", 10).unwrap();
        // Three files at most, those under way included.
        assert_eq!(files.reserve("s", "f3", 0).err(), Some(Refusal::OverQuota));
        drop(third);
        files.remove("s", "f1");
        files.reserve("s", "f3", 40).unwrap();

        // The session's end forgets its IDs.
        files.remove_session_files("s");
        assert_eq!(files.reserve("s", "f0", 1).err(), Some(Refusal::NotIssued));
    }

    #[test]
    fn every_sessions_uploads_stay_within_the_total() {
        let files = UploadedFiles::default();
        files.set_limits(UploadLimits {
            total_bytes: Some(100),
            ..UploadLimits::default()
        });
        files.issue("a", ["a1".to_owned()]);
        files.issue("b", ["b1".to_owned(), "b2".to_owned()]);
        files.add("a", upload("a1", 50));
        let under_way = files.reserve("b", "b1", 40).unwrap();
        assert_eq!(files.reserve("b", "b2", 11).err(), Some(Refusal::OverQuota));
        drop(under_way);
        files.reserve("b", "b2", 50).unwrap();
    }

    #[test]
    fn a_session_keeps_a_bounded_number_of_issued_ids() {
        let files = UploadedFiles::default();
        files.issue("s", ["first".to_owned()]);
        files.issue("s", (0..MAX_ISSUED).map(|index| index.to_string()));
        assert_eq!(
            files.reserve("s", "first", 1).err(),
            Some(Refusal::NotIssued)
        );
        files.reserve("s", "0", 1).unwrap();
        assert_eq!(files.admission().sessions["s"].issued.len(), MAX_ISSUED);
    }

    #[tokio::test]
    async fn refuses_unknown_sessions_and_missing_files() {
        let body = multipart_body(&[("file", Some("a.txt"), "hello")]);
        let url = "/_stcore/upload_file/nobody/f1";
        let (status, _, message) =
            send(App::new("app.py"), "PUT", url, body, Some(HEADER_TOKEN)).await;
        assert_eq!(status, StatusCode::BAD_REQUEST);
        assert!(message.starts_with("Invalid session_id."));

        let no_file = multipart_body(&[("note", None, "no file")]);
        let issued_url = "/_stcore/upload_file/up2/f1";
        uploaded_files().issue("up2", ["f1".to_owned()]);
        let (missing, _, missing_message) = send(
            app_with_session("up2"),
            "PUT",
            issued_url,
            no_file,
            Some(HEADER_TOKEN),
        )
        .await;
        assert_eq!(missing, StatusCode::BAD_REQUEST);
        assert_eq!(missing_message, "Expected 1 file, but got 0");
    }
}
