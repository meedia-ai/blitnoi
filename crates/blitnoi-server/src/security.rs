// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The response headers that protect the app's viewers in their browser
//! (docs/security.md): `X-Content-Type-Options` always, the pages that may
//! frame the app (`blitnoi.security.frameAncestors`), and HSTS over HTTPS
//! (`blitnoi.security.hstsMaxAge`). Streamlit sends none of them.

use std::sync::Arc;

use axum::extract::State;
use axum::http::HeaderValue;
use axum::http::header::{
    CONTENT_SECURITY_POLICY, STRICT_TRANSPORT_SECURITY, X_CONTENT_TYPE_OPTIONS, X_FRAME_OPTIONS,
};
use axum::response::Response;

use crate::options::{HttpOptions, forwarded_https};

/// The headers, computed once from the options: the middleware sees every
/// request.
pub(crate) struct SecurityHeaders {
    /// `Content-Security-Policy: frame-ancestors …`, and the
    /// `X-Frame-Options` that says the same, when one can.
    frame: Option<(HeaderValue, Option<HeaderValue>)>,
    hsts: Option<HeaderValue>,
    /// TLS on the server itself: every request came over HTTPS.
    tls: bool,
}

impl SecurityHeaders {
    pub(crate) fn new(options: &HttpOptions) -> Self {
        let frame = (!options.frame_ancestors.is_empty()).then(|| {
            let sources = options.frame_ancestors.join(" ");
            // The options were checked in Python; a source that is no
            // header text forbids every frame rather than none.
            let policy = HeaderValue::from_str(&format!("frame-ancestors {sources}"))
                .unwrap_or(HeaderValue::from_static("frame-ancestors 'none'"));
            // `X-Frame-Options`, for the browsers that predate CSP, names no
            // origin but the page's own.
            let frame_options = match sources.as_str() {
                "'self'" => Some(HeaderValue::from_static("SAMEORIGIN")),
                "'none'" => Some(HeaderValue::from_static("DENY")),
                _ => None,
            };
            (policy, frame_options)
        });
        let hsts = (options.hsts_max_age_secs > 0).then(|| {
            let subdomains = if options.hsts_include_subdomains {
                "; includeSubDomains"
            } else {
                ""
            };
            HeaderValue::from_str(&format!(
                "max-age={}{subdomains}",
                options.hsts_max_age_secs
            ))
            .unwrap_or(HeaderValue::from_static("max-age=0"))
        });
        Self {
            frame,
            hsts,
            tls: options.secure_cookies,
        }
    }
}

/// Adds the headers to every response, refusals included. A response that
/// carries a policy of its own, as the sign-in pages do, keeps it; a header
/// a route already set is left as it is.
pub(crate) async fn security_headers(
    State(security): State<Arc<SecurityHeaders>>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    // A browser ignores HSTS over plain HTTP (RFC 6797, 8.1): a request
    // that claims HTTPS falsely gains nothing.
    let https = security.tls || forwarded_https(request.headers());
    let mut response = next.run(request).await;
    let headers = response.headers_mut();
    headers
        .entry(X_CONTENT_TYPE_OPTIONS)
        .or_insert(HeaderValue::from_static("nosniff"));
    if let Some((policy, frame_options)) = &security.frame
        && !headers.contains_key(CONTENT_SECURITY_POLICY)
    {
        headers.insert(CONTENT_SECURITY_POLICY, policy.clone());
        if let Some(frame_options) = frame_options {
            headers
                .entry(X_FRAME_OPTIONS)
                .or_insert_with(|| frame_options.clone());
        }
    }
    if https && let Some(hsts) = &security.hsts {
        headers
            .entry(STRICT_TRANSPORT_SECURITY)
            .or_insert_with(|| hsts.clone());
    }
    response
}

#[cfg(test)]
mod tests {
    use super::*;

    fn headers(options: &HttpOptions) -> SecurityHeaders {
        SecurityHeaders::new(options)
    }

    #[test]
    fn the_apps_origin_alone_frames_it_by_default() {
        let security = headers(&HttpOptions::default());
        let (policy, frame_options) = security.frame.unwrap();
        assert_eq!(policy, "frame-ancestors 'self'");
        assert_eq!(frame_options.unwrap(), "SAMEORIGIN");
        assert!(security.hsts.is_none());
    }

    #[test]
    fn origins_go_in_the_policy_alone() {
        let security = headers(&HttpOptions {
            frame_ancestors: vec!["'self'".to_owned(), "https://intranet.example".to_owned()],
            ..HttpOptions::default()
        });
        let (policy, frame_options) = security.frame.unwrap();
        assert_eq!(policy, "frame-ancestors 'self' https://intranet.example");
        assert!(frame_options.is_none());

        let none = headers(&HttpOptions {
            frame_ancestors: vec!["'none'".to_owned()],
            ..HttpOptions::default()
        });
        assert_eq!(none.frame.unwrap().1.unwrap(), "DENY");
    }

    #[test]
    fn no_source_lets_any_page_frame_the_app() {
        let security = headers(&HttpOptions {
            frame_ancestors: Vec::new(),
            ..HttpOptions::default()
        });
        assert!(security.frame.is_none());
    }

    #[test]
    fn a_source_that_is_no_header_text_forbids_frames() {
        let security = headers(&HttpOptions {
            frame_ancestors: vec!["https://a.example\n".to_owned()],
            ..HttpOptions::default()
        });
        assert_eq!(security.frame.unwrap().0, "frame-ancestors 'none'");
    }

    #[test]
    fn hsts_says_its_age_and_subdomains() {
        let security = headers(&HttpOptions {
            hsts_max_age_secs: 31_536_000,
            hsts_include_subdomains: true,
            ..HttpOptions::default()
        });
        assert_eq!(
            security.hsts.unwrap(),
            "max-age=31536000; includeSubDomains"
        );
    }
}
