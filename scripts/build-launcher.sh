#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# Builds the launcher of `blitnoi bundle` (docs/specs/speci_issue_1370.md,
# FR-8), crates/blitnoi-launch, and puts it where `blitnoi bundle` finds it,
# python/blitnoi/_bundle_assets/launch/<triple>/, from where the wheel
# carries it.
#
#   linux:    x86_64-unknown-linux-gnu's, linked statically with musl, so
#             that it runs whatever the glibc (rustup target add
#             x86_64-unknown-linux-musl, once);
#   windows:  x86_64-pc-windows-msvc's, cross-compiled with MinGW-w64 in the
#             container of scripts/docker/windows.Dockerfile (Docker needed),
#             and the one that shows the app in a WebView2 window
#             (`--window`), with the WebView2 loader it links and its license.
#
# Usage: scripts/build-launcher.sh [linux] [windows]    (both by default)
set -euo pipefail
cd "$(dirname "$0")/.."
ASSETS=python/blitnoi/_bundle_assets/launch
targets=("$@")
[ ${#targets[@]} -eq 0 ] && targets=(linux windows)
# Stripped: the launcher goes into every bundle.
export CARGO_PROFILE_RELEASE_STRIP=symbols
for target in "${targets[@]}"; do
  case "$target" in
    linux)
      cargo build --release -p blitnoi-launch --target x86_64-unknown-linux-musl
      out="$(cargo metadata --format-version 1 --no-deps \
        | python3 -c 'import json, sys; print(json.load(sys.stdin)["target_directory"])')"
      mkdir -p "$ASSETS/x86_64-unknown-linux-gnu"
      cp "$out/x86_64-unknown-linux-musl/release/blitnoi-launch" "$ASSETS/x86_64-unknown-linux-gnu/"
      ;;
    windows)
      out="$ASSETS/x86_64-pc-windows-msvc"
      release=target/cross/x86_64-pc-windows-gnu/release
      mkdir -p "$out"
      scripts/docker/run-windows.sh cargo build --release -p blitnoi-launch \
        --target x86_64-pc-windows-gnu
      cp "$release/blitnoi-launch.exe" "$out/"
      scripts/docker/run-windows.sh cargo build --release -p blitnoi-launch \
        --target x86_64-pc-windows-gnu --features window
      cp "$release/blitnoi-launch.exe" "$out/blitnoi-launch-window.exe"
      loader="$(cargo metadata --format-version 1 --filter-platform x86_64-pc-windows-gnu \
        --manifest-path crates/blitnoi-launch/Cargo.toml --features window \
        | python3 -c 'import json, sys, pathlib
for p in json.load(sys.stdin)["packages"]:
    if p["name"] == "webview2-com-sys":
        print(pathlib.Path(p["manifest_path"]).parent / "x64" / "WebView2Loader.dll")')"
      cp "$loader" "$out/WebView2Loader.dll"
      cp crates/blitnoi-launch/WebView2-LICENSE.txt "$out/"
      ;;
    *)
      echo "unknown target $target: linux or windows" >&2
      exit 2
      ;;
  esac
done
ls -l "$ASSETS"/*/
