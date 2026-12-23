// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The page each session shows, as the encoded messages its browser applied,
//! kept for in-app snapshots, a Blitnoï extension
//! (`docs/specs/speci_issue_611.md`), while `blitnoi.export.inAppSnapshots`
//! asks for them: the messages of the page's last complete run, then those
//! of the fragment runs completed since. A run in progress keeps its own
//! apart, so that a snapshot never holds half a run.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{LazyLock, Mutex, MutexGuard, PoisonError};

use bytes::Bytes;

/// How much a run in progress may have sent and still be kept: a run that
/// streams for hours would otherwise grow the recording without end. Past
/// it, the run is not recorded, and the page stays the last complete one.
pub(crate) const MAX_RUN_BYTES: usize = 64 * 1024 * 1024;

/// How much a page, its last complete run and the fragments since, may
/// hold: a fragment that reruns every few seconds would otherwise grow it
/// without end. Past it, the session has no page until its next complete
/// run of the whole page.
pub(crate) const MAX_PAGE_BYTES: usize = MAX_RUN_BYTES;

#[derive(Default)]
#[expect(
    clippy::struct_excessive_bools,
    reason = "independent flags of one run and its page"
)]
struct Page {
    /// The messages of the page, once a run of it completed.
    complete: Option<Vec<Bytes>>,
    /// Widget values from the same completed run as `complete`.
    complete_widgets: Bytes,
    /// The size of `complete`, counted against `MAX_PAGE_BYTES`.
    complete_bytes: usize,
    /// The fragments outgrew `MAX_PAGE_BYTES`: the page was dropped, and
    /// the fragments that complete until the next run of the whole page
    /// do not make one.
    dropped: bool,
    /// Those of the run in progress.
    current: Vec<Bytes>,
    /// Their size, counted against `MAX_RUN_BYTES`.
    current_bytes: usize,
    recording: bool,
    /// The run in progress sent more than `MAX_RUN_BYTES`: its messages are
    /// dropped, and its completion leaves the page as it was.
    overflowed: bool,
    /// A completed fragment appends its messages to the previous page.
    fragment: bool,
}

/// The pages sessions show, while in-app snapshots are on.
#[derive(Default)]
pub struct Pages {
    enabled: AtomicBool,
    pages: Mutex<HashMap<String, Page>>,
}

impl std::fmt::Debug for Pages {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Pages")
            .field("enabled", &self.enabled)
            .finish_non_exhaustive()
    }
}

static PAGES: LazyLock<Pages> = LazyLock::new(Pages::default);

/// The pages of the process's sessions.
#[must_use]
pub fn pages() -> &'static Pages {
    &PAGES
}

impl Pages {
    /// Keeps the sessions' pages from now on, or no longer.
    pub fn enable(&self, enabled: bool) {
        self.enabled.store(enabled, Ordering::Relaxed);
        if !enabled {
            self.lock().clear();
        }
    }

    fn is_enabled(&self) -> bool {
        self.enabled.load(Ordering::Relaxed)
    }

    /// A run of the session starts: a fragment run adds to the page, and
    /// another run makes a new one, once complete.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "`page` borrows the pages to the end"
    )]
    pub(crate) fn start_run(&self, session_id: &str, fragment: bool) {
        if !self.is_enabled() {
            return;
        }
        let mut pages = self.lock();
        let page = pages.entry(session_id.to_owned()).or_default();
        // Keep only this run's messages until it succeeds. Cloning the
        // whole page here makes every fragment pay for all earlier runs.
        page.current = Vec::new();
        page.current_bytes = 0;
        page.overflowed = false;
        page.recording = true;
        page.fragment = fragment;
    }

    /// Whether the session's messages are kept now.
    pub(crate) fn is_recording(&self, session_id: &str) -> bool {
        self.is_enabled()
            && self
                .lock()
                .get(session_id)
                .is_some_and(|page| page.recording)
    }

    /// A message the session sends its browser.
    pub(crate) fn record(&self, session_id: &str, message: &Bytes) {
        if !self.is_enabled() {
            return;
        }
        if let Some(page) = self.lock().get_mut(session_id)
            && page.recording
        {
            page.current_bytes = page.current_bytes.saturating_add(message.len());
            if page.current_bytes > MAX_RUN_BYTES {
                page.current = Vec::new();
                page.recording = false;
                page.overflowed = true;
                return;
            }
            page.current.push(message.clone());
        }
    }

    /// The run is over: when it completed, its messages are the page's.
    pub(crate) fn finish_run(&self, session_id: &str, complete: bool) {
        self.finish_run_with_widgets(session_id, complete, Bytes::new());
    }

    pub(crate) fn finish_run_with_widgets(&self, session_id: &str, complete: bool, widgets: Bytes) {
        if !self.is_enabled() {
            return;
        }
        if let Some(page) = self.lock().get_mut(session_id) {
            let mut current = std::mem::take(&mut page.current);
            let current_bytes = std::mem::take(&mut page.current_bytes);
            if complete && !page.overflowed {
                let total = if page.fragment {
                    page.complete_bytes.saturating_add(current_bytes)
                } else {
                    current_bytes
                };
                if !page.fragment {
                    page.complete = Some(current);
                    page.dropped = false;
                } else if page.dropped || total > MAX_PAGE_BYTES {
                    page.complete = None;
                    page.dropped = true;
                } else {
                    page.complete.get_or_insert_default().append(&mut current);
                }
                if page.dropped {
                    page.complete_bytes = 0;
                    page.complete_widgets = Bytes::new();
                } else {
                    page.complete_bytes = total;
                    page.complete_widgets = widgets;
                }
            }
            page.recording = false;
            page.overflowed = false;
            page.fragment = false;
        }
    }

    /// The session ended.
    pub(crate) fn remove(&self, session_id: &str) {
        self.lock().remove(session_id);
    }

    /// The messages of the session's page, once a run of it completed.
    pub fn page(&self, session_id: &str) -> Option<Vec<Bytes>> {
        self.lock()
            .get(session_id)
            .and_then(|page| page.complete.clone())
    }

    /// Atomically capture the last complete page and its widget values.
    pub fn page_with_widgets(&self, session_id: &str) -> Option<(Vec<Bytes>, Bytes)> {
        self.lock().get(session_id).and_then(|page| {
            page.complete
                .as_ref()
                .map(|messages| (messages.clone(), page.complete_widgets.clone()))
        })
    }

    fn lock(&self) -> MutexGuard<'_, HashMap<String, Page>> {
        self.pages.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    #[ignore = "microbenchmark; run in release mode with --ignored --nocapture"]
    fn benchmark_fragment_snapshots() {
        use std::hint::black_box;
        use std::time::Instant;

        println!("page messages | fragment messages | complete | median per fragment (5 × 1,000)");
        for (history, additions, complete) in [
            (17, 4, true),
            (200, 4, true),
            (20_000, 4, true),
            (20_000, 4, false),
            (20_000, 0, true),
        ] {
            let pages = Pages::default();
            pages.enable(true);
            // Owned buffers exercise the reference counts of real encoded messages.
            let messages: Vec<_> = (0..history)
                .map(|index| Bytes::from(format!("encoded-message-{index:032x}")))
                .collect();
            let delta = Bytes::from(vec![42; 128]);
            let seed = || {
                pages.start_run("session", false);
                for message in &messages {
                    pages.record("session", message);
                }
                pages.finish_run("session", true);
            };
            let fragment = || {
                pages.start_run("session", true);
                for _ in 0..additions {
                    pages.record("session", black_box(&delta));
                }
                pages.finish_run("session", complete);
            };
            seed();
            for _ in 0..20 {
                fragment();
            }
            let mut samples = Vec::new();
            for _ in 0..5 {
                seed();
                let started = Instant::now();
                for _ in 0..1_000 {
                    fragment();
                }
                samples.push(started.elapsed() / 1_000);
                let snapshot = pages.page("session").unwrap();
                assert_eq!(
                    snapshot.len(),
                    history + if complete { additions * 1_000 } else { 0 }
                );
                assert_eq!(&snapshot[..history], messages.as_slice());
            }
            samples.sort_unstable();
            println!(
                "{history:>13} | {additions:>17} | {complete:>8} | {:?}",
                samples[2]
            );
        }
    }

    fn message(text: &'static str) -> Bytes {
        Bytes::from_static(text.as_bytes())
    }

    #[test]
    fn a_page_is_its_last_complete_run_and_the_fragments_since() {
        let pages = Pages::default();
        pages.enable(true);

        pages.start_run("s", false);
        pages.record("s", &message("run"));
        assert_eq!(pages.page("s"), None);
        pages.finish_run("s", true);
        assert_eq!(pages.page("s"), Some(vec![message("run")]));

        pages.start_run("s", true);
        pages.record("s", &message("fragment"));
        assert_eq!(pages.page("s"), Some(vec![message("run")]));
        pages.finish_run("s", true);
        assert_eq!(
            pages.page("s"),
            Some(vec![message("run"), message("fragment")])
        );

        pages.start_run("s", false);
        pages.record("s", &message("stopped for a rerun"));
        pages.finish_run("s", false);
        pages.record("s", &message("between runs"));
        assert_eq!(
            pages.page("s"),
            Some(vec![message("run"), message("fragment")])
        );

        pages.remove("s");
        assert_eq!(pages.page("s"), None);
    }

    #[test]
    fn a_run_past_the_byte_budget_is_dropped_and_leaves_the_page_as_it_was() {
        let pages = Pages::default();
        pages.enable(true);
        pages.start_run("s", false);
        pages.record("s", &message("first"));
        pages.finish_run("s", true);

        pages.start_run("s", false);
        #[expect(
            clippy::integer_division,
            reason = "one past half the limit, so that two are over it"
        )]
        let big = Bytes::from(vec![0_u8; MAX_RUN_BYTES / 2 + 1]);
        pages.record("s", &big);
        assert!(pages.is_recording("s"));
        pages.record("s", &big);
        assert!(!pages.is_recording("s"));
        pages.record("s", &message("after the overflow"));
        assert_eq!(
            pages.lock().get("s").map(|page| page.current.len()),
            Some(0)
        );

        pages.finish_run("s", true);
        assert_eq!(pages.page("s"), Some(vec![message("first")]));

        // The next run records again.
        pages.start_run("s", false);
        pages.record("s", &message("second"));
        pages.finish_run("s", true);
        assert_eq!(pages.page("s"), Some(vec![message("second")]));
    }

    #[test]
    fn fragments_past_the_page_budget_drop_the_page_until_a_full_run() {
        let pages = Pages::default();
        pages.enable(true);
        pages.start_run("s", false);
        pages.record("s", &message("run"));
        pages.finish_run_with_widgets("s", true, message("widgets"));

        // Each fragment fits a run, but together they outgrow the page.
        #[expect(
            clippy::integer_division,
            reason = "one past a third of the limit, so that three are over it"
        )]
        let big = Bytes::from(vec![0_u8; MAX_PAGE_BYTES / 3 + 1]);
        for _ in 0..2 {
            pages.start_run("s", true);
            pages.record("s", &big);
            pages.finish_run("s", true);
        }
        assert_eq!(pages.page("s").map(|page| page.len()), Some(3));
        pages.start_run("s", true);
        pages.record("s", &big);
        pages.finish_run("s", true);
        assert_eq!(pages.page_with_widgets("s"), None);

        // A small fragment does not bring back a page without its run.
        pages.start_run("s", true);
        pages.record("s", &message("fragment"));
        pages.finish_run("s", true);
        assert_eq!(pages.page("s"), None);

        pages.start_run("s", false);
        pages.record("s", &message("again"));
        pages.finish_run("s", true);
        pages.start_run("s", true);
        pages.record("s", &message("fragment"));
        pages.finish_run("s", true);
        assert_eq!(
            pages.page("s"),
            Some(vec![message("again"), message("fragment")])
        );
    }

    #[test]
    fn nothing_is_kept_while_disabled() {
        let pages = Pages::default();

        pages.start_run("s", false);
        pages.record("s", &message("run"));
        pages.finish_run("s", true);

        assert_eq!(pages.page("s"), None);
        assert!(!pages.is_recording("s"));
    }

    #[test]
    fn widget_values_are_published_with_their_completed_page() {
        let pages = Pages::default();
        pages.enable(true);
        pages.start_run("s", false);
        pages.record("s", &message("initial"));
        pages.finish_run_with_widgets("s", true, message("Alice"));
        let initial = Some((vec![message("initial")], message("Alice")));
        assert_eq!(pages.page_with_widgets("s"), initial);

        pages.start_run("s", true);
        pages.record("s", &message("unfinished"));
        assert_eq!(pages.page_with_widgets("s"), initial);
        pages.finish_run_with_widgets("s", false, message("discarded"));
        assert_eq!(pages.page_with_widgets("s"), initial);

        pages.start_run("s", true);
        pages.record("s", &message("fragment"));
        pages.finish_run_with_widgets("s", true, message("Bob"));
        assert_eq!(
            pages.page_with_widgets("s"),
            Some((
                vec![message("initial"), message("fragment")],
                message("Bob")
            ))
        );

        pages.start_run("s", false);
        pages.record("s", &message("replacement"));
        pages.finish_run_with_widgets("s", true, Bytes::new());
        assert_eq!(
            pages.page_with_widgets("s"),
            Some((vec![message("replacement")], Bytes::new()))
        );
        pages.enable(false);
        assert_eq!(pages.page_with_widgets("s"), None);
    }

    #[test]
    fn fragments_publish_only_complete_runs_and_full_runs_replace_them() {
        let pages = Pages::default();
        pages.enable(true);
        pages.start_run("s", false);
        pages.record("s", &message("initial"));
        pages.finish_run("s", true);
        let exported = pages.page("s").unwrap();

        pages.start_run("s", true);
        pages.record("s", &message("aborted"));
        assert_eq!(pages.page("s").unwrap(), exported);
        pages.finish_run("s", false);
        assert_eq!(pages.page("s").unwrap(), exported);
        assert!(!pages.is_recording("s"));

        pages.start_run("s", true);
        pages.record("s", &message("superseded"));
        pages.start_run("s", true);
        pages.record("s", &message("fragment"));
        assert_eq!(pages.page("s").unwrap(), exported);
        pages.finish_run("s", true);
        assert_eq!(
            pages.page("s").unwrap(),
            vec![message("initial"), message("fragment")]
        );
        assert_eq!(exported, vec![message("initial")]);

        pages.start_run("s", false);
        pages.record("s", &message("replacement"));
        pages.finish_run("s", true);
        assert_eq!(pages.page("s").unwrap(), vec![message("replacement")]);
    }

    #[test]
    fn first_and_empty_fragments_and_disabled_recording_keep_snapshot_boundaries() {
        let pages = Pages::default();
        pages.enable(true);
        pages.start_run("s", true);
        pages.record("s", &message("aborted"));
        pages.finish_run("s", false);
        assert_eq!(pages.page("s"), None);

        pages.start_run("s", true);
        pages.record("s", &message("first fragment"));
        assert_eq!(pages.page("s"), None);
        pages.finish_run("s", true);
        pages.start_run("s", true);
        pages.finish_run("s", true);
        assert_eq!(pages.page("s").unwrap(), vec![message("first fragment")]);

        pages.start_run("s", true);
        pages.record("s", &message("disabled mid-run"));
        pages.enable(false);
        pages.enable(true);
        pages.finish_run("s", true);
        assert_eq!(pages.page("s"), None);
        assert!(!pages.is_recording("s"));

        pages.start_run("s", true);
        pages.finish_run("s", true);
        assert_eq!(pages.page("s"), Some(Vec::new()));
    }
}
