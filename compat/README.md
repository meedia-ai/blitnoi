# Compatibility with Streamlit's apps

[`run_e2e.py`](run_e2e.py) runs the apps of Streamlit's own end-to-end
tests, or popular open-source apps, with Streamlit and with Blitnoï, and
compares what the browser receives on each app's first run, protobuf by
protobuf.

```sh
uv sync --all-groups                    # the packages the apps use (compat group)
scripts/fetch-streamlit-e2e.sh          # once: the apps, into compat/streamlit-e2e/
uv run compat/run_e2e.py                # every app
uv run compat/run_e2e.py st_button.py   # some apps
```

The apps come from the Streamlit release whose protos are vendored
(`crates/blitnoi-proto/proto/SOURCE`), without their screenshots. They run
from their directory with the flags of Streamlit's tests.

## Popular apps

With `--corpus apps`, the script runs the popular open-source apps of
[`corpus.toml`](corpus.toml) instead: an example of each API from
Streamlit's documentation, the demos of Streamlit's releases that still run
on the current release, Streamlit's demos and templates, and community apps.
They are permissively licensed and need no API key, secret or paid service.

```sh
scripts/fetch-corpus.py                                  # once: into compat/corpus/
uv run compat/run_e2e.py --corpus apps                   # every app
uv run compat/run_e2e.py --corpus apps demo-todo/streamlit_app.py
```

Each repository is fetched at the commit `corpus.toml` names, with a
`SOURCE` file that says where it comes from. Apps are named
`<repository>/<script>`, and run from the root of their repository, as on
Streamlit Community Cloud, with the flags of a deployed app. The
repositories whose apps write files (`fresh`) are copied again before each
run. A few apps download small public files as they run.

## Streamlit's end-to-end tests

[`run_playwright.py`](run_playwright.py) runs the tests themselves, the
Playwright `*_test.py` files of the same release, against `blitnoi run`: the
clicks, typing, uploads, edits, reruns and reconnections Streamlit checks
in Chromium, which the comparison above does not replay. The tests run
unchanged, against Blitnoï's frontend and its session protocol; screenshots
are not compared, since Streamlit's are not fetched and show its name where
Blitnoï's show Blitnoï's.

```sh
scripts/fetch-streamlit-e2e.sh          # once, as above
PLAYWRIGHT_HOST_PLATFORM_OVERRIDE=ubuntu24.04-x64 \
uv run --no-sync --with "pytest<9" --with pytest-playwright --with pixelmatch \
    --with pytest-rerunfailures --with pytest-timeout --with pytest-xdist \
    --with psutil --with requests \
    compat/run_playwright.py -n 6
```

A run takes about 2,260 tests in half an hour with six workers on an idle
machine; a loaded one turns timeouts into failures, so rerun the
failures with `-n 1` before reading them. Pytest 9 refuses the marks
Streamlit's fixtures carry, hence `pytest<9`; the runner sets an English
locale, which the date pickers' tests expect. The failures
[`playwright-expected.toml`](playwright-expected.toml) lists are expected,
each with its reason; the runner prints the others, and the listed tests
that passed, and fails if there is any. Results go to
`compat/results/playwright/blitnoi/`, or to the directory `--name` names.

## Packages of components

[`run_components.py`](run_components.py) runs the apps of
[`components/`](components), one popular package of custom components each,
with Streamlit and with `blitnoi run`, and compares in Chromium what the page
shows: the run's end, the exceptions, the iframes of the components and how
much each one's document holds, and the values the components send back.

```sh
uv sync --group components --group browser
uv run compat/run_components.py               # every app
uv run compat/run_components.py option_menu   # some apps
```

Results go to `compat/results/components/components.json`. On 2026-10-02,
18 of 19 the same; streamlit-webrtc needs Streamlit's sessions
([`import streamlit` under `blitnoi run`](../docs/specs/streamlit_imports.md)).

## How apps are compared

For each app, the script:

1. runs it with Streamlit, then with Blitnoï, then with Streamlit again, one
   after the other, from the same files: Blitnoï runs them through
   [`as_streamlit.py`](as_streamlit.py), where `streamlit` imports as Blitnoï,
   so that paths, and the IDs made from them, are the same; Streamlit runs
   through [`blitnoized_streamlit.py`](blitnoized_streamlit.py), whose page
   names Blitnoï where Streamlit names itself, as Blitnoï's does
   ([policy, P-4](../docs/specs/extensions_policy.md));
2. compares the elements, the page messages (page config, navigation, logo)
   and how the run ended, leaving out the elements on which Streamlit's
   sessions do not agree, such as times and random data;
3. when Blitnoï differs, runs the app with Streamlit up to three more times,
   each with a hash seed of its own, so that what Streamlit itself does not
   repeat, such as a duration or the order of a set, is left out too;
4. in each session, after the first run, has one interaction with each
   widget of that run, up to `--interactions` (20 by default), and compares
   the run that follows each one in the same way;
5. in multipage apps, then shows each other page of the navigation, hidden
   ones included, and has the same interactions with its widgets.

Exceptions keep only the frames of the apps, since the other frames are each
framework's own, and Blitnoï's errors are named as Streamlit's.

Apps are not run when they import what Blitnoï does not have, such as
Streamlit's internal modules, or a package that is not installed, or when
they look Streamlit's internal modules up by name (`INTERNALS`).

Results go to `compat/results/e2e/` (`compat/results/apps/` for the popular
apps): `e2e.json` (`apps.json`) with each app's result, a diff for each app
that differs in `diffs/`, and the servers' output in `logs/`.
Each app is one of:

- **same**: the browser gets the same page;
- **different**: it does not, and `diffs/` shows how;
- **Blitnoï failed**: Blitnoï did not start or lost the connection;
- **not comparable**: Streamlit did not finish the run in time;
- **not run**: the app imports what Blitnoï or the environment lacks.

An interaction is what a user does with a widget: a click, another option,
the other state of a checkbox, a number one step up, some text. As in the
browser, a widget in a fragment reruns the fragment alone, and a form's
widgets are sent with its submit button only. The values need not be
realistic, since both frameworks get the same ones. Selections in dataframes
and charts are tried, and so are expanders, popovers and tabs that report
whether they are open. Widgets that take files, edits in data editors and
components are not. The tests' own
scenarios, which Playwright drives in a browser, are not replayed here:
`run_playwright.py` runs them.
