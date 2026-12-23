// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Compression and frame processing without network or browser scheduling.
//! Compile the production modules locally to keep their internals private.
#![allow(
    clippy::unwrap_used,
    clippy::panic,
    clippy::indexing_slicing,
    clippy::print_stdout,
    clippy::as_conversions,
    reason = "a benchmark: a failure is the report, and printing is its output"
)]
#![allow(
    clippy::arithmetic_side_effects,
    clippy::integer_division,
    clippy::use_debug,
    reason = "a benchmark: its counts, sizes and durations stay far from overflow and it prints durations as Debug shows them"
)]
#![allow(
    clippy::wildcard_enum_match_arm,
    reason = "the benchmark fails on any frame it does not expect"
)]
#[expect(
    dead_code,
    unused_imports,
    unreachable_pub,
    reason = "the benchmark uses part of the production module, whose public items the library re-exports"
)]
#[path = "../src/assets.rs"]
mod assets;
#[expect(
    dead_code,
    unused_imports,
    reason = "the benchmark uses part of the production module"
)]
#[path = "../src/ws_deflate.rs"]
mod ws_deflate;

use std::alloc::{GlobalAlloc, Layout, System};
use std::hint::black_box;
use std::io;
use std::pin::Pin;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::task::{Context, Poll, Waker};
use std::time::Instant;

use axum::extract::ws::Message;
use axum::http::{HeaderMap, HeaderValue};
use bytes::Bytes;
use futures_util::{Sink as _, Stream as _};
use tokio::io::{AsyncRead, AsyncWrite, ReadBuf};

struct Tracked;
static ENABLED: AtomicBool = AtomicBool::new(true);
static LIVE: AtomicUsize = AtomicUsize::new(0);
static PEAK: AtomicUsize = AtomicUsize::new(0);
static ALLOCATIONS: AtomicUsize = AtomicUsize::new(0);

fn allocated(size: usize) {
    let live = LIVE.fetch_add(size, Ordering::Relaxed) + size;
    PEAK.fetch_max(live, Ordering::Relaxed);
    ALLOCATIONS.fetch_add(1, Ordering::Relaxed);
}

// SAFETY: allocation operations delegate to System with unchanged arguments.
// Tracking uses only atomics, and its mode stays fixed throughout measurements.
unsafe impl GlobalAlloc for Tracked {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        // SAFETY: the caller supplies a valid allocation layout.
        let pointer = unsafe { System.alloc(layout) };
        if !pointer.is_null() && ENABLED.load(Ordering::Relaxed) {
            allocated(layout.size());
        }
        pointer
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        if ENABLED.load(Ordering::Relaxed) {
            LIVE.fetch_sub(layout.size(), Ordering::Relaxed);
        }
        // SAFETY: the caller supplies the original pointer and layout.
        unsafe { System.dealloc(ptr, layout) };
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        // SAFETY: the caller supplies a live allocation and valid new size.
        let pointer = unsafe { System.realloc(ptr, layout, new_size) };
        if !pointer.is_null() && ENABLED.load(Ordering::Relaxed) {
            LIVE.fetch_sub(layout.size(), Ordering::Relaxed);
            allocated(new_size);
        }
        pointer
    }
}

#[global_allocator]
static ALLOCATOR: Tracked = Tracked;

#[derive(Default)]
struct MemoryIo {
    input: Vec<u8>,
    position: usize,
}

impl AsyncRead for MemoryIo {
    fn poll_read(
        mut self: Pin<&mut Self>,
        _: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<io::Result<()>> {
        let end = (self.position + buf.remaining()).min(self.input.len());
        buf.put_slice(&self.input[self.position..end]);
        self.position = end;
        Poll::Ready(Ok(()))
    }
}

impl AsyncWrite for MemoryIo {
    fn poll_write(
        self: Pin<&mut Self>,
        _: &mut Context<'_>,
        buf: &[u8],
    ) -> Poll<io::Result<usize>> {
        black_box(buf);
        Poll::Ready(Ok(buf.len()))
    }
    fn poll_flush(self: Pin<&mut Self>, _: &mut Context<'_>) -> Poll<io::Result<()>> {
        Poll::Ready(Ok(()))
    }
    fn poll_shutdown(self: Pin<&mut Self>, _: &mut Context<'_>) -> Poll<io::Result<()>> {
        Poll::Ready(Ok(()))
    }
}

fn measure<S, R>(
    name: &str,
    memory: bool,
    mut setup: impl FnMut() -> S,
    mut run: impl FnMut(&mut S) -> R,
    mut validate: impl FnMut(&S, R),
) {
    let mut samples = Vec::new();
    for sample in 0..7 {
        let mut state = setup();
        let live = LIVE.load(Ordering::Relaxed);
        PEAK.store(live, Ordering::Relaxed);
        let allocations = ALLOCATIONS.load(Ordering::Relaxed);
        let started = Instant::now();
        let result = run(&mut state);
        let elapsed = started.elapsed();
        let peak = PEAK.load(Ordering::Relaxed).saturating_sub(live);
        let retained = LIVE.load(Ordering::Relaxed).saturating_sub(live);
        let allocations = ALLOCATIONS.load(Ordering::Relaxed) - allocations;
        validate(&state, result);
        if memory && sample == 6 {
            println!("{name} | {peak} | {retained} | {allocations}");
        } else if !memory && sample >= 2 {
            samples.push(elapsed);
        } else {
            // A warm-up sample, or a memory run's sample before the last.
        }
    }
    if !memory {
        samples.sort_unstable();
        println!("{name} | {:?}", samples[2]);
    }
}

fn send(socket: &mut ws_deflate::DeflateSocket<MemoryIo>, data: Bytes) {
    let mut context = Context::from_waker(Waker::noop());
    let mut socket = Pin::new(socket);
    socket.as_mut().start_send(Message::Binary(data)).unwrap();
    assert!(
        matches!(socket.poll_flush(&mut context), Poll::Ready(Ok(()))),
        "the frame flushes at once"
    );
}

fn compressed(payload: &[u8]) -> Vec<u8> {
    let mut encoder = flate2::Compress::new(flate2::Compression::fast(), false);
    let mut out = Vec::with_capacity(payload.len() * 2 + 128);
    encoder
        .compress_vec(payload, &mut out, flate2::FlushCompress::Sync)
        .unwrap();
    assert_eq!(
        encoder.total_in(),
        payload.len() as u64,
        "the whole payload is compressed"
    );
    assert!(
        out.ends_with(&[0, 0, 0xff, 0xff]),
        "a sync flush ends with an empty block"
    );
    out.truncate(out.len() - 4);
    out
}

#[expect(
    clippy::too_many_lines,
    reason = "one case per line of the report, in the order they print"
)]
fn main() {
    let memory = std::env::args().any(|arg| arg == "--memory");
    ENABLED.store(memory, Ordering::Relaxed);
    println!(
        "case | {}",
        if memory {
            "peak extra heap | retained extra heap | allocations"
        } else {
            "median elapsed (5 samples, 2 warmups)"
        }
    );
    let repeated =
        Bytes::from("function render(){return 'A paragraph in a report';}\n".repeat(16_000));
    let mut state = 0x2545_f491_u32;
    let noise = Bytes::from(
        std::iter::repeat_with(|| {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            state.to_le_bytes()[0]
        })
        .take(repeated.len())
        .collect::<Vec<_>>(),
    );
    let large_noise = Bytes::from(noise.repeat(4));

    let localized = assets::Assets::from_files([(
        "index.html".into(),
        Bytes::from_static(b"<html lang=\"en\"><head></head><body>report</body></html>"),
    )])
    .with_page_langs(assets::PageLangs {
        available: ["en", "fr", "ja", "zh-Hant"].map(str::to_owned).to_vec(),
        default: "en".into(),
        query_param: "lang".into(),
        set_dir: false,
    });
    let index = localized.get("index.html").unwrap();
    for (name, header, expected) in [
        (
            "locale-browser-10000",
            "fr-CA,fr;q=0.9,en-US;q=0.8,en;q=0.7",
            "fr-CA",
        ),
        (
            "locale-ascending-10000",
            "de;q=1,fr;q=0.4,ja;q=0.5,fr-CA;q=0.6,zh-Hant-TW;q=0.8",
            "zh-Hant-TW",
        ),
    ] {
        let page = localized
            .localized_index(index, None, Some(header))
            .unwrap();
        assert!(
            std::str::from_utf8(&page.body())
                .unwrap()
                .contains(&format!("lang=\"{expected}\"")),
            "the page is localized"
        );
        measure(
            name,
            memory,
            || (),
            |()| {
                for _ in 0..10_000 {
                    black_box(localized.localized_index(index, None, Some(black_box(header))));
                }
            },
            |(), ()| {
                assert!(
                    std::sync::Arc::ptr_eq(
                        &page,
                        &localized
                            .localized_index(index, None, Some(header))
                            .unwrap()
                    ),
                    "the localized page is cached"
                );
            },
        );
    }

    let files = assets::Assets::from_files([("cached.js".into(), repeated.clone())]);
    let cached = files.get("cached.js").unwrap();
    cached.compress();
    for encoding in [None, Some("br")] {
        measure(
            if encoding.is_some() {
                "representation-br-10000"
            } else {
                "representation-identity-10000"
            },
            memory,
            || (),
            |()| {
                for _ in 0..10_000 {
                    black_box(cached.representation(black_box(encoding)));
                }
            },
            |(), ()| {},
        );
    }

    let mut inputs = vec![("static-repeated".to_owned(), repeated.clone())];
    // Optional real bundle input, loaded before measuring any operation.
    if let Some(path) =
        std::env::args().find_map(|arg| arg.strip_prefix("--asset=").map(str::to_owned))
    {
        inputs.push((
            "static-bundle".to_owned(),
            Bytes::from(std::fs::read(path).unwrap()),
        ));
    }
    for (name, input) in inputs {
        if std::env::args().any(|arg| arg == "--qualities") {
            for quality in [5, 6, 9] {
                let label = format!("{name}-brotli-q{quality}");
                let mut encoded_bytes = 0;
                let mut encoded_data = Vec::new();
                measure(
                    &label,
                    memory,
                    || (),
                    |()| {
                        let params = brotli::enc::BrotliEncoderParams {
                            quality,
                            lgwin: i32::try_from(
                                usize::BITS
                                    .saturating_sub(input.len().saturating_sub(1).leading_zeros())
                                    .clamp(10, 22),
                            )
                            .unwrap(),
                            size_hint: input.len(),
                            ..Default::default()
                        };
                        let mut out = Vec::with_capacity(input.len() / 3);
                        brotli::BrotliCompress(&mut &*input, &mut out, &params).unwrap();
                        out
                    },
                    |(), encoded| {
                        encoded_bytes = encoded.len();
                        let mut decoded = Vec::new();
                        io::Read::read_to_end(
                            &mut brotli::Decompressor::new(&*encoded, 4096),
                            &mut decoded,
                        )
                        .unwrap();
                        assert_eq!(decoded, input, "the round trip keeps the input");
                        encoded_data = encoded;
                    },
                );
                println!("{label}-encoded-bytes | {encoded_bytes}");
                measure(
                    &format!("{name}-decode-q{quality}"),
                    memory,
                    || (),
                    |()| {
                        let mut decoded = Vec::with_capacity(input.len());
                        io::Read::read_to_end(
                            &mut brotli::Decompressor::new(&*encoded_data, 4096),
                            &mut decoded,
                        )
                        .unwrap();
                        decoded
                    },
                    |(), decoded| assert_eq!(decoded, input, "the round trip keeps the input"),
                );
            }
        }
        measure(
            &name,
            memory,
            || assets::Assets::from_files([("bundle.js".into(), input.clone())]),
            |bundle| bundle.get("bundle.js").unwrap().compress(),
            |bundle, ()| {
                let file = bundle.get("bundle.js").unwrap();
                for encoding in ["br", "gzip"] {
                    let representation = file.representation(Some(encoding));
                    let mut restored = Vec::new();
                    let mut decoder: Box<dyn io::Read + '_> = if encoding == "br" {
                        Box::new(brotli::Decompressor::new(&*representation.body, 4096))
                    } else {
                        Box::new(flate2::read::GzDecoder::new(&*representation.body))
                    };
                    decoder.read_to_end(&mut restored).unwrap();
                    assert_eq!(restored, input, "the round trip keeps the input");
                }
            },
        );
    }

    let mut headers = HeaderMap::new();
    headers.insert("sec-websocket-extensions", HeaderValue::from_static("permessage-deflate; client_max_window_bits; server_max_window_bits=15; client_no_context_takeover"));
    measure(
        "negotiate-10000",
        memory,
        || (),
        |()| {
            for _ in 0..10_000 {
                assert!(
                    black_box(ws_deflate::Deflate::negotiate(black_box(&headers))).is_some(),
                    "the extension is negotiated"
                );
            }
        },
        |(), ()| {},
    );

    measure(
        "ws-idle",
        memory,
        || (),
        |()| ws_deflate::DeflateSocket::new(MemoryIo::default(), 2 << 20, false),
        |(), socket| {
            black_box(socket);
        },
    );
    for (name, payload) in [
        ("ws-send-repeated", repeated.clone()),
        ("ws-send-noise", noise.clone()),
        ("ws-send-large-noise", large_noise.clone()),
    ] {
        measure(
            name,
            memory,
            || {
                let mut socket = ws_deflate::DeflateSocket::new(MemoryIo::default(), 2 << 20, true);
                send(&mut socket, Bytes::from_static(b"warmup"));
                socket
            },
            |socket| send(socket, payload.clone()),
            |socket, ()| {
                black_box(socket);
            },
        );
    }
    measure(
        "ws-send-large-noise-4",
        memory,
        || {
            let mut socket = ws_deflate::DeflateSocket::new(MemoryIo::default(), 8 << 20, true);
            send(&mut socket, Bytes::from_static(b"warmup"));
            socket
        },
        |socket| {
            for _ in 0..4 {
                send(socket, large_noise.clone());
            }
        },
        |socket, ()| {
            black_box(socket);
        },
    );
    for (name, first, expected, encoded) in [
        (
            "ws-receive-binary",
            0x82,
            repeated.clone(),
            repeated.to_vec(),
        ),
        ("ws-receive-text", 0x81, repeated.clone(), repeated.to_vec()),
        (
            "ws-inflate-repeated",
            0xc2,
            repeated.clone(),
            compressed(&repeated),
        ),
        ("ws-inflate-noise", 0xc2, noise.clone(), compressed(&noise)),
        (
            "ws-inflate-small",
            0xc2,
            Bytes::from_static(b"a short widget update from the browser"),
            compressed(b"a short widget update from the browser"),
        ),
    ] {
        let mask = [0x37, 0xfa, 0x21, 0x3d];
        let mut frame = vec![first, 0xff];
        frame.extend_from_slice(&(encoded.len() as u64).to_be_bytes());
        frame.extend_from_slice(&mask);
        frame.extend(encoded.iter().zip(mask.iter().cycle()).map(|(b, k)| b ^ k));
        measure(
            name,
            memory,
            || {
                ws_deflate::DeflateSocket::new(
                    MemoryIo {
                        input: frame.clone(),
                        position: 0,
                    },
                    2 << 20,
                    false,
                )
            },
            |socket| {
                let mut context = Context::from_waker(Waker::noop());
                match Pin::new(socket).poll_next(&mut context) {
                    Poll::Ready(Some(Ok(message))) => message,
                    _ => panic!("expected a complete frame"),
                }
            },
            |_, message| {
                let bytes = match message {
                    Message::Binary(bytes) => bytes,
                    Message::Text(text) => text.into(),
                    _ => panic!("expected data"),
                };
                assert_eq!(bytes, expected, "the frame decodes to its payload");
            },
        );
    }
}
