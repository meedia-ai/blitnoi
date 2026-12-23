// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Content hashes identify data; a live session grant authorizes every reuse.
//!
//! What a page references rather than holds, tables in Arrow and chart
//! specifications above the inline limit, goes compressed to a browser that
//! takes it: such content shrinks two to four times, and it is most of what
//! a data app sends. A content is compressed once, by its first viewer, for
//! every session that shows it, at a quality that costs less than the bytes
//! it saves take on any network but the fastest. A browser on the server's
//! own machine, reached without a proxy, gets the content as it is: there
//! compression would cost time and save no network. The compressed answer
//! has no `Content-Length`: the frontend checks that header against the size
//! of the content, which is what it reads, not what travels.
use crate::PayloadCachePolicy;
use crate::assets::Encoding;
use crate::script::ScriptRunner;
use crate::session::App;
use axum::body::Body;
use axum::extract::{ConnectInfo, Path, State};
use axum::http::header::{
    ACCEPT_ENCODING, ACCEPT_RANGES, CACHE_CONTROL, CONTENT_ENCODING, CONTENT_LENGTH, CONTENT_RANGE,
    CONTENT_TYPE, ETAG, IF_NONE_MATCH, IF_RANGE, RANGE, VARY,
};
use axum::http::{Extensions, HeaderMap, HeaderValue, Method, StatusCode};
use axum::response::{IntoResponse as _, Response};
use blitnoi_delta::Blob;
use bytes::Bytes;
use std::convert::Infallible;
use std::io::Write as _;
use std::net::SocketAddr;
use std::ops::Range;
use std::sync::Arc;

/// Smaller contents gain too little from compression to be worth it.
const MIN_ENCODED_BYTES: usize = 1024;
/// Fast settings: the content is compressed while its first viewer waits.
/// Brotli at 2 takes an Arrow table of 10,000 rows from 453 KiB to 119 KiB
/// in 2.3 ms, and one of 8.9 MiB to 4.3 MiB in 40 ms; quality 4 gains one
/// percent for twice the time, and 1 loses a fifth for none. Gzip at 1 is
/// twice as fast as at 2 for 2 % more bytes (`benchmark_payload_compression`).
const BROTLI_QUALITY: i32 = 2;
const BROTLI_WINDOW: i32 = 22;
const GZIP_LEVEL: u32 = 1;
/// A content at least this large is tried on a sample first: random
/// numbers, or data compressed already, would cost the whole pass for
/// nothing.
const SAMPLED_BYTES: usize = 256 * 1024;
const SAMPLE_BYTES: usize = 32 * 1024;
static PRECOMPRESS_SLOTS: std::sync::LazyLock<tokio::sync::Semaphore> =
    std::sync::LazyLock::new(|| tokio::sync::Semaphore::new(4));

/// Starts compressing a large external payload in Brotli while its `Update`
/// travels to a remote browser, so the follow-up `GET /_blitnoi/blob/...`
/// finds `blob.encoded(0)` ready without waiting after the network round trip.
pub(crate) fn precompress(blob: &Arc<Blob>) {
    if blob.bytes.len() < MIN_ENCODED_BYTES || blob.encoded(0).is_some() {
        return;
    }
    let Ok(permit) = PRECOMPRESS_SLOTS.try_acquire() else {
        return;
    };
    permit.forget();
    let shared = Arc::clone(blob);
    drop(tokio::task::spawn_blocking(move || {
        let _encoded = shared.encoded_with(0, |content| compress(content, Encoding::Brotli));
        PRECOMPRESS_SLOTS.add_permits(1);
    }));
}

pub(crate) async fn payload(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    Path((scope, hash)): Path<(String, String)>,
    method: Method,
    headers: HeaderMap,
    extensions: Extensions,
) -> Response {
    let Some(blob) = authorized_payload(&app, &runner, &scope, &hash, &headers).await else {
        return (
            StatusCode::NOT_FOUND,
            [(CACHE_CONTROL, "no-store")],
            "Content unavailable",
        )
            .into_response();
    };
    let encoded = if is_local(&app, &extensions, &headers) {
        None
    } else {
        encoded(&blob, &method, &headers).await
    };
    content_response(
        blob.transfer(),
        encoded,
        &hash,
        &method,
        &headers,
        app.http_options().payload_cache_policy,
        app.http_options().payload_cache_max_age_secs,
    )
}

/// Whether the request comes from the server's own machine, with nothing
/// that tells of a proxy in between: a browser beside the server, as while
/// an app is written, or in a desktop bundle.
pub(crate) fn is_local(app: &App, extensions: &Extensions, headers: &HeaderMap) -> bool {
    // The proxy of `st.App` is on the loopback, and its browsers anywhere.
    !app.http_options().forwarded_client_ip && is_direct_loopback(extensions, headers)
}

fn is_direct_loopback(extensions: &Extensions, headers: &HeaderMap) -> bool {
    extensions
        .get::<ConnectInfo<SocketAddr>>()
        .is_some_and(|ConnectInfo(peer)| peer.ip().to_canonical().is_loopback())
        && !["forwarded", "x-forwarded-for", "x-real-ip", "via"]
            .iter()
            .any(|forwarding| headers.contains_key(*forwarding))
}

/// The content compressed for this request, when the browser takes an
/// encoding, asks for the whole content, and the encoding makes it smaller.
async fn encoded(
    blob: &Arc<Blob>,
    method: &Method,
    headers: &HeaderMap,
) -> Option<(Encoding, Bytes)> {
    if method != Method::GET || headers.contains_key(RANGE) || blob.bytes.len() < MIN_ENCODED_BYTES
    {
        return None;
    }
    let encoding = headers
        .get(ACCEPT_ENCODING)
        .and_then(|value| value.to_str().ok())
        .and_then(Encoding::accepted)?;
    let slot = match encoding {
        Encoding::Brotli => 0,
        Encoding::Gzip => 1,
    };
    let made = if let Some(made) = blob.encoded(slot) {
        made.clone()
    } else {
        // Off the server's own threads: megabytes take milliseconds.
        let shared = Arc::clone(blob);
        tokio::task::spawn_blocking(move || {
            shared
                .encoded_with(slot, |content| compress(content, encoding))
                .cloned()
        })
        .await
        .ok()
        .flatten()?
    };
    (!made.is_empty()).then_some((encoding, made))
}

/// `content` in `encoding`; empty when that does not make it a tenth
/// smaller, which a sample tells of a large content.
fn compress(content: &[u8], encoding: Encoding) -> Bytes {
    let worth = |compressed: &[u8], plain: &[u8]| {
        compressed.len().saturating_mul(10) < plain.len().saturating_mul(9)
    };
    let encode = |data: &[u8]| match encoding {
        Encoding::Brotli => brotli_compress(data),
        Encoding::Gzip => gzip_compress(data),
    };
    if content.len() >= SAMPLED_BYTES {
        // From the middle: a table's start is its schema, which compresses
        // whatever its columns hold.
        let start = content.len().saturating_sub(SAMPLE_BYTES) >> 1;
        let sample = content
            .get(start..start.saturating_add(SAMPLE_BYTES))
            .unwrap_or(content);
        if !encode(sample).is_ok_and(|compressed| worth(&compressed, sample)) {
            return Bytes::new();
        }
    }
    match encode(content) {
        Ok(compressed) if worth(&compressed, content) => Bytes::from(compressed.into_boxed_slice()),
        _ => Bytes::new(),
    }
}

fn brotli_compress(data: &[u8]) -> std::io::Result<Vec<u8>> {
    let params = brotli::enc::BrotliEncoderParams {
        quality: BROTLI_QUALITY,
        lgwin: BROTLI_WINDOW,
        size_hint: data.len(),
        ..Default::default()
    };
    let mut out = Vec::with_capacity(data.len() >> 2);
    brotli::BrotliCompress(&mut &*data, &mut out, &params)?;
    Ok(out)
}

fn gzip_compress(data: &[u8]) -> std::io::Result<Vec<u8>> {
    let mut encoder = flate2::write::GzEncoder::new(
        Vec::with_capacity(data.len() >> 2),
        flate2::Compression::new(GZIP_LEVEL),
    );
    encoder.write_all(data)?;
    encoder.finish()
}

/// Conditional and partial responses are considered only after authorization.
///
/// `encoded` is the content compressed, for a request that takes it: it
/// goes instead of `bytes`, under an entity tag of its own, without a
/// length, since the frontend reads `Content-Length` as the content's size.
fn content_response(
    bytes: Bytes,
    encoded: Option<(Encoding, Bytes)>,
    hash: &str,
    method: &Method,
    headers: &HeaderMap,
    policy: PayloadCachePolicy,
    max_age: u32,
) -> Response {
    let etag = format!("\"{hash}\"");
    // The content under any of its encodings is the same content.
    let names_content = |tag: &str| {
        tag == etag
            || [Encoding::Brotli, Encoding::Gzip]
                .iter()
                .any(|encoding| tag == format!("\"{hash}-{}\"", encoding.name()))
    };
    let matched = headers
        .get(IF_NONE_MATCH)
        .and_then(|h| h.to_str().ok())
        .is_some_and(|value| {
            value.split(',').any(|tag| {
                let tag = tag.trim();
                names_content(tag.strip_prefix("W/").unwrap_or(tag)) || tag == "*"
            })
        });
    let size = bytes.len();
    let range = if method == Method::GET
        && !matched
        && headers
            .get(IF_RANGE)
            .is_none_or(|value| value.as_bytes() == etag.as_bytes())
    {
        headers
            .get(RANGE)
            .and_then(|h| h.to_str().ok())
            .map_or(Ok(None), |h| byte_range(h, size))
    } else {
        Ok(None)
    };
    let mut response = if matched {
        StatusCode::NOT_MODIFIED.into_response()
    } else {
        match range {
            Err(()) => {
                let mut response = StatusCode::RANGE_NOT_SATISFIABLE.into_response();
                response
                    .headers_mut()
                    .insert(CONTENT_RANGE, ascii_header(&format!("bytes */{size}")));
                response
            }
            Ok(Some(range)) => {
                let value = format!(
                    "bytes {}-{}/{size}",
                    range.start,
                    range.end.saturating_sub(1)
                );
                let mut response =
                    (StatusCode::PARTIAL_CONTENT, bytes.slice(range)).into_response();
                response
                    .headers_mut()
                    .insert(CONTENT_RANGE, ascii_header(&value));
                response
            }
            Ok(None) if method == Method::HEAD => {
                let mut response = StatusCode::OK.into_response();
                response
                    .headers_mut()
                    .insert(CONTENT_LENGTH, HeaderValue::from(size));
                response
            }
            Ok(None) => match &encoded {
                // A stream, which has no length to announce.
                Some((_, compressed)) => {
                    let compressed = compressed.clone();
                    Body::from_stream(futures_util::stream::once(async move {
                        Ok::<_, Infallible>(compressed)
                    }))
                    .into_response()
                }
                None => bytes.into_response(),
            },
        }
    };
    let whole = response.status() == StatusCode::OK && method == Method::GET;
    let encoding = encoded
        .filter(|_| whole || matched)
        .map(|(encoding, _)| encoding);
    let etag = encoding.map_or(etag, |encoding| format!("\"{hash}-{}\"", encoding.name()));
    let response_headers = response.headers_mut();
    if let Some(encoding) = encoding.filter(|_| whole) {
        response_headers.insert(CONTENT_ENCODING, HeaderValue::from_static(encoding.name()));
    }
    insert_cache_headers(response_headers, policy, max_age);
    response_headers.insert(
        CONTENT_TYPE,
        HeaderValue::from_static("application/x-protobuf"),
    );
    if encoding.is_none() {
        // Ranges are of the content as it is.
        response_headers.insert(ACCEPT_RANGES, HeaderValue::from_static("bytes"));
    }
    response_headers.insert(
        "x-content-type-options",
        HeaderValue::from_static("nosniff"),
    );
    response_headers.insert(ETAG, ascii_header(&etag));
    response
}

/// Who may keep the answer, and what it varies with.
fn insert_cache_headers(headers: &mut HeaderMap, policy: PayloadCachePolicy, max_age: u32) {
    let cache_control = match policy {
        PayloadCachePolicy::Private => "private, no-cache".to_owned(),
        PayloadCachePolicy::Sensitive => "no-store".to_owned(),
        PayloadCachePolicy::Public => format!("public, max-age={max_age}, immutable"),
        PayloadCachePolicy::PrivateFresh => format!("private, max-age={max_age}, immutable"),
    };
    headers.insert(CACHE_CONTROL, ascii_header(&cache_control));
    headers.insert(
        VARY,
        HeaderValue::from_static(if policy == PayloadCachePolicy::Public {
            "Accept-Encoding"
        } else {
            "Accept-Encoding, Cookie, Authorization, X-Blitnoi-Session, X-Blitnoi-Ticket, X-Blitnoi-Tab"
        }),
    );
}

/// A header value of numbers, quotes and plain words; the hash in an `ETag`
/// was validated as such.
fn ascii_header(text: &str) -> HeaderValue {
    #[expect(
        clippy::expect_used,
        reason = "visible ASCII is always a valid header value"
    )]
    HeaderValue::from_str(text).expect("visible ASCII")
}

// Support a single byte range, including suffix/open-ended requests. Ignoring
// multipart and unknown units is permitted by RFC 9110 and avoids amplification.
fn byte_range(value: &str, size: usize) -> Result<Option<Range<usize>>, ()> {
    let Some(value) = value.strip_prefix("bytes=") else {
        return Ok(None);
    };
    if value.contains(',') {
        return Ok(None);
    }
    let (start, end) = value.trim().split_once('-').ok_or(())?;
    let integer = |text: &str| -> Result<usize, ()> {
        if text.is_empty() || !text.bytes().all(|c| c.is_ascii_digit()) {
            return Err(());
        }
        #[expect(
            clippy::map_err_ignore,
            reason = "a range that does not parse is refused whole, whatever the reason"
        )]
        text.parse().map_err(|_| ())
    };
    if size == 0 {
        return Err(());
    }
    if start.is_empty() {
        let suffix = integer(end)?;
        if suffix == 0 {
            return Err(());
        }
        return Ok(Some(size.saturating_sub(suffix)..size));
    }
    let start = integer(start)?;
    // `size` is not zero here.
    let last = if end.is_empty() {
        size.saturating_sub(1)
    } else {
        integer(end)?.min(size.saturating_sub(1))
    };
    if start >= size || last < start {
        return Err(());
    }
    Ok(Some(start..last.saturating_add(1)))
}

async fn authorized_payload(
    app: &Arc<App>,
    runner: &Arc<dyn ScriptRunner>,
    scope: &str,
    hash: &str,
    headers: &HeaderMap,
) -> Option<Arc<Blob>> {
    if scope.len() > 128 || hash.len() != 64 || !hash.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return None;
    }
    let replica = authorized_replica(app, runner, scope, headers, true).await?;
    let state = replica.lock();
    if state.tree.revision().epoch != scope || state.fault.is_some() {
        return None;
    }
    let blob = state
        .tree
        .payload(hash)
        .or_else(|| state.snapshot.as_ref()?.lease.payload(hash))
        .or_else(|| state.chunks.payload(hash, &state.tree, replica.now()))?;
    drop(state);
    Some(blob)
}

pub(crate) async fn authorized_replica(
    app: &Arc<App>,
    runner: &Arc<dyn ScriptRunner>,
    scope: &str,
    headers: &HeaderMap,
    allow_public: bool,
) -> Option<Arc<crate::session_replica::Replica>> {
    if scope.len() > 128 {
        return None;
    }
    let replica =
        if allow_public && app.http_options().payload_cache_policy == PayloadCachePolicy::Public {
            crate::session_replica::public_scope(app, scope)?
        } else {
            let header = |name: &str| headers.get(name)?.to_str().ok();
            let id = header("x-blitnoi-session")?;
            let replica = crate::session_replica::authorized(
                app,
                id,
                header("x-blitnoi-ticket")?,
                header("x-blitnoi-tab")?,
            )?;
            let expected = crate::session::viewer_key_of_session(id);
            let viewer = crate::auth::viewer_of_request(
                runner,
                app.http_options().gateway.as_deref(),
                app.http_options().trusted_user_headers,
                headers,
            )
            .await;
            if viewer != expected || (app.http_options().auth_required && viewer.is_none()) {
                return None;
            }
            replica
        };
    if !replica.owner_active() {
        return None;
    }
    let state = replica.lock();
    if state.tree.revision().epoch != scope || state.fault.is_some() {
        return None;
    }
    drop(state);
    Some(replica)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ranges_and_conditions_follow_http_semantics() {
        assert_eq!(byte_range("bytes=2-4", 10), Ok(Some(2..5)));
        assert_eq!(byte_range("bytes=8-999", 10), Ok(Some(8..10)));
        assert_eq!(byte_range("bytes=8-", 10), Ok(Some(8..10)));
        assert_eq!(byte_range("bytes=-4", 10), Ok(Some(6..10)));
        assert_eq!(byte_range("bytes=-40", 10), Ok(Some(0..10)));
        for invalid in [
            "bytes=10-",
            "bytes=-0",
            "bytes=5-2",
            "bytes=+1-2",
            "bytes=a-3",
        ] {
            assert_eq!(byte_range(invalid, 10), Err(()));
        }
        assert_eq!(byte_range("bytes=0-1,4-5", 10), Ok(None));
        let mut headers = HeaderMap::new();
        headers.insert(RANGE, HeaderValue::from_static("bytes=2-4"));
        let response = |method: &Method, h: &HeaderMap| {
            content_response(
                Bytes::from_static(b"0123456789"),
                None,
                "hash",
                method,
                h,
                PayloadCachePolicy::Private,
                300,
            )
        };
        let partial = response(&Method::GET, &headers);
        assert_eq!(partial.status(), StatusCode::PARTIAL_CONTENT);
        assert_eq!(partial.headers()[CONTENT_RANGE], "bytes 2-4/10");
        let head = response(&Method::HEAD, &headers);
        assert_eq!(head.status(), StatusCode::OK);
        assert_eq!(head.headers()[CONTENT_LENGTH], "10");
        headers.insert(IF_RANGE, HeaderValue::from_static("W/\"hash\""));
        assert_eq!(response(&Method::GET, &headers).status(), StatusCode::OK);
        headers.insert(IF_NONE_MATCH, HeaderValue::from_static("W/\"hash\""));
        assert_eq!(
            response(&Method::GET, &headers).status(),
            StatusCode::NOT_MODIFIED
        );
    }

    #[test]
    fn content_is_compressed_when_it_shrinks() {
        let table: Vec<u8> = (0..40_000_u32)
            .flat_map(|n| (n >> 3).to_le_bytes())
            .collect();
        for encoding in [Encoding::Brotli, Encoding::Gzip] {
            let compressed = compress(&table, encoding);
            assert!(!compressed.is_empty());
            assert!(compressed.len().saturating_mul(2) < table.len());
            let mut plain = Vec::new();
            match encoding {
                Encoding::Brotli => {
                    brotli::BrotliDecompress(&mut &*compressed, &mut plain).unwrap();
                }
                Encoding::Gzip => {
                    std::io::Read::read_to_end(
                        &mut flate2::read::GzDecoder::new(&*compressed),
                        &mut plain,
                    )
                    .unwrap();
                }
            }
            assert_eq!(plain, table);
        }
        // Noise gains nothing: a small one is tried whole, a large one on
        // a sample.
        let mut state = 0x2545_f491_u32;
        let mut noise = std::iter::repeat_with(|| {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            state.to_le_bytes()[0]
        });
        let small: Vec<u8> = noise.by_ref().take(20_000).collect();
        let large: Vec<u8> = noise.take(SAMPLED_BYTES * 2).collect();
        assert!(compress(&small, Encoding::Brotli).is_empty());
        assert!(compress(&large, Encoding::Gzip).is_empty());
    }

    /// Ratio and speed of each setting on the files named in
    /// `BLITNOI_BENCH_PAYLOADS`, separated by colons, with `cargo test -p
    /// blitnoi-server --release --lib benchmark_payload_compression --
    /// --ignored --nocapture`.
    #[test]
    #[ignore = "a benchmark, run on demand"]
    fn benchmark_payload_compression() {
        let Ok(paths) = std::env::var("BLITNOI_BENCH_PAYLOADS") else {
            return;
        };
        for path in paths.split(':') {
            let data = std::fs::read(path).unwrap();
            println!("{path}: {} bytes", data.len());
            let time = |name: &str, encode: &dyn Fn(&[u8]) -> Vec<u8>| {
                let mut best = std::time::Duration::MAX;
                let mut size = 0;
                for _ in 0..5 {
                    let started = std::time::Instant::now();
                    size = encode(&data).len();
                    best = best.min(started.elapsed());
                }
                println!(
                    "  {name:10} {size:>10} bytes  {:8.2} ms",
                    best.as_secs_f64() * 1e3
                );
            };
            for quality in [0, 1, 2, 3, 4, 5] {
                time(&format!("brotli {quality}"), &|plain| {
                    let params = brotli::enc::BrotliEncoderParams {
                        quality,
                        lgwin: BROTLI_WINDOW,
                        size_hint: plain.len(),
                        ..Default::default()
                    };
                    let mut out = Vec::new();
                    brotli::BrotliCompress(&mut &*plain, &mut out, &params).unwrap();
                    out
                });
            }
            for level in [1, 2, 3, 4, 6] {
                time(&format!("gzip {level}"), &|plain| {
                    let mut encoder =
                        flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::new(level));
                    encoder.write_all(plain).unwrap();
                    encoder.finish().unwrap()
                });
            }
        }
    }

    #[test]
    fn a_browser_beside_the_server_is_local_unless_a_proxy_speaks_for_it() {
        let from = |address: &str| {
            let mut extensions = Extensions::new();
            extensions.insert(ConnectInfo(address.parse::<SocketAddr>().unwrap()));
            extensions
        };
        let mut headers = HeaderMap::new();
        assert!(is_direct_loopback(&from("127.0.0.1:4000"), &headers));
        assert!(is_direct_loopback(&from("[::1]:4000"), &headers));
        assert!(is_direct_loopback(
            &from("[::ffff:127.0.0.1]:4000"),
            &headers
        ));
        assert!(!is_direct_loopback(&from("192.168.1.20:4000"), &headers));
        // Without the peer's address, nothing says the browser is near.
        assert!(!is_direct_loopback(&Extensions::new(), &headers));
        // A proxy on the same machine carries a browser that may be far.
        headers.insert("x-forwarded-for", HeaderValue::from_static("203.0.113.7"));
        assert!(!is_direct_loopback(&from("127.0.0.1:4000"), &headers));
    }

    #[tokio::test]
    async fn a_compressed_answer_announces_its_encoding_and_no_length() {
        let content = Bytes::from(b"0123456789".repeat(400));
        let compressed = compress(&content, Encoding::Brotli);
        let response = |method: &Method, h: &HeaderMap, policy| {
            content_response(
                content.clone(),
                Some((Encoding::Brotli, compressed.clone())),
                "hash",
                method,
                h,
                policy,
                300,
            )
        };
        let mut headers = HeaderMap::new();
        let whole = response(&Method::GET, &headers, PayloadCachePolicy::Private);
        assert_eq!(whole.status(), StatusCode::OK);
        assert_eq!(whole.headers()[CONTENT_ENCODING], "br");
        assert_eq!(whole.headers()[ETAG], "\"hash-br\"");
        assert!(!whole.headers().contains_key(CONTENT_LENGTH));
        assert!(!whole.headers().contains_key(ACCEPT_RANGES));
        assert!(
            whole.headers()[VARY]
                .to_str()
                .unwrap()
                .starts_with("Accept-Encoding, Cookie")
        );
        let body = axum::body::to_bytes(whole.into_body(), usize::MAX)
            .await
            .unwrap();
        assert_eq!(body, compressed);
        assert_eq!(
            response(&Method::GET, &headers, PayloadCachePolicy::Public).headers()[VARY],
            "Accept-Encoding"
        );

        // The browser's copy is still good under either tag.
        for tag in ["\"hash-br\"", "W/\"hash-br\"", "\"hash\"", "\"hash-gzip\""] {
            headers.insert(IF_NONE_MATCH, HeaderValue::from_static(tag));
            let unchanged = response(&Method::GET, &headers, PayloadCachePolicy::Private);
            assert_eq!(unchanged.status(), StatusCode::NOT_MODIFIED);
            assert!(!unchanged.headers().contains_key(CONTENT_ENCODING));
        }
        headers.insert(IF_NONE_MATCH, HeaderValue::from_static("\"other-br\""));
        assert_eq!(
            response(&Method::GET, &headers, PayloadCachePolicy::Private).status(),
            StatusCode::OK
        );
    }
}
