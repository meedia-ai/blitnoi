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
# Adapted from Streamlit 1.66's `streamlit.components.v2.component_registry`
# for Blitnoï.
"""The definitions of components v2, and their registry, as in Streamlit."""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from blitnoi.components.v2.component_path_utils import ComponentPathUtils
from blitnoi.errors import StreamlitComponentRegistryError

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class BidiComponentDefinition:
    """A component's HTML, CSS and JavaScript, inline or as files of its
    asset folder, which the server serves."""

    name: str
    html: str | None = None
    css: str | None = None
    js: str | None = None
    _has_css_path: bool = field(default=False, init=False, repr=False)
    _has_js_path: bool = field(default=False, init=False, repr=False)
    _source_paths: dict[str, str] = field(default_factory=dict, init=False, repr=False)
    css_asset_relative_path: str | None = None
    js_asset_relative_path: str | None = None

    def __post_init__(self) -> None:
        source_paths = {}
        is_css_path, css_path = self._is_file_path(self.css)
        is_js_path, js_path = self._is_file_path(self.js)
        if css_path:
            source_paths["css"] = os.path.dirname(css_path)
        if js_path:
            source_paths["js"] = os.path.dirname(js_path)
        object.__setattr__(self, "_has_css_path", is_css_path)
        object.__setattr__(self, "_has_js_path", is_js_path)
        object.__setattr__(self, "_source_paths", source_paths)

    def _is_file_path(self, content: str | None) -> tuple[bool, str | None]:
        if content is None:
            return False, None
        if isinstance(content, str):
            stripped = content.strip()
            if not ComponentPathUtils.looks_like_inline_content(stripped):
                if os.path.isabs(content):
                    if not Path(content).exists():
                        raise ValueError(f"File does not exist: {content}")
                    return True, content
                raise ValueError(
                    "Relative file paths are not accepted in BidiComponentDefinition; "
                    "pass absolute, pre-validated paths from the v2 API."
                )
        return False, None

    @property
    def is_placeholder(self) -> bool:
        return self.html is None and self.css is None and self.js is None

    @property
    def css_url(self) -> str | None:
        return self._derive_asset_url(
            has_path=self._has_css_path,
            value=self.css,
            override=self.css_asset_relative_path,
        )

    @property
    def js_url(self) -> str | None:
        return self._derive_asset_url(
            has_path=self._has_js_path,
            value=self.js,
            override=self.js_asset_relative_path,
        )

    def _derive_asset_url(
        self, *, has_path: bool, value: str | None, override: str | None
    ) -> str | None:
        if not has_path:
            return None
        if override:
            return override
        path_str = str(value)
        if os.path.isabs(path_str):
            return os.path.basename(path_str)
        norm = path_str.replace("\\", "/").removeprefix("./")
        return norm if "/" in norm else os.path.basename(norm)

    @property
    def css_content(self) -> str | None:
        if self._has_css_path or self.css is None:
            return None
        return str(self.css)

    @property
    def js_content(self) -> str | None:
        if self._has_js_path or self.js is None:
            return None
        return str(self.js)

    @property
    def html_content(self) -> str | None:
        return self.html

    @property
    def source_paths(self) -> dict[str, str]:
        return self._source_paths


class BidiComponentRegistry:
    """The component definitions, by name, in a thread-safe mapping."""

    def __init__(self) -> None:
        self._components: dict[str, BidiComponentDefinition] = {}
        self._lock = threading.Lock()

    def register_components_from_definitions(
        self, component_definitions: dict[str, dict[str, Any]]
    ) -> None:
        with self._lock:
            for comp_name, comp_def_data in component_definitions.items():
                name = comp_def_data.get("name")
                if not name:
                    raise ValueError(
                        f"Component definition for key '{comp_name}' is missing required 'name' field"
                    )
                self._components[comp_name] = BidiComponentDefinition(
                    name=name,
                    js=comp_def_data.get("js"),
                    css=comp_def_data.get("css"),
                    html=comp_def_data.get("html"),
                    css_asset_relative_path=comp_def_data.get(
                        "css_asset_relative_path"
                    ),
                    js_asset_relative_path=comp_def_data.get("js_asset_relative_path"),
                )

    def register(self, definition: BidiComponentDefinition) -> None:
        with self._lock:
            name = definition.name
            existing = self._components.get(name)
            if (
                existing is not None
                and existing != definition
                and not existing.is_placeholder
            ):
                _LOGGER.warning(
                    "Component %s is already registered. Overwriting "
                    "previous definition. This may lead to unexpected behavior "
                    "if different modules register the same component name with "
                    "different definitions.",
                    name,
                )
            self._components[name] = definition

    def get(self, name: str) -> BidiComponentDefinition | None:
        with self._lock:
            return self._components.get(name)

    def unregister(self, name: str) -> None:
        with self._lock:
            self._components.pop(name, None)

    def clear(self) -> None:
        with self._lock:
            self._components.clear()

    def update_component(self, definition: BidiComponentDefinition) -> None:
        with self._lock:
            if definition.name not in self._components:
                raise StreamlitComponentRegistryError(
                    f"Cannot update unregistered component: {definition.name}"
                )
            self._components[definition.name] = definition
