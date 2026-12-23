// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The launcher of a bundle that `blitnoi bundle` writes
//! (`docs/specs/speci_issue_1370.md`, §4.3): it finds the bundle's Python and
//! the app beside it, starts `blitnoi run` on a free port of the loopback
//! interface, waits for the server to answer, opens the app in the browser,
//! and exits with the server, which stops once the browser has gone.
//!
//! A bundle made with `--onefile` is this executable with the folder
//! appended as a zip archive: the first run unpacks it into the user's
//! cache, and later runs find it there (§4.6).

// No console on Windows: the app is the browser's page, and what the
// server prints goes to `bundle.log`.
#![cfg_attr(windows, windows_subsystem = "windows")]

mod health;
mod log;
mod onefile;
mod platform;
#[cfg(all(windows, feature = "window"))]
mod window;

use std::collections::{BTreeMap, VecDeque};
use std::fmt::Write as _;
use std::io::{self, BufRead as _, BufReader, Read};
use std::path::PathBuf;
use std::process::{Command, ExitStatus, Stdio};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Mutex, PoisonError};
use std::thread;
use std::time::Duration;

use serde::Deserialize;
use sha2::{Digest as _, Sha256};

use crate::log::Log;

/// The line the server prints once it listens, with the page's URL
/// (`blitnoi/cli.py`, `_BUNDLE_URL_PREFIX`).
const URL_PREFIX: &str = "BLITNOI-URL ";
/// How long the server has to answer its health check once it listens.
const HEALTH_TIMEOUT: Duration = Duration::from_secs(30);
/// The lines of the server's stderr an error shows.
const TAIL_LINES: usize = 20;

/// What the launcher reads of `bundle.json`.
#[derive(Deserialize)]
struct Manifest {
    name: String,
    python: Python,
    app: App,
    launcher: Launcher,
}

#[derive(Deserialize)]
struct Python {
    /// The interpreter, relative to the bundle's folder.
    executable: String,
}

#[derive(Deserialize)]
struct App {
    /// The main script, relative to `app/`.
    script: String,
}

#[derive(Deserialize)]
struct Launcher {
    /// The config options given to `blitnoi run`, those the app's
    /// `config.toml` does not set; `{data}` stands for the data directory,
    /// and `{data_url}` for it as a `file://` URL.
    options: BTreeMap<String, String>,
    /// The options no flag may set, the sensitive ones, as environment
    /// variables, where the user's environment has none.
    #[serde(default)]
    environment: BTreeMap<String, String>,
    /// The folders of the data directory made before the server starts.
    #[serde(default)]
    folders: Vec<String>,
    /// The launcher's file in the folder.
    #[serde(default)]
    #[cfg_attr(
        all(windows, feature = "window"),
        expect(
            dead_code,
            reason = "only the launcher that opens the browser hands over"
        )
    )]
    executable: Option<String>,
    /// The window to show the app in, instead of the browser.
    #[serde(default)]
    window: Option<Window>,
}

#[derive(Deserialize)]
#[cfg_attr(
    not(all(windows, feature = "window")),
    expect(dead_code, reason = "only a launcher with a web view shows the window")
)]
struct Window {
    title: String,
    /// A file of RGBA pixels, square, relative to the bundle's folder.
    #[serde(default)]
    icon: Option<String>,
    #[serde(default)]
    icon_side: u32,
}

/// Why the app did not start, with what the server said.
struct Failure {
    message: String,
    tail: Vec<String>,
}

impl Failure {
    fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            tail: Vec::new(),
        }
    }
}

impl From<io::Error> for Failure {
    fn from(error: io::Error) -> Self {
        Self::new(error.to_string())
    }
}

fn main() {
    let log = Log::default();
    let code = match launch(&log) {
        Ok(code) => code,
        Err(failure) => {
            let mut text = failure.message.clone();
            if !failure.tail.is_empty() {
                text.push_str("\n\n");
                text.push_str(&failure.tail.join("\n"));
            }
            log.line(&format!("blitnoi-launch: {text}"));
            if let Some(path) = log.path() {
                #[expect(
                    clippy::let_underscore_must_use,
                    reason = "writing to a String cannot fail"
                )]
                let _ = write!(text, "\n\nThe log is in {}.", path.display());
            }
            platform::show_error("The app could not start", &text);
            1
        }
    };
    std::process::exit(code);
}

#[expect(
    clippy::too_many_lines,
    reason = "the steps of a launch, read in the order they run"
)]
fn launch(log: &Log) -> Result<i32, Failure> {
    let exe = std::env::current_exe()?;
    let folder = match onefile::payload(&exe)? {
        Some(payload) => onefile::unpack(&exe, &payload)?,
        None => exe
            .parent()
            .ok_or_else(|| Failure::new("the launcher has no folder"))?
            .to_path_buf(),
    };
    let manifest_path = folder.join("bundle.json");
    let bytes = std::fs::read(&manifest_path).map_err(|error| {
        Failure::new(format!("cannot read {}: {error}", manifest_path.display()))
    })?;
    let manifest: Manifest = serde_json::from_slice(&bytes).map_err(|error| {
        Failure::new(format!(
            "{} is not a bundle manifest: {error}",
            manifest_path.display()
        ))
    })?;
    // A single file starts with the launcher that opens the browser: for a
    // window, the folder's own launcher takes over once unpacked.
    #[cfg(not(all(windows, feature = "window")))]
    if let (Some(_), Some(executable)) = (&manifest.launcher.window, &manifest.launcher.executable)
    {
        let inner = folder.join(executable);
        if inner != exe {
            // In a process group of its own, as the server: a Ctrl-C reaches
            // it once, forwarded, and not from the terminal as well.
            let mut child = platform::spawn(&mut Command::new(&inner), &|text| log.echo(text))
                .map_err(|error| {
                    Failure::new(format!("cannot start {}: {error}", inner.display()))
                })?;
            return Ok(exit_code(platform::wait(&mut child)?));
        }
    }
    // The user's own folder for what the server writes: the bundle's may
    // be read-only (FR-22).
    let data_dir = platform::data_home().join("blitnoi").join(format!(
        "{}-{}",
        safe_name(&manifest.name),
        short_hash(&bytes)
    ));
    for sub in &manifest.launcher.folders {
        std::fs::create_dir_all(data_dir.join(sub))?;
    }
    std::fs::create_dir_all(&data_dir)?;
    log.open(&folder, &data_dir);
    let (data, data_url) = (data_dir.to_string_lossy(), file_url(&data_dir));
    #[expect(
        clippy::literal_string_with_formatting_args,
        reason = "`{data}` and `{data_url}` are the manifest's placeholders"
    )]
    let expand = |value: &str| {
        value
            .replace("{data_url}", &data_url)
            .replace("{data}", &data)
    };

    let mut command = Command::new(folder.join(&manifest.python.executable));
    command
        // Isolated from the user's Python settings; UTF-8 and unbuffered
        // by flags, since `-I` ignores the PYTHON* variables.
        .args(["-I", "-X", "utf8", "-u", "-m", "blitnoi", "run"])
        .args(
            manifest
                .launcher
                .options
                .iter()
                .map(|(key, value)| format!("--{key}={}", expand(value))),
        )
        .arg(folder.join("app").join(&manifest.app.script))
        .current_dir(folder.join("app"))
        // The bundle's Python finds its home beside its executable; these
        // would mislead the programs the app starts.
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH")
        .env("PYTHONNOUSERSITE", "1")
        .env("BLITNOI_BUNDLE", &manifest_path)
        .env("BLITNOI_BUNDLE_DATA", &data_dir)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    for (name, value) in &manifest.launcher.environment {
        if std::env::var_os(name).is_none() {
            command.env(name, expand(value));
        }
    }
    let mut child = platform::spawn(&mut command, &|text| log.echo(text)).map_err(|error| {
        Failure::new(format!(
            "cannot start {}: {error}",
            folder.join(&manifest.python.executable).display()
        ))
    })?;

    let tail = Arc::new(Mutex::new(VecDeque::with_capacity(TAIL_LINES)));
    let (urls, url) = mpsc::channel();
    let (Some(stdout), Some(stderr)) = (child.stdout.take(), child.stderr.take()) else {
        return Err(Failure::new("the server's output is not piped"));
    };
    let readers = [
        forward(stdout, log.clone(), move |line| {
            if let Some(found) = line.strip_prefix(URL_PREFIX) {
                // The launcher stops listening once it has the URL.
                drop(urls.send(found.trim().to_owned()));
            }
        }),
        forward(stderr, log.clone(), {
            let tail = Arc::clone(&tail);
            move |line| {
                let mut tail = tail.lock().unwrap_or_else(PoisonError::into_inner);
                if tail.len() == TAIL_LINES {
                    tail.pop_front();
                }
                tail.push_back(line.to_owned());
            }
        }),
    ];

    let url = loop {
        match url.recv_timeout(Duration::from_millis(100)) {
            Ok(url) => break url,
            Err(RecvTimeoutError::Timeout) => {
                if let Some(status) = platform::try_wait(&mut child)? {
                    return Err(stopped(status, readers, &tail));
                }
            }
            Err(RecvTimeoutError::Disconnected) => {
                let status = platform::wait(&mut child)?;
                return Err(stopped(status, readers, &tail));
            }
        }
    };
    if !health::wait(&url, HEALTH_TIMEOUT, || {
        matches!(platform::try_wait(&mut child), Ok(None))
    }) {
        log.echo("blitnoi-launch: the server did not answer its health check");
    }
    #[cfg(all(windows, feature = "window"))]
    if let Some(options) = &manifest.launcher.window {
        let icon = options.icon.as_ref().and_then(|file| {
            let rgba = std::fs::read(folder.join(file)).ok()?;
            Some(window::Pixels {
                rgba,
                side: options.icon_side,
            })
        });
        match window::show(&url, &options.title, icon, &mut child) {
            Ok(()) => {
                // Closing the window ends the server at once (FR-18).
                // The server may have stopped already.
                drop(child.kill());
                let status = platform::wait(&mut child)?;
                for reader in readers {
                    // A reader that panicked has nothing more to forward.
                    drop(reader.join());
                }
                return Ok(exit_code(status));
            }
            Err(error) => log.echo(&format!(
                "blitnoi-launch: no web view for a window ({error}); opening the browser"
            )),
        }
    }
    if platform::open_browser(&url) {
        log.echo(&format!("blitnoi-launch: the app is at {url}"));
    } else {
        log.echo(&format!(
            "blitnoi-launch: no browser to open; the app is at {url}"
        ));
    }
    let status = platform::wait(&mut child)?;
    for reader in readers {
        // A reader that panicked has nothing more to forward.
        drop(reader.join());
    }
    Ok(exit_code(status))
}

/// Copies the lines of `stream` to the log, and hands each to `each`.
fn forward(
    stream: impl Read + Send + 'static,
    log: Log,
    mut each: impl FnMut(&str) + Send + 'static,
) -> thread::JoinHandle<()> {
    thread::spawn(move || {
        let mut reader = BufReader::new(stream);
        let mut buffer = Vec::new();
        while matches!(reader.read_until(b'\n', &mut buffer), Ok(read) if read > 0) {
            let line = String::from_utf8_lossy(&buffer);
            let line = line.trim_end_matches(['\r', '\n']);
            log.echo(line);
            each(line);
            buffer.clear();
        }
    })
}

/// The failure of a server that stopped before it listened.
fn stopped(
    status: ExitStatus,
    readers: [thread::JoinHandle<()>; 2],
    tail: &Mutex<VecDeque<String>>,
) -> Failure {
    for reader in readers {
        // A reader that panicked has nothing more to forward.
        drop(reader.join());
    }
    Failure {
        message: format!("The app stopped before it started ({status})."),
        tail: tail
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .iter()
            .cloned()
            .collect(),
    }
}

/// The child's exit code, or 128 and the signal that ended it.
fn exit_code(status: ExitStatus) -> i32 {
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt as _;
        if let Some(signal) = status.signal() {
            return 128_i32.saturating_add(signal);
        }
    }
    status.code().unwrap_or(1)
}

/// The first 16 hex digits of the SHA-256 of `bytes`: what tells a build
/// of the app from another.
fn short_hash(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .take(8)
        .fold(String::with_capacity(16), |mut hex, byte| {
            #[expect(
                clippy::let_underscore_must_use,
                reason = "writing to a String cannot fail"
            )]
            let _ = write!(hex, "{byte:02x}");
            hex
        })
}

/// The app's name as a folder's: letters, digits, `.`, `_`, `-` and spaces.
fn safe_name(name: &str) -> String {
    let safe: String = name
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || matches!(c, '.' | '_' | '-' | ' ') {
                c
            } else {
                '_'
            }
        })
        .collect();
    let safe = safe.trim_matches(['.', ' ']);
    if safe.is_empty() {
        "app".to_owned()
    } else {
        safe.to_owned()
    }
}

/// A folder as a `file://` URL, as Blitnoï's stores read one:
/// `file:///home/me/data`, `file:///C:/Users/me/data`.
fn file_url(path: &std::path::Path) -> String {
    let path = path.to_string_lossy().replace('\\', "/");
    if path.starts_with('/') {
        format!("file://{path}")
    } else {
        format!("file:///{path}")
    }
}

/// The user's home, where the platform keeps no better folder.
fn home() -> PathBuf {
    std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map_or_else(std::env::temp_dir, PathBuf::from)
}

/// `path` if it is set and absolute, as the XDG variables must be.
fn absolute(path: Option<std::ffi::OsString>) -> Option<PathBuf> {
    path.map(PathBuf::from).filter(|path| path.is_absolute())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_become_folder_names() {
        assert_eq!(safe_name("My App"), "My App");
        assert_eq!(safe_name("a/b\\c:d"), "a_b_c_d");
        assert_eq!(safe_name(".."), "app");
        assert_eq!(safe_name("Évaluation"), "Évaluation");
    }

    #[test]
    fn folders_become_file_urls() {
        assert_eq!(
            file_url(std::path::Path::new("/home/me")),
            "file:///home/me"
        );
        assert_eq!(
            file_url(std::path::Path::new("C:\\Users\\me")),
            "file:///C:/Users/me"
        );
    }

    #[test]
    fn a_hash_has_sixteen_digits() {
        let hash = short_hash(b"{}");
        assert_eq!(hash.len(), 16);
        assert_eq!(hash, short_hash(b"{}"));
        assert_ne!(hash, short_hash(b"{ }"));
    }

    #[test]
    fn a_manifest_reads_what_the_launcher_needs() {
        let manifest: Manifest = serde_json::from_str(
            r#"{"name": "hello", "target": "x86_64-unknown-linux-gnu",
                "python": {"executable": "python/bin/python3", "version": "3.13.15"},
                "app": {"script": "hello.py"},
                "launcher": {"options": {"server.port": "0"}}}"#,
        )
        .unwrap();
        assert_eq!(manifest.name, "hello");
        assert_eq!(manifest.python.executable, "python/bin/python3");
        assert_eq!(manifest.app.script, "hello.py");
        assert_eq!(manifest.launcher.options["server.port"], "0");
    }
}
