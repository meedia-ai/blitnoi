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
# Adapted from Streamlit 1.66's `streamlit.components.v2.component_path_utils`
# for Blitnoï.
"""Path checks for components v2, as Streamlit's `ComponentPathUtils`."""

from __future__ import annotations

import logging
from pathlib import Path

from blitnoi.components._registry import is_unsafe_path_pattern
from blitnoi.errors import StreamlitComponentRegistryError

_LOGGER = logging.getLogger(__name__)


class ComponentPathUtils:
    """Utility class for component path operations and security validation."""

    @staticmethod
    def has_glob_characters(path: str) -> bool:
        return any(char in path for char in ("*", "?", "[", "]"))

    @staticmethod
    def validate_path_security(path: str) -> None:
        ComponentPathUtils._assert_relative_no_traversal(path, label="component paths")

    @staticmethod
    def resolve_glob_pattern(pattern: str, package_root: Path) -> Path:
        """The one file a glob pattern matches in the package root."""
        ComponentPathUtils._assert_relative_no_traversal(pattern, label="glob patterns")
        validated = []
        for file_path in package_root.glob(pattern):
            try:
                resolved = file_path.resolve()
                if not resolved.is_relative_to(package_root.resolve()):
                    _LOGGER.warning("Skipping file outside package root: %s", resolved)
                    continue
                validated.append(resolved)
            except (OSError, ValueError) as e:
                _LOGGER.warning("Failed to resolve path %s: %s", file_path, e)
        if len(validated) == 0:
            raise StreamlitComponentRegistryError(
                f"No files found matching pattern '{pattern}' in package root {package_root}"
            )
        if len(validated) > 1:
            file_list = ", ".join(str(f) for f in validated)
            raise StreamlitComponentRegistryError(
                f"Multiple files found matching pattern '{pattern}': {file_list}. "
                "Exactly one file must match the pattern."
            )
        return Path(validated[0])

    @staticmethod
    def _assert_relative_no_traversal(path: str, *, label: str) -> None:
        if is_unsafe_path_pattern(path):
            segments = [seg for seg in path.replace("\\", "/").split("/") if seg]
            if ".." in segments:
                raise StreamlitComponentRegistryError(
                    f"Path traversal attempts are not allowed in {label}: {path}"
                )
            raise StreamlitComponentRegistryError(
                f"Unsafe paths are not allowed in {label}: {path}"
            )

    @staticmethod
    def ensure_within_root(abs_path: Path, root: Path, *, kind: str) -> None:
        try:
            resolved = abs_path.resolve()
            root_resolved = root.resolve()
        except Exception as e:
            raise StreamlitComponentRegistryError(
                f"Failed to resolve {kind} path '{abs_path}': {e}"
            ) from e
        if not resolved.is_relative_to(root_resolved):
            raise StreamlitComponentRegistryError(
                f"{kind} path '{abs_path}' is outside the declared asset_dir '{root}'."
            )

    @staticmethod
    def looks_like_inline_content(value: str) -> bool:
        """Whether a string is inline JS or CSS, rather than a file path."""
        s = value.strip()
        if "\n" in s or "\r" in s:
            return True
        if ComponentPathUtils.has_glob_characters(s):
            return False
        if s.startswith(("./", "/", "\\")):
            return False
        if "/" in s or "\\" in s:
            return False
        return not s.lower().endswith((".js", ".css", ".mjs", ".cjs"))
