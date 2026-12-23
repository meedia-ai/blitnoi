#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Runs the apps of Streamlit's end-to-end tests, or popular open-source
apps, with Streamlit and with Blitnoï, and compares what the browser
receives on each app's first run, then after an interaction with each widget
of that run, and on each other page of multipage apps, protobuf by
protobuf.

Fetch the apps first, then run:

    scripts/fetch-streamlit-e2e.sh
    uv run compat/run_e2e.py [--jobs 4] [--timeout 30] [--interactions 20]
                             [st_button.py ...]

or, for the popular apps of compat/corpus.toml:

    scripts/fetch-corpus.py
    uv run compat/run_e2e.py --corpus apps [docs/python/.../widget.slider.py ...]

The apps are copied to compat/work/. The end-to-end apps run from the
directory of the apps, as in Streamlit's tests; the popular apps from the
root of their repository, as on Streamlit Community Cloud, which is copied
again before each run for the apps that write files. Each runs with
Streamlit, then with
Blitnoï, then with Streamlit again, one after the other, from the same
files: Blitnoï runs them through compat/as_streamlit.py, where `streamlit`
imports as Blitnoï, so that paths, and the IDs made from them, are the same;
Streamlit runs through compat/blitnoized_streamlit.py, whose page names
Blitnoï where Streamlit names itself, as Blitnoï's does. The elements that differ between Streamlit's sessions, such as times and
random data, are not compared. When Blitnoï differs, Streamlit runs the app
up to three more times, with other hash seeds, to tell a difference from
what Streamlit itself does not repeat, such as durations or the order of a
set. Apps that import what Blitnoï does not have, such as Streamlit's
internal modules, or packages that are not installed, are not run.

The interactions are those a user has with each widget: a click, another
option, the other state of a checkbox. They come from each framework's own
first run, and are the same when those runs are. They include selections
in dataframes and charts, and opening expanders, popovers and tabs that
report it. Widgets that take files, edits in data editors and components
are not tried.

Results go to compat/results/e2e/ or compat/results/apps/: e2e.json or
apps.json, a diff for each app that differs and the servers' logs.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import difflib
import importlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import websockets
from google.protobuf import text_format
from streamlit.proto.BackMsg_pb2 import BackMsg
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
from streamlit.proto.WidgetStates_pb2 import WidgetState

COMPAT = Path(__file__).resolve().parent
# Streamlit's protocol over Blitnoï's session protocol, as the parity tests
# speak it (tests/session_socket.py).
sys.path.insert(0, str(COMPAT.parent / "tests"))
import session_socket  # noqa: E402

# Runs Blitnoï with `streamlit` imported as Blitnoï.
AS_STREAMLIT = COMPAT / "as_streamlit.py"
# Streamlit whose page names Blitnoï, as Blitnoï's does (extensions_policy.md, P-4).
BLITNOIZED_STREAMLIT = COMPAT / "blitnoized_streamlit.py"
# The popular apps, and where they come from.
MANIFEST = COMPAT / "corpus.toml"
# The more Streamlit sessions that confirm a difference.
CONFIRMATIONS = 3
# Apps that look Streamlit's internal modules up by name, in strings, which
# Blitnoï does not have by design.
INTERNALS = {
    "lazy_loaded_modules.py": "looks Streamlit's internal modules up by name",
}

# The flags Streamlit's end-to-end tests start each app with
# (e2e_playwright/conftest.py), from the directory of the apps.
E2E_FLAGS = [
    "--server.headless", "true",
    "--global.developmentMode", "false",
    "--global.e2eTest", "true",
    "--browser.gatherUsageStats", "false",
    "--server.fileWatcherType", "none",
    "--server.enableStaticServing", "true",
    "--server.scriptHealthCheckEnabled", "true",
]  # fmt: skip
# Those of the popular apps: as deployed, without watching their files.
APP_FLAGS = [
    "--server.headless", "true",
    "--browser.gatherUsageStats", "false",
    "--server.fileWatcherType", "none",
]  # fmt: skip
# The flags some tests add, with their `app_server_extra_args` fixtures.
EXTRA_FLAGS = {
    "mega_tester_app.py": ["--client.allowedOrigins", "http://localhost"],
    "config/dataframe_disable_export.py": ["--client.disableDataExport=true"],
}
# The messages that shape the page, besides its elements. Of those, the page
# config, the navigation and the query string are compared as the browser
# holds them after each run: Streamlit sends them at every run that sets
# them, Blitnoï's session protocol when they change (docs/specs/
# session_protocol.md, S-11), in the run that changes them, where
# Streamlit's can come before the run's `new_session` (the parameters a
# change of page drops). Likewise, an empty logo, which clears the session
# protocol's when a run no longer sets one, is what Streamlit's browser does
# by itself: it is not compared.
PAGE_STATE = {"page_config_changed", "navigation", "page_info_changed"}
PAGE_MESSAGES = {
    "page_config_changed",
    "page_info_changed",
    "navigation",
    "logo",
    "page_not_found",
    "auto_rerun",
    "parent_message",
}
FINISHED = {
    "FINISHED_SUCCESSFULLY",
    "FINISHED_WITH_COMPILE_ERROR",
    "FINISHED_FRAGMENT_RUN_SUCCESSFULLY",
}


@dataclass
class Corpus:
    """Apps to run: where they are fetched to, the copy they run from, and
    where their results go."""

    name: str
    source: Path
    work: Path
    results: Path
    flags: list[str]
    # Whether the apps are in repositories, as <repository>/<script>, each
    # running from the root of its own, rather than from the copy's.
    repositories: bool = False
    # The repositories whose apps write files, copied again before each run.
    fresh: set[str] = field(default_factory=set)

    def split(self, app: str) -> tuple[Path, str]:
        """The directory the app runs from, and its script from there."""
        if not self.repositories:
            return self.work, app
        repository, _, script = app.partition("/")
        return self.work / repository, script


E2E = Corpus(
    "e2e",
    COMPAT / "streamlit-e2e" / "e2e_playwright",
    COMPAT / "work" / "e2e_playwright",
    COMPAT / "results" / "e2e",
    E2E_FLAGS,
)
APPS = Corpus(
    "apps",
    COMPAT / "corpus",
    COMPAT / "work" / "apps",
    COMPAT / "results" / "apps",
    APP_FLAGS,
    repositories=True,
)
# The corpus being run, which main() sets.
CORPUS = E2E

_print_lock = threading.Lock()


def log(message: str) -> None:
    with _print_lock:
        print(message, file=sys.stderr, flush=True)


# The apps, and what keeps them from running with Blitnoï.


def discover() -> list[str]:
    """The apps of the tests, as paths relative to the apps' directory."""
    apps = []
    for test in sorted(E2E.work.rglob("*_test.py")):
        script = test.with_name(test.name.removesuffix("_test.py") + ".py")
        if script.exists():
            apps.append(script.relative_to(E2E.work).as_posix())
    return apps


def discover_popular(repositories: list[dict]) -> list[str]:
    """The popular apps, as <repository>/<script>."""
    apps = []
    for repository in repositories:
        root = APPS.work / repository["name"]
        scripts = {
            path for pattern in repository["apps"] for path in root.glob(pattern)
        }
        apps.extend(
            f"{repository['name']}/{script.relative_to(root).as_posix()}"
            for script in sorted(scripts)
        )
    return apps


def _local_module(name: str, directories: list[Path]) -> Path | None:
    parts = name.split(".")
    for directory in directories:
        base = directory.joinpath(*parts)
        for candidate in (base.with_suffix(".py"), base / "__init__.py"):
            if candidate.exists():
                return candidate
    return None


def _blitnoi_has(module: str, names: list[str]) -> str | None:
    """What of `from streamlit<module> import <names>` Blitnoï lacks."""
    try:
        imported = importlib.import_module("blitnoi" + module)
    except ImportError:
        return "streamlit" + module
    for name in names:
        if name == "*" or hasattr(imported, name):
            continue
        # A name that is not there is a module, or nothing; below a module
        # that is no package, nothing.
        try:
            found = importlib.util.find_spec(f"blitnoi{module}.{name}")
        except ModuleNotFoundError:
            found = None
        if found is None:
            return f"streamlit{module}.{name}"
    return None


def _is_type_checking(test: ast.expr) -> bool:
    """Whether an `if` tests `TYPE_CHECKING` or `typing.TYPE_CHECKING`."""
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def blockers(app: str) -> list[str]:
    """What the app, and the local modules it imports, import that Blitnoï
    does not have or that is not installed."""
    found: list[str] = []
    seen: set[Path] = set()
    root, script = CORPUS.split(app)
    pending = [root / script]
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        directories = [path.parent, root]
        try:
            tree = ast.parse(path.read_bytes(), str(path))
        except SyntaxError:
            continue  # Apps that do not compile show the error in the browser.
        # What only type checkers import never runs.
        typing_only = {
            id(inner)
            for node in ast.walk(tree)
            if isinstance(node, ast.If) and _is_type_checking(node.test)
            for statement in node.body
            for inner in ast.walk(statement)
        }
        for node in ast.walk(tree):
            if id(node) in typing_only:
                continue
            if isinstance(node, ast.Import):
                imports = [(alias.name, []) for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imports = [(node.module, [alias.name for alias in node.names])]
            else:
                continue
            for module, names in imports:
                top, _, rest = module.partition(".")
                if top == "streamlit":
                    missing = _blitnoi_has(f".{rest}" if rest else "", names)
                    if missing:
                        found.append(missing)
                    continue
                local = _local_module(module, directories)
                if local is not None:
                    pending.append(local)
                    for name in names:
                        submodule = _local_module(f"{module}.{name}", directories)
                        if submodule is not None:
                            pending.append(submodule)
                elif importlib.util.find_spec(top) is None:
                    found.append(f"package {top}")
    return sorted(set(found))


# Running an app.


@dataclass
class Run:
    status: str
    elements: dict[tuple[int, ...], str] = field(default_factory=dict)
    kinds: dict[tuple[int, ...], str] = field(default_factory=dict)
    pages: list[str] = field(default_factory=list)
    # What started the run, and the interactions its widgets offer, as
    # (label, widget state, fragment ID).
    label: str = "first run"
    interactions: list[tuple[str, WidgetState, str]] = field(default_factory=list)
    # The page the run showed, and the app's other pages, as (page script
    # hash, name), from its navigation.
    page: str = ""
    other_pages: list[tuple[str, str]] = field(default_factory=list)


_ports_lock = threading.Lock()
_ports_in_use: set[int] = set()


def free_port() -> int:
    """A free port that no other job has: the system can give a port again
    as soon as its socket closes, before the server that gets it listens."""
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with _ports_lock:
            if port not in _ports_in_use:
                _ports_in_use.add(port)
                return port


def release_port(port: int) -> None:
    with _ports_lock:
        _ports_in_use.discard(port)


def _kind(delta) -> str:
    if delta.WhichOneof("type") == "new_element":
        return delta.new_element.WhichOneof("type") or "empty"
    if delta.WhichOneof("type") == "add_block":
        return "block:" + (delta.add_block.WhichOneof("type") or "vertical")
    return delta.WhichOneof("type") or "none"


def _element_text(delta) -> str:
    """The delta as text; exceptions keep only the frames of the apps, as
    the other frames are each framework's own, and name Blitnoï's errors as
    Streamlit's."""
    if _kind(delta) == "exception":
        delta = type(delta).FromString(delta.SerializeToString())
        exception = delta.new_element.exception
        frames = [frame for frame in exception.stack_trace if str(CORPUS.work) in frame]
        del exception.stack_trace[:]
        exception.stack_trace.extend(frames)
        if exception.type.startswith("blitnoi."):
            exception.type = "streamlit." + exception.type.removeprefix("blitnoi.")
    return text_format.MessageToString(delta)


def _block_interaction(path, block, deltas) -> tuple[str, WidgetState] | None:
    """Opening or closing an expander or a popover that reports whether it
    is open, or choosing the last tab of tabs that report the one shown."""
    kind = block.WhichOneof("type")
    if kind == "expandable" and block.expandable.id:
        state = WidgetState(id=block.expandable.id)
        state.bool_value = not block.expandable.expanded
        return f"expander {block.expandable.label!r}", state
    if kind == "popover" and block.popover.id and not block.popover.disabled:
        state = WidgetState(id=block.popover.id)
        state.bool_value = not block.popover.open
        return f"popover {block.popover.label!r}", state
    if kind == "tab_container" and block.tab_container.id:
        labels = [
            child.add_block.tab.label
            for child_path, child in sorted(deltas.items())
            if child_path[:-1] == path
            and child.WhichOneof("type") == "add_block"
            and child.add_block.WhichOneof("type") == "tab"
        ]
        if len(labels) < 2:
            return None
        state = WidgetState(id=block.tab_container.id)
        state.string_value = labels[-1]
        return f"tabs {labels[-1]!r}", state
    return None


def _interaction(path, delta, deltas) -> tuple[str, WidgetState] | None:
    """What a user does with the widget of `delta`, at `path` in the run's
    `deltas`, as a label and the state the browser sends; None for what is
    not tried. The values need not be realistic: both frameworks get the
    same."""
    if delta.WhichOneof("type") == "add_block":
        return _block_interaction(path, delta.add_block, deltas)
    if delta.WhichOneof("type") != "new_element":
        return None
    kind = delta.new_element.WhichOneof("type")
    if kind is None:
        return None
    element = getattr(delta.new_element, kind)
    fields = element.DESCRIPTOR.fields_by_name
    if "id" not in fields or not element.id:
        return None
    if "disabled" in fields and element.disabled:
        return None
    # The browser sends a form's widgets with its submit button only.
    submits = kind == "button" and element.is_form_submitter
    if "form_id" in fields and element.form_id and not submits:
        return None
    state = WidgetState(id=element.id)
    if kind in {"button", "download_button"}:
        state.trigger_value = True
    elif kind == "checkbox":
        state.bool_value = not element.default
    elif kind in {"radio", "selectbox"} and element.options:
        state.string_value = element.options[-1]
    elif kind == "multiselect" and element.options:
        state.string_array_value.data.append(element.options[0])
    elif kind == "slider":
        ranged = len(element.default) == 2
        if element.options:
            ends = [element.options[0], element.options[-1]]
            state.string_array_value.data.extend(ends if ranged else ends[1:])
        else:
            ends = [element.min, element.max]
            state.double_array_value.data.extend(ends if ranged else ends[1:])
    elif kind == "number_input":
        if element.HasField("default"):
            state.double_value = element.default + element.step
        else:
            state.double_value = element.min if element.has_min else 1.0
    elif kind in {"text_input", "text_area"}:
        state.string_value = "blitnoi"
    elif kind == "color_picker":
        state.string_value = "#123456"
    elif kind == "time_input":
        state.string_value = "12:34"
    elif kind == "date_input" and (element.min or element.default):
        dates = [element.min] if element.min else list(element.default)[:1]
        state.string_array_value.data.extend(dates * (2 if element.is_range else 1))
    elif kind == "pagination":
        state.int_value = 2
    elif kind == "menu_button" and element.options:
        state.string_trigger_value.data = element.options[0]
    elif kind == "chat_input":
        state.chat_input_value.data = "blitnoi"
    elif kind == "button_group" and element.options:
        state.string_array_value.data.append(element.options[-1].content)
    elif kind == "feedback":
        state.string_value = "1"
    elif kind == "date_time_input" and (element.min or element.default):
        values = [element.min] if element.min else list(element.default)[:1]
        state.string_array_value.data.extend(values * (2 if element.is_range else 1))
    # Selections, in dataframes that are not editors, and in charts.
    elif kind == "dataframe" and element.editing_mode == 0:
        selection = {"rows": [0], "columns": [], "cells": []}
        state.string_value = json.dumps({"selection": selection})
    elif kind == "plotly_chart":
        selection = {"points": [], "point_indices": [0], "box": [], "lasso": []}
        state.string_value = json.dumps({"selection": selection})
    elif kind == "deck_gl_json_chart":
        selection = {"indices": {}, "objects": {}}
        state.string_value = json.dumps({"selection": selection})
    elif kind == "vega_lite_chart" and element.selection_mode:
        selection = {name: {} for name in element.selection_mode}
        state.string_value = json.dumps({"selection": selection})
    else:
        return None
    label = element.label if "label" in fields and element.label else ""
    return f"{kind} {label!r}", state


def _held(run: Run, held: dict) -> Run:
    """`run` with the page config and navigation the browser holds."""
    shown = [
        f"{kind} {{\n{text_format.MessageToString(held[kind])}}}"
        for kind in sorted(PAGE_STATE & held.keys())
    ]
    run.pages = shown + run.pages
    navigation = held.get("navigation")
    if navigation is not None:
        run.page = navigation.page_script_hash
        run.other_pages = [
            (page.page_script_hash, page.page_name)
            for page in navigation.app_pages
            if page.page_script_hash != run.page and not page.HasField("external_url")
        ]
    return run


async def _run(ws, message: BackMsg, timeout: float, label: str, held: dict) -> Run:
    """Sends `message`, then what the browser has once the run it starts
    ends: as in the browser, a delta replaces the one at its path, and a new
    session starts the page again. `held` holds the page config and the
    navigation from one run to the next."""
    await ws.send(message.SerializeToString())
    run = Run("timeout", label=label)
    deltas = {}
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            data = await asyncio.wait_for(ws.recv(), remaining)
        except TimeoutError:
            break
        message = ForwardMsg.FromString(data)
        kind = message.WhichOneof("type")
        if kind == "new_session":
            run, deltas = Run("timeout", label=label), {}
        elif kind == "delta":
            path = tuple(message.metadata.delta_path)
            run.elements[path] = _element_text(message.delta)
            run.kinds[path] = _kind(message.delta)
            deltas[path] = message.delta
        elif kind == "page_config_changed":
            held[kind] = session_socket.applied_page_config(
                held.get(kind), message.page_config_changed
            )
        elif kind in {"navigation", "page_info_changed"}:
            held[kind] = getattr(message, kind)
        elif kind == "logo" and not message.logo.ListFields():
            pass
        elif kind in PAGE_MESSAGES:
            body = text_format.MessageToString(getattr(message, kind))
            run.pages.append(f"{kind} {{\n{body}}}")
        elif (
            kind == "script_finished"
            and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN
        ):
            run.status = ForwardMsg.ScriptFinishedStatus.Name(message.script_finished)
            for path, delta in sorted(deltas.items()):
                interaction = _interaction(path, delta, deltas)
                if interaction is not None:
                    run.interactions.append((*interaction, delta.fragment_id))
            return _held(run, held)
    return _held(run, held)


async def _interact(
    ws,
    runs: list[Run],
    shown: Run,
    timeout: float,
    limit: int,
    prefix: str,
    held: dict,
) -> None:
    """A run after an interaction with each widget `shown` shows, up to
    `limit`, from its page; widgets in fragments rerun them alone, as in the
    browser."""
    for label, state, fragment_id in shown.interactions[:limit]:
        if runs[-1].status not in FINISHED:
            return
        rerun = BackMsg()
        rerun.rerun_script.widget_states.widgets.add().CopyFrom(state)
        rerun.rerun_script.fragment_id = fragment_id
        rerun.rerun_script.page_script_hash = shown.page
        runs.append(await _run(ws, rerun, timeout, f"{prefix}after {label}", held))


async def _session(port: int, timeout: float, limit: int) -> list[Run]:
    """The first run, then a run after an interaction with each widget it
    shows, in one browser session; then, in multipage apps, each other page
    in the order of the navigation, with its own interactions."""
    url = f"ws://127.0.0.1:{port}/_stcore/stream"
    origin = f"http://127.0.0.1:{port}"
    runs: list[Run] = []
    held: dict = {}
    try:
        # Streamlit's socket on Streamlit, the session protocol on Blitnoï,
        # media named by their order on both, since Blitnoï's are scoped to
        # the session (S-28).
        async with session_socket.connect(
            url,
            subprotocols=["streamlit"],
            origin=origin,
            max_size=None,
            media_names=True,
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            runs.append(await _run(ws, rerun, timeout, "first run", held))
            await _interact(ws, runs, runs[0], timeout, limit, "", held)
            for page, name in runs[0].other_pages:
                if runs[-1].status not in FINISHED:
                    break
                rerun = BackMsg()
                rerun.rerun_script.page_script_hash = page
                shown = await _run(ws, rerun, timeout, f"page {name!r}", held)
                runs.append(shown)
                await _interact(
                    ws, runs, shown, timeout, limit, f"page {name!r}, ", held
                )
    except (OSError, RuntimeError, websockets.WebSocketException) as error:
        runs.append(Run(f"disconnected: {type(error).__name__}"))
    return runs


def run_app(
    module: str, app: str, timeout: float, limit: int, attempt: int
) -> list[Run]:
    """A session of the app with `module`, streamlit or blitnoi; Streamlit's
    sessions each have a hash seed of their own, so that what depends on
    the order of sets shows as varying."""
    root, script = CORPUS.split(app)
    if root.name in CORPUS.fresh:
        shutil.rmtree(root)
        shutil.copytree(CORPUS.source / root.name, root, symlinks=True)
    port = free_port()
    launcher = [str(AS_STREAMLIT if module == "blitnoi" else BLITNOIZED_STREAMLIT)]
    command = [
        sys.executable, *launcher, "run", script, *CORPUS.flags,
        "--server.port", str(port), *EXTRA_FLAGS.get(app, []),
    ]  # fmt: skip
    env = dict(os.environ)
    if module == "streamlit":
        env["PYTHONHASHSEED"] = str(attempt)
    name = app.replace("/", "__")
    logs = CORPUS.results / "logs" / f"{name}.{module}.{attempt}.log"
    with logs.open("wb") as output:
        process = subprocess.Popen(
            command, cwd=root, env=env, stdout=output, stderr=subprocess.STDOUT
        )
        try:
            deadline = time.monotonic() + 60
            while True:
                try:
                    urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/_stcore/health", timeout=1
                    )
                    break
                except OSError:
                    if process.poll() is not None or time.monotonic() > deadline:
                        return [Run("did not start")]
                    time.sleep(0.2)
            return asyncio.run(_session(port, timeout, limit))
        finally:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            release_port(port)


# Comparing.


def _page(run: Run, unstable: set) -> list[str]:
    """The elements, as the lines of the diffs."""
    lines = []
    for path, text in sorted(run.elements.items()):
        if path not in unstable:
            lines.append(f"### {list(path)}")
            lines.extend(text.splitlines())
    return lines


def compare(app: str, sessions: list[list[Run]], ours: list[Run]) -> dict:
    """Compares Blitnoï's runs with those of Streamlit's `sessions`, one by
    one, as far as all of Streamlit's sessions went."""
    first = sessions[0]
    if first[0].status not in FINISHED:
        return {"result": "not comparable", "detail": f"streamlit: {first[0].status}"}
    if ours[0].status == "did not start" or ours[0].status.startswith("disconnected"):
        return {"result": "Blitnoï failed", "detail": ours[0].status}
    count = min(len(session) for session in sessions)
    details, lines = [], []
    for index in range(count):
        samples = [session[index] for session in sessions]
        theirs = samples[0]
        mine = ours[index] if index < len(ours) else Run("missing", label=theirs.label)
        detail, diff = _compare_run(samples, mine)
        if detail is not None:
            details.append(f"{theirs.label}: {detail}")
            lines.extend([f"##### {theirs.label}", *diff])
    summary = {
        "elements": len(first[0].elements),
        "runs": count,
        "streamlit sessions": len(sessions),
    }
    name = app.replace("/", "__").removesuffix(".py")
    path = CORPUS.results / "diffs" / f"{name}.diff"
    if not details:
        # Streamlit's other sessions may leave out what differed before.
        path.unlink(missing_ok=True)
        return {"result": "same", **summary}
    path.write_text(
        "\n".join(line.rstrip("\n") for line in lines) + "\n", encoding="utf-8"
    )
    detail = details[0]
    if len(details) > 1:
        detail += f" (and {len(details) - 1} more runs)"
    return {"result": "different", "detail": detail, **summary}


def _compare_run(samples: list[Run], mine: Run) -> tuple[str | None, list[str]]:
    """How Blitnoï's run differs from Streamlit's, and the diff; the elements
    on which Streamlit's sessions do not all agree are not compared."""
    theirs = samples[0]
    paths = set().union(*(sample.elements.keys() for sample in samples))
    unstable = {
        path
        for path in paths
        if len({sample.elements.get(path) for sample in samples}) > 1
    }
    expected, actual = _page(theirs, unstable), _page(mine, unstable)
    compare_pages = all(sample.pages == theirs.pages for sample in samples)
    same_pages = not compare_pages or theirs.pages == mine.pages
    if theirs.status == mine.status and expected == actual and same_pages:
        return None, []
    diff = difflib.unified_diff(
        [
            f"status: {theirs.status}",
            *expected,
            *(theirs.pages if compare_pages else []),
        ],
        [f"status: {mine.status}", *actual, *(mine.pages if compare_pages else [])],
        "streamlit",
        "blitnoi",
        lineterm="",
    )
    detail = _first_difference(theirs, mine, unstable)
    if mine.status != theirs.status:
        detail = f"blitnoi: {mine.status}; {detail}"
    elif not same_pages and expected == actual:
        detail = "page messages differ"
    return detail, list(diff)


def _first_difference(first: Run, ours: Run, unstable: set) -> str:
    for path in sorted(first.elements.keys() | ours.elements.keys()):
        if path in unstable or first.elements.get(path) == ours.elements.get(path):
            continue
        theirs_kind = first.kinds.get(path, "nothing")
        ours_kind = ours.kinds.get(path, "nothing")
        if theirs_kind == ours_kind:
            return f"{list(path)} {theirs_kind} differs"
        return f"{list(path)} streamlit {theirs_kind}, Blitnoï {ours_kind}"
    return "same elements"


def main() -> int:
    global CORPUS
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument(
        "apps",
        nargs="*",
        help="apps to run, as st_button.py, or demo-todo/streamlit_app.py",
    )
    parser.add_argument(
        "--corpus",
        choices=["e2e", "apps"],
        default="e2e",
        help="Streamlit's end-to-end apps, or the popular apps",
    )
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument(
        "--interactions", type=int, default=20, help="widgets to try, at most"
    )
    args = parser.parse_args()
    CORPUS = E2E if args.corpus == "e2e" else APPS
    fetch = "streamlit-e2e.sh" if CORPUS is E2E else "corpus.py"
    if not CORPUS.source.exists():
        print(f"Fetch the apps first: scripts/fetch-{fetch}", file=sys.stderr)
        return 1
    repositories = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["repo"]
    APPS.fresh = {
        repository["name"] for repository in repositories if repository.get("fresh")
    }

    shutil.rmtree(CORPUS.work, ignore_errors=True)
    shutil.copytree(CORPUS.source, CORPUS.work, symlinks=True)
    shutil.rmtree(CORPUS.results, ignore_errors=True)
    for directory in ("logs", "diffs"):
        (CORPUS.results / directory).mkdir(parents=True)

    if args.apps:
        apps = args.apps
    elif CORPUS is E2E:
        apps = discover()
    else:
        apps = discover_popular(repositories)
    results: dict[str, dict] = {}
    runnable = []
    for app in apps:
        missing = [INTERNALS[app]] if app in INTERNALS else blockers(app)
        if missing:
            results[app] = {"result": "not run", "detail": ", ".join(missing)}
        else:
            runnable.append(app)
    log(f"{len(runnable)} of {len(apps)} apps to run")

    def compare_app(app: str) -> dict:
        """Streamlit, Blitnoï, then Streamlit again, close in time; more of
        Streamlit to confirm a difference."""

        def streamlit(attempt: int) -> list[Run]:
            return run_app("streamlit", app, args.timeout, args.interactions, attempt)

        sessions = [streamlit(1)]
        ours = run_app("blitnoi", app, args.timeout, args.interactions, 1)
        sessions.append(streamlit(2))
        result = compare(app, sessions, ours)
        while result["result"] == "different" and len(sessions) < 2 + CONFIRMATIONS:
            sessions.append(streamlit(len(sessions) + 1))
            result = compare(app, sessions, ours)
        log(f"{app}: {result['result']}")
        return result

    with ThreadPoolExecutor(args.jobs) as pool:
        compared = dict(zip(runnable, pool.map(compare_app, runnable), strict=True))
    results.update(compared)

    results = dict(sorted(results.items()))
    (CORPUS.results / f"{CORPUS.name}.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    counts = Counter(result["result"] for result in results.values())
    print(", ".join(f"{count} {name}" for name, count in counts.most_common()))
    for name in ("different", "Blitnoï failed", "not comparable", "not run"):
        rows = [(app, r["detail"]) for app, r in results.items() if r["result"] == name]
        if rows:
            print(f"\n{name}:")
            for app, detail in rows:
                print(f"  {app}: {detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
