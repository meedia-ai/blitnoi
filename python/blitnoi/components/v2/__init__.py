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
# Parts adapted from Streamlit's
# `streamlit.components.v2` for Blitnoï.
"""`st.components.v2`, as in Streamlit 1.66: components with HTML, CSS and
JavaScript of their own, which share state and events with the script."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from blitnoi.components.v2.component_manager import (
    build_definition_with_validation,
    get_bidi_component_manager,
)
from blitnoi.errors import StreamlitInvalidParameterTypeError

if TYPE_CHECKING:
    from collections.abc import Callable

    from blitnoi.components.v2.types import ComponentRenderer

_LOGGER = logging.getLogger("blitnoi.deprecation_util")


def _register_component(
    name: str,
    html: str | None = None,
    css: str | None = None,
    js: str | None = None,
) -> str:
    """Registers a component; returns its key."""
    for param_name, param_value in (("css", css), ("js", js)):
        if param_value is not None and not isinstance(param_value, str):
            raise StreamlitInvalidParameterTypeError(
                param_name,
                type(param_value).__name__,
                ["str", "None"],
                detail="Pass a string path or glob.",
            )
    component_key = name
    manager = get_bidi_component_manager()
    manager.register(
        build_definition_with_validation(
            manager=manager, component_key=component_key, html=html, css=css, js=js
        )
    )
    manager.record_api_inputs(component_key, css, js)
    return component_key


def _create_component_callable(
    name: str,
    *,
    html: str | None = None,
    css: str | None = None,
    js: str | None = None,
    isolate_styles: bool = True,
) -> Callable[..., Any]:
    """Registers a component, and returns the command that mounts it."""
    component_key = _register_component(name=name, html=html, css=css, js=js)

    def _mount_component(
        *,
        key: str | None = None,
        data: Any | None = None,
        default: dict[str, Any] | None = None,
        width: Any = "stretch",
        height: Any = "content",
        **on_callbacks: Any,
    ) -> Any:
        """Mount the component."""
        import blitnoi as bn  # noqa: PLC0415

        if "isolate_styles" in on_callbacks:
            on_callbacks.pop("isolate_styles", None)
            _LOGGER.warning(
                "Passing `isolate_styles` when mounting a component created via "
                "`st.components.v2.component` is deprecated and will be ignored. "
                "Set `isolate_styles` when creating the component instead "
                "(`st.components.v2.component(..., isolate_styles=...)`)."
            )
        return bn._bidi_component(
            component_key,
            key=key,
            isolate_styles=isolate_styles,
            data=data,
            default=default,
            width=width,
            height=height,
            **on_callbacks,
        )

    return _mount_component


def component(
    name: str,
    *,
    html: str | None = None,
    css: str | None = None,
    js: str | None = None,
    isolate_styles: bool = True,
) -> ComponentRenderer:
    """Register an ``st.components.v2`` component and return a callable to mount it."""
    return _create_component_callable(
        name, html=html, css=css, js=js, isolate_styles=isolate_styles
    )


__all__ = ["component"]
