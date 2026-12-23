// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Streamlit's XSRF protection, for the requests that change state outside
//! the WebSocket: file uploads and deletions.
//!
//! As in Streamlit, the server sets a cookie holding a random token, which
//! the frontend reads and sends back in the `X-Xsrftoken` header: another
//! site can make the browser send the cookie, but cannot read it. The token
//! is masked with new random bytes each time it is written (version 2 of the
//! format Tornado introduced), so that it never looks the same twice.

use std::time::{SystemTime, UNIX_EPOCH};

use axum::http::header::COOKIE;
use axum::http::{HeaderMap, HeaderValue};

use crate::options::HttpOptions;

pub(crate) const COOKIE_NAME: &str = "_streamlit_xsrf";
const HEADER_NAME: &str = "x-xsrftoken";
/// The bytes of the tokens made here, and the fewest a token may have: a
/// shorter one, which a cookie set by another site of the same domain could
/// hold, is guessed or forged more easily.
const TOKEN_BYTES: usize = 16;

/// The `Set-Cookie` value for the XSRF cookie, keeping the token and the
/// timestamp of the cookie the request carries, if it is valid; with the
/// `SameSite` attribute of `server.xsrfCookieSameSite`, and `Secure` over
/// HTTPS, behind a proxy that says so too, or with `SameSite=None` or
/// `Partitioned` (`server.xsrfCookiePartitioned`), which browsers drop
/// without it (Streamlit 1.68, #17886).
#[expect(
    clippy::expect_used,
    reason = "the value is made of hexadecimal digits, digits and separators"
)]
pub(crate) fn set_cookie(headers: &HeaderMap, options: &HttpOptions) -> HeaderValue {
    let existing = cookie(headers).and_then(|value| decode(&value));
    let same_site = &options.xsrf_cookie_same_site;
    let partitioned = options.xsrf_cookie_partitioned;
    let over_https = crate::options::forwarded_https(headers);
    let secure = if options.secure_cookies || over_https || same_site == "None" || partitioned {
        "; Secure"
    } else {
        ""
    };
    let partitioned = if partitioned { "; Partitioned" } else { "" };
    let value = format!(
        "{COOKIE_NAME}={}; Path=/; SameSite={same_site}{secure}{partitioned}",
        generate(existing)
    );
    HeaderValue::from_str(&value).expect("XSRF cookies are ASCII")
}

/// Whether the request's `X-Xsrftoken` header holds the token of its XSRF
/// cookie.
pub(crate) fn is_valid_request(headers: &HeaderMap) -> bool {
    let supplied = headers
        .get(HEADER_NAME)
        .and_then(|value| value.to_str().ok());
    validate(supplied, cookie(headers).as_deref())
}

/// Whether `token`, which the frontend sends in the WebSocket subprotocols,
/// is the token of the request's XSRF cookie; as in Streamlit, only then
/// does the connection get the identity of the auth cookie.
pub(crate) fn is_valid_token(token: Option<&str>, headers: &HeaderMap) -> bool {
    validate(token, cookie(headers).as_deref())
}

fn validate(supplied: Option<&str>, cookie: Option<&str>) -> bool {
    let (Some((supplied, _)), Some((expected, _))) =
        (supplied.and_then(decode), cookie.and_then(decode))
    else {
        return false;
    };
    supplied.len() >= TOKEN_BYTES
        && expected.len() >= TOKEN_BYTES
        && constant_time_eq(&supplied, &expected)
}

/// A token string: `2|mask|masked token|timestamp`, in hexadecimal but for
/// the timestamp; a new random token when there is none to keep.
fn generate(existing: Option<(Vec<u8>, i64)>) -> String {
    let (token, timestamp) = existing
        .filter(|(token, _)| token.len() >= TOKEN_BYTES)
        .unwrap_or_else(|| (random::<TOKEN_BYTES>().to_vec(), now()));
    let mask = random::<4>();
    format!(
        "2|{}|{}|{timestamp}",
        hex(&mask),
        hex(&apply_mask(&mask, &token))
    )
}

/// The token and the timestamp of a token string, masked or not.
fn decode(value: &str) -> Option<(Vec<u8>, i64)> {
    let value = value.trim_matches(['"', '\'']);
    if value.is_empty() {
        return None;
    }
    if let Some(parts) = value.strip_prefix("2|") {
        let parts: Vec<&str> = parts.split('|').collect();
        let [mask, masked, timestamp] = parts.as_slice() else {
            return None;
        };
        let mask = unhex(mask)?;
        if mask.len() != 4 {
            return None;
        }
        let timestamp = timestamp.trim().parse().ok()?;
        return Some((apply_mask(&mask, &unhex(masked)?), timestamp));
    }
    // An unmasked token, which has no timestamp.
    let token = unhex(value)?;
    (!token.is_empty()).then(|| (token, now()))
}

/// Each byte XOR-ed with the mask's, in turn, as WebSocket frames are.
fn apply_mask(mask: &[u8], data: &[u8]) -> Vec<u8> {
    data.iter()
        .zip(mask.iter().cycle())
        .map(|(byte, mask)| byte ^ mask)
        .collect()
}

fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0, |diff, (x, y)| diff | (x ^ y)) == 0
}

/// The value of the XSRF cookie the request carries, as Starlette reads
/// cookies: the last one of that name wins.
fn cookie(headers: &HeaderMap) -> Option<String> {
    let cookies = headers.get(COOKIE)?.to_str().ok()?;
    cookies
        .split(';')
        .filter_map(|chunk| chunk.split_once('='))
        .filter(|(name, _)| name.trim() == COOKIE_NAME)
        .map(|(_, value)| value.trim().to_owned())
        .next_back()
}

fn random<const N: usize>() -> [u8; N] {
    let mut bytes = [0; N];
    #[expect(
        clippy::expect_used,
        reason = "a token needs random bytes; without a source the server cannot go on"
    )]
    getrandom::fill(&mut bytes).expect("the system has no source of random bytes");
    bytes
}

fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |elapsed| {
            elapsed.as_secs().try_into().unwrap_or(i64::MAX)
        })
}

#[expect(clippy::indexing_slicing, reason = "a nibble is below 16")]
pub(crate) fn hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut text = String::with_capacity(bytes.len().saturating_mul(2));
    for &byte in bytes {
        text.push(char::from(DIGITS[usize::from(byte >> 4)]));
        text.push(char::from(DIGITS[usize::from(byte & 15)]));
    }
    text
}

fn unhex(text: &str) -> Option<Vec<u8>> {
    if !text.len().is_multiple_of(2) {
        return None;
    }
    text.as_bytes()
        .chunks(2)
        .map(|pair| u8::from_str_radix(std::str::from_utf8(pair).ok()?, 16).ok())
        .collect()
}

#[cfg(test)]
mod tests {
    use std::fmt::Write as _;

    use super::*;

    #[test]
    fn hex_matches_padded_lowercase_formatting_for_every_byte() {
        let bytes: Vec<u8> = (0..=255).collect();
        let expected = bytes.iter().fold(String::new(), |mut text, byte| {
            #[expect(
                clippy::let_underscore_must_use,
                reason = "writing to a String cannot fail"
            )]
            let _ = write!(text, "{byte:02x}");
            text
        });
        assert_eq!(hex(&bytes), expected);
        assert_eq!(hex(&[]), "");
        assert_eq!(hex(&[0, 1, 15, 16, 255]), "00010f10ff");
    }

    fn headers(pairs: &[(&'static str, &str)]) -> HeaderMap {
        let mut headers = HeaderMap::new();
        for (name, value) in pairs {
            headers.insert(*name, HeaderValue::from_str(value).unwrap());
        }
        headers
    }

    #[test]
    fn tokens_are_masked_differently_each_time() {
        let token: Vec<u8> = (1..=16).collect();
        let first = generate(Some((token.clone(), 42)));
        let second = generate(Some((token.clone(), 42)));

        assert!(first.starts_with("2|") && first.ends_with("|42"));
        assert_ne!(first, second);
        assert_eq!(decode(&first), Some((token, 42)));
        assert_eq!(decode(&first), decode(&second));
    }

    #[test]
    fn requests_need_the_token_of_their_cookie() {
        let cookie = generate(None);
        let other = generate(None);
        let cookie_header = format!("a=b; {COOKIE_NAME}={cookie}");

        let valid = headers(&[
            ("cookie", &cookie_header),
            (HEADER_NAME, &generate(decode(&cookie))),
        ]);
        assert!(is_valid_request(&valid));
        let forged = headers(&[("cookie", &cookie_header), (HEADER_NAME, &other)]);
        assert!(!is_valid_request(&forged));
        assert!(!is_valid_request(&headers(&[(HEADER_NAME, &cookie)])));
        assert!(!is_valid_request(&headers(&[("cookie", &cookie_header)])));
    }

    #[test]
    fn unmasked_and_malformed_tokens() {
        assert_eq!(decode("0a0b").map(|(token, _)| token), Some(vec![10, 11]));
        assert_eq!(decode("\"2|00000000|0a|7\""), Some((vec![10], 7)));
        assert_eq!(decode("2|000000|0a|7"), None);
        assert_eq!(decode("2|00000000|0a"), None);
        assert_eq!(decode("xyz"), None);
        assert!(!validate(Some("2|00000000||7"), Some("2|00000000||7")));
        // Short tokens, which no cookie made here holds, are refused.
        assert!(!validate(Some("0a0b"), Some("0a0b")));
        let full = "0a".repeat(TOKEN_BYTES);
        assert!(validate(Some(&full), Some(&full)));
    }

    #[test]
    fn the_cookie_is_secure_behind_a_proxy_over_https() {
        let options = HttpOptions::default();
        let plain = set_cookie(&HeaderMap::new(), &options);
        assert!(!plain.to_str().unwrap().contains("Secure"));
        let proxied = set_cookie(&headers(&[("x-forwarded-proto", "https")]), &options);
        assert!(proxied.to_str().unwrap().ends_with("; Secure"));
        // A short token a request carries is replaced, not kept.
        let short = headers(&[("cookie", &format!("{COOKIE_NAME}=0a0b"))]);
        let renewed = set_cookie(&short, &options);
        let value = renewed.to_str().unwrap();
        let token = value
            .strip_prefix(&format!("{COOKIE_NAME}="))
            .and_then(|rest| rest.split(';').next())
            .unwrap();
        assert_eq!(decode(token).unwrap().0.len(), TOKEN_BYTES);
    }

    #[test]
    fn a_partitioned_cookie_is_secure() {
        let options = HttpOptions {
            xsrf_cookie_same_site: "None".to_owned(),
            xsrf_cookie_partitioned: true,
            ..HttpOptions::default()
        };
        let partitioned = set_cookie(&HeaderMap::new(), &options);
        assert!(
            partitioned
                .to_str()
                .unwrap()
                .ends_with("; Path=/; SameSite=None; Secure; Partitioned")
        );
        // Off by default, as on Streamlit.
        let default = set_cookie(&HeaderMap::new(), &HttpOptions::default());
        assert!(!default.to_str().unwrap().contains("Partitioned"));
        // Secure even where SameSite alone would not ask for it: the server
        // checks nothing of the config, which `blitnoi run` validated.
        let lax = HttpOptions {
            xsrf_cookie_partitioned: true,
            ..HttpOptions::default()
        };
        let lax = set_cookie(&HeaderMap::new(), &lax);
        assert!(
            lax.to_str()
                .unwrap()
                .ends_with("; SameSite=Lax; Secure; Partitioned")
        );
    }

    #[test]
    fn new_cookies_keep_the_token_and_time_they_replace() {
        let old = generate(Some((vec![9; 16], 1_000)));
        let request = headers(&[("cookie", &format!("{COOKIE_NAME}={old}"))]);

        let value = set_cookie(&request, &HttpOptions::default());
        let value = value.to_str().unwrap();

        let token = value
            .strip_prefix(&format!("{COOKIE_NAME}="))
            .and_then(|rest| rest.strip_suffix("; Path=/; SameSite=Lax"))
            .unwrap();
        assert_eq!(decode(token), Some((vec![9; 16], 1_000)));
    }
}
