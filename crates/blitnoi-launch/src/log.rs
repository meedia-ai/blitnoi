// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! `bundle.log`: what the server and the launcher said during the last
//! run, next to the launcher when its folder is writable, else in the
//! user's data directory (FR-12).

use std::fs::File;
use std::io::Write as _;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, PoisonError};

#[derive(Clone, Default)]
pub(crate) struct Log {
    file: Arc<Mutex<Option<(File, PathBuf)>>>,
}

impl Log {
    /// Opens the log in the bundle's folder, or in `fallback`.
    pub(crate) fn open(&self, folder: &Path, fallback: &Path) {
        let opened = [folder, fallback].into_iter().find_map(|dir| {
            let path = dir.join("bundle.log");
            File::create(&path).ok().map(|file| (file, path))
        });
        *self.file.lock().unwrap_or_else(PoisonError::into_inner) = opened;
    }

    /// Where the log is, once open.
    pub(crate) fn path(&self) -> Option<PathBuf> {
        let file = self.file.lock().unwrap_or_else(PoisonError::into_inner);
        file.as_ref().map(|(_, path)| path.clone())
    }

    /// Writes a line to the log.
    pub(crate) fn line(&self, line: &str) {
        let mut file = self.file.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some((file, _)) = file.as_mut() {
            // A line the log cannot take still reaches stderr, or is lost with the log.
            drop(writeln!(file, "{line}"));
        }
    }

    /// Writes a line of the server's to the log and to the launcher's own
    /// stderr, which a terminal shows where there is one.
    #[expect(clippy::print_stderr, reason = "the terminal's copy of the log")]
    pub(crate) fn echo(&self, line: &str) {
        self.line(line);
        eprintln!("{line}");
    }
}
