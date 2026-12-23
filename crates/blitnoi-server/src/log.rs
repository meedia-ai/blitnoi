// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The server's own log lines, on standard error: as text, as they always
//! were, or as one JSON object per line with `blitnoi.observability.logFormat
//! = "json"` (`docs/specs/speci_issue_9159.md`, FR-20). Written without the
//! interpreter's lock, with the keys Python's records get.

use std::fmt::Write as _;
use std::io::Write as _;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

static JSON: AtomicBool = AtomicBool::new(false);

/// The logger the server's lines are written as.
const LOGGER: &str = "blitnoi.server";

/// Writes the server's lines as JSON objects, or as text.
pub fn set_json_logs(json: bool) {
    JSON.store(json, Ordering::Relaxed);
}

/// Whether the server's lines are JSON objects.
pub fn json_logs() -> bool {
    JSON.load(Ordering::Relaxed)
}

/// The level of a line.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Level {
    Info,
    Warning,
    Error,
}

impl Level {
    const fn name(self) -> &'static str {
        match self {
            Self::Info => "INFO",
            Self::Warning => "WARNING",
            Self::Error => "ERROR",
        }
    }
}

/// Writes `message` on standard error: the message alone as text, or a
/// JSON object.
pub fn log(level: Level, message: &str) {
    log_as(LOGGER, level, message);
}

/// Writes `message` as `logger` writes its lines: the gateway's refusals
/// have a logger of their own (`docs/specs/gateway_contract.md`, FR-11).
pub(crate) fn log_as(logger: &str, level: Level, message: &str) {
    let line = if json_logs() {
        json_line(SystemTime::now(), logger, level, message)
    } else {
        format!("{message}\n")
    };
    // One write per line, so that lines of several threads do not mix. A log
    // line that cannot be written has nowhere else to go.
    drop(std::io::stderr().lock().write_all(line.as_bytes()));
}

/// The line of a record, as the JSON formatter of Python's records writes
/// it: `time`, `level`, `logger` and `message`.
fn json_line(at: SystemTime, logger: &str, level: Level, message: &str) -> String {
    let mut line = String::with_capacity(message.len().saturating_add(96));
    line.push_str("{\"time\":\"");
    write_time(&mut line, at);
    line.push_str("\",\"level\":\"");
    line.push_str(level.name());
    line.push_str("\",\"logger\":\"");
    line.push_str(logger);
    line.push_str("\",\"message\":");
    line.push_str(&serde_json::Value::from(message).to_string());
    line.push_str("}\n");
    line
}

/// RFC 3339, in UTC, to the second: `2026-09-27T10:04:05Z`, as the
/// control endpoint writes its times (`docs/specs/gateway_contract.md`).
pub(crate) fn utc_seconds(at: SystemTime) -> String {
    let mut time = String::with_capacity(24);
    write_time(&mut time, at);
    // `.123Z` becomes `Z`.
    time.truncate(time.len().saturating_sub(5));
    time.push('Z');
    time
}

/// RFC 3339, in UTC, with milliseconds: `2026-09-27T10:04:05.123Z`.
#[expect(
    clippy::integer_division,
    reason = "seconds into days, hours and minutes: the remainder is the next field"
)]
fn write_time(output: &mut String, at: SystemTime) {
    let since = at.duration_since(UNIX_EPOCH).unwrap_or_default();
    let seconds = since.as_secs();
    let (year, month, day) = civil_from_days(seconds / 86_400);
    let of_day = seconds % 86_400;
    #[expect(
        clippy::let_underscore_must_use,
        reason = "writing to a String cannot fail"
    )]
    let _ = write!(
        output,
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}.{:03}Z",
        of_day / 3600,
        of_day / 60 % 60,
        of_day % 60,
        since.subsec_millis()
    );
}

/// The date of a number of days since 1970-01-01, in the proleptic
/// Gregorian calendar (Howard Hinnant's `civil_from_days`).
#[expect(
    clippy::arithmetic_side_effects,
    clippy::integer_division,
    reason = "the days of a u64 of seconds, at most 2.2e14, stay far from overflow, \
              and every subtraction takes off at most what the algorithm added"
)]
const fn civil_from_days(days: u64) -> (u64, u64, u64) {
    let z = days + 719_468;
    let era = z / 146_097;
    let day_of_era = z - era * 146_097;
    let year_of_era =
        (day_of_era - day_of_era / 1460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let shifted_month = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * shifted_month + 2) / 5 + 1;
    let month = if shifted_month < 10 {
        shifted_month + 3
    } else {
        shifted_month - 9
    };
    let year = year_of_era + era * 400 + if month <= 2 { 1 } else { 0 };
    (year, month, day)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn times_are_rfc_3339_in_utc() {
        let mut time = String::new();
        write_time(&mut time, UNIX_EPOCH);
        assert_eq!(time, "1970-01-01T00:00:00.000Z");
        time.clear();
        // 2026-09-27T10:04:05.123Z.
        write_time(
            &mut time,
            UNIX_EPOCH + Duration::from_millis(1_790_503_445_123),
        );
        assert_eq!(time, "2026-09-27T10:04:05.123Z");
        time.clear();
        // A leap day.
        write_time(&mut time, UNIX_EPOCH + Duration::from_hours(264_384));
        assert_eq!(time, "2000-02-29T00:00:00.000Z");
    }

    #[test]
    fn a_json_line_escapes_the_message() {
        let line = json_line(UNIX_EPOCH, LOGGER, Level::Warning, "a \"quoted\"\nline");
        assert_eq!(
            line,
            "{\"time\":\"1970-01-01T00:00:00.000Z\",\"level\":\"WARNING\",\
             \"logger\":\"blitnoi.server\",\"message\":\"a \\\"quoted\\\"\\nline\"}\n"
        );
        let parsed: serde_json::Value = serde_json::from_str(line.trim_end()).unwrap();
        assert_eq!(parsed["message"], "a \"quoted\"\nline");
    }
}
