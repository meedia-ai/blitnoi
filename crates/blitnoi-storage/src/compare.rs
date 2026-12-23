// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Atomic checkpoint publication. A stale owner cannot overwrite a successor.
use crate::{ErrorClass, Result, Scheme, StorageError, Store, block_on};
use bytes::Bytes;
use opendal::ErrorKind;
use std::io::Write as _;
use std::path::{Component, Path};
use std::sync::{Mutex, PoisonError};
use std::time::{Duration, Instant};

// memory:// operators are shared within this process. File stores use OS locks
// instead, so the same guarantee holds between separate server processes.
static MEMORY_LOCKS: [Mutex<()>; 256] = [const { Mutex::new(()) }; 256];

fn stripe(key: &str) -> u8 {
    key.bytes()
        .fold(0_u8, |hash, byte| hash.wrapping_mul(31).wrapping_add(byte))
}

/// What a conditional operation expects the object to be.
#[derive(Clone, Copy)]
enum Expected<'a> {
    /// Absent, or with these bytes.
    Exactly(Option<&'a [u8]>),
    /// Whatever it is: the write is only ordered with the conditional ones.
    Anything,
}

impl Store {
    /// Replace an exact value atomically; `None` requires an absent object.
    /// All writers of a fenced key must use this operation, or
    /// `replace_fenced`. Unsupported remote conditional writes fail closed,
    /// rather than falling back to read/write.
    ///
    /// # Errors
    /// When storage fails, times out, or cannot guarantee conditional writes.
    pub fn compare_exchange(
        &self,
        path: &str,
        expected: Option<&[u8]>,
        value: Bytes,
    ) -> Result<bool> {
        self.compare_value(path, Expected::Exactly(expected), Some(value))
    }

    /// Replace whatever value a fenced key holds, atomically: a write of a
    /// key that an expiry sweep deletes with `compare_delete`, which then
    /// cannot delete the value it did not observe.
    ///
    /// # Errors
    /// When storage fails or times out.
    pub fn replace_fenced(&self, path: &str, value: Bytes) -> Result<()> {
        self.compare_value(path, Expected::Anything, Some(value))
            .map(|_| ())
    }

    /// Delete only the exact value observed by an expiry sweep. Concurrent
    /// checkpoint publication/renewal wins over a stale garbage collector.
    ///
    /// # Errors
    /// When storage fails or cannot guarantee conditional deletion.
    pub fn compare_delete(&self, path: &str, expected: &[u8]) -> Result<bool> {
        self.compare_value(path, Expected::Exactly(Some(expected)), None)
    }

    fn compare_value(
        &self,
        path: &str,
        expected: Expected<'_>,
        value: Option<Bytes>,
    ) -> Result<bool> {
        let key = self.location.key(path);
        if key.is_empty()
            || Path::new(&key)
                .components()
                .any(|part| !matches!(part, Component::Normal(_)))
        {
            return Err(StorageError::invalid(
                "Invalid conditional-write key".into(),
            ));
        }
        match self.location.scheme {
            Scheme::File => self.compare_file(&key, expected, value.as_deref()),
            Scheme::Memory => {
                #[expect(
                    clippy::indexing_slicing,
                    reason = "a stripe is a u8, and there is a lock for each of its 256 values"
                )]
                let _guard = MEMORY_LOCKS[usize::from(stripe(&key))]
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner);
                if let Expected::Exactly(expected) = expected {
                    let current = match self.read(path) {
                        Ok(bytes) => Some(bytes),
                        Err(error) if error.class == ErrorClass::NotFound => None,
                        Err(error) => return Err(error),
                    };
                    if current.as_deref() != expected {
                        return Ok(false);
                    }
                }
                if let Some(value) = value {
                    self.write(path, value, Some("application/octet-stream"), false)?;
                } else {
                    self.delete(path)?;
                }
                Ok(true)
            }
            Scheme::S3 => match (expected, value) {
                // A conditional delete fails if the object changed since the
                // sweep saw it: a plain write is ordered with it.
                (Expected::Anything, Some(value)) => self
                    .write(path, value, Some("application/octet-stream"), false)
                    .map(|()| true),
                (Expected::Anything, None) => Err(StorageError::invalid(
                    "An unconditional delete is not a conditional operation".into(),
                )),
                (Expected::Exactly(expected), value) => {
                    block_on(self.compare_remote(&key, path, expected, value))
                }
            },
        }
    }

    async fn compare_remote(
        &self,
        key: &str,
        path: &str,
        expected: Option<&[u8]>,
        value: Option<Bytes>,
    ) -> Result<bool> {
        let capability = self.operators.operator.info().capability();
        if (value.is_some()
            && (!capability.write_with_if_match() || !capability.write_with_if_not_exists()))
            || (value.is_none() && !capability.delete_with_if_match())
        {
            return Err(StorageError {
                class: ErrorClass::Unsupported,
                message: "The session store requires atomic conditional writes".into(),
            });
        }
        let etag = match self.operators.operator.stat(key).await {
            Ok(meta) => {
                let Some(expected) = expected else {
                    return Ok(false);
                };
                let Some(etag) = meta.etag() else {
                    return Err(StorageError {
                        class: ErrorClass::Unsupported,
                        message: "The session store returned no conditional-write validator".into(),
                    });
                };
                if u64::try_from(expected.len()) != Ok(meta.content_length()) {
                    return Ok(false);
                }
                let current = self
                    .operators
                    .operator
                    .read(key)
                    .await
                    .map_err(|e| self.fail(&e, "Reading", path))?;
                if current.to_bytes().as_ref() != expected {
                    return Ok(false);
                }
                Some(etag.to_owned())
            }
            Err(error) if error.kind() == ErrorKind::NotFound => {
                if expected.is_some() {
                    return Ok(false);
                }
                None
            }
            Err(error) => return Err(self.fail(&error, "Reading", path)),
        };
        let Some(value) = value else {
            let Some(etag) = etag else {
                return Ok(false);
            };
            return match self
                .operators
                .operator
                .delete_with(key)
                .if_match(&etag)
                .await
            {
                Ok(()) => Ok(true),
                Err(error)
                    if matches!(
                        error.kind(),
                        ErrorKind::ConditionNotMatch | ErrorKind::NotFound
                    ) =>
                {
                    Ok(false)
                }
                Err(error) => Err(self.fail(&error, "Deleting", path)),
            };
        };
        let write = self
            .operators
            .operator
            .write_with(key, value)
            .content_type("application/octet-stream");
        let result = if let Some(etag) = etag {
            write.if_match(&etag).await
        } else {
            write.if_not_exists(true).await
        };
        match result {
            Ok(_) => Ok(true),
            Err(error)
                if matches!(
                    error.kind(),
                    ErrorKind::ConditionNotMatch | ErrorKind::AlreadyExists
                ) =>
            {
                Ok(false)
            }
            Err(error) => Err(self.fail(&error, "Writing", path)),
        }
    }

    fn compare_file(
        &self,
        key: &str,
        expected: Expected<'_>,
        value: Option<&[u8]>,
    ) -> Result<bool> {
        let io = |error: std::io::Error| StorageError {
            class: ErrorClass::Other,
            message: format!("Conditional session write failed: {}", error.kind()),
        };
        let root = crate::local_directory(&self.location.bucket);
        let root = Path::new(root.as_ref());
        let locks = root.join(".blitnoi-cas-locks");
        std::fs::create_dir_all(&locks).map_err(io)?;
        let slot = stripe(key);
        let lock = std::fs::OpenOptions::new()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(locks.join(slot.to_string()))
            .map_err(io)?;
        let start = Instant::now();
        loop {
            match lock.try_lock() {
                Ok(()) => break,
                Err(std::fs::TryLockError::WouldBlock)
                    if start.elapsed()
                        < Duration::from_millis(
                            crate::TIMEOUT_MS.load(std::sync::atomic::Ordering::Relaxed),
                        ) =>
                {
                    std::thread::sleep(Duration::from_millis(2));
                }
                Err(error) => return Err(io(error.into())),
            }
        }
        let target = root.join(key);
        if let Expected::Exactly(expected) = expected {
            let current = match std::fs::read(&target) {
                Ok(bytes) => Some(bytes),
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => None,
                Err(error) => return Err(io(error)),
            };
            if current.as_deref() != expected {
                return Ok(false);
            }
        }
        let parent = target
            .parent()
            .ok_or_else(|| StorageError::invalid("Invalid conditional-write key".into()))?;
        let Some(value) = value else {
            std::fs::remove_file(&target).map_err(io)?;
            #[cfg(unix)]
            std::fs::File::open(parent)
                .and_then(|directory| directory.sync_all())
                .map_err(io)?;
            return Ok(true);
        };
        std::fs::create_dir_all(parent).map_err(io)?;
        // One temporary file per lock stripe: no unbounded leftovers after a
        // killed writer. A completed rename is followed by directory fsync.
        let temporary = locks.join(format!("{slot}.next"));
        let mut output = std::fs::File::create(&temporary).map_err(io)?;
        output.write_all(value).map_err(io)?;
        output.sync_all().map_err(io)?;
        drop(output);
        std::fs::rename(&temporary, &target).map_err(io)?;
        #[cfg(unix)]
        std::fs::File::open(parent)
            .and_then(|directory| directory.sync_all())
            .map_err(io)?;
        Ok(true)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Credentials, Location};
    fn competing_owners(store: &Store) {
        assert!(
            store
                .compare_exchange("head", None, Bytes::from_static(b"first"))
                .unwrap()
        );
        std::thread::scope(|scope| {
            #[expect(
                clippy::needless_collect,
                reason = "every owner is started before any is joined"
            )]
            let results: Vec<_> = (0..8)
                .map(|owner| {
                    let store = store.clone();
                    scope.spawn(move || {
                        store
                            .compare_exchange(
                                "head",
                                Some(b"first"),
                                Bytes::from(owner.to_string()),
                            )
                            .unwrap()
                    })
                })
                .collect();
            assert_eq!(
                results
                    .into_iter()
                    .map(|result| result.join().unwrap())
                    .filter(|changed| *changed)
                    .count(),
                1
            );
        });
        assert!(
            !store
                .compare_exchange("head", Some(b"first"), Bytes::from_static(b"stale"))
                .unwrap()
        );
        assert!(
            !store
                .compare_exchange("head", None, Bytes::from_static(b"recreate"))
                .unwrap()
        );
        let current = store.read("head").unwrap();
        assert!(!store.compare_delete("head", b"first").unwrap());
        assert_eq!(store.read("head").unwrap(), current);
        assert!(store.compare_delete("head", &current).unwrap());
        assert!(!store.compare_delete("head", &current).unwrap());
        // A sweep that saw an expired value leaves its renewal alone.
        store
            .replace_fenced("token", Bytes::from_static(b"expired"))
            .unwrap();
        store
            .replace_fenced("token", Bytes::from_static(b"renewed"))
            .unwrap();
        assert!(!store.compare_delete("token", b"expired").unwrap());
        assert_eq!(store.read("token").unwrap(), "renewed");
        store
            .compare_exchange("../escape", None, Bytes::new())
            .unwrap_err();
    }
    #[test]
    fn memory_checkpoint_has_one_successor() {
        competing_owners(
            &Store::open(
                &Location::parse("memory://checkpoint-cas").unwrap(),
                &Credentials::default(),
            )
            .unwrap(),
        );
    }
    #[test]
    fn file_checkpoint_has_one_successor() {
        let root =
            std::env::temp_dir().join(format!("blitnoi-checkpoint-cas-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&root).unwrap();
        competing_owners(
            &Store::open(
                &Location::parse(&format!("file://{}", root.display())).unwrap(),
                &Credentials::default(),
            )
            .unwrap(),
        );
        std::fs::remove_dir_all(root).unwrap();
    }
}
