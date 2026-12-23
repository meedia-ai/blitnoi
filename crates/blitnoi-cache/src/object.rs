// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The object storage backend of the shared cache
//! (`docs/specs/speci_issue_5849.md`, step 5, FR-27 and FR-28), through Apache
//! `OpenDAL`. Each entry is an object, under `<prefix>/blitnoi/<namespace>/<format>/`:
//!
//! - `generation` and `generations/<function>` hold the namespace's and each
//!   function's generation, which a clear increments with a conditional
//!   write, retried on conflict, so that no clear is lost;
//! - an entry lives at `<namespace generation>/<function>/<function
//!   generation>/<key>`, so that a value computed before a clear lands where
//!   nobody reads; the older generations are deleted after the clear;
//! - its age comes from the `last_modified` time the store gives, and the
//!   replica that meets it expired deletes it;
//! - `max_entries` is kept by a sweep of the oldest written, at most once a
//!   minute per function and per replica (§9, Q12).

use std::collections::HashMap;
use std::sync::{Mutex, PoisonError};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use blitnoi_storage::{Credentials, Location, StorageError, Store};
use bytes::Bytes;
use futures_util::TryStreamExt as _;
use opendal::{ErrorKind as StoreErrorKind, Operator};

use crate::{CacheError, ErrorKind, Result, timed_out};

/// How often at most a replica sweeps a function's entries.
const SWEEP_INTERVAL: Duration = Duration::from_secs(60);
/// How many times a clear tries to increment a generation that others
/// increment at the same time.
const INCREMENT_ATTEMPTS: usize = 20;
/// How many timeouts the deletion of an older generation may take.
const REMOVAL_TIMEOUTS: u32 = 10;

/// An entry as read: its bytes, its age in milliseconds, and the
/// generations it was read under, which a write of the value computed after
/// this read passes back.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ObjectFetched {
    pub value: Option<Bytes>,
    pub age_ms: Option<u64>,
    pub generations: (String, String),
}

fn entry(namespace: u64, function: &str, own: u64, key: &str) -> String {
    format!("{namespace}/{function}/{own}/{key}")
}

fn parse_generation(bytes: &[u8]) -> u64 {
    std::str::from_utf8(bytes)
        .ok()
        .and_then(|text| text.trim().parse().ok())
        .unwrap_or(0)
}

fn parse_generations(generations: Option<(&str, &str)>) -> Option<(u64, u64)> {
    let (namespace, own) = generations?;
    Some((namespace.parse().ok()?, own.parse().ok()?))
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |since| {
            u64::try_from(since.as_millis()).unwrap_or(u64::MAX)
        })
}

/// The oldest excess entries, in the same order as a full tuple sort.
/// Paths break timestamp ties, including when the backend has no timestamp.
fn oldest_entries(mut entries: Vec<(i64, String)>, limit: usize) -> Vec<(i64, String)> {
    if entries.len() <= limit {
        return Vec::new();
    }
    let excess = entries.len().saturating_sub(limit);
    if limit > 0 {
        // Partition around the first entry to keep; sort only the excess.
        // A sweep near its limit usually deletes a small part of the list.
        // Some stores already enumerate the tuples in order. Avoid moving
        // their entire listing through a partition just to truncate it.
        if !entries.is_sorted() {
            entries.select_nth_unstable(excess);
        }
        entries.truncate(excess);
    }
    entries.sort_unstable();
    entries
}

/// The entries of one namespace in a bucket.
pub struct ObjectStore {
    store: Store,
    location: String,
    timeout: Duration,
    swept: Mutex<HashMap<String, Instant>>,
}

/// The store holds the provider's credentials: only the path shows.
impl std::fmt::Debug for ObjectStore {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ObjectStore")
            .field("location", &self.location)
            .finish_non_exhaustive()
    }
}

impl ObjectStore {
    /// The store at `url`, whose entries live under `path`
    /// (`blitnoi/<namespace>/<format>/`), reached with the provider's own
    /// credentials. Nothing connects before the first operation, and each
    /// waits at most `timeout`.
    ///
    /// # Errors
    ///
    /// When the URL cannot be used.
    pub fn new(url: &str, path: &str, timeout: Duration) -> Result<Self> {
        let invalid = |message: String| CacheError {
            kind: ErrorKind::InvalidUrl,
            message,
        };
        let root = Location::parse(url).map_err(|error| invalid(error.0))?;
        let store = Store::open(&root.join(path), &Credentials::default())
            .map_err(|error| invalid(error.message))?;
        Ok(Self {
            store,
            location: root.url(),
            timeout,
            swept: Mutex::default(),
        })
    }

    /// The location's URL, which holds no credentials.
    pub fn location(&self) -> &str {
        &self.location
    }

    fn operator(&self) -> &Operator {
        self.store.operator()
    }

    fn key(&self, path: &str) -> String {
        self.store.location().key(path)
    }

    fn directory(&self, path: &str) -> String {
        format!("{}/", self.key(path).trim_end_matches('/'))
    }

    fn run<T, Fut>(&self, operation: &'static str, future: Fut) -> Result<T>
    where
        Fut: Future<Output = opendal::Result<T>> + Send,
        T: Send,
    {
        let timeout = self.timeout;
        let location = self.location.as_str();
        blitnoi_storage::block_on(async move {
            match tokio::time::timeout(timeout, future).await {
                Ok(Ok(value)) => Ok(value),
                Ok(Err(error)) => Err(CacheError {
                    kind: ErrorKind::Unavailable,
                    message: StorageError::from_opendal(&error, operation, location).message,
                }),
                Err(_) => Err(timed_out(timeout)),
            }
        })
    }

    async fn generation(&self, path: &str) -> opendal::Result<u64> {
        match self.operator().read(&self.key(path)).await {
            Ok(buffer) => Ok(parse_generation(&buffer.to_vec())),
            Err(error) if error.kind() == StoreErrorKind::NotFound => Ok(0),
            Err(error) => Err(error),
        }
    }

    async fn generations(&self, function: &str) -> opendal::Result<(u64, u64)> {
        let own = format!("generations/{function}");
        tokio::try_join!(self.generation("generation"), self.generation(&own))
    }

    /// Increments a generation with a conditional write, retried when
    /// another replica increments it first; returns the one it ended.
    async fn increment(&self, path: &str) -> opendal::Result<u64> {
        let key = self.key(path);
        for _ in 0..INCREMENT_ATTEMPTS {
            let (current, etag) = match self.operator().stat(&key).await {
                Ok(meta) => {
                    let current = parse_generation(&self.operator().read(&key).await?.to_vec());
                    (current, meta.etag().map(str::to_owned))
                }
                Err(error) if error.kind() == StoreErrorKind::NotFound => (0, None),
                Err(error) => return Err(error),
            };
            let next = current.checked_add(1).ok_or_else(|| {
                opendal::Error::new(
                    StoreErrorKind::Unexpected,
                    "the generation is at its largest",
                )
            })?;
            let write = self
                .operator()
                .write_with(&key, next.to_string().into_bytes());
            let written = match &etag {
                Some(etag) => write.if_match(etag).await,
                None => write.if_not_exists(true).await,
            };
            match written {
                Ok(_) => return Ok(current),
                Err(error)
                    if matches!(
                        error.kind(),
                        StoreErrorKind::ConditionNotMatch | StoreErrorKind::AlreadyExists
                    ) => {}
                Err(error) => return Err(error),
            }
        }
        Err(opendal::Error::new(
            StoreErrorKind::ConditionNotMatch,
            "the generation kept changing",
        ))
    }

    /// An entry of `function`, which expires `ttl` after it was written.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn fetch(&self, function: &str, key: &str, ttl: Option<Duration>) -> Result<ObjectFetched> {
        self.run("Reading", async {
            let (namespace, own) = self.generations(function).await?;
            let generations = (namespace.to_string(), own.to_string());
            let path = self.key(&entry(namespace, function, own, key));
            let found = tokio::try_join!(self.operator().stat(&path), self.operator().read(&path));
            let (meta, buffer) = match found {
                Ok(found) => found,
                Err(error) if error.kind() == StoreErrorKind::NotFound => {
                    return Ok(ObjectFetched {
                        value: None,
                        age_ms: None,
                        generations,
                    });
                }
                Err(error) => return Err(error),
            };
            let age_ms = meta.last_modified().map(|time| {
                let written = u64::try_from(time.into_inner().as_millisecond()).unwrap_or(0);
                now_ms().saturating_sub(written)
            });
            if let (Some(ttl), Some(age)) = (ttl, age_ms)
                && u128::from(age) >= ttl.as_millis()
            {
                // The replica that meets an expired entry deletes it.
                // The entry is expired either way: a failed delete leaves it
                // to the next reader.
                drop(self.operator().delete(&path).await);
                return Ok(ObjectFetched {
                    value: None,
                    age_ms: None,
                    generations,
                });
            }
            Ok(ObjectFetched {
                value: Some(buffer.to_bytes()),
                age_ms,
                generations,
            })
        })
    }

    /// Writes an entry under the generations it was computed under, then,
    /// at most once a minute, deletes the oldest written beyond
    /// `max_entries`.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn store(
        &self,
        function: &str,
        key: &str,
        value: &[u8],
        max_entries: Option<u64>,
        generations: Option<(&str, &str)>,
    ) -> Result<()> {
        self.store_bytes(
            function,
            key,
            Bytes::copy_from_slice(value),
            max_entries,
            generations,
        )
    }

    /// As [`Self::store`], retaining an owned buffer instead of copying it.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn store_bytes(
        &self,
        function: &str,
        key: &str,
        value: Bytes,
        max_entries: Option<u64>,
        generations: Option<(&str, &str)>,
    ) -> Result<()> {
        let sweep = max_entries.filter(|_| self.sweep_due(function));
        self.run("Writing", async {
            let (namespace, own) = match parse_generations(generations) {
                Some(generations) => generations,
                None => self.generations(function).await?,
            };
            let path = self.key(&entry(namespace, function, own, key));
            self.operator().write(&path, value).await?;
            if let Some(limit) = sweep {
                self.sweep(namespace, function, own, limit).await?;
            }
            Ok(())
        })
    }

    fn sweep_due(&self, function: &str) -> bool {
        let now = Instant::now();
        let mut swept = self.swept.lock().unwrap_or_else(PoisonError::into_inner);
        if swept
            .get(function)
            .is_some_and(|last| now.duration_since(*last) < SWEEP_INTERVAL)
        {
            return false;
        }
        swept.insert(function.to_owned(), now);
        true
    }

    async fn sweep(
        &self,
        namespace: u64,
        function: &str,
        own: u64,
        limit: u64,
    ) -> opendal::Result<()> {
        let directory = self.directory(&format!("{namespace}/{function}/{own}"));
        // Retain compact candidates, not the full listing and its metadata.
        // Finish listing before deleting anything, so a listing error still
        // leaves every entry intact.
        let entries = self
            .operator()
            .lister(&directory)
            .await?
            .try_filter_map(|found| {
                let entry = found.metadata().is_file().then(|| {
                    let written = found
                        .metadata()
                        .last_modified()
                        .map_or(0, |time| time.into_inner().as_millisecond());
                    (written, found.path().to_owned())
                });
                std::future::ready(Ok(entry))
            })
            .try_collect()
            .await?;
        let limit = usize::try_from(limit).unwrap_or(usize::MAX);
        for (_, path) in oldest_entries(entries, limit) {
            self.operator().delete(&path).await?;
        }
        Ok(())
    }

    /// Deletes an entry.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn delete(&self, function: &str, key: &str) -> Result<()> {
        self.run("Deleting", async {
            let (namespace, own) = self.generations(function).await?;
            self.operator()
                .delete(&self.key(&entry(namespace, function, own, key)))
                .await
        })
    }

    /// Clears a function's entries; returns how many it deleted.
    ///
    /// # Errors
    ///
    /// When the generation cannot be incremented.
    pub fn clear(&self, function: &str) -> Result<u64> {
        let (namespace, own) = self.run("Clearing", async {
            let namespace = self.generation("generation").await?;
            let own = self.increment(&format!("generations/{function}")).await?;
            Ok((namespace, own))
        })?;
        Ok(self.remove(&format!("{namespace}/{function}/{own}")))
    }

    /// Clears every entry of the namespace, and only those; returns how many
    /// it deleted.
    ///
    /// # Errors
    ///
    /// When the generation cannot be incremented.
    pub fn clear_all(&self) -> Result<u64> {
        let namespace = self.run("Clearing", self.increment("generation"))?;
        Ok(self.remove(&namespace.to_string()))
    }

    /// Deletes the objects of a generation a clear ended; returns how many.
    /// The clear holds whether this succeeds or not: what it leaves is
    /// never read, and lifecycle rules delete it.
    fn remove(&self, directory: &str) -> u64 {
        let directory = self.directory(directory);
        let timeout = self.timeout.saturating_mul(REMOVAL_TIMEOUTS);
        blitnoi_storage::block_on(async {
            let removal = async {
                let count = self
                    .operator()
                    .lister_with(&directory)
                    .recursive(true)
                    .await?
                    .try_fold(0_u64, |count, found| {
                        std::future::ready(Ok(
                            count.saturating_add(u64::from(found.metadata().is_file()))
                        ))
                    })
                    .await?;
                self.operator()
                    .delete_with(&directory)
                    .recursive(true)
                    .await?;
                Ok::<u64, opendal::Error>(count)
            };
            tokio::time::timeout(timeout, removal)
                .await
                .ok()
                .and_then(std::result::Result::ok)
                .unwrap_or(0)
        })
    }

    /// Whether the store answers.
    ///
    /// # Errors
    ///
    /// When it cannot be reached, refuses the credentials, or does not answer
    /// in time.
    pub fn ping(&self) -> Result<()> {
        self.run("Reading", async {
            self.generation("generation").await.map(|_| ())
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn refusal(url: &str) -> ErrorKind {
        match ObjectStore::new(url, "blitnoi/tests/1/", Duration::from_secs(1)) {
            Ok(_) => panic!("{url} was accepted"),
            Err(error) => error.kind,
        }
    }

    #[test]
    fn locations_are_checked() {
        assert_eq!(refusal("ftp://bucket/cache"), ErrorKind::InvalidUrl);
        assert_eq!(refusal("s3://bucket/cache?secret=x"), ErrorKind::InvalidUrl);
    }

    #[test]
    fn locations_name_the_bucket_and_no_secret() {
        let store = ObjectStore::new(
            "s3://bucket/cache?endpoint=http://127.0.0.1:9000",
            "blitnoi/tests/1/",
            Duration::from_secs(1),
        )
        .unwrap();
        assert!(store.location().starts_with("s3://bucket/cache"));
    }

    #[test]
    fn generations_are_numbers() {
        assert_eq!(parse_generation(b"12\n"), 12);
        assert_eq!(parse_generation(b"x"), 0);
        assert_eq!(parse_generations(Some(("3", "4"))), Some((3, 4)));
        assert_eq!(parse_generations(Some(("", ""))), None);
    }

    #[test]
    #[expect(
        clippy::modulo_arithmetic,
        reason = "small fixed numbers that mix the order of the entries"
    )]
    fn partial_selection_matches_full_sort_for_every_limit() {
        for count in [0, 1, 7, 32, 513] {
            let entries: Vec<_> = (0..count)
                .map(|index| {
                    (
                        ((index * 37) % 11) - 5,
                        format!("{:04}", (index * 71) % 521),
                    )
                })
                .collect();
            for limit in [0, 1, 2, 7, 31, 32, 512, 513, usize::MAX] {
                let mut expected = entries.clone();
                expected.sort();
                expected.truncate(expected.len().saturating_sub(limit));
                assert_eq!(oldest_entries(entries.clone(), limit), expected);
            }
            let mut sorted = entries;
            sorted.sort();
            for limit in [0, 1, 7, usize::MAX] {
                let mut expected = sorted.clone();
                expected.truncate(expected.len().saturating_sub(limit));
                assert_eq!(oldest_entries(sorted.clone(), limit), expected);
            }
        }
    }

    #[test]
    #[ignore = "manual selection timing benchmark"]
    #[expect(
        clippy::integer_division,
        reason = "small fixed numbers that mix the order of the entries"
    )]
    fn benchmark_oldest_entries() {
        use std::hint::black_box;

        for count in [10_000, 100_000] {
            // Deterministic mixed ages, independent of lexicographic paths.
            // Preparation and cloning are outside the measured selection.
            let entries: Vec<_> = (0..count)
                .map(|index| {
                    (
                        i64::try_from((index * 7919) % count).unwrap(),
                        format!("0/function/0/{index:08}"),
                    )
                })
                .collect();
            for removed in [100, count / 2, count] {
                let mut before = Vec::new();
                let mut after = Vec::new();
                for sample in 0..9 {
                    // Alternate execution order; clone both inputs before
                    // either measurement.
                    let mut full = entries.clone();
                    let selected = entries.clone();
                    let mut full_sort = || {
                        let started = Instant::now();
                        full.sort();
                        full.truncate(removed);
                        started.elapsed()
                    };
                    let partial_sort = || {
                        let started = Instant::now();
                        let oldest = oldest_entries(black_box(selected), count - removed);
                        (oldest, started.elapsed())
                    };
                    let (full_time, (oldest, partial_time)) = if sample % 2 == 0 {
                        (full_sort(), partial_sort())
                    } else {
                        let partial = partial_sort();
                        (full_sort(), partial)
                    };
                    assert_eq!(black_box(&full), black_box(&oldest));
                    if sample >= 2 {
                        before.push(full_time);
                        after.push(partial_time);
                    }
                }
                before.sort_unstable();
                after.sort_unstable();
                println!(
                    "{count} entries, {removed} removed: full {:?}, partial {:?}",
                    before[3], after[3]
                );
            }
        }
    }

    #[test]
    fn sweeps_without_timestamps_break_ties_by_path_and_keep_other_generations() {
        let store = ObjectStore::new(
            "memory://object-sweep-ties",
            "cache",
            Duration::from_secs(1),
        )
        .unwrap();
        for key in ["z", "a", "m"] {
            store
                .store_bytes(
                    "function",
                    key,
                    Bytes::from_static(b"x"),
                    None,
                    Some(("0", "0")),
                )
                .unwrap();
        }
        store
            .store_bytes(
                "function",
                "other-generation",
                Bytes::from_static(b"x"),
                None,
                Some(("0", "1")),
            )
            .unwrap();
        store
            .store_bytes(
                "other",
                "other-function",
                Bytes::from_static(b"x"),
                None,
                Some(("0", "0")),
            )
            .unwrap();
        store
            .run("Sweeping", store.sweep(0, "function", 0, 2))
            .unwrap();
        assert!(store.fetch("function", "a", None).unwrap().value.is_none());
        assert!(store.fetch("function", "m", None).unwrap().value.is_some());
        assert!(store.fetch("function", "z", None).unwrap().value.is_some());
        assert!(
            blitnoi_storage::block_on(
                store
                    .operator()
                    .exists(&store.key("0/function/1/other-generation"))
            )
            .unwrap()
        );
        assert!(
            store
                .fetch("other", "other-function", None)
                .unwrap()
                .value
                .is_some()
        );
        store
            .run("Sweeping", store.sweep(0, "function", 0, u64::MAX))
            .unwrap();
        store
            .run("Sweeping", store.sweep(0, "function", 0, 0))
            .unwrap();
        assert!(store.fetch("function", "m", None).unwrap().value.is_none());
        assert!(store.fetch("function", "z", None).unwrap().value.is_none());
    }

    #[test]
    fn file_sweeps_use_modification_times_and_ignore_subdirectories() {
        let directory =
            std::env::temp_dir().join(format!("blitnoi-sweep-order-{}", uuid::Uuid::new_v4()));
        let parent = directory.join("cache/0/function/0");
        std::fs::create_dir_all(parent.join("nested")).unwrap();
        std::fs::write(parent.join("nested/untouched"), b"x").unwrap();
        for (name, seconds) in [("z-oldest", 1), ("a-newest", 3), ("m-middle", 2)] {
            let path = parent.join(name);
            std::fs::write(&path, b"x").unwrap();
            let file = std::fs::File::options().write(true).open(path).unwrap();
            file.set_times(
                std::fs::FileTimes::new().set_modified(UNIX_EPOCH + Duration::from_secs(seconds)),
            )
            .unwrap();
        }
        let store = ObjectStore::new(
            &format!("file://{}", directory.display()),
            "cache",
            Duration::from_secs(5),
        )
        .unwrap();
        store
            .run("Sweeping", store.sweep(0, "function", 0, 2))
            .unwrap();
        assert!(!parent.join("z-oldest").exists());
        assert!(parent.join("a-newest").exists());
        assert!(parent.join("m-middle").exists());
        assert!(parent.join("nested/untouched").exists());
        store
            .run("Sweeping", store.sweep(0, "function", 0, 0))
            .unwrap();
        assert!(parent.join("nested/untouched").exists());
        std::fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn clearing_counts_nested_files_and_keeps_other_functions_and_generations() {
        let store = ObjectStore::new(
            "memory://object-clear-nested",
            "cache",
            Duration::from_secs(1),
        )
        .unwrap();
        for path in [
            "0/function/0/a",
            "0/function/0/nested/b",
            "0/function/0/nested/deeper/c",
            "0/function/1/later",
            "0/other/0/stays",
        ] {
            blitnoi_storage::block_on(
                store
                    .operator()
                    .write(&store.key(path), Bytes::from_static(b"x")),
            )
            .unwrap();
        }
        assert_eq!(store.clear("function").unwrap(), 3);
        assert!(
            store
                .fetch("function", "later", None)
                .unwrap()
                .value
                .is_some()
        );
        assert!(store.fetch("other", "stays", None).unwrap().value.is_some());
        assert_eq!(store.clear_all().unwrap(), 2);
        let empty = ObjectStore::new(
            "memory://object-clear-empty",
            "cache",
            Duration::from_secs(1),
        )
        .unwrap();
        assert_eq!(empty.clear_all().unwrap(), 0);
    }

    #[test]
    fn owned_entries_and_fetched_clones_share_the_buffer() {
        let store = ObjectStore::new(
            "memory://object-cache-shared-buffers",
            "cache/",
            Duration::from_secs(1),
        )
        .unwrap();
        let value = Bytes::from(vec![42; 1024 * 1024]);
        store
            .store_bytes("function", "key", value.clone(), None, None)
            .unwrap();
        let fetched = store.fetch("function", "key", None).unwrap();
        assert_eq!(fetched.value.as_ref().unwrap().as_ptr(), value.as_ptr());
        let copy = fetched.clone();
        assert_eq!(copy.value.as_ref().unwrap().as_ptr(), value.as_ptr());
        assert_eq!(store.clear("function").unwrap(), 1);
        assert!(
            store
                .fetch("function", "key", None)
                .unwrap()
                .value
                .is_none()
        );
        drop(value);
        drop(fetched);
        assert_eq!(copy.value.unwrap().as_ref(), vec![42; 1024 * 1024]);
    }

    #[test]
    fn borrowed_entries_remain_snapshots() {
        let store = ObjectStore::new(
            "memory://object-cache-borrowed-buffers",
            "cache/",
            Duration::from_secs(1),
        )
        .unwrap();
        let mut value = vec![42; 4096];
        store.store("function", "key", &value, None, None).unwrap();
        value.fill(0);
        let fetched = store.fetch("function", "key", None).unwrap();
        assert_eq!(fetched.value.unwrap().as_ref(), vec![42; 4096]);
        assert_eq!(store.clear_all().unwrap(), 1);
    }
}
