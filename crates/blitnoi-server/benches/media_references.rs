// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Shared media registration, without image hashing, Python or HTTP.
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
use std::sync::Barrier;
use std::time::Instant;

use blitnoi_server::MediaFiles;

const RUNS: u32 = 500;

fn main() {
    println!("workers | median elapsed per rerun (5 batches, 500 reruns/worker, 32 images)");
    for workers in [1, 4, 8] {
        let files = MediaFiles::default();
        let images: Vec<_> = (0..32)
            .map(|index| (format!("{index:056x}"), format!("[0, {index}]")))
            .collect();
        // A page still showing the shared images keeps the cache warm even
        // when every measured session clears its references at once.
        for (id, coordinates) in &images {
            files.add(id, b"image", "image/png", None, "idle", coordinates);
        }
        let mut samples = Vec::new();
        for _ in 0..5 {
            let ready = Barrier::new(workers + 1);
            let done = Barrier::new(workers + 1);
            let elapsed = std::thread::scope(|scope| {
                for worker in 0..workers {
                    let (files, images, ready, done) = (&files, &images, &ready, &done);
                    scope.spawn(move || {
                        let session = format!("session-{worker:032x}");
                        for _ in 0..20 {
                            rerun(files, images, &session);
                        }
                        ready.wait();
                        for _ in 0..RUNS {
                            rerun(files, images, &session);
                        }
                        done.wait();
                    });
                }
                ready.wait();
                let start = Instant::now();
                done.wait();
                start.elapsed()
            });
            samples.push(elapsed / (RUNS * u32::try_from(workers).unwrap()));
        }
        samples.sort_unstable();
        println!("{workers:>7} | {:?}", samples[2]);
        for (id, _) in &images {
            assert!(files.is_shown(id), "the image is shown");
            assert!(files.get(id).is_some(), "the image is served");
        }
    }
}

fn rerun(files: &MediaFiles, images: &[(String, String)], session: &str) {
    files.clear_session_refs(session);
    for (id, coordinates) in images {
        files.add(id, b"image", "image/png", None, session, coordinates);
    }
    files.remove_orphaned_files();
}
