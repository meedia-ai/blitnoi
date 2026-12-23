// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Compare buffered range requests with continuous reads over loopback S3.
#![allow(
    clippy::unwrap_used,
    clippy::indexing_slicing,
    clippy::print_stdout,
    clippy::as_conversions,
    reason = "a benchmark: a failure is the report, and printing is its output"
)]
#![allow(
    clippy::arithmetic_side_effects,
    clippy::use_debug,
    reason = "a benchmark: its counts, sizes and durations stay far from overflow and it prints durations as Debug shows them"
)]
use std::sync::{
    Arc,
    atomic::{AtomicUsize, Ordering},
};
use std::time::{Duration, Instant};

use axum::{
    Router,
    body::Bytes,
    http::{HeaderMap, StatusCode},
    routing::get,
};
use blitnoi_storage::{Credentials, Location, Store};
use futures_util::StreamExt as _;

fn main() {
    tokio::runtime::Runtime::new().unwrap().block_on(measure());
}

async fn measure() {
    let content = Bytes::from(vec![42; 32 << 20]);
    let requests = Arc::new(AtomicUsize::new(0));
    let app = Router::new().route(
        "/bucket/report",
        get({
            let content = content.clone();
            let requests = Arc::clone(&requests);
            move |headers: HeaderMap| {
                let content = content.clone();
                let requests = Arc::clone(&requests);
                async move {
                    requests.fetch_add(1, Ordering::Relaxed);
                    tokio::time::sleep(Duration::from_millis(20)).await;
                    let range = headers["range"]
                        .to_str()
                        .unwrap()
                        .strip_prefix("bytes=")
                        .unwrap();
                    let (start, end) = range.split_once('-').unwrap();
                    let start: usize = start.parse().unwrap();
                    let end: usize = end.parse().unwrap();
                    (
                        StatusCode::PARTIAL_CONTENT,
                        [(
                            "content-range",
                            format!("bytes {start}-{end}/{}", content.len()),
                        )],
                        content.slice(start..=end),
                    )
                }
            }
        }),
    );
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    let location = Location::parse(&format!(
        "s3://bucket?endpoint=http://{address}&region=us-east-1"
    ))
    .unwrap();
    let store = Store::open(
        &location,
        &Credentials {
            access_key_id: Some("test".into()),
            secret_access_key: Some("test".into()),
            session_token: None,
        },
    )
    .unwrap();
    for streaming in [false, true] {
        let mut samples = Vec::new();
        for _ in 0..5 {
            requests.store(0, Ordering::Relaxed);
            let start = Instant::now();
            let mut received = 0;
            if streaming {
                let mut reader = store
                    .stream_range_async("report", 0, content.len() as u64)
                    .await
                    .unwrap();
                while let Some(bytes) = reader.next().await {
                    let bytes = bytes.unwrap();
                    assert!(
                        bytes.iter().all(|byte| *byte == 42),
                        "the object arrives unchanged"
                    );
                    received += bytes.len();
                }
            } else {
                while received < content.len() {
                    let bytes = store
                        .read_range_async("report", received as u64, 4 << 20)
                        .await
                        .unwrap();
                    assert!(
                        bytes.iter().all(|byte| *byte == 42),
                        "the object arrives unchanged"
                    );
                    received += bytes.len();
                }
            }
            assert_eq!(received, content.len(), "the whole object arrives");
            assert_eq!(
                requests.load(Ordering::Relaxed),
                if streaming { 1 } else { 8 },
                "one request per stream, one per range"
            );
            samples.push(start.elapsed());
        }
        samples.sort();
        println!(
            "{}: {:?}, {} GETs, 32 MiB, 20 ms per request",
            if streaming { "stream" } else { "4 MiB ranges" },
            samples[2],
            requests.load(Ordering::Relaxed)
        );
    }
    server.abort();
}
