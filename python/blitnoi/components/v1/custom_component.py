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
# `streamlit.components.v1.custom_component` for Blitnoï.
"""Instances of custom components, as Streamlit 1.66 marshals them."""

from __future__ import annotations

import json  # what Streamlit also writes, byte for byte (see blitnoi._json)
from typing import Any, NamedTuple, TypeGuard

from blitnoi import _agent_spec, _blitnoi, _json
from blitnoi._caching import check_cache_replay_rules
from blitnoi._dataframe_util import is_dataframe_like
from blitnoi._state import current, element_id
from blitnoi._widgets import _register
from blitnoi.components.types.base_custom_component import (
    BaseCustomComponent,
    MarshallComponentException,
)
from blitnoi.errors import (
    StreamlitInvalidParameterTypeError,
    StreamlitValueError,
)

__all__ = ["CustomComponent", "MarshallComponentException"]


class ArrowTable(NamedTuple):
    """A table a component sent: its data, index and columns, as Arrow
    streams, as Streamlit's `ArrowTable` protobuf holds them."""

    data: bytes
    # Streamlit's name, which shadows tuple.index.
    index: bytes  # type: ignore[assignment]
    columns: bytes


def _is_bytes_like(value: Any) -> TypeGuard[bytes | bytearray | memoryview]:
    return isinstance(value, (bytes, bytearray, memoryview))


class CustomComponent(BaseCustomComponent):
    """A Custom Component declaration."""

    def __call__(
        self,
        *args: Any,
        default: Any = None,
        key: str | None = None,
        on_change: Any = None,
        tab_index: int | None = None,
        **kwargs: Any,
    ) -> Any:
        """An alias for create_instance."""
        return self.create_instance(
            *args,
            default=default,
            key=key,
            on_change=on_change,
            tab_index=tab_index,
            **kwargs,
        )

    def create_instance(
        self,
        *args: Any,
        default: Any = None,
        key: str | None = None,
        on_change: Any = None,
        tab_index: int | None = None,
        **kwargs: Any,
    ) -> Any:
        """Create a new instance of the component."""
        if len(args) > 0:
            raise MarshallComponentException(f"Argument '{args[0]}' needs a label")
        if tab_index is not None:
            if isinstance(tab_index, bool) or not isinstance(tab_index, int):
                raise StreamlitInvalidParameterTypeError(
                    "tab_index", type(tab_index).__name__, ["int"]
                )
            if tab_index < -1:
                raise StreamlitValueError(
                    "tab_index", ["None", "-1", "a non-negative integer"]
                )
        from blitnoi.components.v1 import component_arrow  # noqa: PLC0415

        check_cache_replay_rules()
        # The special 'default' and 'key' params go to the frontend too.
        all_args = dict(kwargs, default=default, key=key)
        json_args = {}
        special_args: list[tuple[str, Any, Any]] = []
        for arg_name, arg_val in all_args.items():
            if _is_bytes_like(arg_val):
                special_args.append((arg_name, bytes(arg_val), None))
            elif is_dataframe_like(arg_val):
                special_args.append((arg_name, None, component_arrow.marshall(arg_val)))
            else:
                json_args[arg_name] = arg_val
        try:
            serialized_json_args = json.dumps(json_args)
        except Exception as ex:  # noqa: BLE001 (re-raised, as Streamlit does)
            raise MarshallComponentException(
                "Could not convert component args to JSON", ex
            ) from None

        # As in Streamlit, components always go to the main area.
        from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)

        dg = main_dg
        form_id = dg._current_form_id()
        computed_id = element_id(
            "component_instance",
            user_key=key,
            # With a key, only the name and url give a new identity.
            key_as_main_identity=frozenset({"name", "url"}),
            dg=dg,
            name=self.name,
            url=self.url,
            json_args=serialized_json_args,
            special_args=_special_args_repr(special_args),
        )

        def deserialize_component(ui_value: Any) -> Any:
            # A JSON value, a table, or bytes. As in Streamlit, the session
            # keeps the table as the browser sent it.
            if isinstance(ui_value, str):
                return _json.loads(ui_value)
            if isinstance(ui_value, tuple):
                return ArrowTable(*ui_value)
            return ui_value

        widget_value = None
        if current() is not None:
            widget_value, _ = _register(
                computed_id,
                key,
                deserialize_component,
                "json_value",
                on_change,
                None,
                None,
                False,
                lambda x: x,
            )
        if widget_value is None:
            widget_value = default
        elif isinstance(widget_value, ArrowTable):
            widget_value = component_arrow.arrow_proto_to_dataframe(widget_value)
        # Component JavaScript never runs server-side: its JSON arguments are
        # reported, bytes as their length, tables left out; built only while
        # recording (Streamlit 1.67).
        agent_props = None
        if _agent_spec.is_recording():
            component_args = {
                name: value
                for name, value in json_args.items()
                if name not in {"key", "default"}
            }
            component_default = json_args.get("default")
            for name, data, _table in special_args:
                if data is None:
                    continue
                if name == "default":
                    component_default = data
                elif name != "key":
                    component_args[name] = data
            agent_props = (
                _agent_spec.element(
                    "components.v1.declare_component",
                    key=computed_id or None,
                    support="browser_required",
                    component_name=self.name,
                    args=_agent_spec.Content(component_args)
                    if component_args
                    else None,
                    default=_agent_spec.Content(component_default)
                    if component_default is not None
                    else None,
                )
                if _agent_spec.ACTIVE
                else None
            )
        dg._enqueue(
            _blitnoi.component_instance(
                id=computed_id,
                component_name=self.name,
                url=self.url,
                form_id=form_id,
                json_args=serialized_json_args,
                special_args=special_args,
                tab_index=tab_index,
            ),
            agent_props=agent_props,
        )
        return widget_value

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, CustomComponent)
            and self.name == other.name
            and self.path == other.path
            and self.url == other.url
            and self.module_name == other.module_name
        )

    __hash__ = BaseCustomComponent.__hash__

    def __ne__(self, other: object) -> bool:
        return not self == other

    def __str__(self) -> str:
        return f"'{self.name}': {self.path if self.path is not None else self.url}"


def _special_args_repr(special_args: list[tuple[str, Any, Any]]) -> str:
    """The special arguments as Streamlit's element ID hashes them: the
    `repr` of a list of SpecialArg protobufs."""
    from blitnoi import _proto_text  # noqa: PLC0415

    return _proto_text.special_args_repr(special_args)
