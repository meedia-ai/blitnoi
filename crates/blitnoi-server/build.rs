// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! A durable checkpoint is compatible only with the exact shipped protocol,
//! runtime and frontend sources, not merely a package version reused by a build.
use std::{
    env,
    error::Error,
    fs,
    path::{Path, PathBuf},
};

fn files(path: &Path, result: &mut Vec<PathBuf>) -> std::io::Result<()> {
    if path.is_file() {
        result.push(path.to_owned());
        return Ok(());
    }
    for entry in fs::read_dir(path)? {
        let entry_path = entry?.path();
        if entry_path.is_dir() {
            if entry_path
                .file_name()
                .is_some_and(|name| name == "__pycache__")
            {
                continue;
            }
            files(&entry_path, result)?;
        } else if entry_path
            .extension()
            .and_then(|extension| extension.to_str())
            .is_some_and(|extension| matches!(extension, "rs" | "py" | "proto" | "patch"))
        {
            result.push(entry_path);
        } else {
            // Other files do not change the build.
        }
    }
    Ok(())
}

fn main() -> Result<(), Box<dyn Error>> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let mut inputs = Vec::new();
    for name in [
        "Cargo.lock",
        "Cargo.toml",
        "pyproject.toml",
        "crates/blitnoi-server/build.rs",
        "crates/blitnoi-proto/build.rs",
        "crates/blitnoi-storage/src",
        "crates/blitnoi-cache/src",
        "crates/blitnoi-auth/src",
        "crates/blitnoi-server/src",
        "crates/blitnoi-delta/src",
        "crates/blitnoi-proto/proto",
        "crates/blitnoi-py/src",
        "python/blitnoi",
        "frontend/SOURCE",
        "frontend/patches",
    ] {
        let path = root.join(name);
        println!("cargo:rerun-if-changed={}", path.display());
        files(&path, &mut inputs)?;
    }
    inputs.sort();
    let mut hash = blake3::Hasher::new();
    for path in inputs {
        let name = path.strip_prefix(&root)?.to_string_lossy();
        let bytes = fs::read(&path)?;
        hash.update(&u64::try_from(name.len())?.to_le_bytes());
        hash.update(name.as_bytes());
        hash.update(&u64::try_from(bytes.len())?.to_le_bytes());
        hash.update(&bytes);
    }
    println!(
        "cargo:rustc-env=BLITNOI_SESSION_BUILD=blitnoi-session-v1/{}",
        hash.finalize().to_hex()
    );
    Ok(())
}
