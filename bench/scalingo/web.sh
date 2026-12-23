#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# The web process of a benchmark deployment (bench/scalingo/deploy.py): the
# app BENCH_APP of bench/apps, under /BENCH_APP, served by the package that
# `package` names, with the options of the local benchmarks, which deploy.py
# wrote in `server-options`, one per line.
set -euo pipefail
app="${BENCH_APP:-hello}"
[[ "$app" =~ ^[a-z0-9_]+$ && -f "apps/$app.py" ]] || { echo "no app $app" >&2; exit 1; }
mapfile -t options < server-options
exec python -m "$(cat package)" run "apps/$app.py" \
    --server.address 0.0.0.0 \
    --server.port "${PORT:?}" \
    --server.baseUrlPath "$app" \
    "${options[@]}"
