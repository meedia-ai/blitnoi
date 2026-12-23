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
# Parts adapted from Streamlit 1.66's `streamlit.runtime.state.session_state`
# for Blitnoï.
"""Session state and widget registration, with the semantics of Streamlit 1.66.

Each browser session has a SessionState. While a script runs, the thread it
runs on has a RunContext pointing to that state; widget commands and
`st.session_state` go through it.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import datetime
import pickle
import threading
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Iterator,
    MutableMapping,
    Sequence,
)
from dataclasses import dataclass, field
from typing import Any, cast

from blitnoi import _async, _blitnoi, _form_rules
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitDuplicateElementId,
    StreamlitDuplicateElementKey,
    StreamlitValueError,
    StreamlitWidgetAlreadyInstantiatedError,
    UnserializableSessionStateError,
)

ID_PREFIX = "$$ID"
STREAMLIT_INTERNAL_KEY_PREFIX = "$$STREAMLIT_INTERNAL_KEY"
SCRIPT_RUN_WITHOUT_ERRORS_KEY = (
    f"{STREAMLIT_INTERNAL_KEY_PREFIX}_SCRIPT_RUN_WITHOUT_ERRORS"
)
# What AppTest needs to drive widgets, which they keep in its runs.
TESTING_KEY = f"{STREAMLIT_INTERNAL_KEY_PREFIX}_TESTING"
TRIGGER_VALUE = "trigger_value"
_EVENT_VALUE_TYPES = frozenset(
    {"chat_input_value", "string_trigger_value", "json_trigger_value"}
)


def _current_page() -> str:
    """The page the session is on, which page-persisted values belong to."""
    context = current()
    if context is None or context.pages is None:
        return ""
    return cast("str", context.pages.current_page_script_hash)


def _sanitize_url_array(
    parsed: list[str],
    *,
    valid_options: list[str] | None,
    max_length: int | None,
    allow_duplicates: bool = False,
) -> list[str] | None:
    """The values of a URL's list that the widget takes, or None when all of
    them are."""
    result = parsed
    if valid_options is not None:
        result = [v for v in result if v in valid_options]
    if not allow_duplicates:
        deduped = list(dict.fromkeys(result))
        if len(deduped) < len(result):
            result = deduped
    if max_length is not None and 0 < max_length < len(result):
        result = result[:max_length]
    return result if result != parsed else None


@dataclass(slots=True)
class PersistedWidgetTracker:
    """Which widgets keep their values when not shown: for the session, or
    for their page, whose values go when the session leaves it."""

    _scopes: dict[str, str] = field(default_factory=dict)
    _widget_pages: dict[str, str] = field(default_factory=dict)
    _value_pages: dict[str, str] = field(default_factory=dict)
    _pending_resets: set[str] = field(default_factory=set)

    def should_preserve(self, widget_id: str, current_page: str) -> bool:
        scope = self._scopes.get(widget_id)
        if scope == "session":
            return True
        return scope == "page" and self._widget_pages.get(widget_id) == current_page

    def note_preserved_value(
        self, widget_id: str, user_key: str, current_page: str
    ) -> None:
        if self._scopes.get(widget_id) == "page":
            self._value_pages[user_key] = self._widget_pages.get(
                widget_id, current_page
            )
        else:
            self._value_pages.pop(user_key, None)

    def mark_page_switch_drops(
        self,
        current_page: str,
        user_key_for: dict[str, str],
        is_exempt: Callable[[str], bool],
        is_stale: Callable[[str], bool],
    ) -> list[str]:
        dropped = []
        for widget_id, scope in self._scopes.items():
            if scope != "page" or self._widget_pages.get(widget_id) == current_page:
                continue
            if is_exempt(widget_id) or not is_stale(widget_id):
                continue
            self._pending_resets.add(widget_id)
            user_key = user_key_for.get(widget_id)
            if user_key is not None:
                dropped.append(user_key)
        return dropped

    def prune(self, live_widget_ids: Any, live_value_keys: dict[str, Any]) -> None:
        self._scopes = {w: s for w, s in self._scopes.items() if w in live_widget_ids}
        self._widget_pages = {
            w: p for w, p in self._widget_pages.items() if w in live_widget_ids
        }
        self._value_pages = {
            k: p for k, p in self._value_pages.items() if k in live_value_keys
        }
        self._pending_resets.intersection_update(live_widget_ids)

    def register(
        self, widget_id: str, user_key: str, scope: str, current_page: str
    ) -> None:
        self._scopes[widget_id] = scope
        if scope == "page":
            self._widget_pages[widget_id] = current_page
        else:
            self._widget_pages.pop(widget_id, None)
            self._value_pages.pop(user_key, None)
            self._pending_resets.discard(widget_id)

    def take_pending_drop(
        self, widget_id: str, user_key: str, current_page: str, is_bound: bool
    ) -> bool:
        if self._scopes.get(widget_id) != "page":
            return False
        should_drop = False
        origin_page = self._value_pages.pop(user_key, None)
        if not is_bound and origin_page is not None and origin_page != current_page:
            should_drop = True
        if widget_id in self._pending_resets:
            self._pending_resets.discard(widget_id)
            if not is_bound:
                should_drop = True
        return should_drop

    def untrack(self, widget_id: str, user_key: str) -> None:
        self._scopes.pop(widget_id, None)
        self._widget_pages.pop(widget_id, None)
        self._value_pages.pop(user_key, None)
        self._pending_resets.discard(widget_id)


class RerunScript(BaseException):
    """Ends the run for `st.rerun()`; the session then runs the script again."""

    def __init__(self, rerun: tuple[list[str], bool, str | None] | None = None) -> None:
        super().__init__()
        # In a callback, the rerun it asks for, as (fragment IDs, whether
        # fragment-scoped, page), which waits for the other callbacks; None
        # when the rerun was asked for already.
        self.rerun = rerun


@dataclass(slots=True)
class WidgetMetadata:
    """What a widget registered in its last run, kept for the whole session."""

    id: str
    deserializer: Callable[[Any], Any]
    value_type: str
    callback: Callable[..., Any] | None = None
    callback_args: Sequence[Any] | None = None
    callback_kwargs: dict[str, Any] | None = None
    disabled: bool = False
    # Turns a value back into what the browser sends, for widgets that need it.
    serializer: Callable[[Any], Any] | None = None
    # The fragment the widget is in, whose run is the widget's.
    fragment_id: str | None = None
    # A query parameter the widget's value follows, and where it is kept.
    bind: str | None = None
    persist_state: str | None = None
    formatted_options: list[str] | None = None
    clearable: bool = False
    max_array_length: int | None = None
    allow_url_duplicates: bool = False
    # Callbacks by event or state key, for components of `components.v2`.
    callbacks: dict[str, Callable[..., Any]] | None = None
    # Turns the value into what `st.session_state` shows.
    presenter: Callable[[Any, Any], Any] | None = None
    # The rules the widget takes part in, a Blitnoï extension
    # (docs/specs/speci_issue_7165.md): the form it belongs to, the message
    # of `required`, its `validator`, its label for the messages, and, for a
    # submit button, whether it submits without checking anything.
    form_id: str = ""
    required: str | None = None
    validator: Callable[..., Any] | None = None
    label: str = ""
    skip_validation: bool = False
    # The options of a selection widget as the app gave them, by which the
    # agent API tells text a viewer typed from an option (Streamlit 1.67).
    authored_options: Sequence[Any] | None = None

    def serialize(self, value: Any) -> Any:
        """The value as the browser sends it: a TypeError for a widget that
        registered no serializer, as calling None raises."""
        if self.serializer is None:
            raise TypeError(f"The widget {self.id} has no serializer.")
        return self.serializer(value)


_MISSING: Any = object()
# The types copy.deepcopy returns as they are, which a widget's value mostly
# is, and those of dates and times, which it rebuilds field by field although
# nothing can change them.
_IMMUTABLE = frozenset(
    {
        type(None),
        bool,
        int,
        float,
        str,
        bytes,
        datetime.date,
        datetime.time,
        datetime.datetime,
        datetime.timedelta,
    }
)


def _copy(value: Any) -> Any:
    """copy.deepcopy, without its call for the values it returns as they are."""
    return value if type(value) in _IMMUTABLE else copy.deepcopy(value)


@dataclass(slots=True)
class _Serialized:
    """A widget value as the browser sent it, deserialized on first use."""

    kind: str | None
    value: Any


# The widget values that are events, which a run resets once they are seen.
_TRIGGER_KINDS = frozenset(
    {"trigger_value", "string_trigger_value", "chat_input_value", "json_trigger_value"}
)


def _is_active_trigger(kind: str | None, value: Any) -> bool:
    """Whether a widget value is an event holding something, as Streamlit's
    `_has_active_trigger_value`. An event holding nothing has nothing for a
    script body to see."""
    if kind not in _TRIGGER_KINDS:
        return False
    if kind == "string_trigger_value":
        return value is not None
    if kind == "chat_input_value":
        # Its message, its files and its audio; any of them makes it one.
        return isinstance(value, tuple) and any(part is not None for part in value)
    return bool(value)


@dataclass(slots=True)
class _CallbackRerunVotes:
    """Streamlit's record of what the callbacks of one interaction asked for,
    which `_call_callbacks` reads once they have all run."""

    # A callback asked for fragments, by scope or by key.
    requested_targeted: bool = False
    # A callback returned, or asked for a plain st.rerun().
    wants_interaction_default: bool = False
    # The reruns st.rerun() asked for, in order, as (fragment IDs, whether
    # fragment-scoped, page).
    pending_reruns: list[tuple[list[str], bool, str | None]] = field(
        default_factory=list
    )


class SessionState:
    def __init__(self) -> None:
        # Allocate as little as possible here: a session is built while
        # `_runner._sessions_lock` is held, and any allocation can run a
        # finalizer that ends a session, which waits for that same lock.
        # What a form keeps, below, is made only when a form needs it.

        # Values from previous runs, by widget ID or by user key.
        self._old_state: dict[str, Any] = {}
        # Streamlit's internal keys, which st.session_state does not show,
        # but which its length counts in metrics.
        self._internal_keys: set[str] = set()
        # Values set through `st.session_state` during this run, by user key.
        self._new_session_state: dict[str, Any] = {}
        # Values of widgets during this run, by widget ID.
        self._new_widget_state: dict[str, Any] = {}
        # The labels string widgets had in what the browser sent this run,
        # which outlive their deserialization (Streamlit's
        # `incoming_serialized_value`).
        self._incoming_strings: dict[str, str] = {}
        self._metadata: dict[str, WidgetMetadata] = {}
        # By page, the widgets its complete runs showed, and among them those
        # without a key that its last one did not show: a second run of the
        # page without them forgets them (`_forget_gone_widgets`).
        self._shown: dict[str, set[str]] = {}
        self._gone_once: dict[str, set[str]] = {}
        # The chat messages of an interaction whose callbacks ran, as they
        # were read, for the run that replays them: reading one takes its
        # uploaded files from the session, so the value the browser sent
        # would find none.
        self._replay_trigger_values: dict[str, Any] = {}
        self._key_to_id: dict[str, str] = {}
        self._id_to_key: dict[str, str] = {}
        # The page's query parameters, which `st.query_params` shows.
        from blitnoi._query_params import QueryParams  # noqa: PLC0415 (import cycle)

        self.query_params = QueryParams()
        self._query_param_bound_widget_ids: set[str] = set()
        self._persist_tracker = PersistedWidgetTracker()
        # The fragments the session's last run ran, which the cleanup of a
        # change of page still sees, as it does Streamlit's run context's.
        self.fragment_ids_last_run: list[str] | None = None
        # What each form declares and what its last submission found
        # (docs/specs/speci_issue_7165.md): its own validator, the message
        # of each widget in error, and the form's summary. None until a form
        # needs them: a session without forms holds nothing.
        self._form_validators: dict[str, Callable[..., Any]] | None = None
        self._form_errors: dict[str, dict[str, str]] | None = None
        # The form's own message, or the number of fields in error, whose
        # summary is written when it shows, in the session's language then.
        self._form_summaries: dict[str, str | int] | None = None
        # Widgets in the order of the form's latest render. Historical
        # metadata also contains hidden widgets and must not drive rules.
        self._form_widgets: dict[str, list[str]] | None = None
        self._form_fragments: dict[str, str] | None = None
        # The forms with `clear_on_submit=True` whose clearing is the
        # server's (FR-17): those that had rules in their last run, those
        # the browser was last told not to clear, those whose accepted
        # submission the run clears at its end, and the number the last
        # clear or move of focus had, which the browser watches for a change.
        self._forms_with_rules: set[str] | None = None
        self._forms_server_clear: set[str] | None = None
        self._forms_to_clear: set[str] | None = None
        self._form_numbers = 0
        # The forms whose submission the run refused, whose first field in
        # error the browser focuses at its end (option B).
        self._forms_to_focus: set[str] | None = None
        # The widgets of a session resumed from a store, or taken back by a
        # reloaded page, which the browser must be sent their values again
        # (Blitnoï extension, docs/specs/speci_issue_6602.md); None otherwise.
        self._resumed_widget_ids: set[str] | None = None

    # Lifecycle of a run.

    def on_script_will_rerun(
        self,
        widget_states: list[tuple[Any, ...]] | None,
        *,
        replay_trigger_states: list[tuple[Any, ...]] | None = None,
        is_history_navigation: bool = False,
    ) -> None:
        """Applies the widget values the browser sent and runs the callbacks
        of those that changed, then the events of an interaction whose
        callbacks have already run, without calling them again, so that the
        script body still sees them.

        After the browser's back or forward button, the widgets bound to the
        URL are left out, before any callback: the URL gives them their
        values again, as on the first load (Streamlit 1.66)."""
        self._reset_triggers()
        self._compact_state()
        self._incoming_strings = {}
        if widget_states is not None and is_history_navigation:
            bound = self._query_param_bound_widget_ids
            widget_states = [state for state in widget_states if state[0] not in bound]
        if widget_states is not None:
            for widget_id, kind, value in widget_states:
                self._new_widget_state[widget_id] = _Serialized(kind, value)
                if kind == "string_value":
                    self._incoming_strings[widget_id] = value
            # The app's guards run before the rules and the callbacks
            # (Blitnoï extension, docs/specs/session_guard.md, FR-2).
            if widget_states:
                self._run_session_guards()
            # The rules of a submitted form run before any callback.
            self._check_form_rules()
            self._call_callbacks()
        if replay_trigger_states:
            self._apply_replay_triggers(replay_trigger_states, widget_states)

    def _apply_replay_triggers(
        self,
        replay_trigger_states: list[tuple[Any, ...]],
        widget_states: list[tuple[Any, ...]] | None,
    ) -> None:
        """Applies the events of an interaction whose callbacks have already
        run. An event the browser has just sent again wins: that one is
        fresh, and its callbacks ran in this run."""
        fresh = {
            widget_id
            for widget_id, kind, value in widget_states or []
            if _is_active_trigger(kind, value)
        }
        # A chat message is replayed as it was read, files and all.
        read = self._replay_trigger_values
        self._replay_trigger_values = {}
        for widget_id, kind, value in replay_trigger_states:
            if widget_id in fresh:
                continue
            if widget_id in read:
                self._new_widget_state[widget_id] = read[widget_id]
            else:
                self._new_widget_state[widget_id] = _Serialized(kind, value)

    def _keep_replay_trigger_values(self) -> None:
        """Keeps the chat messages this interaction read, for the run that
        replays its events: reading one takes its uploaded files from the
        session, so replaying what the browser sent would find none."""
        self._replay_trigger_values = {
            widget_id: value
            for widget_id, value in self._new_widget_state.items()
            if value is not None
            and not isinstance(value, _Serialized)
            and (metadata := self._metadata.get(widget_id)) is not None
            and metadata.value_type == "chat_input_value"
        }

    def set_form_validator(
        self,
        form_id: str,
        validator: Callable[..., Any] | None,
        *,
        fragment_id: str = "",
    ) -> None:
        """The validator the form declares, as the run that renders it
        gives it."""
        if self._form_widgets is None:
            self._form_widgets = {}
        self._form_widgets[form_id] = []
        if self._form_fragments is None:
            self._form_fragments = {}
        self._form_fragments[form_id] = fragment_id
        if validator is None:
            if self._form_validators is not None:
                self._form_validators.pop(form_id, None)
        else:
            if self._form_validators is None:
                self._form_validators = {}
            self._form_validators[form_id] = validator

    def form_had_rules(self, form_id: str) -> bool:
        """Whether the form had rules in the last run that showed it."""
        return self._forms_with_rules is not None and form_id in self._forms_with_rules

    def note_form_rules(self, form_id: str, has_rules: bool) -> None:
        if has_rules:
            if self._forms_with_rules is None:
                self._forms_with_rules = set()
            self._forms_with_rules.add(form_id)
        elif self._forms_with_rules is not None:
            self._forms_with_rules.discard(form_id)

    def set_form_server_clear(self, form_id: str, server_clears: bool) -> None:
        """Records whether the browser was told to leave the clearing of the
        form, with `clear_on_submit=True`, to the server."""
        if server_clears:
            if self._forms_server_clear is None:
                self._forms_server_clear = set()
            self._forms_server_clear.add(form_id)
        elif self._forms_server_clear is not None:
            self._forms_server_clear.discard(form_id)

    def take_forms_to_clear(self) -> tuple[set[str], set[str]]:
        """The forms whose accepted submission the run clears at its end,
        and those whose refused one has the browser focus a field."""
        forms = self._forms_to_clear or set(), self._forms_to_focus or set()
        self._forms_to_clear = self._forms_to_focus = None
        return forms

    def keep_forms_to_clear(self, forms: set[str]) -> None:
        if forms:
            self._forms_to_clear = (self._forms_to_clear or set()) | forms

    def next_form_number(self) -> int:
        """The number of a form's next clear or focus, which changes each
        time."""
        self._form_numbers = self._form_numbers % 0xFFFFFFFF + 1
        return self._form_numbers

    def forget_forms_but(
        self, form_ids: Any, fragment_ids: list[str] | None = None
    ) -> None:
        """Forgets what the forms not in `form_ids` were, once the page no
        longer shows them."""
        form_ids = set(form_ids)
        if fragment_ids is not None:
            form_ids.update(
                form_id
                for form_id, fragment_id in (self._form_fragments or {}).items()
                if fragment_id not in fragment_ids
            )
        for forms in (self._forms_with_rules, self._forms_server_clear):
            if forms:
                forms.intersection_update(form_ids)
        for by_form in (
            self._form_widgets,
            self._form_validators,
            self._form_errors,
            self._form_summaries,
            self._form_fragments,
        ):
            if by_form:
                for form_id in by_form.keys() - form_ids:
                    del by_form[form_id]

    def form_submitted(self, form_id: str) -> bool:
        """Whether a submission of the form, which its rules accepted, runs
        now: a submit button of the form holds its click."""
        return any(
            metadata.form_id == form_id
            and metadata.value_type == "trigger_value"
            and self._value_or_none(widget_id) is True
            for widget_id, metadata in list(self._metadata.items())
        )

    def validation_error(self, widget_id: str) -> str | None:
        """The message the widget has from the last submission of its
        form; None when it has none."""
        if self._form_errors is None:
            return None
        metadata = self._metadata.get(widget_id)
        if metadata is None:
            return None
        return self._form_errors.get(metadata.form_id, {}).get(widget_id)

    def form_summary(self, form_id: str) -> str | None:
        """What the alert before the form's first submit button says, from
        its last submission."""
        found = (
            None if self._form_summaries is None else self._form_summaries.get(form_id)
        )
        return _form_rules.summary(found) if isinstance(found, int) else found

    def _check_form_rules(self) -> None:
        """Checks the rules of the form a submission comes from, after the
        submitted values and before the callbacks: a submission that fails
        them is refused, as if its button had not been pressed."""
        # A submit button only: another widget of the form may hold True too,
        # a ticked st.checkbox for one, and it did not submit anything.
        submitted = next(
            (
                (widget_id, metadata)
                for widget_id in list(self._new_widget_state)
                if (metadata := self._metadata.get(widget_id)) is not None
                and metadata.form_id
                and metadata.value_type == "trigger_value"
                and not metadata.disabled
                and self._widget_changed(widget_id)
                and self._value_or_none(widget_id) is True
            ),
            None,
        )
        if submitted is None:
            return
        widget_id, metadata = submitted
        form_id = metadata.form_id
        # Each submission answers for itself: what the last one found goes.
        if self._form_errors is not None:
            self._form_errors.pop(form_id, None)
        if self._form_summaries is not None:
            self._form_summaries.pop(form_id, None)
        summary, errors = (
            (None, {}) if metadata.skip_validation else self._form_rules_of(form_id)
        )
        if summary is None and not errors:
            # Accepted: a form the browser left to the server is cleared at
            # the end of the run, which still sees the submitted values.
            if self._forms_server_clear and form_id in self._forms_server_clear:
                if self._forms_to_clear is None:
                    self._forms_to_clear = set()
                self._forms_to_clear.add(form_id)
            return
        if errors:
            if self._form_errors is None:
                self._form_errors = {}
            self._form_errors[form_id] = errors
        if self._form_summaries is None:
            self._form_summaries = {}
        self._form_summaries[form_id] = summary or len(errors)
        if errors:
            if self._forms_to_focus is None:
                self._forms_to_focus = set()
            self._forms_to_focus.add(form_id)
        # Refused: the button did not submit, so it returns False, and its
        # callback does not run.
        self._new_widget_state[widget_id] = _Serialized("trigger_value", False)

    def _form_rules_of(self, form_id: str) -> tuple[str | None, dict[str, str]]:
        """What the form's rules say: a message for the form as a whole, and
        one for each widget in error, in the order of the page."""
        widgets = [
            (widget_id, metadata)
            for widget_id in (self._form_widgets or {}).get(form_id, ())
            if (metadata := self._metadata.get(widget_id)) is not None
            and metadata.form_id == form_id
            and metadata.value_type != "trigger_value"
        ]
        errors: dict[str, str] = {}
        for widget_id, metadata in widgets:
            if metadata.required is None and metadata.validator is None:
                continue
            value = self._value_or_none(widget_id)
            empty = _form_rules.is_empty(value)
            if metadata.required is not None and empty:
                errors[widget_id] = metadata.required
            elif metadata.validator is not None and not empty:
                message = _form_rules.widget_message(
                    metadata.validator, value, metadata.label
                )
                if message:
                    errors[widget_id] = message
        if errors:
            return None, errors
        validators = self._form_validators or {}
        validator = validators.get(form_id)
        if validator is None:
            return None, {}
        keys = {
            key: widget_id
            for widget_id, _ in widgets
            if (key := self._id_to_key.get(widget_id)) is not None
        }
        return _form_rules.form_messages(validator, form_id, keys)

    def _value_or_none(self, widget_id: str) -> Any:
        """The widget's value, or None where it has none yet."""
        try:
            return self._widget_value(widget_id)
        except KeyError:
            return None

    def on_script_finished(
        self,
        widget_ids_this_run: set[str],
        fragment_ids_this_run: list[str] | None = None,
        *,
        remove_stale_widgets: bool = True,
        forget_gone_widgets: bool = True,
    ) -> None:
        """Called when the script ran to the end, and only then. As in
        Streamlit, a run that stopped before the script, for a rerun a
        callback asked for, keeps its widgets: none registered again. A
        change of page, which removes the widgets of the page left before
        the script runs, is no run of a page: it forgets none
        (`forget_gone_widgets`)."""
        self._reset_triggers()
        if remove_stale_widgets:
            self._remove_stale_widgets(widget_ids_this_run, fragment_ids_this_run)
            # The browser has the values of the widgets it was shown.
            self._resumed_widget_ids = None
            if forget_gone_widgets and not fragment_ids_this_run:
                self._forget_gone_widgets(widget_ids_this_run)

    def _forget_gone_widgets(self, active: set[str]) -> None:
        """Forgets what the widgets registered that two complete runs of the
        page in a row did not show, when nothing names them: no key, no
        query parameter, no persisted state, no fragment, whose runs are its
        own.

        Streamlit keeps what every widget registered for the whole session.
        A widget without a key is another widget whenever its label, its
        options or its default change, so a page that shows a list that
        changes registers new ones run after run, and each holds its
        callback and its `format_func`: functions of the script, whose
        globals are everything a run loaded. They would stay until the
        session ends. One run of grace lets a value the browser sent
        meanwhile find its widget, as it does in Streamlit.

        Only widgets a run showed are forgotten: what registers beside
        them without being shown, as the triggers of a component, stays.
        Only runs of the page that showed them count: in Streamlit, a widget
        of a page left keeps its callback, which a value the browser still
        sends for it, from a page it shows, calls (a callback's
        `st.switch_page`, say)."""
        page = _current_page()
        shown = self._shown.setdefault(page, set())
        gone_once = self._gone_once.pop(page, set())
        if shown <= active:
            # Every widget shown before is shown again: the usual run.
            if len(shown) != len(active):
                shown |= active
            return
        gone_again = set()
        for widget_id in shown - active:
            metadata = self._metadata.get(widget_id)
            if metadata is None:
                shown.discard(widget_id)
            elif (
                widget_id in self._id_to_key
                or metadata.fragment_id
                or metadata.bind
                or metadata.persist_state
            ):
                continue
            elif widget_id in gone_once:
                del self._metadata[widget_id]
                shown.discard(widget_id)
            else:
                gone_again.add(widget_id)
        shown |= active
        if gone_again:
            self._gone_once[page] = gone_again

    def _is_stale(
        self, widget_id: str, active: set[str], fragment_ids: list[str] | None
    ) -> bool:
        """Whether the run did not show the widget; the widgets of fragments
        that did not run stay."""
        metadata = self._metadata.get(widget_id)
        if metadata is None:
            return True
        return not (
            widget_id in active
            or (fragment_ids and metadata.fragment_id not in fragment_ids)
        )

    def _remove_stale_widgets(
        self, active: set[str], fragment_ids: list[str] | None
    ) -> None:
        """Widgets that were not shown lose their values, but for those bound
        to query parameters or persisted, whose values stay by key."""
        page = _current_page()
        bound = self._query_param_bound_widget_ids

        def stale(widget_id: str) -> bool:
            return self._is_stale(widget_id, active, fragment_ids)

        preserved: dict[str, Any] = {}
        # On a page switch this runs before the browser's values are
        # compacted: those of the last run are still in the new state.
        for key in bound | self._persist_tracker._scopes.keys():
            if (
                key.startswith(ID_PREFIX)
                and (key in bound or self._persist_tracker.should_preserve(key, page))
                and key in self._id_to_key
                and (key in self._old_state or key in self._new_widget_state)
                and stale(key)
            ):
                user_key = self._id_to_key[key]
                try:
                    preserved[user_key] = self._get(key, user_key)
                except KeyError:
                    preserved[user_key] = self._old_state[key]
                self._persist_tracker.note_preserved_value(key, user_key, page)
        for user_key in self._persist_tracker.mark_page_switch_drops(
            page, self._id_to_key, is_exempt=bound.__contains__, is_stale=stale
        ):
            self._old_state.pop(user_key, None)
        for state in (self._new_widget_state, self._old_state):
            obsolete = [
                key for key in state if key.startswith(ID_PREFIX) and stale(key)
            ]
            for key in obsolete:
                del state[key]
        self._old_state.update(preserved)
        for user_key, value in preserved.items():
            widget_id = self._key_to_id.get(user_key)
            if widget_id is not None and widget_id in active:
                self._new_widget_state[widget_id] = value
        self.query_params.remove_stale_bindings(active, fragment_ids, self._metadata)
        bound.intersection_update(self._id_to_key)
        self._persist_tracker.prune(self._id_to_key.keys(), self._old_state)

    def _outside_fragments(
        self, widget_id: str, fragment_ids_this_run: list[str] | None
    ) -> bool:
        metadata = self._metadata.get(widget_id)
        return bool(
            fragment_ids_this_run
            and metadata is not None
            and metadata.fragment_id not in fragment_ids_this_run
        )

    def _reset_triggers(self) -> None:
        for widget_id, metadata in self._metadata.items():
            if metadata.value_type == TRIGGER_VALUE:
                self._new_widget_state[widget_id] = False
                self._old_state[widget_id] = False
            elif metadata.value_type in _EVENT_VALUE_TYPES:
                # Chat messages and other events last one run, as clicks do.
                self._new_widget_state[widget_id] = None
                self._old_state[widget_id] = None

    def _compact_state(self) -> None:
        # An old entry already lives in the destination. Only keyed widgets
        # can change the lookup of an old entry without a write to that ID
        # (including earlier IDs still associated with the same user key).
        old_keys = None
        if len(self._id_to_key) < len(self._old_state):
            old_keys = self._key_to_id.keys() & self._old_state.keys()
            if self._new_session_state:
                old_keys.update(
                    widget_id
                    for widget_id, key in self._id_to_key.items()
                    if key in self._new_session_state and widget_id in self._old_state
                )
        for key in self._keys(old_keys):
            # A value for a widget this session never registered. A try, not
            # contextlib.suppress: this runs for every key at every run.
            try:  # noqa: SIM105
                self._old_state[key] = self._lookup(key)
            except KeyError:
                pass
        self._new_session_state.clear()
        self._new_widget_state.clear()

    def _run_session_guards(self) -> None:
        """Runs the guards of `bn.ext.sessions.guard`: as callbacks, outside
        any fragment. `bn.ext.sessions.end()` and `st.stop()` in one stop
        the run, and an exception fails it, before any callback (FR-3,
        FR-4)."""
        from blitnoi import _sessions  # noqa: PLC0415 (import cycle)

        context = current()
        if context is None or not context.main_script_path:
            return
        guards = _sessions.guards(context.main_script_path)
        if not guards:
            return
        outer_fragment_id = context.fragment_id
        context.in_callback = True
        context.in_session_guard = True
        context.fragment_id = None
        try:
            for guard in guards:
                try:
                    returned = guard()
                    if _async.is_coroutine(returned):
                        _async.run_now(returned, "The session guard")
                except RerunScript:
                    raise StreamlitAPIException(
                        "st.rerun() cannot be called from a session guard.",
                        error_id="session-guard-rerun",
                    ) from None
        finally:
            context.in_callback = False
            context.in_session_guard = False
            context.fragment_id = outer_fragment_id

    def _call_callbacks(self) -> None:
        votes = _CallbackRerunVotes()
        # Callbacks use what the widgets registered in the previous run.
        callbacks = [
            metadata
            for widget_id in list(self._new_widget_state)
            if (metadata := self._metadata.get(widget_id)) is not None
            and not metadata.disabled
            and metadata.callback is not None
            and self._widget_changed(widget_id)
        ]
        for metadata in callbacks:
            self._run_callback(metadata, metadata.callback, votes)
        # As in Streamlit, widgets with callbacks by name next: those of
        # triggered events, then those of changed state keys.
        for widget_id in list(self._new_widget_state):
            metadata = self._metadata.get(widget_id)
            if metadata is None or metadata.callbacks is None or metadata.disabled:
                continue
            if metadata.value_type == "json_trigger_value":
                self._dispatch_trigger_callbacks(widget_id, metadata, votes)
            elif metadata.value_type == "json_value":
                self._dispatch_json_change_callbacks(widget_id, metadata, votes)
        self._queue_callback_reruns(votes)

    def _queue_callback_reruns(self, votes: _CallbackRerunVotes) -> None:
        """As in Streamlit, once every callback has run: asks for the reruns
        they asked for, a change of page last, and stops the run before the
        script."""
        if not votes.pending_reruns:
            return
        context = current()
        pages = context.pages if context is not None else None
        current_page = pages.current_page_script_hash if pages is not None else None

        def navigates(rerun: tuple[list[str], bool, str | None]) -> bool:
            return rerun[2] is not None and rerun[2] != current_page

        for fragment_ids, fragment_scoped, page_script_hash in sorted(
            votes.pending_reruns, key=navigates
        ):
            _blitnoi.request_rerun(fragment_ids, fragment_scoped, page_script_hash)
        if (
            votes.requested_targeted
            and votes.wants_interaction_default
            and not (context is not None and context.fragment_ids_this_run)
            and not any(navigates(rerun) for rerun in votes.pending_reruns)
        ):
            # The callbacks that returned ask for the whole app, which wins
            # over the fragments the others named: as in Streamlit, it runs
            # with the interaction's clicks, without their callbacks.
            self._keep_replay_trigger_values()
            _blitnoi.request_rerun([], False, None, replay_triggers=True)
        raise RerunScript

    def _run_callback(
        self, metadata: WidgetMetadata, callback: Any, votes: _CallbackRerunVotes
    ) -> None:
        context = current()
        # A callback runs in the fragment of its widget.
        outer_fragment_id = context.fragment_id if context is not None else None
        if context is not None:
            context.in_callback = True
            context.fragment_id = metadata.fragment_id
        try:
            returned = callback(
                *(metadata.callback_args or ()), **(metadata.callback_kwargs or {})
            )
            # An async callback runs to completion before the next one, in
            # Streamlit's callback order: the callbacks of a run come before
            # its script, where the session loop is never running
            # (docs/specs/speci_issue_8488.md, FR-11 and FR-12).
            if _async.is_coroutine(returned):
                _async.run_now(returned, "The widget's callback")
        except RerunScript as stopped:
            if (
                context is not None
                and context.async_run is not None
                and context.async_run.error is stopped
            ):
                # A child task's rerun reaches the same callback vote as one
                # raised directly by the callback, without poisoning the next.
                context.async_run.error = None
            # As in Streamlit, st.rerun() stops the callback, and its rerun
            # waits for the other callbacks.
            rerun = stopped.rerun or ([], False, None)
            if rerun[0]:
                votes.requested_targeted = True
            else:
                votes.wants_interaction_default = True
            votes.pending_reruns.append(rerun)
        else:
            votes.wants_interaction_default = True
        finally:
            if context is not None:
                context.in_callback = False
                context.fragment_id = outer_fragment_id

    def _dispatch_trigger_callbacks(
        self, widget_id: str, metadata: WidgetMetadata, votes: _CallbackRerunVotes
    ) -> None:
        """Calls the callbacks of the events the browser sent, in order."""
        try:
            payloads = self._widget_value(widget_id)
        except KeyError:
            return
        if payloads is None:
            return
        for payload in payloads if isinstance(payloads, list) else [payloads]:
            if isinstance(payload, dict):
                event = payload.get("event")
                if isinstance(event, str) and metadata.callbacks:
                    callback = metadata.callbacks.get(event)
                    if callback is not None:
                        self._run_callback(metadata, callback, votes)

    def _dispatch_json_change_callbacks(
        self, widget_id: str, metadata: WidgetMetadata, votes: _CallbackRerunVotes
    ) -> None:
        """Calls the callbacks of the keys of a JSON state that changed."""
        try:
            new_value = self._widget_value(widget_id)
        except KeyError:
            new_value = None
        old_value = self._old_state.get(widget_id)

        def unwrap(value: Any) -> dict[str, Any]:
            if not isinstance(value, dict):
                return {}
            if set(value.keys()) == {"value"} and isinstance(value.get("value"), dict):
                return dict(value["value"])
            return dict(value)

        new_map, old_map = unwrap(new_value), unwrap(old_value)
        if not (new_map or old_map) or not metadata.callbacks:
            return
        changed = {
            key
            for key in new_map.keys() | old_map.keys()
            if old_map.get(key) != new_map.get(key)
        }
        for key in changed:
            callback = metadata.callbacks.get(key)
            if callback is not None:
                self._run_callback(metadata, callback, votes)

    def _widget_changed(self, widget_id: str) -> bool:
        try:
            value = self._widget_value(widget_id)
        except KeyError:
            value = None
        return cast("bool", value != self._old_state.get(widget_id))

    # Widgets.

    def register_widget(
        self, metadata: WidgetMetadata, user_key: str | None
    ) -> tuple[Any, bool]:
        """Returns the widget's value, and whether the browser must be sent it."""
        widget_id = metadata.id
        self._metadata[widget_id] = metadata
        if metadata.form_id and self._form_widgets is not None:
            widgets = self._form_widgets.get(metadata.form_id)
            if widgets is not None:
                widgets.append(widget_id)
        if user_key is not None:
            self._key_to_id[user_key] = widget_id
            self._id_to_key[widget_id] = user_key

        # A widget bound to a query parameter takes the URL's value at first.
        # Also True when the URL decided it by leaving the parameter out, after
        # the browser's back or forward button.
        url_value_seeded = False
        if metadata.bind == "query-params" and user_key is not None:
            self._query_param_bound_widget_ids.add(widget_id)
            url_value_seeded = self._handle_query_param_binding(metadata, user_key)
            # The URL decided: what the browser sent is not the value.
            if url_value_seeded:
                self._incoming_strings.pop(widget_id, None)
        elif metadata.bind is None and user_key is not None:
            self._query_param_bound_widget_ids.discard(widget_id)
            self.query_params.unbind_and_clear_param(widget_id)
        # A value kept for another page goes.
        dropped = False
        if metadata.persist_state is not None and user_key is not None:
            page = _current_page()
            self._persist_tracker.register(
                widget_id, user_key, metadata.persist_state, page
            )
            if self._persist_tracker.take_pending_drop(
                widget_id, user_key, page, is_bound=metadata.bind == "query-params"
            ):
                dropped = self._drop_widget_value(widget_id, user_key)
        elif metadata.persist_state is None and user_key is not None:
            self._persist_tracker.untrack(widget_id, user_key)

        # A disabled widget keeps its value whatever the browser claims.
        discarded = False
        if (
            metadata.disabled
            and widget_id in self._new_widget_state
            and not url_value_seeded
        ):
            del self._new_widget_state[widget_id]
            self._incoming_strings.pop(widget_id, None)
            discarded = user_key is None or user_key not in self._new_session_state

        if self._find(widget_id, user_key) is _MISSING and not url_value_seeded:
            default = metadata.deserializer(None)
            self._new_widget_state[widget_id] = _copy(default)
        value = self._find(widget_id, user_key)
        if value is _MISSING:
            raise KeyError(user_key or widget_id)
        value = _copy(value)

        restored_bound = False
        if metadata.bind == "query-params" and user_key is not None:
            restored_bound = self._sync_bound_param(
                metadata, user_key, value, url_value_seeded
            )
        # As in Streamlit 1.66, a keyed widget whose value, other than its
        # default, comes from a previous run tells the browser to show it:
        # kept by `persist_state` while the widget was away, or set on its key
        # before the widget was first shown, as `setdefault` does.
        restored_session_state = (
            user_key is not None
            and user_key not in self._new_session_state
            and widget_id not in self._new_widget_state
            and (
                user_key in self._old_state
                or (metadata.persist_state is not None and widget_id in self._old_state)
            )
            and value != metadata.deserializer(None)
        )
        set_by_user = user_key is not None and user_key in self._new_session_state
        changed = set_by_user or restored_bound or restored_session_state or dropped
        # A resumed session's widget, whose page may be new (Blitnoï
        # extension, docs/specs/speci_issue_6602.md, FR-6 and FR-7).
        resumed = self._resumed_widget_ids
        # pylint: disable-next=unsupported-membership-test
        if resumed is not None and widget_id in resumed:
            resumed.discard(widget_id)
            changed = True
        return value, changed or discarded

    def incoming_string(self, widget_id: str) -> str | None:
        """The label the browser sent for a string widget this run, if it
        still stands for the widget's value: a value `format_func` cannot
        format, made by an earlier run, is then matched by it (Streamlit
        1.66, #15618)."""
        return self._incoming_strings.get(widget_id)

    def _handle_query_param_binding(
        self, metadata: WidgetMetadata, user_key: str
    ) -> bool:
        """Binds the widget to its query parameter; returns whether the URL
        decided the widget's value.

        On the first load the URL wins, on later runs the session state, and
        the browser's value always. After the browser's back or forward
        button, the URL wins over all of them: a parameter missing or invalid
        gives the widget its default, even over a value the script set this
        run (Streamlit 1.66)."""
        widget_id = metadata.id
        context = current()
        history = context is not None and context.is_history_navigation
        self.query_params.bind_widget(
            param_key=user_key,
            widget_id=widget_id,
            value_type=metadata.value_type,
            script_hash=context.script_hash if context is not None else "",
        )
        if widget_id in self._new_widget_state and not metadata.disabled:
            if not history:
                return False
            # A value kept from before, such as on a page change, goes too.
            del self._new_widget_state[widget_id]
        if (
            widget_id in self._old_state
            and user_key in self._new_session_state
            and not history
        ):
            return False
        url_value = self.query_params.get_initial_value(user_key)
        if url_value is not None and self._seed_widget_from_url(
            metadata, user_key, url_value
        ):
            return True
        if not history:
            return False
        default = metadata.deserializer(None)
        self._new_widget_state[widget_id] = _copy(default)
        self._new_session_state[user_key] = _copy(default)
        return True

    def _seed_widget_from_url(
        self, metadata: WidgetMetadata, user_key: str, url_value: str | list[str]
    ) -> bool:
        """Gives the widget the URL's value, when it is a valid one; else the
        parameter goes from the URL."""
        from blitnoi._query_params import (  # noqa: PLC0415 (import cycle)
            is_empty_url_value,
            parse_url_param,
        )

        params = self.query_params
        if is_empty_url_value(url_value) and not metadata.clearable:
            params.remove_param(user_key)
            return False
        try:
            parsed = parse_url_param(url_value, metadata.value_type)
            value = metadata.deserializer(parsed)
            default = metadata.deserializer(None)
            if value == default or (isinstance(value, list) and not value and parsed):
                params.remove_param(user_key)
                return False
            if (
                metadata.formatted_options is not None
                and metadata.value_type == "string_value"
                and isinstance(parsed, str)
                and parsed not in metadata.formatted_options
            ):
                params.remove_param(user_key)
                return False
            if metadata.value_type == "string_array_value" and isinstance(parsed, list):
                sanitized = _sanitize_url_array(
                    parsed,
                    valid_options=metadata.formatted_options,
                    max_length=metadata.max_array_length,
                    allow_duplicates=metadata.allow_url_duplicates,
                )
                if sanitized is not None:
                    if not sanitized:
                        params.remove_param(user_key)
                        return False
                    value = metadata.deserializer(sanitized)
                    if value == default:
                        params.remove_param(user_key)
                        return False
            self._new_widget_state[metadata.id] = value
            self._new_session_state[user_key] = value
            serialized = metadata.serialize(value)
            if serialized != parsed:
                params.set_corrected_value(user_key, serialized, metadata.value_type)
        except (ValueError, TypeError, IndexError):
            params.remove_param(user_key)
            return False
        return True

    def _sync_bound_param(
        self,
        metadata: WidgetMetadata,
        user_key: str,
        value: Any,
        url_value_seeded: bool,
    ) -> bool:
        """Keeps the URL's parameter in step with a bound widget's value;
        returns whether a value kept by key came back to the widget."""
        params = self.query_params
        known = metadata.id in self._old_state or user_key in self._old_state
        set_by_user = user_key in self._new_session_state
        if value != metadata.deserializer(None):
            if (
                user_key in self._old_state
                and not params.has_param(user_key)
                and not set_by_user
            ):
                params.set_corrected_value(
                    user_key, metadata.serialize(value), metadata.value_type
                )
                return True
            if set_by_user and not url_value_seeded and known:
                serialized = metadata.serialize(value)
                if not params.stored_param_matches_corrected_value(
                    user_key, serialized, metadata.value_type
                ):
                    params.set_corrected_value(
                        user_key, serialized, metadata.value_type
                    )
        elif (
            set_by_user
            and not url_value_seeded
            and params.has_param(user_key)
            and known
        ):
            params.remove_param(user_key)
        else:
            params.discard_param_no_forward_msg(user_key)
        return False

    def _drop_widget_value(self, widget_id: str, user_key: str) -> bool:
        removed = self._new_widget_state.pop(widget_id, None) is not None
        removed = self._old_state.pop(widget_id, None) is not None or removed
        return self._old_state.pop(user_key, None) is not None or removed

    def incoming_value(self, widget_id: str, value_type: str) -> Any:
        """The value the session holds for a widget this run, as the browser
        sends it, if it is of that type; None otherwise. Call it before the
        widget registers.

        As in Streamlit, a value callbacks already deserialized goes through
        the serializer the widget registered in its last run.
        """
        if widget_id not in self._new_widget_state:
            return None
        value = self._new_widget_state[widget_id]
        if isinstance(value, _Serialized):
            if value.kind != value_type:
                return None
            metadata = self._metadata.get(widget_id)
            if metadata is None or metadata.serializer is None:
                return value.value
            # Keep the old widget's normalization (e.g. an empty required
            # button group becomes its default), but only when a command
            # actually asks for its incoming value, not for every callback scan.
            return metadata.serializer(self._widget_value(widget_id))
        metadata = self._metadata.get(widget_id)
        if metadata is None or metadata.serializer is None:
            return None
        return metadata.serializer(value) if metadata.value_type == value_type else None

    def is_set_this_run(self, user_key: str) -> bool:
        return user_key in self._new_session_state

    def reset_state_value(self, user_key: str, value: Any) -> None:
        """Sets a widget's value from within the widget's own command."""
        self._new_session_state[user_key] = value

    # Lookups.

    def _get(self, widget_id: str | None, user_key: str | None) -> Any:
        value = self._find(widget_id, user_key)
        if value is _MISSING:
            raise KeyError(user_key or widget_id)
        return value

    def _has(self, widget_id: str | None, user_key: str | None) -> bool:
        return self._find(widget_id, user_key) is not _MISSING

    def _find(self, widget_id: str | None, user_key: str | None) -> Any:
        """What the script set, else what the browser sent, deserialized on
        first use, else the value of the last run; _MISSING without one, for
        the lookups of every widget, which a KeyError raised and caught
        would slow down."""
        if user_key is not None:
            value = self._new_session_state.get(user_key, _MISSING)
            if value is not _MISSING:
                return value
        if widget_id is not None:
            value = self._new_widget_state.get(widget_id, _MISSING)
            if value is not _MISSING:
                if type(value) is not _Serialized:
                    return value
                try:
                    return self._widget_value(widget_id)
                except KeyError:
                    pass
            value = self._old_state.get(widget_id, _MISSING)
            if value is not _MISSING:
                return value
        if user_key is not None:
            return self._old_state.get(user_key, _MISSING)
        return _MISSING

    def _widget_value(self, widget_id: str) -> Any:
        value = self._new_widget_state[widget_id]
        if isinstance(value, _Serialized):
            metadata = self._metadata[widget_id]
            value = metadata.deserializer(value.value if value.kind else None)
            self._new_widget_state[widget_id] = value
        return value

    def _ids_for(self, key: str) -> tuple[str | None, str | None]:
        """The widget ID and the user key a key refers to."""
        if key.startswith(ID_PREFIX):
            return key, self._id_to_key.get(key)
        return self._key_to_id.get(key), key

    def _lookup(self, key: str) -> Any:
        return self._get(*self._ids_for(key))

    def _keys(self, old_keys: Iterable[str] | None = None) -> set[str]:
        # As in Streamlit, a user key whose widget is known counts as that
        # widget's ID: compaction refreshes the widget's value, and leaves a
        # value set on the key before the widget was first shown as it was.
        if old_keys is None:
            old_keys = self._old_state
        keys = {self._key_to_id.get(key, key) for key in old_keys}
        keys.update(self._new_widget_state)
        keys.update(self._key_to_id.get(key, key) for key in self._new_session_state)
        return keys

    def keys_for_stats(self) -> set[str]:
        """The keys Streamlit's `len(SessionState)` counts, which metrics
        show: widget IDs and internal keys included."""
        return self._keys() | self._internal_keys

    # What the agent API reads of a session between its runs (Streamlit 1.67).

    def get_widget_metadata(self, widget_id: str) -> WidgetMetadata | None:
        """The latest metadata a widget registered, if any."""
        return self._metadata.get(widget_id)

    def get_widget_id_from_key(self, user_key: str) -> str | None:
        """The element ID the widget with `user_key` last registered under,
        which outlives the widget as its metadata does."""
        return self._key_to_id.get(user_key)

    def get_widget_value(self, widget_id: str) -> Any:
        """The value a widget holds: set through `st.session_state`, else
        this run's, else the last run's; a KeyError without one. A chat
        message still as the browser sent it is read as its text, without
        the deserializer that takes its uploads."""
        user_key = self._id_to_key.get(widget_id)
        if user_key is not None and user_key in self._new_session_state:
            return self._new_session_state[user_key]
        value = self._new_widget_state.get(widget_id, _MISSING)
        if type(value) is _Serialized and value.kind == "chat_input_value":
            return value.value[0] if isinstance(value.value, tuple) else None
        found = self._find(widget_id, user_key)
        if found is _MISSING:
            raise KeyError(widget_id)
        return found

    def get_widget_states(self) -> list[tuple[str, str | None, Any]]:
        """Every widget's value this run, as the browser sends it:
        `(widget_id, value_type, value)`, the value serialized."""
        states: list[tuple[str, str | None, Any]] = []
        for widget_id, value in list(self._new_widget_state.items()):
            if type(value) is _Serialized:
                states.append((widget_id, value.kind, value.value))
                continue
            metadata = self._metadata.get(widget_id)
            if metadata is None or metadata.serializer is None:
                continue
            try:
                serialized = metadata.serializer(value)
            except Exception:  # noqa: S112, BLE001 (a value the widget cannot send back)
                continue
            states.append((widget_id, metadata.value_type, serialized))
        return states

    def last_run_failed(self) -> bool:
        """Whether the runtime recorded the last run as raising."""
        flag = self._new_session_state.get(
            SCRIPT_RUN_WITHOUT_ERRORS_KEY,
            self._old_state.get(SCRIPT_RUN_WITHOUT_ERRORS_KEY),
        )
        return flag is False

    def mark_script_ran(self, ran_without_errors: bool = True) -> None:
        """Streamlit records whether each run raised in session state, under
        an internal key, once the script has run."""
        self._internal_keys.add(SCRIPT_RUN_WITHOUT_ERRORS_KEY)
        self._old_state[SCRIPT_RUN_WITHOUT_ERRORS_KEY] = ran_without_errors

    def maybe_check_serializable(self) -> None:
        """With `runner.enforceSerializableSessionState`, raises as Streamlit
        does for the first value that cannot be pickled."""
        from blitnoi import _config  # noqa: PLC0415

        if not _config.get_option("runner.enforceSerializableSessionState"):
            return
        for key in self._keys():
            try:
                pickle.dumps(self[key], 5)  # The bytes are dropped.
            except Exception as error:
                message = (
                    f"Cannot serialize the value (of type `{type(self[key])}`) of "
                    f"'{key}' in st.session_state. Streamlit has been configured to "
                    "use [pickle](https://docs.python.org/3/library/pickle.html) to "
                    "serialize session_state values. Please convert the value to a "
                    "pickle-serializable type. To learn more about this behavior, "
                    "see [our docs](https://docs.streamlit.io/knowledge-base/"
                    "using-streamlit/serializable-session-state)."
                )
                raise UnserializableSessionStateError(message) from error

    # `st.session_state`.

    def __getitem__(self, key: str) -> Any:
        try:
            return self._present(key, self._lookup(key))
        except KeyError:
            raise KeyError(_missing_key(key)) from None

    def __setitem__(self, key: str, value: Any) -> None:
        context = current()
        widget_id = self._key_to_id.get(key)
        if context is not None and (
            widget_id in context.widget_ids or key in context.form_ids
        ):
            raise StreamlitWidgetAlreadyInstantiatedError(key)
        self._new_session_state[key] = value

    def __delitem__(self, key: str) -> None:
        widget_id, user_key = self._ids_for(key)
        found = False
        for state, name in (
            (self._new_session_state, user_key),
            (self._old_state, user_key),
            (self._new_widget_state, widget_id),
            (self._old_state, widget_id),
        ):
            if name is not None and name in state:
                del state[name]
                found = True
        if user_key is not None:
            self._key_to_id.pop(user_key, None)
        if widget_id is not None:
            self._id_to_key.pop(widget_id, None)
        if not found:
            raise KeyError(_missing_key(key))

    def filtered_state(self) -> dict[str, Any]:
        """Values by user key, as `st.session_state` shows them."""
        state = {}
        for key in self._keys():
            if key.startswith(STREAMLIT_INTERNAL_KEY_PREFIX):
                continue  # Streamlit's own, as its trigger aggregators.
            if key.startswith(ID_PREFIX):
                user_key = self._id_to_key.get(key)
                if user_key is None:
                    continue  # Widgets without a key are not shown.
            else:
                user_key = key
            try:  # noqa: SIM105 (for every key: cheaper than contextlib.suppress)
                state[user_key] = self._present(key, self._lookup(key))
            except KeyError:
                pass
        return state

    def filtered_value(self, key: str | None, default: Any = None) -> Any:
        """What `filtered_state()` holds for a user key, `default` without
        one: a lookup of that key alone, for the widgets that ask at each
        run, where the whole state presents every value of the session."""
        if key is None or key.startswith((ID_PREFIX, STREAMLIT_INTERNAL_KEY_PREFIX)):
            return default
        value = self._find(self._key_to_id.get(key), key)
        if value is _MISSING:
            return default
        try:
            return self._present(key, value)
        except KeyError:
            return default

    def _present(self, key: str, value: Any) -> Any:
        """The value as `st.session_state` shows it, for widgets that shape it."""
        widget_id = key if key.startswith(ID_PREFIX) else self._key_to_id.get(key)
        metadata = self._metadata.get(widget_id) if widget_id else None
        if metadata is None or metadata.presenter is None:
            return value
        return metadata.presenter(value, self)


def _missing_key(key: str) -> str:
    return (
        f'st.session_state has no key "{key}". Did you forget to initialize it? '
        "More info: https://docs.streamlit.io/develop/concepts/architecture/"
        "session-state#initialization"
    )


def user_key_from_element_id(element_id: str) -> str | None:
    """The user key of an element ID, or None when it has none."""
    user_key: str | None = element_id.split("-", maxsplit=2)[-1]
    return None if user_key == "None" else user_key


class SafeSessionState:
    """A session state as AppTest shows it, as Streamlit's
    `SafeSessionState`: a mapping, whose keys are attributes too."""

    _state: SessionState
    _yield_callback: Callable[[], None]

    def __init__(self, state: SessionState, yield_callback: Callable[[], None]) -> None:
        object.__setattr__(self, "_state", state)
        object.__setattr__(self, "_yield_callback", yield_callback)

    @property
    def filtered_state(self) -> dict[str, Any]:
        """The combined session and widget state, excluding keyless widgets."""
        return self._state.filtered_state()

    def __getitem__(self, key: str) -> Any:
        self._yield_callback()
        return self._state[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self._yield_callback()
        self._state[key] = value

    def __delitem__(self, key: str) -> None:
        self._yield_callback()
        del self._state[key]

    def __contains__(self, key: str) -> bool:
        self._yield_callback()
        return self._state._has(*self._state._ids_for(key))

    def __getattr__(self, key: str) -> Any:
        try:
            return self[key]
        except KeyError:
            raise AttributeError(f"{key} not found in session_state.") from None

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value

    def __delattr__(self, key: str) -> None:
        try:
            del self[key]
        except KeyError:
            raise AttributeError(f"{key} not found in session_state.") from None

    def __repr__(self) -> str:
        """Presents itself as a simple dict of the underlying session state."""
        kv = ((k, self._state[k]) for k in self._state._keys())
        s = ", ".join(f"{k}: {v!r}" for k, v in kv)
        return f"{{{s}}}"


@dataclass
class RunContext:
    """The script run in progress on the current thread."""

    session_state: SessionState
    script_hash: str
    widget_ids: set[str] = field(default_factory=set)
    user_keys: set[str] = field(default_factory=set)
    in_callback: bool = False
    session_id: str | None = None
    form_ids: set[str] = field(default_factory=set)
    # The forms whose summary of a refused submission the run has shown: it
    # goes before the first submit button only (speci_issue_7165.md, FR-14).
    form_summaries_shown: set[str] = field(default_factory=set)
    # The blocks of the forms the run showed, by form ID, as it sent them
    # (see _form_rules.FormBlock): the run sends one again when the browser
    # must clear its form differently, or clear it now.
    form_blocks: dict[str, Any] = field(default_factory=dict)
    # The places kept for a summary before the blocks opened right in a form
    # that shows one, by the block's delta path (see _form_rules.summary_slot).
    form_summary_slots: dict[tuple[int, ...], Any] = field(default_factory=dict)
    # The skeletons `st.skeleton()` holds back until `with` replaces them
    # or the run's next output (see _skeleton_slot).
    held_skeletons: list[Any] = field(default_factory=list)
    # Where the next element of each root container goes, and the containers
    # entered with `with`, innermost last (see _delta_generator).
    cursors: dict[int, Any] = field(default_factory=dict)
    dg_stack: list[Any] = field(default_factory=list)
    # How many places the run took in each container, by its root and the
    # path of its block (Blitnoï extension, see _container_end).
    container_counts: dict[tuple[int, tuple[int, ...]], int] = field(
        default_factory=dict
    )
    # Fragments: the session's (see _fragment), those this run runs alone,
    # None for a run of the script, the one running now, those the run
    # showed, and the definitions their keys belong to.
    fragment_storage: Any = None
    fragment_ids_this_run: list[str] | None = None
    fragment_id: str | None = None
    # The path of the running fragment's container, as (root, *path): what
    # the fragment writes elsewhere goes to containers made outside it.
    fragment_delta_path: tuple[int, ...] | None = None
    new_fragment_ids: set[str] = field(default_factory=set)
    # What the run must settle before it ends: the async fragments,
    # dialogs and pages it started and nobody awaited
    # (docs/specs/speci_issue_8488.md, FR-8).
    tracked_awaitables: list[Any] = field(default_factory=list)
    async_run: Any = None
    fragment_user_keys: dict[str, str] = field(default_factory=dict)
    has_dialog_opened: bool = False
    # Whether the browser's back or forward button asked for the run: the
    # widgets bound to the URL take their values from it again.
    is_history_navigation: bool = False
    # The page margins the run's st.set_page_config calls gave, over the
    # options, and the style that shows them (see _margins); None until then.
    margins: dict[str, str] | None = None
    margins_dg: Any = None
    # The grids without a key the run drew, by fragment, which name their
    # styles (see blitnoi.ext.grid); None until the first.
    grid_counts: dict[str, int] | None = None
    # The main script, and the session's pages (see _navigation);
    # script_hash is the page whose elements the script sends now.
    main_script_hash: str = ""
    main_script_path: str = ""
    pages: Any = None
    # The module the script runs as, `__main__` on this thread (see _runner).
    main_module: Any = None
    # What st.context shows: the headers of the request that opened the
    # browser's connection, its address, and what the browser told of itself
    # with the run, as (timezone, timezone_offset, locale, url, is_embedded,
    # color_scheme); None for a run the script asked for.
    client_headers: list[tuple[str, str]] = field(default_factory=list)
    remote_ip: str | None = None
    context_info: tuple[Any, ...] | None = None
    # Who the viewer is, which st.user shows.
    user_info: dict[str, Any] = field(default_factory=dict)
    # Parallel fragments: the run's workers, whether this thread is one, and
    # the fragment whose container the script made before handing it over.
    parallel: Any = None
    is_parallel_worker: bool = False
    pre_allocated_fragment_id: str | None = None
    # The keys of bn.ext.server_state the run read, as (key, fragment ID or
    # ""), which its session follows once it ends (Blitnoï extension).
    server_state_reads: set[tuple[str, str]] | None = None
    # Whether the run took in what the browser reported of its storage,
    # which it does once (Blitnoï extension, see _client_storage).
    client_storage_synced: bool = False
    # Whether this is the first run of a session resumed from a store, and
    # the on_resume callbacks it ran (Blitnoï extension, see _sessions).
    session_resumed: bool = False
    resume_callbacks_ran: set[str] = field(default_factory=set)
    # Whether this is the first run of a session that replaces one its
    # browser named, gone since (Blitnoï extension,
    # docs/specs/speci_issue_1628.md, FR-1).
    session_expired: bool = False
    # Whether this is the first run of a session, where on_start's functions
    # run, those it ran, and, in an on_end function, why the session ends
    # (Blitnoï extension, docs/specs/speci_issue_7688.md, FR-1, FR-4).
    session_started: bool = False
    start_callbacks_ran: set[str] = field(default_factory=set)
    session_ending: str | None = None
    # Whether a guard of bn.ext.sessions.guard is running, where
    # bn.ext.sessions.end() stops the run (docs/specs/session_guard.md, FR-3).
    in_session_guard: bool = False
    # Per-run cache of serialized DataFrame Arrow IPC bytes, keyed byid(df).
    arrow_cache: dict[int, tuple[Any, tuple[Any, ...], bytes]] | None = None


# A task owns its placement; everything else still belongs to the run.
# The thread-local guard prevents asyncio.to_thread from inheriting permission
# to issue UI commands through the copied Context.
_task_context: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "blitnoi_task_context", default=None
)


class TaskContext:
    _placement = frozenset(
        {
            "cursors",
            "dg_stack",
            "fragment_id",
            "fragment_delta_path",
            "script_hash",
        }
    )

    def __init__(self, context: Any) -> None:
        object.__setattr__(self, "root", getattr(context, "root", context))
        for name in self._placement:
            value = getattr(context, name)
            object.__setattr__(self, name, list(value) if name == "dg_stack" else value)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.root, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in self._placement:
            object.__setattr__(self, name, value)
        else:
            setattr(self.root, name, value)


# A background task runs beside the script, on a thread of its own
# (docs/specs/speci_issue_6687.md, FR-9): it holds no run, and the commands
# that draw and the session's state refuse it, so that it returns data
# instead of writing to a page it does not own.
background_task_context: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "blitnoi_background_task", default=None
)


def refuse_in_background_task(what: str = "Streamlit commands") -> None:
    """Raises `task-no-script-context` when called inside a background task
    (docs/specs/speci_issue_6687.md, FR-9, FR-11)."""
    if background_task_context.get() is None:
        return
    raise StreamlitAPIException(
        f"{what} cannot be called from a background task. Return a value "
        "and render it from the script.",
        error_id="task-no-script-context",
    )


_local = threading.local()
# Outside a script run, as under plain `python app.py`, commands use this one.
_bare_session_state = SessionState()


def current() -> RunContext | None:
    context = getattr(_local, "context", None)
    task = _task_context.get()
    return task if task is not None and task.root is context else context


def set_current(context: RunContext | None) -> None:
    _local.context = context


@contextlib.contextmanager
def active_script_hash(page_script_hash: str) -> Generator[None]:
    """Runs the block as part of a page: its elements and widgets carry the
    page's hash, as in Streamlit."""
    context = current()
    if context is None:
        yield
        return
    outer = context.script_hash
    context.script_hash = page_script_hash
    _blitnoi.set_active_script_hash(page_script_hash)
    try:
        yield
    finally:
        context.script_hash = outer
        _blitnoi.set_active_script_hash(outer)


def current_fragment_id() -> str:
    """The fragment running now, which the deltas it sends carry, or ""."""
    context = current()
    return (context.fragment_id or "") if context is not None else ""


def session_state() -> SessionState:
    context = current()
    if context is None:
        refuse_in_background_task("st.session_state")
    return context.session_state if context is not None else _bare_session_state


def user_key(key: str | int | None) -> str | None:
    if key is None:
        return None
    key = str(key)
    if not key:
        raise StreamlitValueError("key", ["a non-empty string"])
    if key.startswith(ID_PREFIX):
        raise StreamlitAPIException("Keys beginning with $$ID are reserved.")
    return key


def element_id(
    element_type: str,
    *,
    user_key: str | None,
    dg: Any = None,
    key_as_main_identity: bool | frozenset[str],
    **kwargs: Any,
) -> str:
    """Computes an element ID exactly as Streamlit does, and registers it.

    With a key, only the parameters in `key_as_main_identity` (none when it
    is True) take part, so the ID survives changes to the others. Without
    one, the ID of a widget also depends on its form and root container,
    taken from its DeltaGenerator `dg`.
    """
    context = current()
    keyed = user_key is not None and key_as_main_identity is not False
    if isinstance(key_as_main_identity, frozenset) and user_key:
        identity = {k: v for k, v in kwargs.items() if k in key_as_main_identity}
    else:
        identity = {} if keyed else dict(kwargs)
    if context is not None:
        identity["active_script_hash"] = context.script_hash
    if dg is not None and not keyed:
        identity["form_id"] = dg._current_form_id()
        identity["active_dg_root_container"] = dg._active_dg._root_container

    digest = _blitnoi.element_id_hash(
        element_type,
        user_key,
        [
            (str(name), value if type(value) is bytes else str(value))
            for name, value in identity.items()
        ],
    )
    element_id = f"{ID_PREFIX}-{digest}-{user_key}"

    if context is not None:
        if user_key is not None:
            if user_key in context.user_keys:
                raise StreamlitDuplicateElementKey(user_key)
            context.user_keys.add(user_key)
        if element_id in context.widget_ids:
            raise StreamlitDuplicateElementId(element_type)
        context.widget_ids.add(element_id)
    return element_id


class SessionStateProxy(MutableMapping[str, Any]):
    """`st.session_state`: the state of the session whose script is running."""

    def __getitem__(self, key: str) -> Any:
        return session_state()[_proxy_key(key)]

    def __setitem__(self, key: str, value: Any) -> None:
        session_state()[_proxy_key(key)] = value

    def __delitem__(self, key: str) -> None:
        del session_state()[_proxy_key(key)]

    def __iter__(self) -> Iterator[str]:
        _blitnoi.yield_point()
        return iter(session_state().filtered_state())

    def __len__(self) -> int:
        _blitnoi.yield_point()
        return len(session_state().filtered_state())

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(_missing_attribute(name)) from None

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value

    def __delattr__(self, name: str) -> None:
        try:
            del self[name]
        except KeyError:
            raise AttributeError(_missing_attribute(name)) from None

    def __str__(self) -> str:
        # As in Streamlit: the state as a dict, where its repr stays the
        # object's, which `st.help` does not show.
        return str(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return session_state().filtered_state()


def _proxy_key(key: Any) -> str:
    # As in Streamlit, every use of `st.session_state` is a point where the
    # script stops if a newer run is waiting.
    _blitnoi.yield_point()
    key = str(key)
    user_key(key)  # Rejects empty and reserved keys.
    return cast("str", key)


def _missing_attribute(name: str) -> str:
    return (
        f'st.session_state has no attribute "{name}". Did you forget to '
        "initialize it? More info: https://docs.streamlit.io/develop/concepts/"
        "architecture/session-state#initialization"
    )
