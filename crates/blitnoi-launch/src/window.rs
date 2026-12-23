// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The app in a window of the system's web view, `WebView2` on Windows,
//! instead of the browser (FR-18): titled with the bundle's name, with its
//! icon. Links out of the app, new windows and downloads go to the default
//! browser. Closing the window ends the server; a server that stops closes
//! the window.

use std::process::Child;
use std::time::{Duration, Instant};

use tao::dpi::LogicalSize;
use tao::event::{Event, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoop};
use tao::platform::run_return::EventLoopExtRunReturn as _;
use tao::window::{Icon, WindowBuilder};
use wry::{NewWindowResponse, WebViewBuilder};

use crate::platform::open_browser;

/// How often the window checks that the server still runs.
const POLL: Duration = Duration::from_millis(250);

/// The window's icon, as RGBA pixels.
pub(crate) struct Pixels {
    pub rgba: Vec<u8>,
    pub side: u32,
}

/// Shows `url` until the window is closed or the server stops; an error,
/// and no window, when the system has no web view.
pub(crate) fn show(
    url: &str,
    title: &str,
    icon: Option<Pixels>,
    server: &mut Child,
) -> Result<(), String> {
    let mut event_loop = EventLoop::new();
    let window = WindowBuilder::new()
        .with_title(title)
        .with_inner_size(LogicalSize::new(1280.0, 860.0))
        .with_window_icon(icon.and_then(|p| Icon::from_rgba(p.rgba, p.side, p.side).ok()))
        .build(&event_loop)
        .map_err(|error| error.to_string())?;
    let (origin, below) = (origin(url).to_owned(), format!("{}/", origin(url)));
    let webview = WebViewBuilder::new()
        .with_url(url)
        .with_navigation_handler(move |to| {
            let inside = to == origin
                || to.starts_with(&below)
                || ["about:", "data:", "blob:"]
                    .iter()
                    .any(|scheme| to.starts_with(scheme));
            if !inside {
                open_browser(&to);
            }
            inside
        })
        .with_new_window_req_handler(|to, _| {
            open_browser(&to);
            NewWindowResponse::Deny
        })
        .with_download_started_handler(|to, _| {
            open_browser(&to);
            false
        })
        .build(&window)
        .map_err(|error| error.to_string())?;
    event_loop.run_return(|event, _, flow| {
        // The loop holds the web view, which lives as long as the window.
        let _: &wry::WebView = &webview;
        *flow = Instant::now()
            .checked_add(POLL)
            .map_or(ControlFlow::Poll, ControlFlow::WaitUntil);
        let closed = matches!(
            event,
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            }
        );
        if closed || !matches!(server.try_wait(), Ok(None)) {
            *flow = ControlFlow::Exit;
        }
    });
    Ok(())
}

/// `scheme://host:port` of a URL, with no path.
fn origin(url: &str) -> &str {
    let after_scheme = url.find("://").map_or(0, |at| at.saturating_add(3));
    url.get(after_scheme..)
        .and_then(|rest| rest.find('/'))
        .and_then(|slash| url.get(..after_scheme.saturating_add(slash)))
        .unwrap_or(url)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_origin_has_no_path() {
        assert_eq!(origin("http://127.0.0.1:8501"), "http://127.0.0.1:8501");
        assert_eq!(
            origin("http://127.0.0.1:8501/app/"),
            "http://127.0.0.1:8501"
        );
    }
}
