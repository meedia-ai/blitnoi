// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The threads that execute script runs.
//!
//! A run holds its thread for as long as the script takes. On tokio's
//! blocking pool, which is bounded, the runs of many sessions would leave
//! nothing for the short calls the server makes to the runner, such as
//! finding out who a new connection is. So runs get threads of their own,
//! which serve run after run: the interpreter attaches to a thread once,
//! and the threads stay for a while between runs.

use std::collections::VecDeque;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::time::{Duration, Instant};
use std::{fmt, io};

use tokio::sync::oneshot;

/// How long an idle thread waits for a run before it ends.
const KEEP_ALIVE: Duration = Duration::from_secs(300);

/// The jobs under way on the threads of every pool of the process.
static JOBS_UNDER_WAY: AtomicUsize = AtomicUsize::new(0);

/// Counts a job under way for as long as it lives, whether it returns or
/// panics.
struct UnderWay;

impl UnderWay {
    fn start() -> Self {
        JOBS_UNDER_WAY.fetch_add(1, Ordering::AcqRel);
        Self
    }
}

impl Drop for UnderWay {
    fn drop(&mut self) {
        JOBS_UNDER_WAY.fetch_sub(1, Ordering::AcqRel);
    }
}

/// Waits up to `timeout` for the script runs of the process to end: whether
/// none is under way any more.
///
/// A run is Python on a thread of its own. Once the server has stopped, a
/// script that did not stop in time still runs, and ending the interpreter
/// under it is not safe: Python 3.11 to 3.13 end such a thread with
/// `pthread_exit`, which unwinds through Rust frames, and later versions
/// hang it. Whoever ends the process asks this first, and ends it without
/// finalizing the interpreter when a run is left.
#[must_use]
pub(crate) fn script_runs_ended(timeout: Duration) -> bool {
    let deadline = Instant::now().checked_add(timeout);
    loop {
        if JOBS_UNDER_WAY.load(Ordering::Acquire) == 0 {
            return true;
        }
        if deadline.is_none_or(|deadline| Instant::now() >= deadline) {
            return false;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}

type Job = Box<dyn FnOnce() + Send + 'static>;

/// A pool of threads for script runs, which grows with the runs under way.
#[derive(Default)]
pub(crate) struct ScriptThreads(Arc<Pool>);

#[derive(Default)]
struct Pool {
    state: Mutex<State>,
    available: Condvar,
}

#[derive(Default)]
struct State {
    jobs: VecDeque<Job>,
    /// The threads waiting for a job, and not woken for one yet.
    idle: usize,
    /// The wake-ups sent to idle threads that no thread took yet.
    wakeups: usize,
    /// The owner is gone: finish accepted jobs, then stop every worker.
    closed: bool,
}

impl Drop for ScriptThreads {
    fn drop(&mut self) {
        lock(&self.0.state).closed = true;
        self.0.available.notify_all();
    }
}

impl ScriptThreads {
    /// Executes `job` on a thread of the pool, from now on; the future
    /// resolves once it is over, with an error if a thread could not be
    /// started or the job panicked.
    #[expect(
        clippy::map_err_ignore,
        reason = "a dropped sender only means that the job panicked"
    )]
    pub(crate) fn run<F>(&self, job: F) -> impl Future<Output = Result<(), RunError>> + use<F>
    where
        F: FnOnce() + Send + 'static,
    {
        let (done, over) = oneshot::channel();
        let submitted = self.0.execute(Box::new(move || {
            job();
            #[expect(
                clippy::let_underscore_must_use,
                reason = "the caller may no longer wait for the job"
            )]
            let _: Result<(), ()> = done.send(());
        }));
        async move {
            submitted.map_err(RunError::Spawn)?;
            over.await.map_err(|_| RunError::Panicked)
        }
    }
}

/// Why a run could not complete.
#[derive(Debug)]
pub(crate) enum RunError {
    Spawn(io::Error),
    Panicked,
}

impl fmt::Display for RunError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Spawn(error) => write!(f, "Could not start a script thread: {error}"),
            Self::Panicked => f.write_str("The script runner panicked"),
        }
    }
}

impl Pool {
    fn execute(self: &Arc<Self>, job: Job) -> io::Result<()> {
        self.execute_with(job, |pool| {
            std::thread::Builder::new()
                .name("blitnoi-script".to_owned())
                .spawn(move || serve(&pool, KEEP_ALIVE))
                .map(|_| ())
        })
    }

    fn execute_with(
        self: &Arc<Self>,
        job: Job,
        spawn: impl FnOnce(Arc<Self>) -> io::Result<()>,
    ) -> io::Result<()> {
        let mut state = lock(&self.state);
        state.jobs.push_back(job);
        if state.idle > 0 {
            // One idle thread is claimed: the next job gets another.
            state.idle = state.idle.saturating_sub(1);
            state.wakeups = state.wakeups.saturating_add(1);
            self.available.notify_one();
            return Ok(());
        }
        // Keep the queue locked until spawning succeeds: on failure, no
        // worker may have taken this job, so it can be removed reliably.
        let spawned = spawn(Arc::clone(self));
        let rejected = if spawned.is_err() {
            state.jobs.pop_back()
        } else {
            None
        };
        drop(state);
        // A job's captures may themselves lock the pool when dropped.
        drop(rejected);
        spawned
    }
}

/// Drains accepted jobs before stopping when the owner is gone, or stops
/// after waiting idle for [`KEEP_ALIVE`].
fn serve(pool: &Pool, keep_alive: Duration) {
    loop {
        let job = {
            let mut state = lock(&pool.state);
            match state.jobs.pop_front() {
                Some(job) => Some(job),
                None if state.closed => return,
                None => {
                    state.idle = state.idle.saturating_add(1);
                    let (woken, timeout) = pool
                        .available
                        .wait_timeout_while(state, keep_alive, |state| {
                            state.wakeups == 0 && !state.closed
                        })
                        .unwrap_or_else(PoisonError::into_inner);
                    state = woken;
                    if state.wakeups > 0 {
                        // Claimed for a job: no longer counted idle.
                        state.wakeups = state.wakeups.saturating_sub(1);
                    } else {
                        state.idle = state.idle.saturating_sub(1);
                    }
                    if state.jobs.is_empty() && (timeout.timed_out() || state.closed) {
                        return;
                    }
                    state.jobs.pop_front()
                }
            }
        };
        // Another worker may have taken the job behind this wake-up.
        if let Some(job) = job {
            let under_way = UnderWay::start();
            // A panic ends the run, not the thread.
            drop(catch_unwind(AssertUnwindSafe(job)));
            drop(under_way);
        }
    }
}

fn lock<T>(mutex: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

#[cfg(test)]
mod tests {
    use super::*;

    async fn wait_for(mut ready: impl FnMut() -> bool) {
        tokio::time::timeout(Duration::from_secs(2), async {
            while !ready() {
                tokio::time::sleep(Duration::from_millis(1)).await;
            }
        })
        .await
        .expect("worker state did not settle");
    }

    #[tokio::test]
    async fn a_run_under_way_holds_up_the_end_of_the_process() {
        let threads = ScriptThreads::default();
        let (release, wait) = std::sync::mpsc::channel::<()>();
        let job = threads.run(move || wait.recv().unwrap());
        // Whatever else runs meanwhile, this job is under way.
        wait_for(|| JOBS_UNDER_WAY.load(Ordering::Acquire) > 0).await;
        assert!(!script_runs_ended(Duration::ZERO));
        release.send(()).unwrap();
        job.await.unwrap();
    }

    #[tokio::test]
    async fn dropping_the_pool_releases_idle_workers() {
        let threads = ScriptThreads::default();
        let pool = Arc::downgrade(&threads.0);
        let barrier = Arc::new(std::sync::Barrier::new(3));
        let mut jobs = Vec::new();
        for _ in 0..2 {
            let barrier = Arc::clone(&barrier);
            jobs.push(threads.run(move || {
                barrier.wait();
            }));
        }
        barrier.wait();
        for job in jobs {
            job.await.unwrap();
        }
        wait_for(|| lock(&threads.0.state).idle == 2).await;
        drop(threads);
        wait_for(|| pool.upgrade().is_none()).await;
    }

    #[tokio::test]
    async fn dropping_the_pool_finishes_accepted_jobs() {
        let threads = ScriptThreads::default();
        let pool = Arc::downgrade(&threads.0);
        let (release, released) = std::sync::mpsc::channel();
        let job = threads.run(move || released.recv().unwrap());
        drop(threads);
        release.send(()).unwrap();
        tokio::time::timeout(Duration::from_secs(2), job)
            .await
            .unwrap()
            .unwrap();
        wait_for(|| pool.upgrade().is_none()).await;
    }

    #[tokio::test]
    async fn a_failed_spawn_removes_only_the_rejected_job() {
        let threads = ScriptThreads::default();
        let (accepted, completed) = oneshot::channel();
        // Hold back the first worker so both submissions use the queue.
        threads
            .0
            .execute_with(
                Box::new(move || {
                    accepted.send(()).unwrap();
                }),
                |_| Ok(()),
            )
            .unwrap();
        let (rejected, cancelled) = oneshot::channel();
        let error = threads
            .0
            .execute_with(
                Box::new(move || {
                    rejected.send(()).unwrap();
                }),
                |_| Err(io::Error::new(io::ErrorKind::WouldBlock, "thread limit")),
            )
            .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::WouldBlock);
        assert!(cancelled.await.is_err());
        assert_eq!(lock(&threads.0.state).jobs.len(), 1);

        // A later worker still runs the accepted job, and the pool recovers.
        threads.run(|| {}).await.unwrap();
        completed.await.unwrap();
        assert!(lock(&threads.0.state).jobs.is_empty());
    }

    #[tokio::test]
    async fn an_idle_worker_does_not_need_another_spawn() {
        let threads = ScriptThreads::default();
        threads.run(|| {}).await.unwrap();
        wait_for(|| lock(&threads.0.state).idle == 1).await;
        let (done, over) = oneshot::channel();
        threads
            .0
            .execute_with(
                Box::new(move || {
                    done.send(()).unwrap();
                }),
                |_| panic!("an idle worker should be reused"),
            )
            .unwrap();
        tokio::time::timeout(Duration::from_secs(2), over)
            .await
            .unwrap()
            .unwrap();
    }

    #[tokio::test]
    async fn idle_workers_expire_and_the_pool_can_restart() {
        let threads = ScriptThreads::default();
        let (exited, exit) = oneshot::channel();
        threads
            .0
            .execute_with(Box::new(|| {}), |pool| {
                std::thread::spawn(move || {
                    serve(&pool, Duration::from_millis(10));
                    exited.send(()).unwrap();
                });
                Ok(())
            })
            .unwrap();
        tokio::time::timeout(Duration::from_secs(2), exit)
            .await
            .unwrap()
            .unwrap();
        {
            let state = lock(&threads.0.state);
            assert_eq!(state.idle, 0);
            assert_eq!(state.wakeups, 0);
        }
        threads.run(|| {}).await.unwrap();
    }

    #[tokio::test]
    async fn jobs_run_on_threads_of_their_own() {
        let threads = ScriptThreads::default();
        let here = std::thread::current().id();

        let ran = Arc::new(AtomicUsize::new(0));
        for _ in 0..3 {
            let ran = Arc::clone(&ran);
            threads
                .run(move || {
                    assert_ne!(std::thread::current().id(), here);
                    ran.fetch_add(1, Ordering::Relaxed);
                })
                .await
                .unwrap();
        }

        assert_eq!(ran.load(Ordering::Relaxed), 3);
    }

    #[tokio::test]
    async fn a_panic_is_reported_and_the_pool_serves_on() {
        let threads = ScriptThreads::default();

        assert!(threads.run(|| panic!("boom")).await.is_err());
        threads.run(|| {}).await.unwrap();
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 4)]
    #[cfg_attr(
        miri,
        ignore = "measures wall-clock time, which Miri slows a hundredfold"
    )]
    async fn a_burst_of_runs_starts_at_once() {
        let threads = Arc::new(ScriptThreads::default());
        // Cold, with every thread to make, then warm.
        for round in 0..2 {
            let started = Instant::now();
            let latest = Arc::new(Mutex::new(Duration::ZERO));
            let mut jobs = Vec::new();
            for _ in 0..250 {
                let threads = Arc::clone(&threads);
                let latest = Arc::clone(&latest);
                jobs.push(tokio::spawn(async move {
                    threads
                        .run(move || {
                            let waited = started.elapsed();
                            {
                                let mut latest = lock(&latest);
                                if waited > *latest {
                                    *latest = waited;
                                }
                            }
                            // Busy, without holding the others back.
                            std::thread::sleep(Duration::from_millis(5));
                        })
                        .await
                        .unwrap();
                }));
            }
            for job in jobs {
                job.await.unwrap();
            }
            let latest = *lock(&latest);
            assert!(
                latest < Duration::from_millis(500),
                "round {round}: a run waited {latest:?} to start"
            );
        }
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn runs_execute_together() {
        let threads = ScriptThreads::default();
        let barrier = Arc::new(std::sync::Barrier::new(2));
        let jobs: Vec<_> = std::iter::repeat_with(|| {
            let barrier = Arc::clone(&barrier);
            threads.run(move || {
                barrier.wait();
            })
        })
        .take(2)
        .collect();

        let joined = tokio::time::timeout(Duration::from_secs(5), async {
            for job in jobs {
                job.await.unwrap();
            }
        });

        assert!(joined.await.is_ok(), "the runs waited on one another");
    }
}
