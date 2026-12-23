# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Watching the app's source files, as Streamlit 1.66 does, by polling.

The main script, the pages, the modules the scripts import from the app's
folder (or from PYTHONPATH) and the folders `server.folderWatchList` names
are checked every 0.2 s: a file whose modification time and content changed
tells the sessions, which rerun or offer to (see `session.rs`). A module
that changed is dropped from `sys.modules` before the next run, so that the
script imports it again. `server.fileWatcherType = "none"` turns it off.

Secrets files are watched the same way, whatever that option says.
"""

from __future__ import annotations

import fnmatch
import hashlib
import logging
import os
import sys
import threading
import time
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

from blitnoi import _blitnoi, _config, _post_run_gc

_LOGGER = logging.getLogger(__name__)
_POLLING_PERIOD_SECS = 0.2
# Folders whose modules are never watched, as in Streamlit.
_DEFAULT_FOLDER_BLACKLIST = [
    "**/.*",
    "**/anaconda",
    "**/anaconda2",
    "**/anaconda3",
    "**/dist-packages",
    "**/miniconda",
    "**/miniconda2",
    "**/miniconda3",
    "**/node_modules",
    "**/pyenv",
    "**/site-packages",
    "**/venv",
    "**/virtualenv",
    "**/htmlcov",
]


def file_is_in_folder_glob(filepath: str, folderpath_glob: str) -> bool:
    """Whether `filepath` is in a folder that matches the glob, or below it."""
    if not folderpath_glob.endswith("*"):
        folderpath_glob += "*" if folderpath_glob.endswith("/") else "/*"
    return fnmatch.fnmatch(os.path.dirname(filepath) + "/", folderpath_glob)


def _file_in_pythonpath(filepath: str) -> bool:
    pythonpath = os.environ.get("PYTHONPATH", "")
    if not pythonpath:
        return False
    return any(
        file_is_in_folder_glob(os.path.normpath(filepath), os.path.abspath(path))
        for path in pythonpath.split(os.pathsep)
    )


def _path_is_in_directory(path: str, directory: str) -> bool:
    try:
        return os.path.commonpath([directory, path]) == directory
    except ValueError:
        return False


def _dir_identifier(dir_path: str, glob_pattern: str) -> str:
    """A directory as its files, their times and sizes, which change with
    them: a file written in place leaves the directory's time as it was."""
    p = Path(dir_path)
    entries = []
    for f in p.glob(glob_pattern):
        if (
            f.name.startswith(".")
            or "__pycache__" in f.relative_to(p).parts
            or f.suffix in {".pyc", ".pyo"}
        ):
            continue
        try:
            stat = f.stat()
        except OSError:
            # Gone since the listing: the next poll sees it so.
            continue
        entries.append(f"{f.relative_to(p)}:{stat.st_mtime_ns}:{stat.st_size}")
    return f"{dir_path}+{'+'.join(sorted(entries))}"


def _content_hash(path: str, glob_pattern: str | None) -> str:
    if Path(path).is_dir():
        content = _dir_identifier(path, glob_pattern or "*").encode("utf-8")
    else:
        content = Path(path).read_bytes()
    return hashlib.blake2b(content, digest_size=16).hexdigest()


class _Watch:
    """A path, as last seen, and what to call when it changes."""

    def __init__(
        self,
        path: str,
        on_changed: Callable[[str], None],
        glob_pattern: str | None,
        *,
        allow_nonexistent: bool = False,
    ) -> None:
        self.path = path
        self.on_changed = on_changed
        self.glob_pattern = glob_pattern
        # A file whose removal is a change, as Streamlit's
        # `watch_file(allow_nonexistent=True)` sees it: the watch goes on, and
        # sees the file come back.
        self.allow_nonexistent = allow_nonexistent
        self.is_directory = Path(path).is_dir()
        self.modification_time = Path(path).stat().st_mtime
        self.content_hash: str | None = _content_hash(path, glob_pattern)

    def check(self) -> None:
        """Calls back if the path changed: a file's time, then its content;
        a directory's files, their times and sizes."""
        try:
            if not self.is_directory:
                # os.stat: every watched file, at every poll.
                modification_time = os.stat(self.path).st_mtime  # noqa: PTH116
                # A file that came back is looked at whatever its time.
                if (
                    modification_time <= self.modification_time
                    and self.content_hash is not None
                ):
                    return
                self.modification_time = modification_time
            else:
                # A directory that is gone raises, as a file does.
                os.stat(self.path)  # noqa: PTH116
            content_hash: str | None = _content_hash(self.path, self.glob_pattern)
        except FileNotFoundError:
            if not self.allow_nonexistent or self.content_hash is None:
                # Gone: the next poll looks again.
                return
            content_hash = None
        except OSError:
            # Being written: the next poll looks again.
            return
        if content_hash == self.content_hash:
            return
        self.content_hash = content_hash
        _LOGGER.debug("Change detected: %s", self.path)
        self.on_changed(self.path)


class _Poller:
    """One thread that checks every watched path in turn."""

    def __init__(self) -> None:
        self._watches: dict[tuple[str, int], _Watch] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def watch(
        self,
        path: str,
        on_changed: Callable[[str], None],
        glob_pattern: str | None = None,
        *,
        allow_nonexistent: bool = False,
    ) -> None:
        """Watches `path`, which must exist; raises OSError otherwise."""
        watch = _Watch(
            path, on_changed, glob_pattern, allow_nonexistent=allow_nonexistent
        )
        with self._lock:
            self._watches[path, id(on_changed)] = watch
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._poll, name="FileWatcher", daemon=True
                )
                self._thread.start()

    def _poll(self) -> None:
        while True:
            time.sleep(_POLLING_PERIOD_SECS)
            with self._lock:
                watches = list(self._watches.values())
            for watch in watches:
                try:
                    watch.check()
                except Exception:
                    _LOGGER.exception("Error while watching %s", watch.path)


_poller = _Poller()


def watch_path(
    path: str,
    on_changed: Callable[[str], None],
    glob_pattern: str | None = None,
    *,
    allow_nonexistent: bool = False,
) -> bool:
    """Watches a file or folder that exists; returns whether it could. With
    `allow_nonexistent`, a file that is removed later is a change, and so is
    its return."""
    try:
        _poller.watch(
            path, on_changed, glob_pattern, allow_nonexistent=allow_nonexistent
        )
    except OSError:
        return False
    return True


class _SourcesWatcher:
    """The app's sources: what is watched, and the modules to import again."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled = False
        self._script_folder = ""
        # Watched paths, and the module each is the file of, if any.
        self._watched: dict[str, str | None] = {}
        # The script paths of pages, as the pages give them, already watched.
        self._watched_script_paths: set[str] = set()
        self._folders: set[str] = set()
        self._cached_sys_modules: set[str] = set()
        # The paths each module may be watched at, for the module object
        # they were found for (Streamlit 1.68, #18162): a run that imports
        # new modules looks only at those, and a module imported again is a
        # new object, looked at again. The settings they were found with:
        # others start afresh.
        self._scan_lock = threading.Lock()
        self._module_paths: dict[str, tuple[weakref.ref[Any], frozenset[str]]] = {}
        self._module_paths_settings: tuple[str, tuple[str, ...], str] | None = None
        self._pending_evictions: set[str] = set()
        self._blacklist: list[str] = []

    def start(self, main_script_path: str) -> None:
        if _config.get_option("server.fileWatcherType") == "none":
            return
        self._enabled = True
        main_script_path = os.path.realpath(main_script_path)
        self._script_folder = os.path.dirname(main_script_path)
        self._blacklist = [
            *_config.get_option("server.folderWatchBlacklist"),
            *_DEFAULT_FOLDER_BLACKLIST,
        ]
        self._watch(main_script_path, None)
        for folder in _config.get_option("server.folderWatchList"):
            # os.path: an empty entry is no directory, where Path("") is ".".
            if not os.path.isdir(folder):  # noqa: PTH112
                _LOGGER.warning("Watch folder is not a directory: %s", folder)
                continue
            self._watch(os.path.realpath(folder), None, is_directory=True)

    def _watch(
        self, path: str, module_name: str | None, is_directory: bool = False
    ) -> None:
        with self._lock:
            if path in self._watched:
                return
            self._watched[path] = module_name
            if is_directory:
                self._folders.add(path)
        if not watch_path(
            path, self._on_path_changed, "**/*" if is_directory else None
        ):
            _LOGGER.warning("Failed to watch file %s", path)

    def update(self, pages: list[Any]) -> None:
        """Watches the modules the scripts imported, and the pages of the
        session that ran, after a run."""
        if not self._enabled:
            return
        for page_state in pages:
            for page in page_state.get_pages().values():
                script_path = page.get("script_path")
                # A page already watched costs no system call; one whose file
                # does not exist yet is looked at again after the next run.
                if not script_path or script_path in self._watched_script_paths:
                    continue
                # os.path.isfile: one system call, which the tests count.
                if os.path.isfile(script_path):  # noqa: PTH113
                    self._watched_script_paths.add(script_path)
                    self._watch(os.path.realpath(script_path), None)
        if sys.modules.keys() == self._cached_sys_modules:
            return
        modules = dict(sys.modules)
        self._cached_sys_modules = set(modules)
        for name, paths in self._watchable_module_paths(modules).items():
            for path in paths:
                # A path found earlier may be gone since.
                if path not in self._watched and os.path.exists(path):  # noqa: PTH110
                    self._watch(path, name)

    def _watchable_module_paths(
        self, modules: dict[str, Any]
    ) -> dict[str, frozenset[str]]:
        """The paths of each module that may be watched: below the script's
        folder or on PYTHONPATH, and in no blacklisted folder; found once per
        module object. Namespace packages, whose folders grow with
        `sys.path`, modules whose file is missing, perhaps while it is
        saved, and objects that cannot be weakly referenced are looked at
        each time, as in Streamlit."""
        with self._scan_lock:
            settings = (
                self._script_folder,
                tuple(self._blacklist),
                os.environ.get("PYTHONPATH", ""),
            )
            if settings != self._module_paths_settings:
                self._module_paths_settings = settings
                self._module_paths = {}
            return self._find_watchable_module_paths(modules)

    def _find_watchable_module_paths(
        self, modules: dict[str, Any]
    ) -> dict[str, frozenset[str]]:
        found: dict[str, frozenset[str]] = {}
        for name, module in modules.items():
            entry = self._module_paths.get(name)
            if entry is not None and entry[0]() is module:
                paths = entry[1]
            else:
                paths = frozenset(
                    path
                    for path in _module_paths(module)
                    if not any(
                        file_is_in_folder_glob(path, glob) for glob in self._blacklist
                    )
                    and (
                        file_is_in_folder_glob(path, self._script_folder)
                        or _file_in_pythonpath(path)
                    )
                )
                self._remember_module_paths(name, module, paths)
            if paths:
                found[name] = paths
        for name in self._module_paths.keys() - modules.keys():
            del self._module_paths[name]
        return found

    def _remember_module_paths(
        self, name: str, module: Any, paths: frozenset[str]
    ) -> None:
        try:
            module_ref = weakref.ref(module)
        except TypeError:
            self._module_paths.pop(name, None)
            return
        if _has_namespace_path(module) or _has_missing_source(module):
            self._module_paths.pop(name, None)
        else:
            self._module_paths[name] = (module_ref, paths)

    def _on_path_changed(self, path: str) -> None:
        with self._lock:
            module_name = self._watched.get(path)
            in_folder = any(
                _path_is_in_directory(path, folder) for folder in self._folders
            )
            if path not in self._watched and not in_folder:
                return
            if module_name is not None and module_name in sys.modules:
                self._pending_evictions.add(module_name)
        _blitnoi.notify_source_changed(_page_script_hashes(path))

    def flush_pending_evictions(self) -> None:
        """Drops the modules that changed, and those in them, from
        `sys.modules`, before a run imports them again. The lock is held
        until they are gone, as in Streamlit 1.68 (#17981): a run that starts
        meanwhile, and finds nothing left to drop, cannot import the old
        module before they are."""
        with self._lock:
            pending = self._pending_evictions
            if not pending:
                return
            self._pending_evictions = set()
            prefixes = tuple(f"{name}." for name in pending)
            for name in (
                *pending,
                *(k for k in list(sys.modules) if k.startswith(prefixes)),
            ):
                sys.modules.pop(name, None)
        # The modules dropped may be frozen (`_post_run_gc`).
        _post_run_gc.ask_whole()


def _is_namespace_path(path: object) -> bool:
    """A namespace package's `__path__`: `_NamespacePath` up to Python 3.14,
    `NamespacePath` from 3.15 on (Streamlit 1.66, #17426)."""
    return type(path).__name__ in {"_NamespacePath", "NamespacePath"}


def _has_namespace_path(module: Any) -> bool:
    try:
        return _is_namespace_path(module.__path__)
    except Exception:  # noqa: BLE001
        # Anything in sys.modules may raise anything; it is no namespace
        # package.
        return False


def _has_missing_source(module: Any) -> bool:
    """Whether a file the module says it was loaded from is missing, as
    while an editor saves it by deleting and writing it again."""
    try:
        declared = [getattr(module, "__file__", None)]
        spec = getattr(module, "__spec__", None)
        if spec is not None and getattr(spec, "has_location", False):
            declared.append(spec.origin)
    except Exception:  # noqa: BLE001
        return False
    return any(
        isinstance(path, str) and not os.path.exists(path)  # noqa: PTH110
        for path in declared
    )


def _module_paths(module: Any) -> set[str]:
    """The files and folders a module comes from."""
    candidates: list[Any] = []
    try:
        candidates.append(getattr(module, "__file__", None))
        spec = getattr(module, "__spec__", None)
        if spec is not None:
            candidates.append(spec.origin)
        module_path = getattr(module, "__path__", None)
        # A namespace package's folders.
        if _is_namespace_path(module_path):
            candidates.extend(getattr(module_path, "_path", ()))
    except Exception:
        _LOGGER.warning("Examining the path of %s raised:", module, exc_info=True)
    return {
        os.path.realpath(str(p))
        for p in candidates
        if isinstance(p, str) and (os.path.isfile(p) or os.path.isdir(p))  # noqa: PTH112, PTH113 ("" is no path, where Path("") is ".")
    }


def _page_script_hashes(path: str) -> list[str] | None:
    """The pages of the sessions whose script is `path`; None if it is none."""
    from blitnoi import _runner  # noqa: PLC0415 (import cycle)

    with _runner._sessions_lock:  # noqa: SLF001
        page_states = list(_runner._pages.values())  # noqa: SLF001
    hashes = {
        page_script_hash
        for page_state in page_states
        for page_script_hash, page in page_state.get_pages().items()
        if page.get("script_path")
        and os.path.realpath(page["script_path"]) == os.path.realpath(path)
    }
    return sorted(hashes) or None


sources_watcher = _SourcesWatcher()
