// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Run with `cargo bench -p blitnoi-server --bench script_threads`.
//! Includes the private pool to measure it without the Python interpreter.
#![allow(
    clippy::unwrap_used,
    clippy::indexing_slicing,
    clippy::print_stdout,
    reason = "a benchmark: a failure is the report, and printing is its output"
)]
#![allow(
    clippy::arithmetic_side_effects,
    clippy::use_debug,
    reason = "a benchmark: its counts, sizes and durations stay far from overflow and it prints durations as Debug shows them"
)]
#[path = "../src/threads.rs"]
#[expect(dead_code, reason = "the benchmark measures the pool alone")]
mod threads;

use std::sync::{Arc, Barrier};
use std::time::{Duration, Instant};

use threads::ScriptThreads;

fn main() {
    let runtime = tokio::runtime::Builder::new_current_thread()
        .build()
        .unwrap();
    runtime.block_on(async {
        let pool = ScriptThreads::default();
        let barrier = Arc::new(Barrier::new(65));
        let mut jobs = Vec::new();
        for _ in 0..64 {
            let barrier = Arc::clone(&barrier);
            jobs.push(pool.run(move || {
                barrier.wait();
            }));
        }
        barrier.wait();
        for job in jobs {
            job.await.unwrap();
        }
        // Let every worker enter its idle wait before taking the counters.
        std::thread::sleep(Duration::from_millis(100));
        let before = idle_switches();
        std::thread::sleep(Duration::from_secs(3));
        let after = idle_switches();
        if let (Some(before), Some(after)) = (before, after) {
            println!(
                "64 idle workers, voluntary context switches in 3 s: {}",
                after - before
            );
        }

        let mut samples = Vec::new();
        for _ in 0..5 {
            let start = Instant::now();
            for _ in 0..1_000 {
                pool.run(|| {}).await.unwrap();
            }
            samples.push(start.elapsed() / 1_000);
        }
        samples.sort_unstable();
        println!(
            "warm dispatch and completion, median of 5 × 1,000: {:?}",
            samples[2]
        );
    });
}

/// Linux exposes each worker's voluntary context switches, including its
/// idle timer wake-ups. Other platforms still measure dispatch latency.
fn idle_switches() -> Option<u64> {
    let mut total = 0;
    for task in std::fs::read_dir("/proc/self/task").ok()? {
        let status = std::fs::read_to_string(task.ok()?.path().join("status")).ok()?;
        if !status.lines().any(|line| line == "Name:\tblitnoi-script") {
            continue;
        }
        let switches = status.lines().find_map(|line| {
            line.strip_prefix("voluntary_ctxt_switches:")?
                .trim()
                .parse::<u64>()
                .ok()
        })?;
        total += switches;
    }
    Some(total)
}
