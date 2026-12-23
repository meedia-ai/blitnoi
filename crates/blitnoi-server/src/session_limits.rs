// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Administrative limits of the session protocol, set once when a server
//! starts (`docs/specs/session_protocol.md`, S-14, R-10, R-12, R-13).
//!
//! The wire limits are what `Welcome` advertises; a browser may lower its
//! credit, frame and snapshot sizes but never raise them. The process budgets
//! bound interned content, accounted protocol memory and lazy chunk work. All
//! protocol servers of one process share one configuration: the first server
//! sets it, a later one with different values is refused.
use std::collections::HashMap;
use std::io;
use std::sync::OnceLock;

use blitnoi_delta::wire;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ProtocolLimits {
    pub wire: wire::Limits,
    /// Physical bytes of live interned session content, counted once.
    pub content_bytes: usize,
    /// Interned content entries, live or awaiting reclamation.
    pub content_entries: usize,
    /// Conservative reservations for sessions, journals and transport work.
    pub memory_bytes: usize,
    /// Resolved lazy dataframe chunks a session retains for reuse.
    pub chunk_retained_bytes: usize,
    /// Lazy selections resolving at once, over the process.
    pub chunk_workers: usize,
    /// Revisions composed into one live update at most.
    pub update_batch_size: usize,
    /// Wait after an update before a partial batch follows it.
    pub update_batch_delay_ms: u64,
    /// Wait before a batch of keeps alone, which changes nothing the browser
    /// shows, follows an update (S-12).
    pub update_keep_delay_ms: u64,
    /// Silence on a connection with unacknowledged bytes before it is closed.
    pub ack_timeout_secs: u64,
    /// Commands admitted per second on one connection, sustained; bursts of
    /// twice as many are read at once, the rest wait on the socket (S-20).
    pub command_rate_per_sec: u64,
}

impl Default for ProtocolLimits {
    fn default() -> Self {
        // A session's state counts the bodies of its referenced payloads, which
        // the content store shares and HTTP serves: a page may hold as much as
        // Streamlit's default message limit (200 MB) and more. The
        // local Pyodide transport keeps the crate's 32 MiB, since its content
        // stays inline in the browser.
        let mut wire = blitnoi_delta::default_limits();
        wire.state_bytes = 256 * 1024 * 1024;
        Self {
            wire,
            content_bytes: 512 * 1024 * 1024,
            content_entries: 1_000_000,
            memory_bytes: 2 * 1024 * 1024 * 1024,
            chunk_retained_bytes: 16 * 1024 * 1024,
            chunk_workers: 16,
            // Set by measurement (docs/specs/session_protocol.md, R-10): a
            // 1,000-element rerun in 9 frames instead of 21 brings the
            // page within the envelope of Streamlit's transport.
            update_batch_size: 4096,
            update_batch_delay_ms: 8,
            // Keeps renew run identities the browser needs only once a run
            // has lasted 300 ms (it then rebuilds the kept nodes it holds):
            // a batch of keeps alone waits 100 ms, so that a run of a
            // second's worth of kept elements is a few frames, not dozens,
            // and a run that ends within it is one.
            update_keep_delay_ms: 100,
            ack_timeout_secs: 30,
            command_rate_per_sec: 50,
        }
    }
}

/// The option names, as `blitnoi.protocol.<name>`, with the bounds each
/// accepts; the Python side validates with the same table.
pub const OPTIONS: &[(&str, u64, u64)] = &[
    ("creditBytes", 16 * 1024, 64 * 1024 * 1024),
    ("frameBytes", 1024, 64 * 1024 * 1024),
    ("snapshotBytes", 64 * 1024, 1024 * 1024 * 1024),
    ("ackDelayMs", 0, 1000),
    ("pendingCommands", 1, 100_000),
    ("pendingCommandBytes", 64 * 1024, 256 * 1024 * 1024),
    ("maxNodes", 100, 1_000_000),
    ("maxPathDepth", 8, 1024),
    ("stateBytes", 1024 * 1024, 1024 * 1024 * 1024),
    ("logBytes", 0, 1024 * 1024 * 1024),
    ("logAgeMs", 0, 3_600_000),
    ("outcomeAgeMs", 1000, 86_400_000),
    ("effectAgeMs", 0, 3_600_000),
    ("effectBytes", 0, 256 * 1024 * 1024),
    ("pendingEffects", 1, 100_000),
    ("inlineBytes", 0, 16 * 1024 * 1024),
    ("contentBytes", 1024 * 1024, 1 << 40),
    ("contentEntries", 1000, 100_000_000),
    ("memoryBytes", 1024 * 1024, 1 << 40),
    ("chunkRetainedBytes", 1024 * 1024, 1024 * 1024 * 1024),
    ("chunkWorkers", 1, 4096),
    ("updateBatchSize", 1, 4096),
    ("updateBatchDelayMs", 0, 1000),
    ("updateKeepDelayMs", 0, 1000),
    ("ackTimeoutSecs", 1, 3600),
    ("commandRatePerSec", 1, 100_000),
];

fn invalid(message: String) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

impl ProtocolLimits {
    /// The limits named by their option names; an absent option keeps its
    /// default. Values out of bounds or inconsistent with each other are
    /// refused rather than clamped.
    ///
    /// # Errors
    ///
    /// When an option is unknown, out of bounds or inconsistent with the
    /// others.
    pub fn from_options(options: &HashMap<String, u64>) -> io::Result<Self> {
        let mut limits = Self::default();
        #[expect(
            clippy::iter_over_hash_type,
            reason = "each option sets its own limit; only which of several errors is told depends on the order"
        )]
        for (name, value) in options {
            let Some((_, low, high)) = OPTIONS.iter().find(|(known, _, _)| known == name) else {
                return Err(invalid(format!("unknown protocol limit {name}")));
            };
            if value < low || value > high {
                return Err(invalid(format!(
                    "blitnoi.protocol.{name} must be between {low} and {high}, not {value}"
                )));
            }
            let size = |limit: u64| usize::try_from(limit).unwrap_or(usize::MAX);
            let wire = &mut limits.wire;
            match name.as_str() {
                "creditBytes" => wire.credit_bytes = *value,
                "frameBytes" => wire.frame_bytes = u32::try_from(*value).unwrap_or(u32::MAX),
                "snapshotBytes" => wire.snapshot_bytes = *value,
                "ackDelayMs" => wire.ack_delay_ms = u32::try_from(*value).unwrap_or(u32::MAX),
                "pendingCommands" => {
                    wire.pending_commands = u32::try_from(*value).unwrap_or(u32::MAX);
                }
                "pendingCommandBytes" => wire.pending_command_bytes = *value,
                "maxNodes" => wire.max_nodes = u32::try_from(*value).unwrap_or(u32::MAX),
                "maxPathDepth" => wire.max_path_depth = u32::try_from(*value).unwrap_or(u32::MAX),
                "stateBytes" => wire.state_bytes = *value,
                "logBytes" => wire.log_bytes = *value,
                "logAgeMs" => wire.log_age_ms = u32::try_from(*value).unwrap_or(u32::MAX),
                "outcomeAgeMs" => wire.outcome_age_ms = u32::try_from(*value).unwrap_or(u32::MAX),
                "effectAgeMs" => wire.effect_age_ms = u32::try_from(*value).unwrap_or(u32::MAX),
                "effectBytes" => wire.effect_bytes = *value,
                "pendingEffects" => {
                    wire.pending_effects = u32::try_from(*value).unwrap_or(u32::MAX);
                }
                "inlineBytes" => wire.inline_bytes = u32::try_from(*value).unwrap_or(u32::MAX),
                "contentBytes" => limits.content_bytes = size(*value),
                "contentEntries" => limits.content_entries = size(*value),
                "memoryBytes" => limits.memory_bytes = size(*value),
                "chunkRetainedBytes" => limits.chunk_retained_bytes = size(*value),
                "chunkWorkers" => limits.chunk_workers = size(*value),
                "updateBatchSize" => limits.update_batch_size = size(*value),
                "updateBatchDelayMs" => limits.update_batch_delay_ms = *value,
                "updateKeepDelayMs" => limits.update_keep_delay_ms = *value,
                "ackTimeoutSecs" => limits.ack_timeout_secs = *value,
                "commandRatePerSec" => limits.command_rate_per_sec = *value,
                _ => return Err(invalid(format!("unknown protocol limit {name}"))),
            }
        }
        limits.validate()?;
        Ok(limits)
    }

    fn validate(&self) -> io::Result<()> {
        let wire = &self.wire;
        if u64::from(wire.frame_bytes) > wire.credit_bytes {
            return Err(invalid("frameBytes cannot exceed creditBytes".into()));
        }
        if wire.snapshot_bytes < wire.credit_bytes {
            return Err(invalid("snapshotBytes cannot be below creditBytes".into()));
        }
        if wire.inline_bytes > wire.frame_bytes {
            return Err(invalid("inlineBytes cannot exceed frameBytes".into()));
        }
        if wire.log_bytes > wire.state_bytes {
            return Err(invalid("logBytes cannot exceed stateBytes".into()));
        }
        if self.memory_bytes < self.content_bytes {
            return Err(invalid("memoryBytes cannot be below contentBytes".into()));
        }
        if self.chunk_retained_bytes > self.content_bytes {
            return Err(invalid(
                "chunkRetainedBytes cannot exceed contentBytes".into(),
            ));
        }
        Ok(())
    }
}

static CONFIGURED: OnceLock<ProtocolLimits> = OnceLock::new();

/// Sets the process's protocol limits, before any protocol session exists.
///
/// # Errors
///
/// When another configuration is already in force in this process.
pub fn configure_protocol_limits(limits: &ProtocolLimits) -> io::Result<()> {
    limits.validate()?;
    let current = CONFIGURED.get_or_init(|| *limits);
    if current == limits {
        Ok(())
    } else {
        Err(io::Error::other(
            "the session protocol limits of this process are already configured differently",
        ))
    }
}

/// The limits in force: the configured ones, else the defaults.
pub(crate) fn protocol_limits() -> &'static ProtocolLimits {
    CONFIGURED.get_or_init(ProtocolLimits::default)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn options_are_bounded_and_consistent() {
        let defaults = ProtocolLimits::from_options(&HashMap::new()).unwrap();
        assert_eq!(defaults, ProtocolLimits::default());
        assert_eq!(defaults.wire.state_bytes, 256 * 1024 * 1024);
        let mut options = HashMap::new();
        options.insert("creditBytes".to_owned(), 512 * 1024);
        options.insert("chunkWorkers".to_owned(), 4);
        let limits = ProtocolLimits::from_options(&options).unwrap();
        assert_eq!(limits.wire.credit_bytes, 512 * 1024);
        assert_eq!(limits.chunk_workers, 4);
        for (name, value) in [
            ("creditBytes", 1),
            ("chunkWorkers", 0),
            ("unknownLimit", 1),
            ("ackTimeoutSecs", 86_400),
            ("commandRatePerSec", 0),
        ] {
            let mut single = HashMap::new();
            single.insert(name.to_owned(), value);
            assert!(ProtocolLimits::from_options(&single).is_err(), "{name}");
        }
        let mut conflicting = HashMap::new();
        conflicting.insert("frameBytes".to_owned(), 1024 * 1024);
        conflicting.insert("creditBytes".to_owned(), 64 * 1024);
        ProtocolLimits::from_options(&conflicting).unwrap_err();
        conflicting.clear();
        conflicting.insert("memoryBytes".to_owned(), 8 * 1024 * 1024);
        ProtocolLimits::from_options(&conflicting).unwrap_err();
    }

    #[test]
    fn a_process_keeps_one_configuration() {
        let current = *protocol_limits();
        configure_protocol_limits(&current).unwrap();
        let mut other = current;
        other.chunk_workers += 1;
        assert!(configure_protocol_limits(&other).is_err());
    }
}
