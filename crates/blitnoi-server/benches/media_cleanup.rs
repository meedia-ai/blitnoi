// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Run with `cargo bench -p blitnoi-server --bench media_cleanup`.
#![allow(
    clippy::indexing_slicing,
    clippy::print_stdout,
    reason = "a benchmark: a failure is the report, and printing is its output"
)]
#![allow(
    clippy::arithmetic_side_effects,
    clippy::use_debug,
    reason = "a benchmark: its counts, sizes and durations stay far from overflow and it prints durations as Debug shows them"
)]
use std::hint::black_box;
use std::time::{Duration, Instant};

use blitnoi_server::MediaFiles;

fn main() {
    println!("idle sessions | median time per media rerun (5 × 1,000 runs)");
    for sessions in [0, 1_000, 10_000] {
        let files = MediaFiles::default();
        for session in 0..sessions {
            let id = session.to_string();
            files.add(&id, b"image", "image/png", None, &id, "[0, 0]");
        }
        let mut samples = Vec::new();
        for _ in 0..5 {
            let start = Instant::now();
            for _ in 0..1_000 {
                files.clear_session_refs("active");
                files.add("active", b"image", "image/png", None, "active", "[0, 0]");
                files.remove_orphaned_files();
                black_box(&files);
            }
            samples.push(start.elapsed() / 1_000);
        }
        samples.sort_unstable();
        let median: Duration = samples[2];
        println!("{sessions:>13} | {median:?}");
    }
}
