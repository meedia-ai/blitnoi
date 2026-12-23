// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The `/_blitnoi/session` WebSocket, which carries Blitnoï's session
//! protocol (`docs/session-protocol.md`): the handshake, which lets the
//! viewer in and finds the session a browser comes back to, in memory or
//! from its checkpoint; [`crate::session_ws`] serves the connection.
//!
//! A session outlives its connection: when the browser goes away, the
//! session waits a while for it to come back, naming the session, its ticket
//! and its tab in the WebSocket subprotocols.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use tokio::time::Interval;

use axum::extract::ws::{CloseFrame, Message, WebSocketUpgrade};
use axum::extract::{ConnectInfo, State};
use axum::http::header::{HOST, ORIGIN, RETRY_AFTER, SEC_WEBSOCKET_KEY, SEC_WEBSOCKET_PROTOCOL};
use axum::http::{Extensions, HeaderMap, HeaderValue, StatusCode};
use axum::response::{IntoResponse as _, Response};
use futures_util::sink::SinkExt as _;
use tokio::sync::mpsc;

use crate::gateway::GatewayViewer;
use crate::options::{FORWARDED_CLIENT_IP, FORWARDED_HOST};
use crate::script::{ClientContext, ScriptRunner};
use crate::session::{Admission, App, OUTBOX_CAPACITY, Parked, ResumeDelivery, Session};
use crate::ws_deflate::{self, Deflate, Socket};
use crate::xsrf;

/// The one subprotocol the server speaks, first among those the browser
/// offers.
const PROTOCOL: &str = "blitnoi.session.v1";

/// How long a connection waits for the connection that has its session to
/// hand it over, before it starts a session of its own.
const TAKEOVER_TIMEOUT: Duration = Duration::from_secs(5);

/// Read buffer reserved for each connection. The frontend's messages are
/// small, and the buffer grows for larger ones; tungstenite's default of
/// 128 KiB would dominate the memory of an idle session.
const READ_BUFFER_BYTES: usize = 4 * 1024;

/// The close code of a connection the server has no room for, RFC 6455
/// section 7.4.1.
const TRY_AGAIN_LATER: u16 = 1013;

/// What `st.context` shows of the request, as Starlette reads it: header
/// values as Latin-1, and the peer's address, when the server has it.
/// Behind the proxy of `st.App`, `host` is the one the browser sent.
fn client_context(
    headers: &HeaderMap,
    extensions: &Extensions,
    forwarded: bool,
    host: Option<&str>,
    gateway: Option<&crate::gateway::Gateway>,
) -> ClientContext {
    // The address the gateway saw the viewer at, which it signed
    // (docs/specs/gateway_contract.md, FR-3).
    let signed_address = extensions
        .get::<GatewayViewer>()
        .and_then(|viewer| viewer.0.addr.clone());
    let remote_ip = if signed_address.is_some() {
        signed_address
    } else if forwarded {
        headers
            .get(FORWARDED_CLIENT_IP)
            .and_then(|value| value.to_str().ok())
            .map(str::to_owned)
    } else {
        extensions
            .get::<ConnectInfo<SocketAddr>>()
            .map(|ConnectInfo(address)| address.ip().to_string())
    };
    ClientContext {
        headers: headers
            .iter()
            .filter_map(|(name, value)| {
                if forwarded && (name == FORWARDED_CLIENT_IP || name == FORWARDED_HOST) {
                    return None;
                }
                // The script never sees the assertion (FR-2).
                if gateway.is_some_and(|gateway| name == gateway.header()) {
                    return None;
                }
                let value = match host {
                    Some(host) if forwarded && *name == HOST => host.to_owned(),
                    _ => latin1(value.as_bytes()),
                };
                Some((name.as_str().to_owned(), value))
            })
            .collect(),
        remote_ip,
        user_info: String::new(),
        logged_out: false,
    }
}

#[expect(
    clippy::too_many_lines,
    reason = "the steps of a handshake, in the order they are taken"
)]
pub(crate) async fn stream(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    headers: HeaderMap,
    extensions: Extensions,
    upgrade: WebSocketUpgrade,
) -> Response {
    let header = |name: &str| headers.get(name)?.to_str().ok();
    // Behind the proxy of `st.App`, the proxy gives the `Host` the browser
    // sent, and its address.
    let forwarded = app.http_options().forwarded_client_ip;
    let host = if forwarded {
        header(FORWARDED_HOST)
    } else {
        header(HOST.as_str())
    };
    let origin = header(ORIGIN.as_str());
    // Refusing before the upgrade prevents cross-site WebSocket hijacking.
    if !app.http_options().origin_allowed(origin, host) {
        return StatusCode::FORBIDDEN.into_response();
    }
    // Blitnoï's session protocol alone: Streamlit's is not served.
    if subprotocol(&headers, 0).as_deref() != Some(PROTOCOL) {
        return StatusCode::BAD_REQUEST.into_response();
    }
    let client = client_context(
        &headers,
        &extensions,
        forwarded,
        host,
        app.http_options().gateway.as_deref(),
    );
    let signed = extensions.get::<GatewayViewer>().map(|viewer| &viewer.0);
    let Some(user_info) = viewer_of_connection(&app, &runner, &headers, &client, signed).await
    else {
        return (StatusCode::UNAUTHORIZED, "Unauthorized").into_response();
    };
    let existing_session_id = subprotocol(&headers, 2);
    // Overloaded, the app takes no new browser, but a browser that names a
    // session this process has keeps it (FR-13): one connected, parked, or
    // evicted, which the restore below takes out of the evicted ones.
    let reconnecting = existing_session_id
        .as_deref()
        .is_some_and(|id| app.knows_session(id));
    // A session comes back with the proof its Welcome gave: its ticket and
    // its tab (S-32). One in memory whose owner is gone, or none, comes back
    // from its checkpoint.
    let mut restored = None;
    if let Some(id) = existing_session_id.as_deref() {
        let ticket = subprotocol(&headers, 3).unwrap_or_default();
        let tab = subprotocol(&headers, 4).unwrap_or_default();
        let existing = crate::session_replica::authorized(&app, id, &ticket, &tab);
        if existing.is_none() && crate::session_replica::is_replicated(id) {
            return StatusCode::UNAUTHORIZED.into_response();
        }
        if !existing
            .as_ref()
            .is_some_and(|replica| replica.owner_active())
        {
            if existing.is_some()
                && let Some(parked) =
                    tokio::time::timeout(TAKEOVER_TIMEOUT, app.reconnect(id, &user_info))
                        .await
                        .unwrap_or_default()
            {
                drop(parked.outgoing);
                if !parked.session.retire_protocol().await {
                    return StatusCode::SERVICE_UNAVAILABLE.into_response();
                }
            }
            restored = crate::session_checkpoint::restore(
                &app,
                Arc::clone(&runner),
                id.to_owned(),
                user_info.clone(),
                ticket,
                tab,
            )
            .await;
            if restored.is_none() {
                return StatusCode::UNAUTHORIZED.into_response();
            }
        }
    }
    // Overloaded, the app takes no new browser: this one waits outside and
    // comes back, rather than slowing down the sessions under way.
    let admission = if reconnecting {
        None
    } else if app.draining() {
        // A process being replaced takes no new browser: it tries again,
        // and the gateway sends it to the new one
        // (docs/specs/gateway_contract.md, FR-15).
        app.count_drained_session();
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            [(RETRY_AFTER, "1")],
            "The app is restarting: this page connects as soon as it can.",
        )
            .into_response();
    } else if let Some(admission) = app.admit() {
        Some(admission)
    } else {
        app.count_refused_session();
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            [(RETRY_AFTER, "1")],
            "The app is busy: this page connects as soon as it has room.",
        )
            .into_response();
    };
    let max_message_bytes = app.http_options().max_received_bytes().min(
        usize::try_from(
            crate::session_limits::protocol_limits()
                .wire
                .pending_command_bytes,
        )
        .unwrap_or(usize::MAX),
    );
    // Blitnoï's own framing over HTTP/1.1, which alone has the key, with
    // permessage-deflate where the browser offers it and the server has it
    // on. The upgrade is the one `Extensions`, taken before
    // `WebSocketUpgrade`, holds.
    // A browser on the server's own machine has no network to spare: the
    // default leaves its messages as they are, and the option, once set,
    // compresses them too.
    let compresses = app.http_options().websocket_compression
        && (app.http_options().websocket_compression_local
            || !crate::session_payload::is_local(&app, &extensions, &headers));
    let deflate = compresses.then(|| Deflate::negotiate(&headers)).flatten();
    let own = headers
        .get(SEC_WEBSOCKET_KEY)
        .zip(extensions.get::<hyper::upgrade::OnUpgrade>().cloned());
    let serve = move |socket| {
        serve(
            socket,
            app,
            runner,
            existing_session_id,
            client,
            user_info,
            admission,
            restored,
        )
    };
    match own {
        Some((key, on_upgrade)) => ws_deflate::upgrade(
            key,
            Some(HeaderValue::from_static(PROTOCOL)),
            on_upgrade,
            deflate.as_ref(),
            max_message_bytes,
            move |socket| serve(Socket::Deflate(socket)),
        ),
        None => upgrade
            .protocols([PROTOCOL])
            .max_message_size(max_message_bytes)
            .max_frame_size(max_message_bytes)
            .read_buffer_size(READ_BUFFER_BYTES)
            .on_upgrade(move |socket| serve(Socket::Plain(socket))),
    }
}

/// Who the viewer of a connection is, which the session keeps, as in
/// Streamlit: the auth cookie counts only for a connection that carries the
/// token of the XSRF cookie, from a page with an origin. `None` for no one
/// behind the gate: the cookie that let the handshake in is not enough, as
/// a connection without the XSRF token would run as no one, out of reach of
/// the recheck that closes the sessions of ended sign-ins.
async fn viewer_of_connection(
    app: &App,
    runner: &Arc<dyn ScriptRunner>,
    headers: &HeaderMap,
    client: &ClientContext,
    signed: Option<&Arc<crate::gateway::Viewer>>,
) -> Option<String> {
    // The viewer the gateway signed: the runner is not asked
    // (docs/specs/gateway_contract.md, FR-2, FR-7).
    if let Some(viewer) = signed {
        let anonymous = !viewer.signed_in();
        return (!(app.http_options().auth_required && anonymous))
            .then(|| viewer.user_info.clone());
    }
    let cookie_trusted = app.xsrf_protection()
        && headers
            .get(ORIGIN)
            .and_then(|origin| origin.to_str().ok())
            .is_some_and(|origin| !origin.is_empty())
        && xsrf::is_valid_token(subprotocol(headers, 1).as_deref(), headers);
    if !app.http_options().trusted_user_headers
        && (!cookie_trusted || !crate::auth::has_user_cookie(headers))
    {
        return (!app.http_options().auth_required).then(|| "{}".to_owned());
    }
    let runner = Arc::clone(runner);
    let client_headers = client.headers.clone();
    let user_info =
        tokio::task::spawn_blocking(move || runner.user_info(&client_headers, cookie_trusted))
            .await
            .unwrap_or_else(|_| "{}".to_owned());
    let anonymous = crate::script::viewer_key(&user_info).is_none();
    (!(app.http_options().auth_required && anonymous)).then_some(user_info)
}

fn latin1(bytes: &[u8]) -> String {
    bytes.iter().copied().map(char::from).collect()
}

/// An entry of the subprotocols, which the frontend fills with the
/// subprotocol itself, the XSRF token, and the session it comes back to,
/// with its ticket and tab.
fn subprotocol(headers: &HeaderMap, index: usize) -> Option<String> {
    let protocols = headers.get(SEC_WEBSOCKET_PROTOCOL)?.to_str().ok()?;
    let entry = protocols.split(',').nth(index)?.trim();
    (!entry.is_empty()).then(|| entry.to_owned())
}

/// Closes a connection the server has no room for: the browser tries again.
pub(crate) async fn refuse(mut socket: Socket, reason: &'static str) {
    let frame = CloseFrame {
        code: TRY_AGAIN_LATER,
        reason: reason.into(),
    };
    // The browser may already be gone, and the connection ends either way.
    drop(socket.send(Message::Close(Some(frame))).await);
}

#[expect(
    clippy::too_many_arguments,
    reason = "what the handshake found, handed over at once"
)]
async fn serve(
    socket: Socket,
    app: Arc<App>,
    runner: Arc<dyn ScriptRunner>,
    existing_session_id: Option<String>,
    client: ClientContext,
    user_info: String,
    admission: Option<Admission>,
    restored: Option<ResumeDelivery>,
) {
    let existing = if let Some(restored) = restored {
        restored.take()
    } else {
        match &existing_session_id {
            // The connection that has the session may be busy with a slow
            // browser: this one does not wait for it forever.
            Some(session_id) => {
                tokio::time::timeout(TAKEOVER_TIMEOUT, app.reconnect(session_id, &user_info))
                    .await
                    .unwrap_or_default()
            }
            None => None,
        }
    };
    // A browser that named a session it does not get back has lost the
    // viewer's state (docs/specs/speci_issue_1628.md, FR-1).
    let expired = existing.is_none() && existing_session_id.is_some();
    let client = ClientContext {
        user_info: user_info.clone(),
        ..client
    };
    let reconnected = existing.is_some();
    // A browser let in as a reconnection that gets no session back starts
    // a new one: it takes its place against `maxSessions` now, or waits
    // outside.
    let admission = match admission {
        None if !reconnected => {
            let Some(admitted) = app.admit() else {
                app.count_refused_session();
                return refuse(socket, "").await;
            };
            Some(admitted)
        }
        admission => admission,
    };
    // Told of an expired session before the browser's first message, which
    // starts the first run.
    let expiry_runner = expired.then(|| Arc::clone(&runner));
    let Parked { session, outgoing } = if let Some(existing) = existing {
        existing
    } else {
        let Ok(replica) = crate::session_replica::Replica::new(&app) else {
            app.count_refused_session();
            return refuse(socket, "resource_exhausted").await;
        };
        let replica = Arc::new(replica);
        // Queued messages are already encoded: a `ForwardMsg` takes 1.6 KB in
        // memory, and the channel allocates its slots 32 at a time.
        let (outbox, outgoing) = mpsc::channel(OUTBOX_CAPACITY);
        let output = crate::session_output::Output::replicated(outbox, Arc::clone(&replica));
        let id = Arc::from(format!("s1.{}", uuid::Uuid::new_v4()));
        let session = Session::start_output(Arc::clone(&app), runner, output, Some(id))
            .following_shared_state();
        crate::session_replica::register(Arc::clone(session.id()), &replica);
        Parked { session, outgoing }
    };
    session.set_client(client);
    if let Some(expiry) = expiry_runner {
        let id = Arc::clone(session.id());
        // The session goes on whether the runner's hook ran to its end or not.
        drop(tokio::task::spawn_blocking(move || expiry.mark_expired(&id)).await);
    }
    crate::session_ws::serve(
        socket,
        app,
        session,
        outgoing,
        admission,
        reconnected,
        user_info,
    )
    .await;
}

/// The next time to ping the browser; never when pings are off.
pub(crate) async fn next_ping(pings: &mut Option<Interval>) {
    match pings {
        Some(pings) => {
            pings.tick().await;
        }
        None => std::future::pending().await,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_session_to_resume_comes_third() {
        let session = |value: &'static str| {
            let mut headers = HeaderMap::new();
            headers.insert(SEC_WEBSOCKET_PROTOCOL, HeaderValue::from_static(value));
            subprotocol(&headers, 2)
        };

        assert_eq!(
            session("blitnoi.session.v1, token, abc"),
            Some("abc".to_owned())
        );
        assert_eq!(
            session("blitnoi.session.v1, , abc, ticket, tab"),
            Some("abc".to_owned())
        );
        assert_eq!(session("blitnoi.session.v1, token"), None);
        assert_eq!(session("blitnoi.session.v1, token, "), None);
    }
}
