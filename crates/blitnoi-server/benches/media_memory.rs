// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Requested live heap bytes for media references, excluding allocator metadata/RSS.
//! Allocation tracking is separate from the uninstrumented timing benchmarks.
#![allow(
    clippy::indexing_slicing,
    clippy::print_stdout,
    reason = "a benchmark: a failure is the report, and printing is its output"
)]
#![allow(
    clippy::arithmetic_side_effects,
    clippy::integer_division,
    reason = "a benchmark: its counts, sizes and durations stay far from overflow"
)]
use std::alloc::{GlobalAlloc, Layout, System};
use std::hint::black_box;
use std::sync::atomic::{AtomicUsize, Ordering};

use blitnoi_server::MediaFiles;

struct Tracked;

static LIVE: AtomicUsize = AtomicUsize::new(0);
static ALLOCATIONS: AtomicUsize = AtomicUsize::new(0);

// SAFETY: every operation delegates to System with the original layout and
// pointer. Tracking uses atomics only and never allocates or changes ownership.
unsafe impl GlobalAlloc for Tracked {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        // SAFETY: GlobalAlloc's caller supplies a valid layout.
        let pointer = unsafe { System.alloc(layout) };
        if !pointer.is_null() {
            LIVE.fetch_add(layout.size(), Ordering::Relaxed);
            ALLOCATIONS.fetch_add(1, Ordering::Relaxed);
        }
        pointer
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        LIVE.fetch_sub(layout.size(), Ordering::Relaxed);
        // SAFETY: the caller supplies the pointer and layout used to allocate.
        unsafe { System.dealloc(ptr, layout) };
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        // SAFETY: the caller supplies an existing allocation and valid new size.
        let resized = unsafe { System.realloc(ptr, layout, new_size) };
        if !resized.is_null() {
            LIVE.fetch_add(new_size, Ordering::Relaxed);
            LIVE.fetch_sub(layout.size(), Ordering::Relaxed);
            ALLOCATIONS.fetch_add(1, Ordering::Relaxed);
        }
        resized
    }
}

#[global_allocator]
static ALLOCATOR: Tracked = Tracked;

fn main() {
    println!("shared images | sessions | live heap bytes | allocations per warm rerun");
    for (images, sessions) in [(1, 10_000), (32, 1_000), (32, 10_000)] {
        let identifiers: Vec<_> = (0..images)
            .map(|index| (format!("{index:056x}"), format!("[0, {index}]")))
            .collect();
        let sessions: Vec<_> = (0..sessions)
            .map(|index| format!("session-{index:032x}"))
            .collect();
        let before = LIVE.load(Ordering::Relaxed);
        let files = MediaFiles::default();
        for session in &sessions {
            for (id, coordinates) in &identifiers {
                files.add(id, b"image", "image/png", None, session, coordinates);
            }
        }
        let retained = LIVE.load(Ordering::Relaxed) - before;
        let allocations = ALLOCATIONS.load(Ordering::Relaxed);
        for _ in 0..100 {
            files.clear_session_refs(&sessions[0]);
            for (id, coordinates) in &identifiers {
                files.add(id, b"image", "image/png", None, &sessions[0], coordinates);
            }
            files.remove_orphaned_files();
        }
        let per_rerun = (ALLOCATIONS.load(Ordering::Relaxed) - allocations) / 100;
        println!(
            "{images:>13} | {:>8} | {retained:>15} | {per_rerun}",
            sessions.len()
        );
        black_box(&files);
        drop(files);
        assert_eq!(
            LIVE.load(Ordering::Relaxed),
            before,
            "dropping the files frees their memory"
        );
    }
}
