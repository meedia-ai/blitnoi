#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# Fetch the apps of Streamlit's end-to-end tests into compat/streamlit-e2e,
# for compat/run_e2e.py and compat/run_playwright.py.
#
# Usage: scripts/fetch-streamlit-e2e.sh
#
# They come from the Streamlit release whose protos are vendored
# (crates/blitnoi-proto/proto/SOURCE), without their screenshots.
set -euo pipefail

repo="https://github.com/streamlit/streamlit"
root="$(cd "$(dirname "$0")/.." && pwd)"
tag="$(sed -n 's/^tag:[[:space:]]*//p' "$root/crates/blitnoi-proto/proto/SOURCE")"
dest="$root/compat/streamlit-e2e"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$tag" \
    --filter=blob:none --no-checkout "$repo.git" "$tmp"
git -C "$tmp" sparse-checkout set --no-cone \
    '/LICENSE' '/e2e_playwright/' '!/e2e_playwright/**/__snapshots__/'
git -C "$tmp" -c advice.detachedHead=false checkout --quiet
commit="$(git -C "$tmp" rev-parse HEAD)"

rm -rf "$dest"
mkdir -p "$dest"
cp -r "$tmp/e2e_playwright" "$tmp/LICENSE" "$dest/"

cat > "$dest/SOURCE" <<EOF
Unmodified copy of the apps of Streamlit's end-to-end tests, without their
screenshots.
Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026),
licensed under the Apache License, Version 2.0 (see LICENSE).

repository: $repo
tag:        $tag
commit:     $commit
path:       e2e_playwright

Fetch again with: scripts/fetch-streamlit-e2e.sh
EOF

count="$(find "$dest/e2e_playwright" -name '*_test.py' | wc -l)"
echo "Fetched the $count end-to-end tests of Streamlit $tag ($commit)"
