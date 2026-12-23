#!/usr/bin/env bash
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
#
# Builds the browser wheel of blitnoi (docs/specs/wasm_spike.md): the native
# module without the server, for Pyodide, and puts it where `blitnoi pack`
# finds it, python/blitnoi/_browser_assets/wheels/.
#
# Needs, once:
#   - Python 3.14 on the host, the version of the Pyodide release;
#   - a venv with pyodide-build, and the cross-build environment:
#       uv venv -p 3.14 .venv-pyodide && uv pip install -p .venv-pyodide/bin/python pyodide-build
#       .venv-pyodide/bin/pyodide xbuildenv install 314.0.7
#   - Emscripten 5.0.3, the version that release pins:
#       git clone --depth 1 https://github.com/emscripten-core/emsdk ../emsdk
#       (cd ../emsdk && ./emsdk install 5.0.3 && ./emsdk activate 5.0.3)
#   - the Rust target: rustup target add wasm32-unknown-emscripten
#
# Usage: scripts/build-wasm-wheel.sh [PYODIDE_VENV] [EMSDK]
set -euo pipefail
cd "$(dirname "$0")/.."
VENV="${1:-.venv-pyodide}"
EMSDK="${2:-../emsdk}"
export PATH="$EMSDK/upstream/emscripten:$PATH"
rm -rf dist/wasm
# pyodide build makes its output folder, but not the folders above it: a
# fresh checkout has no dist/.
mkdir -p dist
# The package takes in the wheels folder (pyproject.toml): emptied first,
# the browser wheel does not carry the one of the build before
rm -f python/blitnoi/_browser_assets/wheels/blitnoi-*.whl
"$VENV/bin/pyodide" build -o dist/wasm -C build-args=--no-default-features
mkdir -p python/blitnoi/_browser_assets/wheels
cp dist/wasm/blitnoi-*wasm32.whl python/blitnoi/_browser_assets/wheels/
ls -l python/blitnoi/_browser_assets/wheels/
