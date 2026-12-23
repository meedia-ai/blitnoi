# Contributing

Blitnoï is at an early stage, and design discussions are as valuable as code.
Useful contributions right now:

- Streamlit apps that are slow or use a lot of memory, to add to the benchmark
  and compatibility corpus.
- Reports of Streamlit behavior that is subtle or undocumented.
- Work on the Rust crates or the Python API layer.

All code, comments, commit messages and documentation are written in English.

Before submitting a pull request:

```bash
scripts/check.sh   # cargo fmt, clippy, test, audit and deny; --msrv adds the oldest Rust
uv run pytest
uv run ruff format --check . && uv run ruff check .
uv run pylint python/blitnoi tests bench examples scripts
uv run mypy
uv run ty check
```

`rust-toolchain.toml` pins the toolchain the lints are held to, which
rustup installs on first use; a newer clippy brings new lints, which a
change of its own adopts. Building needs no more than the `rust-version`
of `Cargo.toml`, which `scripts/check.sh --msrv` checks. The extension's
Rust tests link libpython: `scripts/check.sh` points `PYO3_PYTHON` at
`.venv`'s interpreter; a bare `cargo test` takes the first `python3` of
the `PATH`, which may have no library to link.

`[workspace.lints]` in `Cargo.toml` holds the Rust code to clippy's
pedantic and nursery groups, most of its restriction lints and rustc's
stricter ones. Arithmetic that can overflow is checked where its operands
come from a client or a file, saturating for counters, and carries an
`#[expect(..., reason = "...")]` naming the invariant where the bounds
already hold; `#[allow]` stays for the generated protobuf code and the
crate-wide exceptions of the benches and integration tests.

Ruff formats the Python code; black is not used, since it formats some
expressions otherwise and moves `# noqa` comments off the lines they apply to.
The dev group pins a recent ruff: newer versions add rules. `pyproject.toml`
configures ruff, pylint, mypy and ty, and all four report nothing. Ruff selects
every rule, less the ones `[tool.ruff.lint]` lists with the reason for each;
pylint loads its optional checkers; mypy is strict, and each `type: ignore`
names its code. Where a line departs from a rule on purpose, its `# noqa` or `#
pylint: disable-next` says why. A path an app passes keeps `open()` and
`os.path`: `Path("")` is the current directory, where `open("")` fails as
Streamlit's does. What pylint cannot infer — the members of the compiled
modules and of pyarrow.compute, what `AppTest` finds on a page, classes that
fill their `__slots__` with `setattr` — is set in `[tool.pylint]` where a
module or a class is the cause, and carries a `# pylint: disable-next` where
one line is. mypy checks `python/blitnoi`; the protobuf modules and the
libraries without stubs are `Any` to it. ty checks the same files a second
time, and `scripts` and `compat`: it reads the libraries' own types where mypy sees `Any`, so a line that
departs from them on purpose carries a `# ty: ignore[rule]` beside mypy's `#
type: ignore[code]`.

Ruff also runs bandit's checks (`S`) over the package. Each place that does
what they flag on purpose — running the app's script, unpickling a signed
entry, starting a process with fixed arguments — carries a `# noqa: S...`
with the reason; `uvx bandit -r python/blitnoi -x python/blitnoi/proto -ll`
lists the same places.

`cargo audit` reads its settings from `.cargo/audit.toml`, which names the
advisories that cannot go yet and what brings each one. `cargo deny`
reads `deny.toml`: the same advisories, the licenses
`THIRD-PARTY-LICENSES` lists, crates.io as the only source, and the
crates locked at several versions, which it reports without refusing.

Changes that may affect performance should come with a run of the
[benchmarks](../bench/README.md).

## The types of the commands

What a command returns by its arguments is in `python/blitnoi/_overloads.pyi`,
which only the type checkers and the editors read.
`uv run scripts/generate-overloads.py` writes it from Streamlit's overloads
and Blitnoï's signatures: run it after changing the parameters of one of these
commands, or moving to a new Streamlit release. `tests/test_lazy_types.py`
fails when it is not up to date.

## Copyright headers

Every source file starts with its copyright, after the `#!` line of a script:

```python
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
```

A file that takes code from Streamlit, a test included, keeps Streamlit's
copyright above meeDIA's, with the notice of the license, and names what it
adapts, as `python/blitnoi/_layouts.py` does. The scripts that generate files
write their headers. Files copied from Streamlit as they are, its protobuf
definitions and its skill's, stay as they are: [NOTICE](../NOTICE) lists them.
`tests/test_licenses.py` checks all of it.

## The documentation

The site is built from `docs/` with [MkDocs](https://www.mkdocs.org) and
[Material for MkDocs](https://squidfunk.github.io/mkdocs-material/)
(`mkdocs.yml`), in an environment of its own:

```bash
uv run --isolated --only-group docs mkdocs serve           # http://127.0.0.1:8000
uv run --isolated --only-group docs mkdocs build --strict  # into site/
```

The build is strict: a link to a page or an anchor that does not exist fails
it, and the CI runs it (`.github/workflows/docs.yml`). The website serves the
site at [blitnoi.dev/docs](https://blitnoi.dev/docs/), built from `main` again
at each push. Pages link to the rest of the repository with relative paths, as
on the forge; `scripts/mkdocs_hooks.py` points those links at GitHub. The site
documents only what is Blitnoï's: what Streamlit does is [Streamlit's
documentation](https://docs.streamlit.io). A page goes in the user guide when
it helps write, run or deploy an app, and in the developer guide when it tells
how Blitnoï is built; `nav` in `mkdocs.yml` places it.

## Project layout

```
blitnoi/
├── crates/
│   ├── blitnoi-server/     # HTTP/WebSocket server, sessions, script runs
│   ├── blitnoi-py/         # PyO3 bindings, Python script runner, blitnoi run
│   ├── blitnoi-auth/       # password hashing and the LDAP client of the sign-in providers
│   ├── blitnoi-proto/      # Streamlit protobuf definitions (prost)
│   ├── blitnoi-delta/      # what a rerun changed on the page, snapshots, recovery
│   ├── blitnoi-cache/      # shared cache and shared state: Redis, object storage
│   ├── blitnoi-storage/    # object storage and its runtime
│   └── blitnoi-launch/     # the launcher of `blitnoi bundle`
├── python/
│   └── blitnoi/            # public Python API, mirrors the streamlit namespace
│       └── proto/         # Python protobuf modules for AppTest, exports and the agent API (generated)
├── frontend/              # the Streamlit release pinned in frontend/SOURCE, the
│                          # source patches (patches/series) and the built frontend
├── scripts/               # pin Streamlit, build the frontend from its sources,
│                          # sync protos and icon names; generate the Python
│                          # protobuf modules, the config options and the docstrings
├── bench/                 # benchmarks against Streamlit
├── examples/              # example apps, to run on Streamlit and blitnoi side by side
├── tests/                 # Python tests, including parity with Streamlit
├── compat/                # runs Streamlit's end-to-end apps on both
├── docs/                  # documentation and specifications
├── Cargo.toml             # Rust workspace
└── pyproject.toml         # Python package, built with maturin
```
