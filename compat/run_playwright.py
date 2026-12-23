#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Runs Streamlit's own end-to-end tests, its Playwright `*_test.py` files,
against Blitnoï: the apps are served by `blitnoi run`, with its frontend and
session protocol, and the tests' assertions run unchanged in the browser.

compat/run_e2e.py compares what the browser receives; this runs what
Streamlit checks the browser shows and does: clicks, typing, uploads, edits
in data editors, reruns, reconnections. It does not compare screenshots:
Streamlit's are not fetched, are platform-bound, and show Blitnoï's name
where Streamlit's shows its own, so `assert_snapshot` takes them and checks
nothing.

Fetch the tests first (scripts/fetch-streamlit-e2e.sh), then run:

    uv run --no-sync --with "pytest<9" --with pytest-playwright --with pixelmatch \\
        --with pytest-rerunfailures --with pytest-timeout --with pytest-xdist \\
        --with psutil --with requests \\
        compat/run_playwright.py [-n 4] [--name NAME] [st_button_test.py ...]
                                 [-- pytest args]

The tests are copied to compat/work/playwright/<name>/e2e_playwright,
where `conftest.py` gets the overrides below appended; `streamlit run`
becomes `compat/as_streamlit.py run`, with the same flags. Results go to
compat/results/playwright/<name>/: junit.xml, summary.json and the
pytest log; failures keep Playwright's traces and videos in test-results/.

The failures compat/playwright-expected.toml lists, with their reasons, are
expected; the script prints the others, and the expected failures that
passed, and fails when there is any of either.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

COMPAT = Path(__file__).resolve().parent
SOURCE = COMPAT / "streamlit-e2e" / "e2e_playwright"
AS_STREAMLIT = COMPAT / "as_streamlit.py"
EXPECTED = COMPAT / "playwright-expected.toml"

# Appended to the copy of Streamlit's conftest.py. Every server the tests
# start goes through AsyncSubprocess, `streamlit run` its first arguments.
OVERRIDES = '''

# region Blitnoï (compat/run_playwright.py)

import json as _blitnoi_json

_BLITNOI_COMMAND = _blitnoi_json.loads(os.environ["BLITNOI_E2E_COMMAND"])
_streamlit_subprocess_init = AsyncSubprocess.__init__


def _blitnoi_subprocess_init(self, args, cwd, env=None):
    if args[:2] == ["streamlit", "run"]:
        args = [*_BLITNOI_COMMAND, *args[1:]]
    _streamlit_subprocess_init(self, args, cwd, env)


AsyncSubprocess.__init__ = _blitnoi_subprocess_init


@pytest.fixture
def assert_snapshot() -> Generator[ImageCompareFunction, None, None]:
    """Takes no screenshots and compares none (compat/run_playwright.py)."""

    def compare(element, **kwargs) -> None:
        pass

    yield compare


@pytest.fixture(autouse=True)
def playwright_profiling() -> Generator[None, None, None]:
    """Profiles nothing: Streamlit's profiling writes each test's metrics
    to `.benchmarks/` at the root of the enclosing git repository, which is
    Blitnoï's (compat/run_playwright.py)."""
    yield


def _blitnoi_iframed_app():
    """`iframed_app`, whose Content-Security-Policy also allows Blitnoï's
    paths (docs/security.md): the patched scripts' folder and the session
    frontend's workers below `static/`, and the session protocol's socket and
    endpoints. Made from the fixture's own source, so it follows Streamlit's
    changes."""
    import ast as _ast
    from pathlib import Path as _Path

    text = _Path(__file__).read_text(encoding="utf-8")
    node = next(
        n
        for n in _ast.parse(text).body
        if isinstance(n, _ast.FunctionDef) and n.name == "iframed_app"
    )
    source = _ast.get_source_segment(text, node)
    for old, new in (
        (
            "connect-src {ws_stream_url}",
            "connect-src {ws_stream_url}"
            " {ws_scheme}://{split_app_url.netloc}{base_path}/_blitnoi/session"
            " {app_url_for_endpoints}/_blitnoi/",
        ),
        ("{app_url_for_endpoints}/static/js/;", "{app_url_for_endpoints}/static/;"),
        ("worker-src blob:;", "worker-src blob: {app_url_for_endpoints}/static/;"),
    ):
        assert source.count(old) == 1, old
        source = source.replace(old, new)
    namespace = dict(globals())
    exec(compile(source, __file__, "exec"), namespace)
    return pytest.fixture(namespace["iframed_app"])


iframed_app = _blitnoi_iframed_app()


# endregion
'''

# The Python of the tests may be another than the one serving the apps:
# serve them with the project's.
PROJECT_PYTHON = COMPAT.parent / ".venv" / "bin" / "python"


def prepare(name: str) -> Path:
    root = COMPAT / "work" / "playwright" / name
    tests = root / "e2e_playwright"
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(
        SOURCE,
        tests,
        ignore=shutil.ignore_patterns("__pycache__", "load_testing", "test-results"),
    )
    with (tests / "conftest.py").open("a", encoding="utf-8") as conftest:
        conftest.write(OVERRIDES)
    return tests


def _outside_tmp() -> Path:
    """The system's temporary folder, whatever TMPDIR the caller set."""
    for candidate in (Path("/tmp"), Path(tempfile.gettempdir())):
        if candidate.is_dir() and not any(
            (folder / marker).is_dir()
            for folder in (candidate, *candidate.parents)
            for marker in (".claude", ".agents")
        ):
            return candidate
    raise SystemExit("no temporary folder outside a .claude or .agents folder")


def root_home(name: str) -> Path:
    """An empty home for the run, made again each time."""
    home = COMPAT / "work" / "playwright" / name / "home"
    if home.exists():
        shutil.rmtree(home)
    home.mkdir(parents=True)
    return home


def test_id(case: ET.Element) -> str:
    """`dir/file_test.py::test_name`, without the parameters, or the file
    alone for an error collecting it."""
    classname = case.get("classname") or ""
    name = case.get("name") or ""
    if not classname:
        return name.replace(".", "/") + ".py"
    return f"{classname.replace('.', '/')}.py::{name.split('[')[0]}"


def expected_failures() -> dict[str, str]:
    """The tests or files expected to fail, and why."""
    expected = {}
    for entry in tomllib.loads(EXPECTED.read_text(encoding="utf-8"))["expected"]:
        for test in entry["tests"]:
            expected[test] = entry["reason"]
    return expected


def reason_for(test: str, expected: dict[str, str]) -> str | None:
    return expected.get(test) or expected.get(test.split("::", maxsplit=1)[0])


def summarize(junit: Path) -> dict:
    expected = expected_failures()
    outcomes: Counter[str] = Counter()
    failures: dict[str, str] = {}
    unexpected: dict[str, str] = {}
    passed: set[str] = set()
    for case in ET.parse(junit).iter("testcase"):
        test = test_id(case)
        for tag in ("failure", "error", "skipped"):
            node = case.find(tag)
            if node is not None:
                break
        else:
            tag, node = "passed", None
        if node is None or tag == "skipped":
            outcomes[tag] += 1
            if node is None:
                passed.add(test)
            continue
        message = (node.get("message") or node.text or "").strip()
        failures[test] = message.splitlines()[0][:300] if message else ""
        if reason_for(test, expected) is None:
            outcomes["unexpected"] += 1
            unexpected[test] = failures[test]
        else:
            outcomes["expected"] += 1

    # An entry is stale when tests it covers ran and none of them failed.
    def covers(entry: str, test: str) -> bool:
        return test == entry or (
            "::" not in entry and test.split("::", maxsplit=1)[0] == entry
        )

    stale = sorted(
        entry
        for entry in expected
        if any(covers(entry, test) for test in passed)
        and not any(covers(entry, test) for test in failures)
    )
    return {
        "outcomes": dict(outcomes),
        "unexpected": unexpected,
        "stale_expected": stale,
        "failures": failures,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--name", default="blitnoi", help="the run's directories' name")
    parser.add_argument("-n", "--workers", type=int, default=4)
    parser.add_argument("tests", nargs="*", help="test files, e.g. st_button_test.py")
    args, pytest_args = parser.parse_known_args()

    name = args.name
    tests = prepare(name)
    results = COMPAT / "results" / "playwright" / name
    results.mkdir(parents=True, exist_ok=True)
    # A home of the run's own: some tests install the agent skill, globally,
    # which must not reach the user's home (nor be found there by the tests
    # that offer it). The browsers stay where Playwright installed them.
    home = root_home(name)
    env = {
        **os.environ,
        "HOME": str(home),
        "PLAYWRIGHT_BROWSERS_PATH": os.environ.get(
            "PLAYWRIGHT_BROWSERS_PATH",
            str(Path.home() / ".cache" / "ms-playwright"),
        ),
        # The tests' temporary projects outside any folder with `.claude` or
        # `.agents`, such as a home or this repository: the skills tests
        # would install into that folder, found from the project upwards.
        "TMPDIR": str(_outside_tmp()),
        "BLITNOI_E2E_COMMAND": json.dumps([str(PROJECT_PYTHON), str(AS_STREAMLIT)]),
        # Any page may frame the app, as on Streamlit: `iframed_app` serves
        # its frame from another port (docs/security.md).
        "STREAMLIT_BLITNOI_SECURITY_FRAME_ANCESTORS": "*",
        # Chromium takes its locale from the environment: the tests expect
        # English month and day names.
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
    }
    junit = results / "junit.xml"
    pytest_command = [
        sys.executable,
        "-m",
        "pytest",
        *(args.tests or ["."]),
        "--browser",
        "chromium",
        f"--junitxml={junit}",
        *(["-n", str(args.workers)] if args.workers > 1 else []),
        "-p",
        "no:cacheprovider",
        *[a for a in pytest_args if a != "--"],
    ]
    with (results / "pytest.log").open("w", encoding="utf-8") as log:
        process = subprocess.run(
            pytest_command,
            cwd=tests,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if not junit.exists():
        return process.returncode or 1
    summary = summarize(junit)
    (results / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary["outcomes"]))
    for test, message in summary["unexpected"].items():
        print(f"unexpected failure: {test}: {message}")
    for test in summary["stale_expected"]:
        print(f"expected to fail, passed: {test}")
    return 1 if summary["unexpected"] or summary["stale_expected"] else 0


if __name__ == "__main__":
    sys.exit(main())
