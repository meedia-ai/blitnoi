// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Blitnoï's run metrics (`docs/specs/speci_issue_9159.md`, FR-3 to FR-9): the
//! runs by page, kind, cause and status, their duration and their wait for
//! a turn, the WebSocket and HTTP traffic, and the process, for
//! `/_stcore/metrics` once `blitnoi.observability.metrics` is on.
//!
//! Nothing here exists with the option off: the app holds no [`Observer`],
//! and each place that would count checks for one first.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use axum::extract::{Request, State};
use axum::middleware::Next;
use axum::response::Response;

use crate::log::{Level, log};
use crate::metrics::{Kind, Stat, Value};

/// The upper bounds of every histogram, in seconds (FR-8): 5 ms to a
/// minute, then `+Inf`.
pub const BUCKETS: [f64; 13] = [
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0,
];

/// The pages a process tells apart; the runs of later ones count as
/// `other` (FR-4).
pub(crate) const MAX_PAGES: usize = 100;

/// Why a run happened (FR-3).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub enum RunCause {
    /// A session's first run.
    Start,
    /// The first run after a resume (`docs/specs/speci_issue_6602.md`).
    Resume,
    /// A widget or a query string the browser sent.
    #[default]
    Interaction,
    /// `st.rerun()`.
    Rerun,
    /// Shared state, a background task, browser storage or a call to
    /// `rerun_sessions`: something outside the session.
    External,
    /// A source file that changed, with run on save.
    FileChange,
    /// A page the browser asked for.
    Navigation,
}

impl RunCause {
    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::Start => "start",
            Self::Resume => "resume",
            Self::Interaction => "interaction",
            Self::Rerun => "rerun",
            Self::External => "external",
            Self::FileChange => "file_change",
            Self::Navigation => "navigation",
        }
    }
}

/// How a run ended (FR-3).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub(crate) enum RunStatus {
    Success,
    /// An uncaught exception, shown on the page.
    Error,
    CompileError,
    /// Cut short by another run: a newer request, or `st.rerun()`.
    Rerun,
    /// `st.stop()`, or the session's end.
    Stopped,
}

impl RunStatus {
    const fn name(self) -> &'static str {
        match self {
            Self::Success => "success",
            Self::Error => "error",
            Self::CompileError => "compile_error",
            Self::Rerun => "rerun",
            Self::Stopped => "stopped",
        }
    }
}

/// A run of the script, or of fragments alone.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub(crate) enum RunKind {
    Script,
    Fragment,
}

impl RunKind {
    const ALL: [Self; 2] = [Self::Script, Self::Fragment];

    const fn name(self) -> &'static str {
        match self {
            Self::Script => "script",
            Self::Fragment => "fragment",
        }
    }

    /// The place of the kind in [`Self::ALL`], and in the arrays by kind.
    const fn index(self) -> usize {
        match self {
            Self::Script => 0,
            Self::Fragment => 1,
        }
    }
}

/// Observations by bucket, kept under a lock.
#[derive(Clone, Debug, Default)]
pub(crate) struct Histogram {
    buckets: [u64; BUCKETS.len()],
    count: u64,
    sum: f64,
}

impl Histogram {
    pub(crate) fn observe(&mut self, seconds: f64) {
        if let Some((_, bucket)) = BUCKETS
            .iter()
            .zip(&mut self.buckets)
            .find(|&(&bound, _)| seconds <= bound)
        {
            *bucket = bucket.saturating_add(1);
        }
        self.count = self.count.saturating_add(1);
        self.sum += seconds;
    }

    /// Cumulative counts, `+Inf` last, as `OpenMetrics` writes them.
    pub(crate) fn value(&self) -> Value {
        let mut total = 0_u64;
        let mut buckets: Vec<(f64, u64)> = BUCKETS
            .iter()
            .zip(self.buckets)
            .map(|(&bound, count)| {
                total = total.saturating_add(count);
                (bound, total)
            })
            .collect();
        buckets.push((f64::INFINITY, self.count));
        Value::Histogram {
            buckets,
            sum: self.sum,
            count: self.count,
        }
    }
}

/// A histogram updated without a lock, for the HTTP requests, which come
/// far more often than runs. The sum is kept in nanoseconds.
#[derive(Debug, Default)]
struct AtomicHistogram {
    buckets: [AtomicU64; BUCKETS.len()],
    count: AtomicU64,
    nanos: AtomicU64,
}

impl AtomicHistogram {
    fn observe(&self, elapsed: Duration) {
        let seconds = elapsed.as_secs_f64();
        if let Some((_, bucket)) = BUCKETS
            .iter()
            .zip(&self.buckets)
            .find(|&(&bound, _)| seconds <= bound)
        {
            bucket.fetch_add(1, Ordering::Relaxed);
        }
        self.nanos.fetch_add(
            u64::try_from(elapsed.as_nanos()).unwrap_or(u64::MAX),
            Ordering::Relaxed,
        );
        // Last: a scrape that reads the count after the buckets sees at
        // least as many in `+Inf` as in the others.
        self.count.fetch_add(1, Ordering::Relaxed);
    }

    fn snapshot(&self) -> Histogram {
        let count = self.count.load(Ordering::Relaxed);
        #[expect(
            clippy::cast_precision_loss,
            clippy::as_conversions,
            reason = "a sum of seconds is a float"
        )]
        let sum = self.nanos.load(Ordering::Relaxed) as f64 / 1e9;
        let mut buckets = self
            .buckets
            .each_ref()
            .map(|bucket| bucket.load(Ordering::Relaxed));
        // A bucket counted after the count was read would put more below
        // `+Inf` than in it.
        let mut left = count;
        for bucket in &mut buckets {
            *bucket = (*bucket).min(left);
            // At most `left`, just above: the subtraction never saturates.
            left = left.saturating_sub(*bucket);
        }
        Histogram {
            buckets,
            count,
            sum,
        }
    }
}

/// The runs of one page.
#[derive(Debug, Default)]
struct PageRuns {
    counts: HashMap<(RunKind, RunCause, RunStatus), u64>,
    durations: [Histogram; 2],
}

/// The runs by page, in the order pages came.
#[derive(Debug, Default)]
struct Runs {
    pages: Vec<(String, PageRuns)>,
    waits: [Histogram; 2],
}

/// The classes of routes the HTTP requests are counted by (FR-6).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Route {
    Static,
    Media,
    Upload,
    Component,
    Stcore,
    Auth,
    Blitnoi,
}

impl Route {
    const ALL: [Self; 7] = [
        Self::Static,
        Self::Media,
        Self::Upload,
        Self::Component,
        Self::Stcore,
        Self::Auth,
        Self::Blitnoi,
    ];

    /// The place of the route in [`Self::ALL`], and in the arrays by route.
    const fn index(self) -> usize {
        match self {
            Self::Static => 0,
            Self::Media => 1,
            Self::Upload => 2,
            Self::Component => 3,
            Self::Stcore => 4,
            Self::Auth => 5,
            Self::Blitnoi => 6,
        }
    }

    const fn name(self) -> &'static str {
        match self {
            Self::Static => "static",
            Self::Media => "media",
            Self::Upload => "upload",
            Self::Component => "component",
            Self::Stcore => "stcore",
            Self::Auth => "auth",
            Self::Blitnoi => "blitnoi",
        }
    }

    /// The class of a request's path, below `server.baseUrlPath`.
    pub(crate) fn of(path: &str, base: &str) -> Self {
        let path = if base.is_empty() {
            path
        } else {
            path.strip_prefix(base).unwrap_or(path)
        };
        if path.starts_with("/_stcore/upload_file/") {
            Self::Upload
        } else if path.starts_with("/_stcore/bidi-components/") || path.starts_with("/component/") {
            Self::Component
        } else if path.starts_with("/_stcore/") || path == "/healthz" {
            Self::Stcore
        } else if path.starts_with("/media/") {
            Self::Media
        } else if path.starts_with("/_blitnoi/auth/")
            || path.starts_with("/auth/")
            || path == "/oauth2callback"
        {
            Self::Auth
        } else if path.starts_with("/_blitnoi/") {
            Self::Blitnoi
        } else {
            Self::Static
        }
    }
}

/// The classes of status codes: `1xx` to `5xx`.
const CODES: [&str; 5] = ["1xx", "2xx", "3xx", "4xx", "5xx"];

/// The HTTP requests, without a lock.
#[derive(Debug, Default)]
struct Http {
    requests: [[AtomicU64; CODES.len()]; Route::ALL.len()],
    durations: [AtomicHistogram; Route::ALL.len()],
}

/// The messages of the WebSocket connections, and their bytes, received and
/// sent.
#[derive(Debug, Default)]
pub(crate) struct Traffic {
    messages_in: AtomicU64,
    messages_out: AtomicU64,
    bytes_in: AtomicU64,
    bytes_out: AtomicU64,
}

impl Traffic {
    pub(crate) fn received(&self, bytes: usize) {
        self.messages_in.fetch_add(1, Ordering::Relaxed);
        self.bytes_in
            .fetch_add(u64::try_from(bytes).unwrap_or(u64::MAX), Ordering::Relaxed);
    }

    pub(crate) fn sent(&self, bytes: usize) {
        self.messages_out.fetch_add(1, Ordering::Relaxed);
        self.bytes_out
            .fetch_add(u64::try_from(bytes).unwrap_or(u64::MAX), Ordering::Relaxed);
    }
}

/// What the server counts once `blitnoi.observability.metrics` is on.
#[derive(Debug)]
pub(crate) struct Observer {
    runs: Mutex<Runs>,
    /// Runs whose script executes, from their turn to their end.
    executing: AtomicU64,
    pub(crate) traffic: Traffic,
    http: Http,
    /// `server.baseUrlPath`, with its leading slash: the routes are
    /// classified below it.
    base: String,
    /// The labels of `blitnoi_info` (FR-7).
    info: Vec<(String, String)>,
    /// Whether the warning of FR-4 was logged.
    warned_pages: AtomicBool,
}

/// A run under way, which counts as executing until it is dropped.
pub(crate) struct Executing(Arc<Observer>);

impl Drop for Executing {
    fn drop(&mut self) {
        self.0.executing.fetch_sub(1, Ordering::Relaxed);
    }
}

/// The gauges of the scheduler (FR-3): how many runs wait for a turn, and
/// the limit on runs, 0 for none.
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct SchedulerGauges {
    pub(crate) waiting: usize,
    pub(crate) slots: usize,
}

impl Observer {
    pub(crate) fn new(base_url_path: &str, info: Vec<(String, String)>) -> Self {
        Self {
            runs: Mutex::default(),
            executing: AtomicU64::new(0),
            traffic: Traffic::default(),
            http: Http::default(),
            base: if base_url_path.is_empty() {
                String::new()
            } else {
                format!("/{base_url_path}")
            },
            info,
            warned_pages: AtomicBool::new(false),
        }
    }

    /// A run got its turn after `waited`; it counts as executing until the
    /// guard is dropped.
    pub(crate) fn start_run(self: &Arc<Self>, kind: RunKind, waited: Duration) -> Executing {
        if let Some(waits) = self
            .runs
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .waits
            .get_mut(kind.index())
        {
            waits.observe(waited.as_secs_f64());
        }
        self.executing.fetch_add(1, Ordering::Relaxed);
        Executing(Arc::clone(self))
    }

    /// A run ended, `duration` after it was asked for.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "`page` borrows the runs to the end"
    )]
    pub(crate) fn end_run(
        &self,
        page: &str,
        kind: RunKind,
        cause: RunCause,
        status: RunStatus,
        duration: Duration,
    ) {
        let mut runs = self.runs.lock().unwrap_or_else(PoisonError::into_inner);
        let index = match runs.pages.iter().position(|(known, _)| known == page) {
            Some(index) => index,
            None if runs.pages.len() < MAX_PAGES => {
                runs.pages.push((page.to_owned(), PageRuns::default()));
                runs.pages.len().saturating_sub(1)
            }
            None => {
                if !self.warned_pages.swap(true, Ordering::Relaxed) {
                    log(
                        Level::Warning,
                        &format!(
                            "The app has more than {MAX_PAGES} pages: the metrics of the \
                             runs of the others are counted under page=\"other\"."
                        ),
                    );
                }
                runs.pages
                    .iter()
                    .position(|(known, _)| known == "other")
                    .unwrap_or_else(|| {
                        runs.pages.push(("other".to_owned(), PageRuns::default()));
                        runs.pages.len().saturating_sub(1)
                    })
            }
        };
        let Some((_, page_runs)) = runs.pages.get_mut(index) else {
            return;
        };
        let count = page_runs.counts.entry((kind, cause, status)).or_default();
        *count = count.saturating_add(1);
        if let Some(durations) = page_runs.durations.get_mut(kind.index()) {
            durations.observe(duration.as_secs_f64());
        }
    }

    /// Counts an HTTP request of `route`, answered with `status` after
    /// `elapsed`.
    #[expect(
        clippy::integer_division,
        reason = "the class of an HTTP status is its hundreds digit"
    )]
    fn record_http(&self, route: Route, status: u16, elapsed: Duration) {
        let class = usize::from(status / 100)
            .clamp(1, CODES.len())
            .saturating_sub(1);
        let route = route.index();
        if let Some(count) = self
            .http
            .requests
            .get(route)
            .and_then(|requests| requests.get(class))
        {
            count.fetch_add(1, Ordering::Relaxed);
        }
        if let Some(durations) = self.http.durations.get(route) {
            durations.observe(elapsed);
        }
    }

    /// The families of runs, in the order FR-3 lists them.
    pub(crate) fn run_families(&self, gauges: SchedulerGauges) -> Vec<Vec<Stat>> {
        let runs = self.runs.lock().unwrap_or_else(PoisonError::into_inner);
        let mut counts = Vec::new();
        let mut durations = Vec::new();
        for (page, page_runs) in &runs.pages {
            let mut keys: Vec<_> = page_runs.counts.iter().collect();
            keys.sort_by_key(|((kind, cause, status), _)| {
                (kind.name(), cause.name(), status.name())
            });
            for ((kind, cause, status), count) in keys {
                counts.push(Stat::counter(
                    "blitnoi_runs",
                    *count,
                    vec![
                        ("page".to_owned(), page.clone()),
                        ("kind".to_owned(), kind.name().to_owned()),
                        ("cause".to_owned(), cause.name().to_owned()),
                        ("status".to_owned(), status.name().to_owned()),
                    ],
                    "",
                    "Total count of runs that ended, by page, kind, cause and status.",
                ));
            }
            for (kind, histogram) in RunKind::ALL.iter().zip(&page_runs.durations) {
                if histogram.count == 0 {
                    continue;
                }
                durations.push(
                    histogram_stat(
                        "blitnoi_run_duration_seconds",
                        "Time from a run's request to its end, wait included, in seconds.",
                        histogram,
                    )
                    .with_labels(vec![
                        ("page".to_owned(), page.clone()),
                        ("kind".to_owned(), kind.name().to_owned()),
                    ]),
                );
            }
        }
        let waits = RunKind::ALL
            .iter()
            .zip(&runs.waits)
            .map(|(kind, waits)| {
                histogram_stat(
                    "blitnoi_run_wait_seconds",
                    "Time runs waited for their turn in the scheduler, in seconds.",
                    waits,
                )
                .with_labels(vec![("kind".to_owned(), kind.name().to_owned())])
            })
            .collect();
        drop(runs);
        vec![
            counts,
            durations,
            waits,
            vec![Stat::gauge(
                "blitnoi_runs_executing",
                self.executing.load(Ordering::Relaxed),
                "Runs that hold a turn and execute.",
            )],
            vec![Stat::gauge(
                "blitnoi_runs_waiting",
                u64::try_from(gauges.waiting).unwrap_or(u64::MAX),
                "Runs waiting for a turn.",
            )],
            vec![Stat::gauge(
                "blitnoi_run_slots",
                u64::try_from(gauges.slots).unwrap_or(u64::MAX),
                "The runs that may execute at once; 0 for any number.",
            )],
        ]
    }

    /// The families of the WebSocket connections and of the HTTP requests
    /// (FR-6).
    pub(crate) fn traffic_families(&self) -> Vec<Vec<Stat>> {
        let direction =
            |family: &'static str, inbound: &AtomicU64, outbound: &AtomicU64, unit, help| {
                [("in", inbound), ("out", outbound)]
                    .into_iter()
                    .map(|(direction, count)| {
                        Stat::counter(
                            family,
                            count.load(Ordering::Relaxed),
                            vec![("direction".to_owned(), direction.to_owned())],
                            unit,
                            help,
                        )
                    })
                    .collect::<Vec<_>>()
            };
        let traffic = &self.traffic;
        let mut requests = Vec::new();
        let mut durations = Vec::new();
        for ((route, by_code), route_durations) in Route::ALL
            .into_iter()
            .zip(&self.http.requests)
            .zip(&self.http.durations)
        {
            for (code, count) in CODES.iter().zip(by_code) {
                let count = count.load(Ordering::Relaxed);
                if count == 0 {
                    continue;
                }
                requests.push(Stat::counter(
                    "blitnoi_http_requests",
                    count,
                    vec![
                        ("route".to_owned(), route.name().to_owned()),
                        ("code".to_owned(), (*code).to_owned()),
                    ],
                    "",
                    "Total count of HTTP requests answered, by class of route and of status.",
                ));
            }
            let histogram = route_durations.snapshot();
            if histogram.count > 0 {
                durations.push(
                    histogram_stat(
                        "blitnoi_http_request_duration_seconds",
                        "Time from an HTTP request to its response's headers, in seconds.",
                        &histogram,
                    )
                    .with_labels(vec![("route".to_owned(), route.name().to_owned())]),
                );
            }
        }
        vec![
            direction(
                "blitnoi_websocket_messages",
                &traffic.messages_in,
                &traffic.messages_out,
                "",
                "Total count of WebSocket messages received and sent.",
            ),
            direction(
                "blitnoi_websocket_bytes",
                &traffic.bytes_in,
                &traffic.bytes_out,
                "bytes",
                "Total size of the WebSocket messages received and sent.",
            ),
            requests,
            durations,
        ]
    }

    /// The process's families, and `blitnoi_info` (FR-7).
    pub(crate) fn process_families(&self) -> Vec<Vec<Stat>> {
        let mut families = process::families();
        families.push(vec![
            Stat::gauge(
                "blitnoi",
                1,
                "The versions of Blitnoï, Streamlit and Python.",
            )
            .with_kind(Kind::Info)
            .with_labels(self.info.clone()),
        ]);
        families
    }
}

/// A histogram of durations as a metric.
fn histogram_stat(family: &'static str, help: &'static str, histogram: &Histogram) -> Stat {
    Stat::gauge(family, 0, help)
        .with_kind(Kind::Histogram)
        .with_unit("seconds")
        .with_value(histogram.value())
}

/// Counts the HTTP requests (FR-6): the class of their route, of their
/// status, and the time to their response's headers.
pub(crate) async fn record_http(
    State(observer): State<Arc<Observer>>,
    request: Request,
    next: Next,
) -> Response {
    let route = Route::of(request.uri().path(), &observer.base);
    let started = Instant::now();
    let response = next.run(request).await;
    observer.record_http(route, response.status().as_u16(), started.elapsed());
    response
}

/// What a scrape reads of the process, under the names of Prometheus's
/// process collector.
mod process {
    use super::{Kind, Stat, Value};

    /// What the platform tells of the process; `None` where it does not.
    #[derive(Debug, Default, PartialEq)]
    pub(super) struct Process {
        pub(super) cpu_seconds: Option<f64>,
        pub(super) start_time_seconds: Option<f64>,
        pub(super) resident_bytes: Option<u64>,
        pub(super) virtual_bytes: Option<u64>,
        pub(super) open_fds: Option<u64>,
        pub(super) max_fds: Option<u64>,
        pub(super) threads: Option<u64>,
    }

    pub(super) fn families() -> Vec<Vec<Stat>> {
        let process = read();
        let float =
            |family: &'static str, kind: Kind, value: Option<f64>, unit: &'static str, help| {
                value.map(|value| {
                    vec![
                        Stat::gauge(family, 0, help)
                            .with_kind(kind)
                            .with_unit(unit)
                            .with_value(Value::Float(value)),
                    ]
                })
            };
        let int = |family: &'static str, value: Option<u64>, unit: &'static str, help| {
            value.map(|value| vec![Stat::gauge(family, value, help).with_unit(unit)])
        };
        [
            float(
                "process_cpu_seconds",
                Kind::Counter,
                process.cpu_seconds,
                "seconds",
                "Total user and system CPU time spent in seconds.",
            ),
            float(
                "process_start_time_seconds",
                Kind::Gauge,
                process.start_time_seconds,
                "seconds",
                "Start time of the process since unix epoch in seconds.",
            ),
            int(
                "process_resident_memory_bytes",
                process.resident_bytes,
                "bytes",
                "Resident memory size in bytes.",
            ),
            int(
                "process_virtual_memory_bytes",
                process.virtual_bytes,
                "bytes",
                "Virtual memory size in bytes.",
            ),
            int(
                "process_open_fds",
                process.open_fds,
                "",
                "Number of open file descriptors.",
            ),
            int(
                "process_max_fds",
                process.max_fds,
                "",
                "Maximum number of open file descriptors.",
            ),
            int(
                "process_threads",
                process.threads,
                "",
                "Number of OS threads in the process.",
            ),
        ]
        .into_iter()
        .flatten()
        .collect()
    }

    #[cfg(target_os = "linux")]
    pub(super) fn read() -> Process {
        use std::fs;

        // SAFETY: `sysconf` reads a constant of the system.
        let ticks = unsafe { libc::sysconf(libc::_SC_CLK_TCK) };
        // SAFETY: as above.
        let page = unsafe { libc::sysconf(libc::_SC_PAGESIZE) };
        let ticks = u64::try_from(ticks).ok().filter(|&ticks| ticks > 0);
        let page = u64::try_from(page).ok().filter(|&page| page > 0);
        let boot_time = fs::read_to_string("/proc/stat").ok().and_then(|stat| {
            stat.lines()
                .find_map(|line| line.strip_prefix("btime "))
                .and_then(|seconds| seconds.trim().parse::<u64>().ok())
        });
        let mut process = fs::read_to_string("/proc/self/stat")
            .ok()
            .and_then(|stat| parse_stat(&stat, ticks, page, boot_time))
            .unwrap_or_default();
        process.open_fds = fs::read_dir("/proc/self/fd")
            .ok()
            .and_then(|entries| u64::try_from(entries.count()).ok());
        process.max_fds = fs::read_to_string("/proc/self/limits")
            .ok()
            .and_then(|limits| parse_max_fds(&limits));
        process
    }

    /// The fields of `/proc/self/stat` after the command's name, which may
    /// hold spaces and parentheses: the third field is the first after it.
    #[cfg(any(target_os = "linux", test))]
    pub(super) fn parse_stat(
        stat: &str,
        ticks: Option<u64>,
        page: Option<u64>,
        boot_time: Option<u64>,
    ) -> Option<Process> {
        let fields: Vec<&str> = stat
            .get(stat.rfind(')')?.checked_add(2)?..)?
            .split(' ')
            .collect();
        // Field n of proc(5) is at n - 3.
        let field = |n: usize| fields.get(n.checked_sub(3)?)?.parse::<u64>().ok();
        #[expect(
            clippy::cast_precision_loss,
            clippy::as_conversions,
            reason = "seconds are a float"
        )]
        let seconds = |value: u64, per_second: u64| value as f64 / per_second as f64;
        Some(Process {
            cpu_seconds: ticks
                .zip(field(14).zip(field(15)))
                .map(|(ticks, (user, system))| seconds(user.saturating_add(system), ticks)),
            #[expect(
                clippy::cast_precision_loss,
                clippy::as_conversions,
                reason = "seconds since 1970, well within an f64's mantissa"
            )]
            start_time_seconds: ticks
                .zip(field(22).zip(boot_time))
                .map(|(ticks, (start, boot))| boot as f64 + seconds(start, ticks)),
            resident_bytes: page
                .zip(field(24))
                .map(|(page, pages)| page.saturating_mul(pages)),
            virtual_bytes: field(23),
            threads: field(20),
            open_fds: None,
            max_fds: None,
        })
    }

    /// The soft limit on open files, from `/proc/self/limits`.
    #[cfg(any(target_os = "linux", test))]
    pub(super) fn parse_max_fds(limits: &str) -> Option<u64> {
        limits
            .lines()
            .find_map(|line| line.strip_prefix("Max open files"))
            .and_then(|rest| rest.split_whitespace().next())
            .and_then(|soft| soft.parse().ok())
    }

    #[cfg(target_os = "macos")]
    pub(super) fn read() -> Process {
        use std::mem::{MaybeUninit, size_of};

        let mut process = Process::default();
        let mut usage = MaybeUninit::<libc::rusage>::zeroed();
        // SAFETY: `usage` is a `rusage` for the call to fill.
        if unsafe { libc::getrusage(libc::RUSAGE_SELF, usage.as_mut_ptr()) } == 0 {
            // SAFETY: the call succeeded, so it filled `usage`.
            let usage = unsafe { usage.assume_init() };
            #[expect(
                clippy::cast_precision_loss,
                clippy::as_conversions,
                reason = "seconds are a float"
            )]
            let seconds = |time: libc::timeval| time.tv_sec as f64 + f64::from(time.tv_usec) / 1e6;
            process.cpu_seconds = Some(seconds(usage.ru_utime) + seconds(usage.ru_stime));
        }
        // SAFETY: getpid has no preconditions.
        let pid = unsafe { libc::getpid() };
        let mut task = MaybeUninit::<libc::proc_taskinfo>::zeroed();
        let size =
            libc::c_int::try_from(size_of::<libc::proc_taskinfo>()).unwrap_or(libc::c_int::MAX);
        // SAFETY: `task` is a `proc_taskinfo` of the size the call is told.
        let filled = unsafe {
            libc::proc_pidinfo(
                pid,
                libc::PROC_PIDTASKINFO,
                0,
                task.as_mut_ptr().cast(),
                size,
            )
        };
        if filled == size {
            // SAFETY: the call filled the whole structure.
            let task = unsafe { task.assume_init() };
            process.resident_bytes = Some(task.pti_resident_size);
            process.virtual_bytes = Some(task.pti_virtual_size);
            process.threads = u64::try_from(task.pti_threadnum).ok();
        }
        let mut bsd = MaybeUninit::<libc::proc_bsdinfo>::zeroed();
        let size =
            libc::c_int::try_from(size_of::<libc::proc_bsdinfo>()).unwrap_or(libc::c_int::MAX);
        // SAFETY: `bsd` is a `proc_bsdinfo` of the size the call is told.
        let filled = unsafe {
            libc::proc_pidinfo(
                pid,
                libc::PROC_PIDTBSDINFO,
                0,
                bsd.as_mut_ptr().cast(),
                size,
            )
        };
        if filled == size {
            // SAFETY: the call filled the whole structure.
            let bsd = unsafe { bsd.assume_init() };
            #[expect(
                clippy::cast_precision_loss,
                clippy::as_conversions,
                reason = "seconds since 1970, well within an f64's mantissa"
            )]
            let start = bsd.pbi_start_tvsec as f64 + bsd.pbi_start_tvusec as f64 / 1e6;
            process.start_time_seconds = Some(start);
        }
        let mut limit = MaybeUninit::<libc::rlimit>::zeroed();
        // SAFETY: `limit` is an `rlimit` for the call to fill.
        if unsafe { libc::getrlimit(libc::RLIMIT_NOFILE, limit.as_mut_ptr()) } == 0 {
            // SAFETY: the call succeeded, so it filled `limit`.
            process.max_fds = Some(unsafe { limit.assume_init() }.rlim_cur);
        }
        process.open_fds = std::fs::read_dir("/dev/fd")
            .ok()
            .and_then(|entries| u64::try_from(entries.count()).ok());
        process
    }

    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    pub(super) fn read() -> Process {
        Process::default()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(families: &[Vec<Stat>]) -> String {
        crate::metrics::text_metrics(families)
    }

    #[test]
    fn a_histogram_is_cumulative_with_inf_last() {
        let mut histogram = Histogram::default();
        for seconds in [0.001, 0.02, 0.02, 3.0, 120.0] {
            histogram.observe(seconds);
        }
        let Value::Histogram {
            buckets,
            sum,
            count,
        } = histogram.value()
        else {
            panic!("not a histogram");
        };
        assert_eq!(count, 5);
        assert!((sum - 123.041).abs() < 1e-9);
        assert_eq!(buckets.len(), BUCKETS.len() + 1);
        assert_eq!(buckets[0], (0.005, 1));
        assert_eq!(buckets[2], (0.025, 3));
        assert_eq!(buckets[9], (5.0, 4));
        assert_eq!(buckets[12], (60.0, 4));
        assert_eq!(buckets[13], (f64::INFINITY, 5));
    }

    #[test]
    fn runs_are_counted_by_page_kind_cause_and_status() {
        let observer = Arc::new(Observer::new("", Vec::new()));
        drop(observer.start_run(RunKind::Script, Duration::ZERO));
        observer.end_run(
            "/",
            RunKind::Script,
            RunCause::Start,
            RunStatus::Success,
            Duration::from_millis(20),
        );
        observer.end_run(
            "/",
            RunKind::Script,
            RunCause::Interaction,
            RunStatus::Error,
            Duration::from_millis(30),
        );
        let executing = observer.start_run(RunKind::Fragment, Duration::from_millis(7));
        let scraped = text(&observer.run_families(SchedulerGauges {
            waiting: 2,
            slots: 4,
        }));
        drop(executing);
        assert!(scraped.contains(
            "blitnoi_runs_total{cause=\"start\",kind=\"script\",page=\"/\",status=\"success\"} 1\n"
        ));
        assert!(scraped.contains(
            "blitnoi_runs_total{cause=\"interaction\",kind=\"script\",page=\"/\",status=\"error\"} 1\n"
        ));
        assert!(scraped.contains("# TYPE blitnoi_run_duration_seconds histogram\n"));
        assert!(scraped.contains("# UNIT blitnoi_run_duration_seconds seconds\n"));
        assert!(scraped.contains(
            "blitnoi_run_duration_seconds_bucket{kind=\"script\",page=\"/\",le=\"0.025\"} 1\n"
        ));
        assert!(
            scraped.contains("blitnoi_run_duration_seconds_count{kind=\"script\",page=\"/\"} 2\n")
        );
        assert!(
            scraped.contains("blitnoi_run_wait_seconds_bucket{kind=\"fragment\",le=\"0.01\"} 1\n")
        );
        assert!(scraped.contains("blitnoi_runs_executing 1\n"));
        assert!(scraped.contains("blitnoi_runs_waiting 2\n"));
        assert!(scraped.contains("blitnoi_run_slots 4\n"));
        assert_eq!(observer.executing.load(Ordering::Relaxed), 0);
    }

    #[test]
    #[expect(
        clippy::significant_drop_tightening,
        reason = "read to the end of the test"
    )]
    fn pages_beyond_the_limit_count_as_other() {
        let observer = Observer::new("", Vec::new());
        for page in 0..MAX_PAGES + 5 {
            observer.end_run(
                &format!("/page{page}"),
                RunKind::Script,
                RunCause::Navigation,
                RunStatus::Success,
                Duration::ZERO,
            );
        }
        let runs = observer.runs.lock().unwrap();
        assert_eq!(runs.pages.len(), MAX_PAGES + 1);
        let (page, other) = runs.pages.last().unwrap();
        assert_eq!(page, "other");
        assert_eq!(other.durations[0].count, 5);
        assert!(observer.warned_pages.load(Ordering::Relaxed));
    }

    #[test]
    fn routes_are_classified_below_the_base_path() {
        for (path, route) in [
            ("/", Route::Static),
            ("/static/js/main.js", Route::Static),
            ("/page_two", Route::Static),
            ("/_blitnoi/session", Route::Blitnoi),
            ("/_stcore/metrics", Route::Stcore),
            ("/healthz", Route::Stcore),
            ("/_stcore/upload_file/s/f", Route::Upload),
            ("/_stcore/bidi-components/c/index.js", Route::Component),
            ("/component/c/index.html", Route::Component),
            ("/media/abc.png", Route::Media),
            ("/auth/login", Route::Auth),
            ("/oauth2callback", Route::Auth),
            ("/_blitnoi/auth/sign-in", Route::Auth),
            ("/_blitnoi/cookies", Route::Blitnoi),
        ] {
            assert_eq!(Route::of(path, ""), route, "{path}");
            assert_eq!(Route::of(&format!("/base{path}"), "/base"), route, "{path}");
        }
    }

    #[test]
    fn http_requests_are_counted_by_route_and_status_class() {
        let observer = Observer::new("", Vec::new());
        observer.record_http(Route::Static, 200, Duration::from_millis(1));
        observer.record_http(Route::Static, 304, Duration::from_millis(1));
        observer.record_http(Route::Stcore, 101, Duration::from_millis(2));
        observer.record_http(Route::Media, 404, Duration::from_millis(3));
        observer.traffic.received(10);
        observer.traffic.sent(100);
        observer.traffic.sent(50);
        let scraped = text(&observer.traffic_families());
        for line in [
            "blitnoi_http_requests_total{code=\"2xx\",route=\"static\"} 1\n",
            "blitnoi_http_requests_total{code=\"3xx\",route=\"static\"} 1\n",
            "blitnoi_http_requests_total{code=\"1xx\",route=\"stcore\"} 1\n",
            "blitnoi_http_requests_total{code=\"4xx\",route=\"media\"} 1\n",
            "blitnoi_http_request_duration_seconds_count{route=\"static\"} 2\n",
            "blitnoi_websocket_messages_total{direction=\"in\"} 1\n",
            "blitnoi_websocket_messages_total{direction=\"out\"} 2\n",
            "blitnoi_websocket_bytes_total{direction=\"out\"} 150\n",
        ] {
            assert!(scraped.contains(line), "{line} not in\n{scraped}");
        }
        assert!(!scraped.contains("route=\"upload\""));
    }

    #[test]
    fn a_stat_line_of_proc_is_read_past_the_command_name() {
        let stat = "4242 (my (odd) name) S 1 4242 4242 0 -1 4194560 100 0 0 0 250 50 0 0 \
                    20 0 12 0 1000 104857600 2560 18446744073709551615";
        let process =
            process::parse_stat(stat, Some(100), Some(4096), Some(1_700_000_000)).unwrap();
        assert_eq!(process.cpu_seconds, Some(3.0));
        assert_eq!(process.threads, Some(12));
        assert_eq!(process.start_time_seconds, Some(1_700_000_010.0));
        assert_eq!(process.virtual_bytes, Some(104_857_600));
        assert_eq!(process.resident_bytes, Some(2560 * 4096));
        let limits = "Limit                     Soft Limit           Hard Limit           Units\n\
                      Max open files            1024                 524288               files\n";
        assert_eq!(process::parse_max_fds(limits), Some(1024));
    }

    #[cfg(target_os = "linux")]
    #[test]
    #[cfg_attr(
        miri,
        ignore = "reads the clock ticks with sysconf, which Miri does not emulate"
    )]
    fn the_process_of_the_test_is_read() {
        let process = process::read();
        assert!(process.cpu_seconds.is_some_and(|seconds| seconds > 0.0));
        assert!(
            process
                .resident_bytes
                .is_some_and(|bytes| bytes > 1_000_000)
        );
        assert!(process.threads.is_some_and(|threads| threads >= 1));
        assert!(process.open_fds.is_some_and(|fds| fds >= 3));
        assert!(process.max_fds.is_some_and(|fds| fds >= 3));
        assert!(
            process
                .start_time_seconds
                .is_some_and(|seconds| seconds > 1.6e9)
        );
    }

    #[test]
    #[cfg_attr(
        miri,
        ignore = "reads the clock ticks with sysconf, which Miri does not emulate"
    )]
    fn info_and_process_families_are_written() {
        let observer = Observer::new(
            "",
            vec![
                ("version".to_owned(), "0.1.0".to_owned()),
                ("python".to_owned(), "3.13.5".to_owned()),
            ],
        );
        let scraped = text(&observer.process_families());
        assert!(scraped.contains("# TYPE blitnoi info\n"));
        assert!(scraped.contains("blitnoi_info{python=\"3.13.5\",version=\"0.1.0\"} 1\n"));
        #[cfg(target_os = "linux")]
        {
            assert!(scraped.contains("# TYPE process_cpu_seconds counter\n"));
            assert!(scraped.contains("process_cpu_seconds_total "));
            assert!(scraped.contains("# UNIT process_resident_memory_bytes bytes\n"));
        }
    }
}
