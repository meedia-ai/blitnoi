# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Parts adapted from Streamlit 1.66's `streamlit.runtime.secrets` for Blitnoï.
"""`st.secrets`, with the semantics of Streamlit 1.66.

Secrets come from the `secrets.toml` files next to the config files, or
from the files and directories `secrets.files` lists; later ones win. They
are read when first used, and at startup, when the values that are not
tables also become environment variables. A directory holds one folder per
secret, as Kubernetes mounts them.
"""

from __future__ import annotations

import logging
import os
import threading
import tomllib
from collections.abc import ItemsView, Iterator, KeysView, Mapping, ValuesView
from copy import deepcopy
from pathlib import Path
from typing import Any, Never, NoReturn

from blitnoi import _blitnoi, _config
from blitnoi._signal import Signal
from blitnoi.errors import StreamlitSecretNotFoundError

_ALLOWED_SCALAR_TYPES = frozenset({str, int, float, bool})
_MISSING_ENTRY_HINT = (
    "Did you forget to add it to secrets.toml, mount it to secret directory, or "
    "the app settings on Streamlit Cloud? More info: "
    "https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/"
    "secrets-management"
)
_LOGGER = logging.getLogger(__name__)
_OWN_ATTRIBUTES = frozenset(
    {
        "_secrets",
        "_lock",
        "_programmatic_secrets",
        "file_change_listener",
        "_file_watchers_installed",
        "_watched_directory_secret_files",
    }
)
# Whether an app runs, which `repr(st.secrets)` shows secrets for.
_runtime_started = False


def mark_runtime_started() -> None:
    global _runtime_started  # noqa: PLW0603
    _runtime_started = True


def _is_kubelet_entry(name: str) -> bool:
    """Whether a name is one kubelet reserves in secret volumes, as Streamlit
    1.68 tells them (#17944): its `..data` and `..<timestamp>` entries.
    Kubernetes refuses keys that start with `..`, so these never hold a
    secret, where a single-dot name such as `.dockerconfigjson` does."""
    return name.startswith("..")


def _missing_attr_error_message(attr_name: str) -> str:
    return f'st.secrets has no attribute "{attr_name}". {_MISSING_ENTRY_HINT}'


def _missing_key_error_message(key: str) -> str:
    return f'st.secrets has no key "{key}". {_MISSING_ENTRY_HINT}'


def _validate_secrets_value(value: Any, path: str = "") -> None:
    if isinstance(value, dict):
        for key, nested_value in value.items():
            if not isinstance(key, str):
                where = f"in '{path}'" if path else "at top level"
                raise TypeError(
                    "Dictionary keys in secrets must be strings, got "
                    f"{type(key).__name__!r} {where}."
                )
            _validate_secrets_value(nested_value, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for index, nested_value in enumerate(value):
            nested_path = f"{path}[{index}]" if path else f"[{index}]"
            _validate_secrets_value(nested_value, nested_path)
    elif type(value) not in _ALLOWED_SCALAR_TYPES:
        where = f" at '{path}'" if path else ""
        raise TypeError(
            f"Unsupported type '{type(value).__name__}'{where} in secrets. Allowed "
            "types are: str, int, float, bool, lists, and nested dicts."
        )


class AttrDict(Mapping[str, Any]):
    """A table of secrets, read by key or by attribute, and read-only."""

    def __init__(self, value: Mapping[str, Any]) -> None:
        self.__dict__["__nested_secrets__"] = dict(value)

    @staticmethod
    def _maybe_wrap_in_attr_dict(value: Any) -> Any:
        return AttrDict(value) if isinstance(value, Mapping) else value

    def __len__(self) -> int:
        return len(self.__nested_secrets__)

    def __iter__(self) -> Iterator[str]:
        keys: Iterator[str] = iter(self.__nested_secrets__)
        return keys

    def __getitem__(self, key: str) -> Any:
        try:
            return self._maybe_wrap_in_attr_dict(self.__nested_secrets__[key])
        except KeyError:
            raise KeyError(_missing_key_error_message(key)) from None

    def __getattr__(self, attr_name: str) -> Any:
        try:
            return self._maybe_wrap_in_attr_dict(self.__nested_secrets__[attr_name])
        except KeyError:
            raise AttributeError(_missing_attr_error_message(attr_name)) from None

    def __repr__(self) -> str:
        return repr(self.__nested_secrets__)

    # `Never`, as in Streamlit: a write or a deletion is a type error.
    def __setitem__(self, key: str, value: Never) -> NoReturn:
        raise TypeError("Secrets does not support item assignment.")

    def __delitem__(self, key: Never) -> NoReturn:
        raise TypeError("Secrets does not support item deletion.")

    def __setattr__(self, key: str, value: Never) -> NoReturn:
        raise TypeError("Secrets does not support attribute assignment.")

    def to_dict(self) -> dict[str, Any]:
        secrets: dict[str, Any] = deepcopy(self.__nested_secrets__)
        return secrets


class Secrets(Mapping[str, Any]):
    """`st.secrets`: read when first used, and read-only."""

    def __init__(self) -> None:
        self._secrets: Mapping[str, Any] | None = None
        self._lock = threading.RLock()
        self._programmatic_secrets: Mapping[str, Any] | None = None
        # Sent when secrets files change; connections listen to reconnect.
        self.file_change_listener = Signal()
        self._file_watchers_installed = False
        # The files of the secrets directories that are watched already.
        self._watched_directory_secret_files: set[str] = set()

    def load_if_toml_exists(self) -> bool:
        """Reads the secrets, if there are any; returns whether there were.

        A probe that never raises: a file that cannot be read, malformed or
        at an invalid path, counts as no secrets. The server's startup logs
        it (`load_at_startup`).
        """
        try:
            self._parse()
        except StreamlitSecretNotFoundError:
            return False
        return True

    def load_at_startup(self) -> None:
        """Reads the secrets as the server starts, as Streamlit 1.66's
        `prepare_streamlit_environment` does: missing ones are silent, and a
        file that cannot be read is logged, without its traceback, and the
        server goes on."""
        try:
            self._parse()
        except StreamlitSecretNotFoundError as error:
            if error.error_id != "no-secrets-found":
                _LOGGER.error("Failed to load secrets: %s", error)  # noqa: TRY400

    def _reset(self) -> None:
        with self._lock:
            if self._secrets is None:
                return
            for key, value in self._secrets.items():
                self._maybe_delete_environment_variable(key, value)
            self._secrets = None

    def _parse_toml_file(self, path: str) -> tuple[Mapping[str, Any], bool]:
        try:
            content = Path(path).read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}, False
        try:
            return tomllib.loads(content), True
        except (TypeError, tomllib.TOMLDecodeError) as error:
            raise StreamlitSecretNotFoundError(
                f"Error parsing secrets file at {path}: {error}",
                error_id="failed-parsing-secrets-file",
            ) from error

    def _parse_directory(self, path: str) -> tuple[Mapping[str, Any], bool]:
        """One secret per folder, its value the content of its one file, or
        a table of its files; kubelet's own entries are skipped."""
        secrets: dict[str, Any] = {}
        found = False
        for sub_folder_path in Path(path).iterdir():
            dirname = sub_folder_path.name
            if _is_kubelet_entry(dirname):
                continue
            if not sub_folder_path.is_dir():
                raise StreamlitSecretNotFoundError(
                    f"{sub_folder_path} is not a folder. To use directory based "
                    "secrets, mount every secret in a subfolder under the secret "
                    "directory",
                    error_id="secrets-directory-entry-not-folder",
                )
            sub_secrets = {}
            for file_path in sub_folder_path.iterdir():
                if _is_kubelet_entry(file_path.name) or file_path.is_dir():
                    continue
                sub_secrets[file_path.name] = file_path.read_text(
                    encoding="utf-8"
                ).strip()
                found = True
            if len(sub_secrets) == 1:
                secrets[dirname] = next(iter(sub_secrets.values()))
            else:
                secrets[dirname] = sub_secrets
        return secrets, found

    def _parse_file_path(self, path: str) -> tuple[Mapping[str, Any], bool]:
        if path.endswith(".toml"):
            return self._parse_toml_file(path)
        # os.path: an empty entry is no directory, where Path("") is ".".
        if os.path.isdir(path):  # noqa: PTH112
            return self._parse_directory(path)
        raise StreamlitSecretNotFoundError(
            f"Invalid secrets path: {path}: path is not a .toml file or a directory",
            error_id="invalid-secrets-path",
        )

    def _parse(self) -> Mapping[str, Any]:
        secrets = self._secrets
        if secrets is not None:
            return secrets
        with self._lock:
            if self._secrets is not None:
                return self._secrets
            self._maybe_install_file_watchers()
            secrets = {}
            file_paths = _config.get_option("secrets.files")
            found = False
            for path in file_paths:
                path_secrets, found_in_path = self._parse_file_path(path)
                found = found or found_in_path
                secrets.update(path_secrets)
            if not found:
                raise StreamlitSecretNotFoundError(
                    "No secrets found. Valid paths for a secrets.toml file or secret "
                    f"directories are: {', '.join(file_paths)}",
                    error_id="no-secrets-found",
                )
            for key, value in secrets.items():
                self._maybe_set_environment_variable(key, value)
            self._secrets = secrets
            return self._secrets

    def _maybe_install_file_watchers(self) -> None:
        """Watches the secrets files that exist, once, as Streamlit does,
        whatever `server.fileWatcherType` says."""
        from blitnoi import _watcher  # noqa: PLC0415 (import cycle)

        with self._lock:
            if self._file_watchers_installed:
                return
            for path in _config.get_option("secrets.files"):
                # Only the files that exist: an app often has one of them.
                is_directory = _watcher.watch_path(
                    path,
                    self._on_secrets_changed,
                    None if path.endswith(".toml") else "*",
                ) and not path.endswith(".toml")
                if is_directory:
                    # The directory's watch sees secrets added or removed;
                    # those of its files, values that change.
                    self._watch_directory_secret_files(path)
            self._file_watchers_installed = True

    def _watch_directory_secret_files(self, path: str) -> None:
        """Watches each secret file of a secrets directory, as Streamlit 1.68
        does (#17944): Kubernetes and Snowpark Container Services rotate a
        secret by replacing the files in its folder, which the directory's
        own entries do not always show. A file's watch compares its time,
        then its content, so a refresh that rewrites the same value is no
        change. Called with the lock held."""
        from blitnoi import _watcher  # noqa: PLC0415 (import cycle)

        for sub_folder in Path(path).iterdir():
            if _is_kubelet_entry(sub_folder.name) or not sub_folder.is_dir():
                continue
            for file in sub_folder.iterdir():
                file_path = str(file)
                if (
                    _is_kubelet_entry(file.name)
                    or not file.is_file()
                    or file_path in self._watched_directory_secret_files
                ):
                    continue
                # A file that cannot be read now is tried again at the next
                # reload; a removed one is a change, and its return too.
                if _watcher.watch_path(
                    file_path, self._on_secrets_changed, allow_nonexistent=True
                ):
                    self._watched_directory_secret_files.add(file_path)

    def _on_secrets_changed(self, changed_file_path: str) -> None:
        """Reads the secrets again; connections and sessions learn of it,
        when a value changed."""
        with self._lock:
            _LOGGER.debug("Secret path %s changed, reloading", changed_file_path)
            previous_secrets = self._secrets
            self._reset()
            try:
                self._parse()
            except OSError as error:
                # StreamlitSecretNotFoundError too, which is one. Raising
                # would end the watch that called: the next access reads the
                # secrets again, and raises this to the app.
                _LOGGER.warning(
                    "Could not reload secrets after %s changed: %s",
                    changed_file_path,
                    error,
                )
                return
            # Secrets given by code survive a reload.
            if self._programmatic_secrets:
                self.merge_programmatic_secrets(self._programmatic_secrets)
            # The files of the secret folders added since are watched.
            if self._file_watchers_installed:
                try:
                    for path in _config.get_option("secrets.files"):
                        if not path.endswith(".toml") and os.path.isdir(path):  # noqa: PTH112
                            self._watch_directory_secret_files(path)
                except OSError as error:
                    _LOGGER.warning(
                        "Could not watch new secret files after %s changed: %s",
                        changed_file_path,
                        error,
                    )
            # Each file of a secret with several has its own watch, so one
            # rotation reloads once per file: only a change is told.
            if self._secrets == previous_secrets:
                return
        self.file_change_listener.send()
        # As Streamlit 1.68's sessions (#18087): with file watching off, a
        # change of the secrets reruns no session, nor offers to.
        if _config.get_option("server.fileWatcherType") != "none":
            _blitnoi.notify_source_changed(None)

    def to_dict(self) -> dict[str, Any]:
        return {
            key: value.to_dict() if isinstance(value, AttrDict) else value
            for key, value in self._parse().items()
        }

    def merge_programmatic_secrets(
        self, programmatic_secrets: Mapping[str, Any]
    ) -> None:
        """Adds secrets given by code, over those of the files."""
        _validate_secrets_value(dict(programmatic_secrets))
        with self._lock:
            self._programmatic_secrets = programmatic_secrets
            current = dict(self._secrets) if self._secrets is not None else {}
            for key, value in programmatic_secrets.items():
                if key in current:
                    self._maybe_delete_environment_variable(key, current[key])
                current[key] = deepcopy(value)
                self._maybe_set_environment_variable(key, value)
            self._secrets = current

    @staticmethod
    def _maybe_set_environment_variable(key: Any, value: Any) -> None:
        if type(value) in {str, int, float}:
            os.environ[key] = str(value)

    @staticmethod
    def _maybe_delete_environment_variable(key: Any, value: Any) -> None:
        if type(value) in {str, int, float} and os.environ.get(key) == str(value):
            del os.environ[key]

    def __getattr__(self, key: str) -> Any:
        try:
            value = self._parse()[key]
        except (KeyError, FileNotFoundError):
            raise AttributeError(_missing_attr_error_message(key)) from None
        return AttrDict(value) if isinstance(value, Mapping) else value

    def __getitem__(self, key: str) -> Any:
        try:
            value = self._parse()[key]
        except KeyError:
            raise KeyError(_missing_key_error_message(key)) from None
        return AttrDict(value) if isinstance(value, Mapping) else value

    def __setitem__(self, key: str, value: Never) -> NoReturn:
        raise TypeError("Secrets does not support item assignment.")

    def __delitem__(self, key: Never) -> NoReturn:
        raise TypeError("Secrets does not support item deletion.")

    def __setattr__(self, key: str, value: Never) -> None:
        if key in _OWN_ATTRIBUTES:
            super().__setattr__(key, value)
        else:
            raise TypeError("Secrets does not support attribute assignment.")

    def __repr__(self) -> str:
        if not _runtime_started:
            return type(self).__name__
        return repr(self._parse())

    def __len__(self) -> int:
        return len(self._parse())

    def has_key(self, k: str) -> bool:
        return k in self._parse()

    def keys(self) -> KeysView[str]:
        return self._parse().keys()

    def values(self) -> ValuesView[Any]:
        return self._parse().values()

    def items(self) -> ItemsView[str, Any]:
        return self._parse().items()

    def __contains__(self, key: Any) -> bool:
        return key in self._parse()

    def __iter__(self) -> Iterator[str]:
        return iter(self._parse())


secrets_singleton = Secrets()
