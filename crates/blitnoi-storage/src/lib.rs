//! Files in object storage for Blitnoï (`docs/specs/speci_issue_10827.md`): the
//! stores that locations name, reached through Apache `OpenDAL`, with calls
//! that block the threads of Python scripts, never the runtime's.

mod compare;
mod location;

use std::collections::HashMap;
use std::fmt;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, LazyLock, Mutex, Once, OnceLock, PoisonError};
use std::task::{Context, Poll, Waker};
use std::time::Duration;

use bytes::Bytes;
use futures_util::TryStreamExt as _;
use opendal::layers::TimeoutLayer;
use opendal::{ErrorKind, Operator, services};

pub use location::{Location, LocationError, Scheme};

/// Credentials given with a location, as a connection's secrets give them
/// (FR-2). Those left out come from the provider's environment.
#[derive(Clone, Default, PartialEq, Eq, Hash)]
pub struct Credentials {
    pub access_key_id: Option<String>,
    pub secret_access_key: Option<String>,
    pub session_token: Option<String>,
}

impl fmt::Debug for Credentials {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let given = |value: &Option<String>| if value.is_some() { "****" } else { "-" };
        f.debug_struct("Credentials")
            .field("access_key_id", &given(&self.access_key_id))
            .field("secret_access_key", &given(&self.secret_access_key))
            .field("session_token", &given(&self.session_token))
            .finish()
    }
}

/// What kind of failure a storage error is, for the exception Python raises.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ErrorClass {
    NotFound,
    AlreadyExists,
    PermissionDenied,
    Unsupported,
    /// A location or a configuration the store refuses.
    Invalid,
    Other,
}

/// A failure of a store, with a message that names the object and never
/// the credentials.
#[derive(Debug)]
pub struct StorageError {
    pub class: ErrorClass,
    pub message: String,
}

impl fmt::Display for StorageError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for StorageError {}

impl StorageError {
    const fn invalid(message: String) -> Self {
        Self {
            class: ErrorClass::Invalid,
            message,
        }
    }

    /// An error of `OpenDAL`, as `<operation> <url> failed: <reason>.`, with
    /// no secret.
    #[must_use]
    pub fn from_opendal(error: &opendal::Error, operation: &str, url: &str) -> Self {
        let class = match error.kind() {
            ErrorKind::NotFound => ErrorClass::NotFound,
            ErrorKind::AlreadyExists | ErrorKind::ConditionNotMatch => ErrorClass::AlreadyExists,
            ErrorKind::PermissionDenied => ErrorClass::PermissionDenied,
            ErrorKind::Unsupported => ErrorClass::Unsupported,
            ErrorKind::ConfigInvalid => ErrorClass::Invalid,
            ErrorKind::Unexpected
            | ErrorKind::IsADirectory
            | ErrorKind::NotADirectory
            | ErrorKind::RateLimited
            | ErrorKind::IsSameFile
            | ErrorKind::RangeNotSatisfied
            | ErrorKind::Conflict
            | _ => ErrorClass::Other,
        };
        Self {
            class,
            message: format!("{operation} {url} failed: {}.", reason(error)),
        }
    }
}

/// The part of an `OpenDAL` error that tells why: its kind and its message,
/// without the request's context.
fn reason(error: &opendal::Error) -> String {
    let message = error.message().trim().trim_end_matches('.');
    if message.is_empty() {
        error.kind().to_string()
    } else {
        format!("{}: {message}", error.kind())
    }
}

pub type Result<T> = std::result::Result<T, StorageError>;

/// The runtime storage requests run on, apart from the server's, so that
/// scripts, tests and the command line reach stores alike.
static RUNTIME: LazyLock<tokio::runtime::Runtime> = LazyLock::new(|| {
    #[expect(
        clippy::expect_used,
        reason = "no request can be served without the runtime, as block_on documents"
    )]
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .thread_name("blitnoi-storage")
        .enable_all()
        .build()
        .expect("the storage runtime starts")
});

/// What a thread that waits for a request calls, keeping what it returns
/// until the request is done: see [`set_wait_hook`].
static WAIT_HOOK: OnceLock<fn() -> Box<dyn std::any::Any>> = OnceLock::new();

/// Sets what [`block_on`] calls when a request is not done at once.
///
/// It keeps what the hook returns until the request is done, on the waiting
/// thread: a scheduler of script runs learns there that the thread waits on the network, and not on another
/// thread of the process as its sleep would say. The first hook stays.
pub fn set_wait_hook(hook: fn() -> Box<dyn std::any::Any>) {
    #[expect(clippy::let_underscore_must_use, reason = "the first hook stays")]
    let _: std::result::Result<(), _> = WAIT_HOOK.set(hook);
}

/// Runs `future` on the storage runtime and waits for it.
///
/// From a thread of another runtime, an immediately ready request completes
/// on the calling thread. A pending request waits from a thread of its own:
/// nesting Tokio's executors is forbidden, including inside a `LocalSet`.
/// This is a synchronous API; async callers should use the async store
/// methods or `spawn_blocking` to keep their executor available.
///
/// # Panics
///
/// When the storage runtime cannot start, or when `future` panics.
pub fn block_on<F>(future: F) -> F::Output
where
    F: Future + Send,
    F::Output: Send,
{
    if tokio::runtime::Handle::try_current().is_ok() {
        let mut future = std::pin::pin!(future);
        {
            // Memory reads and other ready operations need no helper thread.
            // Resources created by this first poll must still belong to the
            // storage runtime, so pending I/O survives the caller's runtime.
            let _storage = RUNTIME.enter();
            if let Poll::Ready(value) = future
                .as_mut()
                .poll(&mut Context::from_waker(Waker::noop()))
            {
                return value;
            }
        }
        // Polling again installs the executor's waker. An event that arrived
        // after the first poll is observed there, even though its initial
        // wake-up was ignored. Keep the future pinned across both polls.
        let _waiting = WAIT_HOOK.get().map(|hook| hook());
        // The future is taken by whichever thread awaits it: the helper
        // thread, or this one when the system refuses a thread (its limit
        // reached under a burst of scripts), which must not end the caller.
        let slot = Mutex::new(Some(future));
        #[expect(
            clippy::expect_used,
            reason = "the request is awaited once, by the thread that took it"
        )]
        let wait = || {
            let taken = slot.lock().unwrap_or_else(PoisonError::into_inner).take();
            RUNTIME.block_on(taken.expect("the request is awaited once"))
        };
        #[expect(
            clippy::expect_used,
            reason = "a panic of the request is passed on, as documented"
        )]
        std::thread::scope(|scope| {
            std::thread::Builder::new()
                .name("blitnoi-storage-wait".to_owned())
                .spawn_scoped(scope, wait)
                .map_or_else(
                    |_| wait(),
                    |handle| handle.join().expect("a storage request does not panic"),
                )
        })
    } else {
        let _waiting = WAIT_HOOK.get().map(|hook| hook());
        RUNTIME.block_on(future)
    }
}

/// Installs `ring` as rustls's provider, which Blitnoï builds with instead of
/// aws-lc (5849, H8), then `OpenDAL`'s reqwest transport on it, which `OpenDAL`
/// installs only with its aws-lc transport.
fn install_http() {
    static ONCE: Once = Once::new();
    ONCE.call_once(|| {
        // Someone else's provider is as good.
        #[expect(
            deprecated,
            reason = "rustls deprecates ring for having no post-quantum key exchange; \
                      Blitnoï keeps it, as aws-lc needs a C toolchain to build"
        )]
        drop(rustls::crypto::ring::default_provider().install_default());
        opendal_http_transport_reqwest::install_default();
    });
}

/// What identifies an operator: a bucket of a store, reached with given
/// credentials. Prefixes share their bucket's operator.
#[derive(PartialEq, Eq, Hash)]
struct StoreKey {
    scheme: Scheme,
    bucket: String,
    endpoint: Option<String>,
    region: Option<String>,
    credentials: Credentials,
    timeout: Duration,
}

/// The time limit of each request to a store, and of each part of a
/// transfer, in milliseconds (FR-15's `blitnoi.storage.timeout`).
static TIMEOUT_MS: AtomicU64 = AtomicU64::new(30_000);

/// Sets the time limit of each request to a store, and of each part of a
/// transfer, for the stores opened from now on.
pub fn set_timeout(timeout: Duration) {
    let millis = u64::try_from(timeout.as_millis())
        .unwrap_or(u64::MAX)
        .max(1);
    TIMEOUT_MS.store(millis, Ordering::Relaxed);
}

/// The operators made so far, which keep their connections, and the data of
/// `memory://` stores.
static OPERATORS: LazyLock<Mutex<HashMap<StoreKey, Arc<Operators>>>> =
    LazyLock::new(Mutex::default);

/// Where a `file://` location writes an object before it replaces the old
/// one, and where it keeps the locks of its conditional writes: hidden from
/// its listings.
const ATOMIC_WRITE_DIR: &str = ".blitnoi-tmp";
const RESERVED_DIRS: [&str; 2] = [ATOMIC_WRITE_DIR, ".blitnoi-cas-locks"];

/// The operators of a bucket: `replacing` writes objects whole or not at
/// all, through a temporary file on `file://`, whose check of an existing
/// object is not atomic; exclusive writes go through `operator`, which
/// creates the file only if it does not exist.
struct Operators {
    operator: Operator,
    replacing: Operator,
}

/// Metadata of an object.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ObjectMeta {
    pub size: u64,
    pub content_type: Option<String>,
    /// Milliseconds since the Unix epoch.
    pub last_modified: Option<i64>,
    pub etag: Option<String>,
}

/// A location, with the operator of its store.
#[derive(Clone)]
pub struct Store {
    operators: Arc<Operators>,
    location: Location,
}

/// The operator holds the credentials: only the location shows.
impl fmt::Debug for Store {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Store")
            .field("location", &self.location)
            .finish_non_exhaustive()
    }
}

#[expect(
    clippy::multiple_inherent_impl,
    reason = "the conditional writes of checkpoints live in compare.rs"
)]
impl Store {
    /// The store of `location`, reached with `credentials`.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn open(location: &Location, credentials: &Credentials) -> Result<Self> {
        let key = StoreKey {
            scheme: location.scheme,
            bucket: location.bucket.clone(),
            endpoint: location.endpoint.clone(),
            region: location.region.clone(),
            credentials: credentials.clone(),
            timeout: Duration::from_millis(TIMEOUT_MS.load(Ordering::Relaxed)),
        };
        let mut operators = OPERATORS.lock().unwrap_or_else(PoisonError::into_inner);
        let shared = if let Some(shared) = operators.get(&key) {
            Arc::clone(shared)
        } else {
            let built = Arc::new(build(location, credentials, key.timeout)?);
            operators.insert(key, Arc::clone(&built));
            built
        };
        drop(operators);
        Ok(Self {
            operators: shared,
            location: location.clone(),
        })
    }

    /// The operator of the location's bucket, for the shared cache's object
    /// store (`docs/specs/speci_issue_5849.md`).
    #[must_use]
    pub fn operator(&self) -> &Operator {
        &self.operators.operator
    }

    #[must_use]
    pub const fn location(&self) -> &Location {
        &self.location
    }

    /// The store of `path` under this location.
    #[must_use]
    pub fn join(&self, path: &str) -> Self {
        Self {
            operators: Arc::clone(&self.operators),
            location: self.location.join(path),
        }
    }

    /// The URL of the object at `path`.
    #[must_use]
    pub fn url_of(&self, path: &str) -> String {
        self.location.url_of(&self.location.key(path))
    }

    /// The key of `path`, refused when one of its segments is `.` or `..`.
    ///
    /// A file store refuses a path out of its root, but an object store
    /// takes the key as it is: on the way, a URL would lose the dot
    /// segments, and a key below one prefix would name an object below
    /// another, which the app never asked for.
    fn key(&self, path: &str) -> Result<String> {
        let key = self.location.key(path);
        if key.contains('\0')
            || key
                .split('/')
                .any(|segment| segment == "." || segment == "..")
        {
            return Err(StorageError::invalid(format!(
                "Invalid object path {path:?}: a segment is . or .."
            )));
        }
        Ok(key)
    }

    fn fail(&self, error: &opendal::Error, operation: &str, path: &str) -> StorageError {
        StorageError::from_opendal(error, operation, &self.url_of(path))
    }

    /// The object at `path`.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn read(&self, path: &str) -> Result<Bytes> {
        let key = self.key(path)?;
        block_on(self.operators.operator.read(&key))
            .map(|buffer| buffer.to_bytes())
            .map_err(|error| self.fail(&error, "Reading", path))
    }

    /// `length` bytes from `start`, or fewer at the end of the object.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn read_range(&self, path: &str, start: u64, length: u64) -> Result<Bytes> {
        block_on(self.read_range_async(path, start, length))
    }

    /// As [`Self::read_range`], awaited on the caller's runtime.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub async fn read_range_async(&self, path: &str, start: u64, length: u64) -> Result<Bytes> {
        if length == 0 {
            return Ok(Bytes::new());
        }
        let end = start
            .checked_add(length)
            .ok_or_else(|| StorageError::invalid("The requested range is too large".to_owned()))?;
        let key = self.key(path)?;
        match self
            .operators
            .operator
            .read_with(&key)
            .range(start..end)
            .await
        {
            Ok(buffer) => Ok(buffer.to_bytes()),
            // Shorter than the range, as an object replaced since the caller
            // learned its size can be: what it holds of the range then.
            Err(error) if error.kind() == ErrorKind::RangeNotSatisfied => {
                self.read_within(&key, path, start, length).await
            }
            Err(error) => Err(self.fail(&error, "Reading", path)),
        }
    }

    /// Up to `length` bytes from `start`, read from one open object to its
    /// end, whatever its size has become; none past its end.
    async fn read_within(&self, key: &str, path: &str, start: u64, length: u64) -> Result<Bytes> {
        let reader = self
            .operators
            .operator
            .reader(key)
            .await
            .map_err(|error| self.fail(&error, "Reading", path))?;
        let mut stream = match reader.into_bytes_stream(start..).await {
            Ok(stream) => stream,
            Err(error) if error.kind() == ErrorKind::RangeNotSatisfied => return Ok(Bytes::new()),
            Err(error) => return Err(self.fail(&error, "Reading", path)),
        };
        let limit = usize::try_from(length).unwrap_or(usize::MAX);
        let mut read = Vec::new();
        while read.len() < limit {
            let Some(chunk) = stream.try_next().await.map_err(|error| StorageError {
                class: ErrorClass::Other,
                message: format!("Reading {} failed: {error}", self.url_of(path)),
            })?
            else {
                break;
            };
            let room = limit.saturating_sub(read.len());
            read.extend_from_slice(chunk.get(..room).unwrap_or(&chunk));
        }
        Ok(Bytes::from(read))
    }

    /// Streams a range on the caller's runtime without collecting it in memory.
    /// Uses a continuous read rather than issuing a request for each chunk.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub async fn stream_range_async(
        &self,
        path: &str,
        start: u64,
        length: u64,
    ) -> Result<opendal::FuturesBytesStream> {
        let end = start
            .checked_add(length)
            .ok_or_else(|| StorageError::invalid("The requested range is too large".to_owned()))?;
        let key = self.key(path)?;
        let reader = self
            .operators
            .operator
            .reader(&key)
            .await
            .map_err(|error| self.fail(&error, "Reading", path))?;
        reader
            .into_bytes_stream(start..end)
            .await
            .map_err(|error| self.fail(&error, "Reading", path))
    }

    /// Writes `data` at `path`; with `if_not_exists`, refuses to replace an
    /// object.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn write(
        &self,
        path: &str,
        data: Bytes,
        content_type: Option<&str>,
        if_not_exists: bool,
    ) -> Result<()> {
        let key = self.key(path)?;
        let operator = if if_not_exists {
            &self.operators.operator
        } else {
            &self.operators.replacing
        };
        block_on(async {
            let mut write = operator.write_with(&key, data);
            if let Some(content_type) = content_type {
                write = write.content_type(content_type);
            }
            write.if_not_exists(if_not_exists).await
        })
        .map(|_| ())
        .map_err(|error| self.fail(&error, "Writing", path))
    }

    /// A writer that sends `path`'s content as it comes, in parts of
    /// `chunk` bytes, with at most `concurrent` parts in flight.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn writer(
        &self,
        path: &str,
        content_type: Option<&str>,
        chunk: usize,
        concurrent: usize,
    ) -> Result<ObjectWriter> {
        let key = self.key(path)?;
        let writer = block_on(async {
            let mut writer = self
                .operators
                .replacing
                .writer_with(&key)
                .chunk(chunk)
                .concurrent(concurrent);
            if let Some(content_type) = content_type {
                writer = writer.content_type(content_type);
            }
            writer.await
        })
        .map_err(|error| self.fail(&error, "Writing", path))?;
        Ok(ObjectWriter {
            writer: Some(writer),
            url: self.url_of(path),
        })
    }

    /// The metadata of the object at `path`.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn stat(&self, path: &str) -> Result<ObjectMeta> {
        block_on(self.stat_async(path))
    }

    /// As [`Self::stat`], awaited on the caller's runtime.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub async fn stat_async(&self, path: &str) -> Result<ObjectMeta> {
        let key = self.key(path)?;
        let meta = self
            .operators
            .operator
            .stat(&key)
            .await
            .map_err(|error| self.fail(&error, "Reading", path))?;
        Ok(ObjectMeta {
            size: meta.content_length(),
            content_type: meta.content_type().map(str::to_owned),
            last_modified: meta
                .last_modified()
                .map(|time| time.into_inner().as_millisecond()),
            etag: meta.etag().map(str::to_owned),
        })
    }

    /// Whether there is an object at `path`.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn exists(&self, path: &str) -> Result<bool> {
        let key = self.key(path)?;
        block_on(self.operators.operator.exists(&key))
            .map_err(|error| self.fail(&error, "Reading", path))
    }

    /// Deletes the object at `path`.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn delete(&self, path: &str) -> Result<()> {
        let key = self.key(path)?;
        block_on(self.operators.operator.delete(&key))
            .map_err(|error| self.fail(&error, "Deleting", path))
    }

    /// The paths of the objects under `prefix`, a directory of this
    /// location, at any depth, relative to the location.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn list(&self, prefix: &str) -> Result<Vec<String>> {
        self.key(prefix)?;
        let directory = self.location.join(prefix).prefix;
        let listed = if directory.is_empty() {
            "/"
        } else {
            &directory
        };
        block_on(async {
            // Keep only the requested paths as the listing progresses, rather
            // than retaining every object's metadata until the list completes.
            let mut paths: Vec<_> = self
                .operators
                .operator
                .lister_with(listed)
                .recursive(true)
                .await?
                .try_filter_map(|entry| {
                    let from_root = entry.path().trim_start_matches('/');
                    let reserved = self.location.scheme == Scheme::File
                        && RESERVED_DIRS.iter().any(|reserved_dir| {
                            from_root
                                .strip_prefix(reserved_dir)
                                .is_some_and(|rest| rest.starts_with('/'))
                        });
                    let path = (entry.metadata().is_file() && !reserved).then(|| {
                        from_root
                            .strip_prefix(self.location.prefix.as_str())
                            .map(str::to_owned)
                    });
                    std::future::ready(Ok(path.flatten()))
                })
                .try_collect()
                .await?;
            paths.sort_unstable();
            Ok::<_, opendal::Error>(paths)
        })
        .map_err(|error| self.fail(&error, "Listing", prefix))
    }

    /// A URL that lets its bearer read the object until it expires.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn presign_read(&self, path: &str, expires: Duration) -> Result<String> {
        self.presign_read_as(path, expires, None, None)
    }

    /// A URL that lets its bearer read the object until it expires, the
    /// store answering with these `Content-Disposition` and `Content-Type`
    /// instead of the object's own (FR-12).
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn presign_read_as(
        &self,
        path: &str,
        expires: Duration,
        content_disposition: Option<&str>,
        content_type: Option<&str>,
    ) -> Result<String> {
        let key = self.key(path)?;
        let mut request = self.operators.operator.presign_read_with(&key, expires);
        if let Some(value) = content_disposition {
            request = request.override_content_disposition(value);
        }
        if let Some(value) = content_type {
            request = request.override_content_type(value);
        }
        block_on(request.into_future())
            .map(|request| request.uri().to_string())
            .map_err(|error| self.fail(&error, "Presigning", path))
    }
}

/// Makes the operators of a location's bucket.
fn build(location: &Location, credentials: &Credentials, timeout: Duration) -> Result<Operators> {
    let url = location.url();
    // Each request, and each part of a transfer, not a whole transfer.
    let layer = TimeoutLayer::new()
        .with_timeout(timeout)
        .with_io_timeout(timeout);
    let finish = |operator: opendal::Result<Operator>| {
        operator
            .map(|operator| operator.layer(layer.clone()))
            .map_err(|error| StorageError::from_opendal(&error, "Opening", &url))
    };
    // Writes are atomic on S3 and in memory.
    let same = |operator: Operator| Operators {
        replacing: operator.clone(),
        operator,
    };
    match location.scheme {
        Scheme::S3 => {
            install_http();
            let mut builder = services::S3::default().bucket(&location.bucket).root("/");
            if let Some(endpoint) = &location.endpoint {
                builder = builder.endpoint(endpoint);
            }
            // Else the region of the environment, else S3's own default,
            // which S3-compatible stores accept.
            let region = location.region.as_deref().or_else(|| {
                (std::env::var_os("AWS_REGION").is_none()
                    && std::env::var_os("AWS_DEFAULT_REGION").is_none())
                .then_some("us-east-1")
            });
            if let Some(region) = region {
                builder = builder.region(region);
            }
            if let Some(value) = &credentials.access_key_id {
                builder = builder.access_key_id(value);
            }
            if let Some(value) = &credentials.secret_access_key {
                builder = builder.secret_access_key(value);
            }
            if let Some(value) = &credentials.session_token {
                builder = builder.session_token(value);
            }
            finish(Operator::new(builder)).map(same)
        }
        Scheme::File => {
            let directory = local_directory(&location.bucket);
            let directory = directory.as_ref();
            if !Path::new(directory).is_dir() {
                return Err(StorageError::invalid(format!(
                    "The directory of storage location \"{url}\" does not exist."
                )));
            }
            let operator = finish(Operator::new(services::Fs::default().root(directory)))?;
            // A directory the server cannot write to still reads; its writes
            // fail as they would anyway.
            let atomic = Path::new(directory).join(ATOMIC_WRITE_DIR);
            let replacing = finish(Operator::new(
                services::Fs::default()
                    .root(directory)
                    .atomic_write_dir(&atomic.to_string_lossy()),
            ))
            .unwrap_or_else(|_| operator.clone());
            Ok(Operators {
                operator,
                replacing,
            })
        }
        Scheme::Memory => finish(Operator::new(services::Memory::default())).map(same),
    }
}

/// An object being written, part by part: `close` commits it, `abort`
/// discards it, and dropping it unclosed discards it too.
pub struct ObjectWriter {
    writer: Option<opendal::Writer>,
    url: String,
}

impl fmt::Debug for ObjectWriter {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ObjectWriter")
            .field("url", &self.url)
            .field("open", &self.writer.is_some())
            .finish()
    }
}

impl ObjectWriter {
    fn writer(&mut self) -> Result<&mut opendal::Writer> {
        self.writer.as_mut().ok_or_else(|| StorageError {
            class: ErrorClass::Other,
            message: format!("Writing {} failed: the writer is closed.", self.url),
        })
    }

    /// Sends `data`, the next part of the object.
    ///
    /// # Errors
    ///
    /// When the writer is closed, or the store fails or cannot be reached.
    pub fn write(&mut self, data: Bytes) -> Result<()> {
        let url = self.url.clone();
        let writer = self.writer()?;
        block_on(writer.write(data))
            .map_err(|error| StorageError::from_opendal(&error, "Writing", &url))
    }

    /// Commits the object; a closed writer does nothing.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn close(&mut self) -> Result<()> {
        let url = self.url.clone();
        let Some(mut writer) = self.writer.take() else {
            return Ok(());
        };
        block_on(writer.close())
            .map(|_| ())
            .map_err(|error| StorageError::from_opendal(&error, "Writing", &url))
    }

    /// Discards the object; a closed writer does nothing.
    ///
    /// # Errors
    ///
    /// When the store fails or cannot be reached.
    pub fn abort(&mut self) -> Result<()> {
        let url = self.url.clone();
        let Some(mut writer) = self.writer.take() else {
            return Ok(());
        };
        block_on(writer.abort())
            .map_err(|error| StorageError::from_opendal(&error, "Aborting", &url))
    }
}

impl Drop for ObjectWriter {
    fn drop(&mut self) {
        if self.writer.is_some() {
            // A drop cannot report the failure, and the object was never
            // completed.
            drop(self.abort());
        }
    }
}

/// The directory of a `file://` location as the system names it: on
/// Windows, `file:///C:/data` is `C:/data`, not `/C:/data`, and
/// `file:///C:/` is the root of the drive, `C:/`.
pub(crate) fn local_directory(path: &str) -> std::borrow::Cow<'_, str> {
    if cfg!(windows) {
        windows_directory(path)
    } else {
        path.into()
    }
}

/// `local_directory`, on Windows.
fn windows_directory(path: &str) -> std::borrow::Cow<'_, str> {
    if let Some(rest) = path.strip_prefix('/')
        && let [drive, b':', after @ ..] = rest.as_bytes()
        && drive.is_ascii_alphabetic()
    {
        if after.is_empty() {
            // `C:` alone is the drive's current directory.
            format!("{rest}/").into()
        } else {
            rest.into()
        }
    } else {
        path.into()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stores_that_cannot_sign_say_so() {
        let location = Location::parse("memory://unsigned/p").unwrap();
        let store = Store::open(&location, &Credentials::default()).unwrap();
        let error = store
            .presign_read_as("a.txt", Duration::from_secs(60), Some("attachment"), None)
            .unwrap_err();
        assert_eq!(error.class, ErrorClass::Unsupported);
    }

    fn memory(name: &str) -> Store {
        let location = Location::parse(&format!("memory://{name}")).unwrap();
        Store::open(&location, &Credentials::default()).unwrap()
    }

    #[test]
    fn memory_stores_are_shared_by_name() {
        memory("shared")
            .write("a.txt", Bytes::from_static(b"hi"), None, false)
            .unwrap();
        assert_eq!(memory("shared").read("a.txt").unwrap(), "hi");
        assert!(!memory("other").exists("a.txt").unwrap());
    }

    #[test]
    fn a_path_cannot_leave_its_location() {
        let store = memory("dots").join("app1");
        store
            .write("..x/y.txt", Bytes::from_static(b"ok"), None, false)
            .unwrap();
        for path in ["../app2/x.txt", "a/../../b", "./x", "a/.", "a\0b"] {
            store.read(path).unwrap_err();
            store
                .write(path, Bytes::from_static(b"no"), None, false)
                .unwrap_err();
        }
        store.list("..").unwrap_err();
        // Nor through a join.
        store.join("..").read("x").unwrap_err();
    }

    #[test]
    fn reads_ranges_and_metadata() {
        let store = memory("ranges");
        store
            .write(
                "d.bin",
                Bytes::from_static(b"0123456789"),
                Some("text/plain"),
                false,
            )
            .unwrap();
        assert_eq!(store.read_range("d.bin", 2, 3).unwrap(), "234");
        assert_eq!(store.read_range("d.bin", 8, 0).unwrap(), "");
        let meta = store.stat("d.bin").unwrap();
        assert_eq!(meta.size, 10);
    }

    #[test]
    fn a_range_past_the_end_reads_what_the_object_holds() {
        // As after a replacement by a shorter object, once the reader took
        // the size of the longer one; the directory refuses such a range.
        let dir = std::env::temp_dir().join(format!("blitnoi-storage-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();
        let on_disk = Location::parse(&format!("file://{}", dir.display())).unwrap();
        for store in [
            Store::open(&on_disk, &Credentials::default()).unwrap(),
            memory("past"),
        ] {
            store
                .write("d.bin", Bytes::from_static(b"0123"), None, false)
                .unwrap();
            assert_eq!(store.read_range("d.bin", 0, 10).unwrap(), "0123");
            assert_eq!(store.read_range("d.bin", 2, 10).unwrap(), "23");
            assert_eq!(store.read_range("d.bin", 6, 3).unwrap(), "");
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn writes_by_parts_and_discards_aborted_writes() {
        let store = memory("parts");
        let mut writer = store.writer("big.bin", None, 4, 2).unwrap();
        for _ in 0..5 {
            writer.write(Bytes::from_static(b"abc")).unwrap();
        }
        writer.close().unwrap();
        assert_eq!(store.read("big.bin").unwrap(), "abc".repeat(5));
        let mut aborted = store.writer("gone.bin", None, 4, 2).unwrap();
        aborted.write(Bytes::from_static(b"abc")).unwrap();
        aborted.abort().unwrap();
        assert!(!store.exists("gone.bin").unwrap());
    }

    #[test]
    fn aborted_writes_keep_the_object_they_would_replace_on_disk() {
        let dir = std::env::temp_dir().join(format!("blitnoi-storage-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();
        let on_disk = Location::parse(&format!("file://{}", dir.display())).unwrap();
        let store = Store::open(&on_disk, &Credentials::default()).unwrap();
        store
            .write("kept.bin", Bytes::from_static(b"original"), None, false)
            .unwrap();
        let mut aborted = store.writer("kept.bin", None, 4, 2).unwrap();
        aborted.write(Bytes::from_static(b"partial")).unwrap();
        aborted.abort().unwrap();
        assert_eq!(store.read("kept.bin").unwrap(), "original");
        drop(store.writer("kept.bin", None, 4, 2).unwrap());
        assert_eq!(store.read("kept.bin").unwrap(), "original");
        let mut replacing = store.writer("kept.bin", None, 4, 2).unwrap();
        replacing.write(Bytes::from_static(b"new")).unwrap();
        replacing.close().unwrap();
        assert_eq!(store.read("kept.bin").unwrap(), "new");
        let error = store
            .write("kept.bin", Bytes::from_static(b"other"), None, true)
            .unwrap_err();
        assert_eq!(error.class, ErrorClass::AlreadyExists);
        // The temporary files and the locks of conditional writes stay out
        // of listings.
        std::fs::write(dir.join(".blitnoi-tmp/left.bin.x"), b"x").unwrap();
        std::fs::create_dir_all(dir.join(".blitnoi-cas-locks")).unwrap();
        std::fs::write(dir.join(".blitnoi-cas-locks/7"), b"").unwrap();
        assert_eq!(store.list("").unwrap(), ["kept.bin"]);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn refuses_to_replace_when_asked() {
        let store = memory("conditional");
        store
            .write("a", Bytes::from_static(b"1"), None, true)
            .unwrap();
        let error = store
            .write("a", Bytes::from_static(b"2"), None, true)
            .unwrap_err();
        assert_eq!(error.class, ErrorClass::AlreadyExists);
        assert_eq!(store.read("a").unwrap(), "1");
    }

    #[test]
    fn lists_relative_to_the_location_and_deletes() {
        let root = memory("listing");
        for path in ["in/a.csv", "in/sub/b.csv", "out/c.csv"] {
            root.write(path, Bytes::from_static(b"x"), None, false)
                .unwrap();
        }
        let inside = root.join("in");
        assert_eq!(inside.list("").unwrap(), ["a.csv", "sub/b.csv"]);
        assert_eq!(root.list("in").unwrap(), ["in/a.csv", "in/sub/b.csv"]);
        inside.delete("a.csv").unwrap();
        assert_eq!(inside.list("").unwrap(), ["sub/b.csv"]);
        assert_eq!(inside.url_of("sub/b.csv"), "memory://listing/in/sub/b.csv");
    }

    #[test]
    fn recursive_listing_is_sorted_relative_and_excludes_similar_prefixes() {
        let root = memory("listing-stream");
        let inside = root.join("in");
        let mut expected = Vec::new();
        for index in (0_u32..2_048).rev() {
            let path = format!("level-{}/deeper/{index:04}-é.txt", index % 13);
            inside
                .write(&path, Bytes::from_static(b"x"), None, false)
                .unwrap();
            expected.push(path);
        }
        root.write("inside/outside.txt", Bytes::from_static(b"x"), None, false)
            .unwrap();
        expected.sort();
        assert_eq!(inside.list("").unwrap(), expected);
        assert_eq!(
            root.list("in").unwrap(),
            expected
                .iter()
                .map(|path| format!("in/{path}"))
                .collect::<Vec<_>>()
        );
        assert_eq!(inside.list("missing").unwrap(), Vec::<String>::new());
    }

    #[test]
    fn missing_objects_are_not_found_and_name_their_url() {
        let error = memory("missing").read("nope").unwrap_err();
        assert_eq!(error.class, ErrorClass::NotFound);
        assert!(
            error
                .message
                .starts_with("Reading memory://missing/nope failed: NotFound")
        );
    }

    #[test]
    fn a_windows_location_names_its_drive() {
        assert_eq!(windows_directory("/C:/data/app"), "C:/data/app");
        assert_eq!(windows_directory("/c:"), "c:/");
        assert_eq!(windows_directory("/srv/data"), "/srv/data");
        assert_eq!(windows_directory("/"), "/");
    }

    #[test]
    fn local_directories_must_exist() {
        let location = Location::parse("file:///no/such/blitnoi/directory").unwrap();
        let error = Store::open(&location, &Credentials::default())
            .err()
            .unwrap();
        assert_eq!(error.class, ErrorClass::Invalid);
        let dir = std::env::temp_dir().join(format!("blitnoi-storage-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();
        let on_disk = Location::parse(&format!("file://{}", dir.display())).unwrap();
        let store = Store::open(&on_disk, &Credentials::default()).unwrap();
        store
            .write("x/y.txt", Bytes::from_static(b"on disk"), None, false)
            .unwrap();
        assert_eq!(std::fs::read(dir.join("x/y.txt")).unwrap(), b"on disk");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn credentials_never_show_in_debug() {
        let credentials = Credentials {
            secret_access_key: Some("very-secret".to_owned()),
            ..Credentials::default()
        };
        assert!(!format!("{credentials:?}").contains("very-secret"));
    }

    #[test]
    fn the_wait_hook_covers_pending_requests_only() {
        thread_local! {
            // Other tests wait at once: each thread counts its own.
            static WAITS: std::cell::Cell<u32> = const { std::cell::Cell::new(0) };
        }
        set_wait_hook(|| {
            WAITS.set(WAITS.get().saturating_add(1));
            Box::new(())
        });
        block_on(async {});
        assert_eq!(WAITS.get(), 1);
        // Inside another runtime, a request done at once waits for nothing.
        let outer = tokio::runtime::Builder::new_current_thread()
            .build()
            .unwrap();
        outer.block_on(async {
            block_on(async {});
            assert_eq!(WAITS.get(), 1);
            // Made as it is first polled, on the storage runtime.
            block_on(async { tokio::time::sleep(Duration::from_millis(1)).await });
            assert_eq!(WAITS.get(), 2);
        });
    }

    #[test]
    fn waits_from_inside_another_runtime() {
        let outer = tokio::runtime::Builder::new_current_thread()
            .build()
            .unwrap();
        let store = memory("nested");
        outer.block_on(async {
            store
                .write("a", Bytes::from_static(b"1"), None, false)
                .unwrap();
        });
        assert_eq!(store.read("a").unwrap(), "1");
    }

    #[test]
    fn ready_requests_reuse_the_calling_thread_and_accept_borrows() {
        for outer in [
            tokio::runtime::Builder::new_current_thread()
                .build()
                .unwrap(),
            tokio::runtime::Builder::new_multi_thread()
                .worker_threads(1)
                .build()
                .unwrap(),
        ] {
            let value = String::from("borrowed");
            let here = std::thread::current().id();
            outer.block_on(async {
                let result = block_on(async {
                    assert_eq!(std::thread::current().id(), here);
                    assert_eq!(
                        tokio::runtime::Handle::current().id(),
                        RUNTIME.handle().id()
                    );
                    value.as_str()
                });
                assert_eq!(result, "borrowed");
            });
        }
    }

    #[test]
    fn pending_requests_keep_their_pin_and_use_the_storage_timer() {
        // The caller has no timer driver; both polls must use storage's.
        let outer = tokio::runtime::Builder::new_current_thread()
            .build()
            .unwrap();
        let here = std::thread::current().id();
        outer.block_on(async {
            assert_eq!(
                block_on(async {
                    assert_eq!(std::thread::current().id(), here);
                    let value = String::from("kept across suspension");
                    let borrowed = &value;
                    let timer = tokio::time::sleep(Duration::from_millis(10));
                    tokio::task::yield_now().await;
                    timer.await;
                    assert_ne!(std::thread::current().id(), here);
                    assert_eq!(
                        tokio::runtime::Handle::current().id(),
                        RUNTIME.handle().id()
                    );
                    borrowed.clone()
                }),
                "kept across suspension"
            );
        });
    }

    #[test]
    fn a_wake_during_the_first_poll_is_not_lost() {
        let outer = tokio::runtime::Builder::new_current_thread()
            .build()
            .unwrap();
        outer.block_on(async {
            let mut ready = false;
            assert_eq!(
                block_on(std::future::poll_fn(|cx| {
                    if ready {
                        Poll::Ready(42)
                    } else {
                        ready = true;
                        cx.waker().wake_by_ref();
                        Poll::Pending
                    }
                })),
                42
            );
        });
    }

    #[test]
    fn pending_requests_work_inside_a_local_set() {
        let outer = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(1)
            .build()
            .unwrap();
        let local = tokio::task::LocalSet::new();
        outer.block_on(local.run_until(async {
            assert_eq!(
                block_on(async {
                    tokio::task::yield_now().await;
                    42
                }),
                42
            );
        }));
    }
}
