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
# Adapted from Streamlit 1.66's
# `streamlit.components.lib.local_component_registry`,
# `streamlit.components.types.base_component_registry` and
# `streamlit.web.server.component_file_utils` for Blitnoï.
"""The custom components the app declared, whose files the server serves at
/component/<name>/<path>, as Streamlit's `LocalComponentRegistry` keeps them."""

from __future__ import annotations

import logging
import mimetypes
import os
import string
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from blitnoi.errors import StreamlitAPIException

if TYPE_CHECKING:
    from blitnoi.components.types.base_custom_component import BaseCustomComponent

_LOGGER = logging.getLogger(__name__)
_OCTET_STREAM = "application/octet-stream"


class LocalComponentRegistry:
    def __init__(self) -> None:
        self._components: dict[str, BaseCustomComponent] = {}
        self._lock = threading.Lock()

    def register_component(self, component: BaseCustomComponent) -> None:
        """Registers a component; one with a path must have its folder."""
        abspath = component.abspath
        if abspath is not None and not Path(abspath).is_dir():
            raise StreamlitAPIException(
                f"No such component directory: '{abspath}'",
                error_id="custom-component-directory-not-found",
            )
        with self._lock:
            existing = self._components.get(component.name)
            self._components[component.name] = component
        if existing is not None and component != existing:
            _LOGGER.warning(
                "%s overriding previously-registered %s", component, existing
            )
        _LOGGER.debug("Registered component %s", component)

    def get_component_path(self, name: str) -> str | None:
        """The folder of the component, None when it has none or is unknown."""
        component = self._components.get(name, None)
        return component.abspath if component is not None else None

    def get_module_name(self, name: str) -> str | None:
        component = self._components.get(name, None)
        return component.module_name if component is not None else None

    def get_component(self, name: str) -> BaseCustomComponent | None:
        return self._components.get(name, None)

    def get_components(self) -> list[BaseCustomComponent]:
        return list(self._components.values())


registry = LocalComponentRegistry()


def is_windows_unc_path(path: str) -> bool:
    """Whether `path` is a Windows UNC or device namespace path, with any
    two leading separators."""
    return path.replace("/", "\\").startswith("\\\\")


def is_unsafe_path_pattern(path: str) -> bool:
    """Streamlit's `is_unsafe_path_pattern`: null bytes, UNC, drive or
    absolute paths, and traversals."""
    if "\x00" in path:
        return True
    if is_windows_unc_path(path):
        return True
    if len(path) >= 2 and path[0] in string.ascii_letters and path[1] == ":":
        return True
    if path.startswith(("\\", "/")):
        return True
    if os.path.isabs(path):
        return True
    segments = [seg for seg in path.replace("\\", "/").split("/") if seg]
    return ".." in segments


def build_safe_abspath(component_root: str, relative_url_path: str) -> str | None:
    """Streamlit's `build_safe_abspath`: the file inside the component's
    folder, or None when the path could reach outside it."""
    if is_unsafe_path_pattern(relative_url_path):
        return None
    root_real = os.path.realpath(component_root)
    candidate = os.path.normpath(os.path.join(root_real, relative_url_path))
    candidate_real = os.path.realpath(candidate)
    try:
        if os.path.commonpath([root_real, candidate_real]) != root_real:
            return None
    except ValueError:
        return None
    return candidate_real


def guess_content_type(abspath: str) -> str:
    """Streamlit's `guess_content_type`."""
    mime_type, encoding = mimetypes.guess_type(abspath)
    if encoding == "gzip":
        return "application/gzip"
    if encoding is not None:
        return _OCTET_STREAM
    if mime_type is not None:
        return mime_type
    return _OCTET_STREAM


def component_file(name: str, filename: str) -> tuple[str, str, str]:
    """What the server answers for a file of a component, as
    `(kind, path, content type)`: kind is "file", "not_found" or
    "bad_request"."""
    component_root = registry.get_component_path(name)
    if component_root is None:
        return "not_found", "", ""
    abspath = build_safe_abspath(component_root, filename)
    if abspath is None:
        return "bad_request", "", ""
    return "file", abspath, guess_content_type(abspath)
