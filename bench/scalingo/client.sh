#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# Runs one benchmark in a one-off container of the client app
# (bench/scalingo/deploy.py --client), in the region of the deployments, so
# that the simulated users are not limited by the connection of the machine
# that drives the run. Prints `=== BENCHMARK`, the benchmark's tables, then
# each JSON result after a line `=== RESULT <file name>`, which
# bench/run_all.py reads.
set -euo pipefail
export BLITNOI_BENCH_REMOTE="$PWD/targets.json"
export BLITNOI_BENCH_RESULTS_DIR=/tmp/results
# Where the benchmark's output starts, after what the container prints.
echo "=== BENCHMARK"
python "bench/$1" "${@:2}"
for result in "$BLITNOI_BENCH_RESULTS_DIR"/*.json; do
    echo "=== RESULT $(basename "$result")"
    cat "$result"
    echo
done
