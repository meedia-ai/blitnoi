// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! How many script runs execute at once.
//!
//! Runs share one interpreter. While its lock lets one thread run Python at
//! a time, runs that execute together only take turns with it, and each turn
//! costs a thread switch: pandas, pyarrow and the server release the lock
//! many times per run. Admitting a few runs at a time, in the order they
//! came, spares those switches, and the runs admitted finish sooner.
//!
//! A run that waits on something else, such as the network, a sleep or a
//! slow browser, stops counting, so that it holds up nobody: its thread
//! barely uses the CPU while it waits. Once it works again, it counts
//! again, and the next runs wait until fewer than the limit count.
//!
//! A run that waits on another thread of the process, as for a lock another
//! run holds, keeps its turn: another run would only wait on it as well. So
//! do runs while the interpreter collects garbage, which stops every thread.
//! Otherwise the runs admitted meanwhile would wait in turn, and let more
//! go, until the run of every user is under way, with the memory of all.

use std::cell::RefCell;
use std::collections::BTreeMap;
use std::fs::File;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, OnceLock, PoisonError, Weak};
use std::time::{Duration, Instant};

use tokio::sync::oneshot;

/// How often the running runs are looked at.
const TICK: Duration = Duration::from_millis(10);
/// A run whose thread used less than a quarter of a core over this many
/// ticks in a row waits on something else; one that used more over one
/// tick works.
const IDLE_TICKS: u32 = 2;
/// How long the thread that looks at the runs waits, with none to look at,
/// before it checks that its slots still exist.
const IDLE_WAIT: Duration = Duration::from_secs(1);

/// The runs that may execute at once; any number when unlimited.
pub(crate) struct RunSlots {
    limited: Option<Limited>,
}

/// A limit on the runs, and the thread that watches them.
struct Limited {
    gate: Arc<Gate>,
    watch: Arc<Watch>,
}

impl RunSlots {
    /// At most `limit` runs at once; 0 for any number.
    pub(crate) fn new(limit: usize) -> Self {
        // A run waiting on a store lets another go, as one waiting on the
        // browser does.
        blitnoi_storage::set_wait_hook(|| Box::new(waiting_outside()));
        Self {
            limited: (limit > 0).then(|| {
                let gate = Arc::new(Gate {
                    limit,
                    line: Mutex::default(),
                });
                Limited {
                    watch: Arc::new(Watch {
                        gate: Arc::clone(&gate),
                        slots: Mutex::default(),
                        wake: Condvar::new(),
                        started: OnceLock::new(),
                    }),
                    gate,
                }
            }),
        }
    }

    /// Waits for the run's turn, in the order runs asked; `None` when any
    /// number of runs may execute. The run counts until the slot is dropped,
    /// or while it waits on something else.
    pub(crate) async fn acquire(&self) -> Option<Arc<Slot>> {
        let limited = self.limited.as_ref()?;
        let slot = limited.gate.admit().await?;
        limited.watch.add(&slot);
        Some(slot)
    }

    /// Whether a run has been waiting for its turn for `longer_than`: the
    /// runs under way do not keep up, and the queue stands rather than
    /// empties, whatever the runs admitted meanwhile waited. Always false
    /// where any number of runs may execute, which none waits for.
    pub(crate) fn queue_stands(&self, longer_than: Duration) -> bool {
        self.limited
            .as_ref()
            .is_some_and(|limited| limited.gate.longest_wait() > longer_than)
    }

    /// The runs that may execute at once; 0 for any number.
    pub(crate) fn limit(&self) -> usize {
        self.limited
            .as_ref()
            .map_or(0, |limited| limited.gate.limit)
    }

    /// The runs waiting for their turn now.
    pub(crate) fn waiting(&self) -> usize {
        self.limited
            .as_ref()
            .map_or(0, |limited| lock(&limited.gate.line).waiting.len())
    }
}

/// The runs that count, and those waiting for their turn.
struct Gate {
    limit: usize,
    line: Mutex<Line>,
}

#[derive(Default)]
struct Line {
    /// The runs that count; more than the limit while runs that waited work
    /// again.
    counting: usize,
    /// The runs waiting for their turn, ordered by arrival. Tickets allow
    /// cancellation anywhere in the queue without scanning other runs.
    waiting: BTreeMap<u64, (Instant, oneshot::Sender<Arc<Slot>>)>,
    next_ticket: u64,
}

/// Removes a pending run when its acquisition future is dropped, including
/// while another run still holds the only slot.
struct Waiting<'a> {
    gate: &'a Gate,
    ticket: Option<u64>,
}

impl Drop for Waiting<'_> {
    fn drop(&mut self) {
        if let Some(ticket) = self.ticket {
            lock(&self.gate.line).waiting.remove(&ticket);
        }
    }
}

impl Gate {
    async fn admit(self: &Arc<Self>) -> Option<Arc<Slot>> {
        let (turn, mut waiting) = {
            let mut line = lock(&self.line);
            if line.counting < self.limit && line.waiting.is_empty() {
                line.counting = line.counting.saturating_add(1);
                return Some(Slot::new(self, false));
            }
            let ticket = line.next_ticket;
            #[expect(
                clippy::expect_used,
                reason = "a 64-bit ticket counter does not run out in the life of a process"
            )]
            let next = ticket.checked_add(1).expect("run queue tickets exhausted");
            line.next_ticket = next;
            let (sender, turn) = oneshot::channel();
            line.waiting.insert(ticket, (Instant::now(), sender));
            drop(line);
            (
                turn,
                Waiting {
                    gate: self,
                    ticket: Some(ticket),
                },
            )
        };
        // A slot given to a run that no longer waits goes back when the
        // channel drops it.
        let slot = turn.await.ok();
        // release() already removed the entry when it sent the slot.
        waiting.ticket = None;
        slot
    }

    /// A run stopped counting: the next ones go, while fewer than the
    /// limit count.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the line stays locked while the slots are handed out"
    )]
    fn release(self: &Arc<Self>) {
        let mut line = lock(&self.line);
        line.counting = line.counting.saturating_sub(1);
        while line.counting < self.limit {
            let Some((_, (_, sender))) = line.waiting.pop_first() else {
                break;
            };
            line.counting = line.counting.saturating_add(1);
            if let Err(slot) = sender.send(Slot::new(self, true)) {
                // The run no longer waits: its slot goes back here, where
                // the line is locked.
                slot.counts.store(false, Ordering::Relaxed);
                line.counting = line.counting.saturating_sub(1);
            }
        }
    }

    /// A run that waited works again, and counts, over the limit if need be.
    fn resume(&self) {
        let mut line = lock(&self.line);
        line.counting = line.counting.saturating_add(1);
    }

    /// Whether runs wait for their turn.
    fn has_waiters(&self) -> bool {
        !lock(&self.line).waiting.is_empty()
    }

    /// How long the run waiting first has waited; none waiting, no wait.
    fn longest_wait(&self) -> Duration {
        let line = lock(&self.line);
        line.waiting
            .first_key_value()
            .map(|(_, (since, _))| since.elapsed())
            .unwrap_or_default()
    }
}

/// A run's turn to execute.
pub(crate) struct Slot {
    gate: Arc<Gate>,
    counts: AtomicBool,
    progress: Mutex<Progress>,
    /// Whether the run waited in the line for this turn.
    waited: bool,
}

/// What a slot's run did at the last look.
#[derive(Default)]
struct Progress {
    /// The thread that executes the run, once it started.
    thread: Option<Arc<ThreadClock>>,
    since: Option<Instant>,
    /// The CPU time of the thread at the last look; none before the first.
    cpu: Option<Duration>,
    idle_ticks: u32,
    outside_depth: usize,
}

/// What the look at a run's thread tells.
enum Seen {
    Works,
    Waits,
    /// Nothing yet, or the same as before.
    Unknown,
    /// The thread can no longer be looked at.
    Lost,
}

thread_local! {
    /// The clock of the calling thread, found once: the threads that run
    /// scripts serve run after run.
    static CLOCK: Option<Arc<ThreadClock>> = ThreadClock::current().map(Arc::new);
    static ACTIVE_SLOT: RefCell<Weak<Slot>> = const { RefCell::new(Weak::new()) };
}

impl Slot {
    fn new(gate: &Arc<Gate>, waited: bool) -> Arc<Self> {
        Arc::new(Self {
            gate: Arc::clone(gate),
            counts: AtomicBool::new(true),
            progress: Mutex::default(),
            waited,
        })
    }

    /// Whether the run waited in the line for this turn, rather than
    /// finding one free.
    pub(crate) const fn waited(&self) -> bool {
        self.waited
    }

    /// Records that the run executes on the calling thread, whose CPU time
    /// tells whether it works or waits. Costs no system call: the first
    /// look at the thread reads its clock.
    pub(crate) fn enter(self: &Arc<Self>) {
        ACTIVE_SLOT.with(|active| *active.borrow_mut() = Arc::downgrade(self));
        let thread = CLOCK.with(Clone::clone);
        *lock(&self.progress) = Progress {
            thread,
            since: Some(Instant::now()),
            cpu: None,
            idle_ticks: 0,
            outside_depth: 0,
        };
    }

    /// Whether the run counts: false while it waits on something else.
    fn counts(&self) -> bool {
        self.counts.load(Ordering::Relaxed)
    }

    /// Looks at the run's thread: a run that waits on something else stops
    /// counting and lets another run go; one that works again counts again.
    /// Returns whether the run is still worth looking at. A run that counts
    /// is left alone while no run waits (`waiters`): nothing would gain
    /// from its turn, and the look costs system calls.
    #[expect(
        clippy::significant_drop_tightening,
        reason = "the look and the change of `counts` are one step under the lock, which `waiting_outside` takes to change it too"
    )]
    fn check(&self, now: Instant, waiters: bool) -> bool {
        let mut progress = lock(&self.progress);
        if progress.outside_depth > 0 {
            return true;
        }
        let counts = self.counts();
        if counts && !waiters {
            return true;
        }
        match Self::look(&mut progress, now) {
            Seen::Works if !counts => {
                self.counts.store(true, Ordering::Relaxed);
                self.gate.resume();
            }
            Seen::Waits if counts => self.stop_counting(),
            Seen::Lost => {
                self.stop_counting();
                return false;
            }
            Seen::Works | Seen::Waits | Seen::Unknown => {}
        }
        true
    }

    fn look(progress: &mut Progress, now: Instant) -> Seen {
        let Some(since) = progress.since else {
            // Not started yet: its thread is on its way.
            return Seen::Unknown;
        };
        let thread = progress.thread.clone();
        match thread.as_deref().map(ThreadClock::cpu) {
            // The first look: where the thread's clock stands.
            Some(Some(cpu)) if progress.cpu.is_none() => {
                progress.cpu = Some(cpu);
                progress.since = Some(now);
                Seen::Unknown
            }
            Some(Some(cpu)) => {
                let used = cpu.saturating_sub(progress.cpu.unwrap_or(cpu));
                let elapsed = now.saturating_duration_since(since);
                progress.cpu = Some(cpu);
                progress.since = Some(now);
                if used.saturating_mul(4) >= elapsed {
                    progress.idle_ticks = 0;
                } else if thread
                    .as_deref()
                    .is_some_and(ThreadClock::waits_on_the_process)
                {
                    // It waits on another run: it neither works nor waits.
                    progress.idle_ticks = 0;
                    return Seen::Unknown;
                } else {
                    progress.idle_ticks = progress.idle_ticks.saturating_add(1);
                }
                if progress.idle_ticks == 0 {
                    Seen::Works
                } else if progress.idle_ticks >= IDLE_TICKS {
                    Seen::Waits
                } else {
                    Seen::Unknown
                }
            }
            // The thread is gone, or its CPU time can no longer be read.
            Some(None) => Seen::Lost,
            // Where the CPU time of threads cannot be read, a run counts
            // until it is over: the limit holds, and no run makes way.
            None => Seen::Unknown,
        }
    }

    fn stop_counting(&self) {
        if self.counts.swap(false, Ordering::Relaxed) {
            self.gate.release();
        }
    }
}

impl Drop for Slot {
    fn drop(&mut self) {
        // The run is over: the next one may go.
        self.stop_counting();
    }
}

/// The thread that watches the runs under way.
struct Watch {
    gate: Arc<Gate>,
    slots: Mutex<Vec<Weak<Slot>>>,
    wake: Condvar,
    started: OnceLock<()>,
}

impl Watch {
    fn add(self: &Arc<Self>, slot: &Arc<Slot>) {
        lock(&self.slots).push(Arc::downgrade(slot));
        self.wake.notify_one();
        self.started.get_or_init(|| {
            let watch = Arc::downgrade(self);
            // Without a thread, runs still execute in turn; they only no longer make way while they
            // wait.
            drop(
                std::thread::Builder::new()
                    .name("blitnoi-run-slots".to_owned())
                    .spawn(move || watch_slots(&watch)),
            );
        });
    }
}

/// Looks at the runs every tick, until the slots are gone: the thread
/// holds them only while it looks, or waits for a run, for a while at a
/// time.
#[expect(
    clippy::significant_drop_tightening,
    reason = "the wait takes the guard"
)]
fn watch_slots(watch: &Weak<Watch>) {
    loop {
        let Some(watch) = watch.upgrade() else {
            return;
        };
        {
            let slots = lock(&watch.slots);
            if slots.is_empty() {
                // Woken when a run comes; the wait ends anyway, to let go
                // of the slots for a moment.
                drop(watch.wake.wait_timeout(slots, IDLE_WAIT));
                continue;
            }
        }
        std::thread::sleep(TICK);
        let now = Instant::now();
        let waiters = watch.gate.has_waiters();
        // The slots are looked at out of the lock, where runs are added
        // meanwhile, and a slot dropped here releases its turn.
        let slots = std::mem::take(&mut *lock(&watch.slots));
        let kept: Vec<Weak<Slot>> = slots
            .into_iter()
            .filter(|slot| slot.upgrade().is_some_and(|slot| slot.check(now, waiters)))
            .collect();
        lock(&watch.slots).extend(kept);
    }
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Marks the calling thread as waiting on something outside the process,
/// such as a browser that reads slowly, until the guard drops: its run lets
/// another go, though the thread waits as for another thread.
#[expect(
    clippy::significant_drop_tightening,
    reason = "the depth and `counts` change together under the lock, which `check` takes to change `counts` too"
)]
pub(crate) fn waiting_outside() -> impl Drop {
    struct Outside(Option<Arc<Slot>>);
    impl Drop for Outside {
        fn drop(&mut self) {
            if let Some(slot) = &self.0 {
                let mut progress = lock(&slot.progress);
                progress.outside_depth = progress.outside_depth.saturating_sub(1);
                if progress.outside_depth == 0 {
                    // Reset the sampler: CPU time before the explicit wait says
                    // nothing about whether the resumed run is working now.
                    progress.cpu = None;
                    progress.since = Some(Instant::now());
                    progress.idle_ticks = 0;
                    if !slot.counts.swap(true, Ordering::Relaxed) {
                        slot.gate.resume();
                    }
                }
            }
        }
    }
    let slot = ACTIVE_SLOT.with(|active| active.borrow().upgrade());
    if let Some(slot) = &slot {
        let mut progress = lock(&slot.progress);
        progress.outside_depth = progress.outside_depth.saturating_add(1);
        if progress.outside_depth == 1 {
            slot.stop_counting();
        }
    }
    Outside(slot)
}

/// The CPU time of a thread, and where it sleeps, as Linux tells them in
/// `/proc`. The files stay open: each look reads them from their start,
/// which gives their current content, and spares opening and closing
/// them every tick.
struct ThreadClock {
    schedstat: File,
    wchan: File,
}

impl ThreadClock {
    /// The calling thread's, where it can be read.
    fn current() -> Option<Self> {
        let task = std::fs::read_link("/proc/thread-self").ok()?;
        let clock = Self {
            schedstat: File::open(format!("/proc/{}/schedstat", task.display())).ok()?,
            wchan: File::open(format!("/proc/{}/wchan", task.display())).ok()?,
        };
        clock.cpu().map(|_| clock)
    }

    /// Whether the thread sleeps until another thread of the process wakes
    /// it, as it does for a lock, a condition or a collection of the
    /// interpreter, rather than on a file, a socket or a timer.
    fn waits_on_the_process(&self) -> bool {
        read_from_start(&self.wchan).is_some_and(|wchan| wchan.starts_with("futex"))
    }

    /// The time the thread spent on a CPU so far, or ready to run and
    /// waiting for one: a thread that waits for a CPU works, and waits on
    /// nothing else.
    fn cpu(&self) -> Option<Duration> {
        let schedstat = read_from_start(&self.schedstat)?;
        let mut fields = schedstat.split_whitespace();
        let ran: u64 = fields.next()?.parse().ok()?;
        let ready: u64 = fields.next()?.parse().ok()?;
        Some(Duration::from_nanos(ran.saturating_add(ready)))
    }
}

/// The content of a small file of `/proc`, read again from its start.
#[cfg(unix)]
fn read_from_start(file: &File) -> Option<String> {
    use std::os::unix::fs::FileExt as _;

    let mut buffer = [0_u8; 128];
    let read = file.read_at(&mut buffer, 0).ok()?;
    Some(String::from_utf8_lossy(buffer.get(..read)?).into_owned())
}

/// Without `/proc`, threads have no clock to read.
#[cfg(not(unix))]
const fn read_from_start(_file: &File) -> Option<String> {
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::task::{Context, Waker};

    fn gate() -> Arc<Gate> {
        Arc::new(Gate {
            limit: 1,
            line: Mutex::default(),
        })
    }

    #[test]
    fn cancelled_waiters_do_not_report_overload() {
        let gate = gate();
        let _running = futures_util::FutureExt::now_or_never(gate.admit()).unwrap();
        let mut waiting = Box::pin(gate.admit());
        let mut context = Context::from_waker(Waker::noop());
        assert!(waiting.as_mut().poll(&mut context).is_pending());
        assert!(gate.has_waiters());

        drop(waiting);

        assert!(!gate.has_waiters());
        assert_eq!(gate.longest_wait(), Duration::ZERO);
    }

    #[test]
    fn cancelled_waiters_are_removed_behind_a_live_waiter() {
        let gate = gate();
        let _running = futures_util::FutureExt::now_or_never(gate.admit()).unwrap();
        let mut context = Context::from_waker(Waker::noop());
        let mut live = std::pin::pin!(gate.admit());
        assert!(live.as_mut().poll(&mut context).is_pending());
        for _ in 0..1_000 {
            let mut cancelled = std::pin::pin!(gate.admit());
            assert!(cancelled.as_mut().poll(&mut context).is_pending());
        }
        assert_eq!(lock(&gate.line).waiting.len(), 1);
    }

    #[test]
    fn cancellation_preserves_the_order_of_live_waiters() {
        let gate = gate();
        let running = futures_util::FutureExt::now_or_never(gate.admit()).unwrap();
        let mut context = Context::from_waker(Waker::noop());
        let mut first = Box::pin(gate.admit());
        let mut cancelled = Box::pin(gate.admit());
        let mut last = Box::pin(gate.admit());
        for waiting in [&mut first, &mut cancelled, &mut last] {
            assert!(waiting.as_mut().poll(&mut context).is_pending());
        }
        drop(cancelled);
        drop(running);
        assert!(last.as_mut().poll(&mut context).is_pending());
        let std::task::Poll::Ready(Some(first_slot)) = first.as_mut().poll(&mut context) else {
            panic!("the first live waiter did not get its turn");
        };
        assert!(last.as_mut().poll(&mut context).is_pending());

        drop(first_slot);

        let std::task::Poll::Ready(Some(last_slot)) = last.as_mut().poll(&mut context) else {
            panic!("the last live waiter did not get its turn");
        };
        drop(last_slot);
        assert_eq!(lock(&gate.line).counting, 0);
    }

    #[test]
    fn cancelling_an_assigned_turn_releases_it_to_the_next_waiter() {
        let gate = gate();
        let running = futures_util::FutureExt::now_or_never(gate.admit()).unwrap();
        let mut context = Context::from_waker(Waker::noop());
        let mut cancelled = Box::pin(gate.admit());
        let mut next = std::pin::pin!(gate.admit());
        assert!(cancelled.as_mut().poll(&mut context).is_pending());
        assert!(next.as_mut().poll(&mut context).is_pending());

        // The channel holds the slot, but its receiver has not polled again.
        drop(running);
        drop(cancelled);

        let std::task::Poll::Ready(Some(slot)) = next.as_mut().poll(&mut context) else {
            panic!("the assigned slot was lost on cancellation");
        };
        drop(slot);
        assert_eq!(lock(&gate.line).counting, 0);
        assert!(!gate.has_waiters());
    }

    /// Measures cancellation churn and the time to admit the next live run.
    #[test]
    #[ignore = "microbenchmark; run in release mode with --ignored --nocapture"]
    fn benchmark_cancelled_waiters() {
        println!("cancelled runs | retained waiters | cancellation batch | next admission");
        for cancelled in [0, 1_000, 10_000] {
            let mut batches = Vec::new();
            let mut admissions = Vec::new();
            let mut retained = 0;
            for _ in 0..5 {
                let gate = gate();
                let running = futures_util::FutureExt::now_or_never(gate.admit()).unwrap();
                let mut context = Context::from_waker(Waker::noop());
                let start = Instant::now();
                for _ in 0..cancelled {
                    let mut waiting = std::pin::pin!(gate.admit());
                    assert!(waiting.as_mut().poll(&mut context).is_pending());
                }
                batches.push(start.elapsed());
                retained = lock(&gate.line).waiting.len();
                let mut next = std::pin::pin!(gate.admit());
                assert!(next.as_mut().poll(&mut context).is_pending());
                let admitting = Instant::now();
                drop(running);
                let admitted = next.as_mut().poll(&mut context);
                admissions.push(admitting.elapsed());
                assert!(admitted.is_ready());
            }
            batches.sort_unstable();
            admissions.sort_unstable();
            println!(
                "{cancelled:>14} | {retained:>16} | {:?} | {:?}",
                batches[2], admissions[2]
            );
        }
    }

    #[tokio::test]
    async fn unlimited_runs_take_no_slot() {
        assert!(RunSlots::new(0).acquire().await.is_none());
    }

    #[tokio::test]
    async fn explicit_nested_waits_release_without_a_sampler_tick() {
        use std::future::Future as _;

        // Use the gate directly: there is no polling thread to release a slot.
        let gate = gate();
        let first = gate.admit().await.unwrap();
        first.enter();
        let mut context = Context::from_waker(Waker::noop());
        let next = gate.admit();
        tokio::pin!(next);
        assert!(next.as_mut().poll(&mut context).is_pending());
        let outer = waiting_outside();
        let inner = waiting_outside();
        let std::task::Poll::Ready(Some(second)) = next.as_mut().poll(&mut context) else {
            panic!("explicit wait did not admit the next run immediately")
        };
        assert_eq!(lock(&gate.line).counting, 1);
        first.check(Instant::now(), true);
        assert!(!first.counts());
        drop(outer); // dropping in either order must retain the remaining wait
        assert!(!first.counts());
        drop(inner);
        assert!(first.counts());
        assert_eq!(lock(&gate.line).counting, 2);
        drop(second);
        drop(first);
        assert_eq!(lock(&gate.line).counting, 0);
    }

    #[tokio::test]
    async fn runs_beyond_the_limit_wait_in_turn() {
        let slots = RunSlots::new(1);
        let first = slots.acquire().await.unwrap();

        let second = tokio::time::timeout(Duration::from_millis(50), slots.acquire()).await;
        assert!(second.is_err(), "a second run went while the first counts");

        drop(first);
        let waited = tokio::time::timeout(Duration::from_secs(1), slots.acquire()).await;
        assert!(waited.unwrap().is_some());
    }

    #[tokio::test]
    async fn a_queue_stands_once_a_run_waited_too_long() {
        let slots = RunSlots::new(1);
        let _first = slots.acquire().await.unwrap();
        assert!(!slots.queue_stands(Duration::ZERO), "no run waits");

        let slots = Arc::new(slots);
        let second = tokio::spawn({
            let slots = Arc::clone(&slots);
            async move { slots.acquire().await }
        });
        tokio::time::sleep(Duration::from_millis(30)).await;

        assert!(slots.queue_stands(Duration::from_millis(10)));
        assert!(!slots.queue_stands(Duration::from_secs(1)), "not that long");
        second.abort();
    }

    #[tokio::test]
    async fn an_unlimited_queue_never_stands() {
        assert!(!RunSlots::new(0).queue_stands(Duration::ZERO));
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    #[cfg_attr(
        miri,
        ignore = "reads the CPU time of threads in /proc, which Miri's threads lack"
    )]
    async fn a_run_that_waits_makes_way() {
        let slots = RunSlots::new(1);
        let first = slots.acquire().await.unwrap();
        let running = Arc::clone(&first);
        // The run sleeps, as a script waiting on the network does.
        let script = std::thread::spawn(move || {
            running.enter();
            std::thread::sleep(Duration::from_millis(500));
        });

        let second = tokio::time::timeout(Duration::from_millis(400), slots.acquire()).await;

        assert!(second.unwrap().is_some());
        assert!(!first.counts());
        script.join().unwrap();
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    #[cfg_attr(
        miri,
        ignore = "reads the CPU time of threads in /proc, which Miri's threads lack"
    )]
    async fn a_run_that_works_again_counts_again() {
        let slots = RunSlots::new(1);
        let first = slots.acquire().await.unwrap();
        let running = Arc::clone(&first);
        // The run sleeps, then works, as after every thread stopped at once.
        let script = std::thread::spawn(move || {
            running.enter();
            std::thread::sleep(Duration::from_millis(300));
            let started = Instant::now();
            let mut spins = 0_u64;
            while started.elapsed() < Duration::from_millis(600) {
                spins = std::hint::black_box(spins + 1);
            }
        });
        let second = tokio::time::timeout(Duration::from_millis(250), slots.acquire()).await;
        let second = second.unwrap().unwrap();

        tokio::time::sleep(Duration::from_millis(400)).await;
        assert!(first.counts(), "a run that works again does not count");
        drop(second);
        let third = tokio::time::timeout(Duration::from_millis(200), slots.acquire()).await;
        assert!(third.is_err(), "a run went beyond the limit");

        script.join().unwrap();
        drop(first);
        let waited = tokio::time::timeout(Duration::from_secs(1), slots.acquire()).await;
        assert!(waited.unwrap().is_some());
    }

    #[tokio::test]
    async fn a_turn_given_to_a_run_that_left_goes_to_the_next() {
        let slots = RunSlots::new(1);
        let first = slots.acquire().await.unwrap();
        let left = tokio::time::timeout(Duration::from_millis(20), slots.acquire()).await;
        assert!(left.is_err());

        drop(first);
        let next = tokio::time::timeout(Duration::from_secs(1), slots.acquire()).await;
        assert!(next.unwrap().is_some());
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    #[expect(
        clippy::await_holding_lock,
        reason = "the lock is held on purpose: the run's thread waits on it"
    )]
    async fn a_run_that_waits_on_another_keeps_its_turn() {
        let slots = RunSlots::new(1);
        let first = slots.acquire().await.unwrap();
        let running = Arc::clone(&first);
        let lock = Arc::new(Mutex::new(()));
        let held = lock.lock().unwrap();
        let script = std::thread::spawn({
            let lock = Arc::clone(&lock);
            move || {
                running.enter();
                drop(lock.lock().unwrap());
            }
        });

        let second = tokio::time::timeout(Duration::from_millis(200), slots.acquire()).await;
        assert!(second.is_err(), "a run that waits on a lock lost its turn");
        assert!(first.counts());
        drop(held);
        script.join().unwrap();
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    #[expect(
        clippy::await_holding_lock,
        reason = "the lock is held on purpose: the run's thread waits on it"
    )]
    #[cfg_attr(
        miri,
        ignore = "reads the CPU time of threads in /proc, which Miri's threads lack"
    )]
    async fn a_run_that_waits_on_the_outside_makes_way() {
        let slots = RunSlots::new(1);
        let first = slots.acquire().await.unwrap();
        let running = Arc::clone(&first);
        let lock = Arc::new(Mutex::new(()));
        let held = lock.lock().unwrap();
        // As a run whose browser reads slowly waits on its channel.
        let script = std::thread::spawn({
            let lock = Arc::clone(&lock);
            move || {
                running.enter();
                let _outside = waiting_outside();
                drop(lock.lock().unwrap());
            }
        });

        let second = tokio::time::timeout(Duration::from_millis(400), slots.acquire()).await;
        assert!(second.unwrap().is_some());
        assert!(!first.counts());
        drop(held);
        script.join().unwrap();
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn a_run_that_works_keeps_its_turn() {
        let slots = RunSlots::new(1);
        let first = slots.acquire().await.unwrap();
        let running = Arc::clone(&first);
        let script = std::thread::spawn(move || {
            running.enter();
            let started = Instant::now();
            let mut spins = 0_u64;
            while started.elapsed() < Duration::from_millis(200) {
                spins = std::hint::black_box(spins + 1);
            }
        });

        let second = tokio::time::timeout(Duration::from_millis(100), slots.acquire()).await;

        assert!(second.is_err(), "a working run lost its turn");
        assert!(first.counts());
        script.join().unwrap();
    }
}
