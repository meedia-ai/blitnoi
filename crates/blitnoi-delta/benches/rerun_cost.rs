// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The server-side cost of a rerun that keeps a page unchanged (S-8): the
//! element diff with its node copies on `Keep`, the run's cleanup, and the
//! path compaction after a removal. Run with:
//! `cargo bench -p blitnoi-delta --bench rerun_cost`.
#![expect(
    clippy::unwrap_used,
    clippy::indexing_slicing,
    clippy::print_stdout,
    reason = "a benchmark: a failure is the report, and printing is its purpose"
)]
use std::hint::black_box;
use std::sync::Arc;
use std::time::{Duration, Instant};

use blitnoi_delta::{ContentStore, ReplicatedSession, default_limits};
use blitnoi_proto::{
    ArrowData, Dataframe, Delta, Element, ForwardMsg, ForwardMsgMetadata, Markdown, NewSession,
    delta, element, forward_msg,
};

fn new_session(run: &str) -> ForwardMsg {
    ForwardMsg {
        metadata: Some(ForwardMsgMetadata {
            run: Some(blitnoi_proto::RunIdentity {
                script_run_id: run.into(),
                ..Default::default()
            }),
            ..Default::default()
        }),
        r#type: Some(forward_msg::Type::NewSession(NewSession {
            main_script_hash: "main".into(),
            page_script_hash: "page".into(),
            ..Default::default()
        })),
        ..Default::default()
    }
}

fn text(index: u32, body: &str) -> ForwardMsg {
    ForwardMsg {
        metadata: Some(ForwardMsgMetadata {
            delta_path: vec![0, index],
            ..Default::default()
        }),
        r#type: Some(forward_msg::Type::Delta(Delta {
            r#type: Some(delta::Type::NewElement(Element {
                r#type: Some(element::Type::Markdown(Markdown {
                    body: body.into(),
                    ..Default::default()
                })),
                ..Default::default()
            })),
            ..Default::default()
        })),
        ..Default::default()
    }
}

fn finished() -> ForwardMsg {
    ForwardMsg {
        r#type: Some(forward_msg::Type::ScriptFinished(
            forward_msg::ScriptFinishedStatus::FinishedSuccessfully.into(),
        )),
        ..Default::default()
    }
}

fn run(
    tree: &mut ReplicatedSession,
    run: &str,
    elements: u32,
    skip_first: bool,
    now: u64,
) -> usize {
    let mut bytes = tree
        .ingest(new_session(run), now)
        .unwrap()
        .map_or(0, |u| prost::Message::encoded_len(&u));
    let mut position = 0;
    for index in 0..elements {
        if skip_first && index == 0 {
            continue;
        }
        bytes = bytes.saturating_add(
            tree.ingest(text(position, &format!("Static text {index}")), now)
                .unwrap()
                .map_or(0, |u| prost::Message::encoded_len(&u)),
        );
        position = position.saturating_add(1);
    }
    bytes.saturating_add(
        tree.ingest(finished(), now)
            .unwrap()
            .map_or(0, |u| prost::Message::encoded_len(&u)),
    )
}

#[expect(
    clippy::integer_division,
    reason = "the median of an even count takes the upper middle sample"
)]
fn median(mut samples: Vec<Duration>) -> Duration {
    samples.sort();
    samples[samples.len() / 2]
}

fn main() {
    println!(
        "elements | unchanged rerun (median of 50) | per element | wire bytes | rerun removing the first element (compaction) | wire bytes"
    );
    for elements in [200_u32, 1_000, 10_000] {
        let mut limits = default_limits();
        limits.max_nodes = 20_000;
        limits.state_bytes = 256 * 1024 * 1024;
        let store = Arc::new(ContentStore::new(256 * 1024 * 1024, 100_000));
        let mut tree = ReplicatedSession::new("epoch".into(), limits, store).unwrap();
        run(&mut tree, "run-0", elements, false, 0);
        let mut kept = Vec::new();
        let mut kept_bytes = 0;
        for repeat in 1..=50_u64 {
            let start = Instant::now();
            kept_bytes = run(&mut tree, &format!("run-{repeat}"), elements, false, repeat);
            kept.push(start.elapsed());
        }
        let start = Instant::now();
        let compacted_bytes = run(&mut tree, "run-removal", elements, true, 100);
        let compacted = start.elapsed();
        let unchanged = median(kept);
        println!(
            "{elements:>8} | {:>9.3} ms | {:>7.2} µs | {kept_bytes:>8} | {:>9.3} ms | {compacted_bytes:>8}",
            unchanged.as_secs_f64() * 1e3,
            unchanged.as_secs_f64() * 1e6 / f64::from(elements),
            compacted.as_secs_f64() * 1e3,
        );
    }
    tail_replay();
    unchanged_table();
}

/// The replay cost of the journal's last revisions, and their batch.
fn tail_replay() {
    let mut limits = default_limits();
    limits.log_bytes = 64 * 1024 * 1024;
    let mut tree = ReplicatedSession::new(
        "epoch".into(),
        limits,
        Arc::new(ContentStore::new(256 * 1024 * 1024, 100_000)),
    )
    .unwrap();
    run(&mut tree, "first", 10_000, false, 0);
    let mut base = tree.revision();
    base.version = base.version.saturating_sub(2);
    let start = Instant::now();
    for _ in 0..10_000 {
        black_box(tree.replay_cost(black_box(&base)));
        black_box(tree.compose_batch(black_box(&base), tree.revision().version, 1, 65536));
    }
    println!(
        "tail replay cost + one revision: {:.3} µs",
        start.elapsed().as_secs_f64() * 1e6 / 10_000.0
    );
}

/// An unchanged 8 MiB table, sent again: kept, not stored twice.
fn unchanged_table() {
    let mut tree = ReplicatedSession::new(
        "epoch".into(),
        default_limits(),
        Arc::new(ContentStore::new(256 * 1024 * 1024, 100_000)),
    )
    .unwrap();
    tree.ingest(new_session("first"), 0).unwrap();
    let table = || ForwardMsg {
        metadata: Some(ForwardMsgMetadata {
            delta_path: vec![0, 0],
            ..Default::default()
        }),
        r#type: Some(forward_msg::Type::Delta(Delta {
            r#type: Some(delta::Type::NewElement(Element {
                r#type: Some(element::Type::Dataframe(Dataframe {
                    arrow_data: Some(ArrowData {
                        data: vec![7; 8 * 1024 * 1024].into(),
                        styler: None,
                    }),
                    ..Default::default()
                })),
                ..Default::default()
            })),
            ..Default::default()
        })),
        ..Default::default()
    };
    tree.ingest(table(), 0).unwrap();
    let base = tree.revision();
    let mut samples = Vec::new();
    for _ in 0..50 {
        // A fresh incoming allocation, as with a decoded Python message;
        // exclude its allocation from the protocol's own ingest measurement.
        let message = table();
        let start = Instant::now();
        black_box(tree.ingest(message, 0).unwrap());
        samples.push(start.elapsed());
    }
    println!(
        "unchanged 8 MiB table: {:.3} ms; log bytes: {}; replay available: {}",
        median(samples).as_secs_f64() * 1e3,
        tree.log_bytes(),
        tree.replay_cost(&base).is_some()
    );
}
