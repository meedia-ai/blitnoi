// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Run with `cargo bench -p blitnoi-storage --bench runtime_bridge`.
#![expect(
    clippy::unwrap_used,
    clippy::indexing_slicing,
    clippy::print_stdout,
    reason = "a benchmark: a failure is the report, and printing is its output"
)]
use std::hint::black_box;
use std::time::{Duration, Instant};

use blitnoi_storage::{Credentials, Location, Store};
use bytes::Bytes;

fn measure(store: &Store, context: &str) {
    let mut samples = Vec::new();
    for _ in 0..5 {
        let start = Instant::now();
        for _ in 0..1_000 {
            black_box(store.read("value").unwrap());
        }
        samples.push(start.elapsed().checked_div(1_000).unwrap_or_default());
    }
    samples.sort_unstable();
    println!(
        "{context}: {} per read (median of 5 × 1,000)",
        shown(samples[2])
    );
}

/// A Duration shows its unit through Debug only.
fn shown(duration: Duration) -> String {
    format!("{duration:?}")
}

fn main() {
    let location = Location::parse("memory://runtime-bridge-benchmark").unwrap();
    let store = Store::open(&location, &Credentials::default()).unwrap();
    store
        .write("value", Bytes::from_static(b"cached value"), None, false)
        .unwrap();
    measure(&store, "synchronous caller");
    let current_thread = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap();
    current_thread.block_on(async {
        measure(&store, "Tokio current-thread caller");
    });
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .unwrap();
    runtime.block_on(async {
        measure(&store, "Tokio multi-thread caller");
    });
    runtime.block_on(async {
        tokio::task::spawn_blocking(move || measure(&store, "Tokio blocking worker"))
            .await
            .unwrap();
    });
}
