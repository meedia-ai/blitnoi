// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Streamlit's `/_stcore/metrics` endpoint: the memory of the caches and the
//! session events, in the `OpenMetrics` text format, or as a protobuf
//! `MetricSet` for clients that accept one.

use std::borrow::Cow;
use std::collections::HashSet;
use std::fmt::Write as _;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock, Mutex, OnceLock, PoisonError};
use std::time::{Duration, Instant};

use axum::extract::{RawQuery, State};
use axum::http::header::{
    ACCEPT, ACCESS_CONTROL_ALLOW_HEADERS, ACCESS_CONTROL_ALLOW_METHODS, AUTHORIZATION,
    CONTENT_TYPE, WWW_AUTHENTICATE,
};
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse as _, Response};
use blitnoi_proto::openmetrics;
use prost::Message as _;

use crate::log::{Level, log};
use crate::media::media_files;
use crate::script::ScriptRunner;
use crate::session::{App, DurableCounts};
use crate::uploads::uploaded_files;
use crate::{allow_origin, percent_decode};

const CACHE_MEMORY_FAMILY: &str = "cache_memory_bytes";
// The cached functions' families of Streamlit 1.67.
const CACHE_LOOKUPS_FAMILY: &str = "cache_lookups";
const CACHE_COMPUTE_DURATION_FAMILY: &str = "cache_compute_duration_seconds";
const CACHE_WAIT_DURATION_FAMILY: &str = "cache_wait_duration_seconds";
const CACHE_EVICTIONS_FAMILY: &str = "cache_evictions";
const CACHE_BACKGROUND_REFRESHES_FAMILY: &str = "cache_background_refreshes";
const CACHE_FUNCTION_FAMILIES: [&str; 5] = [
    CACHE_LOOKUPS_FAMILY,
    CACHE_COMPUTE_DURATION_FAMILY,
    CACHE_WAIT_DURATION_FAMILY,
    CACHE_EVICTIONS_FAMILY,
    CACHE_BACKGROUND_REFRESHES_FAMILY,
];
// What Blitnoï adds to them, with the run metrics only
// (`docs/specs/speci_issue_9159.md`, FR-5).
const CACHE_SHARED_HITS_FAMILY: &str = "blitnoi_cache_shared_hits";
const CACHE_ENTRIES_FAMILY: &str = "blitnoi_cache_entries";
const SESSION_EVENTS_FAMILY: &str = "session_events";
const SESSION_DURATION_FAMILY: &str = "session_duration_seconds";
const ACTIVE_SESSIONS_FAMILY: &str = "active_sessions";
const USER_SESSION_EVENTS_FAMILY: &str = "user_session_events";
// Blitnoï's families, with a shared cache only (docs/specs/speci_issue_5849.md,
// FR-25).
const STORAGE_REQUESTS_FAMILY: &str = "blitnoi_cache_storage_requests";
const STORAGE_DEGRADED_FAMILY: &str = "blitnoi_cache_storage_degraded";
// Overload (docs/specs/overload.md), with a limit only.
const OVERLOADED_FAMILY: &str = "blitnoi_overloaded";
const REFUSED_SESSIONS_FAMILY: &str = "blitnoi_refused_sessions";
// Background tasks (docs/specs/speci_issue_6687.md, FR-12), once an app
// starts one.
// Signing in (docs/specs/speci_issue_8518.md, FR-26), once a provider or
// the gate is in use.
const AUTH_SIGN_INS_FAMILY: &str = "blitnoi_auth_sign_ins";
const AUTH_THROTTLED_FAMILY: &str = "blitnoi_auth_throttled";
const AUTH_ACTIVE_FAMILY: &str = "blitnoi_auth_active_sign_ins";
const AUTH_HASH_WAITING_FAMILY: &str = "blitnoi_auth_hash_waiting";
const AUTH_LDAP_SECONDS_FAMILY: &str = "blitnoi_auth_ldap_seconds";
const AUTH_GATE_REFUSALS_FAMILY: &str = "blitnoi_auth_gate_refusals";
const GATEWAY_REFUSALS_FAMILY: &str = "blitnoi_gateway_refusals";
const DRAINED_SESSIONS_FAMILY: &str = "blitnoi_sessions_drained";
const AUTH_FAMILIES: [&str; 6] = [
    AUTH_SIGN_INS_FAMILY,
    AUTH_THROTTLED_FAMILY,
    AUTH_ACTIVE_FAMILY,
    AUTH_HASH_WAITING_FAMILY,
    AUTH_LDAP_SECONDS_FAMILY,
    AUTH_GATE_REFUSALS_FAMILY,
];
const TASKS_RUNNING_FAMILY: &str = "blitnoi_background_tasks_running";
const TASKS_CANCELLED_RUNNING_FAMILY: &str = "blitnoi_background_tasks_cancelled_running";
const TASKS_ENDED_FAMILY: &str = "blitnoi_background_tasks_ended";
const TASKS_DURATION_FAMILY: &str = "blitnoi_background_task_duration_seconds";
// Browser storage (docs/specs/speci_issue_5105.md, FR-12), once a script
// used it.
const CLIENT_STORAGE_OPERATIONS_FAMILY: &str = "blitnoi_client_storage_operations";
const CLIENT_STORAGE_FAILURES_FAMILY: &str = "blitnoi_client_storage_failures";
// Durable sessions (docs/specs/speci_issue_6602.md, FR-13), with a store
// only.
const SESSIONS_PARKED_FAMILY: &str = "blitnoi_sessions_parked";
const SESSIONS_EVICTED_FAMILY: &str = "blitnoi_sessions_evicted";
const SESSION_EVICTIONS_FAMILY: &str = "blitnoi_session_evictions";
const SESSION_RESUMES_FAMILY: &str = "blitnoi_session_resumes";
const SESSION_STORE_BYTES_FAMILY: &str = "blitnoi_session_store_bytes";
const SESSION_RESUMES_REFUSED_FAMILY: &str = "blitnoi_session_resumes_refused";
const SESSIONS_TOO_LARGE_FAMILY: &str = "blitnoi_sessions_too_large";
const DURABLE_FAMILIES: [&str; 7] = [
    SESSIONS_PARKED_FAMILY,
    SESSIONS_EVICTED_FAMILY,
    SESSION_EVICTIONS_FAMILY,
    SESSION_RESUMES_FAMILY,
    SESSION_STORE_BYTES_FAMILY,
    SESSION_RESUMES_REFUSED_FAMILY,
    SESSIONS_TOO_LARGE_FAMILY,
];

/// The time a cached function ran for one trigger (`miss` or `refresh`):
/// the cumulative counts at each upper bound, `+Inf` last, then the sum in
/// seconds and the number of runs.
pub(crate) type CacheDuration = (String, Vec<(f64, u64)>, f64, u64);

/// The time callers of a cached function waited for another caller's
/// computation, one observation per call that waited: the cumulative counts
/// at each upper bound, `+Inf` last, then the sum in seconds and the number
/// of calls.
pub(crate) type CacheWaits = (Vec<(f64, u64)>, f64, u64);

/// The metrics of a cached function: those of Streamlit's families, and
/// those Blitnoï adds with the run metrics (`docs/specs/speci_issue_9159.md`,
/// FR-5).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct CacheMetric {
    /// `st_cache_data` or `st_cache_resource`.
    pub cache_type: String,
    /// The function's name, as `cache_memory_bytes` gives it.
    pub cache: String,
    /// The calls that returned a stored value, a stale one or one another
    /// caller computed while they waited included, and those that ran the
    /// function.
    pub hits: u64,
    pub misses: u64,
    /// The time the function ran, by trigger.
    pub durations: Vec<CacheDuration>,
    /// The time calls waited for another caller's computation.
    pub waits: CacheWaits,
    /// The entries removed automatically, by reason.
    pub evictions: Vec<(String, u64)>,
    /// The background refreshes by result; none for a function without
    /// background refresh.
    pub refreshes: Vec<(String, u64)>,
    /// Hits the shared store answered (`docs/specs/speci_issue_5849.md`).
    pub shared_hits: u64,
    /// The entries held in memory.
    pub entries: u64,
}

/// A family of the app's own metrics (`docs/specs/speci_issue_9159.md`,
/// FR-10 to FR-12), as its registry gives it.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct AppFamily {
    pub name: String,
    /// `counter`, `gauge`, `histogram`, `summary`, `info` or `unknown`.
    pub kind: String,
    pub help: String,
    pub unit: String,
    pub metrics: Vec<AppMetric>,
}

/// A metric of an app's family: its labels, its value, and for a histogram
/// its cumulative buckets, for a summary its quantiles, with the sum and
/// the count of its observations.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct AppMetric {
    pub labels: Vec<(String, String)>,
    pub value: f64,
    pub buckets: Vec<(f64, f64)>,
    pub sum: f64,
    pub count: f64,
}

/// Whether the app registered metrics of its own, which a scrape then
/// asks the runner for.
static APP_METRICS: AtomicBool = AtomicBool::new(false);

/// Serves the app's own metrics from now on (FR-10).
pub fn enable_app_metrics() {
    APP_METRICS.store(true, Ordering::Relaxed);
}

/// The names of the app's families left out, each warned about once.
static WARNED_FAMILIES: LazyLock<Mutex<HashSet<String>>> = LazyLock::new(Mutex::default);

/// The families, in the order Streamlit registers their providers.
const FAMILIES: [&str; 10] = [
    CACHE_MEMORY_FAMILY,
    CACHE_LOOKUPS_FAMILY,
    CACHE_COMPUTE_DURATION_FAMILY,
    CACHE_WAIT_DURATION_FAMILY,
    CACHE_EVICTIONS_FAMILY,
    CACHE_BACKGROUND_REFRESHES_FAMILY,
    SESSION_EVENTS_FAMILY,
    SESSION_DURATION_FAMILY,
    ACTIVE_SESSIONS_FAMILY,
    USER_SESSION_EVENTS_FAMILY,
];

/// How long the memory of the caches, which takes a while to measure, is
/// served again, as in Streamlit.
const MEMORY_STATS_TTL: Duration = Duration::from_secs(5);

/// The memory an entry of a cache takes, as Streamlit's `CacheStat`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CacheStat {
    pub category_name: String,
    pub cache_name: String,
    pub byte_length: u64,
}

/// The memory of what the runner keeps, for `cache_memory_bytes`: the
/// entries of `st.cache_data`, of `st.cache_resource`, and the session
/// states of the connected sessions.
#[derive(Clone, Debug, Default)]
pub struct CacheStats {
    pub data: Vec<CacheStat>,
    pub resource: Vec<CacheStat>,
    pub session_state: Vec<CacheStat>,
}

/// The requests of the shared cache to its store, as `(operation, result,
/// count)`, and whether it bypasses the store after failures.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct StorageStats {
    pub requests: Vec<(String, String, u64)>,
    pub degraded: bool,
}

fn storage_stats(stats: &StorageStats, family: &str) -> Vec<Stat> {
    match family {
        STORAGE_REQUESTS_FAMILY => stats
            .requests
            .iter()
            .map(|(operation, result, count)| {
                Stat::counter(
                    STORAGE_REQUESTS_FAMILY,
                    *count,
                    vec![
                        ("operation".to_owned(), operation.clone()),
                        ("result".to_owned(), result.clone()),
                    ],
                    "",
                    "Requests of the shared cache to its store, by operation and result.",
                )
            })
            .collect(),
        STORAGE_DEGRADED_FAMILY => vec![Stat::gauge(
            STORAGE_DEGRADED_FAMILY,
            u64::from(stats.degraded),
            "Whether the shared cache bypasses its store after failures.",
        )],
        _ => Vec::new(),
    }
}

/// The background tasks of the process, for `/_stcore/metrics`.
///
/// How many ended each way, how many functions run now, how many of those
/// were asked to stop and run on, and the seconds they have run in all
/// (`docs/specs/speci_issue_6687.md`, FR-12 and §9 Q6).
#[derive(Debug)]
pub struct TaskStats {
    pub ended: Vec<(String, u64)>,
    pub running: u64,
    pub cancelled_running: u64,
    pub seconds: f64,
}

fn task_stats(stats: &TaskStats, family: &str) -> Vec<Stat> {
    match family {
        TASKS_RUNNING_FAMILY => vec![Stat::gauge(
            TASKS_RUNNING_FAMILY,
            stats.running,
            "Background tasks whose function has not returned.",
        )],
        TASKS_CANCELLED_RUNNING_FAMILY => vec![Stat::gauge(
            TASKS_CANCELLED_RUNNING_FAMILY,
            stats.cancelled_running,
            "Background tasks cancelled or superseded whose function has not returned.",
        )],
        TASKS_ENDED_FAMILY => stats
            .ended
            .iter()
            .map(|(status, count)| {
                Stat::counter(
                    TASKS_ENDED_FAMILY,
                    *count,
                    vec![("status".to_owned(), status.clone())],
                    "",
                    "Total count of background tasks that ended, by status.",
                )
            })
            .collect(),
        TASKS_DURATION_FAMILY => {
            // Whole seconds, as the session durations are counted.
            let seconds = whole(stats.seconds);
            vec![Stat::counter(
                TASKS_DURATION_FAMILY,
                seconds,
                Vec::new(),
                "seconds",
                "Total time background tasks have run, in seconds.",
            )]
        }
        _ => Vec::new(),
    }
}

fn auth_stats(stats: &crate::auth::AuthStats, family: &str) -> Vec<Stat> {
    match family {
        AUTH_SIGN_INS_FAMILY => stats
            .sign_ins
            .iter()
            .map(|(provider, result, count)| {
                Stat::counter(
                    AUTH_SIGN_INS_FAMILY,
                    *count,
                    vec![
                        ("provider".to_owned(), provider.clone()),
                        ("result".to_owned(), result.clone()),
                    ],
                    "",
                    "Total count of sign-in attempts, by provider and result.",
                )
            })
            .collect(),
        AUTH_THROTTLED_FAMILY => vec![Stat::counter(
            AUTH_THROTTLED_FAMILY,
            stats.throttled,
            Vec::new(),
            "",
            "Total count of sign-in attempts refused by throttling.",
        )],
        AUTH_ACTIVE_FAMILY => vec![Stat::gauge(
            AUTH_ACTIVE_FAMILY,
            stats.active_sign_ins,
            "Sign-ins that have not ended.",
        )],
        AUTH_HASH_WAITING_FAMILY => vec![Stat::gauge(
            AUTH_HASH_WAITING_FAMILY,
            stats.hash_waiting,
            "Password hashes that wait for their turn.",
        )],
        AUTH_LDAP_SECONDS_FAMILY => {
            // Whole seconds, as the session durations are counted.
            let seconds = whole(stats.ldap_seconds);
            vec![Stat::counter(
                AUTH_LDAP_SECONDS_FAMILY,
                seconds,
                Vec::new(),
                "seconds",
                "Total time spent asking the directory, in seconds.",
            )]
        }
        AUTH_GATE_REFUSALS_FAMILY => vec![Stat::counter(
            AUTH_GATE_REFUSALS_FAMILY,
            crate::auth::gate_refusals(),
            Vec::new(),
            "",
            "Total count of requests the gate refused.",
        )],
        _ => Vec::new(),
    }
}

fn client_storage_stats(operations: u64, failures: &[(String, u64)], family: &str) -> Vec<Stat> {
    match family {
        CLIENT_STORAGE_OPERATIONS_FAMILY => vec![Stat::counter(
            CLIENT_STORAGE_OPERATIONS_FAMILY,
            operations,
            Vec::new(),
            "",
            "Total count of operations on browser storage sent to browsers.",
        )],
        CLIENT_STORAGE_FAILURES_FAMILY => failures
            .iter()
            .map(|(reason, count)| {
                Stat::counter(
                    CLIENT_STORAGE_FAILURES_FAMILY,
                    *count,
                    vec![("reason".to_owned(), reason.clone())],
                    "",
                    "Total count of operations on browser storage browsers failed to apply, by reason.",
                )
            })
            .collect(),
        _ => Vec::new(),
    }
}

fn durable_stats(counts: &DurableCounts, family: &str) -> Vec<Stat> {
    match family {
        SESSIONS_PARKED_FAMILY => vec![Stat::gauge(
            SESSIONS_PARKED_FAMILY,
            counts.parked,
            "Current number of sessions waiting in memory for their browser.",
        )],
        SESSIONS_EVICTED_FAMILY => vec![Stat::gauge(
            SESSIONS_EVICTED_FAMILY,
            counts.evicted,
            "Current number of sessions this process wrote to the store and dropped.",
        )],
        SESSION_EVICTIONS_FAMILY => vec![Stat::counter(
            SESSION_EVICTIONS_FAMILY,
            counts.evictions,
            Vec::new(),
            "",
            "Total count of sessions written to the store.",
        )],
        SESSION_RESUMES_FAMILY => counts
            .resumes
            .iter()
            .map(|(source, count)| {
                Stat::counter(
                    SESSION_RESUMES_FAMILY,
                    *count,
                    vec![("source".to_owned(), (*source).to_owned())],
                    "",
                    "Total count of sessions resumed, by where their state was.",
                )
            })
            .collect(),
        SESSION_STORE_BYTES_FAMILY => [
            ("written", counts.bytes_written),
            ("read", counts.bytes_read),
        ]
        .into_iter()
        .map(|(direction, bytes)| {
            Stat::counter(
                SESSION_STORE_BYTES_FAMILY,
                bytes,
                vec![("direction".to_owned(), direction.to_owned())],
                "bytes",
                "Total size of the session states written to the store and read from it.",
            )
        })
        .collect(),
        SESSION_RESUMES_REFUSED_FAMILY => counts
            .refused
            .iter()
            .map(|(reason, count)| {
                Stat::counter(
                    SESSION_RESUMES_REFUSED_FAMILY,
                    *count,
                    vec![("reason".to_owned(), reason.clone())],
                    "",
                    "Total count of resumes refused, by reason.",
                )
            })
            .collect(),
        SESSIONS_TOO_LARGE_FAMILY => vec![Stat::counter(
            SESSIONS_TOO_LARGE_FAMILY,
            counts.too_large,
            Vec::new(),
            "",
            "Total count of sessions ended rather than written to the store, their state too large.",
        )],
        _ => Vec::new(),
    }
}

fn overload_stats(app: &App, family: &str) -> Vec<Stat> {
    match family {
        OVERLOADED_FAMILY => vec![Stat::gauge(
            OVERLOADED_FAMILY,
            u64::from(app.overloaded()),
            "Whether the app turns new sessions away, its runs waiting too long.",
        )],
        REFUSED_SESSIONS_FAMILY => vec![Stat::counter(
            REFUSED_SESSIONS_FAMILY,
            app.refused_sessions(),
            Vec::new(),
            "",
            "Total count of sessions turned away while the app was overloaded.",
        )],
        _ => Vec::new(),
    }
}

/// Streamlit's `group_cache_stats`: one stat per category and cache, in
/// their order, adding up their bytes.
fn group(mut stats: Vec<CacheStat>) -> Vec<CacheStat> {
    stats.sort_by(|a, b| (&a.category_name, &a.cache_name).cmp(&(&b.category_name, &b.cache_name)));
    let mut grouped: Vec<CacheStat> = Vec::new();
    for stat in stats {
        match grouped.last_mut() {
            Some(last)
                if last.category_name == stat.category_name
                    && last.cache_name == stat.cache_name =>
            {
                last.byte_length = last.byte_length.saturating_add(stat.byte_length);
            }
            _ => grouped.push(stat),
        }
    }
    grouped
}

/// The type of a family, as `OpenMetrics` names it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Kind {
    Counter,
    Gauge,
    Histogram,
    Summary,
    Info,
    Unknown,
}

impl Kind {
    /// What the name of a counter or info sample ends with.
    const fn suffix(self) -> &'static str {
        match self {
            Self::Counter => "_total",
            Self::Info => "_info",
            Self::Gauge | Self::Histogram | Self::Summary | Self::Unknown => "",
        }
    }

    const fn name(self) -> &'static str {
        match self {
            Self::Counter => "counter",
            Self::Gauge => "gauge",
            Self::Histogram => "histogram",
            Self::Summary => "summary",
            Self::Info => "info",
            Self::Unknown => "unknown",
        }
    }

    const fn proto(self) -> openmetrics::MetricType {
        match self {
            Self::Counter => openmetrics::MetricType::Counter,
            Self::Gauge => openmetrics::MetricType::Gauge,
            Self::Histogram => openmetrics::MetricType::Histogram,
            Self::Summary => openmetrics::MetricType::Summary,
            Self::Info => openmetrics::MetricType::Info,
            Self::Unknown => openmetrics::MetricType::Unknown,
        }
    }
}

/// The value of a metric.
#[derive(Clone, Debug)]
pub(crate) enum Value {
    Int(u64),
    Float(f64),
    /// The observations at most each upper bound, cumulative, `+Inf` last;
    /// their sum and their number.
    Histogram {
        buckets: Vec<(f64, u64)>,
        sum: f64,
        count: u64,
    },
    /// The value at each quantile; the sum and number of the observations.
    Summary {
        quantiles: Vec<(f64, f64)>,
        sum: f64,
        count: u64,
    },
}

/// A metric of a family, as Streamlit's `CacheStat`, `CounterStat` and
/// `GaugeStat` write it, and as Blitnoï writes its histograms and the app's
/// own metrics (`docs/specs/speci_issue_9159.md`, FR-8 and FR-12).
#[derive(Clone, Debug)]
pub(crate) struct Stat {
    pub(crate) family: Cow<'static, str>,
    pub(crate) kind: Kind,
    pub(crate) unit: Cow<'static, str>,
    pub(crate) help: Cow<'static, str>,
    /// In the order they are written: cache stats keep theirs, the others
    /// are sorted by name.
    pub(crate) labels: Vec<(String, String)>,
    /// Whether the label values are escaped, which cache stats skip.
    pub(crate) escaped: bool,
    /// Whether a histogram is written as Streamlit's `HistogramStat` writes
    /// it: `le` among the labels in name order, `_sum` before `_count`, and
    /// floats as Python shows them.
    pub(crate) streamlit_histogram: bool,
    pub(crate) value: Value,
}

impl Stat {
    fn cache(stat: CacheStat) -> Self {
        Self {
            family: Cow::Borrowed(CACHE_MEMORY_FAMILY),
            kind: Kind::Gauge,
            unit: Cow::Borrowed("bytes"),
            help: Cow::Borrowed("Total memory consumed by a cache."),
            labels: vec![
                ("cache_type".to_owned(), stat.category_name),
                ("cache".to_owned(), stat.cache_name),
            ],
            escaped: false,
            streamlit_histogram: false,
            value: Value::Int(stat.byte_length),
        }
    }

    pub(crate) fn counter(
        family: &'static str,
        value: u64,
        mut labels: Vec<(String, String)>,
        unit: &'static str,
        help: &'static str,
    ) -> Self {
        labels.sort();
        Self {
            family: Cow::Borrowed(family),
            kind: Kind::Counter,
            unit: Cow::Borrowed(unit),
            help: Cow::Borrowed(help),
            labels,
            escaped: true,
            streamlit_histogram: false,
            value: Value::Int(value),
        }
    }

    pub(crate) const fn gauge(family: &'static str, value: u64, help: &'static str) -> Self {
        Self {
            family: Cow::Borrowed(family),
            kind: Kind::Gauge,
            unit: Cow::Borrowed(""),
            help: Cow::Borrowed(help),
            labels: Vec::new(),
            escaped: true,
            streamlit_histogram: false,
            value: Value::Int(value),
        }
    }

    /// The same histogram, written as Streamlit writes its own.
    pub(crate) const fn written_as_streamlit(mut self) -> Self {
        self.streamlit_histogram = true;
        self
    }

    /// The same metric, with these labels, sorted by name.
    pub(crate) fn with_labels(mut self, mut labels: Vec<(String, String)>) -> Self {
        labels.sort();
        self.labels = labels;
        self
    }

    /// The same metric, with this unit.
    pub(crate) fn with_unit(mut self, unit: &'static str) -> Self {
        self.unit = Cow::Borrowed(unit);
        self
    }

    /// The same metric, with this value.
    pub(crate) fn with_value(mut self, value: Value) -> Self {
        self.value = value;
        self
    }

    /// The same metric, as a family of this type.
    pub(crate) const fn with_kind(mut self, kind: Kind) -> Self {
        self.kind = kind;
        self
    }

    /// The labels, and one more, such as a bucket's `le`.
    fn write_labels(&self, output: &mut String, extra: Option<(&str, &str)>) {
        if self.labels.is_empty() && extra.is_none() {
            return;
        }
        output.push('{');
        let mut labels: Vec<(&str, &str)> = self
            .labels
            .iter()
            .map(|(label, value)| (label.as_str(), value.as_str()))
            .chain(extra)
            .collect();
        if self.streamlit_histogram {
            // Streamlit sorts the bucket's `le` with the other labels.
            labels.sort_unstable();
        }
        for (index, (label, value)) in labels.into_iter().enumerate() {
            if index != 0 {
                output.push(',');
            }
            output.push_str(label);
            output.push_str("=\"");
            if self.escaped {
                write_label_value(output, value);
            } else {
                output.push_str(value);
            }
            output.push('"');
        }
        output.push('}');
    }

    /// One sample: the family's name and `suffix`, the labels, and the value.
    fn write_sample(
        &self,
        output: &mut String,
        suffix: &str,
        extra: Option<(&str, &str)>,
        value: SampleValue,
    ) {
        output.push_str(&self.family);
        output.push_str(suffix);
        self.write_labels(output, extra);
        output.push(' ');
        match value {
            SampleValue::Int(value) => {
                #[expect(
                    clippy::let_underscore_must_use,
                    reason = "writing to a String cannot fail"
                )]
                let _ = write!(output, "{value}");
            }
            SampleValue::Float(value) if self.streamlit_histogram => {
                write_python_float(output, value);
            }
            SampleValue::Float(value) => write_float(output, value),
        }
        output.push('\n');
    }

    /// Appends the lines of the metric, without allocating names or labels.
    fn write_text(&self, output: &mut String) {
        match (&self.value, self.kind) {
            (
                Value::Histogram {
                    buckets,
                    sum,
                    count,
                },
                _,
            ) => {
                let mut bound = String::new();
                for (upper_bound, observations) in buckets {
                    bound.clear();
                    if self.streamlit_histogram && upper_bound.is_finite() {
                        write_python_float(&mut bound, *upper_bound);
                    } else {
                        write_float(&mut bound, *upper_bound);
                    }
                    self.write_sample(
                        output,
                        "_bucket",
                        Some(("le", &bound)),
                        SampleValue::Int(*observations),
                    );
                }
                if self.streamlit_histogram {
                    self.write_sample(output, "_sum", None, SampleValue::Float(*sum));
                    self.write_sample(output, "_count", None, SampleValue::Int(*count));
                } else {
                    self.write_sample(output, "_count", None, SampleValue::Int(*count));
                    self.write_sample(output, "_sum", None, SampleValue::Float(*sum));
                }
            }
            (
                Value::Summary {
                    quantiles,
                    sum,
                    count,
                },
                _,
            ) => {
                let mut quantile = String::new();
                for (at, value) in quantiles {
                    quantile.clear();
                    write_float(&mut quantile, *at);
                    self.write_sample(
                        output,
                        "",
                        Some(("quantile", &quantile)),
                        SampleValue::Float(*value),
                    );
                }
                self.write_sample(output, "_count", None, SampleValue::Int(*count));
                self.write_sample(output, "_sum", None, SampleValue::Float(*sum));
            }
            (Value::Int(value), kind) => {
                self.write_sample(output, kind.suffix(), None, SampleValue::Int(*value));
            }
            (Value::Float(value), kind) => {
                self.write_sample(output, kind.suffix(), None, SampleValue::Float(*value));
            }
        }
    }

    #[cfg(test)]
    fn to_text(&self) -> String {
        let mut output = String::new();
        self.write_text(&mut output);
        output.pop();
        output
    }

    fn to_proto(&self) -> openmetrics::Metric {
        use openmetrics::metric_point::Value as Point;
        #[expect(
            clippy::cast_precision_loss,
            clippy::as_conversions,
            reason = "a metric point is a float"
        )]
        let float = |value: &Value| match value {
            Value::Int(value) => *value as f64,
            Value::Float(value) => *value,
            Value::Histogram { .. } | Value::Summary { .. } => 0.0,
        };
        let int = |value: u64| i64::try_from(value).unwrap_or(i64::MAX);
        let mut labels: Vec<openmetrics::Label> = self
            .labels
            .iter()
            .map(|(name, value)| openmetrics::Label {
                name: name.clone(),
                value: value.clone(),
            })
            .collect();
        let point = match (&self.value, self.kind) {
            (
                Value::Histogram {
                    buckets,
                    sum,
                    count,
                },
                _,
            ) => Point::HistogramValue(openmetrics::HistogramValue {
                sum: Some(openmetrics::histogram_value::Sum::DoubleValue(*sum)),
                count: *count,
                buckets: buckets
                    .iter()
                    .map(
                        |(upper_bound, bucket_count)| openmetrics::histogram_value::Bucket {
                            count: *bucket_count,
                            upper_bound: *upper_bound,
                            exemplar: None,
                        },
                    )
                    .collect(),
                ..Default::default()
            }),
            (
                Value::Summary {
                    quantiles,
                    sum,
                    count,
                },
                _,
            ) => Point::SummaryValue(openmetrics::SummaryValue {
                sum: Some(openmetrics::summary_value::Sum::DoubleValue(*sum)),
                count: *count,
                quantile: quantiles
                    .iter()
                    .map(|(quantile, value)| openmetrics::summary_value::Quantile {
                        quantile: *quantile,
                        value: *value,
                    })
                    .collect(),
                ..Default::default()
            }),
            (Value::Int(value), Kind::Counter) => Point::CounterValue(openmetrics::CounterValue {
                total: Some(openmetrics::counter_value::Total::IntValue(*value)),
                ..Default::default()
            }),
            (Value::Float(value), Kind::Counter) => {
                Point::CounterValue(openmetrics::CounterValue {
                    total: Some(openmetrics::counter_value::Total::DoubleValue(*value)),
                    ..Default::default()
                })
            }
            // The labels of an info metric are its value.
            (_, Kind::Info) => Point::InfoValue(openmetrics::InfoValue {
                info: std::mem::take(&mut labels),
            }),
            (Value::Int(value), Kind::Unknown) => Point::UnknownValue(openmetrics::UnknownValue {
                value: Some(openmetrics::unknown_value::Value::IntValue(int(*value))),
            }),
            (value, Kind::Unknown) => Point::UnknownValue(openmetrics::UnknownValue {
                value: Some(openmetrics::unknown_value::Value::DoubleValue(float(value))),
            }),
            (Value::Int(value), _) => Point::GaugeValue(openmetrics::GaugeValue {
                value: Some(openmetrics::gauge_value::Value::IntValue(int(*value))),
            }),
            (value, _) => Point::GaugeValue(openmetrics::GaugeValue {
                value: Some(openmetrics::gauge_value::Value::DoubleValue(float(value))),
            }),
        };
        openmetrics::Metric {
            labels,
            metric_points: vec![openmetrics::MetricPoint {
                value: Some(point),
                timestamp: None,
            }],
        }
    }
}

/// The value of one line.
#[derive(Clone, Copy)]
enum SampleValue {
    Int(u64),
    Float(f64),
}

/// A float as `OpenMetrics` writes it: `+Inf`, `-Inf` and `NaN` by name,
/// the others as Rust shows them, which reads back exactly.
pub(crate) fn write_float(output: &mut String, value: f64) {
    if value.is_nan() {
        output.push_str("NaN");
    } else if value.is_infinite() {
        output.push_str(if value > 0.0 { "+Inf" } else { "-Inf" });
    } else {
        #[expect(
            clippy::let_underscore_must_use,
            clippy::use_debug,
            reason = "writing to a String cannot fail; Debug writes the float that reads back exactly"
        )]
        let _ = write!(output, "{value:?}");
    }
}

/// A float as Python's `repr` writes it, which Streamlit's histograms use:
/// as [`write_float`] does, but with an exponent of two digits at least and
/// its sign (`1e-05`, `1e+16`).
pub(crate) fn write_python_float(output: &mut String, value: f64) {
    if !value.is_finite() {
        // Python's `inf`, `-inf` and `nan`.
        output.push_str(if value.is_nan() {
            "nan"
        } else if value > 0.0 {
            "inf"
        } else {
            "-inf"
        });
        return;
    }
    let mut written = String::new();
    write_float(&mut written, value);
    let Some((mantissa, exponent)) = written.split_once('e') else {
        output.push_str(&written);
        return;
    };
    output.push_str(mantissa);
    output.push('e');
    let (sign, digits) = exponent
        .strip_prefix('-')
        .map_or(("+", exponent), |digits| ("-", digits));
    output.push_str(sign);
    if digits.len() < 2 {
        output.push('0');
    }
    output.push_str(digits);
}

/// Backslashes, double quotes and newlines escaped, as `OpenMetrics` wants.
#[expect(clippy::string_slice, reason = "ASCII delimiters are UTF-8 boundaries")]
fn write_label_value(output: &mut String, value: &str) {
    let mut start = 0;
    for (index, byte) in value.bytes().enumerate() {
        let escaped = match byte {
            b'\\' => "\\\\",
            b'"' => "\\\"",
            b'\n' => "\\n",
            _ => continue,
        };
        // ASCII delimiters are UTF-8 boundaries; copy the intervening text
        // unchanged, including multibyte characters.
        output.push_str(&value[start..index]);
        output.push_str(escaped);
        // `index` is a byte of `value`: the next one never overflows.
        start = index.saturating_add(1);
    }
    output.push_str(&value[start..]);
}

#[expect(
    clippy::let_underscore_must_use,
    reason = "writing to a String cannot fail"
)]
pub(crate) fn text_metrics(families: &[Vec<Stat>]) -> String {
    let mut output = String::with_capacity(256);
    for stats in families {
        let Some(first) = stats.first() else {
            continue;
        };
        let _ = writeln!(output, "# TYPE {} {}", first.family, first.kind.name());
        if !first.unit.is_empty() {
            let _ = writeln!(output, "# UNIT {} {}", first.family, first.unit);
        }
        let _ = writeln!(output, "# HELP {} {}", first.family, first.help);
        for stat in stats {
            stat.write_text(&mut output);
        }
    }
    output.push_str("# EOF\n");
    output
}

/// Immutable labels shared by the lookup index and metric snapshots.
pub(crate) type UserLabels = Arc<[(String, String)]>;

/// Session events by viewer, in the order viewers and events first came.
pub(crate) type UserEvents = Vec<(UserLabels, Vec<(&'static str, u64)>)>;

/// The counts of session events, which the app keeps.
#[derive(Clone, Debug, Default)]
pub(crate) struct SessionEventCounts {
    pub(crate) connects: u64,
    pub(crate) reconnects: u64,
    pub(crate) disconnects: u64,
    pub(crate) duration_seconds: f64,
    pub(crate) active: u64,
    /// Whether `server.unsafeMetricsUserAttributes` asks for events by
    /// viewer, and their counts: by viewer labels, then by event, in the
    /// order they first came, as Streamlit's dictionaries keep them.
    pub(crate) user_events_enabled: bool,
    pub(crate) user_events: UserEvents,
}

impl SessionEventCounts {
    /// Counts `event` at the viewer's stable position in the ordered list.
    #[expect(
        clippy::indexing_slicing,
        reason = "the caller holds the viewer's position in the list"
    )]
    pub(crate) fn count_user_event_at(&mut self, index: usize, event: &'static str) {
        let events = &mut self.user_events[index].1;
        match events.iter_mut().find(|(known, _)| *known == event) {
            Some((_, count)) => *count = count.saturating_add(1),
            None => events.push((event, 1)),
        }
    }
}

fn session_stats(counts: &SessionEventCounts, family: &str) -> Vec<Stat> {
    const EVENTS_HELP: &str = "Total count of session events by type.";
    let event = |kind: &str, value| {
        Stat::counter(
            SESSION_EVENTS_FAMILY,
            value,
            vec![("type".to_owned(), kind.to_owned())],
            "",
            EVENTS_HELP,
        )
    };
    match family {
        SESSION_EVENTS_FAMILY => vec![
            event("connect", counts.connects),
            event("reconnect", counts.reconnects),
            event("disconnect", counts.disconnects),
        ],
        SESSION_DURATION_FAMILY => {
            // Whole seconds, as Streamlit truncates them.
            let seconds = whole(counts.duration_seconds);
            vec![Stat::counter(
                SESSION_DURATION_FAMILY,
                seconds,
                Vec::new(),
                "seconds",
                "Total time spent in active sessions, in seconds.",
            )]
        }
        ACTIVE_SESSIONS_FAMILY => vec![Stat::gauge(
            ACTIVE_SESSIONS_FAMILY,
            counts.active,
            "Current number of active sessions.",
        )],
        USER_SESSION_EVENTS_FAMILY if counts.user_events_enabled => counts
            .user_events
            .iter()
            .flat_map(|(labels, events)| {
                events.iter().map(move |(event_type, count)| {
                    // `type` wins over a user attribute of that name.
                    let mut labels: Vec<(String, String)> = labels
                        .iter()
                        .filter(|(name, _)| name != "type")
                        .cloned()
                        .collect();
                    labels.push(("type".to_owned(), (*event_type).to_owned()));
                    Stat::counter(
                        USER_SESSION_EVENTS_FAMILY,
                        *count,
                        labels,
                        "",
                        "Total count of session events by type and user.",
                    )
                })
            })
            .collect(),
        _ => Vec::new(),
    }
}

/// The last measure of the memory of the caches, and when it was taken.
pub(crate) type MemoryStats = Arc<tokio::sync::Mutex<Option<(Instant, Vec<CacheStat>)>>>;

/// The memory of the caches, measured again when the last measure is older
/// than [`MEMORY_STATS_TTL`]; requests meanwhile wait for the same measure.
#[expect(
    clippy::significant_drop_tightening,
    reason = "the refresh holds the lock until its measure is published"
)]
async fn memory_stats(app: &Arc<App>, runner: Arc<dyn ScriptRunner>) -> Vec<CacheStat> {
    let mut measured = Arc::clone(app.memory_stats()).lock_owned().await;
    if let Some((at, stats)) = &*measured
        && at.elapsed() < MEMORY_STATS_TTL
    {
        return stats.clone();
    }
    let active_session_ids = app.active_session_ids();
    // The blocking job owns the refresh lock and publishes its result even
    // if this request is cancelled. Later scrapes share that measurement.
    // Grouping and querying uploads/media also stay off the runtime workers.
    tokio::task::spawn_blocking(move || {
        let runner_stats =
            catch_unwind(AssertUnwindSafe(|| runner.cache_stats(&active_session_ids)))
                .unwrap_or_default();
        // Providers in the order Streamlit registers them: data caches,
        // resource caches, uploads, media files, session states.
        let mut stats = group(runner_stats.data);
        stats.extend(group(runner_stats.resource));
        stats.extend(uploaded_files().memory_stats());
        stats.extend(group(media_files().memory_stats()));
        stats.extend(group(runner_stats.session_state));
        *measured = Some((Instant::now(), stats.clone()));
        stats
    })
    .await
    .unwrap_or_default()
}

/// A family of Streamlit 1.68's metrics of the cached functions, as its
/// `cache_metrics` provider writes them: one series per function and label,
/// the functions by cache type and then name.
fn cache_function_family(caches: &[CacheMetric], family: &str) -> Vec<Stat> {
    let labels = |cache: &CacheMetric, name: &str, value: &str| {
        vec![
            ("cache_type".to_owned(), cache.cache_type.clone()),
            ("cache".to_owned(), cache.cache.clone()),
            (name.to_owned(), value.to_owned()),
        ]
    };
    let mut stats = Vec::new();
    for cache in caches {
        match family {
            CACHE_LOOKUPS_FAMILY => {
                for (result, count) in [("hit", cache.hits), ("miss", cache.misses)] {
                    stats.push(Stat::counter(
                        CACHE_LOOKUPS_FAMILY,
                        count,
                        labels(cache, "result", result),
                        "",
                        "Total calls to a cached function by lookup result. A hit returned a \
                         stored value, including after waiting for another caller to compute \
                         it. A miss ran the function. A call stopped while waiting is not \
                         counted.",
                    ));
                }
            }
            CACHE_COMPUTE_DURATION_FAMILY => {
                for (trigger, buckets, sum, count) in &cache.durations {
                    stats.push(
                        Stat::gauge(
                            CACHE_COMPUTE_DURATION_FAMILY,
                            0,
                            "Time spent running a cached function, on a cache miss or a \
                             background refresh.",
                        )
                        .with_kind(Kind::Histogram)
                        .with_unit("seconds")
                        .with_value(Value::Histogram {
                            buckets: buckets.clone(),
                            sum: *sum,
                            count: *count,
                        })
                        .with_labels(labels(cache, "trigger", trigger))
                        .written_as_streamlit(),
                    );
                }
            }
            CACHE_WAIT_DURATION_FAMILY => {
                let (buckets, sum, count) = &cache.waits;
                stats.push(
                    Stat::gauge(
                        CACHE_WAIT_DURATION_FAMILY,
                        0,
                        "Time a call spent blocked while another caller computed the same \
                         value. One observation per call that waited.",
                    )
                    .with_kind(Kind::Histogram)
                    .with_unit("seconds")
                    .with_value(Value::Histogram {
                        buckets: buckets.clone(),
                        sum: *sum,
                        count: *count,
                    })
                    .with_labels(vec![
                        ("cache_type".to_owned(), cache.cache_type.clone()),
                        ("cache".to_owned(), cache.cache.clone()),
                    ])
                    .written_as_streamlit(),
                );
            }
            CACHE_EVICTIONS_FAMILY => {
                for (reason, count) in &cache.evictions {
                    stats.push(Stat::counter(
                        CACHE_EVICTIONS_FAMILY,
                        *count,
                        labels(cache, "reason", reason),
                        "",
                        "Total cache entries removed automatically, by reason. \
                         Explicit clear() calls are not counted.",
                    ));
                }
            }
            CACHE_BACKGROUND_REFRESHES_FAMILY => {
                for (result, count) in &cache.refreshes {
                    stats.push(Stat::counter(
                        CACHE_BACKGROUND_REFRESHES_FAMILY,
                        *count,
                        labels(cache, "result", result),
                        "",
                        "Total background refreshes of stale entries by result. \
                         skipped means the refresh could not be scheduled.",
                    ));
                }
            }
            _ => {}
        }
    }
    stats
}

/// The families Blitnoï adds to Streamlit's for the cached functions, with
/// the run metrics (`docs/specs/speci_issue_9159.md`, FR-5): the lookups the
/// shared store answered, once it answered one, and the entries in memory.
fn cache_families(caches: &[CacheMetric]) -> Vec<Vec<Stat>> {
    let labels = |cache: &CacheMetric| {
        vec![
            ("cache_type".to_owned(), cache.cache_type.clone()),
            ("cache".to_owned(), cache.cache.clone()),
        ]
    };
    let mut shared_hits = Vec::new();
    let mut entries = Vec::new();
    for cache in caches {
        if cache.shared_hits > 0 {
            shared_hits.push(Stat::counter(
                CACHE_SHARED_HITS_FAMILY,
                cache.shared_hits,
                labels(cache),
                "",
                "Total lookups of cached functions the shared store answered.",
            ));
        }
        entries.push(
            Stat::gauge(
                CACHE_ENTRIES_FAMILY,
                cache.entries,
                "Entries of cached functions held in memory.",
            )
            .with_labels(labels(cache)),
        );
    }
    vec![shared_hits, entries]
}

/// Whether the app's family `name` is one Blitnoï serves, which is left out
/// of the app's (FR-11): Streamlit's families, Blitnoï's, and the process's
/// with the run metrics on.
fn reserved_family(name: &str, run_metrics: bool) -> bool {
    FAMILIES.contains(&name)
        || name == "blitnoi"
        || name.starts_with("blitnoi_")
        || (run_metrics && name.starts_with("process_"))
}

/// The metrics of an app's family; `None` for a type Blitnoï does not
/// write.
fn app_family(family: AppFamily) -> Option<Vec<Stat>> {
    let kind = match family.kind.as_str() {
        "counter" => Kind::Counter,
        "gauge" => Kind::Gauge,
        "histogram" => Kind::Histogram,
        "summary" => Kind::Summary,
        "info" => Kind::Info,
        "unknown" => Kind::Unknown,
        _ => return None,
    };
    let name: Cow<'static, str> = Cow::Owned(family.name);
    let unit: Cow<'static, str> = Cow::Owned(family.unit);
    let help: Cow<'static, str> = Cow::Owned(family.help);
    Some(
        family
            .metrics
            .into_iter()
            .map(|metric| Stat {
                family: name.clone(),
                kind,
                unit: unit.clone(),
                help: help.clone(),
                labels: metric.labels,
                escaped: true,
                streamlit_histogram: false,
                value: match kind {
                    Kind::Histogram => Value::Histogram {
                        buckets: metric
                            .buckets
                            .iter()
                            .map(|(bound, count)| (*bound, whole(*count)))
                            .collect(),
                        sum: metric.sum,
                        count: whole(metric.count),
                    },
                    Kind::Summary => Value::Summary {
                        quantiles: metric.buckets,
                        sum: metric.sum,
                        count: whole(metric.count),
                    },
                    Kind::Info => Value::Int(1),
                    Kind::Counter | Kind::Gauge | Kind::Unknown => Value::Float(metric.value),
                },
            })
            .collect(),
    )
}

/// Logs once that the app's family `name` is left out, and why.
fn warn_left_out(name: &str, why: &str) {
    let first = WARNED_FAMILIES
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .insert(name.to_owned());
    if first {
        log(
            Level::Warning,
            &format!("The app's metric family {name:?} is left out of /_stcore/metrics: {why}."),
        );
    }
}

/// Whether the request carries the bearer token `/_stcore/metrics`
/// requires (FR-25), compared in constant time.
/// Whether a request carries `token` as its bearer token, compared in
/// the same time whatever it holds.
pub(crate) fn authorized(headers: &HeaderMap, token: &str) -> bool {
    let Some(given) = headers
        .get(AUTHORIZATION)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| {
            let (scheme, credentials) = value.split_once(' ')?;
            scheme
                .eq_ignore_ascii_case("bearer")
                .then(|| credentials.trim())
        })
    else {
        return false;
    };
    let (given, token) = (given.as_bytes(), token.as_bytes());
    given.len() == token.len()
        && given
            .iter()
            .zip(token)
            .fold(0_u8, |differ, (a, b)| differ | (a ^ b))
            == 0
}

/// The families the query asks for with `families`; `None` for all.
fn requested_families(query: Option<&str>) -> Option<Vec<String>> {
    let requested: Vec<String> = query
        .unwrap_or_default()
        .split('&')
        .filter_map(|pair| {
            let (name, value) = pair.split_once('=').unwrap_or((pair, ""));
            let name = percent_decode(&name.replace('+', " "));
            (name == "families").then(|| percent_decode(&value.replace('+', " ")))
        })
        .collect();
    (!requested.is_empty()).then_some(requested)
}

/// The whole part of a count or a duration in seconds: 0 below zero and
/// for `NaN`, the largest count above it.
#[expect(
    clippy::as_conversions,
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    reason = "a saturating cast is the meaning"
)]
const fn whole(value: f64) -> u64 {
    value as u64
}

#[expect(
    clippy::too_many_lines,
    reason = "the families, one block each, in the order they are served"
)]
pub(crate) async fn serve(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
) -> Response {
    if let Some(token) = &app.http_options().metrics_token
        && !authorized(&headers, token)
    {
        let mut response = (
            StatusCode::UNAUTHORIZED,
            [(WWW_AUTHENTICATE, "Bearer")],
            "Unauthorized",
        )
            .into_response();
        allow_origin(&mut response, &app, &headers);
        return response;
    }
    let requested = requested_families(query.as_deref());
    let wants = |family: &str| {
        requested
            .as_ref()
            .is_none_or(|requested| requested.iter().any(|name| name == family))
    };
    let counts = OnceLock::new();
    let mut families: Vec<Vec<Stat>> = Vec::new();
    families.extend(crate::session_metrics::families(&wants));
    // The cached functions' metrics, which Streamlit's families and, with
    // the run metrics, Blitnoï's own read.
    let caches = if CACHE_FUNCTION_FAMILIES.iter().any(|family| wants(family))
        || (app.observer().is_some()
            && [CACHE_SHARED_HITS_FAMILY, CACHE_ENTRIES_FAMILY]
                .iter()
                .any(|family| wants(family)))
    {
        let cache_runner = Arc::clone(&runner);
        tokio::task::spawn_blocking(move || cache_runner.cache_metrics())
            .await
            .unwrap_or_default()
    } else {
        Vec::new()
    };
    for family in FAMILIES {
        if !wants(family) {
            continue;
        }
        let stats = if family == CACHE_MEMORY_FAMILY {
            memory_stats(&app, Arc::clone(&runner))
                .await
                .into_iter()
                .map(Stat::cache)
                .collect()
        } else if CACHE_FUNCTION_FAMILIES.contains(&family) {
            cache_function_family(&caches, family)
        } else {
            session_stats(
                counts.get_or_init(|| app.session_event_counts(wants(USER_SESSION_EVENTS_FAMILY))),
                family,
            )
        };
        families.push(stats);
    }
    let task_runner = Arc::clone(&runner);
    let auth_runner = Arc::clone(&runner);
    let app_runner = Arc::clone(&runner);
    let storage = if wants(STORAGE_REQUESTS_FAMILY) || wants(STORAGE_DEGRADED_FAMILY) {
        tokio::task::spawn_blocking(move || runner.storage_stats())
            .await
            .ok()
            .flatten()
    } else {
        None
    };
    if let Some(storage) = storage {
        for family in [STORAGE_REQUESTS_FAMILY, STORAGE_DEGRADED_FAMILY] {
            if wants(family) {
                families.push(storage_stats(&storage, family));
            }
        }
    }
    if app.reports_durable_sessions() && DURABLE_FAMILIES.iter().any(|family| wants(family)) {
        let durable = app.durable_counts();
        for family in DURABLE_FAMILIES {
            if wants(family) {
                let stats = durable_stats(&durable, family);
                // A family with nothing to count yet is left out.
                if !stats.is_empty() {
                    families.push(stats);
                }
            }
        }
    }
    if app.turns_sessions_away() {
        for family in [OVERLOADED_FAMILY, REFUSED_SESSIONS_FAMILY] {
            if wants(family) {
                families.push(overload_stats(&app, family));
            }
        }
    }
    // The gateway's refusals by reason, and the browsers a draining process
    // turned away (docs/specs/gateway_contract.md, FR-11, FR-15).
    if let Some(gateway) = &app.http_options().gateway {
        if wants(GATEWAY_REFUSALS_FAMILY) {
            families.push(
                crate::gateway::Refusal::ALL
                    .iter()
                    .map(|reason| {
                        Stat::counter(
                            GATEWAY_REFUSALS_FAMILY,
                            gateway.refusals(*reason),
                            vec![("reason".to_owned(), reason.name().to_owned())],
                            "",
                            "Total count of requests refused for their gateway assertion, by reason.",
                        )
                    })
                    .collect(),
            );
        }
        if wants(DRAINED_SESSIONS_FAMILY) {
            families.push(vec![Stat::counter(
                DRAINED_SESSIONS_FAMILY,
                app.drained_sessions(),
                Vec::new(),
                "",
                "Total count of new sessions turned away while draining.",
            )]);
        }
    }
    let tasks = if wants(TASKS_RUNNING_FAMILY)
        || wants(TASKS_CANCELLED_RUNNING_FAMILY)
        || wants(TASKS_ENDED_FAMILY)
        || wants(TASKS_DURATION_FAMILY)
    {
        tokio::task::spawn_blocking(move || task_runner.task_stats())
            .await
            .ok()
            .flatten()
    } else {
        None
    };
    if let Some(tasks) = tasks {
        for family in [
            TASKS_RUNNING_FAMILY,
            TASKS_CANCELLED_RUNNING_FAMILY,
            TASKS_ENDED_FAMILY,
            TASKS_DURATION_FAMILY,
        ] {
            if wants(family) {
                families.push(task_stats(&tasks, family));
            }
        }
    }
    if app.http_options().auth_pages && AUTH_FAMILIES.iter().any(|family| wants(family)) {
        let auth = tokio::task::spawn_blocking(move || auth_runner.auth_stats())
            .await
            .ok()
            .flatten()
            .unwrap_or_default();
        for family in AUTH_FAMILIES {
            if wants(family) {
                let stats = auth_stats(&auth, family);
                // A family with nothing to count yet is left out.
                if !stats.is_empty() {
                    families.push(stats);
                }
            }
        }
    }
    if let Some((operations, failures)) = crate::client_storage::client_storage().metrics() {
        for family in [
            CLIENT_STORAGE_OPERATIONS_FAMILY,
            CLIENT_STORAGE_FAILURES_FAMILY,
        ] {
            if wants(family) {
                let stats = client_storage_stats(operations, &failures, family);
                // A family with no failures yet is left out, as it has no
                // point to show.
                if !stats.is_empty() {
                    families.push(stats);
                }
            }
        }
    }
    // The run metrics (docs/specs/speci_issue_9159.md, FR-3 to FR-7): the
    // runs, the caches, the traffic and the process, after every family
    // Streamlit and the other extensions serve (C-2).
    if let Some(observer) = app.observer() {
        let mut run_families = observer.run_families(app.scheduler_gauges());
        run_families.extend(cache_families(&caches));
        run_families.extend(observer.traffic_families());
        run_families.extend(observer.process_families());
        families.extend(
            run_families
                .into_iter()
                .filter(|stats| stats.first().is_some_and(|first| wants(&first.family))),
        );
    }
    // The app's own metrics (FR-10 to FR-12), last.
    if APP_METRICS.load(Ordering::Relaxed) {
        let app_families = tokio::task::spawn_blocking(move || app_runner.app_metric_families())
            .await
            .unwrap_or_default();
        let run_metrics = app.observer().is_some();
        for family in app_families {
            if reserved_family(&family.name, run_metrics) {
                warn_left_out(&family.name, "Blitnoï serves a family of that name");
                continue;
            }
            if !wants(&family.name) {
                continue;
            }
            let name = family.name.clone();
            match app_family(family) {
                Some(stats) if !stats.is_empty() => families.push(stats),
                Some(_) => {}
                None => warn_left_out(&name, "its type is not one Blitnoï writes"),
            }
        }
    }
    let accepts_protobuf = headers
        .get(ACCEPT)
        .and_then(|accept| accept.to_str().ok())
        .is_some_and(|accept| accept.contains("application/x-protobuf"));
    let mut response = if accepts_protobuf {
        let metric_set = openmetrics::MetricSet {
            metric_families: families
                .iter()
                .filter_map(|stats| {
                    let first = stats.first()?;
                    Some(openmetrics::MetricFamily {
                        name: first.family.to_string(),
                        r#type: first.kind.proto().into(),
                        unit: first.unit.to_string(),
                        help: first.help.to_string(),
                        metrics: stats.iter().map(Stat::to_proto).collect(),
                    })
                })
                .collect(),
        };
        (
            [(CONTENT_TYPE, "application/x-protobuf")],
            metric_set.encode_to_vec(),
        )
            .into_response()
    } else {
        (
            [(CONTENT_TYPE, "application/openmetrics-text")],
            text_metrics(&families),
        )
            .into_response()
    };
    allow_origin(&mut response, &app, &headers);
    response
}

pub(crate) async fn preflight(State(app): State<Arc<App>>, headers: HeaderMap) -> Response {
    // A token travels in a header of its own (docs/specs/speci_issue_9159.md,
    // FR-25).
    let allowed_headers = if app.http_options().metrics_token.is_some() {
        "Accept, Authorization"
    } else {
        "Accept"
    };
    let mut response = (
        StatusCode::NO_CONTENT,
        [
            (ACCESS_CONTROL_ALLOW_METHODS, "GET, OPTIONS"),
            (ACCESS_CONTROL_ALLOW_HEADERS, allowed_headers),
        ],
    )
        .into_response();
    allow_origin(&mut response, &app, &headers);
    response
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;

    #[test]
    #[ignore = "microbenchmark; run in release mode with --ignored --nocapture"]
    fn benchmark_metrics_text() {
        use std::hint::black_box;

        println!("counters | escaped labels | median render time (5 batches)");
        for (count, escaped, iterations) in [
            (0, false, 10_000),
            (100, false, 100),
            (10_000, false, 10),
            (10_000, true, 10),
        ] {
            let mut families = vec![vec![Stat::gauge(
                ACTIVE_SESSIONS_FAMILY,
                1,
                "Active sessions.",
            )]];
            families.push(
                (0..count)
                    .map(|index| {
                        let user = if escaped {
                            format!("user-\"{index}\"\\équipe\n@example.test")
                        } else {
                            format!("user-{index}@example.test")
                        };
                        Stat::counter(
                            USER_SESSION_EVENTS_FAMILY,
                            index + 1,
                            vec![
                                ("email".into(), user),
                                ("role".into(), "reader".into()),
                                ("type".into(), "connect".into()),
                            ],
                            "",
                            "Total session events by user.",
                        )
                    })
                    .collect(),
            );
            let render = || black_box(text_metrics(black_box(&families)));
            for _ in 0..20 {
                render();
            }
            let mut samples = Vec::new();
            for _ in 0..5 {
                let started = Instant::now();
                for _ in 0..iterations {
                    render();
                }
                samples.push(started.elapsed() / iterations);
            }
            samples.sort_unstable();
            let output = render();
            assert!(output.ends_with("# EOF\n"));
            assert_eq!(
                output.lines().count(),
                if count == 0 {
                    4
                } else {
                    usize::try_from(count).unwrap() + 6
                }
            );
            println!("{count:>8} | {escaped:>14} | {:?}", samples[2]);
        }
    }

    #[test]
    fn user_event_counts_keep_viewer_and_event_order_across_reconnections() {
        let app = App::new("app.py").with_http_options(crate::HttpOptions {
            metrics_user_attributes: vec!["role".into(), "email".into()],
            ..Default::default()
        });
        let first: Arc<str> = "first".into();
        let second: Arc<str> = "second".into();
        let third: Arc<str> = "third".into();
        let bob = r#"{"email":"bob","role":"reader"}"#;
        let alice = r#"{"email":"alice","role":"writer"}"#;
        app.record_connect(&first, false, bob);
        app.record_connect(
            &second,
            true,
            r#"{"ignored":7,"role":"reader","email":"bob"}"#,
        );
        app.record_connect(&third, false, alice);
        let snapshot = app.session_event_counts(true);
        for id in [&first, &second, &third] {
            app.record_disconnect(id);
        }
        // Reusing a session ID for a different viewer must update the
        // counter its later disconnection will use.
        app.record_connect(&first, true, alice);
        app.record_disconnect(&first);
        let current = app.session_event_counts(true);
        assert_eq!(
            (current.connects, current.reconnects, current.disconnects),
            (2, 2, 4)
        );
        assert_eq!(current.user_events.len(), 2);
        assert_eq!(
            app.session_event_counts(false).user_events,
            Vec::<(Arc<[(String, String)]>, Vec<(&str, u64)>)>::new()
        );
        let lines = |counts: &SessionEventCounts| {
            session_stats(counts, USER_SESSION_EVENTS_FAMILY)
                .iter()
                .map(Stat::to_text)
                .collect::<Vec<_>>()
        };
        assert_eq!(
            lines(&current),
            [
                "user_session_events_total{email=\"bob\",role=\"reader\",type=\"connect\"} 1",
                "user_session_events_total{email=\"bob\",role=\"reader\",type=\"reconnect\"} 1",
                "user_session_events_total{email=\"bob\",role=\"reader\",type=\"disconnect\"} 2",
                "user_session_events_total{email=\"alice\",role=\"writer\",type=\"connect\"} 1",
                "user_session_events_total{email=\"alice\",role=\"writer\",type=\"disconnect\"} 2",
                "user_session_events_total{email=\"alice\",role=\"writer\",type=\"reconnect\"} 1",
            ]
        );
        // Labels may be shared, but a scrape keeps its own counter values.
        assert_eq!(
            lines(&snapshot),
            [
                "user_session_events_total{email=\"bob\",role=\"reader\",type=\"connect\"} 1",
                "user_session_events_total{email=\"bob\",role=\"reader\",type=\"reconnect\"} 1",
                "user_session_events_total{email=\"alice\",role=\"writer\",type=\"connect\"} 1",
            ]
        );
    }

    #[derive(Default)]
    struct CountingRunner {
        memory_calls: AtomicUsize,
        storage_calls: AtomicUsize,
        panic_on_first_measurement: bool,
    }

    impl ScriptRunner for CountingRunner {
        fn run(&self, _: crate::ScriptRun) {}

        fn cache_stats(&self, _: &[String]) -> CacheStats {
            let previous_calls = self.memory_calls.fetch_add(1, Ordering::Relaxed);
            assert!(
                !self.panic_on_first_measurement || previous_calls != 0,
                "memory provider failed"
            );
            CacheStats {
                data: vec![cache_stat("st_cache_data", "example", 42)],
                ..Default::default()
            }
        }

        fn storage_stats(&self) -> Option<StorageStats> {
            self.storage_calls.fetch_add(1, Ordering::Relaxed);
            Some(StorageStats::default())
        }
    }

    struct BlockingRunner {
        calls: AtomicUsize,
        started: tokio::sync::Notify,
        released: Mutex<std::sync::mpsc::Receiver<()>>,
    }

    impl ScriptRunner for BlockingRunner {
        fn run(&self, _: crate::ScriptRun) {}

        fn cache_stats(&self, _: &[String]) -> CacheStats {
            if self.calls.fetch_add(1, Ordering::Relaxed) == 0 {
                self.started.notify_one();
                self.released
                    .lock()
                    .unwrap()
                    .recv_timeout(Duration::from_secs(5))
                    .unwrap();
            }
            CacheStats {
                data: vec![cache_stat("st_cache_data", "example", 42)],
                ..Default::default()
            }
        }
    }

    #[tokio::test]
    async fn cancelling_a_scrape_does_not_duplicate_the_memory_measurement() {
        let app = Arc::new(App::new("app.py"));
        let (release, released) = std::sync::mpsc::channel();
        let runner = Arc::new(BlockingRunner {
            calls: AtomicUsize::new(0),
            started: tokio::sync::Notify::new(),
            released: Mutex::new(released),
        });
        let first = tokio::spawn({
            let app = Arc::clone(&app);
            let runner = Arc::clone(&runner);
            async move { memory_stats(&app, runner).await }
        });
        tokio::time::timeout(Duration::from_secs(2), runner.started.notified())
            .await
            .unwrap();
        first.abort();
        assert!(first.await.unwrap_err().is_cancelled());
        let next = tokio::spawn({
            let app = Arc::clone(&app);
            let runner = Arc::clone(&runner);
            async move { memory_stats(&app, runner).await }
        });
        release.send(()).unwrap();
        let stats = tokio::time::timeout(Duration::from_secs(2), next)
            .await
            .unwrap()
            .unwrap();
        assert!(stats.contains(&cache_stat("st_cache_data", "example", 42)));
        assert_eq!(runner.calls.load(Ordering::Relaxed), 1);
        let cached = memory_stats(&app, Arc::<BlockingRunner>::clone(&runner)).await;
        assert_eq!(stats, cached);
        assert_eq!(runner.calls.load(Ordering::Relaxed), 1);
    }

    #[tokio::test]
    async fn memory_measurements_recover_after_a_provider_panic_and_cache_expiry() {
        let app = Arc::new(App::new("app.py"));
        let runner = Arc::new(CountingRunner {
            panic_on_first_measurement: true,
            ..Default::default()
        });
        let first = memory_stats(&app, Arc::<CountingRunner>::clone(&runner)).await;
        assert!(!first.contains(&cache_stat("st_cache_data", "example", 42)));
        assert_eq!(
            memory_stats(&app, Arc::<CountingRunner>::clone(&runner)).await,
            first
        );
        assert_eq!(runner.memory_calls.load(Ordering::Relaxed), 1);
        // Expire the snapshot without a wall-clock sleep.
        app.memory_stats().lock().await.as_mut().unwrap().0 =
            Instant::now().checked_sub(MEMORY_STATS_TTL).unwrap();
        let refreshed = memory_stats(&app, Arc::<CountingRunner>::clone(&runner)).await;
        assert!(refreshed.contains(&cache_stat("st_cache_data", "example", 42)));
        assert_eq!(runner.memory_calls.load(Ordering::Relaxed), 2);
    }

    #[tokio::test]
    async fn filtered_scrapes_call_only_the_requested_providers() {
        for (query, memory_calls, storage_calls) in [
            (Some("families=active_sessions"), 0, 0),
            (Some("families=cache_memory_bytes"), 1, 0),
            (Some("families=blitnoi_cache_storage_degraded"), 0, 1),
            (
                Some(
                    "families=blitnoi_cache_storage_degraded&families=blitnoi_cache_storage_requests",
                ),
                0,
                1,
            ),
            (Some("families=unknown"), 0, 0),
            (None, 1, 1),
        ] {
            let app = Arc::new(App::new("app.py"));
            let runner = Arc::new(CountingRunner::default());
            let response = serve(
                State(app),
                State(Arc::<CountingRunner>::clone(&runner)),
                RawQuery(query.map(str::to_owned)),
                HeaderMap::new(),
            )
            .await;
            assert_eq!(response.status(), StatusCode::OK);
            assert_eq!(
                runner.memory_calls.load(Ordering::Relaxed),
                memory_calls,
                "{query:?}"
            );
            assert_eq!(
                runner.storage_calls.load(Ordering::Relaxed),
                storage_calls,
                "{query:?}"
            );
        }
    }

    #[tokio::test]
    #[ignore = "microbenchmark; run in release mode with --ignored --nocapture"]
    async fn benchmark_filtered_metrics() {
        let app = Arc::new(App::new("app.py"));
        let runner = Arc::new(CountingRunner::default());
        let mut samples = Vec::new();
        for _ in 0..5 {
            let start = Instant::now();
            for _ in 0..1_000 {
                std::hint::black_box(
                    serve(
                        State(Arc::clone(&app)),
                        State(Arc::<CountingRunner>::clone(&runner)),
                        RawQuery(Some("families=active_sessions".to_owned())),
                        HeaderMap::new(),
                    )
                    .await,
                );
            }
            samples.push(start.elapsed() / 1_000);
        }
        samples.sort_unstable();
        println!(
            "active_sessions scrape: {:?} (median of 5 × 1,000)",
            samples[2]
        );
        println!(
            "unrequested storage provider calls: {}",
            runner.storage_calls.load(Ordering::Relaxed)
        );
    }

    fn cache_stat(category: &str, cache: &str, bytes: u64) -> CacheStat {
        CacheStat {
            category_name: category.to_owned(),
            cache_name: cache.to_owned(),
            byte_length: bytes,
        }
    }

    #[test]
    fn stats_of_a_cache_are_added_up_in_order() {
        let grouped = group(vec![
            cache_stat("st_cache_data", "b", 1),
            cache_stat("st_cache_data", "a", 2),
            cache_stat("st_cache_data", "b", 3),
        ]);
        assert_eq!(
            grouped,
            vec![
                cache_stat("st_cache_data", "a", 2),
                cache_stat("st_cache_data", "b", 4),
            ]
        );
    }

    #[test]
    fn metrics_are_written_as_streamlit_writes_them() {
        let cache = Stat::cache(cache_stat("st_cache_data", "__main__.load", 42));
        assert_eq!(
            cache.to_text(),
            "cache_memory_bytes{cache_type=\"st_cache_data\",cache=\"__main__.load\"} 42"
        );
        let counter = Stat::counter(
            SESSION_EVENTS_FAMILY,
            3,
            vec![("type".to_owned(), "a\"b".to_owned())],
            "",
            "",
        );
        assert_eq!(counter.to_text(), "session_events_total{type=\"a\\\"b\"} 3");
        let gauge = Stat::gauge(ACTIVE_SESSIONS_FAMILY, 1, "");
        assert_eq!(gauge.to_text(), "active_sessions 1");
    }

    #[test]
    fn text_responses_preserve_headers_order_units_and_the_final_newline() {
        let families = vec![
            Vec::new(),
            vec![Stat::cache(cache_stat("st_cache_data", "load", 42))],
            vec![Stat::counter(
                SESSION_DURATION_FAMILY,
                u64::MAX,
                vec![("z".into(), "é\n\\\"".into()), ("a".into(), String::new())],
                "seconds",
                "Duration.",
            )],
            Vec::new(),
            vec![Stat::gauge(ACTIVE_SESSIONS_FAMILY, 0, "")],
        ];
        assert_eq!(
            text_metrics(&families),
            concat!(
                "# TYPE cache_memory_bytes gauge\n",
                "# UNIT cache_memory_bytes bytes\n",
                "# HELP cache_memory_bytes Total memory consumed by a cache.\n",
                "cache_memory_bytes{cache_type=\"st_cache_data\",cache=\"load\"} 42\n",
                "# TYPE session_duration_seconds counter\n",
                "# UNIT session_duration_seconds seconds\n",
                "# HELP session_duration_seconds Duration.\n",
                "session_duration_seconds_total{a=\"\",z=\"é\\n\\\\\\\"\"} 18446744073709551615\n",
                "# TYPE active_sessions gauge\n",
                "# HELP active_sessions \n",
                "active_sessions 0\n",
                "# EOF\n",
            )
        );
        assert_eq!(text_metrics(&[]), "# EOF\n");
        assert_eq!(text_metrics(&[Vec::new()]), "# EOF\n");
    }

    #[test]
    fn label_rendering_preserves_unicode_and_cache_values() {
        let ascii: String = (0..=127).map(char::from).collect();
        let values = [
            String::new(),
            "plain@example.test".into(),
            "équipe東京🙂".into(),
            "\\\"\n\ré\\n\"🙂\\".repeat(10),
            ascii,
        ];
        for value in values {
            let escaped = value
                .replace('\\', "\\\\")
                .replace('"', "\\\"")
                .replace('\n', "\\n");
            let mut output = "prefix:".to_owned();
            write_label_value(&mut output, &value);
            assert_eq!(output, format!("prefix:{escaped}"));

            let counter = Stat::counter(
                SESSION_EVENTS_FAMILY,
                1,
                vec![("label".into(), value.clone())],
                "",
                "",
            );
            assert_eq!(
                counter.to_text(),
                format!("session_events_total{{label=\"{escaped}\"}} 1")
            );
            // Cache labels intentionally retain Streamlit's unescaped representation.
            let cache = Stat::cache(cache_stat(&value, &value, 1));
            assert_eq!(
                cache.to_text(),
                format!("cache_memory_bytes{{cache_type=\"{value}\",cache=\"{value}\"}} 1")
            );
        }
    }

    #[test]
    fn the_shared_cache_has_families_of_its_own() {
        let stats = StorageStats {
            requests: vec![("get".to_owned(), "hit".to_owned(), 5)],
            degraded: true,
        };
        assert_eq!(
            storage_stats(&stats, STORAGE_REQUESTS_FAMILY)[0].to_text(),
            "blitnoi_cache_storage_requests_total{operation=\"get\",result=\"hit\"} 5"
        );
        assert_eq!(
            storage_stats(&stats, STORAGE_DEGRADED_FAMILY)[0].to_text(),
            "blitnoi_cache_storage_degraded 1"
        );
    }

    #[test]
    fn families_come_from_the_query() {
        assert_eq!(requested_families(None), None);
        assert_eq!(requested_families(Some("x=1")), None);
        assert_eq!(
            requested_families(Some("families=active_sessions&families=session%5Fevents")),
            Some(vec![
                "active_sessions".to_owned(),
                "session_events".to_owned()
            ])
        );
    }

    #[test]
    fn the_token_is_a_bearer_token() {
        let with = |value: &str| {
            let mut headers = HeaderMap::new();
            headers.insert(AUTHORIZATION, value.parse().unwrap());
            headers
        };
        assert!(authorized(&with("Bearer s3cret"), "s3cret"));
        assert!(authorized(&with("bearer s3cret"), "s3cret"));
        assert!(!authorized(&with("Bearer s3cre"), "s3cret"));
        assert!(!authorized(&with("Bearer s3cretx"), "s3cret"));
        assert!(!authorized(&with("Basic s3cret"), "s3cret"));
        assert!(!authorized(&HeaderMap::new(), "s3cret"));
    }

    #[test]
    fn families_blitnoi_serves_are_reserved() {
        assert!(reserved_family("active_sessions", false));
        assert!(reserved_family("blitnoi_runs", false));
        assert!(reserved_family("blitnoi", false));
        assert!(!reserved_family("process_cpu_seconds", false));
        assert!(reserved_family("process_cpu_seconds", true));
        assert!(!reserved_family("orders", true));
    }

    fn app_metric(labels: &[(&str, &str)], value: f64) -> AppMetric {
        AppMetric {
            labels: labels
                .iter()
                .map(|(label, text)| ((*label).to_owned(), (*text).to_owned()))
                .collect(),
            value,
            ..Default::default()
        }
    }

    #[test]
    fn the_apps_families_are_written_as_blitnois() {
        let counter = app_family(AppFamily {
            name: "orders".into(),
            kind: "counter".into(),
            help: "Orders placed.".into(),
            unit: String::new(),
            metrics: vec![app_metric(&[("shop", "a\"b")], 3.0)],
        })
        .unwrap();
        let histogram = app_family(AppFamily {
            name: "latency_seconds".into(),
            kind: "histogram".into(),
            help: "Latency.".into(),
            unit: "seconds".into(),
            metrics: vec![AppMetric {
                buckets: vec![(0.5, 1.0), (f64::INFINITY, 3.0)],
                sum: 2.5,
                count: 3.0,
                ..Default::default()
            }],
        })
        .unwrap();
        let summary = app_family(AppFamily {
            name: "size".into(),
            kind: "summary".into(),
            help: "Size.".into(),
            unit: String::new(),
            metrics: vec![AppMetric {
                buckets: vec![(0.5, 7.0)],
                sum: 20.0,
                count: 3.0,
                ..Default::default()
            }],
        })
        .unwrap();
        let info = app_family(AppFamily {
            name: "build".into(),
            kind: "info".into(),
            help: "Build.".into(),
            unit: String::new(),
            metrics: vec![app_metric(&[("commit", "abc")], 1.0)],
        })
        .unwrap();
        assert!(
            app_family(AppFamily {
                name: "flags".into(),
                kind: "stateset".into(),
                ..Default::default()
            })
            .is_none()
        );
        assert_eq!(
            text_metrics(&[counter.clone(), histogram.clone(), summary, info.clone()]),
            "# TYPE orders counter\n\
             # HELP orders Orders placed.\n\
             orders_total{shop=\"a\\\"b\"} 3.0\n\
             # TYPE latency_seconds histogram\n\
             # UNIT latency_seconds seconds\n\
             # HELP latency_seconds Latency.\n\
             latency_seconds_bucket{le=\"0.5\"} 1\n\
             latency_seconds_bucket{le=\"+Inf\"} 3\n\
             latency_seconds_count 3\n\
             latency_seconds_sum 2.5\n\
             # TYPE size summary\n\
             # HELP size Size.\n\
             size{quantile=\"0.5\"} 7.0\n\
             size_count 3\n\
             size_sum 20.0\n\
             # TYPE build info\n\
             # HELP build Build.\n\
             build_info{commit=\"abc\"} 1\n\
             # EOF\n"
        );
        // And in the protobuf format.
        let point = |stat: &Stat| stat.to_proto().metric_points[0].value.clone().unwrap();
        let openmetrics::metric_point::Value::HistogramValue(value) = point(&histogram[0]) else {
            panic!("not a histogram");
        };
        assert_eq!(value.count, 3);
        assert_eq!(value.buckets.len(), 2);
        assert!(value.buckets[1].upper_bound.is_infinite());
        assert!(value.buckets[1].upper_bound.is_sign_positive());
        assert_eq!(
            value.sum,
            Some(openmetrics::histogram_value::Sum::DoubleValue(2.5))
        );
        let openmetrics::metric_point::Value::CounterValue(counter_value) = point(&counter[0])
        else {
            panic!("not a counter");
        };
        assert_eq!(
            counter_value.total,
            Some(openmetrics::counter_value::Total::DoubleValue(3.0))
        );
        let openmetrics::metric_point::Value::InfoValue(info_value) = point(&info[0]) else {
            panic!("not an info");
        };
        assert_eq!(info_value.info[0].name, "commit");
        assert_eq!(info[0].to_proto().labels, Vec::<openmetrics::Label>::new());
    }

    fn cache_metric() -> CacheMetric {
        let mut cumulative = 0;
        let buckets = [
            0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0,
        ]
        .into_iter()
        .chain([f64::INFINITY])
        .map(|bound| {
            if (bound - 0.05).abs() < f64::EPSILON {
                cumulative = 1;
            }
            (bound, cumulative)
        })
        .collect();
        CacheMetric {
            cache_type: "st_cache_data".into(),
            cache: "app.load".into(),
            hits: 2,
            misses: 1,
            durations: vec![
                ("miss".into(), buckets, 0.04, 1),
                (
                    "refresh".into(),
                    vec![(0.005, 0), (f64::INFINITY, 0)],
                    0.000_012,
                    0,
                ),
            ],
            waits: (vec![(0.005, 0), (0.5, 2), (f64::INFINITY, 2)], 0.75, 2),
            evictions: vec![
                ("global_budget".into(), 0),
                ("max_entries".into(), 3),
                ("max_size".into(), 0),
                ("ttl".into(), 1),
            ],
            refreshes: vec![
                ("success".into(), 1),
                ("error".into(), 0),
                ("skipped".into(), 2),
            ],
            shared_hits: 0,
            entries: 1,
        }
    }

    #[test]
    fn the_cached_functions_families_are_written_as_streamlit_writes_them() {
        let caches = [cache_metric()];
        let families: Vec<Vec<Stat>> = CACHE_FUNCTION_FAMILIES
            .iter()
            .map(|family| cache_function_family(&caches, family))
            .collect();
        let text = text_metrics(&families);
        let labels = "cache=\"app.load\",cache_type=\"st_cache_data\"";
        for line in [
            "# TYPE cache_lookups counter\n".to_owned(),
            "# HELP cache_lookups Total calls to a cached function by lookup result. A hit \
             returned a stored value, including after waiting for another caller to compute \
             it. A miss ran the function. A call stopped while waiting is not counted.\n"
                .to_owned(),
            format!("cache_lookups_total{{{labels},result=\"hit\"}} 2\n"),
            format!("cache_lookups_total{{{labels},result=\"miss\"}} 1\n"),
            "# TYPE cache_compute_duration_seconds histogram\n".to_owned(),
            "# UNIT cache_compute_duration_seconds seconds\n".to_owned(),
            format!(
                "cache_compute_duration_seconds_bucket{{{labels},le=\"0.025\",trigger=\"miss\"}} 0\n"
            ),
            format!(
                "cache_compute_duration_seconds_bucket{{{labels},le=\"0.05\",trigger=\"miss\"}} 1\n"
            ),
            format!(
                "cache_compute_duration_seconds_bucket{{{labels},le=\"300.0\",trigger=\"miss\"}} 1\n"
            ),
            format!(
                "cache_compute_duration_seconds_bucket{{{labels},le=\"+Inf\",trigger=\"miss\"}} 1\n\
                 cache_compute_duration_seconds_sum{{{labels},trigger=\"miss\"}} 0.04\n\
                 cache_compute_duration_seconds_count{{{labels},trigger=\"miss\"}} 1\n"
            ),
            format!("cache_compute_duration_seconds_sum{{{labels},trigger=\"refresh\"}} 1.2e-05\n"),
            "# TYPE cache_wait_duration_seconds histogram\n".to_owned(),
            "# UNIT cache_wait_duration_seconds seconds\n".to_owned(),
            "# HELP cache_wait_duration_seconds Time a call spent blocked while another caller \
             computed the same value. One observation per call that waited.\n"
                .to_owned(),
            format!("cache_wait_duration_seconds_bucket{{{labels},le=\"0.5\"}} 2\n"),
            format!(
                "cache_wait_duration_seconds_bucket{{{labels},le=\"+Inf\"}} 2\n\
                 cache_wait_duration_seconds_sum{{{labels}}} 0.75\n\
                 cache_wait_duration_seconds_count{{{labels}}} 2\n"
            ),
            format!("cache_evictions_total{{{labels},reason=\"max_entries\"}} 3\n"),
            format!("cache_evictions_total{{{labels},reason=\"ttl\"}} 1\n"),
            format!("cache_background_refreshes_total{{{labels},result=\"skipped\"}} 2\n"),
        ] {
            assert!(text.contains(&line), "{line} not in\n{text}");
        }
        // No cached function, no family.
        assert!(cache_function_family(&[], CACHE_LOOKUPS_FAMILY).is_empty());
    }

    #[test]
    fn python_floats_are_written_as_python_writes_them() {
        for (value, written) in [
            (0.005, "0.005"),
            (1.0, "1.0"),
            (300.0, "300.0"),
            (1.2e-5, "1.2e-05"),
            (1e16, "1e+16"),
            (1.5e-123, "1.5e-123"),
        ] {
            let mut output = String::new();
            write_python_float(&mut output, value);
            assert_eq!(output, written);
        }
    }

    #[test]
    fn blitnoi_adds_shared_hits_and_entries() {
        let mut cache = cache_metric();
        let text = text_metrics(&cache_families(std::slice::from_ref(&cache)));
        assert!(text.contains(
            "blitnoi_cache_entries{cache=\"app.load\",cache_type=\"st_cache_data\"} 1\n"
        ));
        assert!(!text.contains("blitnoi_cache_shared_hits"));
        cache.shared_hits = 4;
        let shared = text_metrics(&cache_families(&[cache]));
        assert!(shared.contains(
            "blitnoi_cache_shared_hits_total{cache=\"app.load\",cache_type=\"st_cache_data\"} 4\n"
        ));
    }
}
