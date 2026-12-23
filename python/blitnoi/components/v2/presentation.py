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
# `streamlit.components.v2.presentation` for Blitnoï.
"""What `st.session_state` shows of a component v2: its state, with the
values of the events it sent this run, as in Streamlit."""

from __future__ import annotations

import logging
from typing import Any

from blitnoi._state import current
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)


def make_bidi_component_presenter(
    aggregator_id: str,
    component_id: str | None = None,
    allowed_state_keys: set[str] | None = None,
) -> Any:
    """A presenter that merges the component's events into its state."""

    def present(base_value: object, session_state: Any) -> object:
        def check_modification(k: str) -> None:
            context = current()
            if context is not None and component_id is not None:
                user_key = session_state._id_to_key.get(component_id)
                if component_id in context.widget_ids or user_key in context.form_ids:
                    raise StreamlitAPIException(
                        f"`st.session_state.{user_key}.{k}` cannot be modified after "
                        f"the component with key `{user_key}` is instantiated.",
                        error_id="bidi-component-state-cannot-be-modified",
                    )

        if not isinstance(base_value, dict):
            return base_value
        try:
            metadata = session_state._metadata.get(aggregator_id)
            if metadata is None or metadata.value_type != "json_trigger_value":
                return base_value
            try:
                payloads = session_state._widget_value(aggregator_id)
            except KeyError:
                payloads = None
            if isinstance(payloads, dict):
                payloads = [payloads]
            elif not isinstance(payloads, list):
                payloads = None
            event_to_value: dict[str, object] = {}
            for payload in payloads or []:
                if isinstance(payload, dict):
                    event = payload.get("event")
                    if isinstance(event, str):
                        event_to_value[event] = payload.get("value")
            flat: dict[str, object] = dict(event_to_value)
            flat.update(base_value)

            class _WriteThrough(dict[str, object]):  # noqa: FURB189
                """Writes to the component's state go to the session."""

                def __getattr__(self, name: str) -> object:
                    return self.get(name)

                def __setattr__(self, name: str, value: object) -> None:
                    if name.startswith(("__", "_")):
                        super().__setattr__(name, value)
                        return
                    self[name] = value

                def __deepcopy__(self, memo: dict[int, Any]) -> Any:
                    memo[id(self)] = self
                    return self

                def __setitem__(self, k: str, v: object) -> None:
                    check_modification(k)
                    if allowed_state_keys is not None and k not in allowed_state_keys:
                        return
                    super().__setitem__(k, v)
                    if component_id is not None:
                        session_state._new_widget_state[component_id] = dict(self)

                def __delitem__(self, k: str) -> None:
                    check_modification(k)
                    super().__delitem__(k)
                    if component_id is not None:
                        session_state._new_widget_state[component_id] = dict(self)

            return _WriteThrough(flat)
        except Exception as e:
            _LOGGER.debug(
                "Failed to merge trigger events into component state: %s",
                e,
                exc_info=e,
            )
            return base_value

    return present
