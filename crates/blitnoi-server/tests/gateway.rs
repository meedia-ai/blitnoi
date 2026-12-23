// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The runtime behind a gateway (`docs/specs/gateway_contract.md`): the
//! assertion checked before the router, and the control endpoint.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    clippy::indexing_slicing,
    reason = "a test: a failure is the report"
)]

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use axum::Router;
use axum::body::{Body, Bytes};
use axum::http::{Request, StatusCode};
use base64::Engine as _;
use base64::engine::general_purpose::{STANDARD, URL_SAFE_NO_PAD};
use blitnoi_server::{App, Assets, Gateway, GatewayConfig, HttpOptions, ScriptRun, router};
use ring::rand::SystemRandom;
use ring::signature::{Ed25519KeyPair, KeyPair as _};
use tokio::net::TcpListener;
use tokio_tungstenite::connect_async;
use tokio_tungstenite::tungstenite::client::IntoClientRequest as _;
use tokio_tungstenite::tungstenite::http::HeaderValue;
use tower::ServiceExt as _;

const TOKEN: &str = "control-token";

fn nothing(_run: ScriptRun) {}

fn key_pair() -> (Ed25519KeyPair, String) {
    let document = Ed25519KeyPair::generate_pkcs8(&SystemRandom::new()).unwrap();
    let pair = Ed25519KeyPair::from_pkcs8(document.as_ref()).unwrap();
    let mut der = vec![
        0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00,
    ];
    der.extend_from_slice(pair.public_key().as_ref());
    let pem = format!(
        "-----BEGIN PUBLIC KEY-----\n{}\n-----END PUBLIC KEY-----\n",
        STANDARD.encode(der)
    );
    (pair, pem)
}

fn sign(pair: &Ed25519KeyPair, audience: &str) -> String {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs();
    let header = serde_json::json!({"alg": "EdDSA"});
    let claims = serde_json::json!({
        "iss": "https://gateway.test", "aud": audience, "iat": now, "exp": now.saturating_add(60),
        "sub": "alice", "roles": ["analyst"],
    });
    let signed = format!(
        "{}.{}",
        URL_SAFE_NO_PAD.encode(header.to_string()),
        URL_SAFE_NO_PAD.encode(claims.to_string())
    );
    let signature = pair.sign(signed.as_bytes());
    format!("{signed}.{}", URL_SAFE_NO_PAD.encode(signature.as_ref()))
}

fn app(pem: &str, required: bool, allowed_hosts: Vec<String>) -> App {
    let gateway = Gateway::new(GatewayConfig {
        public_keys: pem.to_owned(),
        issuer: "https://gateway.test".to_owned(),
        audience: "sales".to_owned(),
        header: "X-Blitnoi-Assertion".to_owned(),
        required,
        control_token: Some(TOKEN.to_owned()),
        login_url: None,
    })
    .unwrap();
    App::new("app.py").with_http_options(HttpOptions {
        allowed_hosts,
        gateway: Some(Arc::new(gateway)),
        ..HttpOptions::default()
    })
}

fn served(app: App) -> Router {
    let assets = Assets::from_files([("index.html".to_owned(), Bytes::from_static(b"<html/>"))]);
    router(assets, app, nothing)
}

async fn status(router: &Router, path: &str, headers: &[(&str, &str)]) -> StatusCode {
    let mut request = Request::get(path).header("host", "127.0.0.1:8501");
    for (name, value) in headers {
        request = request.header(*name, *value);
    }
    router
        .clone()
        .oneshot(request.body(Body::empty()).unwrap())
        .await
        .unwrap()
        .status()
}

async fn post(router: &Router, path: &str, token: &str) -> (StatusCode, serde_json::Value) {
    let request = Request::post(path)
        .header("host", "127.0.0.1:8501")
        .header("authorization", format!("Bearer {token}"))
        .body(Body::empty())
        .unwrap();
    let response = router.clone().oneshot(request).await.unwrap();
    let status = response.status();
    let body = axum::body::to_bytes(response.into_body(), 1 << 20)
        .await
        .unwrap();
    (
        status,
        serde_json::from_slice(&body).unwrap_or(serde_json::Value::Null),
    )
}

#[tokio::test]
async fn required_refuses_what_went_around_the_gateway() {
    let (pair, pem) = key_pair();
    let router = served(app(&pem, true, Vec::new()));
    let token = sign(&pair, "sales");
    let signed = [("x-blitnoi-assertion", token.as_str())];
    for path in [
        "/",
        "/static/app.js",
        "/media/a.png",
        "/_stcore/host-config",
    ] {
        assert_eq!(
            status(&router, path, &[]).await,
            StatusCode::UNAUTHORIZED,
            "{path} without an assertion"
        );
    }
    assert_eq!(
        status(&router, "/", &signed).await,
        StatusCode::OK,
        "signed"
    );
    let other = sign(&pair, "stock");
    assert_eq!(
        status(&router, "/", &[("x-blitnoi-assertion", other.as_str())]).await,
        StatusCode::UNAUTHORIZED,
        "another app's"
    );
    for path in ["/_stcore/health", "/healthz", "/_stcore/metrics"] {
        assert_eq!(
            status(&router, path, &[]).await,
            StatusCode::OK,
            "{path} needs none"
        );
    }
    assert_eq!(
        status(
            &router,
            "/_blitnoi/control/status",
            &[("authorization", "Bearer control-token")]
        )
        .await,
        StatusCode::OK,
        "the control endpoint has its token"
    );
}

#[tokio::test]
async fn without_required_only_an_invalid_assertion_is_refused() {
    let (pair, pem) = key_pair();
    let router = served(app(&pem, false, Vec::new()));
    assert_eq!(status(&router, "/", &[]).await, StatusCode::OK, "no header");
    let other = sign(&pair, "stock");
    assert_eq!(
        status(&router, "/", &[("x-blitnoi-assertion", other.as_str())]).await,
        StatusCode::UNAUTHORIZED,
        "an invalid one is no anonymous viewer"
    );
}

#[tokio::test]
async fn the_control_endpoint_answers_its_token_whatever_the_host() {
    let (_, pem) = key_pair();
    let router = served(app(&pem, true, vec!["apps.example.org".to_owned()]));
    assert_eq!(
        status(&router, "/_blitnoi/control/status", &[]).await,
        StatusCode::UNAUTHORIZED,
        "no token"
    );
    assert_eq!(
        status(
            &router,
            "/_blitnoi/control/status",
            &[("authorization", "Bearer wrong")]
        )
        .await,
        StatusCode::UNAUTHORIZED,
        "another token"
    );
    assert_eq!(
        status(
            &router,
            "/_blitnoi/control/status",
            &[("authorization", "Bearer control-token")]
        )
        .await,
        StatusCode::OK,
        "by the process's address"
    );
    assert_eq!(
        status(&router, "/", &[]).await,
        StatusCode::FORBIDDEN,
        "the app itself keeps to its hosts"
    );
    let (drained, body) = post(&router, "/_blitnoi/control/drain", TOKEN).await;
    assert_eq!(
        (drained, body),
        (StatusCode::OK, serde_json::json!({"draining": true})),
        "drained"
    );
}

#[tokio::test]
async fn a_check_of_the_script_answers_the_token_alone() {
    let (_pair, pem) = key_pair();
    let router = served(app(&pem, true, Vec::new()));
    let (refused, _) = post(&router, "/_blitnoi/control/check", "another").await;
    assert_eq!(refused, StatusCode::UNAUTHORIZED);
    // No assertion: a viewer who is not signed in; this runner raises nothing.
    let (checked, body) = post(&router, "/_blitnoi/control/check", TOKEN).await;
    assert_eq!(checked, StatusCode::OK);
    assert_eq!(body, serde_json::json!({"ok": true}));
    let without = served(App::new("app.py"));
    let (missing, _) = post(&without, "/_blitnoi/control/check", TOKEN).await;
    assert_eq!(missing, StatusCode::NOT_FOUND);
}

#[tokio::test]
async fn without_a_token_there_is_no_endpoint() {
    let router = served(App::new("app.py"));
    assert_eq!(
        status(
            &router,
            "/_blitnoi/control/status",
            &[("authorization", "Bearer control-token")]
        )
        .await,
        StatusCode::NOT_FOUND,
        "404, as any path Blitnoï does not serve"
    );
}

#[tokio::test]
async fn a_draining_app_turns_new_browsers_away() {
    let (pair, pem) = key_pair();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr: SocketAddr = listener.local_addr().unwrap();
    let router = served(app(&pem, true, Vec::new()));
    let (drained, _) = post(&router, "/_blitnoi/control/drain", TOKEN).await;
    assert_eq!(drained, StatusCode::OK, "drained");
    tokio::spawn(async move {
        axum::serve(
            listener,
            router.into_make_service_with_connect_info::<SocketAddr>(),
        )
        .await
        .unwrap();
    });
    let mut request = format!("ws://{addr}/_blitnoi/session")
        .into_client_request()
        .unwrap();
    let headers = request.headers_mut();
    headers.insert(
        "sec-websocket-protocol",
        HeaderValue::from_static("blitnoi.session.v1"),
    );
    headers.insert(
        "origin",
        HeaderValue::from_str(&format!("http://{addr}")).unwrap(),
    );
    headers.insert(
        "x-blitnoi-assertion",
        HeaderValue::from_str(&sign(&pair, "sales")).unwrap(),
    );
    let refused = connect_async(request).await.unwrap_err();
    let tokio_tungstenite::tungstenite::Error::Http(response) = refused else {
        panic!("expected an HTTP refusal, got {refused:?}");
    };
    assert_eq!(
        response.status(),
        StatusCode::SERVICE_UNAVAILABLE,
        "a new browser waits"
    );
    assert_eq!(
        response.headers()["retry-after"],
        "1",
        "and tries again in a second"
    );
}
