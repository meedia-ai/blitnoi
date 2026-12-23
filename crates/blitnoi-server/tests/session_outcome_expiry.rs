// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! A browser away longer than the outcome retention learns which accepted
//! commands lost their result. Its own binary: the protocol limits are set
//! once per process, and this one shortens the retention to a second.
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

async fn outcome(socket: &mut Socket) -> wire::CommandOutcome {
    tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            if let Message::Binary(bytes) = socket.next().await.unwrap().unwrap()
                && let Some(wire::server_frame::Message::Outcome(outcome)) =
                    wire::ServerFrame::decode(bytes).unwrap().message
            {
                return outcome;
            }
        }
    })
    .await
    .expect("an outcome arrives")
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
#[cfg_attr(miri, ignore = "waits out a one-second retention")]
async fn a_result_expired_unacknowledged_is_left_out_of_the_retained_sequences() {
    let limits =
        ProtocolLimits::from_options(&HashMap::from([("outcomeAgeMs".into(), 1000)])).unwrap();
    blitnoi_server::configure_protocol_limits(&limits).unwrap();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let app = router(
        Assets::from_files([("index.html".into(), Bytes::from_static(b"<html/>"))]),
        App::new("app.py")
            .with_disconnected_session_ttl(Duration::from_secs(60))
            .with_http_options(blitnoi_server::HttpOptions::default()),
        |_: ScriptRun| {},
    );
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });

    let (mut socket, welcome) = connect(address, None).await;
    send(
        &mut socket,
        welcome.connection_generation,
        wire::client_frame::Message::Command(wire::Command {
            client_instance_id: welcome.client_instance_id.clone(),
            seq: 1,
            request: Some(wire::command::Request::Rerun(ClientState::default())),
            ..Default::default()
        }),
    )
    .await;
    // The result is delivered but never acknowledged: the tab sleeps.
    while outcome(&mut socket).await.status == i32::from(wire::command_outcome::Status::Accepted) {}
    socket.close(None).await.unwrap();
    let (mut early, resumed) = connect(address, Some(&welcome)).await;
    assert_eq!(resumed.accepted_seq, 1);
    assert_eq!(resumed.retained_seqs, vec![1], "the result is still kept");
    assert_eq!(outcome(&mut early).await.seq, 1, "and delivered again");
    early.close(None).await.unwrap();

    tokio::time::sleep(Duration::from_millis(1200)).await;
    let (late, expired) = connect(address, Some(&welcome)).await;
    assert_eq!(expired.accepted_seq, 1, "the cursor survives expiry");
    assert!(
        expired.retained_seqs.is_empty(),
        "the browser must not wait on sequence 1"
    );
    drop(late);
}
