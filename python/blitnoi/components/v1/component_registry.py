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
# Adapted from Streamlit 1.66's `streamlit.components.v1.component_registry`
# for Blitnoï.
"""`components.v1.declare_component`, as in Streamlit 1.66."""

from __future__ import annotations

import inspect
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blitnoi import _config
from blitnoi._state import current
from blitnoi.components._registry import registry
from blitnoi.components.v1.custom_component import CustomComponent

if TYPE_CHECKING:
    from types import FrameType


def _get_module_name(caller_frame: FrameType) -> str:
    """The caller's module, or for the main script, its file's name."""
    module = inspect.getmodule(caller_frame)
    if module is None:
        raise RuntimeError("module is None. This should never happen.")
    module_name = module.__name__
    if module_name == "__main__":
        file_path = inspect.getfile(caller_frame)
        filename = os.path.basename(file_path)
        module_name, _ = os.path.splitext(filename)
    return module_name


def declare_component(
    name: str,
    path: str | Path | None = None,
    url: str | None = None,
) -> CustomComponent:
    """Create a custom component and register it if there is a ``ScriptRunContext``."""
    if path is not None and isinstance(path, Path):
        path = str(path)
    current_frame = inspect.currentframe()
    if current_frame is None:
        raise RuntimeError("current_frame is None. This should never happen.")
    caller_frame = current_frame.f_back
    if caller_frame is None:
        raise RuntimeError("caller_frame is None. This should never happen.")
    module_name = _get_module_name(caller_frame)
    component_name = f"{module_name}.{name}"
    if not url and (
        component_base_path := _config.get_option("server.customComponentBaseUrlPath")
    ):
        url = f"{component_base_path}/{component_name}/"
    component = CustomComponent(
        name=component_name, path=path, url=url, module_name=module_name
    )
    if current() is not None:
        registry.register_component(component)
    return component


class ComponentRegistry:
    """Kept for the custom components that use it."""

    @classmethod
    def instance(cls) -> Any:
        return registry
