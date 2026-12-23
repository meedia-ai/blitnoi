// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Process-wide admission for retained state and temporary protocol work.
use crate::Error;
use std::sync::{
    Arc,
    atomic::{AtomicUsize, Ordering},
};

#[derive(Debug)]
pub struct MemoryBudget {
    limit: usize,
    used: AtomicUsize,
}

impl MemoryBudget {
    #[must_use]
    pub const fn new(limit: usize) -> Self {
        Self {
            limit,
            used: AtomicUsize::new(0),
        }
    }
    #[must_use]
    pub fn used(&self) -> usize {
        self.used.load(Ordering::Acquire)
    }
    #[must_use]
    pub const fn limit(&self) -> usize {
        self.limit
    }
    /// A lease of `bytes` on the budget.
    ///
    /// # Errors
    ///
    /// [`Error::ResourceExhausted`] when they would take it beyond its limit.
    pub fn reserve(self: &Arc<Self>, bytes: usize) -> Result<MemoryLease, Error> {
        let mut lease = MemoryLease {
            budget: Arc::clone(self),
            bytes: 0,
        };
        lease.resize(bytes)?;
        Ok(lease)
    }
}

/// Reserve before allocation. A retained owner or temporary work item releases
/// its accounting automatically, including on cancellation and error paths.
#[derive(Debug)]
pub struct MemoryLease {
    budget: Arc<MemoryBudget>,
    bytes: usize,
}
impl MemoryLease {
    /// Hold `bytes` instead of the bytes held so far.
    ///
    /// # Errors
    ///
    /// [`Error::ResourceExhausted`] when the growth would take the budget
    /// beyond its limit; the lease then keeps what it held.
    pub fn resize(&mut self, bytes: usize) -> Result<(), Error> {
        if let Some(extra) = bytes.checked_sub(self.bytes).filter(|extra| *extra > 0) {
            let grown = self
                .budget
                .used
                .try_update(Ordering::AcqRel, Ordering::Acquire, |used| {
                    used.checked_add(extra)
                        .filter(|next| *next <= self.budget.limit)
                });
            if grown.is_err() {
                return Err(Error::ResourceExhausted);
            }
        } else {
            self.budget
                .used
                .fetch_sub(self.bytes.saturating_sub(bytes), Ordering::AcqRel);
        }
        self.bytes = bytes;
        Ok(())
    }
    #[must_use]
    pub const fn bytes(&self) -> usize {
        self.bytes
    }
}
impl Drop for MemoryLease {
    fn drop(&mut self) {
        self.budget.used.fetch_sub(self.bytes, Ordering::AcqRel);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn global_reservations_are_atomic_and_release_after_rejection() {
        let budget = Arc::new(MemoryBudget::new(100));
        let mut retained = budget.reserve(70).unwrap();
        budget.reserve(31).unwrap_err();
        assert_eq!(budget.used(), 70);
        let temporary = budget.reserve(30).unwrap();
        assert!(retained.resize(71).is_err());
        drop(temporary);
        retained.resize(90).unwrap();
        retained.resize(20).unwrap();
        assert_eq!(budget.used(), 20);
        drop(retained);
        assert_eq!(budget.used(), 0);
    }
    #[test]
    fn concurrent_admission_never_overcommits() {
        let budget = Arc::new(MemoryBudget::new(1024));
        std::thread::scope(|scope| {
            for _ in 0..16 {
                let budget = Arc::clone(&budget);
                scope.spawn(move || {
                    for _ in 0..1000 {
                        if let Ok(lease) = budget.reserve(256) {
                            assert!(budget.used() <= 1024);
                            drop(lease);
                        }
                    }
                });
            }
        });
        assert_eq!(budget.used(), 0);
    }
}
