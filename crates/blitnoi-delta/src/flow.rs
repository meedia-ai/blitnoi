// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
use std::collections::VecDeque;

use bytes::Bytes;

use crate::{Error, to_u64, to_usize, wire};

/// Credit for an ordered connection. The continuation base is what was sent,
/// even when acknowledgements lag behind packets already in flight.
#[derive(Debug)]
pub struct Flow {
    epoch: String,
    generation: u64,
    acked: u64,
    sent: u64,
    outstanding: VecDeque<(u64, usize)>,
    bytes: usize,
    budget: usize,
}

impl Flow {
    #[must_use]
    pub fn new(revision: wire::Revision, generation: u64, budget: usize) -> Self {
        Self {
            epoch: revision.epoch,
            generation,
            acked: revision.version,
            sent: revision.version,
            outstanding: VecDeque::new(),
            bytes: 0,
            budget,
        }
    }

    #[must_use]
    pub const fn sent_version(&self) -> u64 {
        self.sent
    }

    #[must_use]
    pub fn sent_revision(&self) -> wire::Revision {
        wire::Revision {
            epoch: self.epoch.clone(),
            version: self.sent,
        }
    }

    /// Begin a new baseline only after the complete snapshot has been staged
    /// and its exact revision acknowledged as applied on this generation.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidAck`] for a revision of another epoch or behind the
    /// one sent.
    #[expect(
        clippy::suspicious_operation_groupings,
        reason = "the epoch and the version are two checks, not one comparison"
    )]
    pub fn snapshot_applied(&mut self, revision: &wire::Revision) -> Result<(), Error> {
        if revision.epoch != self.epoch || revision.version < self.sent {
            return Err(Error::InvalidAck);
        }
        self.sent = revision.version;
        self.acked = revision.version;
        self.outstanding.clear();
        self.bytes = 0;
        Ok(())
    }

    #[must_use]
    pub const fn outstanding_bytes(&self) -> usize {
        self.bytes
    }

    #[must_use]
    pub fn retained_bytes(&self) -> usize {
        self.epoch.capacity().saturating_add(
            self.outstanding
                .capacity()
                .saturating_mul(size_of::<(u64, usize)>()),
        )
    }

    #[must_use]
    pub fn can_send(&self, bytes: usize) -> bool {
        bytes != 0
            && bytes <= self.budget.saturating_sub(self.bytes)
            && self.outstanding.len() < 4096
    }

    /// Count an update as sent, its `bytes` against the credit.
    ///
    /// # Errors
    ///
    /// When the update has no revision or does not follow the last one sent
    /// ([`Error::InvalidMessage`]), is of another epoch ([`Error::WrongEpoch`]),
    /// or exceeds the credit ([`Error::ResourceExhausted`]).
    pub fn sent(&mut self, update: &wire::Update, bytes: usize) -> Result<(), Error> {
        let revision = update.revision.as_ref().ok_or(Error::InvalidMessage)?;
        if revision.epoch != self.epoch {
            return Err(Error::WrongEpoch);
        }
        if update.base_version != self.sent || revision.version <= self.sent {
            return Err(Error::InvalidMessage);
        }
        if !self.can_send(bytes) {
            return Err(Error::ResourceExhausted);
        }
        self.sent = revision.version;
        self.outstanding.push_back((self.sent, bytes));
        self.bytes = self.bytes.saturating_add(bytes);
        Ok(())
    }

    /// Release the credit of the updates up to `revision`.
    ///
    /// # Errors
    ///
    /// [`Error::StaleConnection`] for another generation,
    /// [`Error::WrongEpoch`] for another epoch, and [`Error::InvalidAck`] for
    /// a version that is not one sent and not yet acknowledged.
    pub fn acknowledge(&mut self, generation: u64, revision: &wire::Revision) -> Result<(), Error> {
        if generation != self.generation {
            return Err(Error::StaleConnection);
        }
        if revision.epoch != self.epoch {
            return Err(Error::WrongEpoch);
        }
        // A composed update jumps versions. Only actual commit boundaries may
        // release credit, not a version invented inside that jump.
        if revision.version < self.acked
            || revision.version > self.sent
            || (revision.version != self.acked
                && !self.outstanding.iter().any(|(v, _)| *v == revision.version))
        {
            return Err(Error::InvalidAck);
        }
        while let Some(&(version, bytes)) = self.outstanding.front()
            && version <= revision.version
        {
            self.outstanding.pop_front();
            self.bytes = self.bytes.saturating_sub(bytes);
        }
        self.acked = revision.version;
        Ok(())
    }
}

/// A pinned snapshot's transfer window. Staging ACKs free credit independently
/// of tree commits, so a snapshot larger than the window can make progress.
#[expect(
    clippy::partial_pub_fields,
    reason = "the header is public, the window is the transfer's"
)]
#[derive(Debug)]
pub struct SnapshotTransfer {
    pub begin: wire::SnapshotBegin,
    data: Bytes,
    sent: usize,
    staged: usize,
    boundaries: VecDeque<usize>,
    credit: usize,
    chunk: usize,
}

impl SnapshotTransfer {
    /// # Errors
    ///
    /// [`Error::ResourceExhausted`] for an empty snapshot, one beyond
    /// `limits.snapshot_bytes`, or limits that leave no room for a chunk.
    pub fn new(
        id: u64,
        revision: wire::Revision,
        data: Bytes,
        limits: &wire::Limits,
    ) -> Result<Self, Error> {
        if data.is_empty()
            || to_u64(data.len()) > limits.snapshot_bytes
            || limits.credit_bytes == 0
            || limits.frame_bytes <= 128
        {
            return Err(Error::ResourceExhausted);
        }
        #[expect(
            clippy::map_err_ignore,
            reason = "errors are bounded codes that carry no data"
        )]
        let credit = usize::try_from(limits.credit_bytes).map_err(|_| Error::ResourceExhausted)?;
        // Leave room for envelope/offset varints; never exceed byte credit.
        // frame_bytes is above 128, as checked above.
        let chunk = to_usize(limits.frame_bytes)
            .saturating_sub(128)
            .min(credit.saturating_sub(128));
        if chunk == 0 {
            return Err(Error::ResourceExhausted);
        }
        Ok(Self {
            begin: wire::SnapshotBegin {
                id,
                revision: Some(revision),
                size: to_u64(data.len()),
                hash: blake3::hash(&data).to_hex().to_string(),
            },
            data,
            sent: 0,
            staged: 0,
            boundaries: VecDeque::new(),
            credit,
            chunk,
        })
    }

    pub fn next_chunk(&mut self) -> Option<wire::SnapshotChunk> {
        if self.sent == self.data.len() || self.boundaries.len() >= 4096 {
            return None;
        }
        // What is sent and not yet staged, and 128 bytes a chunk in flight.
        let outstanding = self
            .sent
            .saturating_sub(self.staged)
            .saturating_add(self.boundaries.len().saturating_mul(128));
        let available = self.credit.saturating_sub(outstanding).saturating_sub(128);
        let count = self
            .chunk
            .min(available)
            .min(self.data.len().saturating_sub(self.sent));
        if count == 0 {
            return None;
        }
        let offset = self.sent;
        // count is at most what remains of the data.
        self.sent = self.sent.saturating_add(count);
        self.boundaries.push_back(self.sent);
        Some(wire::SnapshotChunk {
            id: self.begin.id,
            offset: to_u64(offset),
            data: self.data.slice(offset..self.sent),
            last: self.sent == self.data.len(),
        })
    }

    /// Free the credit of the chunks the browser staged.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidAck`] for another snapshot, or a staged size that is
    /// not a chunk boundary sent and not yet acknowledged.
    pub fn acknowledge(&mut self, ack: &wire::SnapshotAck) -> Result<(), Error> {
        #[expect(
            clippy::map_err_ignore,
            reason = "errors are bounded codes that carry no data"
        )]
        let staged = usize::try_from(ack.staged_bytes).map_err(|_| Error::InvalidAck)?;
        if ack.id != self.begin.id
            || staged < self.staged
            || staged > self.sent
            || (staged != self.staged && !self.boundaries.contains(&staged))
        {
            return Err(Error::InvalidAck);
        }
        while self.boundaries.front().is_some_and(|end| *end <= staged) {
            self.boundaries.pop_front();
        }
        self.staged = staged;
        Ok(())
    }

    #[must_use]
    pub const fn staged_bytes(&self) -> usize {
        self.staged
    }

    #[must_use]
    pub const fn complete(&self) -> bool {
        self.staged == self.data.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn revision(version: u64) -> wire::Revision {
        wire::Revision {
            epoch: "epoch".into(),
            version,
        }
    }
    fn update(base_version: u64, version: u64) -> wire::Update {
        wire::Update {
            revision: Some(revision(version)),
            base_version,
            operations: vec![],
        }
    }

    #[test]
    fn lagging_ack_does_not_rewind_the_continuation() {
        let mut flow = Flow::new(revision(10), 2, 100);
        flow.sent(&update(10, 11), 40).unwrap();
        flow.sent(&update(11, 12), 40).unwrap();
        flow.acknowledge(2, &revision(11)).unwrap();
        assert_eq!(flow.sent_version(), 12);
        assert_eq!(flow.sent(&update(11, 15), 50), Err(Error::InvalidMessage));
        flow.sent(&update(12, 15), 50).unwrap();
        assert_eq!(flow.outstanding_bytes(), 90);
        assert_eq!(flow.acknowledge(2, &revision(14)), Err(Error::InvalidAck));
        assert_eq!(
            flow.acknowledge(1, &revision(15)),
            Err(Error::StaleConnection)
        );
        assert_eq!(flow.outstanding_bytes(), 90);
        flow.acknowledge(2, &revision(15)).unwrap();
        flow.acknowledge(2, &revision(15)).unwrap();
        assert_eq!(flow.outstanding_bytes(), 0);
    }

    #[test]
    fn snapshots_larger_than_credit_finish_without_an_applied_ack() {
        let limits = wire::Limits {
            credit_bytes: 1024,
            frame_bytes: 512,
            snapshot_bytes: 8192,
            ..crate::default_limits()
        };
        let mut transfer =
            SnapshotTransfer::new(5, revision(42), Bytes::from(vec![7; 8192]), &limits).unwrap();
        let mut reconstructed = Vec::new();
        while !transfer.complete() {
            let chunk = transfer.next_chunk().expect("credit makes progress");
            assert_eq!(usize::try_from(chunk.offset).unwrap(), reconstructed.len());
            reconstructed.extend_from_slice(&chunk.data);
            transfer
                .acknowledge(&wire::SnapshotAck {
                    id: 5,
                    staged_bytes: to_u64(reconstructed.len()),
                })
                .unwrap();
        }
        assert_eq!(reconstructed, vec![7; 8192]);
        assert!(transfer.next_chunk().is_none());
    }
}
