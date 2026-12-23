// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Real HTTP downloads of disk-backed media over loopback, with a warm OS cache.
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
use std::net::SocketAddr;
use std::time::Instant;

use axum::{body::Body, routing::get, serve::ListenerExt as _};
use blitnoi_server::{App, Assets, MediaSource, ScriptRun, media_files, router};
use futures_util::stream;
use std::path::PathBuf;
use tokio::io::{AsyncReadExt as _, AsyncSeekExt as _, AsyncWriteExt as _};
use tokio::net::{TcpListener, TcpStream};

const SIZE: usize = 32 << 20;

fn main() {
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(4)
        .enable_all()
        .build()
        .unwrap()
        .block_on(measure());
}

async fn download(address: SocketAddr, baseline: bool) {
    let mut socket = TcpStream::connect(address).await.unwrap();
    let path = if baseline {
        "/baseline"
    } else {
        "/media/disk.bin"
    };
    socket
        .write_all(
            format!("GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                .as_bytes(),
        )
        .await
        .unwrap();
    let mut response = Vec::with_capacity(SIZE + 1024);
    socket.read_to_end(&mut response).await.unwrap();
    let end = response.windows(4).position(|b| b == b"\r\n\r\n").unwrap() + 4;
    assert!(
        response.starts_with(b"HTTP/1.1 200 "),
        "the download succeeds"
    );
    assert_eq!(response.len() - end, SIZE, "the whole file arrives");
    assert!(
        response[end..].iter().all(|byte| *byte == 42),
        "the file arrives unchanged"
    );
}

async fn measure() {
    let path = std::env::temp_dir().join(format!("blitnoi-file-bench-{}.bin", std::process::id()));
    std::fs::write(&path, vec![42; SIZE]).unwrap();
    media_files().add_source(
        "disk",
        MediaSource::File(path.clone()),
        "application/octet-stream",
        None,
        "bench",
        "[0]",
    );
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let app = router(
        Assets::from_files([]),
        App::new("bench.py"),
        |_: ScriptRun| {},
    );
    let app = app.route(
        "/baseline",
        get({
            let path = path.clone();
            move || {
                let path = path.clone();
                async move {
                    let size = tokio::fs::metadata(&path).await.unwrap().len();
                    (
                        [
                            ("content-length", size.to_string()),
                            ("content-type", "application/octet-stream".into()),
                            ("accept-ranges", "bytes".into()),
                        ],
                        buffered_body(path),
                    )
                }
            }
        }),
    );
    let listener = listener.tap_io(|stream| stream.set_nodelay(true).unwrap());
    let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    for clients in [1, 8] {
        let mut samples = [Vec::new(), Vec::new()];
        for batch in 0..9 {
            // Alternate the order so CPU warmup does not favor one path.
            for variant in [batch % 2, 1 - batch % 2] {
                let start = Instant::now();
                for _ in 0..10 {
                    let mut downloads = tokio::task::JoinSet::new();
                    for _ in 0..clients {
                        downloads.spawn(download(address, variant == 0));
                    }
                    while let Some(result) = downloads.join_next().await {
                        result.unwrap();
                    }
                }
                if batch >= 4 {
                    samples[variant].push(start.elapsed() / 10);
                }
            }
        }
        for (variant, variant_samples) in samples.iter_mut().enumerate() {
            variant_samples.sort();
            println!(
                "{}: {clients} clients, 32 MiB each: {:?} median per group",
                if variant == 0 { "buffered" } else { "direct" },
                variant_samples[2]
            );
        }
    }
    server.abort();
    std::fs::remove_file(path).unwrap();
}

// The previous download path, retained for an in-process paired comparison.
fn buffered_body(path: PathBuf) -> Body {
    Body::from_stream(stream::unfold(
        (path, None::<tokio::fs::File>, 0),
        |(path, file, position)| async move {
            if position >= SIZE {
                return None;
            }
            let mut file = if let Some(file) = file {
                file
            } else {
                let mut opened = tokio::fs::File::open(&path).await.unwrap();
                opened.seek(std::io::SeekFrom::Start(0)).await.unwrap();
                opened
            };
            let mut buffer = vec![0; (1 << 20).min(SIZE - position)];
            let read = file.read(&mut buffer).await.unwrap();
            assert_ne!(read, 0, "the file ends after its size");
            buffer.truncate(read);
            Some((
                Ok::<_, std::io::Error>(buffer),
                (path, Some(file), position + read),
            ))
        },
    ))
}
