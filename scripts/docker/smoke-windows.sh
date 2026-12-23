#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# Runs a Windows bundle of `blitnoi bundle` under Wine, in the container of
# windows.Dockerfile: its launcher must start the server, which must answer
# its health check and serve the page, then stop once idle, the launcher
# with it (docs/specs/speci_issue_1370.md, acceptance criteria 1 and 8).
# Wine is not Windows: this catches what a cross-build breaks, not all a
# Windows machine would.
#
# Usage: scripts/docker/smoke-windows.sh BUNDLE_FOLDER | BUNDLE.exe
set -euo pipefail
cd "$(dirname "$0")/../.."
bundle="$(realpath "$1")"
docker build -q -t blitnoi-cross-windows -f scripts/docker/windows.Dockerfile scripts/docker >/dev/null
# A folder is mounted as /bundle, a single file in it.
mount="/bundle"
[ -f "$bundle" ] && mount="/bundle/$(basename "$bundle")"
exec docker run --rm -v "$bundle:$mount:ro" blitnoi-cross-windows bash -c '
  set -euo pipefail
  cp -r /bundle /tmp/app
  launcher=$(ls /tmp/app/*.exe | head -1)
  cd /tmp
  started=$(date +%s)
  xvfb-run -a wine "$launcher" &
  pid=$!
  # Beside the launcher, or where a single file unpacked.
  log=
  for _ in $(seq 120); do
    log=$(find /tmp/app /wine/drive_c/users -name bundle.log 2>/dev/null | head -1)
    [ -n "$log" ] && grep -q "^BLITNOI-URL " "$log" 2>/dev/null && break
    sleep 1
  done
  if ! grep -q "^BLITNOI-URL " "$log" 2>/dev/null; then
    echo "FAIL: no URL within 120 s"; cat "$log" 2>/dev/null; exit 1
  fi
  url=$(grep "^BLITNOI-URL " "$log" | head -1 | cut -d" " -f2 | tr -d "\r")
  echo "started in $(( $(date +%s) - started )) s at $url"
  health=$(curl -s "$url/_stcore/health")
  [ "$health" = ok ] || { echo "FAIL: health said [$health]"; cat "$log"; exit 1; }
  curl -s "$url/" | grep -q "<div id=\"root\"" || { echo "FAIL: no page"; exit 1; }
  echo "health ok, page served"
  for _ in $(seq 90); do
    kill -0 $pid 2>/dev/null || break
    sleep 1
  done
  if kill -0 $pid 2>/dev/null; then echo "FAIL: still running"; tail "$log"; exit 1; fi
  wait $pid && code=0 || code=$?
  echo "stopped once idle, exit code $code:"; grep -i "stopped" "$log"
  grep -q "Blitnoï app" "$log" || { echo "FAIL: the log is not UTF-8"; exit 1; }
'
