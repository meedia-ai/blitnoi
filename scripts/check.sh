#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# The Rust checks of docs/contributing.md, as the CI runs them: format,
# lints (the workspace, the extension without its server, as the
# browser wheel builds it, and the launcher's Windows code with its
# window), tests, advisories, and the dependencies'
# licenses, sources and versions (deny.toml). With --msrv, the
# workspace is also checked with the oldest Rust it claims, the
# `rust-version` of Cargo.toml.
#
# The toolchain is rust-toolchain.toml's. The extension's tests link
# libpython: PYO3_PYTHON names the interpreter, .venv's unless set.
#
# Usage: scripts/check.sh [--msrv]
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -z "${PYO3_PYTHON:-}" ] && [ -x .venv/bin/python ]; then
  export PYO3_PYTHON="$PWD/.venv/bin/python"
fi

cargo fmt --all --check
cargo clippy --workspace --all-targets -- -D warnings
cargo clippy -p blitnoi-py --no-default-features -- -D warnings
cargo clippy -p blitnoi-launch --all-targets --features window \
  --target x86_64-pc-windows-gnu -- -D warnings
cargo test --workspace
if command -v cargo-audit >/dev/null; then
  cargo audit -D warnings
else
  echo "check.sh: cargo-audit is not installed; the advisories are not checked" >&2
fi
if command -v cargo-deny >/dev/null; then
  cargo deny --log-level error check
else
  echo "check.sh: cargo-deny is not installed; deny.toml is not checked" >&2
fi

if [ "${1:-}" = "--msrv" ]; then
  msrv=$(sed -n 's/^rust-version = "\(.*\)"/\1/p' Cargo.toml)
  # Its own target folder: the pinned toolchain's builds stay as they are.
  CARGO_TARGET_DIR=target/msrv cargo "+$msrv" check --workspace --all-targets
fi
