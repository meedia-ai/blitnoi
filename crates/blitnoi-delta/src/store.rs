// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
use std::collections::HashMap;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock, PoisonError, Weak};

use bytes::Bytes;

use crate::Error;

/// Immutable content, charged once until the last page/log/snapshot releases it.
#[expect(
    clippy::partial_pub_fields,
    reason = "the content is public, the charge is the store's"
)]
#[derive(Debug)]
pub struct Blob {
    pub hash: String,
    pub bytes: Bytes,
    resident: Arc<AtomicUsize>,
    /// The content as a transport encodes it, compressed: made once, by
    /// the first viewer that asks for it, for all that hold the content, and
    /// gone with it. Empty where encoding it gains nothing.
    encoded: [OnceLock<Bytes>; Self::ENCODINGS],
}

struct Transfer(Arc<Blob>);
impl AsRef<[u8]> for Transfer {
    fn as_ref(&self) -> &[u8] {
        &self.0.bytes
    }
}

impl Blob {
    /// How many encodings of its content a blob keeps.
    pub const ENCODINGS: usize = 2;

    /// Keep the physical-byte charge alive until the last transport buffer is
    /// dropped, even when the page and replay log no longer reference it.
    #[must_use]
    pub fn transfer(self: &Arc<Self>) -> Bytes {
        Bytes::from_owner(Transfer(Arc::clone(self)))
    }

    /// The content in the encoding numbered `slot`, if it was made already:
    /// empty where that encoding gains nothing.
    #[must_use]
    pub fn encoded(&self, slot: usize) -> Option<&Bytes> {
        self.encoded.get(slot)?.get()
    }

    /// The content in the encoding numbered `slot`, which `encode` makes
    /// the first time, while the others that ask for it wait; `None` for a
    /// slot beyond [`Self::ENCODINGS`].
    pub fn encoded_with(&self, slot: usize, encode: impl FnOnce(&[u8]) -> Bytes) -> Option<&Bytes> {
        Some(self.encoded.get(slot)?.get_or_init(|| encode(&self.bytes)))
    }
}

impl Drop for Blob {
    fn drop(&mut self) {
        self.resident.fetch_sub(self.bytes.len(), Ordering::Relaxed);
    }
}

const SHARDS: usize = 16;
const SHARD_MASK: usize = SHARDS - 1;
const MAX_RECENT_PER_SHARD: usize = 256;

/// Physical deduplication. Access control belongs to session references, never
/// to this index: knowing a hash does not authorize retrieval over HTTP.
pub struct ContentStore {
    entries: [Mutex<HashMap<blake3::Hash, Weak<Blob>>>; SHARDS],
    /// Live blobs by a fast fingerprint of their bytes: a rerun mostly sends
    /// the same large buffer again, and finding it byte for byte costs less
    /// than hashing it (S-8). A fingerprint only names candidates; the bytes
    /// are compared exactly before a blob is reused.
    recent: [Mutex<HashMap<u64, Vec<Weak<Blob>>>>; SHARDS],
    entry_count: AtomicUsize,
    resident: Arc<AtomicUsize>,
    max_bytes: usize,
    max_entries: usize,
}

impl std::fmt::Debug for ContentStore {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ContentStore")
            .field("resident", &self.resident.load(Ordering::Relaxed))
            .field("max_bytes", &self.max_bytes)
            .field("max_entries", &self.max_entries)
            .finish_non_exhaustive()
    }
}

impl ContentStore {
    #[must_use]
    pub fn new(max_bytes: usize, max_entries: usize) -> Self {
        Self {
            entries: std::array::from_fn(|_| Mutex::default()),
            recent: std::array::from_fn(|_| Mutex::default()),
            entry_count: AtomicUsize::new(0),
            resident: Arc::default(),
            max_bytes,
            max_entries,
        }
    }

    const fn fingerprint_shard(fingerprint: u64) -> usize {
        #[expect(
            clippy::as_conversions,
            reason = "masked to four bits (0..16), which fits every usize"
        )]
        let index = (fingerprint & 0x0f) as usize;
        index
    }

    fn hash_shard(hash: &blake3::Hash) -> usize {
        usize::from(hash.as_bytes().first().copied().unwrap_or(0)) & SHARD_MASK
    }

    fn reclaim_shard(entries: &mut HashMap<blake3::Hash, Weak<Blob>>, entry_count: &AtomicUsize) {
        let before = entries.len();
        entries.retain(|_, blob| blob.strong_count() != 0);
        let removed = before.saturating_sub(entries.len());
        if removed != 0 {
            entry_count.fetch_sub(removed, Ordering::Relaxed);
        }
    }

    /// Interns a large buffer, reusing a live blob with the same bytes without
    /// hashing them again. Equal fingerprints with different bytes are told
    /// apart by comparison; a dead candidate is dropped.
    ///
    /// # Errors
    ///
    /// Those of [`Self::intern`].
    pub fn intern_large(&self, bytes: Bytes) -> Result<Arc<Blob>, Error> {
        let fingerprint = xxhash_rust::xxh3::xxh3_64(&bytes);
        let shard_idx = Self::fingerprint_shard(fingerprint);
        let candidates = self.recent.get(shard_idx).map_or_else(Vec::new, |mutex| {
            let mut recent = mutex.lock().unwrap_or_else(PoisonError::into_inner);
            let found = if let std::collections::hash_map::Entry::Occupied(mut entry) =
                recent.entry(fingerprint)
            {
                let candidates = entry.get_mut();
                candidates.retain(|weak| weak.strong_count() != 0);
                let live: Vec<Arc<Blob>> = candidates.iter().filter_map(Weak::upgrade).collect();
                if candidates.is_empty() {
                    entry.remove();
                }
                live
            } else {
                Vec::new()
            };
            if recent.len() >= MAX_RECENT_PER_SHARD {
                recent.retain(|_, candidates| {
                    candidates.retain(|weak| weak.strong_count() != 0);
                    !candidates.is_empty()
                });
            }
            found
        });
        if let Some(blob) = candidates.into_iter().find(|blob| blob.bytes == bytes) {
            return Ok(blob);
        }
        let blob = self.intern(bytes)?;
        if let Some(mutex) = self.recent.get(shard_idx) {
            let mut recent = mutex.lock().unwrap_or_else(PoisonError::into_inner);
            if recent.len() < MAX_RECENT_PER_SHARD {
                recent
                    .entry(fingerprint)
                    .or_default()
                    .push(Arc::downgrade(&blob));
            }
        }
        Ok(blob)
    }

    /// Dead weak entries are reclaimed before the bounded index fills;
    /// live references are never evicted.
    ///
    /// # Errors
    ///
    /// [`Error::ResourceExhausted`] when the store is full, and
    /// [`Error::ConflictingCommand`] for other bytes under a known hash.
    pub fn intern(&self, bytes: Bytes) -> Result<Arc<Blob>, Error> {
        if bytes.len() > self.max_bytes || self.max_entries == 0 {
            return Err(Error::ResourceExhausted);
        }
        let hash = blake3::hash(&bytes);
        let shard_idx = Self::hash_shard(&hash);
        let Some(mutex) = self.entries.get(shard_idx) else {
            return Err(Error::ResourceExhausted);
        };
        {
            let entries = mutex.lock().unwrap_or_else(PoisonError::into_inner);
            if let Some(blob) = entries.get(&hash).and_then(Weak::upgrade) {
                drop(entries);
                return if blob.bytes == bytes {
                    Ok(blob)
                } else {
                    Err(Error::ConflictingCommand)
                };
            }
        }
        if self.entry_count.load(Ordering::Relaxed) >= self.max_entries {
            for (index, other) in self.entries.iter().enumerate() {
                if index != shard_idx {
                    let mut guard = other.lock().unwrap_or_else(PoisonError::into_inner);
                    Self::reclaim_shard(&mut guard, &self.entry_count);
                }
            }
        }
        let mut entries = mutex.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(blob) = entries.get(&hash).and_then(Weak::upgrade) {
            drop(entries);
            return if blob.bytes == bytes {
                Ok(blob)
            } else {
                Err(Error::ConflictingCommand)
            };
        }
        if self.entry_count.load(Ordering::Relaxed) >= self.max_entries {
            Self::reclaim_shard(&mut entries, &self.entry_count);
        }
        if self.entry_count.load(Ordering::Relaxed) >= self.max_entries
            || self.resident.load(Ordering::Relaxed) > self.max_bytes.saturating_sub(bytes.len())
        {
            return Err(Error::ResourceExhausted);
        }
        self.resident.fetch_add(bytes.len(), Ordering::Relaxed);
        let blob = Arc::new(Blob {
            hash: hash.to_hex().to_string(),
            bytes,
            resident: Arc::clone(&self.resident),
            encoded: Default::default(),
        });
        if entries.insert(hash, Arc::downgrade(&blob)).is_none() {
            self.entry_count.fetch_add(1, Ordering::Relaxed);
        }
        drop(entries);
        Ok(blob)
    }

    #[must_use]
    pub fn resident_bytes(&self) -> usize {
        self.resident.load(Ordering::Relaxed)
    }

    /// Entries of the index, live or not yet reclaimed.
    #[must_use]
    pub fn entries(&self) -> usize {
        self.entry_count.load(Ordering::Relaxed)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_content_is_charged_once_and_live_blobs_are_never_evicted() {
        let store = ContentStore::new(6, 1);
        let first = store.intern(Bytes::from_static(b"shared")).unwrap();
        let second = store.intern(Bytes::from_static(b"shared")).unwrap();
        assert!(Arc::ptr_eq(&first, &second));
        assert_eq!(store.resident_bytes(), 6);
        assert_eq!(
            store.intern(Bytes::from_static(b"x")).unwrap_err(),
            Error::ResourceExhausted
        );
        drop(first);
        assert_eq!(store.resident_bytes(), 6);
        drop(second);
        assert_eq!(store.resident_bytes(), 0);
        store.intern(Bytes::from_static(b"new")).unwrap();
    }

    #[test]
    fn zero_budget_fails_without_retention() {
        let store = ContentStore::new(0, 0);
        assert_eq!(
            store.intern(Bytes::new()).unwrap_err(),
            Error::ResourceExhausted
        );
        assert_eq!(store.resident_bytes(), 0);
    }

    #[test]
    fn a_transfer_pins_the_blob_after_page_removal() {
        let store = ContentStore::new(6, 1);
        let blob = store.intern(Bytes::from_static(b"shared")).unwrap();
        let transfer = blob.transfer();
        let range = transfer.slice(1..3);
        drop(blob);
        drop(transfer);
        assert_eq!(store.resident_bytes(), 6);
        store.intern(Bytes::from_static(b"new")).unwrap_err();
        assert_eq!(range.as_ref(), b"ha");
        drop(range);
        assert_eq!(store.resident_bytes(), 0);
    }
}
