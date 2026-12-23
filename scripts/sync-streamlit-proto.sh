#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# Vendor Streamlit's protobuf definitions into crates/blitnoi-proto/proto.
#
# Usage: scripts/sync-streamlit-proto.sh <streamlit-tag>
#
# The frontend bundle must come from the same Streamlit release, since both
# sides of the wire protocol have to agree.
set -euo pipefail

tag="${1:?usage: $0 <streamlit-tag>}"
repo="https://github.com/streamlit/streamlit"
root="$(cd "$(dirname "$0")/.." && pwd)"
dest="$root/crates/blitnoi-proto/proto"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$tag" \
    --filter=blob:none --sparse "$repo.git" "$tmp"
git -C "$tmp" sparse-checkout set proto/streamlit/proto
commit="$(git -C "$tmp" rev-parse HEAD)"

# Only Streamlit's tree is replaced: "$dest/blitnoi" holds Blitnoï's own protos.
rm -rf "$dest/streamlit"
mkdir -p "$dest/streamlit/proto"
cp "$tmp"/proto/streamlit/proto/*.proto "$dest/streamlit/proto/"

cat > "$dest/SOURCE" <<EOF
Unmodified copy of Streamlit's protobuf definitions.
Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026),
licensed under the Apache License, Version 2.0 (see each file's header).

repository: $repo
tag:        $tag
commit:     $commit
path:       proto/streamlit/proto

Regenerate with: scripts/sync-streamlit-proto.sh <streamlit-tag>
EOF

count="$(find "$dest/streamlit/proto" -name '*.proto' | wc -l)"
echo "Vendored $count .proto files from Streamlit $tag ($commit)"
