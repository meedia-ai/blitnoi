// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Waits for the server to answer `/_stcore/health`, as a browser would
//! find it, before the launcher opens the page (FR-9).

use std::io::{Read as _, Write as _};
use std::net::{TcpStream, ToSocketAddrs as _};
use std::thread;
use std::time::{Duration, Instant};

/// Whether `{url}/_stcore/health` answered 200 within `timeout`, while
/// `running` says the server runs. An HTTPS URL is not checked: the server
/// listened, which is what the launcher waited for.
pub(crate) fn wait(url: &str, timeout: Duration, mut running: impl FnMut() -> bool) -> bool {
    let Some((host, base)) = url.strip_prefix("http://").map(split) else {
        return true;
    };
    // A timeout too long for the clock has no deadline.
    let deadline = Instant::now().checked_add(timeout);
    while deadline.is_none_or(|deadline| Instant::now() < deadline) && running() {
        if answers(host, &format!("{base}/_stcore/health")) {
            return true;
        }
        thread::sleep(Duration::from_millis(100));
    }
    false
}

/// `host:port` and the path of a URL without its scheme.
fn split(rest: &str) -> (&str, &str) {
    rest.find('/').map_or((rest, ""), |slash| {
        let (host, path) = rest.split_at(slash);
        (host, path.trim_end_matches('/'))
    })
}

fn answers(host: &str, path: &str) -> bool {
    let Some(address) = host
        .to_socket_addrs()
        .ok()
        .and_then(|mut found| found.next())
    else {
        return false;
    };
    let Ok(mut stream) = TcpStream::connect_timeout(&address, Duration::from_secs(1)) else {
        return false;
    };
    // The timeout only bounds a server that hangs; the check works without it.
    drop(stream.set_read_timeout(Some(Duration::from_secs(2))));
    let request = format!("GET {path} HTTP/1.0\r\nHost: {host}\r\nConnection: close\r\n\r\n");
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut head = [0_u8; 12];
    stream.read_exact(&mut head).is_ok() && head.starts_with(b"HTTP/1.") && &head[9..12] == b"200"
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn a_url_splits_into_host_and_base() {
        assert_eq!(split("127.0.0.1:8501"), ("127.0.0.1:8501", ""));
        assert_eq!(split("127.0.0.1:8501/"), ("127.0.0.1:8501", ""));
        assert_eq!(split("localhost:1/app/"), ("localhost:1", "/app"));
    }

    #[test]
    fn a_server_that_answers_200_is_healthy() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut request = [0_u8; 256];
            let read = stream.read(&mut request).unwrap();
            let request = String::from_utf8_lossy(&request[..read]).into_owned();
            stream.write_all(b"HTTP/1.1 200 OK\r\n\r\nok").unwrap();
            request
        });
        assert!(wait(
            &format!("http://127.0.0.1:{port}/base"),
            Duration::from_secs(5),
            || true
        ));
        assert!(
            server
                .join()
                .unwrap()
                .starts_with("GET /base/_stcore/health HTTP/1.0")
        );
    }

    #[test]
    fn a_server_that_stopped_is_not_waited_for() {
        let started = Instant::now();
        assert!(!wait("http://127.0.0.1:1", Duration::from_secs(30), || {
            false
        }));
        assert!(started.elapsed() < Duration::from_secs(1));
    }

    #[test]
    fn nothing_listening_is_not_healthy() {
        let port = TcpListener::bind("127.0.0.1:0")
            .unwrap()
            .local_addr()
            .unwrap()
            .port();
        assert!(!wait(
            &format!("http://127.0.0.1:{port}"),
            Duration::from_millis(300),
            || true
        ));
        assert!(wait("https://127.0.0.1:1", Duration::ZERO, || true));
    }
}
