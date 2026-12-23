#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# Makes .venv315t: Blitnoï on free-threaded CPython 3.15, for the benchmarks
# and for apps without the interpreter lock (see "On free-threaded Python"
# in the main README).
#
# CPython 3.15.0 from python-build-standalone, checked against its SHA-256
# and kept in .python315t/<release>, then Blitnoï and its dependencies, from
# PyPI, which has free-threaded wheels of numpy, pandas, pyarrow and pillow
# for 3.15. Not `uv sync --python 3.15t`: the dev group takes orjson, which
# refuses to build for free-threaded Python; without it, Blitnoï writes JSON
# with the standard library.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
RELEASE=20261009
ARCHIVE=cpython-3.15.0+$RELEASE-x86_64-unknown-linux-gnu-freethreaded-install_only.tar.gz
SHA256=88fb6ffad27ffb5d26acf3e1ffedf446947b216a950e7be12d78e0a19bf67b48
PYTHON_DIR=$ROOT/.python315t/$RELEASE
VENV=$ROOT/.venv315t

if [ "$(uname -sm)" != "Linux x86_64" ]; then
  echo "This script installs the Linux x86_64 build of CPython 3.15t." >&2
  exit 1
fi
if [ ! -x "$PYTHON_DIR/python/bin/python3.15t" ]; then
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  curl -fsSL -o "$tmp/$ARCHIVE" \
    "https://github.com/astral-sh/python-build-standalone/releases/download/$RELEASE/${ARCHIVE//+/%2B}"
  echo "$SHA256  $tmp/$ARCHIVE" | sha256sum --check --quiet
  mkdir -p "$PYTHON_DIR"
  tar -xzf "$tmp/$ARCHIVE" -C "$PYTHON_DIR"
fi

uv venv --clear --python "$PYTHON_DIR/python/bin/python3.15t" "$VENV"
# In release mode, as uv sync builds it: the benchmarks refuse a debug build.
uv pip install --python "$VENV" -e "$ROOT[testing]"
"$VENV/bin/python" -c "
import sys
from blitnoi import _blitnoi
assert not sys._is_gil_enabled() and not _blitnoi.DEBUG_BUILD
print('blitnoi on CPython', sys.version.split()[0], 'without the interpreter lock')
"
