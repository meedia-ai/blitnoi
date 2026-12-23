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
# `streamlit.runtime.state.widgets` for Blitnoï.
"""Internals of the components package that custom components use, as
Streamlit 1.66 keeps them importable."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from blitnoi.components.v1.component_registry import declare_component
from blitnoi.components.v1.custom_component import (
    CustomComponent,
    MarshallComponentException,
)

T = TypeVar("T")

__all__ = [
    "CustomComponent",
    "MarshallComponentException",
    "declare_component",
    "register_widget",
]


@dataclass(frozen=True)
class RegisterWidgetResult(Generic[T]):
    """What registering a widget gives: its value, and whether the browser
    must be sent it."""

    value: T
    value_changed: bool

    @classmethod
    def failure(cls, deserializer: Any) -> RegisterWidgetResult[T]:
        return cls(value=deserializer(None), value_changed=False)


def register_widget(
    element_id: str,
    *,
    deserializer: Any,
    serializer: Any,
    ctx: Any = None,
    callbacks: dict[str, Any] | None = None,
    on_change_handler: Any = None,
    args: Any = None,
    kwargs: Any = None,
    value_type: str,
    presenter: Any = None,
    bind: str | None = None,
    persist_state: str | None = None,
    formatted_options: list[str] | None = None,
    clearable: bool | None = None,
    max_array_length: int | None = None,
    allow_url_duplicates: bool = False,
    disabled: bool = False,
) -> RegisterWidgetResult[Any]:
    """Streamlit's `register_widget`, for the custom components that call
    it: registers a widget, and returns its current value."""
    from blitnoi._state import current  # noqa: PLC0415
    from blitnoi._widgets import _register  # noqa: PLC0415

    if ctx is None and current() is None:
        return RegisterWidgetResult.failure(deserializer)
    # The user key is what follows the hash in the element ID.
    user_key = element_id.split("-", 2)[-1] if element_id.count("-") >= 2 else None
    if user_key == "None":
        user_key = None
    value, changed = _register(
        element_id,
        user_key,
        deserializer,
        value_type,
        on_change_handler,
        args,
        kwargs,
        disabled,
        serializer,
        bind=bind,
        persist_state=persist_state,
        formatted_options=formatted_options,
        clearable=clearable,
        max_array_length=max_array_length,
        allow_url_duplicates=allow_url_duplicates,
    )
    return RegisterWidgetResult(value, changed)
