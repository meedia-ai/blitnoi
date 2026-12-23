// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! R-1 admission prototype. Run each profile in a fresh process:
//! `cargo run --release -p blitnoi-delta --example session_memory -- shared`
//! `cargo run --release -p blitnoi-delta --example session_memory -- personalized`
//! Add `live` after the profile to retain the replay journal too.
#![expect(
    clippy::unwrap_used,
    clippy::print_stdout,
    reason = "a measurement: a failure is the report, and printing is its purpose"
)]
use blitnoi_delta::{ContentStore, ReplicatedSession, default_limits};
use blitnoi_proto::{
    Delta, Element, ForwardMsg, ForwardMsgMetadata, Markdown, NewSession, delta, element,
    forward_msg,
};
use prost::Message as _;
use std::{sync::Arc, time::Instant};

fn rss() -> u64 {
    std::fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|text| {
            text.lines().find_map(|line| {
                line.strip_prefix("VmRSS:")?
                    .split_whitespace()
                    .next()?
                    .parse::<u64>()
                    .ok()
            })
        })
        .unwrap_or(0)
        .saturating_mul(1024)
}
fn main() {
    let personalized = std::env::args().nth(1).as_deref() == Some("personalized");
    let live = std::env::args().nth(2).as_deref() == Some("live");
    let count = 5000;
    let elements = 20;
    let store = Arc::new(ContentStore::new(1024 * 1024 * 1024, 200_000));
    let initial = rss();
    let begin = Instant::now();
    let mut sessions = Vec::with_capacity(count);
    let mut original_bytes: usize = 0;
    let mut update_bytes: usize = 0;
    for id in 0..count {
        let mut session =
            ReplicatedSession::new(format!("epoch-{id}"), default_limits(), Arc::clone(&store))
                .unwrap();
        for run in 0..2 {
            session
                .ingest(
                    ForwardMsg {
                        metadata: Some(ForwardMsgMetadata {
                            run: Some(blitnoi_proto::RunIdentity {
                                script_run_id: format!("run-{run}"),
                                ..Default::default()
                            }),
                            ..Default::default()
                        }),
                        r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
                        ..Default::default()
                    },
                    0,
                )
                .unwrap();
            for index in 0..elements {
                let body = format!(
                    "{}:{index}:{}",
                    if personalized { id } else { 0 },
                    "x".repeat(4096)
                );
                let message = ForwardMsg {
                    metadata: Some(ForwardMsgMetadata {
                        delta_path: vec![0, index],
                        ..Default::default()
                    }),
                    r#type: Some(forward_msg::Type::Delta(Delta {
                        r#type: Some(delta::Type::NewElement(Element {
                            r#type: Some(element::Type::Markdown(Markdown {
                                body,
                                ..Default::default()
                            })),
                            ..Default::default()
                        })),
                        ..Default::default()
                    })),
                    ..Default::default()
                };
                if run == 1 {
                    original_bytes = original_bytes.saturating_add(message.encoded_len());
                }
                let update = session.ingest(message, 0).unwrap().unwrap();
                if run == 1 {
                    update_bytes = update_bytes.saturating_add(update.encoded_len());
                }
            }
            session
                .ingest(
                    ForwardMsg {
                        r#type: Some(forward_msg::Type::ScriptFinished(
                            forward_msg::ScriptFinishedStatus::FinishedSuccessfully.into(),
                        )),
                        ..Default::default()
                    },
                    0,
                )
                .unwrap();
        }
        if !live {
            session.expire_log(60_000);
        }
        sessions.push(session);
    }
    let logical: usize = sessions.iter().map(ReplicatedSession::logical_bytes).sum();
    println!(
        "{{\"profile\":\"{}\",\"live\":{live},\"sessions\":{count},\"elements_per_session\":{elements},\"elapsed_ms\":{},\"rss_growth_bytes\":{},\"resident_content_bytes\":{},\"logical_state_bytes\":{logical},\"unchanged_legacy_bytes\":{original_bytes},\"unchanged_session_bytes\":{update_bytes}}}",
        if personalized {
            "personalized"
        } else {
            "shared"
        },
        begin.elapsed().as_millis(),
        rss().saturating_sub(initial),
        store.resident_bytes()
    );
}
