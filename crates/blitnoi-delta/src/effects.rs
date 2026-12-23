// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
use crate::{Error, to_u64, to_usize, wire};
use prost::Message as _;
use std::collections::VecDeque;

/// Essential effects retain their payload until handled.
///
/// Ephemeral effects become explicit tombstones at expiry, so the handled
/// cursor has no holes. Sending never releases capacity. Admission fails
/// before an effect is lost.
#[derive(Debug)]
pub struct Effects {
    epoch: String,
    next: u64,
    handled: u64,
    records: VecDeque<wire::EffectRecord>,
    bytes: usize,
    max_bytes: usize,
    max_count: usize,
}

/// What a record weighs in the journal: its encoding and 128 bytes for its
/// slot.
fn record_cost(record: &wire::EffectRecord) -> usize {
    record.encoded_len().saturating_add(128)
}

impl Effects {
    #[must_use]
    pub fn new(limits: &wire::Limits) -> Self {
        Self {
            epoch: String::new(),
            next: 1,
            handled: 0,
            records: VecDeque::new(),
            bytes: 0,
            max_bytes: usize::try_from(limits.effect_bytes).unwrap_or(usize::MAX),
            max_count: to_usize(limits.pending_effects),
        }
    }

    /// # Errors
    ///
    /// [`Error::InvalidMessage`] for an empty or overlong epoch.
    pub fn set_epoch(&mut self, epoch: &str) -> Result<(), Error> {
        if epoch.is_empty() || epoch.len() > 128 {
            return Err(Error::InvalidMessage);
        }
        self.epoch = epoch.into();
        Ok(())
    }

    /// Whether [`Self::append`] would take `operation`.
    ///
    /// # Errors
    ///
    /// [`Error::ResourceExhausted`] for an overlong origin or beyond the
    /// limits, and [`Error::RevisionExhausted`] when the sequence runs out.
    pub fn can_append(&self, operation: &wire::Operation, origin: &str) -> Result<(), Error> {
        let reservation = operation
            .encoded_len()
            .checked_add(origin.len())
            .and_then(|v| v.checked_add(512))
            .ok_or(Error::ResourceExhausted)?;
        if self.next == u64::MAX {
            return Err(Error::RevisionExhausted);
        }
        if origin.len() > 256
            || self.records.len() >= self.max_count
            || reservation > self.max_bytes.saturating_sub(self.bytes)
        {
            return Err(Error::ResourceExhausted);
        }
        Ok(())
    }

    /// Whether `count` effects of `bytes` in all would fit.
    ///
    /// # Errors
    ///
    /// [`Error::ResourceExhausted`] beyond the limits, and
    /// [`Error::RevisionExhausted`] when the sequence would run out.
    pub fn reserve_check(&self, count: usize, bytes: usize) -> Result<(), Error> {
        if count > self.max_count.saturating_sub(self.records.len())
            || bytes > self.max_bytes.saturating_sub(self.bytes)
        {
            return Err(Error::ResourceExhausted);
        }
        if to_u64(count) >= u64::MAX.saturating_sub(self.next) {
            return Err(Error::RevisionExhausted);
        }
        Ok(())
    }

    /// # Errors
    ///
    /// Those of [`Self::can_append`].
    pub fn append(
        &mut self,
        after_version: u64,
        operation: wire::Operation,
        origin: String,
        expires_ms: Option<u64>,
    ) -> Result<wire::Effect, Error> {
        self.can_append(&operation, &origin)?;
        let effect = wire::Effect {
            seq: self.next,
            after_version,
            operation: Some(operation),
            expired: false,
            originating_command: origin,
            source_epoch: self.epoch.clone(),
        };
        self.next = self.next.checked_add(1).ok_or(Error::RevisionExhausted)?;
        let record = wire::EffectRecord {
            effect: Some(effect.clone()),
            expires_ms: expires_ms.unwrap_or(0),
        };
        self.bytes = self.bytes.saturating_add(record_cost(&record));
        self.records.push_back(record);
        Ok(effect)
    }

    /// The connection verifies that this cursor was delivered on its current
    /// generation before calling this method. Tree ACKs cannot substitute it.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidAck`] for a cursor behind the handled one or beyond
    /// the last effect.
    pub fn acknowledge(&mut self, cursor: u64) -> Result<(), Error> {
        if cursor < self.handled || cursor >= self.next {
            return Err(Error::InvalidAck);
        }
        while let Some(record) = self.records.front()
            && record.effect.as_ref().is_some_and(|e| e.seq <= cursor)
        {
            self.bytes = self.bytes.saturating_sub(record_cost(record));
            self.records.pop_front();
        }
        self.handled = cursor;
        Ok(())
    }

    pub fn expire(&mut self, now: u64) {
        for record in &mut self.records {
            if record.expires_ms != 0 && now >= record.expires_ms {
                let old = record_cost(record);
                if let Some(effect) = &mut record.effect {
                    effect.operation = None;
                    effect.expired = true;
                    effect.originating_command.clear();
                }
                record.expires_ms = 0;
                self.bytes = self
                    .bytes
                    .saturating_sub(old)
                    .saturating_add(record_cost(record));
            }
        }
    }

    /// The effects after `after`.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidAck`] for a cursor behind the handled one or beyond
    /// the last effect.
    pub fn pending(&self, after: u64) -> Result<Vec<wire::Effect>, Error> {
        if after < self.handled || after >= self.next {
            return Err(Error::InvalidAck);
        }
        Ok(self
            .records
            .iter()
            .filter_map(|r| r.effect.as_ref())
            .filter(|e| e.seq > after)
            .cloned()
            .collect())
    }

    /// The effects not handled yet: [`Self::pending`] after the handled
    /// cursor, which is always valid.
    #[must_use]
    pub fn unhandled(&self) -> Vec<wire::Effect> {
        self.records
            .iter()
            .filter_map(|r| r.effect.as_ref())
            .filter(|e| e.seq > self.handled)
            .cloned()
            .collect()
    }

    /// The first effect after `after`, if any: [`Self::pending`]'s first,
    /// without copying the others.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidAck`] for a cursor behind the handled one or beyond
    /// the last effect.
    pub fn next(&self, after: u64) -> Result<Option<&wire::Effect>, Error> {
        if after < self.handled || after >= self.next {
            return Err(Error::InvalidAck);
        }
        Ok(self
            .records
            .iter()
            .filter_map(|r| r.effect.as_ref())
            .find(|e| e.seq > after))
    }

    #[must_use]
    pub const fn handled(&self) -> u64 {
        self.handled
    }
    #[must_use]
    pub const fn retained_bytes(&self) -> usize {
        self.bytes
    }

    #[must_use]
    pub fn checkpoint(&self) -> wire::EffectJournal {
        wire::EffectJournal {
            next_seq: self.next,
            handled: self.handled,
            records: self.records.iter().cloned().collect(),
        }
    }

    /// # Errors
    ///
    /// [`Error::InvalidMessage`] for a journal that is not consistent, and
    /// [`Error::ResourceExhausted`] beyond the limits.
    pub fn restore(journal: wire::EffectJournal, limits: &wire::Limits) -> Result<Self, Error> {
        let mut result = Self::new(limits);
        if journal.next_seq == 0
            || journal.handled >= journal.next_seq
            || journal.records.len() > result.max_count
        {
            return Err(Error::InvalidMessage);
        }
        // Below next_seq, as checked above.
        let mut expected = journal.handled.saturating_add(1);
        for record in journal.records {
            let effect = record.effect.as_ref().ok_or(Error::InvalidMessage)?;
            if effect.seq != expected
                || effect.source_epoch.len() > 128
                || (effect.operation.is_none() && !effect.expired)
            {
                return Err(Error::InvalidMessage);
            }
            expected = expected.checked_add(1).ok_or(Error::RevisionExhausted)?;
            let bytes = record_cost(&record);
            if bytes > result.max_bytes.saturating_sub(result.bytes) {
                return Err(Error::ResourceExhausted);
            }
            result.bytes = result.bytes.saturating_add(bytes);
            result.records.push_back(record);
        }
        if expected != journal.next_seq {
            return Err(Error::InvalidMessage);
        }
        result.next = journal.next_seq;
        result.handled = journal.handled;
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn operation() -> wire::Operation {
        wire::Operation {
            change: Some(wire::operation::Change::Metadata(wire::Metadata {
                kind: 1003,
                data: bytes::Bytes::from(vec![1; 1000]),
                ..Default::default()
            })),
        }
    }
    #[test]
    fn sending_and_expiry_do_not_acknowledge_essential_effects() {
        let limits = wire::Limits {
            pending_effects: 2,
            ..crate::default_limits()
        };
        let mut effects = Effects::new(&limits);
        effects
            .append(10, operation(), String::new(), None)
            .unwrap();
        effects
            .append(11, operation(), String::new(), Some(20))
            .unwrap();
        let bytes = effects.retained_bytes();
        effects.pending(0).unwrap();
        assert_eq!(effects.retained_bytes(), bytes);
        effects.expire(21);
        let pending = effects.pending(0).unwrap();
        assert!(pending[0].operation.is_some());
        assert!(pending[1].expired);
        assert!(pending[1].operation.is_none());
        assert_eq!(
            effects.can_append(&operation(), ""),
            Err(Error::ResourceExhausted)
        );
        effects.acknowledge(1).unwrap();
        effects
            .append(12, operation(), String::new(), None)
            .unwrap();
        effects.acknowledge(3).unwrap();
        assert_eq!(effects.retained_bytes(), 0);
    }
    #[test]
    fn checkpoint_restores_the_handled_boundary_and_rejects_holes() {
        let limits = crate::default_limits();
        let mut effects = Effects::new(&limits);
        effects.append(1, operation(), String::new(), None).unwrap();
        let checkpoint = effects.checkpoint();
        let restored = Effects::restore(checkpoint.clone(), &limits).unwrap();
        assert_eq!(restored.pending(0).unwrap(), effects.pending(0).unwrap());
        let mut invalid = checkpoint;
        invalid.next_seq += 1;
        assert!(matches!(
            Effects::restore(invalid, &limits),
            Err(Error::InvalidMessage)
        ));
    }
}
