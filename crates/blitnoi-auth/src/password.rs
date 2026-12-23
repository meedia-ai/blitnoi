// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Password hashes (`docs/specs/speci_issue_8518.md`, FR-10): Argon2id, as a
//! PHC string with its parameters and a random salt, and bcrypt for the
//! hashes an import brings, which are verified, never made.
//!
//! A hash costs its memory while it is computed, so at most
//! [`Limiter::max`] run at once: a burst of sign-ins costs a known amount.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Condvar, Mutex, PoisonError};
use std::time::{Duration, Instant};

use argon2::password_hash::phc::PasswordHash;
use argon2::password_hash::{PasswordHasher as _, PasswordVerifier as _};
use argon2::{Algorithm, Argon2, Params, Version};

/// The Argon2id parameters hashes are made with; one lane, as OWASP has it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HashParams {
    /// Memory, in KiB.
    pub memory_kib: u32,
    /// Passes.
    pub time: u32,
}

impl Default for HashParams {
    /// OWASP's: 19 MiB, 2 passes.
    fn default() -> Self {
        Self {
            memory_kib: 19 * 1024,
            time: 2,
        }
    }
}

/// What checking a password against a stored hash found.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Verdict {
    /// The password is the one; `rehash` when the hash is bcrypt's, or was
    /// made with other parameters, and is to be remade.
    Match {
        rehash: bool,
    },
    Mismatch,
    /// The stored value is no hash this module reads.
    Invalid,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    /// Too many hashes ran for as long as this one could wait.
    Busy,
    /// Parameters Argon2 refuses.
    Params,
}

fn hasher(params: HashParams) -> Result<Argon2<'static>, Error> {
    #[expect(
        clippy::map_err_ignore,
        reason = "Argon2 refuses parameters for reasons Error::Params already names"
    )]
    let params = Params::new(params.memory_kib, params.time, 1, None).map_err(|_| Error::Params)?;
    Ok(Argon2::new(Algorithm::Argon2id, Version::V0x13, params))
}

/// The Argon2id PHC string of `password`, with a 16-byte random salt.
///
/// # Errors
///
/// [`Error::Params`] when Argon2 refuses `params`.
#[expect(
    clippy::map_err_ignore,
    reason = "hashing fails only on parameters, which Error::Params already names"
)]
pub fn hash(password: &[u8], params: HashParams) -> Result<String, Error> {
    hasher(params)?
        .hash_password(password)
        .map(|hash| hash.to_string())
        .map_err(|_| Error::Params)
}

/// Checks `password` against `stored`, an Argon2id PHC string or a bcrypt
/// hash.
#[must_use]
pub fn verify(password: &[u8], stored: &str, params: HashParams) -> Verdict {
    if stored.starts_with("$2a$") || stored.starts_with("$2b$") || stored.starts_with("$2y$") {
        return match bcrypt::verify(password, stored) {
            Ok(true) => Verdict::Match { rehash: true },
            Ok(false) => Verdict::Mismatch,
            Err(_) => Verdict::Invalid,
        };
    }
    let Ok(parsed) = PasswordHash::new(stored) else {
        return Verdict::Invalid;
    };
    if parsed.algorithm.as_str() != "argon2id" {
        return Verdict::Invalid;
    }
    let Ok(stored_params) = Params::try_from(&parsed) else {
        return Verdict::Invalid;
    };
    match Argon2::default().verify_password(password, &parsed) {
        Ok(()) => Verdict::Match {
            rehash: stored_params.m_cost() != params.memory_kib
                || stored_params.t_cost() != params.time
                || stored_params.p_cost() != 1,
        },
        Err(_) => Verdict::Mismatch,
    }
}

/// How many hashes run at once, and how many wait.
#[derive(Debug)]
pub struct Limiter {
    max: AtomicUsize,
    running: Mutex<usize>,
    freed: Condvar,
    waiting: AtomicUsize,
}

/// A place among the running hashes, given back when dropped.
#[derive(Debug)]
pub struct Permit<'a>(&'a Limiter);

impl Limiter {
    #[must_use]
    pub const fn new(max: usize) -> Self {
        Self {
            max: AtomicUsize::new(max),
            running: Mutex::new(0),
            freed: Condvar::new(),
            waiting: AtomicUsize::new(0),
        }
    }

    /// At most `max` hashes at once, at least one.
    pub fn set_max(&self, max: usize) {
        self.max.store(max.max(1), Ordering::Relaxed);
        self.freed.notify_all();
    }

    /// The hashes that wait for a place.
    pub fn waiting(&self) -> usize {
        self.waiting.load(Ordering::Relaxed)
    }

    /// A place, waited for `wait` at most.
    ///
    /// # Errors
    ///
    /// [`Error::Busy`] when no place frees within `wait`.
    pub fn acquire(&self, wait: Duration) -> Result<Permit<'_>, Error> {
        // A wait too long for the clock has no deadline.
        let deadline = Instant::now().checked_add(wait);
        let mut running = self.running.lock().unwrap_or_else(PoisonError::into_inner);
        self.waiting.fetch_add(1, Ordering::Relaxed);
        while *running >= self.max.load(Ordering::Relaxed) {
            let left = deadline.map_or(wait, |deadline| {
                deadline.saturating_duration_since(Instant::now())
            });
            if left.is_zero() {
                self.waiting.fetch_sub(1, Ordering::Relaxed);
                return Err(Error::Busy);
            }
            running = self
                .freed
                .wait_timeout(running, left)
                .unwrap_or_else(PoisonError::into_inner)
                .0;
        }
        self.waiting.fetch_sub(1, Ordering::Relaxed);
        *running = running.saturating_add(1);
        drop(running);
        Ok(Permit(self))
    }
}

impl Drop for Permit<'_> {
    fn drop(&mut self) {
        let mut running = self
            .0
            .running
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        *running = running.saturating_sub(1);
        drop(running);
        self.0.freed.notify_one();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FAST: HashParams = HashParams {
        memory_kib: 8,
        time: 1,
    };

    #[test]
    fn hashes_are_argon2id_phc_strings_with_their_parameters() {
        let stored = hash(b"correct horse", FAST).unwrap();
        assert!(
            stored.starts_with("$argon2id$v=19$m=8,t=1,p=1$"),
            "{stored}"
        );
        assert_ne!(stored, hash(b"correct horse", FAST).unwrap());
    }

    #[test]
    fn verifies_and_asks_for_a_rehash_when_parameters_changed() {
        let stored = hash(b"correct horse", FAST).unwrap();
        assert_eq!(
            verify(b"correct horse", &stored, FAST),
            Verdict::Match { rehash: false }
        );
        assert_eq!(verify(b"wrong", &stored, FAST), Verdict::Mismatch);
        let other = HashParams {
            memory_kib: 16,
            time: 1,
        };
        assert_eq!(
            verify(b"correct horse", &stored, other),
            Verdict::Match { rehash: true }
        );
    }

    #[test]
    fn verifies_bcrypt_and_always_asks_to_replace_it() {
        // bcrypt.hashpw(b"abc", cost 4), as Streamlit-Authenticator stores.
        let stored = bcrypt::hash_with_result(b"abc", 4).unwrap().to_string();
        assert_eq!(
            verify(b"abc", &stored, FAST),
            Verdict::Match { rehash: true }
        );
        assert_eq!(verify(b"abd", &stored, FAST), Verdict::Mismatch);
    }

    #[test]
    fn refuses_what_is_no_hash() {
        assert_eq!(verify(b"abc", "abc", FAST), Verdict::Invalid);
        assert_eq!(verify(b"abc", "", FAST), Verdict::Invalid);
        assert_eq!(
            verify(
                b"abc",
                "$argon2i$v=19$m=8,t=1,p=1$c2FsdHNhbHQ$aGFzaGhhc2g",
                FAST
            ),
            Verdict::Invalid
        );
    }

    #[test]
    fn a_full_limiter_turns_away_once_the_wait_is_over() {
        let limiter = Limiter::new(1);
        let permit = limiter.acquire(Duration::ZERO).unwrap();
        assert!(matches!(
            limiter.acquire(Duration::from_millis(10)),
            Err(Error::Busy)
        ));
        drop(permit);
        limiter.acquire(Duration::ZERO).unwrap();
        assert_eq!(limiter.waiting(), 0);
    }
}
