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
# Parts adapted from Streamlit 1.66's
# `streamlit.components.v2.component_manager` and
# `streamlit.components.v2.component_definition_resolver` for Blitnoï.
"""The manager of components v2: their registry, the asset folders of the
components installed packages declare, and the files the server serves at
/_stcore/bidi-components/<component>/<path>."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blitnoi.components._registry import build_safe_abspath, guess_content_type
from blitnoi.components.v2.component_path_utils import ComponentPathUtils
from blitnoi.components.v2.component_registry import (
    BidiComponentDefinition,
    BidiComponentRegistry,
)
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)


@dataclass
class _ApiInputs:
    css: str | None
    js: str | None


class BidiComponentManager:
    """The registry of components v2, with the asset folders of installed
    components."""

    def __init__(self, registry: BidiComponentRegistry | None = None) -> None:
        self._registry = registry or BidiComponentRegistry()
        self._asset_roots: dict[str, Path] = {}
        self._api_inputs: dict[str, _ApiInputs] = {}
        self._api_inputs_lock = threading.Lock()

    def record_api_inputs(
        self, component_key: str, css: str | None, js: str | None
    ) -> None:
        with self._api_inputs_lock:
            self._api_inputs[component_key] = _ApiInputs(css=css, js=js)

    def register(self, definition: BidiComponentDefinition) -> None:
        self._registry.register(definition)

    def register_from_manifest(self, manifest: Any, package_root: Path) -> None:
        """Registers the components of an installed package, with their
        asset folders, as placeholders until the script defines them."""
        definitions = {}
        for config in manifest.components:
            name = f"{manifest.name}.{config.name}"
            asset_root = config.resolve_asset_root(package_root)
            if asset_root is not None:
                self._asset_roots[name] = asset_root
            definitions[name] = {"name": name}
        self._registry.register_components_from_definitions(definitions)

    def discover_and_register_components(self) -> None:
        """Registers the components installed packages declare, as Streamlit
        does when it starts."""
        try:
            from blitnoi.components.v2.manifest_scanner import (  # noqa: PLC0415
                scan_component_manifests,
            )

            for manifest, package_root in scan_component_manifests():
                self.register_from_manifest(manifest, package_root)
        except Exception as e:  # noqa: BLE001
            _LOGGER.warning("Failed to scan component manifests: %s", e)

    def get(self, name: str) -> BidiComponentDefinition | None:
        return self._registry.get(name)

    def get_component_asset_root(self, name: str) -> Path | None:
        return self._asset_roots.get(name)

    def get_component_path(self, name: str) -> str | None:
        asset_root = self._asset_roots.get(name)
        return str(asset_root) if asset_root is not None else None

    def unregister(self, name: str) -> None:
        self._registry.unregister(name)

    def clear(self) -> None:
        self._registry.clear()

    def build_definition_with_validation(
        self,
        *,
        component_key: str,
        html: str | None,
        css: str | None,
        js: str | None,
    ) -> BidiComponentDefinition:
        return build_definition_with_validation(
            manager=self, component_key=component_key, html=html, css=css, js=js
        )


def build_definition_with_validation(
    *,
    manager: BidiComponentManager,
    component_key: str,
    html: str | None,
    css: str | None,
    js: str | None,
) -> BidiComponentDefinition:
    """A definition, with its CSS and JavaScript inline, or as files of the
    component's asset folder, checked as Streamlit checks them."""
    asset_root = manager.get_component_asset_root(component_key)

    def resolve(value: str | None, *, kind: str) -> tuple[str | None, str | None]:
        if value is None:
            return None, None
        if ComponentPathUtils.looks_like_inline_content(value):
            return value, None
        if asset_root is None:
            raise StreamlitAPIException(
                f"Component '{component_key}' must be declared in pyproject.toml "
                f"with asset_dir to use file-backed {kind}.",
                error_id="component-missing-asset-dir",
            )
        if ComponentPathUtils.has_glob_characters(value):
            resolved = ComponentPathUtils.resolve_glob_pattern(value, asset_root)
            ComponentPathUtils.ensure_within_root(resolved, asset_root, kind=kind)
            return str(resolved), str(
                resolved.resolve().relative_to(asset_root.resolve()).as_posix()
            )
        ComponentPathUtils.validate_path_security(value)
        candidate = asset_root / Path(value)
        ComponentPathUtils.ensure_within_root(candidate, asset_root, kind=kind)
        resolved_candidate = candidate.resolve()
        return str(resolved_candidate), str(
            resolved_candidate.relative_to(asset_root.resolve()).as_posix()
        )

    css_value, css_rel = resolve(css, kind="css")
    js_value, js_rel = resolve(js, kind="js")
    return BidiComponentDefinition(
        name=component_key,
        html=html,
        css=css_value,
        js=js_value,
        css_asset_relative_path=css_rel,
        js_asset_relative_path=js_rel,
    )


_manager = BidiComponentManager()


def get_bidi_component_manager() -> BidiComponentManager:
    """The manager of the process's components v2."""
    return _manager


def component_file(name: str, filename: str) -> tuple[str, str, str]:
    """What the server answers for a file of a component, as `(kind, path,
    content type)`: kind is "file", "not_found" or "bad_request"."""
    if not name or _manager.get(name) is None:
        return "not_found", "", ""
    component_root = _manager.get_component_path(name)
    if component_root is None or not filename or filename.endswith("/"):
        return "not_found", "", ""
    abspath = build_safe_abspath(component_root, filename)
    if abspath is None:
        return "bad_request", "", ""
    if Path(abspath).is_dir():
        return "not_found", "", ""
    return "file", abspath, guess_content_type(abspath)
