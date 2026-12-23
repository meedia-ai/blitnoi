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
# Adapted from Streamlit 1.67's `streamlit.testing.v1` for Blitnoï.
from __future__ import annotations

import atexit
import builtins
import contextlib
import copy
import functools
import inspect
import logging
import queue
import tempfile
import textwrap
import threading
import time
import traceback
import weakref
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast
from urllib import parse

from blitnoi import (
    _blitnoi,
    _client_storage,
    _config,
    _json,
    _margins,
    _navigation,
    _runner,
)
from blitnoi._navigation import page_icon_and_name
from blitnoi._secrets import Secrets
from blitnoi._state import (
    SCRIPT_RUN_WITHOUT_ERRORS_KEY,
    TESTING_KEY,
    SafeSessionState,
    SessionState,
)
from blitnoi.components.v2.component_manager import get_bidi_component_manager
from blitnoi.proto.ClientState_pb2 import ContextInfo
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg
from blitnoi.testing.v1.element_tree import (
    AudioInput,
    Block,
    BlockList,
    Button,
    ButtonGroup,
    CameraInput,
    Caption,
    Card,
    ChatInput,
    ChatMessage,
    Checkbox,
    Code,
    ColorPicker,
    Column,
    Dataframe,
    DateInput,
    DateTimeInput,
    Divider,
    DownloadButton,
    EChartsChart,
    ElementList,
    ElementTree,
    Error,
    Exception,  # noqa: A004 (Streamlit's name for the element)
    Expander,
    ExtGrid,
    Feedback,
    FileUploader,
    Grid,
    Header,
    Help,
    Html,
    Image,
    Info,
    InitialValue,
    Json,
    Latex,
    LinkButton,
    Markdown,
    MenuButton,
    Metric,
    Multiselect,
    Node,
    NumberInput,
    PageLink,
    Pagination,
    Progress,
    Radio,
    Selectbox,
    SelectSlider,
    Slider,
    Space,
    Status,
    Subheader,
    Success,
    Tab,
    Table,
    Text,
    TextArea,
    TextInput,
    TimeInput,
    Title,
    Toast,
    Toggle,
    Warning,  # noqa: A004 (Streamlit's name for the element)
    WidgetList,
    _form_clear_flags,
    _submitted_form_ids,
    _use_form_clear_defaults,
    _widget_form_id,
    parse_tree_from_messages,
    repr_,
)
from blitnoi.testing.v1.errors import AppTestError
from blitnoi.testing.v1.util import app_test_mode, calc_hash

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from blitnoi._fragment import FragmentStorage
    from blitnoi.proto.WidgetStates_pb2 import WidgetStates

    PageHash = str
    PageInfo = dict[str, str]

TMP_DIR = tempfile.TemporaryDirectory()
atexit.register(TMP_DIR.cleanup)

# The st.context properties a browser sends with every rerun, mapped to the
# ContextInfo field that carries each one and the type of its value.
# headers, cookies, and ip_address come from the session's client instead,
# so AppTest.context cannot seed them.
_CONTEXT_INFO_FIELDS: Final[dict[str, tuple[str, type]]] = {
    "timezone": ("timezone", str),
    "timezone_offset": ("timezone_offset", int),
    "locale": ("locale", str),
    "url": ("url", str),
    "is_embedded": ("is_embedded", bool),
    "theme": ("color_scheme", str),
}
_CONTEXT_THEMES: Final = ("light", "dark")
# The ContextInfo fields in the order of RunContext.context_info.
_CONTEXT_TUPLE_FIELDS: Final = (
    "timezone",
    "timezone_offset",
    "locale",
    "url",
    "is_embedded",
    "color_scheme",
)


# A dict subclass rather than UserDict, because RunContext.user_info must be
# a dict.
class _SeededUserInfo(dict[str, Any]):  # noqa: FURB189
    """User dict for one ``AppTest`` run.

    ``st.logout()`` clears this dict in place. When it contained
    ``is_logged_in``, ``clear()`` sets that key back to ``False`` so the
    rest of the run, including an internal ``st.rerun()``, reads a
    logged-out user.
    """

    def clear(self) -> None:
        had_login_flag = "is_logged_in" in self
        super().clear()
        if had_login_flag:
            self["is_logged_in"] = False

    def copy(self) -> dict[str, Any]:
        # st.user.to_dict() returns this copy. Return a plain dict, as a real
        # session does.
        return dict(self)


def _user_info_for_run(user: object) -> _SeededUserInfo:
    """Copy ``AppTest.user`` into the dict that a run reads as ``st.user``.

    The copy keeps ``st.logout()`` from clearing the test's own dict. Raises
    ``AppTestError`` when ``user`` is not a dict.
    """
    if not isinstance(user, dict):
        raise AppTestError(f"AppTest.user must be a dict, not {type(user).__name__}.")
    return _SeededUserInfo(copy.deepcopy(user))


def _context_info_from_dict(context: object) -> ContextInfo | None:
    """Build the ``ContextInfo`` that ``AppTest.context`` seeds for a run.

    Returns ``None`` when ``context`` is empty. A ``None`` value leaves that
    field unset, so ``st.context`` reads it as ``None``, matching a client
    that omitted the field. Raises ``AppTestError`` when ``context`` is not a
    dict, and for an unknown key, a value of the wrong type, a
    ``timezone_offset`` outside the int32 range, or a theme other than
    ``"light"`` or ``"dark"``.
    """
    if not isinstance(context, dict):
        raise AppTestError(
            f"AppTest.context must be a dict, not {type(context).__name__}."
        )
    if not context:
        return None
    info = ContextInfo()
    for key, value in context.items():
        if key not in _CONTEXT_INFO_FIELDS:
            supported = ", ".join(repr(name) for name in sorted(_CONTEXT_INFO_FIELDS))
            raise AppTestError(
                f"AppTest.context does not support {key!r}. Supported keys: "
                f"{supported}."
            )
        if value is None:
            continue
        field_name, value_type = _CONTEXT_INFO_FIELDS[key]
        # Reject bool explicitly: protobuf would otherwise coerce True to a
        # one-minute offset.
        if not isinstance(value, value_type) or (
            value_type is int and isinstance(value, bool)
        ):
            raise AppTestError(
                f"AppTest.context[{key!r}] must be {value_type.__name__}, not "
                f"{type(value).__name__}."
            )
        if key == "theme" and value not in _CONTEXT_THEMES:
            themes = " or ".join(repr(theme) for theme in _CONTEXT_THEMES)
            raise AppTestError(
                f"AppTest.context['theme'] must be {themes}, not {value!r}."
            )
        try:
            setattr(info, field_name, value)
        except ValueError as ex:
            # An int outside the int32 range of timezone_offset.
            raise AppTestError(
                f"AppTest.context[{key!r}] has an invalid value {value!r}: {ex}"
            ) from ex
    return info


def _context_tuple(info: ContextInfo) -> tuple[Any, ...]:
    """``info`` as ``RunContext.context_info``, None for each unset field."""
    return tuple(
        getattr(info, name) if info.HasField(name) else None
        for name in _CONTEXT_TUPLE_FIELDS
    )


# Closing a session waits for its teardown, and a test's session is closed
# when the garbage collector reaches the `AppTest` that owned it. A finalizer
# runs on whatever thread the collector interrupted, holding whatever locks
# that thread holds, so it must not wait for another thread: the teardown it
# waits for may want one of those locks, and neither ever moves again
# (docs/specs/blocking_finalizers.md).
#
# So the collector only hands the session over. One thread of our own closes
# them, in the order they came. At exit, that thread finishes the close it is
# in and the ones queued before it stops: a teardown still running when the
# interpreter finalizes calls back into Python and aborts the process. What
# comes after is closed at exit, where nothing else is running.
_TO_CLOSE: queue.SimpleQueue[Any] = queue.SimpleQueue()
_STOP = object()
_CLOSER: threading.Thread | None = None
_CLOSER_LOCK = threading.Lock()


def _close_queued_sessions() -> None:
    while True:
        session = _TO_CLOSE.get()
        if session is _STOP:
            return
        try:
            session.close()
        except builtins.Exception:
            logging.getLogger(__name__).warning(
                "A test session could not be closed.", exc_info=True
            )


def _start_closer() -> None:
    """Starts that thread, when a session is made. Never called from a
    finalizer: it takes a lock, which a finalizer may not do."""
    global _CLOSER  # noqa: PLW0603 (one closer per process)
    with _CLOSER_LOCK:
        if _CLOSER is None:
            _CLOSER = threading.Thread(
                target=_close_queued_sessions,
                name="blitnoi-apptest-closer",
                daemon=True,
            )
            _CLOSER.start()


@atexit.register
def _close_pending_sessions() -> None:
    """Waits for the closer, then closes what the collector handed over
    since. At exit nothing else runs, so waiting here is safe."""
    global _CLOSER  # noqa: PLW0603 (one closer per process)
    with _CLOSER_LOCK:
        closer, _CLOSER = _CLOSER, None
    if closer is not None and closer.is_alive():
        _TO_CLOSE.put(_STOP)
        closer.join()
    while True:
        try:
            session = _TO_CLOSE.get_nowait()
        except queue.Empty:
            return
        # The process is ending anyway.
        with contextlib.suppress(builtins.Exception):
            session.close()


# What a run that starts leaves of the messages of the previous one, as
# Streamlit's forward message queue keeps them, with toasts.
_LIFECYCLE_MESSAGES = frozenset(
    {
        "new_session",
        "script_finished",
        "session_status_changed",
        "parent_message",
        "page_info_changed",
    }
)


def _is_toast_delta(msg: ForwardMsg) -> bool:
    return cast(
        "bool",
        msg.HasField("delta")
        and msg.delta.WhichOneof("type") == "new_element"
        and msg.delta.new_element.WhichOneof("type") == "toast",
    )


def _messages_of_last_run(
    messages: list[ForwardMsg], fragments: FragmentStorage | None = None
) -> list[ForwardMsg]:
    """The messages AppTest shows of a run, as Streamlit's local script runner
    keeps them: a run clears those of the previous one, but for the deltas of
    the rest of the page when it runs fragments. A fragment run also drops the
    deltas of the fragments nested in those it runs, which redraw what they
    still render, as the browser does (Streamlit 1.68)."""
    queue: list[ForwardMsg] = []
    for msg in messages:
        if msg.WhichOneof("type") == "new_session":
            fragment_ids = list(msg.metadata.run.fragment_ids) or None
            queue = [
                kept
                for kept in queue
                if kept.WhichOneof("type") in _LIFECYCLE_MESSAGES
                or _is_toast_delta(kept)
                or (
                    fragment_ids is not None
                    and kept.delta.fragment_id not in fragment_ids
                    and not (
                        kept.delta.fragment_id
                        and fragments is not None
                        and fragments.has_ancestor_in(
                            kept.delta.fragment_id, fragment_ids
                        )
                    )
                )
            ]
        queue.append(msg)
    return queue


def _previous_deltas(messages: list[ForwardMsg]) -> list[ForwardMsg]:
    """The deltas of the previous run, which the next one starts from, so
    that a fragment run keeps the elements outside the fragment, as the
    browser does. Not the toasts, which the browser shows once."""
    return [
        msg
        for msg in messages
        if msg.HasField("delta") and msg.delta.new_element.WhichOneof("type") != "toast"
    ]


def _ran_only_fragments(messages: list[ForwardMsg]) -> bool:
    """Whether the last run, after any st.rerun(), ran only fragments and
    skipped the main script."""
    for msg in reversed(messages):
        if msg.WhichOneof("type") == "new_session":
            return bool(msg.metadata.run.fragment_ids)
    return False


def _query_params_from_query_string(query_string: str) -> dict[str, str | list[str]]:
    """Parse a query string into the value shapes a test author assigns to ``AppTest.query_params``.

    Single values become ``str`` so ``at.query_params["x"] = "1"`` round-trips.
    Repeated keys stay ``list[str]`` so the next run still encodes each value
    as its own ``key=value`` pair. Blank values (``?foo=``) are kept as ``""``
    rather than dropped.
    """
    parsed = parse.parse_qs(query_string, keep_blank_values=True)
    # Same single-value unwrap as QueryParams.populate_from_query_string.
    return {
        key: values[0] if len(values) == 1 else values for key, values in parsed.items()
    }


def _final_query_string(messages: list[ForwardMsg], query_string: str) -> str:
    """The page's query string once the script ran: the last one it set."""
    for msg in reversed(messages):
        if msg.HasField("page_info_changed"):
            return cast("str", msg.page_info_changed.query_string)
    return query_string


@functools.cache
def _discover_bidi_components() -> None:
    """Registers the components v2 installed packages declare, once, as
    Streamlit's runtime does."""
    get_bidi_component_manager().discover_and_register_components()


@dataclass(frozen=True)
class PageConfig:
    """What Blitnoï adds to Streamlit's page settings, in the last run.

    margins : Mapping[str, str]
        The margins of the main content area, from "top", "bottom", "left"
        and "right" to "auto" or a length such as "20px" or "1.5rem".
    """

    margins: Mapping[str, str]


def _run_margins(messages: list[ForwardMsg]) -> dict[str, str] | None:
    """The margins a run's st.set_page_config calls gave; None without."""
    margins = None
    for msg in messages:
        if msg.HasField("delta") and msg.delta.new_element.HasField("html"):
            margins = _margins.of_run_style(msg.delta.new_element.html.body) or margins
    return margins


class _AppTestSessionState:
    """The session state of an `AppTest`, as Streamlit 1.66 shows it.

    Items and attributes reach the whole state, as `st.session_state` does.
    The mapping methods show the filtered state instead: the user's keys and
    the keyed widgets, without Blitnoï's and Streamlit's own.
    """

    _state: SafeSessionState

    def __init__(self, state: SafeSessionState) -> None:
        object.__setattr__(self, "_state", state)

    def get(self, key: str, default: Any = None) -> Any:
        """The value of `key`, or `default` when it is not set."""
        try:
            return self._state[key]
        except KeyError:
            return default

    def keys(self) -> Any:
        return self._state.filtered_state.keys()

    def items(self) -> Any:
        return self._state.filtered_state.items()

    def values(self) -> Any:
        return self._state.filtered_state.values()

    def to_dict(self) -> dict[str, Any]:
        """The user's state and the values of the keyed widgets."""
        return self._state.filtered_state

    def __iter__(self) -> Iterator[str]:
        return iter(self._state.filtered_state)

    def __len__(self) -> int:
        return len(self._state.filtered_state)

    def __getitem__(self, key: str) -> Any:
        return self._state[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self._state[key] = value

    def __delitem__(self, key: str) -> None:
        del self._state[key]

    def __contains__(self, key: object) -> bool:
        # Membership follows the filtered view; items still reach the keys
        # AppTest itself reads.
        return key in self._state.filtered_state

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
        return repr(self._state.filtered_state)


class BrowserStore(dict[str, Any]):  # noqa: FURB189 (the store is read as the dict it is)
    """A store of the browser AppTest simulates, `at.local_storage` or
    `at.cookies` (Blitnoï extension, docs/specs/speci_issue_5105.md, FR-12):
    what the browser holds, which a test may set before a run, and
    `operations`, what the last run issued, in order, each a dict with its
    `op` ("set", "del" or "clear") and `key`, and with its `value`, and for
    local storage its `expires`, in milliseconds, or for a cookie its
    `header`, the `Set-Cookie` value."""

    def __init__(
        self,
        values: Mapping[str, Any] | None = None,
        *,
        operations: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(values or {})
        self.operations: list[dict[str, Any]] = operations or []


# A run that left the user store as it was.
_NO_STORE = object()


class _TestUsers:
    """`bn.ext.auth.users`, on an `AppTest`'s store in memory."""

    def __init__(self, app_test: AppTest) -> None:
        self._app_test = app_test

    def __getattr__(self, name: str) -> Any:
        from blitnoi import _auth_local

        member = getattr(_auth_local.users, name)

        def call(*arguments: Any, **keywords: Any) -> Any:
            saved = _auth_local.use_store(self._app_test._memory_user_store())
            try:
                return member(*arguments, **keywords)
            finally:
                _auth_local.use_store(saved)

        return call


class AppTest:
    """
    A simulated Streamlit app to check the correctness of displayed\
    elements and outputs.

    An instance of ``AppTest`` simulates a running Streamlit app. This class
    provides methods to set up, manipulate, and inspect the app contents via
    API instead of a browser UI. It can be used to write automated tests of an
    app in various scenarios. These can then be run using a tool like pytest.

    ``AppTest`` can be initialized by one of three class methods:

    * |st.testing.v1.AppTest.from_file|_ (recommended)
    * |st.testing.v1.AppTest.from_string|_
    * |st.testing.v1.AppTest.from_function|_

    Once initialized, Session State and widget values can be updated and the
    script can be run. Unlike an actual live-running Streamlit app, you need to
    call ``AppTest.run()`` explicitly to re-run the app after changing a widget
    value. Switching pages also requires an explicit, follow-up call to
    ``AppTest.run()``.

    ``AppTest`` enables developers to build tests on their app as-is, in the
    familiar Python test format, without major refactoring or abstracting out
    logic to be tested separately from the UI. Tests can run quickly with very
    low overhead. A typical pattern is to build a suite of tests for an app
    that ensure consistent functionality as the app evolves, and run the tests
    locally and/or in a CI environment like GitHub Actions.

    .. note::
        ``AppTest`` renders one page at a time. For a multipage app, initialize
        ``AppTest`` with the app's entrypoint script, which is the same file
        you would pass to ``streamlit run``. This applies to apps that use
        ``st.navigation`` or a ``pages/`` directory. To test another
        file-based page, call ``AppTest.switch_page()`` followed by
        ``AppTest.run()``. Passing a page directly to ``AppTest.from_file()``
        makes that page the main script and changes how relative page paths
        are resolved.

    .. |st.testing.v1.AppTest.from_file| replace:: ``st.testing.v1.AppTest.from_file``
    .. _st.testing.v1.AppTest.from_file: #apptestfrom_file
    .. |st.testing.v1.AppTest.from_string| replace:: ``st.testing.v1.AppTest.from_string``
    .. _st.testing.v1.AppTest.from_string: #apptestfrom_string
    .. |st.testing.v1.AppTest.from_function| replace:: ``st.testing.v1.AppTest.from_function``
    .. _st.testing.v1.AppTest.from_function: #apptestfrom_function

    Attributes
    ----------
    secrets: dict[str, Any]
        Dictionary of secrets to be used by the simulated app. Use dict-like
        syntax to set secret values for the simulated app.

    session_state
        Session State for the simulated app. Supports item and attribute
        access plus dict-style operations from ``st.session_state``: ``get``,
        ``keys``, ``items``, ``values``, ``to_dict``, ``len``, and iteration.

    query_params: dict[str, Any]
        Dictionary of query parameters for the simulated app. Use dict-like
        syntax to set values before ``.run()``. After ``.run()``, a single
        occurrence is ``str`` (a one-element list collapses to ``str``),
        blank values are preserved as ``""``, and repeated keys stay
        ``list[str]``. That last case differs from ``st.query_params``,
        which returns only the last value.

    user: dict[str, Any]
        Dictionary of user information that the simulated app reads as
        ``st.user``. The default is ``{"email": "test@example.com"}``. To
        test a logged-in user, set ``"is_logged_in"`` to ``True`` and add the
        identity claims the app reads, such as ``"name"`` and ``"email"``.
        Put the tokens the app reads from ``st.user.tokens`` in a
        ``"tokens"`` dictionary. To test a logged-out user, set
        ``"is_logged_in"`` to ``False``.

        ``st.logout()`` leaves the dict you assigned unchanged and replaces
        ``user`` with a new dict. That dict applies to the rest of the run,
        including an internal ``st.rerun()``, and to later ``.run()`` calls:

        - If ``user`` contained ``"is_logged_in"``, it becomes
          ``{"is_logged_in": False}``, so those runs take the logged-out
          branch.
        - Otherwise, logout leaves ``user`` empty.

    context: dict[str, Any]
        Dictionary of browser information that the simulated app reads from
        ``st.context``. The supported keys are:

        - ``"timezone"``: A timezone name, such as ``"Europe/Berlin"``.
        - ``"timezone_offset"``: Minutes behind UTC, such as ``-60`` for
          UTC+1. AppTest does not derive this from ``"timezone"``: the
          offset depends on the date, so a derived value would change a
          test's result across daylight-saving transitions. Set both when
          the app reads both.
        - ``"locale"``: A language tag, such as ``"de-DE"``.
        - ``"url"``: The URL of the app.
        - ``"is_embedded"``: Whether the app is embedded.
        - ``"theme"``: ``"light"`` or ``"dark"``, read as
          ``st.context.theme.type``.

        A missing key or a ``None`` value reads as ``None``. Any other key or
        an invalid value raises ``AppTestError`` before the script runs.
    """

    def __init__(
        self,
        script_path: str | Path,
        *,
        default_timeout: float,
        args: tuple[Any, ...] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> None:
        self._script_path = str(script_path)
        self.default_timeout = default_timeout
        session_state = SessionState()
        session_state[TESTING_KEY] = {}
        self._session_state = SafeSessionState(session_state, lambda: None)
        self.session_state = _AppTestSessionState(self._session_state)
        self.query_params: dict[str, Any] = {}
        self.secrets: dict[str, Any] = {}
        self.user: dict[str, Any] = {"email": "test@example.com"}
        self.context: dict[str, Any] = {}
        self.args = args
        self.kwargs = kwargs
        self._page_hash = ""
        # The page hash at the end of the previous run, which a rerun that
        # does not switch pages asks for again.
        self._finished_page_script_hash = ""
        # Blitnoï extension (docs/specs/speci_issue_5105.md, FR-12): the
        # simulated browser's local storage and cookies, which a run starts
        # from and leaves as the browser would hold them, with the operations
        # it issued.
        self.local_storage = BrowserStore()
        self.cookies = BrowserStore()
        self._stored_local: dict[str, str] = {}
        # Pages registered by the most recent run, used to resolve switch_page()
        # against st.navigation hashes (which follow url_path, not filename).
        self._registered_pages: dict[PageHash, PageInfo] = {}
        # The session the script runs in, once it ran.
        self._session: _blitnoi.TestSession | None = None
        # The user store in memory that `users` fills
        # (docs/specs/speci_issue_8518.md, FR-29).
        self._user_store: Any = None
        # Form ids whose last submit used clear_on_submit. The next submit of
        # those forms serializes proto defaults for widgets the test has not
        # set, matching frontend pending-clear without an extra rerun.
        self._cleared_form_ids: set[str] = set()

        tree = ElementTree()
        tree._runner = self
        self._tree = tree

    @classmethod
    def from_string(cls, script: str, *, default_timeout: float = 3) -> AppTest:
        """
        Create an instance of ``AppTest`` to simulate an app page defined\
        within a string.

        This is useful for testing short scripts that fit comfortably as an
        inline string in the test itself, without having to create a separate
        file for it. The script must be executable on its own and so must
        contain all necessary imports.

        Parameters
        ----------
        script: str
            The string contents of the script to be run.

        default_timeout: float
            Default time in seconds before a script run is timed out. Can be
            overridden for individual ``.run()`` calls.

        Returns
        -------
        AppTest
            A simulated Streamlit app for testing. The simulated app can be
            executed via ``.run()``.

        """
        return cls._from_string(script, default_timeout=default_timeout)

    @classmethod
    def _from_string(
        cls,
        script: str,
        *,
        default_timeout: float = 3,
        args: tuple[Any, ...] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> AppTest:
        script_name = calc_hash(bytes(script, "utf-8"))

        path = Path(TMP_DIR.name, script_name)
        aligned_script = textwrap.dedent(script)
        path.write_text(aligned_script, encoding="utf-8")
        return AppTest(
            str(path), default_timeout=default_timeout, args=args, kwargs=kwargs
        )

    @classmethod
    def from_function(
        cls,
        script: Callable[..., Any],
        *,
        default_timeout: float = 3,
        args: tuple[Any, ...] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> AppTest:
        """
        Create an instance of ``AppTest`` to simulate an app page defined\
        within a function.

        This is similar to ``AppTest.from_string()``, but more convenient to
        write with IDE assistance. The script must be executable on its own and
        so must contain all necessary imports.

        Parameters
        ----------
        script: Callable
            A function whose body will be used as a script. Must be runnable
            in isolation, so it must include any necessary imports.

        default_timeout: float
            Default time in seconds before a script run is timed out. Can be
            overridden for individual ``.run()`` calls.

        args: tuple
            An optional tuple of args to pass to the script function.

        kwargs: dict
            An optional dict of kwargs to pass to the script function.

        Returns
        -------
        AppTest
            A simulated Streamlit app for testing. The simulated app can be
            executed via ``.run()``.

        """
        source_lines, _ = inspect.getsourcelines(script)
        source = textwrap.dedent("".join(source_lines))
        module = (
            source
            + "\n"
            + ("await " if inspect.iscoroutinefunction(script) else "")
            + f"{script.__name__ if hasattr(script, '__name__') else 'script'}(*__args, **__kwargs)"
        )
        return cls._from_string(
            module, default_timeout=default_timeout, args=args, kwargs=kwargs
        )

    @classmethod
    def from_file(
        cls, script_path: str | Path, *, default_timeout: float = 3
    ) -> AppTest:
        """
        Create an ``AppTest`` for an app entrypoint defined in a file.

        This option is most convenient for CI workflows and testing of
        published apps. The script must be executable on its own and so must
        contain all necessary imports. For a multipage app, pass the main
        script that you would supply to ``streamlit run``. To test a
        file-based child page, initialize from the main script and use
        ``AppTest.switch_page()``.

        Parameters
        ----------
        script_path: str | Path
            Path to the app's entrypoint script. An absolute path is used as
            given. A relative path is resolved against the Python file that
            calls ``AppTest.from_file()``.

        default_timeout: float
            Default time in seconds before a script run is timed out. Can be
            overridden for individual ``.run()`` calls.

        Returns
        -------
        AppTest
            A simulated Streamlit app for testing. The simulated app can be
            executed via ``.run()``.

        Raises
        ------
        FileNotFoundError
            If ``script_path`` does not point to an existing file.

        Examples
        --------
        Initialize a multipage app from its entrypoint, then switch to a page:

        >>> at = AppTest.from_file("app.py").run()
        >>> at.switch_page("pages/settings.py").run()
        """
        script_path = Path(script_path)
        if script_path.is_absolute():
            path = script_path
        else:
            stack = traceback.StackSummary.extract(traceback.walk_stack(None))
            caller_file = Path(stack[1].filename)
            path = caller_file.parent / script_path

        if not path.is_file():
            raise FileNotFoundError(
                f"AppTest script not found at {path.resolve()}. Relative paths are "
                "resolved against the file that calls AppTest.from_file()."
            )

        return AppTest(path, default_timeout=default_timeout)

    def _run(
        self,
        widget_state: WidgetStates | None = None,
        timeout: float | None = None,
        fragment_id: str = "",
    ) -> AppTest:
        """Run the script, and parse the output messages for querying
        and interaction.

        Timeout is in seconds, or None to use the default timeout of the runner.
        A ``fragment_id`` reruns only that fragment, like a widget interaction
        inside it does in the browser. If the session no longer holds that
        fragment, or a switch_page() is pending, the whole app reruns.
        """
        # Have to import the Blitnoï module itself so replacing st.secrets
        # is visible to other modules.
        import blitnoi as bn

        if timeout is None:
            timeout = self.default_timeout

        # Validate first: the user store and st.secrets below are only
        # restored after a run completes, so raising after the swap would
        # leak them into later tests.
        context_info = _context_info_from_dict(self.context)
        user_info = _user_info_for_run(self.user)

        if not Path(self._script_path).is_file():
            raise FileNotFoundError(f"File not found at {self._script_path}")
        session = self._local_session()
        # Fall back to a full rerun when the fragment is no longer registered
        # (the runner would drop the request) or a switch_page() is pending
        # (the destination page needs the main script).
        switch_pending = self._page_hash not in {"", self._finished_page_script_hash}
        with _runner._sessions_lock:
            fragments = _runner._fragments.get(session.session_id)
        if (
            switch_pending
            or fragments is None
            or not fragment_id
            or not fragments.contains(fragment_id)
        ):
            fragment_id = ""
        _discover_bidi_components()
        # Reset to ensure st.navigation works correctly regardless of prior test state.
        _navigation.PagesState.uses_pages_directory = (
            Path(self._script_path).parent / "pages"
        ).exists()
        with _runner._sessions_lock:
            pages = _runner._pages.get(session.session_id)
            _runner._script_globals[session.session_id] = {
                "__args": self.args if self.args is not None else (),
                "__kwargs": self.kwargs if self.kwargs is not None else {},
            }
        if pages is not None and not fragment_id:
            # Only the pages this run registers count, as with a new runner.
            # A fragment run skips st.navigation, and keeps the last full
            # run's pages, which st.switch_page() and st.page_link() inside
            # the fragment resolve, as in a browser session.
            pages.pages = None

        # What the run reads as st.user and st.context. st.logout() clears
        # the user dict in place, which the rest of the run and an internal
        # st.rerun() then read.
        _runner._viewers[session.session_id] = user_info
        if context_info is None:
            _runner._seeded_contexts.pop(session.session_id, None)
        else:
            _runner._seeded_contexts[session.session_id] = _context_tuple(context_info)
        saved_store = self._swap_user_store()
        saved_secrets: Secrets = bn.secrets
        # Only modify global secrets stuff if we have been given secrets
        if self.secrets:
            new_secrets = Secrets()
            new_secrets._secrets = self.secrets
            bn.secrets = new_secrets

        # Register any files from FileUploader widgets with the file manager
        self._register_uploaded_files(session.session_id)

        query_string = ""
        if self.query_params:
            query_string = parse.urlencode(self.query_params, doseq=True)
        # A local cache, unless the test chose a shared one
        # (docs/specs/speci_issue_5849.md, FR-26).
        from blitnoi import _caching  # noqa: PLC0415

        _caching.configure_for_app_test()
        # The run's spans, with tracing on, through the provider the test
        # installed (docs/specs/speci_issue_9159.md, FR-23).
        from blitnoi import _observability  # noqa: PLC0415

        _observability.configure_for_app_test()
        _client_storage.simulate_browser(
            session.session_id, self.local_storage, self.cookies, self._stored_local
        )
        # switch_page() sets _page_hash to the destination. An empty request
        # stays on the page the previous run finished on: "" would stand for
        # the main script's hash, which is not the url-path hash a multipage
        # app finished on, and the run would clear page-scoped state.
        requested_page_hash = self._page_hash or self._finished_page_script_hash
        # As in Streamlit, whose AppTest mocks the runtime while it runs.
        with app_test_mode():
            encoded, timed_out = session.run(
                None if widget_state is None else widget_state.SerializeToString(),
                query_string,
                requested_page_hash,
                timeout,
                # The language the simulated browser tells, from `at.context`.
                self.context.get("locale"),
                fragment_id or None,
            )
            if timed_out:
                raise RuntimeError(f"AppTest script run timed out after {timeout}(s)")
            _runner.end_plain_test_run(session.session_id)
            stored, cookies, operations = _client_storage.simulated_state(
                session.session_id
            )
            self._stored_local = stored
            self.local_storage = BrowserStore(
                _client_storage.decoded(stored),
                operations=[o for o in operations if o["store"] == "local_storage"],
            )
            self.cookies = BrowserStore(
                cookies, operations=[o for o in operations if o["store"] == "cookies"]
            )
            messages = [ForwardMsg.FromString(message) for message in encoded]
            # Each run starts from the previous one's deltas, which a run of
            # the whole app clears, and a fragment run keeps outside it.
            last_run = _messages_of_last_run(
                _previous_deltas(getattr(self, "_last_messages", None) or [])
                + messages,
                fragments,
            )
            self._last_messages = last_run
            self._tree = parse_tree_from_messages(last_run)
            self._margins = _run_margins(last_run)
            self._tree._runner = self
            # A failed run that never reaches st.navigation leaves a
            # main-page-only fallback, and so does a fragment run, which
            # skips st.navigation. Keep the last navigation registry in those
            # cases so switch_page() does not silently hash the filename. A
            # successful full run that no longer calls st.navigation must
            # drop the stale map.
            with _runner._sessions_lock:
                pages = _runner._pages.get(session.session_id)
            self._finished_page_script_hash = (
                pages.current_page_script_hash if pages is not None else ""
            )
            # The run consumed the switch. Later runs stay on the page it
            # finished on, which differs when that page called st.switch_page().
            self._page_hash = ""
            new_pages = pages.get_pages() if pages is not None else {}
            if any("url_pathname" in info for info in new_pages.values()) or (
                self._session_state[SCRIPT_RUN_WITHOUT_ERRORS_KEY]
                and not _ran_only_fragments(messages)
            ):
                self._registered_pages = new_pages
        self.query_params = _query_params_from_query_string(
            _final_query_string(messages, query_string)
        )
        self.user = dict(user_info)

        if self.secrets:
            if bn.secrets._secrets is not None:
                self.secrets = dict(bn.secrets._secrets)
            bn.secrets = saved_secrets
        self._restore_user_store(saved_store)

        return self

    # Accounts (docs/specs/speci_issue_8518.md, FR-29). The viewer is
    # `user`, as in Streamlit 1.67.

    @property
    def users(self) -> Any:
        """`bn.ext.auth.users`, on the store in memory the app's runs see,
        for the test to fill: a Blitnoï extension."""
        return _TestUsers(self)

    def _memory_user_store(self) -> Any:
        if self._user_store is None:
            from blitnoi._auth_store import SqliteStore

            self._user_store = SqliteStore(":memory:")
        return self._user_store

    def _swap_user_store(self) -> Any:
        """Puts the store in memory in place of the configured one, for a
        run of an app that signs viewers in, or whose test filled it."""
        if self._user_store is None and not _config.get_option(
            "blitnoi.auth.providers"
        ):
            return _NO_STORE
        from blitnoi import _auth_local

        return _auth_local.use_store(self._memory_user_store())

    def _restore_user_store(self, saved: Any) -> None:
        if saved is not _NO_STORE:
            from blitnoi import _auth_local

            _auth_local.use_store(saved)

    def _local_session(self) -> _blitnoi.TestSession:
        """The session the script runs in, whose state is this app's."""
        if self._session is None:
            # As in Streamlit, the viewer is a made-up one.
            session = _blitnoi.TestSession(
                self._script_path, _json.dumps({"email": "test@example.com"})
            )
            _start_closer()
            # `SimpleQueue.put` is the C one: it never waits and is safe to
            # call from a finalizer, which is the whole point.
            weakref.finalize(self, _TO_CLOSE.put, session)
            with _runner._sessions_lock:
                _runner._sessions[session.session_id] = self._session_state._state
            self._session = session
        return self._session

    def _register_uploaded_files(self, session_id: str) -> None:
        """Register bytes for widgets that upload files.

        Covers ``st.file_uploader``, ``st.audio_input``, ``st.camera_input``,
        and files attached to ``st.chat_input``. Those widgets read the bytes
        back from the session's uploaded files while deserializing widget
        state.
        """
        submitted = _submitted_form_ids(self._tree)
        form_clears = _form_clear_flags(self._tree)
        for widget in (
            *self._tree.file_uploader,
            *self._tree.audio_input,
            *self._tree.camera_input,
            *self._tree.chat_input,
        ):
            form_id = _widget_form_id(widget)
            saved_files = widget._files
            if form_id and form_id not in submitted:
                # Re-register only the files committed by the last submit;
                # newly staged uploads wait for this form's submit button.
                widget._files = InitialValue()
            elif _use_form_clear_defaults(
                widget,
                submitted=submitted,
                cleared=self._cleared_form_ids,
                form_clears=form_clears,
            ):
                continue
            try:
                files_to_register = widget._get_files_to_register()
            finally:
                widget._files = saved_files
            for (
                file_id,
                filename,
                content,
                mime_type,
            ) in files_to_register:
                _blitnoi.add_uploaded_file(
                    session_id, file_id, filename, mime_type, content
                )

    def export(  # noqa: PLR0913
        self,
        path: Any,
        *,
        format: str | None = None,  # noqa: A002
        sidebar: bool = True,
        layout: str | None = None,
        max_rows: int | None = None,
        paper: str | None = None,
        landscape: bool | None = None,
        footer: bool | None = None,
        width: int | None = None,
        pixel_ratio: float | None = None,
        render_timeout: float | None = None,
        pages: list[str] | str | None = None,
    ) -> Path | str:
        """Blitnoï extension: writes a snapshot of the page after the last
        `run()`, the page as the app showed it, which any static web server
        serves with no Python and no app server, or a PDF or PNG of it,
        which a headless browser renders; returns the path written, or the
        URL for a store.

        Parameters
        ----------
        path : str, os.PathLike or StorageLocation
            Where to write it, replacing what is there: a local path, or a
            location in a store, such as "s3://bucket/report.zip", or
            "s3://bucket/site/" or a `StorageLocation` for a site, whose
            objects replace those under its prefix.
        format : "site", "zip", "html", "pdf", "png", "xlsx" or None
            A folder, the folder in a zip file, a single HTML file, which
            opens from disk, a PDF, a PNG image of the whole page, or an
            Excel workbook of its tables. None follows `path`: a name ending
            in `.zip` gives "zip", one ending in `.html` or `.htm` "html",
            `.pdf` "pdf", `.png` "png", `.xlsx` "xlsx", and any other a
            "site". A PDF or a PNG needs Playwright and a browser
            (``pip install "blitnoi[pdf]" && playwright install chromium``);
            a workbook, XlsxWriter (``pip install "blitnoi[xlsx]"``).
        sidebar : bool
            Whether the sidebar is in the snapshot.
        layout : "report" or "screen" or None
            PDF and PNG: "report" (the default) shows every tab, every
            expander open and every dataframe row, as static tables;
            "screen" shows the page as the app showed it.
        max_rows : int or None
            PDF and PNG, report layout: the rows shown of each dataframe,
            10,000 by default, 0 for all.
        paper : str or None
            PDF: "a4" (the default), "letter", "legal", "a3", "a5" or
            "tabloid".
        landscape : bool or None
            PDF: landscape sheets.
        footer : bool or None
            PDF: whether each sheet has a footer with the page's title and
            its number, True by default.
        width : int or None
            PNG: the width at which the page is laid out, in CSS pixels,
            1280 by default.
        pixel_ratio : float or None
            PNG: device pixels per CSS pixel, 2 by default.
        render_timeout : float or None
            PDF and PNG: seconds the browser may take, 60 by default.
        pages : list of str, "all" or None
            PDF: the app's pages to put in it, one after the other, each on
            new sheets, by the names of their URL paths ("" for the main
            page), or "all" for every page in the order of the navigation.
            Each page is run in turn, as a viewer going from one to the next
            would, with the session state they share; then the page this
            AppTest was on is run again. None exports that page alone.
        """
        from blitnoi import _export  # noqa: PLC0415

        messages = getattr(self, "_last_messages", None) or []
        more: list[Any] = []
        if pages is not None:
            names = list(_export.pages(messages)) if pages == "all" else list(pages)
            if len(names) > 1:
                _export.check_several_pages(_export.kind_of(path, format))
            if names:
                # The page the app is on: since a rerun stays on the page the
                # previous run finished on (#17305), an empty request after
                # the export's runs would stay on the last page exported.
                back = self._page_hash or self._finished_page_script_hash
                try:
                    runs = _export.run_pages(self, names)
                finally:
                    self._page_hash = back
                    self.run()
                messages, more = runs[0], runs[1:]

        output, _page, _size = _export.export(
            messages,
            path,
            script_path=self._script_path,
            format=format,
            sidebar=sidebar,
            render={
                "layout": layout,
                "max_rows": max_rows,
                "paper": paper,
                "landscape": landscape,
                "footer": footer,
                "width": width,
                "pixel_ratio": pixel_ratio,
                "render_timeout": render_timeout,
            },
            more_pages=more,
        )
        return output

    @property
    def page_config(self) -> PageConfig:
        """Blitnoï extension: what Blitnoï adds to the page settings of the
        last run, such as its margins."""
        margins = getattr(self, "_margins", None) or _margins.configured()
        return PageConfig(margins=dict(margins))

    def run(self, *, timeout: float | None = None) -> AppTest:
        """Run the script from the current state.

        This is equivalent to manually rerunning the app or the rerun that
        occurs upon user interaction. ``AppTest.run()`` must be manually called
        after updating a widget value or switching pages as script reruns do
        not occur automatically as they do for live-running Streamlit apps.

        If every widget changed since the last run is inside the same fragment
        or dialog, only that fragment reruns, as it would in the browser.
        Elements outside the fragment keep what the previous run rendered. The
        whole app reruns when widgets changed in more than one fragment or
        outside any fragment, or when a ``switch_page()`` is pending.

        Changes that don't trigger a rerun in the browser don't count: widgets
        staged in an unsubmitted form, widgets with ``on_change="ignore"``,
        and assignments to ``session_state``, ``query_params``, or
        ``context``. To have the main script read them, call ``run()``
        without a staged fragment interaction.

        Parameters
        ----------
        timeout : float or None
            The maximum number of seconds to run the script. If ``timeout`` is
            ``None`` (default), Streamlit uses the default timeout set for the
            instance of ``AppTest``.

        Returns
        -------
        AppTest
            self

        """
        return self._tree.run(timeout=timeout)

    def resume(self, *, timeout: float | None = None) -> AppTest:
        """Blitnoï extension: runs the script as the first run of a session
        resumed from a store (docs/specs/speci_issue_6602.md, FR-13).

        The session's state goes through what a store would keep, in memory:
        the keys ``bn.ext.sessions.exclude()`` names and the values that
        cannot be pickled are left behind, and the others come back as
        copies. Then the script runs, keeping its widget values, with
        ``bn.ext.sessions.resumed`` True and the ``on_resume`` callbacks
        running as the script reaches them. Nothing is written anywhere.

            at = AppTest.from_file("app.py").run()
            at.resume()
            assert at.session_state.conn == "rebuilt"

        Parameters
        ----------
        timeout : float or None
            The maximum number of seconds to run the script. ``None``
            (default) uses the default timeout of the instance.

        Returns
        -------
        AppTest
            self
        """
        import pickle  # noqa: PLC0415

        from blitnoi import _sessions  # noqa: PLC0415 (import cycle)

        session = self._local_session()
        state = self._session_state._state
        saved = _sessions.snapshot(
            state,
            self._script_path,
            strict=bool(_config.get_option("blitnoi.sessions.strict")),
        )
        _sessions.restore(state, pickle.loads(pickle.dumps(saved, 5)))  # noqa: S301
        _sessions.mark_pending(session.session_id, saved["query_string"])
        return self._run(None, timeout=timeout)

    def expire(self, *, timeout: float | None = None) -> AppTest:
        """Blitnoï extension: runs the script as the first run of a session
        that replaces one its browser named, gone since
        (docs/specs/speci_issue_1628.md, FR-6).

        ``bn.ext.sessions.expired`` is True in this run, and
        ``blitnoi.sessions.expiredNotice``, when set, shows as a toast. A real
        session that replaces an expired one starts blank: call it on a new
        ``AppTest``, before any other run, to test the same.

            at = AppTest.from_file("app.py").expire()
            assert at.info[0].value == "Your session expired."

        Parameters
        ----------
        timeout : float or None
            The maximum number of seconds to run the script. ``None``
            (default) uses the default timeout of the instance.

        Returns
        -------
        AppTest
            self
        """
        from blitnoi import _sessions  # noqa: PLC0415 (import cycle)

        _sessions.mark_expired(self._local_session().session_id)
        return self._run(None, timeout=timeout)

    def wait_for_tasks(self, timeout: float | None = None) -> AppTest:
        """Blitnoï extension: waits for this session's background tasks, then
        runs the script again (docs/specs/speci_issue_6687.md, FR-12).

        ``run()`` returns without waiting, as the server does, so a test that
        wants to assert on a result waits for it first:

            at = AppTest.from_file("app.py").run()   # the task is started
            at.wait_for_tasks()                      # it lands, and the page
            assert at.dataframe[0].value.shape == (3, 2)   # shows it

        Parameters
        ----------
        timeout : float or None
            The most seconds to wait. ``None`` (default) uses the instance's
            default timeout. A task still running when the time is up raises
            ``RuntimeError``; it is the test's to cancel or to wait for.

        Returns
        -------
        AppTest
            self
        """
        from blitnoi import _background_tasks  # noqa: PLC0415 (import cycle)

        session = self._local_session()
        deadline = time.monotonic() + (
            self.default_timeout if timeout is None else timeout
        )
        while True:
            running = [
                task
                for task in _background_tasks.tasks_of(session.session_id)
                if task.running
            ]
            if not running:
                break
            if time.monotonic() > deadline:
                keys = ", ".join(sorted(task.key for task in running))
                raise RuntimeError(
                    f"The background tasks {keys} are still running after the "
                    "timeout of AppTest.wait_for_tasks()."
                )
            time.sleep(0.01)
        return self.run(timeout=timeout)

    def switch_page(self, page_path: str) -> AppTest:
        """Switch to a file-based page relative to the app's main script.

        This method does not automatically rerun the app. Use a follow-up call
        to ``AppTest.run()`` to obtain the elements on the selected page. The
        main script supplied to ``AppTest.from_file()`` remains the path root
        after switching pages.

        Call ``run()`` at least once before switching pages. Before the first
        run, Streamlit identifies the page by its filename, which does not
        match a page that ``st.navigation`` registers with a custom
        ``url_path``. If page registration depends on Session State, call
        ``run()`` after updating the state and before switching pages.

        Parameters
        ----------
        page_path: str
            Path of the page to switch to. The path must be relative to the
            main script's location (e.g. ``"pages/my_page.py"``).

        Returns
        -------
        AppTest
            self

        Raises
        ------
        ValueError
            If ``page_path`` does not point to a file relative to the main
            script, or if ``st.navigation`` is active and the file is not a
            registered page.

        Examples
        --------
        >>> at = AppTest.from_file("app.py").run()
        >>> at.switch_page("pages/settings.py").run()

        """
        main_dir = Path(self._script_path).parent
        full_page_path = main_dir / page_path
        if not full_page_path.is_file():
            raise ValueError(
                f"Could not find page {page_path!r} relative to the main script "
                f"{self._script_path!r}. Resolved page path: "
                f"{str(full_page_path.resolve())!r}."
            )
        page_path_str = str(full_page_path.resolve())
        self._page_hash = self._resolve_page_hash(page_path_str)
        return self

    def _resolve_page_hash(self, page_path_str: str) -> str:
        """Map a page file to the script hash a real session would use.

        ``st.Page`` hashes ``url_path``, which may differ from the filename.
        After the first run, match the resolved script path against pages
        registered by ``st.navigation`` or a ``pages/`` directory.
        """
        _, page_name = page_icon_and_name(Path(page_path_str))
        filename_hash = calc_hash(page_name)
        target = Path(page_path_str).resolve()

        path_matches = [
            page_hash
            for page_hash, info in self._registered_pages.items()
            if (script_path := info.get("script_path"))
            and Path(str(script_path)).resolve() == target
        ]
        if path_matches:
            # A file can be registered under multiple URL paths. Prefer the
            # page whose URL matches the filename, then registration order.
            return next(
                (
                    page_hash
                    for page_hash in path_matches
                    if self._registered_pages[page_hash].get("url_pathname")
                    == page_name
                ),
                path_matches[0],
            )

        # st.navigation registers url_pathname even for callable-only pages.
        # Do not fall back to a filename-slug hash: that can collide with a
        # callable page or a custom url_path and silently open the wrong page
        # (https://github.com/streamlit/streamlit/issues/16611).
        has_navigation_registry = any(
            "url_pathname" in info for info in self._registered_pages.values()
        )
        if has_navigation_registry:
            known_pages = [
                str(info["script_path"])
                if info.get("script_path")
                else str(info.get("url_pathname") or info.get("page_name") or page_hash)
                for page_hash, info in self._registered_pages.items()
            ]
            raise ValueError(
                f"Could not find a navigation page for {page_path_str!r}. "
                "AppTest.switch_page() matches registered script paths. "
                "If page registration depends on Session State, call "
                "AppTest.run() after updating the state and before switching. "
                f"Known pages: {known_pages}."
            )
        return filename_hash

    @property
    def main(self) -> Block:
        """Sequence of elements within the main body of the app.

        Returns
        -------
        Block
            A container of elements. Block can be queried for elements in the
            same manner as ``AppTest``. For example, ``Block.checkbox`` will
            return all ``st.checkbox`` within the associated container.
        """
        return self._tree.main

    @property
    def sidebar(self) -> Block:
        """Sequence of all elements within ``st.sidebar``.

        Returns
        -------
        Block
            A container of elements. Block can be queried for elements in the
            same manner as ``AppTest``. For example, ``Block.checkbox`` will
            return all ``st.checkbox`` within the associated container.
        """
        return self._tree.sidebar

    @property
    def bottom(self) -> Block:
        """Sequence of all elements within ``st.bottom``.

        This includes an ``st.chat_input`` placed at the top level of the
        app, which Streamlit pins to the bottom container.

        Returns
        -------
        Block
            A container of elements. Block can be queried for elements in the
            same manner as ``AppTest``. For example, ``Block.checkbox`` will
            return all ``st.checkbox`` within the associated container.
        """
        return self._tree.bottom

    @property
    def audio_input(self) -> WidgetList[AudioInput]:
        """Sequence of all ``st.audio_input`` widgets.

        Returns
        -------
        WidgetList of AudioInput
            Sequence of all ``st.audio_input`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.audio_input[0]`` for the first widget or
            ``at.audio_input(key="my_key")`` for a widget with a given key.
        """
        return self._tree.audio_input

    @property
    def button(self) -> WidgetList[Button]:
        """Sequence of all ``st.button`` and ``st.form_submit_button`` widgets.

        Returns
        -------
        WidgetList of Button
            Sequence of all ``st.button`` and ``st.form_submit_button``
            widgets. Individual widgets can be accessed from a WidgetList by
            index (order on the page) or key. For example, ``at.button[0]`` for
            the first widget or ``at.button(key="my_key")`` for a widget with a
            given key.
        """
        return self._tree.button

    @property
    def button_group(self) -> WidgetList[ButtonGroup[Any]]:
        """Sequence of all ``st.pills`` and ``st.segmented_control`` widgets.

        Returns
        -------
        WidgetList of ButtonGroup
            Sequence of all ``st.pills`` and ``st.segmented_control`` widgets.
            Individual widgets can be accessed from a WidgetList by index
            (order on the page) or key. For example, ``at.button_group[0]`` for
            the first widget or ``at.button_group(key="my_key")`` for a widget
            with a given key.
        """
        return self._tree.button_group

    @property
    def pills(self) -> WidgetList[ButtonGroup[Any]]:
        """Sequence of all ``st.pills`` widgets.

        Returns
        -------
        WidgetList of ButtonGroup
            Sequence of all ``st.pills`` widgets (filtered by style).
            Individual widgets can be accessed from a WidgetList by index
            (order on the page) or key. For example, ``at.pills[0]`` for
            the first widget or ``at.pills(key="my_key")`` for a widget
            with a given key.
        """
        return self._tree.pills

    @property
    def segmented_control(self) -> WidgetList[ButtonGroup[Any]]:
        """Sequence of all ``st.segmented_control`` widgets.

        Returns
        -------
        WidgetList of ButtonGroup
            Sequence of all ``st.segmented_control`` widgets (filtered by style).
            Individual widgets can be accessed from a WidgetList by index
            (order on the page) or key. For example, ``at.segmented_control[0]``
            for the first widget or ``at.segmented_control(key="my_key")``
            for a widget with a given key.
        """
        return self._tree.segmented_control

    @property
    def camera_input(self) -> WidgetList[CameraInput]:
        """Sequence of all ``st.camera_input`` widgets.

        Returns
        -------
        WidgetList of CameraInput
            Sequence of all ``st.camera_input`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.camera_input[0]`` for the first widget or
            ``at.camera_input(key="my_key")`` for a widget with a given key.
        """
        return self._tree.camera_input

    @property
    def caption(self) -> ElementList[Caption]:
        """Sequence of all ``st.caption`` elements.

        Returns
        -------
        ElementList of Caption
            Sequence of all ``st.caption`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.caption[0]`` for the first element. Caption is an
            extension of the Element class.
        """
        return self._tree.caption

    @property
    def chat_input(self) -> WidgetList[ChatInput]:
        """Sequence of all ``st.chat_input`` widgets.

        Returns
        -------
        WidgetList of ChatInput
            Sequence of all ``st.chat_input`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.chat_input[0]`` for the first widget or
            ``at.chat_input(key="my_key")`` for a widget with a given key.
        """
        return self._tree.chat_input

    @property
    def chat_message(self) -> BlockList[ChatMessage]:
        """Sequence of all ``st.chat_message`` blocks.

        Returns
        -------
        BlockList of ChatMessage
            Individual messages can be accessed by index. For example,
            ``at.chat_message[0]``. ``st.chat_message`` has no key.
            ChatMessage is an extension of the Block class.
        """
        return self._tree.chat_message

    @property
    def checkbox(self) -> WidgetList[Checkbox]:
        """Sequence of all ``st.checkbox`` widgets.

        Returns
        -------
        WidgetList of Checkbox
            Sequence of all ``st.checkbox`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.checkbox[0]`` for the first widget or
            ``at.checkbox(key="my_key")`` for a widget with a given key.
        """
        return self._tree.checkbox

    @property
    def code(self) -> ElementList[Code]:
        """Sequence of all ``st.code`` elements.

        Returns
        -------
        ElementList of Code
            Sequence of all ``st.code`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.code[0]`` for the first element. Code is an
            extension of the Element class.
        """
        return self._tree.code

    @property
    def color_picker(self) -> WidgetList[ColorPicker]:
        """Sequence of all ``st.color_picker`` widgets.

        Returns
        -------
        WidgetList of ColorPicker
            Sequence of all ``st.color_picker`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.color_picker[0]`` for the first widget or
            ``at.color_picker(key="my_key")`` for a widget with a given key.
        """
        return self._tree.color_picker

    @property
    def columns(self) -> BlockList[Column]:
        """Sequence of all columns within ``st.columns`` elements.

        Each column within a single ``st.columns`` will be returned as a
        separate Column in the Sequence.

        Returns
        -------
        BlockList of Column
            Individual columns can be accessed by index. For example,
            ``at.columns[0]``. ``st.columns`` has no key. Column is an
            extension of the Block class.
        """
        return self._tree.columns

    @property
    def card(self) -> BlockList[Card]:
        """Sequence of all ``st.card`` blocks.

        Returns
        -------
        BlockList of Card
            Individual cards can be accessed by index or key. For example,
            ``at.card[0]`` or ``at.card(key="revenue")``. ``label``, ``icon``,
            ``caption_text``, ``help_text``, ``border``, ``elevated``,
            ``width``, and ``height`` are available on each card. ``border``
            reports whether the card draws an outline, after resolving the
            ``None`` default. ``caption`` and ``help`` stay the collections of
            ``st.caption`` and ``st.help`` elements inside the card. Card is an
            extension of the Block class.
        """
        return self._tree.card

    @property
    def grid(self) -> BlockList[Grid]:
        """Sequence of all ``st.grid`` blocks.

        Returns
        -------
        BlockList of Grid
            Individual grids can be accessed by index or key. For example,
            ``at.grid[0]`` or ``at.grid(key="cards")``. ``column_count``,
            ``min_column_width``, ``wrap``, ``gap``, ``vertical_alignment``,
            ``border``, ``row_height``, ``width``, ``height``, and ``dense``
            are available on each grid. ``columns`` stays the nested
            ``st.columns`` collection. ``grid.cell()`` is not included.
        """
        return self._tree.grid

    @property
    def ext_grid(self) -> Sequence[ExtGrid]:
        """Sequence of all grids of ``bn.ext.grid``, a Blitnoï extension
        (docs/specs/speci_issue_11101.md).

        Each ExtGrid gives its tiles (``items``, ``item(name)``), their
        ``layout``, and, for a grid the viewer arranges, ``set_layout``,
        which ``.run()`` reports as a drag would.
        """
        return self._tree.ext_grid

    @property
    def container(self) -> BlockList[Block]:
        """Sequence of all ``st.container`` blocks, including horizontal containers.

        The implicit row that ``st.columns`` creates is not included.

        Returns
        -------
        BlockList
            Individual blocks can be accessed by index or key. For example,
            ``at.container[0]`` or ``at.container(key="filters")``.
        """
        return self._tree.container

    @property
    def dataframe(self) -> ElementList[Dataframe]:
        """Sequence of all ``st.dataframe`` and ``st.data_editor`` elements.

        ``st.data_editor`` elements are also available from ``at.data_editor``.

        Returns
        -------
        ElementList of Dataframe
            Sequence of all ``st.dataframe`` and ``st.data_editor`` elements.
            Individual elements can be accessed from an ElementList by index
            (order on the page) or, when the element has a key, by key. For
            example, ``at.dataframe[0]`` for the first element or
            ``at.dataframe(key="editor")`` for an element with a given key.
            Dataframe is an extension of the Element class.
        """
        return self._tree.dataframe

    @property
    def data_editor(self) -> ElementList[Dataframe]:
        """Sequence of all ``st.data_editor`` elements.

        ``at.dataframe`` includes these elements too. A table is included here
        when ``editing_mode`` is not ``"read_only"``.

        - ``.value`` is the table passed to the editor, without cell edits.
        - ``set_value()`` raises ``AppTestError``.
        - A keyed editor's session state value is the edit state
          (``edited_rows``, ``added_rows``, ``deleted_rows``). Assigning
          that state on ``at.session_state`` before ``.run()`` changes the
          table the script receives. ``.value`` stays the input table.
        - The script rejects ``st.session_state`` writes to that key.

        Returns
        -------
        ElementList of Dataframe
            Sequence of all ``st.data_editor`` elements. Individual elements
            can be accessed from an ElementList by index (order on the page)
            or key. For example, ``at.data_editor[0]`` for the first element
            or ``at.data_editor(key="editor")`` for an element with a given
            key.
        """
        return self._tree.data_editor

    @property
    def date_input(self) -> WidgetList[DateInput]:
        """Sequence of all ``st.date_input`` widgets.

        Returns
        -------
        WidgetList of DateInput
            Sequence of all ``st.date_input`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.date_input[0]`` for the first widget or
            ``at.date_input(key="my_key")`` for a widget with a given key.
        """
        return self._tree.date_input

    @property
    def datetime_input(self) -> WidgetList[DateTimeInput]:
        """Sequence of all ``st.datetime_input`` widgets.

        Returns
        -------
        WidgetList of DateTimeInput
            Sequence of all ``st.datetime_input`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.datetime_input[0]`` for the first widget or
            ``at.datetime_input(key="my_key")`` for a widget with a given key.
        """
        return self._tree.datetime_input

    @property
    def divider(self) -> ElementList[Divider]:
        """Sequence of all ``st.divider`` elements.

        Returns
        -------
        ElementList of Divider
            Sequence of all ``st.divider`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.divider[0]`` for the first element. Divider is an
            extension of the Element class.
        """
        return self._tree.divider

    @property
    def echarts_chart(self) -> ElementList[EChartsChart]:
        """Sequence of all ``st.echarts_chart`` elements.

        - ``.spec`` and ``.value`` are the chart option as a dict.
        - ``.datasets`` maps each ``dataset.source`` placeholder name to its
          DataFrame.
        - A keyed ``on_select`` chart's selection is ``at.session_state[key]``.
        - ``set_value()`` raises ``AppTestError``.

        Returns
        -------
        ElementList of EChartsChart
            Sequence of all ``st.echarts_chart`` elements. Individual elements
            can be accessed from an ElementList by index (order on the page)
            or, when the chart has a key, by key. For example,
            ``at.echarts_chart[0]`` for the first element
            or ``at.echarts_chart(key="sales")`` for an element with a given
            key. EChartsChart is an extension of the Element class.
        """
        return self._tree.echarts_chart

    @property
    def download_button(self) -> WidgetList[DownloadButton]:
        """Sequence of all ``st.download_button`` widgets.

        Returns
        -------
        WidgetList of DownloadButton
            Sequence of all ``st.download_button`` widgets. Individual widgets
            can be accessed from a WidgetList by index (order on the page) or
            key. For example, ``at.download_button[0]`` for the first widget or
            ``at.download_button(key="my_key")`` for a widget with a given key.
        """
        return self._tree.download_button

    @property
    def error(self) -> ElementList[Error]:
        """Sequence of all ``st.error`` elements.

        Returns
        -------
        ElementList of Error
            Sequence of all ``st.error`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.error[0]`` for the first element. Error is an
            extension of the Element class.
        """
        return self._tree.error

    @property
    def exception(self) -> ElementList[Exception]:
        """Sequence of all ``st.exception`` elements.

        Returns
        -------
        ElementList of Exception
            Sequence of all ``st.exception`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.exception[0]`` for the first element. Exception is an
            extension of the Element class.
        """
        return self._tree.exception

    @property
    def feedback(self) -> WidgetList[Feedback]:
        """Sequence of all ``st.feedback`` widgets.

        Returns
        -------
        WidgetList of Feedback
            Sequence of all ``st.feedback`` widgets. Individual widgets can be
            accessed from a WidgetList by index (order on the page) or key. For
            example, ``at.feedback[0]`` for the first widget or
            ``at.feedback(key="my_key")`` to access by key.
        """
        return self._tree.feedback

    @property
    def file_uploader(self) -> WidgetList[FileUploader]:
        """Sequence of all ``st.file_uploader`` widgets.

        Returns
        -------
        WidgetList of FileUploader
            Sequence of all ``st.file_uploader`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.file_uploader[0]`` for the first widget or
            ``at.file_uploader(key="my_key")`` for a widget with a given key.
        """
        return self._tree.file_uploader

    @property
    def form(self) -> BlockList[Block]:
        """Sequence of all ``st.form`` blocks.

        Returns
        -------
        BlockList
            Individual forms can be accessed by index or by the form's
            ``key`` (the form ID). For example, ``at.form[0]`` or
            ``at.form(key="name-form")``.
        """
        return self._tree.form

    @property
    def form_submit_button(self) -> WidgetList[Button]:
        """Sequence of all ``st.form_submit_button`` widgets.

        These are also included in ``at.button``. Form widget values are only
        sent to the script when the form's submit button is clicked, for
        example ``at.form_submit_button[0].click().run()``.

        Returns
        -------
        WidgetList of Button
            Sequence of all ``st.form_submit_button`` widgets. Individual
            widgets can be accessed from a WidgetList by index (order on the
            page) or key. For example, ``at.form_submit_button[0]`` for the
            first widget or ``at.form_submit_button(key="save")`` for a
            widget with a given key.
        """
        return self._tree.form_submit_button

    @property
    def expander(self) -> BlockList[Expander]:
        """Sequence of all ``st.expander`` blocks.

        Returns
        -------
        BlockList of Expander
            Individual expanders can be accessed by index or key. For example,
            ``at.expander[0]`` or ``at.expander(key="details")``. Expander is
            an extension of the Block class.
        """
        return self._tree.expander

    @property
    def header(self) -> ElementList[Header]:
        """Sequence of all ``st.header`` elements.

        Returns
        -------
        ElementList of Header
            Sequence of all ``st.header`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.header[0]`` for the first element. Header is an
            extension of the Element class.
        """
        return self._tree.header

    @property
    def help(self) -> ElementList[Help]:
        """Sequence of all ``st.help`` elements.

        Returns
        -------
        ElementList of Help
            Sequence of all ``st.help`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.help[0]`` for the first element. Help is an
            extension of the Element class.
        """
        return self._tree.help

    @property
    def html(self) -> ElementList[Html]:
        """Sequence of all ``st.html`` elements.

        Returns
        -------
        ElementList of Html
            Sequence of all ``st.html`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.html[0]`` for the first element. Html is an
            extension of the Element class.
        """
        return self._tree.html

    @property
    def image(self) -> ElementList[Image]:
        """Sequence of all ``st.image`` elements.

        Returns
        -------
        ElementList of Image
            Sequence of all ``st.image`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.image[0]`` for the first element. Image is an
            extension of the Element class.
        """
        return self._tree.image

    @property
    def info(self) -> ElementList[Info]:
        """Sequence of all ``st.info`` elements.

        Returns
        -------
        ElementList of Info
            Sequence of all ``st.info`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.info[0]`` for the first element. Info is an
            extension of the Element class.
        """
        return self._tree.info

    @property
    def json(self) -> ElementList[Json]:
        """Sequence of all ``st.json`` elements.

        Returns
        -------
        ElementList of Json
            Sequence of all ``st.json`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.json[0]`` for the first element. Json is an
            extension of the Element class.
        """
        return self._tree.json

    @property
    def latex(self) -> ElementList[Latex]:
        """Sequence of all ``st.latex`` elements.

        Returns
        -------
        ElementList of Latex
            Sequence of all ``st.latex`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.latex[0]`` for the first element. Latex is an
            extension of the Element class.
        """
        return self._tree.latex

    @property
    def link_button(self) -> ElementList[LinkButton]:
        """Sequence of all ``st.link_button`` elements.

        Returns
        -------
        ElementList of LinkButton
            Sequence of all ``st.link_button`` elements. Individual elements
            can be accessed from an ElementList by index (order on the page)
            or key. For example, ``at.link_button[0]`` for the first element
            or ``at.link_button(key="docs")`` for an element with a given key.
            LinkButton is an extension of the Element class.
        """
        return self._tree.link_button

    @property
    def markdown(self) -> ElementList[Markdown]:
        """Sequence of all ``st.markdown`` elements.

        Returns
        -------
        ElementList of Markdown
            Sequence of all ``st.markdown`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.markdown[0]`` for the first element. Markdown is an
            extension of the Element class.
        """
        return self._tree.markdown

    @property
    def metric(self) -> ElementList[Metric]:
        """Sequence of all ``st.metric`` elements.

        Returns
        -------
        ElementList of Metric
            Sequence of all ``st.metric`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.metric[0]`` for the first element. Metric is an
            extension of the Element class.
        """
        return self._tree.metric

    @property
    def menu_button(self) -> WidgetList[MenuButton[Any]]:
        """Sequence of all ``st.menu_button`` widgets.

        Returns
        -------
        WidgetList of MenuButton
            Sequence of all ``st.menu_button`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.menu_button[0]`` for the first widget or
            ``at.menu_button(key="my_key")`` for a widget with a given key.
        """
        return self._tree.menu_button

    @property
    def multiselect(self) -> WidgetList[Multiselect[Any]]:
        """Sequence of all ``st.multiselect`` widgets.

        Returns
        -------
        WidgetList of Multiselect
            Sequence of all ``st.multiselect`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.multiselect[0]`` for the first widget or
            ``at.multiselect(key="my_key")`` for a widget with a given key.
        """
        return self._tree.multiselect

    @property
    def number_input(self) -> WidgetList[NumberInput]:
        """Sequence of all ``st.number_input`` widgets.

        Returns
        -------
        WidgetList of NumberInput
            Sequence of all ``st.number_input`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.number_input[0]`` for the first widget or
            ``at.number_input(key="my_key")`` for a widget with a given key.
        """
        return self._tree.number_input

    @property
    def page_link(self) -> ElementList[PageLink]:
        """Sequence of all ``st.page_link`` elements.

        Returns
        -------
        ElementList of PageLink
            Sequence of all ``st.page_link`` elements. Individual elements can
            be accessed from an ElementList by index (order on the page). For
            example, ``at.page_link[0]`` for the first element. PageLink is an
            extension of the Element class.
        """
        return self._tree.page_link

    @property
    def pagination(self) -> WidgetList[Pagination]:
        """Sequence of all ``st.pagination`` widgets.

        Returns
        -------
        WidgetList of Pagination
            Sequence of all ``st.pagination`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.pagination[0]`` for the first widget or
            ``at.pagination(key="my_key")`` for a widget with a given key.
            ``set_value`` and ``select`` choose a page (1-indexed).
        """
        return self._tree.pagination

    @property
    def progress(self) -> ElementList[Progress]:
        """Sequence of all ``st.progress`` elements.

        Returns
        -------
        ElementList of Progress
            Sequence of all ``st.progress`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.progress[0]`` for the first element. Progress is an
            extension of the Element class.
        """
        return self._tree.progress

    @property
    def radio(self) -> WidgetList[Radio[Any]]:
        """Sequence of all ``st.radio`` widgets.

        Returns
        -------
        WidgetList of Radio
            Sequence of all ``st.radio`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.radio[0]`` for the first widget or
            ``at.radio(key="my_key")`` for a widget with a given key.
        """
        return self._tree.radio

    @property
    def select_slider(self) -> WidgetList[SelectSlider[Any]]:
        """Sequence of all ``st.select_slider`` widgets.

        Returns
        -------
        WidgetList of SelectSlider
            Sequence of all ``st.select_slider`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.select_slider[0]`` for the first widget or
            ``at.select_slider(key="my_key")`` for a widget with a given key.
        """
        return self._tree.select_slider

    @property
    def selectbox(self) -> WidgetList[Selectbox[Any]]:
        """Sequence of all ``st.selectbox`` widgets.

        Returns
        -------
        WidgetList of Selectbox
            Sequence of all ``st.selectbox`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.selectbox[0]`` for the first widget or
            ``at.selectbox(key="my_key")`` for a widget with a given key.
        """
        return self._tree.selectbox

    @property
    def slider(self) -> WidgetList[Slider[Any]]:
        """Sequence of all ``st.slider`` widgets.

        Returns
        -------
        WidgetList of Slider
            Sequence of all ``st.slider`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.slider[0]`` for the first widget or
            ``at.slider(key="my_key")`` for a widget with a given key.
        """
        return self._tree.slider

    @property
    def space(self) -> ElementList[Space]:
        """Sequence of all ``st.space`` elements.

        Returns
        -------
        ElementList of Space
            Sequence of all ``st.space`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.space[0]`` for the first element. Space is an
            extension of the Element class.
        """
        return self._tree.space

    @property
    def subheader(self) -> ElementList[Subheader]:
        """Sequence of all ``st.subheader`` elements.

        Returns
        -------
        ElementList of Subheader
            Sequence of all ``st.subheader`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.subheader[0]`` for the first element. Subheader is an
            extension of the Element class.
        """
        return self._tree.subheader

    @property
    def success(self) -> ElementList[Success]:
        """Sequence of all ``st.success`` elements.

        Returns
        -------
        ElementList of Success
            Sequence of all ``st.success`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.success[0]`` for the first element. Success is an
            extension of the Element class.
        """
        return self._tree.success

    @property
    def status(self) -> BlockList[Status]:
        """Sequence of all ``st.status`` blocks.

        Returns
        -------
        BlockList of Status
            Individual status containers can be accessed by index. For
            example, ``at.status[0]``. ``st.status`` has no key. Status is
            an extension of the Block class.
        """
        return self._tree.status

    @property
    def table(self) -> ElementList[Table]:
        """Sequence of all ``st.table`` elements.

        Returns
        -------
        ElementList of Table
            Sequence of all ``st.table`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.table[0]`` for the first element. Table is an
            extension of the Element class.
        """
        return self._tree.table

    @property
    def tabs(self) -> BlockList[Tab]:
        """Sequence of all tabs within ``st.tabs`` elements.

        Each tab within a single ``st.tabs`` will be returned as a separate Tab
        in the Sequence. Additionally, the tab labels are forwarded to each
        Tab element as a property. For example, ``st.tabs("A","B")`` will
        yield two Tab objects, with ``Tab.label`` returning "A" and "B",
        respectively.

        Returns
        -------
        BlockList of Tab
            Individual tab panels can be accessed by index. For example,
            ``at.tabs[0]``. A ``key`` on ``st.tabs`` belongs to the tab
            container, not each panel; look it up with ``get_by_key``. Tab
            is an extension of the Block class.
        """
        return self._tree.tabs

    @property
    def text(self) -> ElementList[Text]:
        """Sequence of all ``st.text`` elements.

        Returns
        -------
        ElementList of Text
            Sequence of all ``st.text`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.text[0]`` for the first element. Text is an
            extension of the Element class.
        """
        return self._tree.text

    @property
    def text_area(self) -> WidgetList[TextArea]:
        """Sequence of all ``st.text_area`` widgets.

        Returns
        -------
        WidgetList of TextArea
            Sequence of all ``st.text_area`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.text_area[0]`` for the first widget or
            ``at.text_area(key="my_key")`` for a widget with a given key.
        """
        return self._tree.text_area

    @property
    def text_input(self) -> WidgetList[TextInput]:
        """Sequence of all ``st.text_input`` widgets.

        Returns
        -------
        WidgetList of TextInput
            Sequence of all ``st.text_input`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.text_input[0]`` for the first widget or
            ``at.text_input(key="my_key")`` for a widget with a given key.
        """
        return self._tree.text_input

    @property
    def time_input(self) -> WidgetList[TimeInput]:
        """Sequence of all ``st.time_input`` widgets.

        Returns
        -------
        WidgetList of TimeInput
            Sequence of all ``st.time_input`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.time_input[0]`` for the first widget or
            ``at.time_input(key="my_key")`` for a widget with a given key.
        """
        return self._tree.time_input

    @property
    def title(self) -> ElementList[Title]:
        """Sequence of all ``st.title`` elements.

        Returns
        -------
        ElementList of Title
            Sequence of all ``st.title`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.title[0]`` for the first element. Title is an
            extension of the Element class.
        """
        return self._tree.title

    @property
    def toast(self) -> ElementList[Toast]:
        """Sequence of all ``st.toast`` elements.

        Returns
        -------
        ElementList of Toast
            Sequence of all ``st.toast`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.toast[0]`` for the first element. Toast is an
            extension of the Element class.
        """
        return self._tree.toast

    @property
    def toggle(self) -> WidgetList[Toggle]:
        """Sequence of all ``st.toggle`` widgets.

        Returns
        -------
        WidgetList of Toggle
            Sequence of all ``st.toggle`` widgets. Individual widgets can
            be accessed from a WidgetList by index (order on the page) or key.
            For example, ``at.toggle[0]`` for the first widget or
            ``at.toggle(key="my_key")`` for a widget with a given key.
        """
        return self._tree.toggle

    @property
    def warning(self) -> ElementList[Warning]:
        """Sequence of all ``st.warning`` elements.

        Returns
        -------
        ElementList of Warning
            Sequence of all ``st.warning`` elements. Individual elements can be
            accessed from an ElementList by index (order on the page). For
            example, ``at.warning[0]`` for the first element. Warning is an
            extension of the Element class.
        """
        return self._tree.warning

    def __len__(self) -> int:
        return len(self._tree)

    def __iter__(self) -> Iterator[Node]:
        yield from self._tree

    def __getitem__(self, idx: int) -> Node:
        return self._tree[idx]

    def get(self, element_type: str) -> Sequence[Node]:
        """Get elements or widgets of the specified type.

        This method returns the collection of all elements or widgets of
        the specified type on the current page. Retrieve a specific element
        by index. Key lookup lives on typed collections
        (``at.slider(key=...)``) or ``get_by_key``.

        Parameters
        ----------
        element_type: str
            An ``AppTest`` collection name such as ``"button"``,
            ``"datetime_input"``, ``"pills"``, ``"form"``, or ``"tabs"``.
            Internal node type names such as ``"date_time_input"`` and
            ``"help_info"`` also work.
            ``"form_submit_button"`` selects submit buttons inside forms.
            ``"data_editor"`` selects dataframes that are not read-only.

        Returns
        -------
        Sequence of Elements
            Sequence of matching nodes, accessed by index. For example,
            ``at.get("text")[0]`` for the first ``st.text`` element. Widgets
            with a key are looked up on the typed collection
            (``at.slider(key="my_key")``) or with ``get_by_key``.
        """
        return self._tree.get(element_type)

    def get_by_key(self, key: str) -> Node:
        """Return the element, widget, or container with the given key.

        Use this method when the key is unique across the app and the element
        type does not matter. To disambiguate a key reused across types, use a
        typed collection such as ``at.text_input(key="x")``.

        Parameters
        ----------
        key : str
            The user-provided ``key`` of the element or container.

        Returns
        -------
        Element or Block
            The matching node.

        Raises
        ------
        KeyError
            If no current node has this key.
        AppTestError
            If more than one current node has this key.
        """
        return self._tree.get_by_key(key)

    def __repr__(self) -> str:
        return repr_(self)
