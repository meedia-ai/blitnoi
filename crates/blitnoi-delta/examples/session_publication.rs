// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Live publication cost, with inputs prepared outside the timed region.
//! `cargo run --release -p blitnoi-delta --example session_publication`.
#![expect(
    clippy::unwrap_used,
    clippy::indexing_slicing,
    clippy::print_stdout,
    reason = "a benchmark reports failures and prints measured samples"
)]
use blitnoi_delta::{ContentStore, ReplicatedSession, default_limits};
use blitnoi_proto::{
    Delta, Element, ForwardMsg, ForwardMsgMetadata, NewSession, Text, delta, element, forward_msg,
};
use std::{sync::Arc, time::Instant};

fn messages(count: u32, run: u32) -> Vec<ForwardMsg> {
    let mut messages = vec![ForwardMsg {
        metadata: Some(ForwardMsgMetadata {
            run: Some(blitnoi_proto::RunIdentity {
                script_run_id: format!("run-{run}"),
                ..Default::default()
            }),
            ..Default::default()
        }),
        r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
        ..Default::default()
    }];
    for index in 0..count {
        messages.push(ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                delta_path: vec![0, index],
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::Delta(Delta {
                r#type: Some(delta::Type::NewElement(Element {
                    r#type: Some(element::Type::Text(Text {
                        body: format!("Static text {index}"),
                        ..Default::default()
                    })),
                    ..Default::default()
                })),
                ..Default::default()
            })),
            ..Default::default()
        });
    }
    messages.push(ForwardMsg {
        r#type: Some(forward_msg::Type::ScriptFinished(
            forward_msg::ScriptFinishedStatus::FinishedSuccessfully.into(),
        )),
        ..Default::default()
    });
    messages
}

#[expect(
    clippy::integer_division,
    reason = "the median of an even count takes the upper middle sample"
)]
fn main() {
    for count in [1_000, 10_000] {
        let mut tree = ReplicatedSession::new(
            "epoch".into(),
            default_limits(),
            Arc::new(ContentStore::new(256 * 1024 * 1024, 100_000)),
        )
        .unwrap();
        let mut samples = Vec::new();
        let mut initial_ms = 0.0;
        for run in 0..=50 {
            let messages = messages(count, run);
            let start = Instant::now();
            for message in messages {
                tree.ingest_live(message, u64::from(run)).unwrap();
                // Admission reads this for each publication as well.
                std::hint::black_box(tree.log_bytes());
            }
            tree.seal();
            let elapsed = start.elapsed().as_secs_f64() * 1000.0;
            if run == 0 {
                initial_ms = elapsed;
            } else {
                samples.push(elapsed);
            }
        }
        samples.sort_by(f64::total_cmp);
        println!(
            "{{\"nodes\":{count},\"initial_ms\":{initial_ms},\"rerun_median_ms\":{},\"journal_bytes\":{}}}",
            samples[samples.len() / 2],
            tree.log_bytes()
        );
    }
}
