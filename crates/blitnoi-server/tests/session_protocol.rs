// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Session protocol over real sockets: command identity, reconnect and content
//! authorization are checked independently of the browser implementation.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    clippy::as_conversions,
    clippy::string_slice,
    reason = "a test: a failure is the report"
)]
#![allow(
    clippy::wildcard_enum_match_arm,
    reason = "a test fails on any message it does not expect"
)]
use blitnoi_delta::wire;
use blitnoi_proto::{ClientState, Element, Markdown, element};
use blitnoi_server::{App, Assets, ScriptRun, router};
use bytes::Bytes;
use futures_util::{SinkExt as _, StreamExt as _};
use prost::Message as _;
use std::{
    fmt::Write as _,
    net::SocketAddr,
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::Duration,
};
use tokio::{
    io::{AsyncReadExt as _, AsyncWriteExt as _},
    net::{TcpListener, TcpStream},
};
use tokio_tungstenite::{
    MaybeTlsStream, WebSocketStream, connect_async,
    tungstenite::{Message, client::IntoClientRequest as _, http::HeaderValue},
};

type Socket = WebSocketStream<MaybeTlsStream<TcpStream>>;

struct LazyRunner {
    runs: Arc<AtomicUsize>,
    loads: Arc<AtomicUsize>,
    gate: Option<Arc<AtomicBool>>,
}
impl blitnoi_server::ScriptRunner for LazyRunner {
    fn run(&self, run: ScriptRun) {
        let revision = self.runs.fetch_add(1, Ordering::SeqCst).saturating_add(1);
        run.add_element(
            vec![0, 0],
            Element {
                r#type: Some(element::Type::Dataframe(blitnoi_proto::Dataframe {
                    lazy_data: Some(blitnoi_proto::LazyDataframe {
                        source_id: format!("dataset-{revision}"),
                        row_count: Some(3000),
                        page_size: 1000,
                        ..Default::default()
                    }),
                    ..Default::default()
                })),
                ..Default::default()
            },
        );
    }
    fn load_dataframe_chunk_revision(
        &self,
        _: &str,
        _: &str,
        offset: u64,
        _: u32,
        _: Option<(String, bool)>,
        columns: Vec<String>,
    ) -> Result<(Vec<u8>, u64), String> {
        if columns.iter().any(|c| c == "absent") {
            return Err("invalid_selection".into());
        }
        self.loads.fetch_add(1, Ordering::SeqCst);
        while self
            .gate
            .as_ref()
            .is_some_and(|gate| !gate.load(Ordering::SeqCst))
        {
            std::thread::sleep(Duration::from_millis(2));
        }
        Ok((b"immutable-arrow".to_vec(), offset))
    }
}

async fn lazy_page(
    socket: &mut Socket,
    welcome: &wire::Welcome,
    seq: u64,
    mut revision: wire::Revision,
) -> (wire::Revision, wire::Node, u64) {
    send(
        socket,
        welcome.connection_generation,
        wire::client_frame::Message::Command(command(welcome, seq)),
    )
    .await;
    let mut outcome = welcome.handled_outcome;
    let mut node = None;
    let mut done = false;
    loop {
        match receive(socket).await.message.unwrap() {
            wire::server_frame::Message::Update(update) => {
                revision = update.revision.unwrap();
                for operation in update.operations {
                    if let Some(
                        wire::operation::Change::Insert(value)
                        | wire::operation::Change::Replace(value),
                    ) = operation.change
                    {
                        node = Some(value);
                    }
                }
            }
            wire::server_frame::Message::Outcome(value) => {
                outcome = value.delivery_seq;
                done = value.seq == seq
                    && value.status == i32::from(wire::command_outcome::Status::Completed);
            }
            other => panic!("unexpected {other:?}"),
        }
        send(
            socket,
            welcome.connection_generation,
            wire::client_frame::Message::Ack(wire::Ack {
                applied: Some(revision.clone()),
                handled_outcome: outcome,
                handled_effect: welcome.handled_effect,
            }),
        )
        .await;
        if done && let Some(node) = node.take() {
            return (revision, node, outcome);
        }
    }
}

async fn resolve_chunk(
    address: SocketAddr,
    welcome: Option<&wire::Welcome>,
    scope: &str,
    node: &wire::Node,
    source: &str,
) -> String {
    resolve_projection(address, welcome, scope, node, source, &[]).await
}

async fn resolve_projection(
    address: SocketAddr,
    welcome: Option<&wire::Welcome>,
    scope: &str,
    node: &wire::Node,
    source: &str,
    columns: &[&str],
) -> String {
    let body = blitnoi_proto::DataframeChunkRequestPayload {
        source_id: source.into(),
        offset: 1000,
        limit: 1000,
        blitnoi_columns: columns.iter().map(|c| (*c).to_owned()).collect(),
        ..Default::default()
    }
    .encode_to_vec();
    let mut request = format!(
        "POST /_blitnoi/blob/{scope}/dataframe HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\nContent-Type: application/x-protobuf\r\nContent-Length: {}\r\nX-Blitnoi-Node: {}\r\nX-Blitnoi-Generation: {}\r\n",
        body.len(),
        node.key,
        node.generation
    );
    if let Some(welcome) = welcome {
        write!(
            request,
            "X-Blitnoi-Session: {}\r\nX-Blitnoi-Ticket: {}\r\nX-Blitnoi-Tab: tab-test\r\n",
            welcome.session_id, welcome.ticket
        )
        .unwrap();
    }
    request.push_str("\r\n");
    let mut socket = TcpStream::connect(address).await.unwrap();
    socket.write_all(request.as_bytes()).await.unwrap();
    socket.write_all(&body).await.unwrap();
    let mut response = Vec::new();
    socket.read_to_end(&mut response).await.unwrap();
    String::from_utf8_lossy(&response).into_owned()
}

#[tokio::test]
#[expect(
    clippy::too_many_lines,
    reason = "one request per case, each on the state the one before left"
)]
async fn lazy_chunks_are_authorized_revision_bound_and_immutable() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let loads = Arc::new(AtomicUsize::new(0));
    let app = router(
        Assets::from_files([("index.html".into(), Bytes::from_static(b"<html/>"))]),
        App::new("app.py").with_http_options(blitnoi_server::HttpOptions::default()),
        LazyRunner {
            runs: Arc::new(AtomicUsize::new(0)),
            loads: Arc::clone(&loads),
            gate: None,
        },
    );
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    let (mut socket, welcome) = connect(address, None, None).await;
    assert!(welcome.capabilities.iter().any(|c| c == "http_dataframes"));
    let (revision, node, handled_outcome) =
        lazy_page(&mut socket, &welcome, 1, welcome.current.clone().unwrap()).await;
    let scope = &revision.epoch;
    assert!(
        resolve_chunk(address, None, scope, &node, "dataset-1")
            .await
            .starts_with("HTTP/1.1 404")
    );
    let mut forged = welcome.clone();
    forged.ticket = "forged".into();
    assert!(
        resolve_chunk(address, Some(&forged), scope, &node, "dataset-1")
            .await
            .starts_with("HTTP/1.1 404")
    );
    assert!(
        resolve_chunk(address, Some(&welcome), scope, &node, "dataset-2")
            .await
            .starts_with("HTTP/1.1 409")
    );
    assert_eq!(loads.load(Ordering::SeqCst), 0);
    // Projections are validated before any source work: repeated names are
    // refused here, unknown names by the runner, each with its own outcome.
    let response = resolve_projection(
        address,
        Some(&welcome),
        scope,
        &node,
        "dataset-1",
        &["n", "n"],
    )
    .await;
    assert!(response.starts_with("HTTP/1.1 400"), "{response}");
    assert!(response.ends_with("invalid_selection"), "{response}");
    assert_eq!(loads.load(Ordering::SeqCst), 0);
    let absent = resolve_projection(
        address,
        Some(&welcome),
        scope,
        &node,
        "dataset-1",
        &["absent"],
    )
    .await;
    assert!(absent.starts_with("HTTP/1.1 400"), "{absent}");
    assert!(absent.ends_with("invalid_selection"), "{absent}");
    assert_eq!(loads.load(Ordering::SeqCst), 0);
    let projected =
        resolve_projection(address, Some(&welcome), scope, &node, "dataset-1", &["n"]).await;
    assert!(projected.starts_with("HTTP/1.1 200"), "{projected}");
    assert_eq!(loads.load(Ordering::SeqCst), 1);
    let chunk = resolve_chunk(address, Some(&welcome), scope, &node, "dataset-1").await;
    assert!(chunk.starts_with("HTTP/1.1 200"), "{chunk}");
    let reference: serde_json::Value =
        serde_json::from_str(chunk.split_once("\r\n\r\n").unwrap().1).unwrap();
    let hash = reference["hash"].as_str().unwrap();
    assert!(
        resolve_chunk(address, Some(&welcome), scope, &node, "dataset-1")
            .await
            .starts_with("HTTP/1.1 200")
    );
    assert_eq!(
        loads.load(Ordering::SeqCst),
        2,
        "immutable selections reuse content"
    );
    assert!(
        http(address, hash, scope, None, true)
            .await
            .starts_with("HTTP/1.1 404")
    );
    assert!(
        http(address, hash, scope, Some(&welcome), true)
            .await
            .starts_with("HTTP/1.1 304")
    );
    let content = http(address, hash, scope, Some(&welcome), false).await;
    assert!(content.contains("immutable-arrow"));
    assert!(content.contains("private, no-cache"));
    let mut resumed = welcome.clone();
    resumed.handled_outcome = handled_outcome;
    let (next, _, _) = lazy_page(&mut socket, &resumed, 2, revision.clone()).await;
    assert!(next.version > revision.version);
    assert!(
        resolve_chunk(address, Some(&welcome), scope, &node, "dataset-1")
            .await
            .starts_with("HTTP/1.1 409")
    );
    assert!(
        http(address, hash, scope, Some(&welcome), true)
            .await
            .starts_with("HTTP/1.1 404")
    );
    assert_eq!(loads.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn lazy_work_is_bounded_and_superseded_results_are_not_published() {
    struct Release(Arc<AtomicBool>);
    impl Drop for Release {
        fn drop(&mut self) {
            self.0.store(true, Ordering::SeqCst);
        }
    }
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let loads = Arc::new(AtomicUsize::new(0));
    let gate = Arc::new(AtomicBool::new(false));
    let _release = Release(Arc::clone(&gate));
    let app = router(
        Assets::from_files([("index.html".into(), Bytes::from_static(b"<html/>"))]),
        App::new("app.py").with_http_options(blitnoi_server::HttpOptions::default()),
        LazyRunner {
            runs: Arc::new(AtomicUsize::new(0)),
            loads: Arc::clone(&loads),
            gate: Some(Arc::clone(&gate)),
        },
    );
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    let (mut socket, welcome) = connect(address, None, None).await;
    let (revision, node, outcome) =
        lazy_page(&mut socket, &welcome, 1, welcome.current.clone().unwrap()).await;
    let mut tasks = Vec::new();
    for _ in 0..2 {
        let welcome = welcome.clone();
        let node = node.clone();
        let scope = revision.epoch.clone();
        tasks.push(tokio::spawn(async move {
            resolve_chunk(address, Some(&welcome), &scope, &node, "dataset-1").await
        }));
    }
    tokio::time::timeout(Duration::from_secs(2), async {
        while loads.load(Ordering::SeqCst) != 2 {
            tokio::time::sleep(Duration::from_millis(2)).await;
        }
    })
    .await
    .unwrap();
    let overloaded =
        resolve_chunk(address, Some(&welcome), &revision.epoch, &node, "dataset-1").await;
    assert!(overloaded.starts_with("HTTP/1.1 429"), "{overloaded}");
    assert_eq!(loads.load(Ordering::SeqCst), 2);
    let mut resumed = welcome.clone();
    resumed.handled_outcome = outcome;
    lazy_page(&mut socket, &resumed, 2, revision).await;
    gate.store(true, Ordering::SeqCst);
    for task in tasks {
        let response = task.await.unwrap();
        assert!(response.starts_with("HTTP/1.1 409"), "{response}");
        assert!(!response.contains("immutable-arrow"));
    }
}
async fn start(large: bool) -> (SocketAddr, Arc<AtomicUsize>) {
    start_page(large, 1).await
}
async fn start_page(large: bool, elements: u32) -> (SocketAddr, Arc<AtomicUsize>) {
    start_with_policy(large, elements, blitnoi_server::PayloadCachePolicy::Private).await
}
async fn start_with_policy(
    large: bool,
    elements: u32,
    policy: blitnoi_server::PayloadCachePolicy,
) -> (SocketAddr, Arc<AtomicUsize>) {
    start_with_options(
        large,
        elements,
        blitnoi_server::HttpOptions {
            payload_cache_policy: policy,
            payload_cache_max_age_secs: 60,
            ..Default::default()
        },
    )
    .await
}
async fn start_with_options(
    large: bool,
    elements: u32,
    options: blitnoi_server::HttpOptions,
) -> (SocketAddr, Arc<AtomicUsize>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let runs = Arc::new(AtomicUsize::new(0));
    let counter = Arc::clone(&runs);
    let runner = move |run: ScriptRun| {
        counter.fetch_add(1, Ordering::SeqCst);
        for index in 0..elements {
            run.add_element(
                vec![0, index],
                Element {
                    r#type: Some(element::Type::Markdown(Markdown {
                        body: if large {
                            "x".repeat(100_000)
                        } else if elements > 1 {
                            "x".repeat(1024)
                        } else {
                            "Hello".into()
                        },
                        ..Default::default()
                    })),
                    ..Default::default()
                },
            );
        }
    };
    let app = router(
        Assets::from_files([("index.html".into(), Bytes::from_static(b"<html/>"))]),
        App::new("app.py")
            .with_disconnected_session_ttl(Duration::from_secs(60))
            .with_http_options(options),
        runner,
    );
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    (address, runs)
}
async fn send(socket: &mut Socket, generation: u64, message: wire::client_frame::Message) {
    socket
        .send(Message::Binary(
            wire::ClientFrame {
                connection_generation: generation,
                message: Some(message),
            }
            .encode_to_vec()
            .into(),
        ))
        .await
        .unwrap();
}
async fn receive(socket: &mut Socket) -> wire::ServerFrame {
    tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            match socket.next().await.unwrap().unwrap() {
                Message::Binary(bytes) => return wire::ServerFrame::decode(bytes).unwrap(),
                Message::Ping(_) | Message::Pong(_) => {}
                other => panic!("unexpected {other:?}"),
            }
        }
    })
    .await
    .expect("protocol makes progress")
}
fn request(
    address: SocketAddr,
    resume: Option<&wire::Welcome>,
) -> tokio_tungstenite::tungstenite::handshake::client::Request {
    let mut request = format!("ws://{address}/_blitnoi/session")
        .into_client_request()
        .unwrap();
    request.headers_mut().insert(
        "origin",
        HeaderValue::from_str(&format!("http://{address}")).unwrap(),
    );
    let protocols = resume.map_or_else(
        || "blitnoi.session.v1, xsrf".into(),
        |welcome| {
            format!(
                "blitnoi.session.v1, xsrf, {}, {}, tab-test",
                welcome.session_id, welcome.ticket
            )
        },
    );
    request.headers_mut().insert(
        "sec-websocket-protocol",
        HeaderValue::from_str(&protocols).unwrap(),
    );
    request
}
async fn connect(
    address: SocketAddr,
    resume: Option<&wire::Welcome>,
    applied: Option<wire::Revision>,
) -> (Socket, wire::Welcome) {
    let (mut socket, response) = connect_async(request(address, resume)).await.unwrap();
    assert_eq!(
        response.headers()["sec-websocket-protocol"],
        "blitnoi.session.v1",
        "the server accepts the session protocol"
    );
    send(
        &mut socket,
        0,
        wire::client_frame::Message::Hello(wire::Hello {
            versions: vec![1],
            tab_id: "tab-test".into(),
            session_id: resume.map(|w| w.session_id.clone()).unwrap_or_default(),
            client_instance_id: resume
                .map(|w| w.client_instance_id.clone())
                .unwrap_or_default(),
            applied,
            ..Default::default()
        }),
    )
    .await;
    let Some(wire::server_frame::Message::Welcome(welcome)) = receive(&mut socket).await.message
    else {
        panic!("welcome")
    };
    (socket, welcome)
}
fn command(welcome: &wire::Welcome, seq: u64) -> wire::Command {
    wire::Command {
        client_instance_id: welcome.client_instance_id.clone(),
        seq,
        request: Some(wire::command::Request::Rerun(ClientState::default())),
        ..Default::default()
    }
}
async fn run(
    socket: &mut Socket,
    welcome: &wire::Welcome,
    seq: u64,
    applied: Option<wire::Revision>,
) -> (wire::Revision, Option<String>) {
    run_command(socket, welcome, command(welcome, seq), applied).await
}
async fn run_command(
    socket: &mut Socket,
    welcome: &wire::Welcome,
    command: wire::Command,
    applied: Option<wire::Revision>,
) -> (wire::Revision, Option<String>) {
    let seq = command.seq;
    send(
        socket,
        welcome.connection_generation,
        wire::client_frame::Message::Command(command),
    )
    .await;
    let mut revision = applied.unwrap_or_else(|| welcome.current.clone().unwrap());
    let mut outcome = welcome.handled_outcome;
    let mut hash = None;
    let mut done = false;
    let mut finished = false;
    let mut snapshot: Option<(wire::SnapshotBegin, u64)> = None;
    loop {
        let frame = receive(socket).await;
        assert!(
            frame.encoded_len() <= welcome.limits.as_ref().unwrap().frame_bytes as usize,
            "frames stay within the negotiated size"
        );
        match frame.message.unwrap() {
            wire::server_frame::Message::Update(update) => {
                assert_eq!(
                    update.base_version, revision.version,
                    "updates follow the applied revision"
                );
                // Batches hold up to the configured size of revisions
                // (updateBatchSize, 4,096 by default), within a frame.
                assert!(
                    update
                        .revision
                        .as_ref()
                        .unwrap()
                        .version
                        .checked_sub(update.base_version)
                        .is_some_and(|span| span <= 4096),
                    "a batch holds at most 4,096 revisions"
                );
                revision = update.revision.unwrap();
                for operation in update.operations {
                    finished |= matches!(
                        operation.change,
                        Some(wire::operation::Change::RunFinished(_))
                    );
                    if let Some(
                        wire::operation::Change::Insert(node)
                        | wire::operation::Change::Replace(node),
                    ) = operation.change
                        && let Some(content) = node.content
                        && !content.payloads.is_empty()
                    {
                        hash = Some(content.hash);
                    }
                }
            }
            wire::server_frame::Message::Outcome(value) => {
                outcome = value.delivery_seq;
                done = value.seq == seq
                    && value.status == i32::from(wire::command_outcome::Status::Completed);
            }
            // A state change larger than a frame, a large widget value
            // among them, comes as a snapshot, staged chunk by chunk.
            wire::server_frame::Message::SnapshotBegin(begin) => {
                snapshot = Some((begin, 0));
                continue;
            }
            wire::server_frame::Message::SnapshotChunk(chunk) => {
                let (begin, staged) = snapshot.as_mut().expect("a snapshot begins first");
                *staged = staged.saturating_add(u64::try_from(chunk.data.len()).unwrap());
                let staged = *staged;
                send(
                    socket,
                    welcome.connection_generation,
                    wire::client_frame::Message::SnapshotAck(wire::SnapshotAck {
                        id: chunk.id,
                        staged_bytes: staged,
                    }),
                )
                .await;
                if !chunk.last {
                    continue;
                }
                revision = begin.revision.clone().unwrap();
                // The run's end may be in the snapshot.
                finished = true;
                snapshot = None;
            }
            other => panic!("unexpected {other:?}"),
        }
        send(
            socket,
            welcome.connection_generation,
            wire::client_frame::Message::Ack(wire::Ack {
                applied: Some(revision.clone()),
                handled_outcome: outcome,
                handled_effect: welcome.handled_effect,
            }),
        )
        .await;
        if done && finished {
            return (revision, hash);
        }
    }
}

#[tokio::test]
#[cfg_attr(
    miri,
    ignore = "the server's deadlines, 5 s for the hello and 30 s for an acknowledgement, pass at Miri's pace"
)]
async fn live_large_page_and_keeps_are_split_into_credited_update_batches() {
    let (address, runs) = start_page(false, 200).await;
    let (mut socket, welcome) = connect(address, None, None).await;
    // The combined inline page exceeds a frame. Live delivery must retain
    // incremental updates instead of falling back to a whole-page snapshot.
    let (revision, _) = run(&mut socket, &welcome, 1, None).await;
    socket.close(None).await.unwrap();
    let (mut resumed, resumed_welcome) =
        connect(address, Some(&welcome), Some(revision.clone())).await;
    let (next, _) = run(&mut resumed, &resumed_welcome, 2, Some(revision.clone())).await;
    assert!(next.version > revision.version);
    assert_eq!(runs.load(Ordering::SeqCst), 2);
    resumed.close(None).await.unwrap();
}

#[tokio::test]
async fn reconnect_retains_runtime_and_rejects_session_id_without_proof() {
    let (address, runs) = start(false).await;
    let (mut socket, welcome) = connect(address, None, None).await;
    let (revision, _) = run(&mut socket, &welcome, 1, None).await;
    assert_eq!(runs.load(Ordering::SeqCst), 1);
    let mut forged = welcome.clone();
    forged.ticket = "0".repeat(64);
    connect_async(request(address, Some(&forged)))
        .await
        .unwrap_err();
    let mut legacy = request(address, Some(&welcome));
    legacy.headers_mut().insert(
        "sec-websocket-protocol",
        HeaderValue::from_str(&format!("streamlit, xsrf, {}", welcome.session_id)).unwrap(),
    );
    connect_async(legacy).await.unwrap_err();
    socket.close(None).await.unwrap();
    let (mut resumed, second) = connect(address, Some(&welcome), Some(revision.clone())).await;
    assert!(second.connection_generation > welcome.connection_generation);
    assert_eq!(second.session_id, welcome.session_id);
    assert_eq!(runs.load(Ordering::SeqCst), 1);
    run(&mut resumed, &second, 2, Some(revision)).await;
    assert_eq!(runs.load(Ordering::SeqCst), 2);
    resumed.close(None).await.unwrap();
}

async fn http(
    address: SocketAddr,
    hash: &str,
    scope: &str,
    welcome: Option<&wire::Welcome>,
    etag: bool,
) -> String {
    let extra = if etag {
        format!("If-None-Match: \"{hash}\"\r\n")
    } else {
        String::new()
    };
    http_request(
        address,
        &format!("/_blitnoi/blob/{scope}/{hash}"),
        welcome,
        "GET",
        &extra,
    )
    .await
}

async fn http_request(
    address: SocketAddr,
    path: &str,
    welcome: Option<&wire::Welcome>,
    method: &str,
    extra: &str,
) -> String {
    let mut socket = TcpStream::connect(address).await.unwrap();
    let mut request =
        format!("{method} {path} HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\n{extra}");
    if let Some(welcome) = welcome {
        write!(
            request,
            "X-Blitnoi-Session: {}\r\nX-Blitnoi-Ticket: {}\r\nX-Blitnoi-Tab: tab-test\r\n",
            welcome.session_id, welcome.ticket
        )
        .unwrap();
    }
    request.push_str("\r\n");
    socket.write_all(request.as_bytes()).await.unwrap();
    let mut bytes = Vec::new();
    socket.read_to_end(&mut bytes).await.unwrap();
    String::from_utf8_lossy(&bytes).into_owned()
}

#[tokio::test]
async fn private_content_requires_session_proof_before_304() {
    let (address, _) = start(true).await;
    let (mut socket, welcome) = connect(address, None, None).await;
    let (_, hash) = run(&mut socket, &welcome, 1, None).await;
    let hash = hash.expect("large content uses HTTP");
    let scope = &welcome.current.as_ref().unwrap().epoch;
    assert!(
        http(address, &hash, scope, None, false)
            .await
            .starts_with("HTTP/1.1 404")
    );
    assert!(
        http(address, &hash, scope, None, true)
            .await
            .starts_with("HTTP/1.1 404")
    );
    let valid = http(address, &hash, scope, Some(&welcome), false).await;
    assert!(
        valid.starts_with("HTTP/1.1 200"),
        "{}",
        &valid[..valid.len().min(200)]
    );
    assert!(
        valid
            .to_ascii_lowercase()
            .contains("cache-control: private, no-cache")
    );
    assert!(
        http(address, &hash, scope, Some(&welcome), true)
            .await
            .starts_with("HTTP/1.1 304")
    );
    socket.close(None).await.unwrap();
}

#[tokio::test]
async fn snapshot_larger_than_credit_commits_only_after_chunk_staging() {
    let (address, runs) = start_page(false, 200).await;
    let (mut first, welcome) = connect(address, None, None).await;
    send(
        &mut first,
        welcome.connection_generation,
        wire::client_frame::Message::Command(command(&welcome, 1)),
    )
    .await;
    // The run's page, for the snapshot; Miri interprets a hundredfold slower.
    tokio::time::sleep(Duration::from_millis(if cfg!(miri) { 5_000 } else { 50 })).await;
    first.close(None).await.unwrap();
    let (mut socket, _) = connect_async(request(address, Some(&welcome)))
        .await
        .unwrap();
    send(
        &mut socket,
        0,
        wire::client_frame::Message::Hello(wire::Hello {
            versions: vec![1],
            tab_id: "tab-test".into(),
            session_id: welcome.session_id.clone(),
            client_instance_id: welcome.client_instance_id.clone(),
            limits: Some(wire::Limits {
                credit_bytes: 16 * 1024,
                frame_bytes: 4096,
                ..Default::default()
            }),
            ..Default::default()
        }),
    )
    .await;
    let Some(wire::server_frame::Message::Welcome(resumed)) = receive(&mut socket).await.message
    else {
        panic!("welcome")
    };
    let mut outcome = resumed.handled_outcome;
    let mut begin = None;
    let mut data = Vec::new();
    loop {
        match receive(&mut socket).await.message.unwrap() {
            wire::server_frame::Message::Outcome(value) => {
                outcome = value.delivery_seq;
                send(
                    &mut socket,
                    resumed.connection_generation,
                    wire::client_frame::Message::Ack(wire::Ack {
                        applied: Some(wire::Revision {
                            epoch: resumed.current.as_ref().unwrap().epoch.clone(),
                            version: 0,
                        }),
                        handled_outcome: outcome,
                        handled_effect: resumed.handled_effect,
                    }),
                )
                .await;
            }
            wire::server_frame::Message::SnapshotBegin(value) => {
                assert!(value.size > 16 * 1024);
                begin = Some(value);
            }
            wire::server_frame::Message::SnapshotChunk(chunk) => {
                assert_eq!(chunk.offset, data.len() as u64);
                data.extend_from_slice(&chunk.data);
                send(
                    &mut socket,
                    resumed.connection_generation,
                    wire::client_frame::Message::SnapshotAck(wire::SnapshotAck {
                        id: chunk.id,
                        staged_bytes: data.len() as u64,
                    }),
                )
                .await;
                if chunk.last {
                    let begin = begin.unwrap();
                    assert_eq!(begin.size, data.len() as u64);
                    let snapshot = wire::Snapshot::decode(data.as_slice()).unwrap();
                    assert_eq!(snapshot.nodes.len(), 200);
                    send(
                        &mut socket,
                        resumed.connection_generation,
                        wire::client_frame::Message::Ack(wire::Ack {
                            applied: snapshot.revision,
                            handled_outcome: outcome,
                            handled_effect: resumed.handled_effect,
                        }),
                    )
                    .await;
                    break;
                }
            }
            other => panic!("unexpected {other:?}"),
        }
    }
    assert_eq!(runs.load(Ordering::SeqCst), 1);
    socket.close(None).await.unwrap();
}

#[tokio::test]
#[cfg_attr(
    miri,
    ignore = "the server's deadlines, 5 s for the hello and 30 s for an acknowledgement, pass at Miri's pace"
)]
async fn ranges_head_and_explicit_cache_policies_preserve_authorization() {
    use blitnoi_server::PayloadCachePolicy as Policy;
    for (policy, cache) in [
        (Policy::Private, "private, no-cache"),
        (Policy::Sensitive, "no-store"),
        (Policy::PrivateFresh, "private, max-age=60, immutable"),
        (Policy::Public, "public, max-age=60, immutable"),
    ] {
        let (address, _) = start_with_policy(true, 1, policy).await;
        let (mut socket, welcome) = connect(address, None, None).await;
        let (_, hash) = run(&mut socket, &welcome, 1, None).await;
        let hash = hash.unwrap();
        let scope = &welcome.current.as_ref().unwrap().epoch;
        let path = format!("/_blitnoi/blob/{scope}/{hash}");
        let proof = (policy != Policy::Public).then_some(&welcome);
        let range = http_request(address, &path, proof, "GET", "Range: bytes=0-2\r\n").await;
        assert!(range.starts_with("HTTP/1.1 206"), "{range}");
        let lower = range.to_ascii_lowercase();
        assert!(lower.contains("content-range: bytes 0-2/"));
        assert!(lower.contains(&format!("cache-control: {cache}")));
        let head = http_request(address, &path, proof, "HEAD", "").await;
        assert!(head.starts_with("HTTP/1.1 200"));
        assert_eq!(head.split_once("\r\n\r\n").unwrap().1, "");
        if policy != Policy::Public {
            for method in ["HEAD", "GET"] {
                let denied = http_request(
                    address,
                    &path,
                    None,
                    method,
                    &format!("Range: bytes=0-2\r\nIf-None-Match: \"{hash}\"\r\n"),
                )
                .await;
                assert!(denied.starts_with("HTTP/1.1 404"));
                assert!(
                    denied
                        .to_ascii_lowercase()
                        .contains("cache-control: no-store")
                );
            }
        }
        let wrong_scope = http_request(
            address,
            &format!("/_blitnoi/blob/other/{hash}"),
            Some(&welcome),
            "GET",
            "",
        )
        .await;
        assert!(wrong_scope.starts_with("HTTP/1.1 404"));
        socket.close(None).await.unwrap();
    }
}

#[tokio::test]
async fn a_rejected_hello_gets_a_typed_final_answer() {
    blitnoi_server::configure_frontend_build("served-build".into());
    let (address, _) = start(false).await;
    for (versions, build, code) in [
        (vec![2], String::new(), "unsupported_version"),
        (
            vec![1],
            "not-the-served-build".to_owned(),
            "incompatible_build",
        ),
    ] {
        let (mut socket, _) = connect_async(request(address, None)).await.unwrap();
        send(
            &mut socket,
            0,
            wire::client_frame::Message::Hello(wire::Hello {
                versions,
                tab_id: "tab-test".into(),
                app_build: build,
                ..Default::default()
            }),
        )
        .await;
        let frame = receive(&mut socket).await;
        let Some(wire::server_frame::Message::Error(error)) = frame.message else {
            panic!("expected a protocol error, got {frame:?}");
        };
        assert_eq!(error.code, code);
        assert!(!error.retryable);
    }
}

#[tokio::test]
async fn a_sequence_gap_is_the_command_s_failure_not_the_connection_s() {
    let (address, runs) = start(false).await;
    let (mut socket, welcome) = connect(address, None, None).await;
    // Sequence 1 is expected; 3 arrives first.
    send(
        &mut socket,
        welcome.connection_generation,
        wire::client_frame::Message::Command(command(&welcome, 3)),
    )
    .await;
    let outcome = loop {
        if let Some(wire::server_frame::Message::Outcome(outcome)) =
            receive(&mut socket).await.message
        {
            break outcome;
        }
    };
    assert_eq!(outcome.seq, 3);
    assert_eq!(
        outcome.status,
        i32::from(wire::command_outcome::Status::Rejected)
    );
    assert_eq!(outcome.code, "sequence_gap");
    assert_eq!(outcome.expected_seq, 1);
    // The connection is intact: the expected command runs.
    let (revision, _) = run(&mut socket, &welcome, 1, None).await;
    assert!(revision.version > 0);
    assert_eq!(runs.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn an_idle_connection_is_pinged_and_one_that_answers_none_is_let_go() {
    // A proxy closes a silent connection (the Scalingo router after 60
    // seconds): the server pings an idle page, and the page's pongs keep it.
    let (address, _) = start_with_options(
        false,
        1,
        blitnoi_server::HttpOptions {
            websocket_ping_interval_secs: 1,
            websocket_ping_timeout_secs: 1,
            ..Default::default()
        },
    )
    .await;
    let (mut socket, welcome) = connect(address, None, None).await;
    run(&mut socket, &welcome, 1, None).await;
    let mut pings = 0;
    let open = tokio::time::timeout(Duration::from_millis(3500), async {
        loop {
            // Reading answers the pings.
            match socket.next().await {
                Some(Ok(Message::Ping(_))) => pings += 1,
                Some(Ok(_)) => {}
                _ => return,
            }
        }
    })
    .await;
    assert!(open.is_err(), "a connection that answers pings was closed");
    assert!(pings >= 2, "{pings} pings");

    // A page that reads nothing answers no ping, as a peer that vanished.
    let (mut silent, silent_welcome) = connect(address, None, None).await;
    run(&mut silent, &silent_welcome, 1, None).await;
    tokio::time::sleep(Duration::from_millis(3500)).await;
    let closed = tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            match silent.next().await {
                Some(Ok(Message::Binary(_) | Message::Ping(_) | Message::Pong(_))) => {}
                _ => return,
            }
        }
    })
    .await;
    assert!(
        closed.is_ok(),
        "a connection that answers no ping stayed open"
    );
}

/// A page of 30 KB Markdown elements, above the inline limit and within a
/// frame: the first run shows `x`, the next ones `y` then `x` again.
async fn start_pushed() -> SocketAddr {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let runs = Arc::new(AtomicUsize::new(0));
    let runner = move |run: ScriptRun| {
        let bodies = if runs.fetch_add(1, Ordering::SeqCst) == 0 {
            vec!["x"]
        } else {
            vec!["y", "x"]
        };
        for (index, body) in (0_u32..).zip(bodies) {
            run.add_element(
                vec![0, index],
                Element {
                    r#type: Some(element::Type::Markdown(Markdown {
                        body: body.repeat(30_000),
                        ..Default::default()
                    })),
                    ..Default::default()
                },
            );
        }
    };
    let app = router(
        Assets::from_files([("index.html".into(), Bytes::from_static(b"<html/>"))]),
        App::new("app.py").with_http_options(blitnoi_server::HttpOptions::default()),
        runner,
    );
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    address
}

/// Runs the script once, acknowledging everything; returns the frames.
async fn run_frames(
    socket: &mut Socket,
    welcome: &wire::Welcome,
    seq: u64,
    revision: &mut wire::Revision,
) -> Vec<wire::server_frame::Message> {
    send(
        socket,
        welcome.connection_generation,
        wire::client_frame::Message::Command(command(welcome, seq)),
    )
    .await;
    let mut frames = Vec::new();
    let mut outcome = welcome.handled_outcome;
    let (mut done, mut finished) = (false, false);
    while !(done && finished) {
        let message = receive(socket).await.message.unwrap();
        match &message {
            wire::server_frame::Message::Update(update) => {
                *revision = update.revision.clone().unwrap();
                finished |= update.operations.iter().any(|operation| {
                    matches!(
                        operation.change,
                        Some(wire::operation::Change::RunFinished(_))
                    )
                });
            }
            wire::server_frame::Message::Outcome(value) => {
                outcome = value.delivery_seq;
                done = value.seq == seq
                    && value.status == i32::from(wire::command_outcome::Status::Completed);
            }
            wire::server_frame::Message::PayloadBody(_) => {}
            other => panic!("unexpected {other:?}"),
        }
        frames.push(message);
        send(
            socket,
            welcome.connection_generation,
            wire::client_frame::Message::Ack(wire::Ack {
                applied: Some(revision.clone()),
                handled_outcome: outcome,
                handled_effect: welcome.handled_effect,
            }),
        )
        .await;
    }
    frames
}

/// The hashes of the bodies pushed among `frames`, after checking that each
/// body's BLAKE3 is its hash and that it comes before any update that
/// references it, or among the `earlier` ones.
fn pushed_bodies(frames: &[wire::server_frame::Message], earlier: &[String]) -> Vec<String> {
    let mut pushed = Vec::new();
    for message in frames {
        match message {
            wire::server_frame::Message::PayloadBody(body) => {
                assert_eq!(
                    blake3::hash(&body.data).to_hex().as_str(),
                    body.hash,
                    "a body is the content its hash names"
                );
                pushed.push(body.hash.clone());
            }
            wire::server_frame::Message::Update(update) => {
                for operation in &update.operations {
                    if let Some(
                        wire::operation::Change::Insert(node)
                        | wire::operation::Change::Replace(node),
                    ) = &operation.change
                        && let Some(content) = &node.content
                    {
                        for reference in &content.payloads {
                            assert!(
                                pushed.contains(&reference.hash)
                                    || earlier.contains(&reference.hash),
                                "the body comes before the update that references it"
                            );
                        }
                    }
                }
            }
            _ => {}
        }
    }
    pushed
}

#[tokio::test]
#[cfg_attr(
    miri,
    ignore = "the server's deadlines, 5 s for the hello and 30 s for an acknowledgement, pass at Miri's pace"
)]
async fn a_browser_that_offers_pushed_content_gets_each_body_once_ahead_of_its_update() {
    let address = start_pushed().await;
    let (mut socket, _) = connect_async(request(address, None)).await.unwrap();
    send(
        &mut socket,
        0,
        wire::client_frame::Message::Hello(wire::Hello {
            versions: vec![1],
            tab_id: "tab-test".into(),
            capabilities: vec!["pushed_content".into()],
            ..Default::default()
        }),
    )
    .await;
    let Some(wire::server_frame::Message::Welcome(welcome)) = receive(&mut socket).await.message
    else {
        panic!("welcome")
    };
    assert!(welcome.capabilities.iter().any(|c| c == "pushed_content"));
    let mut revision = welcome.current.clone().unwrap();
    let first = pushed_bodies(
        &run_frames(&mut socket, &welcome, 1, &mut revision).await,
        &[],
    );
    assert_eq!(first.len(), 1, "the body of x");
    // y is new; x, moved, is referenced again without its body.
    let second = pushed_bodies(
        &run_frames(&mut socket, &welcome, 2, &mut revision).await,
        &first,
    );
    assert_eq!(second.len(), 1, "the body of y alone");
    assert_ne!(first, second);
    socket.close(None).await.unwrap();
}

#[tokio::test]
#[cfg_attr(
    miri,
    ignore = "the server's deadlines, 5 s for the hello and 30 s for an acknowledgement, pass at Miri's pace"
)]
async fn a_browser_that_does_not_offer_pushed_content_fetches_every_body() {
    let address = start_pushed().await;
    let (mut socket, welcome) = connect(address, None, None).await;
    assert!(!welcome.capabilities.iter().any(|c| c == "pushed_content"));
    let mut revision = welcome.current.clone().unwrap();
    let frames = run_frames(&mut socket, &welcome, 1, &mut revision).await;
    assert!(
        !frames
            .iter()
            .any(|message| matches!(message, wire::server_frame::Message::PayloadBody(_)))
    );
    socket.close(None).await.unwrap();
}

/// The status of a WebSocket handshake that `request` asks for, refused.
async fn refused(request: tokio_tungstenite::tungstenite::handshake::client::Request) -> u16 {
    let refusal = connect_async(request).await.unwrap_err();
    let tokio_tungstenite::tungstenite::Error::Http(response) = refusal else {
        panic!("expected an HTTP refusal, got {refusal:?}");
    };
    response.status().as_u16()
}

#[tokio::test]
async fn streamlit_s_protocol_is_not_served() {
    let (address, runs) = start(false).await;
    // Streamlit's endpoint is gone.
    let mut stream = format!("ws://{address}/_stcore/stream")
        .into_client_request()
        .unwrap();
    stream.headers_mut().insert(
        "origin",
        HeaderValue::from_str(&format!("http://{address}")).unwrap(),
    );
    stream.headers_mut().insert(
        "sec-websocket-protocol",
        HeaderValue::from_static("streamlit, xsrf"),
    );
    assert_eq!(refused(stream).await, 404);
    // So is its subprotocol on the session's, with or without a session.
    for protocols in ["streamlit, xsrf", "streamlit, xsrf, s1.anything", "xsrf"] {
        let mut request = request(address, None);
        request.headers_mut().insert(
            "sec-websocket-protocol",
            HeaderValue::from_str(protocols).unwrap(),
        );
        assert_eq!(refused(request).await, 400, "{protocols}");
    }
    let mut bare = request(address, None);
    bare.headers_mut().remove("sec-websocket-protocol");
    assert_eq!(refused(bare).await, 400, "no subprotocol");
    assert_eq!(runs.load(Ordering::SeqCst), 0);
}

#[tokio::test]
async fn foreign_origins_are_refused() {
    let (address, _) = start(false).await;
    let mut foreign = request(address, None);
    foreign.headers_mut().insert(
        "origin",
        HeaderValue::from_static("http://attacker.example"),
    );
    assert_eq!(refused(foreign).await, 403);
}

#[tokio::test]
async fn heartbeats_are_answered() {
    let (address, _) = start(false).await;
    let (mut socket, welcome) = connect(address, None, None).await;
    send(
        &mut socket,
        welcome.connection_generation,
        wire::client_frame::Message::Heartbeat(true),
    )
    .await;
    let frame = receive(&mut socket).await;
    assert!(
        matches!(
            frame.message,
            Some(wire::server_frame::Message::Heartbeat(true))
        ),
        "{frame:?}"
    );
}

/// Whether the server ends `socket` within five seconds, reading what comes
/// meanwhile.
async fn ends(socket: &mut Socket) -> bool {
    tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            match socket.next().await {
                Some(Ok(Message::Binary(_) | Message::Ping(_) | Message::Pong(_))) => {}
                _ => return,
            }
        }
    })
    .await
    .is_ok()
}

#[tokio::test]
async fn text_and_frames_that_do_not_decode_end_the_connection() {
    let (address, _) = start(false).await;
    let (mut socket, _) = connect(address, None, None).await;
    socket.send(Message::Text("hello".into())).await.unwrap();
    assert!(ends(&mut socket).await, "a text frame");

    let (mut garbled, _) = connect(address, None, None).await;
    garbled
        .send(Message::Binary(Bytes::from_static(&[0xff, 0xff, 0xff])))
        .await
        .unwrap();
    let frame = receive(&mut garbled).await;
    let Some(wire::server_frame::Message::Error(error)) = frame.message else {
        panic!("expected a protocol error, got {frame:?}");
    };
    assert_eq!(error.code, "invalid_message");
    assert!(ends(&mut garbled).await, "a frame that does not decode");
}

#[tokio::test]
async fn frames_larger_than_the_server_takes_are_refused_before_they_come() {
    let (address, _) = start_with_options(
        false,
        1,
        blitnoi_server::HttpOptions {
            max_widget_state_bytes: 1024,
            ..Default::default()
        },
    )
    .await;
    let (mut socket, _) = connect(address, None, None).await;
    let MaybeTlsStream::Plain(tcp) = socket.get_mut() else {
        panic!("a plain connection");
    };
    // The header of a masked binary frame of 4096 bytes, which never come.
    let mut header = vec![0x82, 0x80 | 0x7e];
    header.extend_from_slice(&4096_u16.to_be_bytes());
    header.extend_from_slice(&[0; 4]);
    tcp.write_all(&header).await.unwrap();
    let mut rest = Vec::new();
    tokio::time::timeout(Duration::from_secs(5), tcp.read_to_end(&mut rest))
        .await
        .expect("the server waited for the frame")
        .unwrap();
}

#[tokio::test]
async fn another_tab_with_the_proof_takes_the_session_over() {
    let (address, runs) = start(false).await;
    let (mut first, welcome) = connect(address, None, None).await;
    let (revision, _) = run(&mut first, &welcome, 1, None).await;
    // The first connection is still open: the second takes the session.
    let (mut second, taken) = connect(address, Some(&welcome), Some(revision.clone())).await;
    assert_eq!(taken.session_id, welcome.session_id);
    assert!(taken.connection_generation > welcome.connection_generation);
    assert!(ends(&mut first).await, "the connection taken over ends");
    run(&mut second, &taken, 2, Some(revision)).await;
    assert_eq!(runs.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn a_debug_disconnect_closes_the_connection_in_development_only() {
    for debug_messages in [false, true] {
        let (address, _) = start_with_options(
            false,
            1,
            blitnoi_server::HttpOptions {
                debug_messages,
                ..Default::default()
            },
        )
        .await;
        let (mut socket, welcome) = connect(address, None, None).await;
        send(
            &mut socket,
            welcome.connection_generation,
            wire::client_frame::Message::Command(wire::Command {
                client_instance_id: welcome.client_instance_id.clone(),
                seq: 1,
                request: Some(wire::command::Request::DebugDisconnect(true)),
                ..Default::default()
            }),
        )
        .await;
        if debug_messages {
            assert!(ends(&mut socket).await, "Streamlit's e2e tests close it");
        } else {
            // The command is answered, and the connection stays.
            let (revision, _) = run(&mut socket, &welcome, 2, None).await;
            assert!(revision.version > 0);
        }
    }
}

// Widget values larger than a frame, sent apart from their command
// (docs/specs/session_protocol.md, S-20, 2026-12-03): what a component's
// value, an image of a diagram, needs.

type Seen = Arc<std::sync::Mutex<Vec<Vec<blitnoi_proto::WidgetState>>>>;

async fn start_seeing() -> (SocketAddr, Seen) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let seen: Seen = Arc::default();
    let runs = Arc::clone(&seen);
    let runner = move |run: ScriptRun| {
        runs.lock()
            .unwrap()
            .push(run.widget_states().unwrap_or_default().to_vec());
        run.add_element(
            vec![0, 0],
            Element {
                r#type: Some(element::Type::Markdown(Markdown {
                    body: "Hello".into(),
                    ..Default::default()
                })),
                ..Default::default()
            },
        );
    };
    let app = router(
        Assets::from_files([("index.html".into(), Bytes::from_static(b"<html/>"))]),
        App::new("app.py").with_disconnected_session_ttl(Duration::from_secs(60)),
        runner,
    );
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    (address, seen)
}

async fn connect_offering(address: SocketAddr, capabilities: &[&str]) -> (Socket, wire::Welcome) {
    let (mut socket, _) = connect_async(request(address, None)).await.unwrap();
    send(
        &mut socket,
        0,
        wire::client_frame::Message::Hello(wire::Hello {
            versions: vec![1],
            tab_id: "tab-test".into(),
            capabilities: capabilities.iter().map(|&c| c.to_owned()).collect(),
            ..Default::default()
        }),
    )
    .await;
    let Some(wire::server_frame::Message::Welcome(welcome)) = receive(&mut socket).await.message
    else {
        panic!("welcome")
    };
    (socket, welcome)
}

/// The status line of the answer to `PUT` of `body` at `path`.
async fn put(
    address: SocketAddr,
    path: &str,
    welcome: Option<&wire::Welcome>,
    body: &[u8],
) -> String {
    let mut socket = TcpStream::connect(address).await.unwrap();
    let mut request = format!(
        "PUT {path} HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\nContent-Type: application/octet-stream\r\nContent-Length: {}\r\n",
        body.len()
    );
    if let Some(welcome) = welcome {
        write!(
            request,
            "X-Blitnoi-Session: {}\r\nX-Blitnoi-Ticket: {}\r\nX-Blitnoi-Tab: tab-test\r\n",
            welcome.session_id, welcome.ticket
        )
        .unwrap();
    }
    request.push_str("\r\n");
    socket.write_all(request.as_bytes()).await.unwrap();
    socket.write_all(body).await.unwrap();
    let mut bytes = Vec::new();
    socket.read_to_end(&mut bytes).await.unwrap();
    String::from_utf8_lossy(&bytes)
        .lines()
        .next()
        .unwrap_or_default()
        .to_owned()
}

fn json(id: &str, text: String) -> blitnoi_proto::WidgetState {
    blitnoi_proto::WidgetState {
        id: id.into(),
        value: Some(blitnoi_proto::widget_state::Value::JsonValue(text)),
    }
}

fn rerun_with(
    welcome: &wire::Welcome,
    seq: u64,
    widgets: Vec<blitnoi_proto::WidgetState>,
    values: Vec<wire::ValueReference>,
) -> wire::Command {
    wire::Command {
        client_instance_id: welcome.client_instance_id.clone(),
        seq,
        request: Some(wire::command::Request::Rerun(ClientState {
            widget_states: Some(blitnoi_proto::WidgetStates { widgets }),
            ..Default::default()
        })),
        values,
        ..Default::default()
    }
}

/// The outcome of `seq`, the other frames acknowledged on the way.
async fn outcome_of(
    socket: &mut Socket,
    welcome: &wire::Welcome,
    seq: u64,
) -> wire::CommandOutcome {
    let mut revision = welcome.current.clone().unwrap();
    loop {
        let frame = receive(socket).await;
        let mut handled = welcome.handled_outcome;
        let found = match frame.message.unwrap() {
            wire::server_frame::Message::Update(update) => {
                revision = update.revision.unwrap();
                None
            }
            wire::server_frame::Message::Outcome(outcome) => {
                handled = outcome.delivery_seq;
                (outcome.seq == seq
                    && outcome.status != i32::from(wire::command_outcome::Status::Accepted))
                .then_some(outcome)
            }
            other => panic!("unexpected {other:?}"),
        };
        send(
            socket,
            welcome.connection_generation,
            wire::client_frame::Message::Ack(wire::Ack {
                applied: Some(revision.clone()),
                handled_outcome: handled,
                handled_effect: welcome.handled_effect,
            }),
        )
        .await;
        if let Some(outcome) = found {
            return outcome;
        }
    }
}

#[tokio::test]
async fn a_widget_value_larger_than_a_frame_goes_apart_and_runs_with_its_command() {
    let (address, seen) = start_seeing().await;
    let (mut socket, welcome) = connect_offering(address, &["value_references"]).await;
    assert!(welcome.capabilities.iter().any(|c| c == "value_references"));
    let limits = welcome.limits.unwrap();
    assert_eq!(limits.value_bytes, 200_000_000, "server.maxMessageSize");
    // The image a component returns: 3 MB, beyond the pending command bytes.
    let image = json(
        "flow",
        format!("\"data:image/png;base64,{}\"", "A".repeat(3_000_000)),
    );
    let body = image.encode_to_vec();
    assert!(body.len() as u64 > limits.pending_command_bytes);
    let hash = blake3::hash(&body).to_hex().to_string();
    let scope = welcome.current.as_ref().unwrap().epoch.clone();
    let path = format!("/_blitnoi/blob/{scope}/{hash}");
    // The session's credentials store it, and nothing else does.
    assert!(put(address, &path, None, &body).await.contains(" 404 "));
    let wrong = format!("/_blitnoi/blob/{scope}/{}", "0".repeat(64));
    assert!(
        put(address, &wrong, Some(&welcome), &body)
            .await
            .contains(" 400 ")
    );
    assert!(
        put(address, &path, Some(&welcome), &body)
            .await
            .contains(" 204 ")
    );
    let reference = wire::ValueReference {
        widget_id: "flow".into(),
        hash,
        size: body.len() as u64,
        event: false,
    };
    let command = rerun_with(
        &welcome,
        1,
        vec![json("small", "1".into())],
        vec![reference],
    );
    assert!(command.encoded_len() < 1024, "the command stays small");
    run_command(&mut socket, &welcome, command, None).await;
    let runs = seen.lock().unwrap().clone();
    let widgets = runs.last().unwrap();
    assert_eq!(widgets.len(), 2, "the run gets every value");
    assert!(widgets.iter().any(|state| state.id == "small"));
    assert!(widgets.contains(&image), "the value sent apart, whole");
}

#[tokio::test]
async fn a_command_whose_value_is_not_held_fails_alone() {
    let (address, seen) = start_seeing().await;
    let (mut socket, welcome) = connect_offering(address, &["value_references"]).await;
    let reference = wire::ValueReference {
        widget_id: "flow".into(),
        hash: "ab".repeat(32),
        size: 3_000_000,
        event: false,
    };
    send(
        &mut socket,
        welcome.connection_generation,
        wire::client_frame::Message::Command(rerun_with(&welcome, 1, vec![], vec![reference])),
    )
    .await;
    let outcome = outcome_of(&mut socket, &welcome, 1).await;
    assert_eq!(
        outcome.status,
        i32::from(wire::command_outcome::Status::Rejected)
    );
    assert_eq!(outcome.code, "value_unavailable");
    assert!(seen.lock().unwrap().is_empty(), "the command did not run");
    // The session goes on.
    run(&mut socket, &welcome, 2, None).await;
    assert_eq!(seen.lock().unwrap().len(), 1);
}

#[tokio::test]
async fn a_command_within_the_pending_bytes_as_the_browser_counts_them_runs() {
    // 1.9 MB of a component's value, inline: within the 2 MiB the browser
    // counts, encoded. The server counted its decoded copy as well, and
    // ended the session with resource_exhausted (a production app,
    // 0.19.4).
    let (address, seen) = start_seeing().await;
    let (mut socket, welcome) = connect_offering(address, &[]).await;
    assert_eq!(welcome.limits.as_ref().unwrap().value_bytes, 0);
    let value = json("flow", "A".repeat(1_900_000));
    let command = rerun_with(&welcome, 1, vec![value.clone()], vec![]);
    assert!(command.encoded_len() as u64 <= welcome.limits.as_ref().unwrap().pending_command_bytes);
    run_command(&mut socket, &welcome, command, None).await;
    assert!(seen.lock().unwrap()[0].contains(&value));
}
