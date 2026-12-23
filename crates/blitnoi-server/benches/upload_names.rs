// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! End-to-end placement of preloaded, one-byte uploads, including name selection.
//! Run before and after a change with `cargo bench -p blitnoi-server --bench upload_names`.
#![allow(
    clippy::unwrap_used,
    clippy::indexing_slicing,
    clippy::print_stdout,
    reason = "a benchmark: a failure is the report, and printing is its output"
)]
#![allow(
    clippy::arithmetic_side_effects,
    reason = "a benchmark: its counts, sizes and durations stay far from overflow"
)]
use std::time::{Duration, Instant};

use blitnoi_server::{UploadTarget, UploadedFile, UploadedFiles};
use blitnoi_storage::{Credentials, Location, Store};
use bytes::Bytes;

fn main() {
    let location = Location::parse("memory://upload-names-benchmark/in").unwrap();
    let store = Store::open(&location, &Credentials::default()).unwrap();
    for on_disk in [false, true] {
        for duplicate in [false, true] {
            for count in [1, 100, 1000] {
                let mut samples = Vec::new();
                for _ in 0..5 {
                    samples.push(measure(&store, on_disk, duplicate, count));
                }
                samples.sort();
                println!(
                    "{}: {count:4} files, duplicate={duplicate}: {:.3} ms",
                    if on_disk { "disk" } else { "memory" },
                    samples[2].as_secs_f64() * 1000.0,
                );
            }
        }
    }
}

fn measure(store: &Store, on_disk: bool, duplicate: bool, count: usize) -> Duration {
    let files = UploadedFiles::default();
    let inputs: Vec<_> = (0..count)
        .map(|i| {
            let id = format!("file-{i}");
            let name = if duplicate {
                "data.csv".to_owned()
            } else {
                format!("data-{i}.csv")
            };
            files.add(
                "bench",
                UploadedFile {
                    file_id: id.clone(),
                    name: name.clone(),
                    mimetype: "text/csv".to_owned(),
                    data: Bytes::from_static(b"x"),
                    spooled: None,
                },
            );
            (id, [name])
        })
        .collect();
    let mut paths = Vec::with_capacity(count);
    let start = Instant::now();
    for (id, components) in &inputs {
        let path = if on_disk {
            files
                .place("bench", id, "widget", components, None)
                .unwrap()
                .unwrap()
                .path
                .to_str()
                .unwrap()
                .to_owned()
        } else {
            files
                .store(
                    "bench",
                    id,
                    &UploadTarget {
                        store,
                        root: "widget",
                        components,
                        chunk: 8 << 20,
                        concurrent: 2,
                        delete_on_remove: true,
                    },
                )
                .unwrap()
                .unwrap()
                .path
        };
        paths.push(path);
    }
    let elapsed = start.elapsed();
    for (i, path) in paths.iter().enumerate() {
        let expected = if duplicate && i > 0 {
            format!("data ({}).csv", i + 1)
        } else {
            inputs[i].1[0].clone()
        };
        assert!(
            path.ends_with(&format!("/{expected}")),
            "the upload gets its expected name"
        );
        if on_disk {
            assert_eq!(std::fs::read(path).unwrap(), b"x", "the upload is on disk");
        } else {
            assert_eq!(
                store.read(path).unwrap(),
                b"x".as_slice(),
                "the upload is in the store"
            );
        }
    }
    for (id, _) in inputs {
        files.remove("bench", &id);
    }
    files.remove_directory();
    elapsed
}
