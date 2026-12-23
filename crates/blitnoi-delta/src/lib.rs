// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Bounded session replication, independent of the network and Python runtime.
//!
//! Callers supply monotonic milliseconds, session epochs and client identities.
//! This keeps recovery tests deterministic and permits the same core in WASM.

mod budget;
mod checkpoint;
mod commands;
mod effects;
mod flow;
mod local;
mod media;
mod store;
mod tree;
mod widgets;

pub use blitnoi_proto::blitnoi::session::v1 as wire;
pub use budget::{MemoryBudget, MemoryLease};
pub use checkpoint::{
    Restored, capture_checkpoint, checkpoint, encode_checkpoint, restore_checkpoint,
};
pub use commands::{Admission, Commands, is_event};
pub use effects::Effects;
pub use flow::{Flow, SnapshotTransfer};
pub use local::LocalSession;
pub use media::{media_content_hasher, media_content_id};
pub use store::{Blob, ContentStore};
pub use tree::{ReplicatedSession, SnapshotLease, message_has_effect};

/// Failures are bounded machine-readable codes, safe to send without data.
#[expect(
    clippy::error_impl_error,
    reason = "the crate's one error type, the name its callers use"
)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    OwnershipLost,
    RecoveryFailed,
    ResourceExhausted,
    InvalidPath,
    InvalidMessage,
    WrongEpoch,
    StaleConnection,
    InvalidAck,
    SequenceGap,
    ConflictingCommand,
    UnknownClient,
    RevisionExhausted,
    /// The browser speaks no protocol version the server does.
    UnsupportedVersion,
    /// The browser runs a frontend build the server does not serve.
    IncompatibleBuild,
}

impl Error {
    #[must_use]
    pub const fn code(self) -> &'static str {
        match self {
            Self::OwnershipLost => "ownership_lost",
            Self::RecoveryFailed => "recovery_failed",
            Self::ResourceExhausted => "resource_exhausted",
            Self::InvalidPath => "invalid_path",
            Self::InvalidMessage => "invalid_message",
            Self::WrongEpoch => "wrong_epoch",
            Self::StaleConnection => "stale_connection",
            Self::InvalidAck => "invalid_ack",
            Self::SequenceGap => "sequence_gap",
            Self::ConflictingCommand => "conflicting_command",
            Self::UnknownClient => "unknown_client",
            Self::RevisionExhausted => "revision_exhausted",
            Self::UnsupportedVersion => "unsupported_version",
            Self::IncompatibleBuild => "incompatible_build",
        }
    }
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.code())
    }
}

impl std::error::Error for Error {}

/// `value` as a `usize`: a limit, an index or a count of the wire.
#[expect(
    clippy::as_conversions,
    reason = "a u32 fits the usize of every supported target, and `From` is not const"
)]
pub(crate) const fn to_usize(value: u32) -> usize {
    value as usize
}

/// `value` as a `u64`: a length or a size of the wire.
#[expect(
    clippy::as_conversions,
    reason = "a usize fits the u64 of every supported target, and `From` is not const"
)]
pub(crate) const fn to_u64(value: usize) -> u64 {
    value as u64
}

/// Conservative finite limits for the opt-in protocol. Benchmark reports must
/// accompany changes; these values do not assert a measured latency target.
#[must_use]
pub const fn default_limits() -> wire::Limits {
    wire::Limits {
        credit_bytes: 256 * 1024,
        snapshot_bytes: 32 * 1024 * 1024,
        frame_bytes: 64 * 1024,
        ack_delay_ms: 8,
        pending_commands: 128,
        pending_command_bytes: 2 * 1024 * 1024,
        max_nodes: 20_000,
        max_path_depth: 64,
        state_bytes: 32 * 1024 * 1024,
        log_bytes: 2 * 1024 * 1024,
        log_age_ms: 30_000,
        outcome_age_ms: 120_000,
        effect_age_ms: 30_000,
        effect_bytes: 2 * 1024 * 1024,
        pending_effects: 1024,
        inline_bytes: 16 * 1024,
        // Values travel inline unless a server offers to store them apart.
        value_bytes: 0,
    }
}
