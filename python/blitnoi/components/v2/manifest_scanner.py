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
# Adapted from Streamlit 1.66's `streamlit.components.v2.manifest_scanner` for
# Blitnoï.
"""The components v2 of installed packages, as Streamlit 1.66 finds them:
packages with a `pyproject.toml` whose `[tool.streamlit.component]` table
declares components and their asset folders."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import logging
import os
import re
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blitnoi.components.v2.component_path_utils import ComponentPathUtils
from blitnoi.errors import StreamlitComponentRegistryError

_LOGGER = logging.getLogger(__name__)


def _normalize_package_name(dist_name: str) -> str:
    """The importable name of a distribution: hyphens become underscores."""
    return dist_name.replace("-", "_")


def _canonicalize_name(name: str) -> str:
    """`packaging.utils.canonicalize_name`, as PEP 503 normalizes names."""
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass
class ComponentConfig:
    """A component of a manifest, and its asset folder, if any."""

    name: str
    asset_dir: str | None = None

    @staticmethod
    def from_dict(config: dict[str, Any]) -> ComponentConfig:
        name_value = config.get("name")
        if not isinstance(name_value, str) or not name_value:
            raise ValueError("Component entry missing required 'name' field")
        asset_dir_value = config.get("asset_dir")
        if asset_dir_value is not None and not isinstance(asset_dir_value, str):
            raise ValueError("'asset_dir' must be a string")
        return ComponentConfig(name=name_value, asset_dir=asset_dir_value)

    @staticmethod
    def parse_or_none(config: dict[str, Any]) -> ComponentConfig | None:
        try:
            return ComponentConfig.from_dict(config)
        except Exception as e:  # noqa: BLE001
            _LOGGER.debug("Skipping malformed component entry: %s", e)
            return None

    def resolve_asset_root(self, package_root: Path) -> Path | None:
        """The component's asset folder, which must be in the package."""
        if self.asset_dir is None:
            return None
        ComponentPathUtils.validate_path_security(self.asset_dir)
        asset_root = (package_root / self.asset_dir).resolve()
        if not asset_root.exists() or not asset_root.is_dir():
            raise StreamlitComponentRegistryError(
                f"Declared asset_dir '{self.asset_dir}' for component '{self.name}' "
                f"does not exist or is not a directory under package root '{package_root}'."
            )
        ComponentPathUtils.ensure_within_root(
            abs_path=asset_root, root=package_root.resolve(), kind="asset_dir"
        )
        return asset_root


@dataclass
class ComponentManifest:
    """The components a package declares."""

    name: str
    version: str
    components: list[ComponentConfig]


def _is_likely_streamlit_component_package(
    dist: importlib.metadata.Distribution,
) -> bool:
    """Whether a package may have components, before reading its files."""
    dist_name = dist.name
    if not isinstance(dist_name, str) or not dist_name:
        return False
    name = dist_name.lower()
    summary = dist.metadata["Summary"].lower() if "Summary" in dist.metadata else ""
    if "streamlit" in name or "streamlit" in summary:
        return True
    try:
        for requirement in dist.metadata.get_all("Requires-Dist") or []:
            if requirement and "streamlit" in requirement.lower():
                return True
    except Exception as e:  # noqa: BLE001
        _LOGGER.debug(
            "Failed to parse package metadata for streamlit component detection: %s", e
        )
    return name.startswith(("streamlit-", "streamlit_", "st-", "st_"))


def _validate_pyproject_for_package(
    pyproject_path: Path, dist_name: str, package_name: str
) -> bool:
    """Whether a `pyproject.toml` is that of the package."""
    try:
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        project_name = data.get("project", {}).get("name")
        if not project_name:
            project_name = (
                data.get("tool", {}).get("setuptools", {}).get("package-name")
            )
        matches = bool(project_name) and _canonicalize_name(project_name) in {
            _canonicalize_name(dist_name),
            _canonicalize_name(package_name),
        }
    except Exception as e:  # noqa: BLE001
        _LOGGER.debug(
            "Error validating pyproject.toml at %s for %s: %s",
            pyproject_path,
            dist_name,
            e,
        )
        return False
    return matches


def _pyproject_via_read_text(dist: importlib.metadata.Distribution) -> Path | None:
    package_name = _normalize_package_name(dist.name)
    try:
        if hasattr(dist, "read_text"):
            content = dist.read_text("pyproject.toml")
            if content and dist.files:
                for file in dist.files:
                    if "__init__.py" in str(file) or ".py" in str(file):
                        try:
                            current_dir = Path(str(dist.locate_file(file))).parent
                            for search_dir in (current_dir, current_dir.parent):
                                candidate = search_dir / "pyproject.toml"
                                if (
                                    candidate.exists()
                                    and _validate_pyproject_for_package(
                                        candidate, dist.name, package_name
                                    )
                                ):
                                    return candidate
                            break
                        except Exception:  # noqa: BLE001, S112
                            continue
    except Exception:  # noqa: BLE001
        return None
    return None


def _pyproject_via_dist_files(dist: importlib.metadata.Distribution) -> Path | None:
    package_name = _normalize_package_name(dist.name)
    for file in getattr(dist, "files", None) or []:
        if getattr(file, "name", None) == "pyproject.toml" or str(file).endswith(
            "pyproject.toml"
        ):
            try:
                candidate = Path(str(dist.locate_file(file)))
                if _validate_pyproject_for_package(candidate, dist.name, package_name):
                    return candidate
            except Exception:  # noqa: BLE001, S112
                continue
    return None


def _pyproject_via_import_spec(
    dist: importlib.metadata.Distribution, package_name: str
) -> Path | None:
    try:
        spec = importlib.util.find_spec(package_name)
        if spec and spec.origin:
            package_dir = Path(spec.origin).parent
            for search_dir in (package_dir, package_dir.parent):
                candidate = search_dir / "pyproject.toml"
                if candidate.exists() and _validate_pyproject_for_package(
                    candidate, dist.name, package_name
                ):
                    return candidate
    except Exception:  # noqa: BLE001
        return None
    return None


def _find_package_pyproject_toml(dist: importlib.metadata.Distribution) -> Path | None:
    package_name = _normalize_package_name(dist.name)
    for finder in (
        _pyproject_via_read_text,
        _pyproject_via_dist_files,
        lambda d: _pyproject_via_import_spec(d, package_name),
    ):
        result = finder(dist)
        if result is not None:
            return result
    return None


def _extract_components(data: dict[str, Any]) -> list[dict[str, Any]] | None:
    component_table = data.get("tool", {}).get("streamlit", {}).get("component")
    if not component_table:
        return None
    raw = component_table.get("components")
    if not isinstance(raw, list):
        return None
    return [item for item in raw if isinstance(item, dict)] or None


def _resolve_package_root(
    dist: importlib.metadata.Distribution, package_name: str, pyproject_path: Path
) -> Path:
    package_root: Path | None = None
    try:
        spec = importlib.util.find_spec(package_name)
        if spec and spec.origin:
            package_root = Path(spec.origin).parent
    except Exception as e:  # noqa: BLE001
        _LOGGER.debug(
            "Failed to resolve package root via import spec for %s: %s",
            package_name,
            e,
        )
    if not package_root:
        for file in getattr(dist, "files", None) or []:
            if package_name in str(file) and "__init__.py" in str(file):
                try:
                    package_root = Path(str(dist.locate_file(file))).parent
                    break
                except Exception as e:  # noqa: BLE001
                    _LOGGER.debug(
                        "Failed to resolve package root via dist files for %s: %s",
                        package_name,
                        e,
                    )
    return package_root or pyproject_path.parent


def _process_single_package(
    dist: importlib.metadata.Distribution,
) -> tuple[ComponentManifest, Path] | None:
    try:
        pyproject_path = _find_package_pyproject_toml(dist)
        if not pyproject_path:
            return None
        try:
            data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            _LOGGER.debug("Failed to parse pyproject.toml at %s: %s", pyproject_path, e)
            return None
        raw_components = _extract_components(data)
        if not raw_components:
            return None
        package_name = _normalize_package_name(dist.name)
        package_root = _resolve_package_root(dist, package_name, pyproject_path)
        project = data.get("project", {})
        components = [
            parsed
            for comp in raw_components
            if (parsed := ComponentConfig.parse_or_none(comp)) is not None
        ]
        if not components:
            return None
        manifest = ComponentManifest(
            name=project.get("name") or dist.name,
            version=project.get("version") or dist.version or "0.0.0",
            components=components,
        )
    except Exception as e:  # noqa: BLE001
        _LOGGER.debug(
            "Unexpected error processing distribution %s: %s",
            getattr(dist, "name", "<unknown>"),
            e,
        )
        return None
    return manifest, package_root


def scan_component_manifests(
    max_workers: int | None = None,
) -> list[tuple[ComponentManifest, Path]]:
    """The manifests of the installed packages that declare components."""
    candidates = [
        dist
        for dist in importlib.metadata.distributions()
        if _is_likely_streamlit_component_package(dist)
    ]
    if not candidates:
        return []
    # The browser has no threads (docs/specs/wasm_spike.md): one package
    # after the other.
    if sys.platform == "emscripten":
        return [
            result
            for result in (_process_single_package(dist) for dist in candidates)
            if result
        ]
    if max_workers is None:
        max_workers = min(32, (os.cpu_count() or 1) + 4)
    max_workers = min(max_workers, len(candidates), 16)
    manifests: list[tuple[ComponentManifest, Path]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [
            executor.submit(_process_single_package, dist) for dist in candidates
        ]
        for future in as_completed(futures):
            result = future.result()
            if result:
                manifests.append(result)
    return manifests
