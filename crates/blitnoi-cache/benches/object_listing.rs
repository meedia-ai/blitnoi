// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Public object listing, cache sweeps and generation removal on memory and disk.
//! Run the timing and allocation modes separately; --memory enables accounting.
#![expect(
    clippy::unwrap_used,
    clippy::unreachable,
    clippy::missing_assert_message,
    clippy::indexing_slicing,
    clippy::print_stdout,
    reason = "a benchmark: a failure is the report, and printing is its output"
)]
use std::alloc::{GlobalAlloc, Layout, System};
use std::hint::black_box;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::time::{Duration, Instant};

use blitnoi_cache::ObjectStore;
use blitnoi_storage::{Credentials, Location, Store, block_on};
use bytes::Bytes;

struct Tracked;
static ENABLED: AtomicBool = AtomicBool::new(true);
static LIVE: AtomicUsize = AtomicUsize::new(0);
static PEAK: AtomicUsize = AtomicUsize::new(0);
static ALLOCATIONS: AtomicUsize = AtomicUsize::new(0);

/// A Duration shows its unit through Debug only.
fn shown(duration: Duration) -> String {
    format!("{duration:?}")
}

fn allocated(bytes: usize) {
    let live = LIVE
        .fetch_add(bytes, Ordering::Relaxed)
        .saturating_add(bytes);
    PEAK.fetch_max(live, Ordering::Relaxed);
    ALLOCATIONS.fetch_add(1, Ordering::Relaxed);
}

// SAFETY: pointers and layouts are forwarded unchanged to System. Accounting
// only uses atomics and never allocates. The mode stays fixed during operations.
unsafe impl GlobalAlloc for Tracked {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        // SAFETY: GlobalAlloc's caller supplies a valid layout.
        let pointer = unsafe { System.alloc(layout) };
        if !pointer.is_null() && ENABLED.load(Ordering::Relaxed) {
            allocated(layout.size());
        }
        pointer
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        if ENABLED.load(Ordering::Relaxed) {
            LIVE.fetch_sub(layout.size(), Ordering::Relaxed);
        }
        // SAFETY: the caller supplies the original allocation and layout.
        unsafe { System.dealloc(ptr, layout) };
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        // SAFETY: the caller supplies a live allocation and valid new size.
        let resized = unsafe { System.realloc(ptr, layout, new_size) };
        if !resized.is_null() && ENABLED.load(Ordering::Relaxed) {
            LIVE.fetch_sub(layout.size(), Ordering::Relaxed);
            allocated(new_size);
        }
        resized
    }
}

#[global_allocator]
static ALLOCATOR: Tracked = Tracked;

struct Fixture {
    url: String,
    directory: Option<PathBuf>,
    storage: Store,
    entries: usize,
}

impl Fixture {
    fn new(backend: &str, entries: usize) -> Self {
        let name = format!("blitnoi-list-bench-{}-{entries}", std::process::id());
        let directory = (backend == "file").then(|| std::env::temp_dir().join(&name));
        let url = directory.as_ref().map_or_else(
            || format!("memory://{name}"),
            |path| {
                std::fs::create_dir_all(path).unwrap();
                format!("file://{}", path.display())
            },
        );
        let location = Location::parse(&url).unwrap().join("cache");
        let storage = Store::open(&location, &Credentials::default()).unwrap();
        Self {
            url,
            directory,
            storage,
            entries,
        }
    }

    fn seed(&self) {
        // Every measurement starts in generation zero. No other user shares
        // this process-specific store. Preparing the input is never timed.
        self.storage.delete("generation").unwrap();
        self.storage.delete("0/function/0/zz-extra").unwrap();
        if let Some(directory) = &self.directory {
            let parent = directory.join("cache/0/function/0");
            std::fs::create_dir_all(&parent).unwrap();
            for index in 0..self.entries {
                std::fs::write(parent.join(format!("{index:08}")), b"x").unwrap();
            }
        } else {
            block_on(async {
                for index in 0..self.entries {
                    self.storage
                        .operator()
                        .write(
                            &format!("cache/0/function/0/{index:08}"),
                            Bytes::from_static(b"x"),
                        )
                        .await
                        .unwrap();
                }
            });
        }
    }

    fn run(&self, operation: &str, cache: &ObjectStore) -> usize {
        match operation {
            "list" => black_box(self.storage.list("0/function").unwrap()).len(),
            "sweep" => {
                cache
                    .store_bytes(
                        "function",
                        "zz-extra",
                        Bytes::from_static(b"x"),
                        Some(u64::try_from(self.entries.saturating_sub(99)).unwrap()),
                        Some(("0", "0")),
                    )
                    .unwrap();
                0
            }
            "clear" => usize::try_from(cache.clear_all().unwrap()).unwrap(),
            _ => unreachable!(),
        }
    }

    fn validate(&self, operation: &str, result: usize) {
        match operation {
            "list" => assert_eq!(result, self.entries),
            "sweep" => {
                assert_eq!(
                    self.storage.list("0/function").unwrap().len(),
                    self.entries.saturating_sub(99)
                );
                assert!(self.storage.exists("0/function/0/zz-extra").unwrap());
            }
            "clear" => {
                assert_eq!(result, self.entries);
                assert_eq!(
                    self.storage.list("0/function").unwrap(),
                    Vec::<String>::new()
                );
            }
            _ => unreachable!(),
        }
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        if let Some(directory) = &self.directory {
            std::fs::remove_dir_all(directory).unwrap();
        } else {
            block_on(async {
                self.storage
                    .operator()
                    .delete_with("cache/")
                    .recursive(true)
                    .await
            })
            .unwrap();
        }
    }
}

fn main() {
    let memory = std::env::args().any(|arg| arg == "--memory");
    // Accounting is disabled throughout timing runs, including their setup.
    // The allocation mode keeps it enabled for the process's entire lifetime.
    ENABLED.store(memory, Ordering::Relaxed);
    println!(
        "backend | entries | operation | {}",
        if memory {
            "peak extra heap bytes | allocations"
        } else {
            "median elapsed (5 samples, 2 warmups)"
        }
    );
    for backend in ["memory", "file"] {
        for entries in [1_000, 10_000] {
            let fixture = Fixture::new(backend, entries);
            for operation in ["list", "sweep", "clear"] {
                let mut samples = Vec::new();
                for sample in 0..if memory { 3 } else { 7 } {
                    fixture.seed();
                    let cache =
                        ObjectStore::new(&fixture.url, "cache", Duration::from_secs(60)).unwrap();
                    // Initialize the dedicated runtime and any filesystem workers
                    // before recording temporary allocations or elapsed time.
                    cache.ping().unwrap();
                    let live = LIVE.load(Ordering::Relaxed);
                    PEAK.store(live, Ordering::Relaxed);
                    let allocations = ALLOCATIONS.load(Ordering::Relaxed);
                    let started = Instant::now();
                    let result = fixture.run(operation, &cache);
                    let elapsed = started.elapsed();
                    let peak = PEAK.load(Ordering::Relaxed).saturating_sub(live);
                    let allocations = ALLOCATIONS
                        .load(Ordering::Relaxed)
                        .saturating_sub(allocations);
                    fixture.validate(operation, result);
                    match (memory, sample) {
                        (true, 2) => println!(
                            "{backend:>7} | {entries:>7} | {operation:>9} | {peak} | {allocations}"
                        ),
                        (false, 2..) => samples.push(elapsed),
                        _ => {}
                    }
                }
                if !memory {
                    samples.sort_unstable();
                    println!(
                        "{backend:>7} | {entries:>7} | {operation:>9} | {}",
                        shown(samples[2])
                    );
                }
            }
        }
    }
}
