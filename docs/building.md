# Building from source

Blitnoï is a Rust runtime with a Python package on top, built with
[maturin](https://www.maturin.rs). This page builds it from a checkout, and
builds the wheels it installs from.

## From a checkout

Requirements: a recent stable Rust toolchain, Python 3.11 to 3.15,
[uv](https://docs.astral.sh/uv/), and, for the frontend, Node at the
version `frontend/SOURCE` names (`NODE_VERSION`, 24.21.0) with its
`corepack`, which provides yarn.

```bash
git clone https://github.com/meedia-ai/blitnoi.git
cd blitnoi
uv sync                                       # creates .venv, builds the extension
python3 scripts/build-session-frontend.py     # builds the frontend from Streamlit's sources
uv run pytest
```

`scripts/build-session-frontend.py` downloads the source archive of the
Streamlit release `frontend/SOURCE` pins and checks its SHA-256, applies the
patches `frontend/patches/series` lists, installs the frontend's packages
with yarn and builds it into `frontend/build-session`. It stops when `node`
is not at `NODE_VERSION` or `corepack yarn` not at `YARN_VERSION`, and it
leaves the global Node installation as it is. `blitnoi run` stops with a
message naming the script until the frontend is built.

`uv sync` builds the Rust extension in release mode with
[maturin](https://www.maturin.rs), and `uv run` rebuilds it whenever Rust
sources or manifests change.

Without uv, the same works with pip:

```bash
python -m venv .venv && source .venv/bin/activate
pip install maturin pytest
maturin develop --release
pytest
```

## A wheel

A wheel installs Blitnoï without a checkout, with the frontend in it:
`scripts/build-wheel.py` builds `frontend/build-session` first when it is
missing or was built from other pins or patches, which needs Node as above.
`pip install blitnoi` installs the published wheels; these are local builds.

```bash
uv run scripts/build-wheel.py                          # for the Python of .venv
uv run scripts/build-wheel.py -i .venv315t/bin/python  # for free-threaded 3.15t
pip install dist/blitnoi-0.31.0-cp313-*.whl            # in any environment
```

On Python with its interpreter lock, add the `fast` extra, orjson, which
writes Blitnoï's own JSON faster: `pip install "$(ls
dist/blitnoi-0.31.0-cp313-*.whl)[fast]"`. Free-threaded Python cannot take
it, orjson refuses to build there, and Blitnoï then uses the standard
library's `json`.

The wheel carries the launchers of `blitnoi bundle`
([The app as an executable](bundle.md)): the Linux one is built with it, as
a static binary, which needs the Rust target once (`rustup target add
x86_64-unknown-linux-musl`); the Windows ones come from
`scripts/build-launcher.sh windows`, with Docker.

It installs the packages of Streamlit's that Blitnoï uses: pandas, NumPy,
PyArrow, Altair and Pillow. Extras add the others, as Streamlit's do:
`testing` for `AppTest`, `app` for an `st.App` with routes, `auth` for
`st.login`, `charts`, `sql`, and `all`.

## A release

`.github/workflows/release.yml` builds what a release publishes: the wheels
for Linux (x86_64 and aarch64, glibc 2.28 or later), macOS (Intel and Apple
silicon) and Windows (x86_64), each for Python 3.11 to 3.15 and
free-threaded 3.14t and 3.15t, and the sdist. The frontend, the launchers
of `blitnoi bundle` and the browser wheel of `blitnoi pack` are built once,
on Linux, and go in every wheel; each wheel is installed and started on the
platform it was built on (`scripts/smoke-wheel.py`) before anything is
published.

A rehearsal publishes nothing: run the workflow by hand, from the Actions
tab or with `gh workflow run release.yml`, and take the wheels from the
run's artifacts.

Publishing is set up once:

1. On PyPI, a trusted publisher for the project `blitnoi`: the repository
   `meedia-ai/blitnoi`, the workflow `release.yml` and the environment
   `pypi` (a pending publisher, until the first release creates the
   project). No token is stored anywhere.
2. On GitHub, the environment `pypi` (Settings > Environments), and the
   repository variable `PYPI_PUBLISH` set to `true` (Settings > Secrets and
   variables > Actions > Variables). Without the variable, a tag builds and
   checks everything, and publishes nothing.

Then a release is a tag:

1. The version is the workspace's, in `Cargo.toml`; `Cargo.lock`, the
   section of `CHANGELOG.md` and the file names this page and
   [The app as an executable](bundle.md) show follow it. `README.md` is
   the project's page on PyPI too, which resolves no relative link: its
   links are whole addresses.
2. Once the CI passes on `main`, push the tag `vX.Y.Z` of that commit:
   `git tag v0.31.0 && git push origin v0.31.0`. The workflow refuses a tag
   that is not the version of `Cargo.toml`.
3. The workflow publishes the wheels and the sdist on PyPI, then makes the
   GitHub release, with the same files and a link to the changelog.

A version PyPI holds cannot be published again: a mistake found after the
tag takes a new version.
