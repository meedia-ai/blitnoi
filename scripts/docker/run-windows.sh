#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# Runs a command in the container of windows.Dockerfile, built first if
# needed, with the checkout at /src, cargo's registry shared with the host
# and cargo's output in target/cross.
#
# Usage: scripts/docker/run-windows.sh COMMAND [ARGS...]
set -euo pipefail
cd "$(dirname "$0")/../.."
IMAGE=blitnoi-cross-windows
docker build -q -t "$IMAGE" -f scripts/docker/windows.Dockerfile scripts/docker >/dev/null
mkdir -p "${CARGO_HOME:-$HOME/.cargo}/registry"
exec docker run --rm -u "$(id -u):$(id -g)" \
  -e HOME=/tmp -e CARGO_HOME=/cargo -e CARGO_TARGET_DIR=/src/target/cross \
  -e CARGO_PROFILE_RELEASE_STRIP \
  -v "${CARGO_HOME:-$HOME/.cargo}/registry:/cargo/registry" \
  -v "$PWD:/src" -w /src "$IMAGE" "$@"
