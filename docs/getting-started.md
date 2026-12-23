# Getting started

Blitnoï runs Streamlit apps on a Rust runtime: the same API and the same
page, and a server that serves many more viewers. What a script can do is
[Streamlit's documentation](https://docs.streamlit.io); this guide covers
what is Blitnoï's: installing it, running and testing an app, free-threaded
Python, and moving an app over.

## Install

```bash
pip install blitnoi
```

It takes Python 3.11 to 3.15, on Linux, macOS or Windows, and installs the
packages of Streamlit's that Blitnoï uses: pandas, NumPy, PyArrow, Altair and
Pillow. Extras add the others, as Streamlit's do: `testing` for `AppTest`,
`app` for an `st.App` with routes, `auth` for `st.login`, `charts`, `sql`, and
`all`, as in `pip install "blitnoi[all]"`.

To work on Blitnoï itself, build it from a checkout, which needs a recent
stable Rust toolchain, [uv](https://docs.astral.sh/uv/), and Node 24.21.0
with its `corepack` for the frontend ([Building from source](building.md)):

```bash
git clone https://github.com/meedia-ai/blitnoi.git
cd blitnoi
uv sync                                       # builds the Rust extension
python3 scripts/build-session-frontend.py     # builds the frontend from Streamlit's sources
```

In a checkout, `uv run` goes before the commands of this guide.

## Run an app

```python
# app.py
import blitnoi as bn

bn.title("Hello, Blitnoï")
bn.markdown("This app runs on the **Blitnoï** runtime.")
n = bn.slider("How many?", 1, 10, 3)
bn.write("You picked", n, "and its square is", n * n)
if bn.button("Celebrate"):
    bn.write("Well done!")
```

```bash
blitnoi run app.py
```

Then open http://localhost:8501. Like `streamlit run`, `blitnoi run` listens on
all interfaces by default, reads `.streamlit/config.toml` files and
`STREAMLIT_*` environment variables, and takes every config option as a
flag, such as `--server.port 8502`; arguments after `--` are passed to the
script.

[`examples/`](../examples/README.md) has apps written for Streamlit, and a
script that serves one on Streamlit and on Blitnoï side by side:

```bash
uv run python examples/compare.py dashboard.py
```

### On free-threaded Python

With a free-threaded interpreter (Python 3.15t), the scripts of several
users run in parallel, as many at once as there are cores, instead of one at
a time. The same sources build for it, and the wheel installs with pip, without
the `fast` extra. On Linux x86_64, this script downloads CPython 3.15.0t, then
installs Blitnoï from the checkout, with the packages it needs from PyPI:

```bash
scripts/make-venv315t.sh
.venv315t/bin/blitnoi run app.py
```

Python 3.14t runs Blitnoï too, but does not hold under load: its threads
queue on the lock the interpreter takes when an attribute lookup misses its
type cache. In the ramp-up benchmark, it served 300 to 400 users where
3.15t served all 1,000 ([bench/README.md](../bench/README.md#setup)).

This mode is opt-in. The libraries the app imports must support free
threading, or the interpreter turns its lock back on, and Blitnoï runs as
with a regular interpreter. Scripts that share mutable objects between
sessions, such as module globals or `st.cache_resource` objects, then really
run at the same time: what the lock made unlikely, such as two sessions
changing one list, can happen. `PYTHON_GIL=1` turns the lock back on for an
app that is not ready.

## Test an app

Streamlit's `AppTest` is there as `blitnoi.testing.v1.AppTest`, with what
Blitnoï's extensions add to it, such as `at.local_storage`, `at.resume()`
or `at.export()`:

```python
# test_app.py
from blitnoi.testing.v1 import AppTest


def test_square():
    at = AppTest.from_file("app.py").run()
    at.slider[0].set_value(4).run()
    assert at.markdown[-1].value == "You picked `4` and its square is `16`"
```

## Build with an AI agent

```bash
uv run blitnoi skills          # .agents/skills/ and .claude/skills/ of the project
uv run blitnoi skills --global # once, for every project
```

`blitnoi skills` installs `developing-with-blitnoi`: Streamlit's skill for AI
agents, adapted to Blitnoï (`import blitnoi as st`, `blitnoi run`), with a
reference of Blitnoï's extensions that tells which one to use instead of which
workaround. The agent reads the current API with `blitnoi docs st.<command>`
and `blitnoi docs bn.ext.<name>`, and the options with `blitnoi config show`.
[`llms.txt`](../llms.txt) indexes this documentation for the tools that
read one.

The page offers the same install, as Streamlit's does: when the app runs
locally, not headless, for a browser on the same machine, with an AI agent
installed (`~/.claude`, `~/.agents`, `~/.cursor`...) and without the skill,
a card proposes to install it and, once closed, a callout under the first
error of the framework does. Install does what `blitnoi skills` does, in the project of
the app's script; "Don't show again" writes
`~/.streamlit/.skills_nudge_dismissed`, which Streamlit reads too.
`logger.hideWelcomeMessage` turns the offer off.

## Migrating an existing app

```bash
uv run blitnoi run streamlit_app.py
```

Under `blitnoi run`, `import streamlit` gives Blitnoï: the app runs as it is,
and so do the packages of components it imports
([specification](specs/streamlit_imports.md)). To use Blitnoï's extensions,
and for the tests, whose `AppTest` does not alias, name Blitnoï:

```bash
grep -rl "import streamlit as st" . | xargs sed -i 's/import streamlit as st/import blitnoi as st/'
grep -rl "streamlit.testing" . | xargs sed -i 's/streamlit\.testing/blitnoi.testing/'
```

[Compatibility](compatibility.md) lists what differs.
