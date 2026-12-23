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
# Parts adapted from Streamlit 1.66's `streamlit.runtime.state.query_params`
# for Blitnoï.
"""`st.query_params`, with the semantics of Streamlit 1.66.

The query parameters of the page are a dict of strings kept by the session.
Each run starts from the query string the browser sent; a change made by
the script goes back to the browser, which updates its URL.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Iterator, MutableMapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, overload
from urllib import parse

# _state makes a QueryParams per session: it is read when used.
from blitnoi import _blitnoi, _state
from blitnoi.errors import StreamlitAPIException, StreamlitQueryParamDictValueError

if TYPE_CHECKING:
    from _typeshed import SupportsKeysAndGetItem

_LOGGER = logging.getLogger(__name__)
# Parameters of Streamlit's embedding, which the script neither sees nor sets.
_EMBED_KEYS = ("embed", "embed_options")
# Streamlit ignores query strings above these limits.
_MAX_LENGTH = 512 * 1024
_MAX_FIELDS = 1000
# Under Streamlit's names, which the agent API states (Streamlit 1.67).
CLIENT_STATE_QUERY_STRING_MAX_LENGTH = _MAX_LENGTH
CLIENT_STATE_QUERY_STRING_MAX_FIELDS = _MAX_FIELDS
EMBED_QUERY_PARAMS_KEYS = list(_EMBED_KEYS)


def sanitize_query_string(query_string: str) -> str:
    """The query string, or "" when it is too long to be read."""
    if not query_string:
        return ""
    if len(query_string) > _MAX_LENGTH:
        _LOGGER.warning(
            "Ignoring query string with %d characters because it exceeds the %d "
            "character limit.",
            len(query_string),
            _MAX_LENGTH,
        )
        return ""
    fields = query_string.count("&") + 1
    if fields > _MAX_FIELDS:
        _LOGGER.warning(
            "Ignoring query string with %d parameters because it exceeds the %d "
            "parameter limit.",
            fields,
            _MAX_FIELDS,
        )
        return ""
    return query_string


def missing_key_error_message(key: str) -> str:
    return f'st.query_params has no key "{key}".'


def _is_embed_key(key: str) -> bool:
    return key.lower() in _EMBED_KEYS


def _set_item_in_dict(
    target: dict[str, list[str] | str], key: str, value: str | Iterable[str]
) -> None:
    if isinstance(value, dict):
        raise StreamlitQueryParamDictValueError(key)
    if _is_embed_key(key):
        raise StreamlitAPIException(
            "Query param embed and embed_options (case-insensitive) cannot be set "
            "programmatically.",
            error_id="query-param-embed-cannot-set",
        )
    if isinstance(value, Iterable) and not isinstance(value, str):
        target[key] = [str(item) for item in value]
    else:
        target[key] = str(value)


def process_query_params(query_params: Any) -> str:
    """The query string of parameters given as a mapping or as pairs, whose
    repeated keys collect their values, as `st.page_link` writes it."""
    processed: dict[str, list[str] | str] = {}
    if hasattr(query_params, "keys") and hasattr(query_params, "__getitem__"):
        for key in query_params.keys():  # noqa: SIM118 (any mapping-like)
            _set_item_in_dict(processed, key, query_params[key])
    else:
        for key, value in query_params:
            if key not in processed:
                _set_item_in_dict(processed, key, value)
                continue
            if isinstance(value, dict):
                raise StreamlitQueryParamDictValueError(key)
            values = processed[key]
            if not isinstance(values, list):
                values = [values]
            if isinstance(value, Iterable) and not isinstance(value, str):
                values.extend(str(item) for item in value)
            else:
                values.append(str(value))
            processed[key] = values
    return parse.urlencode(processed, doseq=True)


# Widgets bound to query parameters.

_ARRAY_VALUE_TYPES = {"string_array_value", "int_array_value", "double_array_value"}
_UTC_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TIME_BASE_DATE = date(2000, 1, 1)


@dataclass
class WidgetBinding:
    widget_id: str
    param_key: str
    value_type: str
    script_hash: str


def _to_non_empty_list(value: str | list[str]) -> list[str]:
    parts = list(value) if isinstance(value, list) else [value]
    return [part for part in parts if part != ""]


def is_empty_url_value(value: str | list[str]) -> bool:
    if isinstance(value, list):
        return len(value) > 0 and all(v == "" for v in value)
    return value == ""


def _delta_to_micros(delta: timedelta) -> int:
    return delta.microseconds + delta.seconds * 1_000_000 + delta.days * 86_400_000_000


def _try_parse_iso_to_micros(text: str) -> float | None:
    """Microseconds since the epoch of an ISO datetime, date or time, as
    date and time sliders take them from URLs."""
    try:
        if "T" in text:
            moment = datetime.fromisoformat(text)
            if moment.tzinfo is not None:
                return None
            return float(_delta_to_micros(moment.replace(tzinfo=UTC) - _UTC_EPOCH))
        if "-" in text:
            moment = datetime.combine(date.fromisoformat(text), time(), tzinfo=UTC)
            return float(_delta_to_micros(moment - _UTC_EPOCH))
        if ":" in text:
            moment_time = time.fromisoformat(text)
            if moment_time.tzinfo is not None:
                return None
            moment = datetime.combine(_TIME_BASE_DATE, moment_time, tzinfo=UTC)
            return float(_delta_to_micros(moment - _UTC_EPOCH))
    except ValueError:
        return None
    return None


def parse_url_param(value: str | list[str], value_type: str) -> Any:
    """A widget value of this type, from a URL's parameter."""
    last = value[-1] if isinstance(value, list) else value
    if is_empty_url_value(value):
        if value_type in _ARRAY_VALUE_TYPES:
            return []
        return "" if value_type == "string_value" else None
    if value_type == "bool_value":
        if last.lower() == "true":
            return True
        if last.lower() == "false":
            return False
        raise ValueError(f"Invalid boolean value: {last}")
    if value_type == "int_value":
        try:
            return int(last)
        except ValueError:
            return last
    if value_type == "double_value":
        return float(last)
    if value_type == "string_value":
        return last
    if value_type == "string_array_value":
        return _to_non_empty_list(value)
    if value_type == "double_array_value":
        doubles: list[float | str] = []
        for part in _to_non_empty_list(value):
            try:
                doubles.append(float(part))
            except ValueError:
                micros = _try_parse_iso_to_micros(part)
                doubles.append(micros if micros is not None else part)
        return doubles
    if value_type == "int_array_value":
        ints: list[int | str] = []
        for part in _to_non_empty_list(value):
            try:
                ints.append(int(part))
            except ValueError:
                ints.append(part)
        return ints
    return last


def _format_number_for_query_url(v: Any) -> str:
    if isinstance(v, float) and math.isfinite(v) and v == int(v):
        return str(int(v))
    return str(v)


def coerce_value_for_query_url(value: Any, value_type: str) -> str | list[str]:
    """A widget's serialized value, as its URL parameter holds it."""
    if value_type in _ARRAY_VALUE_TYPES:
        convert = (
            _format_number_for_query_url if value_type == "double_array_value" else str
        )
        if isinstance(value, (list, tuple)):
            return [convert(v) for v in value]
        return convert(value)
    if value_type == "bool_value" and isinstance(value, bool):
        return str(value).lower()
    return str(value)


class QueryParams(MutableMapping[str, str]):
    """The query parameters of a session: a key's last value, as a string."""

    def __init__(self) -> None:
        self._query_params: dict[str, list[str] | str] = {}
        self._bindings_by_param: dict[str, WidgetBinding] = {}
        self._bindings_by_widget: dict[str, WidgetBinding] = {}
        # The parameters the run started with, which seed bound widgets.
        self._initial_query_params: dict[str, list[str]] = {}

    def __iter__(self) -> Iterator[str]:
        return iter(key for key in self._query_params if not _is_embed_key(key))

    def __getitem__(self, key: str) -> str:
        if _is_embed_key(key):
            raise KeyError(missing_key_error_message(key))
        try:
            value = self._query_params[key]
        except KeyError:
            raise KeyError(missing_key_error_message(key)) from None
        if isinstance(value, list):
            return value[-1] if value else ""
        return value

    def _check_not_bound(self, key: str) -> None:
        if self.is_bound(key):
            raise StreamlitAPIException(
                f"Cannot directly set query parameter '{key}' - it is bound to a "
                "widget. Modify the widget value instead.",
                error_id="query-param-bound-cannot-set",
            )

    def __setitem__(self, key: str, value: str | Iterable[str]) -> None:
        self._check_not_bound(key)
        _set_item_in_dict(self._query_params, key, value)
        self._send_query_param_msg()

    def __delitem__(self, key: str) -> None:
        if _is_embed_key(key):
            raise KeyError(missing_key_error_message(key))
        if self.is_bound(key):
            raise StreamlitAPIException(
                f"Cannot directly delete query parameter '{key}' - it is bound to a "
                "widget. Modify the widget value instead.",
                error_id="query-param-bound-cannot-delete",
            )
        try:
            del self._query_params[key]
        except KeyError:
            raise KeyError(missing_key_error_message(key)) from None
        self._send_query_param_msg()

    def update(self, other: Any = (), /, **kwds: str | Iterable[str]) -> None:
        """Sets several parameters, which reach the browser at once."""
        if hasattr(other, "keys") and hasattr(other, "__getitem__"):
            items = [(key, other[key]) for key in list(other.keys())]
        else:
            items = list(other)
        for key in [key for key, _ in items] + list(kwds):
            self._check_not_bound(key)
        for key, value in (*items, *kwds.items()):
            _set_item_in_dict(self._query_params, key, value)
        self._send_query_param_msg()

    def get_all(self, key: str) -> list[str]:
        if key not in self._query_params or _is_embed_key(key):
            return []
        value = self._query_params[key]
        return value if isinstance(value, list) else [value]

    def __len__(self) -> int:
        return len({key for key in self._query_params if not _is_embed_key(key)})

    def __str__(self) -> str:
        return str(self._query_params)

    def _send_query_param_msg(self) -> None:
        if _state.current() is None:
            return
        _blitnoi.page_info_changed(parse.urlencode(self._query_params, doseq=True))

    def clear(self) -> None:
        bound = [key for key in self._query_params if self.is_bound(key)]
        if bound:
            raise StreamlitAPIException(
                "Cannot clear query parameters - the following are bound to widgets: "
                f"{', '.join(repr(k) for k in bound)}. Modify the widget values "
                "instead, or remove the bind parameter.",
                error_id="query-param-bound-cannot-clear",
            )
        self.clear_with_no_forward_msg(preserve_embed=True)
        self._send_query_param_msg()

    def to_dict(self) -> dict[str, str]:
        return {key: self[key] for key in self._query_params if not _is_embed_key(key)}

    def from_dict(self, params: Any) -> None:
        """Replaces the parameters but those bound to widgets, which the
        widgets own (Streamlit 1.68, #18164)."""
        self.replace_unbound(params)

    def replace_unbound(self, params: Any = ()) -> None:
        """Replaces every unbound parameter with the given ones.

        Embed parameters and those bound to widgets are kept, as the
        frontend's `WidgetStateManager.filterParamsForPageChange` keeps them.
        Setting a bound key raises, as `update` does. On any error, the
        parameters stay as they were.
        """
        old_value = self._query_params.copy()
        self._query_params = {
            key: value
            for key, value in self._query_params.items()
            if _is_embed_key(key) or self.is_bound(key)
        }
        try:
            self.update(params)
        except Exception:
            self._query_params = old_value
            raise

    def clear_with_no_forward_msg(self, preserve_embed: bool = False) -> None:
        self._query_params = {
            key: value
            for key, value in self._query_params.items()
            if _is_embed_key(key) and preserve_embed
        }

    def populate_from_query_string(
        self, query_string: str, valid_script_hashes: set[str] | None = None
    ) -> None:
        """Takes the parameters of the query string the browser sent; on
        another page, those bound to widgets of other pages go."""
        parsed = parse.parse_qs(
            sanitize_query_string(query_string), keep_blank_values=True
        )
        self.clear_with_no_forward_msg()
        stale_widget_ids = []
        for key, values in parsed.items():
            binding = self._bindings_by_param.get(key)
            if (
                valid_script_hashes is not None
                and binding is not None
                and binding.script_hash not in valid_script_hashes
            ):
                stale_widget_ids.append(binding.widget_id)
                continue
            if len(values) == 0:
                self._query_params[key] = ""
            elif len(values) == 1:
                self._query_params[key] = values[-1]
            else:
                self._query_params[key] = values
        for widget_id in stale_widget_ids:
            self.unbind_widget(widget_id)
        if stale_widget_ids:
            self._send_query_param_msg()

    # Bindings.

    def bind_widget(
        self, param_key: str, widget_id: str, value_type: str, script_hash: str
    ) -> None:
        if param_key.lower() in _EMBED_KEYS:
            raise StreamlitAPIException(
                f"Cannot bind to reserved query parameter '{param_key}'. 'embed' and "
                "'embed_options' are used internally for Streamlit's embed "
                "functionality.",
                error_id="query-param-reserved-cannot-bind",
            )
        old = self._bindings_by_param.get(param_key)
        if old and old.widget_id != widget_id:
            self._bindings_by_widget.pop(old.widget_id, None)
        binding = WidgetBinding(widget_id, param_key, value_type, script_hash)
        self._bindings_by_param[param_key] = binding
        self._bindings_by_widget[widget_id] = binding

    def unbind_widget(self, widget_id: str) -> None:
        binding = self._bindings_by_widget.pop(widget_id, None)
        if binding:
            self._bindings_by_param.pop(binding.param_key, None)

    def unbind_and_clear_param(self, widget_id: str) -> None:
        binding = self._bindings_by_widget.get(widget_id)
        if binding is None:
            return
        self.unbind_widget(widget_id)
        if binding.param_key in self._query_params:
            del self._query_params[binding.param_key]
            self._send_query_param_msg()

    def get_binding_for_widget(self, widget_id: str) -> WidgetBinding | None:
        """The binding of a widget, if it is bound (Streamlit 1.67)."""
        return self._bindings_by_widget.get(widget_id)

    def widget_ids_bound_in(self, script_hash: str) -> frozenset[str]:
        """The IDs of the bound widgets the given script registered."""
        return frozenset(
            widget_id
            for widget_id, binding in self._bindings_by_widget.items()
            if binding.script_hash == script_hash
        )

    def is_bound(self, param_key: str) -> bool:
        return param_key in self._bindings_by_param

    def has_param(self, param_key: str) -> bool:
        return param_key in self._query_params

    def remove_param(self, param_key: str) -> bool:
        if param_key in self._query_params:
            del self._query_params[param_key]
            self._send_query_param_msg()
            return True
        return False

    def discard_param_no_forward_msg(self, param_key: str) -> bool:
        return self._query_params.pop(param_key, None) is not None

    def set_initial_query_params(self, query_string: str) -> None:
        self._initial_query_params = parse.parse_qs(
            sanitize_query_string(query_string), keep_blank_values=True
        )

    def set_initial_query_params_from_current(self) -> None:
        self._initial_query_params = {
            key: value if isinstance(value, list) else [value]
            for key, value in self._query_params.items()
        }

    def get_initial_value(self, param_key: str) -> str | list[str] | None:
        values = self._initial_query_params.get(param_key)
        if values is None:
            return None
        return values[0] if len(values) == 1 else values

    def stored_param_matches_corrected_value(
        self, param_key: str, value: Any, value_type: str
    ) -> bool:
        if param_key not in self._query_params:
            return False
        return (
            coerce_value_for_query_url(value, value_type)
            == self._query_params[param_key]
        )

    def set_corrected_value(self, param_key: str, value: Any, value_type: str) -> None:
        self._query_params[param_key] = coerce_value_for_query_url(value, value_type)
        self._send_query_param_msg()

    def remove_stale_bindings(
        self,
        active_widget_ids: set[str],
        fragment_ids_this_run: list[str] | None = None,
        widget_metadata: dict[str, Any] | None = None,
    ) -> None:
        """Forgets the bindings of widgets the run no longer shows, and
        their parameters."""
        stale = []
        for widget_id in self._bindings_by_widget:
            if widget_id in active_widget_ids:
                continue
            if fragment_ids_this_run and widget_metadata:
                metadata = widget_metadata.get(widget_id)
                if metadata and metadata.fragment_id not in fragment_ids_this_run:
                    continue
            stale.append(widget_id)
        removed = False
        for widget_id in stale:
            binding = self._bindings_by_widget.get(widget_id)
            if binding and binding.param_key in self._query_params:
                del self._query_params[binding.param_key]
                removed = True
            self.unbind_widget(widget_id)
        if removed:
            self._send_query_param_msg()


def _query_params() -> QueryParams:
    return _state.session_state().query_params


class QueryParamsProxy(MutableMapping[str, str]):
    """`st.query_params`: the query parameters of the session whose script
    is running, by key or by attribute."""

    def __iter__(self) -> Iterator[str]:
        return iter(_query_params())

    def __len__(self) -> int:
        return len(_query_params())

    def __str__(self) -> str:
        return str(_query_params())

    def __getitem__(self, key: str) -> str:
        try:
            return _query_params()[key]
        except KeyError:
            raise KeyError(self.missing_key_error_message(key)) from None

    def __delitem__(self, key: str) -> None:
        del _query_params()[key]

    # As in Streamlit 1.66 (#17419), the annotations are the contract:
    # strings, or iterables of strings for a repeated key. Other values, such
    # as ints, still become strings at runtime.
    def __setitem__(self, key: str, value: str | Iterable[str]) -> None:
        _query_params()[key] = value

    def __getattr__(self, key: str) -> str:
        try:
            return _query_params()[key]
        except KeyError:
            raise AttributeError(self.missing_attr_error_message(key)) from None

    def __delattr__(self, key: str) -> None:
        try:
            del _query_params()[key]
        except KeyError:
            raise AttributeError(self.missing_key_error_message(key)) from None

    @overload
    def update(
        self,
        params: SupportsKeysAndGetItem[str, str | Iterable[str]],
        /,
        **kwds: str | Iterable[str],
    ) -> None: ...

    @overload
    def update(
        self,
        params: Iterable[tuple[str, str | Iterable[str]]],
        /,
        **kwds: str | Iterable[str],
    ) -> None: ...

    @overload
    def update(self, /, **kwds: str | Iterable[str]) -> None: ...

    def update(
        self,
        params: SupportsKeysAndGetItem[str, str | Iterable[str]]
        | Iterable[tuple[str, str | Iterable[str]]] = (),
        /,
        **kwds: str | Iterable[str],
    ) -> None:
        _query_params().update(params, **kwds)

    def __setattr__(self, key: str, value: str | Iterable[str]) -> None:
        _query_params()[key] = value

    def get_all(self, key: str) -> list[str]:
        return _query_params().get_all(key)

    def clear(self) -> None:
        _query_params().clear()

    def to_dict(self) -> dict[str, str]:
        return _query_params().to_dict()

    def from_dict(self, params: Any) -> None:
        return _query_params().from_dict(params)

    @staticmethod
    def missing_key_error_message(key: str) -> str:
        return missing_key_error_message(key)

    @staticmethod
    def missing_attr_error_message(key: str) -> str:
        return f'st.query_params has no attribute "{key}".'
