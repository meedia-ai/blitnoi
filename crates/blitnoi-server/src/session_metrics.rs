// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Counters and gauges of the session protocol for `/_stcore/metrics`
//! (`docs/specs/session_protocol.md`, R-12 and R-15): what each limit refused,
//! what recovery did, what the transport had to do.
use std::collections::BTreeMap;
use std::sync::{LazyLock, Mutex, PoisonError};

use crate::metrics::Stat;

pub(crate) const REFUSALS: &str = "blitnoi_protocol_refusals";
pub(crate) const DATAFRAME_REQUESTS: &str = "blitnoi_protocol_dataframe_requests";
pub(crate) const CHECKPOINTS: &str = "blitnoi_protocol_checkpoints";
pub(crate) const RESTORES: &str = "blitnoi_protocol_restores";
pub(crate) const CONNECTIONS: &str = "blitnoi_protocol_connections";
pub(crate) const COMMANDS: &str = "blitnoi_protocol_commands";
pub(crate) const VALUES: &str = "blitnoi_protocol_values";
const COUNTERS: &[(&str, &str, &str)] = &[
    (
        COMMANDS,
        "event",
        "Session protocol command events: widget_patch (reconstructed), widget_base_stale (rejected), rate_delayed, refused (beyond the pending limits or the memory budget), with_values (widget values sent apart).",
    ),
    (
        VALUES,
        "outcome",
        "Widget values sent apart from their command: stored, and each refusal (value_unavailable, invalid_value, value_integrity, content_unavailable, resource_exhausted).",
    ),
    (
        REFUSALS,
        "reason",
        "Work the session protocol refused at a limit: memory, content, chunk_work, chunk_retention, media_snapshot, hello, snapshot_too_large.",
    ),
    (
        DATAFRAME_REQUESTS,
        "outcome",
        "Lazy dataframe selections by outcome: resolved, reused, and each refusal code.",
    ),
    (
        CHECKPOINTS,
        "outcome",
        "Durable checkpoint publications: stored, released, failed, ownership_lost.",
    ),
    (
        RESTORES,
        "outcome",
        "Durable session restorations: restored, refused, failed.",
    ),
    (
        CONNECTIONS,
        "event",
        "Session protocol connection events: welcomed, rejected, ack_timeout, ping_timeout, snapshot_transfer, takeover.",
    ),
];

static COUNTS: LazyLock<Mutex<BTreeMap<(&'static str, &'static str), u64>>> =
    LazyLock::new(Mutex::default);

/// Counts one event of `family` with the label value `label`.
pub(crate) fn count(family: &'static str, label: &'static str) {
    let mut counts = COUNTS.lock().unwrap_or_else(PoisonError::into_inner);
    let count = counts.entry((family, label)).or_insert(0);
    *count = count.saturating_add(1);
    drop(counts);
}

/// A count as a gauge's value, saturated.
fn gauge(count: usize) -> u64 {
    u64::try_from(count).unwrap_or(u64::MAX)
}

/// The protocol families, for the metrics endpoint.
pub(crate) fn families(wants: &dyn Fn(&str) -> bool) -> Vec<Vec<Stat>> {
    let mut families = Vec::new();
    let limits = crate::session_limits::protocol_limits();
    let (accounted, content) = crate::session_replica::memory_stats();
    let (spool_used, spool_limit) = crate::media::snapshot_budget_stats();
    let gauges: [(&str, u64, &str); 10] = [
        (
            "blitnoi_protocol_accounted_bytes",
            gauge(accounted),
            "Conservative reservations for replicated sessions, journals and transport work; not process RSS.",
        ),
        (
            "blitnoi_protocol_accounted_limit_bytes",
            gauge(limits.memory_bytes),
            "The blitnoi.protocol.memoryBytes budget those reservations draw from.",
        ),
        (
            "blitnoi_protocol_content_bytes",
            gauge(content),
            "Physical bytes of live interned session content, counted once across references.",
        ),
        (
            "blitnoi_protocol_content_limit_bytes",
            gauge(limits.content_bytes),
            "The blitnoi.protocol.contentBytes limit of interned content.",
        ),
        (
            "blitnoi_protocol_content_entries",
            gauge(crate::session_replica::content_entries()),
            "Interned content entries, live or awaiting reclamation.",
        ),
        (
            "blitnoi_protocol_sessions",
            gauge(crate::session_replica::session_count()),
            "Replicated sessions this process holds, connected or parked.",
        ),
        (
            "blitnoi_protocol_media_snapshot_bytes",
            spool_used,
            "Bytes charged for captured media spools, in progress or retained.",
        ),
        (
            "blitnoi_protocol_media_snapshot_limit_bytes",
            spool_limit,
            "The blitnoi.protocol.mediaSnapshotMaxBytes admission limit.",
        ),
        (
            "blitnoi_protocol_media_spool_pending_deletions",
            gauge(crate::media::pending_spool_deletions()),
            "Captured media spool files whose deletion failed and is retried.",
        ),
        (
            "blitnoi_protocol_credit_limit_bytes",
            limits.wire.credit_bytes,
            "The blitnoi.protocol.creditBytes window advertised to browsers.",
        ),
    ];
    for (name, value, help) in gauges {
        if wants(name) {
            families.push(vec![Stat::gauge(name, value, help)]);
        }
    }
    let counts = COUNTS.lock().unwrap_or_else(PoisonError::into_inner);
    for (family, label, help) in COUNTERS {
        if !wants(family) {
            continue;
        }
        let stats: Vec<Stat> = counts
            .iter()
            .filter(|((name, _), _)| name == family)
            .map(|((_, value), count)| {
                Stat::counter(
                    family,
                    *count,
                    vec![((*label).to_owned(), (*value).to_owned())],
                    "",
                    help,
                )
            })
            .collect();
        if !stats.is_empty() {
            families.push(stats);
        }
    }
    drop(counts);
    families
}
