// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Capacity of the session protocol over loopback, without Python or a
//! browser (`docs/specs/session_protocol.md`, section 9, "Capacity" and
//! "Hosting cost"): N concurrent sessions each click in a closed loop; the
//! server's interaction latency, throughput, CPU time per interaction and
//! resident memory are reported per N. Run with:
//! `cargo bench -p blitnoi-server --bench session_capacity`.
#![allow(
    clippy::unwrap_used,
    clippy::panic,
    clippy::indexing_slicing,
    clippy::print_stdout,
    clippy::print_stderr,
    clippy::as_conversions,
    reason = "a benchmark: a failure is the report, and printing is its output"
)]
#![allow(
    clippy::arithmetic_side_effects,
    clippy::use_debug,
    reason = "a benchmark: its counts, sizes and durations stay far from overflow and it prints durations as Debug shows them"
)]
use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::serve::ListenerExt as _;
use blitnoi_proto::blitnoi::session::v1 as wire;
use blitnoi_proto::{ClientState, Element, Markdown, element};
use blitnoi_server::{App, Assets, HttpOptions, ScriptRun, router};
use futures_util::{SinkExt as _, StreamExt as _};
use prost::Message as _;
use tokio::net::TcpListener;
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::tungstenite::client::IntoClientRequest as _;

const ELEMENTS: u32 = 40;
const INTERACTIONS: usize = 30;

fn main() {
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(4)
        .enable_all()
        .build()
        .unwrap()
        .block_on(measure());
}

fn statm() -> (u64, u64) {
    // Resident memory in bytes and CPU time (user + system) in milliseconds.
    let page = 4096;
    let resident = std::fs::read_to_string("/proc/self/statm")
        .ok()
        .and_then(|s| s.split_whitespace().nth(1)?.parse::<u64>().ok())
        .unwrap_or(0)
        * page;
    let cpu = std::fs::read_to_string("/proc/self/stat")
        .ok()
        .and_then(|s| {
            let fields: Vec<&str> = s.rsplit(')').next()?.split_whitespace().collect();
            Some((fields[11].parse::<u64>().ok()? + fields[12].parse::<u64>().ok()?) * 10)
        })
        .unwrap_or(0);
    (resident, cpu)
}

#[expect(
    clippy::cast_precision_loss,
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    reason = "counts and sizes are reported as floats, far below their precision"
)]
async fn measure() {
    eprintln!("capacity bench: starting");
    println!(
        "sessions | p50 | p95 | p99 (ms, click to run finished) | interactions/s | CPU ms/interaction | RSS before → after (MB)"
    );
    for sessions in [1_usize, 10, 50, 200] {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        eprintln!("capacity bench: {sessions} sessions on {address}");
        let app = router(
            Assets::from_files([]),
            App::new("bench.py").with_http_options(HttpOptions::default()),
            move |run: ScriptRun| {
                for index in 0..ELEMENTS {
                    run.add_element(
                        vec![0, index],
                        Element {
                            r#type: Some(element::Type::Markdown(Markdown {
                                body: format!("Paragraph {index} of a report."),
                                ..Default::default()
                            })),
                            ..Default::default()
                        },
                    );
                }
            },
        );
        let listener = listener.tap_io(|stream| stream.set_nodelay(true).unwrap());
        let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
        let (rss_before, cpu_before) = statm();
        let barrier = Arc::new(tokio::sync::Barrier::new(sessions));
        let mut tasks = Vec::new();
        for index in 0..sessions {
            tasks.push(tokio::spawn(session(address, index, Arc::clone(&barrier))));
        }
        let mut latencies = Vec::new();
        let (mut first, mut last) = (None::<Instant>, None::<Instant>);
        for task in tasks {
            let (of_session, started, ended) = task.await.unwrap();
            latencies.extend(of_session);
            first = Some(first.map_or(started, |f| f.min(started)));
            last = Some(last.map_or(ended, |l| l.max(ended)));
        }
        let elapsed = last.unwrap().duration_since(first.unwrap());
        let (rss_after, cpu_after) = statm();
        latencies.sort_unstable();
        let quantile = |q: f64| latencies[((latencies.len() - 1) as f64 * q) as usize];
        let count = latencies.len() as f64;
        println!(
            "{sessions:>8} | {:>6.2} | {:>6.2} | {:>6.2} | {:>8.0} | {:>6.2} | {:.0} → {:.0}",
            quantile(0.5).as_secs_f64() * 1e3,
            quantile(0.95).as_secs_f64() * 1e3,
            quantile(0.99).as_secs_f64() * 1e3,
            count / elapsed.as_secs_f64(),
            (cpu_after - cpu_before) as f64 / count,
            rss_before as f64 / 1e6,
            rss_after as f64 / 1e6,
        );
        server.abort();
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
}

/// One browser's worth of protocol: Hello, acknowledging every update, and
/// `INTERACTIONS` rerun commands each waiting for its run to finish.
/// Returns each interaction's latency and when the first command was sent
/// and the last run finished, so that throughput counts interactions alone.
#[expect(
    clippy::too_many_lines,
    reason = "the steps of a session, in the order they are taken"
)]
async fn session(
    address: std::net::SocketAddr,
    index: usize,
    barrier: Arc<tokio::sync::Barrier>,
) -> (Vec<Duration>, Instant, Instant) {
    // Connections two milliseconds apart: two hundred at once overflow the
    // listener's backlog, and a dropped SYN waits a second to be sent again,
    // which would be the measurement's wall time, not the server's.
    tokio::time::sleep(Duration::from_millis(2 * index as u64)).await;
    let mut request = format!("ws://{address}/_blitnoi/session")
        .into_client_request()
        .unwrap();
    request.headers_mut().insert(
        "Sec-WebSocket-Protocol",
        "blitnoi.session.v1, streamlit".parse().unwrap(),
    );
    // No Nagle on the client either: a browser's WebSocket does not delay
    // its small frames, and a delayed ACK would add 40 ms to every command.
    let stream = tokio::net::TcpStream::connect(address).await.unwrap();
    stream.set_nodelay(true).unwrap();
    let (mut socket, _) = tokio_tungstenite::client_async(request, stream)
        .await
        .unwrap();
    if std::env::var_os("CAPACITY_TRACE").is_some() {
        eprintln!("session {index}: connected");
    }
    let limits = wire::Limits {
        credit_bytes: 256 * 1024,
        frame_bytes: 64 * 1024,
        snapshot_bytes: 32 * 1024 * 1024,
        ack_delay_ms: 8,
        pending_commands: 128,
        pending_command_bytes: 2 * 1024 * 1024,
        ..Default::default()
    };
    let hello = wire::ClientFrame {
        connection_generation: 0,
        message: Some(wire::client_frame::Message::Hello(wire::Hello {
            versions: vec![1],
            capabilities: vec![
                "byte_credit".into(),
                "snapshot_staging".into(),
                "http_content".into(),
            ],
            tab_id: format!("tab-{index}"),
            limits: Some(limits),
            ..Default::default()
        })),
    };
    socket
        .send(Message::Binary(hello.encode_to_vec().into()))
        .await
        .unwrap();
    let mut generation = 0;
    let mut client = String::new();
    let mut effect = 0;
    let mut outcome = 0;
    let mut latencies = Vec::new();
    let mut seq = 0_u64;
    let mut pending: Option<Instant> = None;
    let mut first_command: Option<Instant> = None;
    // The initial run finishes before the first click; then each click waits
    // for its run's end.
    let mut finished_runs: u32 = 0;
    loop {
        let Some(Ok(Message::Binary(bytes))) = socket.next().await else {
            panic!("socket closed");
        };
        let frame = wire::ServerFrame::decode(bytes).unwrap();
        if std::env::var_os("CAPACITY_TRACE").is_some() {
            eprintln!(
                "session {index}: {:?}",
                frame
                    .message
                    .as_ref()
                    .map(|m| format!("{m:?}").chars().take(160).collect::<String>())
            );
        }
        match frame.message {
            Some(wire::server_frame::Message::Welcome(welcome)) => {
                generation = welcome.connection_generation;
                client = welcome.client_instance_id;
                // The browser asks for the first run after Welcome; its time
                // is not an interaction's.
                seq += 1;
                let command = wire::ClientFrame {
                    connection_generation: generation,
                    message: Some(wire::client_frame::Message::Command(wire::Command {
                        client_instance_id: client.clone(),
                        seq,
                        request: Some(wire::command::Request::Rerun(ClientState::default())),
                        ..Default::default()
                    })),
                };
                socket
                    .send(Message::Binary(command.encode_to_vec().into()))
                    .await
                    .unwrap();
            }
            Some(wire::server_frame::Message::Update(update)) => {
                let finished = update
                    .operations
                    .iter()
                    .any(|op| matches!(op.change, Some(wire::operation::Change::RunFinished(_))));
                let ack = wire::ClientFrame {
                    connection_generation: generation,
                    message: Some(wire::client_frame::Message::Ack(wire::Ack {
                        applied: update.revision.clone(),
                        handled_effect: effect,
                        handled_outcome: outcome,
                    })),
                };
                socket
                    .send(Message::Binary(ack.encode_to_vec().into()))
                    .await
                    .unwrap();
                if finished {
                    finished_runs += 1;
                    if let Some(started) = pending.take() {
                        latencies.push(started.elapsed());
                    }
                    if latencies.len() == INTERACTIONS {
                        break;
                    }
                    // Every session has its page before any interaction is
                    // measured: the interactions then overlap, as a load does.
                    if finished_runs == 1 {
                        barrier.wait().await;
                    }
                    seq += 1;
                    pending = Some(Instant::now());
                    first_command.get_or_insert_with(Instant::now);
                    let command = wire::ClientFrame {
                        connection_generation: generation,
                        message: Some(wire::client_frame::Message::Command(wire::Command {
                            client_instance_id: client.clone(),
                            seq,
                            request: Some(wire::command::Request::Rerun(ClientState::default())),
                            ..Default::default()
                        })),
                    };
                    socket
                        .send(Message::Binary(command.encode_to_vec().into()))
                        .await
                        .unwrap();
                }
            }
            Some(wire::server_frame::Message::Effect(e)) => effect = e.seq,
            Some(wire::server_frame::Message::Outcome(o)) => outcome = o.delivery_seq,
            Some(wire::server_frame::Message::Error(error)) => panic!("{error:?}"),
            _ => {}
        }
    }
    let _: u32 = finished_runs;
    // The measurement is over; a failed close changes nothing.
    drop(socket.close(None).await);
    (
        latencies,
        first_command.unwrap_or_else(Instant::now),
        Instant::now(),
    )
}
