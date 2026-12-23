// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Commands beyond the rate wait, but the browser's acknowledgements do not
//! wait behind them: a browser that answers is not timed out. Its own binary:
//! the protocol limits are set once per process, and this one admits a
//! command a second and times out after a second without acknowledgement.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    reason = "a test: a failure is the report"
)]
#![allow(
    clippy::wildcard_enum_match_arm,
    reason = "a test fails on any message it does not expect"
)]
use std::{collections::HashMap, net::SocketAddr, time::Duration};

use blitnoi_delta::wire;
use blitnoi_proto::ClientState;
use blitnoi_server::{App, Assets, ProtocolLimits, ScriptRun, router};
use bytes::Bytes;
use futures_util::{SinkExt as _, StreamExt as _};
use prost::Message as _;
use tokio::net::{TcpListener, TcpStream};
use tokio_tungstenite::{
    MaybeTlsStream, WebSocketStream, connect_async,
    tungstenite::{Message, client::IntoClientRequest as _, http::HeaderValue},
};

type Socket = WebSocketStream<MaybeTlsStream<TcpStream>>;

async fn send(socket: &mut Socket, generation: u64, message: wire::client_frame::Message) {
    let frame = wire::ClientFrame {
        connection_generation: generation,
        message: Some(message),
    };
    socket
        .send(Message::Binary(frame.encode_to_vec().into()))
        .await
        .unwrap();
}

async fn connect(address: SocketAddr, resume: Option<&wire::Welcome>) -> (Socket, wire::Welcome) {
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
    let (mut socket, _) = connect_async(request).await.unwrap();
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
            ..Default::default()
        }),
    )
    .await;
    let welcome = loop {
        if let Message::Binary(bytes) = socket.next().await.unwrap().unwrap() {
            let Some(wire::server_frame::Message::Welcome(welcome)) =
                wire::ServerFrame::decode(bytes).unwrap().message
            else {
                panic!("welcome")
            };
            break welcome;
        }
    };
    (socket, welcome)
}

#[tokio::test]
#[cfg_attr(miri, ignore = "waits past the acknowledgement timeout")]
async fn acknowledgements_are_read_while_commands_wait_on_the_rate() {
    let limits = ProtocolLimits::from_options(&HashMap::from([
        ("commandRatePerSec".into(), 1),
        ("ackTimeoutSecs".into(), 1),
    ]))
    .unwrap();
    blitnoi_server::configure_protocol_limits(&limits).unwrap();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let app = router(
        Assets::from_files([("index.html".into(), Bytes::from_static(b"<html/>"))]),
        App::new("app.py").with_http_options(blitnoi_server::HttpOptions::default()),
        |_: ScriptRun| {},
    );
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });

    let (mut socket, welcome) = connect(address, None).await;
    // As many as the browser may have pending (`pendingCommands`).
    for seq in 1..=128 {
        send(
            &mut socket,
            welcome.connection_generation,
            wire::client_frame::Message::Command(wire::Command {
                client_instance_id: welcome.client_instance_id.clone(),
                seq,
                request: Some(wire::command::Request::Rerun(ClientState::default())),
                ..Default::default()
            }),
        )
        .await;
    }
    // Every frame is acknowledged at once. Held behind the commands the rate
    // delays, or behind a full queue of them, the acknowledgements were read
    // only after them, and the connection was closed at the first
    // housekeeping tick (5 s).
    let mut revision = welcome.current.clone().unwrap();
    let mut outcome = welcome.handled_outcome;
    let mut admitted = 0;
    let deadline = tokio::time::Instant::now() + Duration::from_secs(8);
    while let Ok(received) = tokio::time::timeout_at(deadline, socket.next()).await {
        let Message::Binary(bytes) = received.unwrap().unwrap() else {
            continue;
        };
        match wire::ServerFrame::decode(bytes).unwrap().message.unwrap() {
            wire::server_frame::Message::Update(update) => revision = update.revision.unwrap(),
            wire::server_frame::Message::Outcome(value) => {
                outcome = value.delivery_seq;
                if value.status == i32::from(wire::command_outcome::Status::Accepted) {
                    admitted += 1;
                }
            }
            other => panic!("unexpected {other:?}"),
        }
        send(
            &mut socket,
            welcome.connection_generation,
            wire::client_frame::Message::Ack(wire::Ack {
                applied: Some(revision.clone()),
                handled_outcome: outcome,
                handled_effect: welcome.handled_effect,
            }),
        )
        .await;
    }
    assert!(
        admitted >= 8,
        "commands are admitted at the rate: {admitted}"
    );
}
