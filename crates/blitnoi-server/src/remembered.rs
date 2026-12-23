// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Values computed from the content of large payloads, remembered by that
//! content: the name of a dataset.
//!
//! The charts of a run often draw the same data, and a rerun draws it
//! again, so the same bytes come by again and again. A cryptographic hash
//! of them costs more than the rest of their message: a fast fingerprint
//! finds the bytes seen before, and comparing them, byte for byte, makes
//! sure they are the same ones.

use std::collections::{HashMap, VecDeque};
use std::sync::{Mutex, PoisonError};

use bytes::Bytes;
use xxhash_rust::xxh3::{Xxh3, xxh3_64, xxh3_64_with_seed, xxh3_128};

const DIGEST_SEED: u64 = 0x9e37_79b9_7f4a_7c15;
const SHARDS_SHIFT: u32 = 4;
const SHARDS: usize = 1 << SHARDS_SHIFT;

/// A 256-bit non-cryptographic key of content.
///
/// Combines the byte length and two independent XXH3 digests (192 bits of
/// hash) so multi-megabyte payloads need not be retained across sessions.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct DigestKey {
    len: u64,
    low: u128,
    high: u64,
}

impl DigestKey {
    /// Computes the digest key of `content` in memory-bandwidth time.
    #[must_use]
    pub fn of(content: &[u8]) -> Self {
        Self {
            len: u64::try_from(content.len()).unwrap_or(u64::MAX),
            low: xxh3_128(content),
            high: xxh3_64_with_seed(content, DIGEST_SEED),
        }
    }

    const fn shard(&self) -> usize {
        // Masked to 0..16, which fits every target's usize.
        #[expect(
            clippy::as_conversions,
            reason = "masked to four bits (0..16), which fits every usize"
        )]
        let index = (self.high & 0x0f) as usize;
        index
    }
}

/// Streams structured parts into a [`DigestKey`] without allocating a buffer.
pub struct DigestBuilder {
    len: u64,
    low: Xxh3,
    high: Xxh3,
}

impl std::fmt::Debug for DigestBuilder {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("DigestBuilder")
            .field("len", &self.len)
            .finish_non_exhaustive()
    }
}

impl Default for DigestBuilder {
    fn default() -> Self {
        Self::new()
    }
}

impl DigestBuilder {
    /// Starts a new streaming digest key.
    #[must_use]
    pub fn new() -> Self {
        Self {
            len: 0,
            low: Xxh3::new(),
            high: Xxh3::with_seed(DIGEST_SEED),
        }
    }

    /// Feeds raw `bytes` into the digest.
    pub fn update(&mut self, bytes: &[u8]) {
        self.len = self
            .len
            .saturating_add(u64::try_from(bytes.len()).unwrap_or(u64::MAX));
        self.low.update(bytes);
        self.high.update(bytes);
    }

    /// Feeds `bytes` preceded by its 8-byte little-endian length.
    pub fn update_framed(&mut self, bytes: &[u8]) {
        let prefix = u64::try_from(bytes.len()).unwrap_or(u64::MAX).to_le_bytes();
        self.update(&prefix);
        self.update(bytes);
    }

    /// Finishes and returns the [`DigestKey`].
    #[must_use]
    pub fn finish(&self) -> DigestKey {
        DigestKey {
            len: self.len,
            low: self.low.digest128(),
            high: self.high.digest(),
        }
    }
}

struct DigestShard<V> {
    max_entries: usize,
    by_key: HashMap<DigestKey, V>,
    order: VecDeque<DigestKey>,
}

/// Values remembered by a 256-bit [`DigestKey`], sharded to avoid lock
/// contention across concurrent script threads and retaining no payload bytes.
pub struct ByDigest<V> {
    max_entries: usize,
    shards: [Mutex<DigestShard<V>>; SHARDS],
}

impl<V> std::fmt::Debug for ByDigest<V> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ByDigest")
            .field("max_entries", &self.max_entries)
            .finish_non_exhaustive()
    }
}

impl<V: Clone> ByDigest<V> {
    /// Remembers up to `max_entries` values across 16 shards.
    #[must_use]
    pub fn new(max_entries: usize) -> Self {
        let base = max_entries >> SHARDS_SHIFT;
        let rem = max_entries & (SHARDS.saturating_sub(1));
        Self {
            max_entries,
            shards: std::array::from_fn(|index| {
                let limit = base.saturating_add(usize::from(index < rem));
                Mutex::new(DigestShard {
                    max_entries: limit,
                    by_key: HashMap::new(),
                    order: VecDeque::new(),
                })
            }),
        }
    }

    /// Looks up the value remembered under `key`.
    #[must_use]
    pub fn get(&self, key: &DigestKey) -> Option<V> {
        let shard = self.shards.get(key.shard())?;
        shard
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .by_key
            .get(key)
            .cloned()
    }

    /// Remembers `value` under `key`, evicting the oldest entry in its shard
    /// when full.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "insertion and bounded eviction mutate the shard together"
    )]
    pub fn insert(&self, key: DigestKey, value: V) {
        let Some(mutex) = self.shards.get(key.shard()) else {
            return;
        };
        let mut shard = mutex.lock().unwrap_or_else(PoisonError::into_inner);
        if shard.max_entries == 0 {
            return;
        }
        if shard.by_key.insert(key, value).is_none() {
            shard.order.push_back(key);
        }
        while shard.order.len() > shard.max_entries {
            let Some(oldest) = shard.order.pop_front() else {
                break;
            };
            shard.by_key.remove(&oldest);
        }
    }

    /// Returns the remembered value for `key`, or computes and remembers it.
    pub fn get_or_compute_key(&self, key: DigestKey, compute: impl FnOnce() -> V) -> V {
        if let Some(value) = self.get(&key) {
            return value;
        }
        let value = compute();
        self.insert(key, value.clone());
        value
    }

    /// Returns the remembered value for `content`, or computes and remembers it.
    pub fn get_or_compute(&self, content: &[u8], compute: impl FnOnce(&[u8]) -> V) -> V {
        let key = DigestKey::of(content);
        self.get_or_compute_key(key, || compute(content))
    }

    /// Total entries currently remembered across all shards.
    #[must_use]
    pub fn len(&self) -> usize {
        self.shards
            .iter()
            .map(|shard| {
                shard
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner)
                    .by_key
                    .len()
            })
            .fold(0, usize::saturating_add)
    }

    /// Whether nothing is remembered.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

/// Values remembered by the content they were computed from.
///
/// The content is kept, so that a hit is certain: the fingerprint only
/// finds a candidate. What is kept is bounded by bytes and by entries; the
/// oldest go first.
pub struct ByContent<V> {
    max_bytes: usize,
    max_entries: usize,
    inner: Mutex<Inner<V>>,
}

impl<V> std::fmt::Debug for ByContent<V> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ByContent")
            .field("max_bytes", &self.max_bytes)
            .field("max_entries", &self.max_entries)
            .finish_non_exhaustive()
    }
}

struct Inner<V> {
    by_key: HashMap<Key, Entry<V>>,
    /// The oldest first.
    order: VecDeque<Key>,
    bytes: usize,
}

struct Entry<V> {
    content: Bytes,
    value: V,
}

/// Where content is, or would be: its length and fingerprint.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Key {
    len: usize,
    fingerprint: u64,
}

impl Key {
    /// The key of `content`, which costs a pass over it at memory speed.
    #[must_use]
    pub fn of(content: &[u8]) -> Self {
        Self {
            len: content.len(),
            fingerprint: xxh3_64(content),
        }
    }
}

impl<V: Clone> ByContent<V> {
    /// Remembers up to `max_bytes` of content, in up to `max_entries`
    /// entries. Content larger than a quarter of `max_bytes` is not kept:
    /// it would push everything else out.
    #[must_use]
    pub fn new(max_bytes: usize, max_entries: usize) -> Self {
        Self {
            max_bytes,
            max_entries,
            inner: Mutex::new(Inner {
                by_key: HashMap::new(),
                order: VecDeque::new(),
                bytes: 0,
            }),
        }
    }

    /// The value remembered for `content`, or the key to remember one
    /// under, with [`Self::insert`].
    ///
    /// # Errors
    ///
    /// The key, when nothing is remembered for the content.
    pub fn get(&self, content: &[u8]) -> Result<V, Key> {
        self.get_keyed(content).map(|(_, value)| value)
    }

    /// As [`Self::get`], also returning the key on a hit so callers that
    /// replace a sub-keyed entry need not fingerprint `content` again.
    ///
    /// # Errors
    ///
    /// The key, when nothing is remembered for the content.
    pub fn get_keyed(&self, content: &[u8]) -> Result<(Key, V), Key> {
        let key = Key::of(content);
        let candidate = {
            let inner = self.inner.lock().unwrap_or_else(PoisonError::into_inner);
            inner
                .by_key
                .get(&key)
                .map(|entry| (entry.content.clone(), entry.value.clone()))
        };
        // Compared with the lock released: a large content takes a while.
        // Shared `Bytes` buffers already point to the same immutable slice.
        match candidate {
            Some((remembered, value))
                if (remembered.len() == content.len()
                    && std::ptr::eq(remembered.as_ptr(), content.as_ptr()))
                    || remembered[..] == *content =>
            {
                Ok((key, value))
            }
            _ => Err(key),
        }
    }

    /// Whether a content of `len` bytes would be kept: a larger one is
    /// not worth a lookup, nor the copy made to keep it.
    pub const fn keeps(&self, len: usize) -> bool {
        len.saturating_mul(4) <= self.max_bytes
    }

    /// Remembers `value` for `content`, whose key `get` gave; the content
    /// is taken as it is, without a copy, when it comes as [`Bytes`].
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the evictions need the lock to the end"
    )]
    pub fn insert(&self, key: Key, content: Bytes, value: V) {
        debug_assert_eq!(key.len, content.len(), "the key is of this content");
        if !self.keeps(content.len()) {
            return;
        }
        let mut inner = self.inner.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(previous) = inner.by_key.insert(key, Entry { content, value }) {
            // Another content with the same key, or the same one again: the
            // newer stays, in its old place in the order.
            inner.bytes = inner.bytes.saturating_sub(previous.content.len());
        } else {
            inner.order.push_back(key);
        }
        inner.bytes = inner.bytes.saturating_add(key.len);
        while inner.bytes > self.max_bytes || inner.order.len() > self.max_entries {
            let Some(oldest) = inner.order.pop_front() else {
                break;
            };
            if let Some(entry) = inner.by_key.remove(&oldest) {
                inner.bytes = inner.bytes.saturating_sub(entry.content.len());
            }
        }
    }

    /// The value for `content`, remembered, or computed by `compute` and
    /// remembered.
    pub fn get_or_compute(&self, content: &[u8], compute: impl FnOnce(&[u8]) -> V) -> V {
        if !self.keeps(content.len()) {
            return compute(content);
        }
        match self.get(content) {
            Ok(value) => value,
            Err(key) => {
                let value = compute(content);
                self.insert(key, Bytes::copy_from_slice(content), value.clone());
                value
            }
        }
    }

    /// How many entries are remembered, and how many bytes of content.
    #[must_use]
    pub fn len(&self) -> (usize, usize) {
        let inner = self.inner.lock().unwrap_or_else(PoisonError::into_inner);
        (inner.by_key.len(), inner.bytes)
    }

    /// Whether nothing is remembered.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len().0 == 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[test]
    fn remembers_by_content_and_computes_once() {
        let remembered = ByContent::new(1 << 20, 16);
        let computed = AtomicUsize::new(0);
        let count = |content: &[u8]| {
            computed.fetch_add(1, Ordering::Relaxed);
            content.len()
        };
        assert_eq!(remembered.get_or_compute(b"hello", count), 5);
        assert_eq!(remembered.get_or_compute(b"hello", count), 5);
        assert_eq!(remembered.get_or_compute(b"hello".as_ref(), count), 5);
        assert_eq!(computed.load(Ordering::Relaxed), 1);
        assert_eq!(remembered.get_or_compute(b"world", count), 5);
        assert_eq!(computed.load(Ordering::Relaxed), 2);
        assert_eq!(remembered.len(), (2, 10));
    }

    #[test]
    fn a_candidate_that_differs_is_no_hit() {
        let remembered = ByContent::new(1 << 20, 16);
        let key = Key::of(b"abc");
        // Inserted under the key of other content, as a collision would.
        remembered.insert(key, Bytes::from_static(b"xyz"), 1);
        assert_eq!(remembered.get(b"abc"), Err(key));
        assert_eq!(remembered.get(b"xyz"), Err(Key::of(b"xyz")));
    }

    #[test]
    fn the_oldest_go_first_by_entries_and_by_bytes() {
        let remembered = ByContent::new(100, 3);
        for content in [b"a", b"b", b"c", b"d"] {
            remembered.get_or_compute(content, |_| ());
        }
        assert_eq!(remembered.len(), (3, 3));
        assert!(remembered.get(b"a").is_err());
        remembered.get(b"b").unwrap();

        let by_bytes = ByContent::new(100, 1000);
        by_bytes.get_or_compute(&[0; 20], |_| ());
        by_bytes.get_or_compute(&[1; 20], |_| ());
        by_bytes.get_or_compute(&[2; 20], |_| ());
        assert_eq!(by_bytes.len(), (3, 60));
        by_bytes.get_or_compute(&[3; 25], |_| ());
        by_bytes.get_or_compute(&[4; 25], |_| ());
        assert_eq!(by_bytes.len(), (4, 90));
        assert!(by_bytes.get(&[0; 20]).is_err());
        by_bytes.get(&[1; 20]).unwrap();
        // Too large to keep, and never by_bytes.
        assert!(!by_bytes.keeps(30));
        by_bytes.get_or_compute(&[5; 30], |_| ());
        assert_eq!(by_bytes.len(), (4, 90));
        assert!(remembered.get(&[5; 30]).is_err());
    }

    #[test]
    fn the_same_content_again_keeps_one_entry() {
        let remembered = ByContent::new(1 << 20, 16);
        let key = Key::of(b"abc");
        remembered.insert(key, Bytes::from_static(b"abc"), 1);
        remembered.insert(key, Bytes::from_static(b"abc"), 2);
        assert_eq!(remembered.get(b"abc"), Ok(2));
        assert_eq!(remembered.len(), (1, 3));
    }

    #[test]
    fn shared_buffer_and_get_keyed_return_the_fingerprint_once() {
        let remembered = ByContent::new(1 << 20, 16);
        let shared = Bytes::from(vec![42_u8; 4096]);
        let Err(key) = remembered.get_keyed(&shared) else {
            panic!("cold lookup should return key");
        };
        assert_eq!(key, Key::of(&shared));
        remembered.insert(key, shared.clone(), "cached");
        assert_eq!(remembered.get_keyed(&shared), Ok((key, "cached")));
    }

    #[test]
    fn remembers_by_digest_and_bounds_entries_without_keeping_bytes() {
        let remembered = ByDigest::new(16);
        let calls = AtomicUsize::new(0);
        for round in 0..2 {
            assert_eq!(
                remembered.get_or_compute(b"alpha", |data| {
                    calls.fetch_add(1, Ordering::Relaxed);
                    data.len()
                }),
                5,
                "round {round}"
            );
        }
        assert_eq!(calls.load(Ordering::Relaxed), 1);

        let mut streamed = DigestBuilder::new();
        streamed.update_framed(b"part1");
        streamed.update_framed(b"part2");
        let key = streamed.finish();
        assert_eq!(remembered.get_or_compute_key(key, || 42), 42);
        assert_eq!(remembered.get_or_compute_key(key, || 99), 42);

        for index in 0..64_u32 {
            let payload = format!("item-{index}");
            remembered.get_or_compute(payload.as_bytes(), <[u8]>::len);
        }
        assert!(remembered.len() <= 16);
    }
}
