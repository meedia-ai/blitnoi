# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï in the browser (docs/specs/wasm_spike.md): the native names the
server build of `blitnoi._blitnoi` has and the browser build leaves out,
written in Python on the module itself, once, as the package is imported.

The browser has one session, one page, one run at a time, on one thread:
what the server does with threads, queues and a WebSocket comes down to the
session's reducer (`BrowserProtocol`), which takes each delta and
`ForwardMsg` of a run and sends the page its session frames.
`blitnoi._browser` drives the runs and gives that reducer.

On the host, `BLITNOI_BROWSER=1` in the environment installs the same names
over the server's, which runs the driver and its tests without Pyodide.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar, cast

from blitnoi import _blitnoi
from blitnoi.errors import StreamlitAPIException
from blitnoi.proto.AppPage_pb2 import AppPage
from blitnoi.proto.AuthRedirect_pb2 import AuthRedirect
from blitnoi.proto.AutoRerun_pb2 import AutoRerun, StopAutoRerun
from blitnoi.proto.Delta_pb2 import Delta as DeltaProto
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg
from blitnoi.proto.Logo_pb2 import Logo
from blitnoi.proto.Navigation_pb2 import Navigation
from blitnoi.proto.PageConfig_pb2 import PageConfig
from blitnoi.proto.PageInfo_pb2 import PageInfo
from blitnoi.proto.PageNotFound_pb2 import PageNotFound

Send = Callable[[bytes], None]
# What goes on `blitnoi._blitnoi`, by name.
_natives: dict[str, Any] = {}


_Native = TypeVar("_Native", bound=Callable[..., Any])


def native(value: _Native) -> _Native:
    _natives[value.__name__] = value  # ty: ignore[missing-attribute]
    return value


@native
class StopScript(Exception):  # noqa: N818 (the server's name)
    """Raised where the server stops a script: never in the browser, whose
    one run cannot be overtaken, but the package catches it."""


@native
class RunHandle:
    """Sends deltas for the run a script started, from any thread: here,
    from the one thread."""

    def enqueue(
        self,
        delta: Any,
        delta_path: list[int],
        fragment_id: str = "",
        agent_props: str | None = None,
    ) -> bool:
        run = _current
        if run is None:
            return False
        run.deliver(delta, delta_path, fragment_id, None)
        return True


@dataclass
class RerunRequest:
    """What `st.rerun()` and `st.switch_page()` ask for."""

    fragment_ids: list[str]
    fragment_scoped: bool
    page_script_hash: str | None
    replay_trigger_states: list[tuple[Any, ...]] | None


@dataclass
class Run:
    """The server's `ScriptRun`: what one run of the script keeps."""

    send: Send
    session_id: str
    main_script_hash: str
    # The widget values the browser sent, as `(id, kind, value)` tuples.
    widget_states: list[tuple[Any, ...]] | None
    active_script_hash: str = ""
    pages: list[AppPage] | None = None
    current_page_script_hash: str = ""
    compile_error: Any = None
    rerun: RerunRequest | None = None
    # The built-in texts waiting for a message to carry them.
    texts: str | None = None
    user_info: str | None = None
    messages: int = field(default=0)
    # The session's reducer, which takes the run's deltas, and what sends
    # the page the frames it made of them.
    protocol: Any = None
    flush: Callable[[], None] | None = None

    def __post_init__(self) -> None:
        if not self.active_script_hash:
            self.active_script_hash = self.main_script_hash

    def send_message(self, message: ForwardMsg) -> None:
        if self.texts is not None:
            message.blitnoi_texts = self.texts
            self.texts = None
        self.messages += 1
        self.send(message.SerializeToString())

    def deliver(
        self,
        delta: Any,
        delta_path: list[int],
        fragment_id: str,
        page_script_hash: str | None,
    ) -> None:
        """Sends `delta`, an element or block the native commands built, at
        `delta_path` of the page."""
        self.protocol.delta(
            delta,
            delta_path,
            fragment_id,
            self.active_script_hash if page_script_hash is None else page_script_hash,
            self.texts,
            int(time.monotonic() * 1000),
        )
        self.texts = None
        self.messages += 1
        if self.flush is not None:
            self.flush()


_current: Run | None = None
_session_id: str | None = None
_media_cache_policy = "private"
# The client options and the theme browsers get with each run, as the
# fields of the `Config` and `CustomThemeConfig` messages, as JSON.
client_config_json: str | None = None
custom_theme_json: str | None = None
# The media files the page shows, by ID: `(data, mimetype, download_name)`.
media: dict[str, tuple[bytes, str, str | None]] = {}
# What gets each media file as it is registered, with its URL: the page's
# worker, which puts it where the Service Worker serves it.
media_sink: Callable[[str, bytes, str, str | None], None] | None = None
media_reset_sink: Callable[[], None] | None = None
media_remove_sink: Callable[[str], None] | None = None
_media_max_bytes = 67108864
_media_bytes = 0
# The media file each place of the page shows, as the server's `refs`: what
# a run does not show again goes once the run ends.
media_refs: dict[str, str] = {}
# Downloads made on request, which no place shows: kept through one more
# cleanup, as the server's grace period, so a click that just made one can
# still fetch it.
_media_grace: set[str] = set()
_media_marked: set[str] = set()
# Deferred references charged 4096 bytes each, released when they go.
_reference_charges: set[str] = set()


def _media_charge(data: bytes, mimetype: str, download_name: str | None) -> int:
    # Bound tiny registrations and allow for encoded serving metadata too.
    return max(
        4096,
        len(data) + len(mimetype.encode()) + 4 * len((download_name or "").encode()),
    )


def _admit_media(charge: int) -> None:
    if _media_bytes + charge > _media_max_bytes:
        raise StreamlitAPIException("local_media_budget_exhausted")


def _clear_media() -> None:
    global _media_bytes  # noqa: PLW0603
    if media_reset_sink is not None:
        media_reset_sink()
    media.clear()
    referenced.clear()
    media_refs.clear()
    _media_grace.clear()
    _media_marked.clear()
    _reference_charges.clear()
    _media_bytes = 0


def _refer_media(file_id: str, coordinates: str) -> None:
    media_refs[coordinates] = file_id
    _media_grace.discard(file_id)
    _media_marked.discard(file_id)


def _media_url(file_id: str, mimetype: str) -> str:
    from blitnoi._media import _extension_for_mimetype  # noqa: PLC0415

    return media_file_url(file_id, _extension_for_mimetype(mimetype))


def clear_media_refs() -> None:
    """Forgets which files the page shows, at the start of a whole run: the
    run refers again to those it still shows."""
    media_refs.clear()


def remove_orphaned_media() -> None:
    """Drops the media files no place of the page shows any more, from both
    stores, and releases their charge; a download made on request survives
    one cleanup, as on the server."""
    global _media_bytes  # noqa: PLW0603
    shown = set(media_refs.values())
    for file_id in list(media):
        if file_id in shown:
            continue
        if file_id in _media_grace:
            _media_grace.discard(file_id)
            _media_marked.add(file_id)
            continue
        _media_marked.discard(file_id)
        data, mimetype, download_name = media.pop(file_id)
        _media_bytes -= _media_charge(data, mimetype, download_name)
        if media_remove_sink is not None:
            media_remove_sink(_media_url(file_id, mimetype))
    for file_id in list(referenced):
        if file_id not in shown and file_id not in media:
            referenced.discard(file_id)
            if file_id in _reference_charges:
                _reference_charges.discard(file_id)
                _media_bytes -= 4096


def _keep_media(
    file_id: str, data: bytes, mimetype: str, download_name: str | None
) -> None:
    global _media_bytes  # noqa: PLW0603
    if file_id in media:
        return
    charge = _media_charge(data, mimetype, download_name)
    _admit_media(charge)
    if media_sink is not None:
        media_sink(_media_url(file_id, mimetype), data, mimetype, download_name)
    # A failed cross-language publication must not retain the Python body or
    # consume quota. The receiving worker independently checks its own budget.
    media[file_id] = (data, mimetype, download_name)
    _media_bytes += charge


# The files the browser uploaded, by ID: `(name, mimetype, data)`.
uploads: dict[str, tuple[str, str, bytes]] = {}
# The downloads made on click, referenced by their buttons before they
# have a file (`add_media_reference`), which `prune_deferred` keeps.
referenced: set[str] = set()


def begin_run(run: Run) -> None:
    global _current  # noqa: PLW0603
    _current = run


def end_run() -> Run:
    global _current  # noqa: PLW0603
    run = _current
    assert run is not None  # noqa: S101 (begin_run made it)
    _current = None
    return run


def set_session(
    session_id: str | None,
    *,
    media_cache_policy: str = "private",
    media_max_bytes: int = 67108864,
) -> None:
    global _session_id, _media_cache_policy, _media_max_bytes  # noqa: PLW0603
    _clear_media()
    _media_max_bytes = media_max_bytes
    _session_id = session_id
    _media_cache_policy = media_cache_policy


def _run() -> Run | None:
    return _current


def _send(kind: str, message: Any) -> None:
    run = _current
    if run is None:
        return
    envelope = ForwardMsg()
    getattr(envelope, kind).CopyFrom(message)
    run.send_message(envelope)


def _not_in_browser(what: str) -> StreamlitAPIException:
    return StreamlitAPIException(
        f"{what} needs a server: an app in the browser has none.",
        error_id="browser-no-server",
    )


# --- The runner.


@native
def enqueue(
    delta: Any,
    delta_path: list[int],
    fragment_id: str = "",
    page_script_hash: str | None = None,
    agent_props: str | None = None,
) -> None:
    run = _current
    if run is not None:
        run.deliver(delta, delta_path, fragment_id, page_script_hash)


@native
def yield_point() -> None:
    """Nothing overtakes the one run."""


@native
def callbacks_running(running: bool) -> None:
    """Nothing overtakes the one run."""


@native
def current_run_handle() -> RunHandle | None:
    return RunHandle() if _current is not None else None


@native
def attach_run(handle: RunHandle | None = None) -> None:
    """Workers of parallel fragments attach to the run: one thread here."""


@native
def set_async_interrupt(callback: Any = None) -> None:
    """Nothing wakes an awaiting run from outside."""


@native
def request_rerun(
    fragment_ids: list[str] | None = None,
    fragment_scoped: bool = False,
    page_script_hash: str | None = None,
    replay_triggers: bool = False,
) -> None:
    run = _current
    if run is None:
        return
    replay = None
    if replay_triggers and run.widget_states:
        replay = [state for state in run.widget_states if _is_event(state)] or None
    run.rerun = RerunRequest(
        list(fragment_ids or []), fragment_scoped, page_script_hash, replay
    )


def _is_event(state: tuple[Any, ...]) -> bool:
    """Whether a widget value is an event holding something, as the server's
    `is_event`: a click, a message, a submitted text or JSON."""
    _, kind, value = state
    if kind == "trigger_value":
        return bool(value)
    if kind == "chat_input_value":
        return cast("bool", value != (None, None, None))
    if kind == "string_trigger_value":
        return value is not None
    if kind == "json_trigger_value":
        return bool(value)
    return False


@native
def set_active_script_hash(page_script_hash: str) -> None:
    run = _current
    if run is not None:
        run.active_script_hash = page_script_hash


@native
def set_session_pages(pages: list[tuple[str, str, str, str]]) -> None:
    run = _current
    if run is None:
        return
    run.pages = [
        AppPage(
            page_script_hash=page_script_hash,
            page_name=page_name,
            url_pathname=url_pathname,
            icon=icon,
        )
        for page_script_hash, page_name, url_pathname, icon in pages
    ]


@native
def set_current_page(page_script_hash: str) -> None:
    run = _current
    if run is not None:
        run.current_page_script_hash = page_script_hash


@native
def navigation(
    *,
    sections: list[str],
    app_pages: list[tuple[Any, ...]],
    position: int,
    page_script_hash: str,
    expanded: bool,
    visible_items: int | None,
) -> None:
    message = Navigation(
        sections=sections,
        position=position,
        page_script_hash=page_script_hash,
        expanded=expanded,
    )
    if visible_items is not None:
        message.visible_items = visible_items
    for (
        page_script_hash_,
        page_name,
        icon,
        is_default,
        section_header,
        url_pathname,
        is_hidden,
        external_url,
        help_,
    ) in app_pages:
        message.app_pages.add(
            page_script_hash=page_script_hash_,
            page_name=page_name,
            icon=icon,
            is_default=is_default,
            section_header=section_header,
            url_pathname=url_pathname,
            is_hidden=is_hidden,
            external_url=external_url,
            help=help_,
        )
    _send("navigation", message)


@native
def page_not_found(page_name: str) -> None:
    _send("page_not_found", PageNotFound(page_name=page_name))


@native
def page_config_changed(
    title: str,
    favicon: str,
    layout: int,
    initial_sidebar_state: int,
    sidebar_width: int | None,
    menu_items: tuple[Any, ...] | None,
    run_every: float | None = None,
) -> None:
    message = PageConfig(
        title=title,
        favicon=favicon,
        layout=layout,
        initial_sidebar_state=initial_sidebar_state,
    )
    if menu_items is not None:
        (
            message.menu_items.get_help_url,
            message.menu_items.hide_get_help,
            message.menu_items.report_a_bug_url,
            message.menu_items.hide_report_a_bug,
            message.menu_items.about_section_md,
            message.menu_items.clear_about_md,
        ) = menu_items
    if sidebar_width is not None:
        message.initial_sidebar_width.pixel_width = sidebar_width
    if run_every is not None:
        message.run_every = run_every
    _send("page_config_changed", message)


@native
def page_info_changed(query_string: str) -> None:
    _send("page_info_changed", PageInfo(query_string=query_string))


@native
def logo(
    *,
    image: str,
    image_type: int,
    link: str,
    icon_image: str,
    icon_image_type: int,
    size: str,
    size_px: int = 0,
    icon_size: str = "",
    icon_size_px: int = 0,
) -> None:
    _send(
        "logo",
        Logo(
            image=image,
            link=link,
            icon_image=icon_image,
            size=size,
            image_type=image_type,
            icon_image_type=icon_image_type,
            size_px=size_px,
            icon_size=icon_size,
            icon_size_px=icon_size_px,
        ),
    )


@native
def auto_rerun(interval: float, fragment_id: str) -> None:
    _send("auto_rerun", AutoRerun(interval=interval, fragment_id=fragment_id))


@native
def stop_auto_rerun(fragment_ids: list[str]) -> None:
    _send("stop_auto_rerun", StopAutoRerun(fragment_ids=fragment_ids))


@native
def auth_redirect(url: str) -> None:
    _send("auth_redirect", AuthRedirect(url=url))


@native
def clear_user_info() -> None:
    run = _current
    if run is not None:
        run.user_info = None


@native
def set_builtin_texts(texts: str) -> None:
    run = _current
    if run is not None:
        run.texts = texts


@native
def script_compile_error(exception: Any) -> None:
    _, (encoded,) = exception.__reduce__()
    delta = DeltaProto()
    delta.ParseFromString(encoded)
    if delta.new_element.WhichOneof("type") != "exception":
        raise ValueError("expected an exception element")
    run = _current
    if run is not None:
        run.compile_error = delta.new_element.exception


@native
def has_session() -> bool:
    return _session_id is not None


@native
def session_of_caller() -> str | None:
    return _session_id


@native
def page_of_session() -> None:
    return None


@native
def request_session_eviction(session_id: str) -> bool:
    return False


@native
def keep_pages(enabled: bool) -> None:
    """In-app snapshots keep each session's page: not in the browser."""


# --- Observability (docs/specs/speci_issue_9159.md): no server to measure.


@native
def set_tracing(tracing: bool) -> None:
    """Runs have no scheduler to tell their times in the browser."""


@native
def set_run_outcome(outcome: str, page: str) -> None:
    """No metrics count the runs in the browser."""
    return


@native
def enable_app_metrics() -> None:
    """No endpoint serves metrics in the browser."""


@native
def set_json_logs(json: bool) -> None:
    """The browser's console takes Python's records as they are."""


# --- The server.


@native
def run(*args: Any, **kwargs: Any) -> None:
    raise _not_in_browser("blitnoi run")


@native
def start(*args: Any, **kwargs: Any) -> None:
    raise _not_in_browser("st.App")


@native
def set_client_config(config: str) -> None:
    global client_config_json  # noqa: PLW0603
    client_config_json = config


@native
def set_custom_theme(theme: str | None = None) -> None:
    global custom_theme_json  # noqa: PLW0603
    custom_theme_json = theme


@native
def notify_source_changed(page_script_hashes: list[str] | None = None) -> None:
    """No files change under a page in the browser."""


@native
def rerun_sessions(*args: Any, **kwargs: Any) -> None:
    """The other sessions of a server: there is one here, and it runs."""


@native
def rerun_all_sessions(*args: Any, **kwargs: Any) -> None:
    """As `rerun_sessions`."""


# --- Media files and uploads.


@native
def media_file_url(file_id: str, extension: str) -> str:
    scope = f"public-{_session_id}" if _media_cache_policy == "public" else _session_id
    return f"/media/{scope}/{file_id}{extension}"


@native
@dataclass(frozen=True)
class CachedMedia:
    data: bytes
    mimetype: str
    download_name: str | None = None

    def register(self, coordinates: str) -> str | None:
        if _current is None:
            return None
        file_id = _blitnoi.media_content_id(
            self.data, self.mimetype, self.download_name
        )
        _keep_media(file_id, self.data, self.mimetype, self.download_name)
        _refer_media(file_id, coordinates)
        return file_id

    def __reduce__(self) -> tuple[Any, tuple[bytes, str, str | None]]:
        return _blitnoi.CachedMedia, (self.data, self.mimetype, self.download_name)


@native
def retain_media_file(file_id: str) -> CachedMedia | None:
    entry = media.get(file_id)
    return None if entry is None else CachedMedia(*entry)


@native
def add_media_file(
    file_id: str,
    data: bytes,
    mimetype: str,
    coordinates: str,
    download_name: str | None = None,
) -> str | None:
    if _current is None:
        return None
    data = bytes(data)
    # The server's full identity of the content, whatever ID the caller had.
    file_id = _blitnoi.media_content_id(data, mimetype, download_name)
    _keep_media(file_id, data, mimetype, download_name)
    _refer_media(file_id, coordinates)
    return file_id


@native
def add_media_reference(file_id: str, coordinates: str) -> bool:
    global _media_bytes  # noqa: PLW0603
    if _current is None:
        return False
    if file_id not in referenced and file_id not in media:
        _admit_media(4096)
        _media_bytes += 4096
        _reference_charges.add(file_id)
    referenced.add(file_id)
    _refer_media(file_id, coordinates)
    return True


@native
def add_unreferenced_media_file(
    file_id: str, data: bytes, mimetype: str, download_name: str | None = None
) -> str:
    data = bytes(data)
    file_id = _blitnoi.media_content_id(data, mimetype, download_name)
    _keep_media(file_id, data, mimetype, download_name)
    if file_id not in media_refs.values():
        _media_grace.add(file_id)
    return file_id


@native
def add_media_path(
    file_id: str,
    path: str,
    mimetype: str,
    coordinates: str,
    download_name: str | None = None,
) -> str | None:
    if _current is None:
        return None
    return add_media_file(
        file_id, _read_media_path(path), mimetype, coordinates, download_name
    )


def _read_media_path(path: str) -> bytes:
    with open(path, "rb") as file:  # noqa: PTH123 (an app's path: open("") fails as Streamlit's does; Path("") is the current directory)
        data = file.read(_media_max_bytes + 1)
    if len(data) > _media_max_bytes:
        raise StreamlitAPIException("local_media_budget_exhausted")
    return data


@native
def add_unreferenced_media_path(
    file_id: str, path: str, mimetype: str, download_name: str | None = None
) -> str:
    return add_unreferenced_media_file(
        file_id, _read_media_path(path), mimetype, download_name
    )


@native
def add_media_object(*args: Any, **kwargs: Any) -> str | None:
    return None


@native
def add_unreferenced_media_object(*args: Any, **kwargs: Any) -> str:
    raise _not_in_browser("a download from object storage")


@native
def media_file_shown(file_id: str) -> bool:
    return file_id in media_refs.values() or file_id in _media_grace


@native
def media_file(file_id: str) -> tuple[bytes, str] | None:
    entry = media.get(file_id)
    return None if entry is None else (entry[0], entry[1])


@native
def add_uploaded_file(
    session_id: str, file_id: str, name: str, mimetype: str, data: bytes
) -> None:
    uploads[file_id] = (name, mimetype, bytes(data))


@native
def uploaded_files_of_session(file_ids: list[str]) -> list[tuple[str, str, str, bytes]]:
    return [(file_id, *uploads[file_id]) for file_id in file_ids if file_id in uploads]


@native
def remove_uploaded_files(file_ids: list[str]) -> None:
    for file_id in file_ids:
        uploads.pop(file_id, None)


@native
def uploaded_files_info(*args: Any, **kwargs: Any) -> list[Any]:
    return []


@native
def place_uploaded_file(*args: Any, **kwargs: Any) -> None:
    return None


@native
def store_uploaded_file(*args: Any, **kwargs: Any) -> None:
    return None


@native
def configure_uploads(*args: Any, **kwargs: Any) -> None:
    """Uploads stay in memory."""


@native
def configure_upload_limits(*args: Any, **kwargs: Any) -> None:
    """As `configure_uploads`."""


@native
def spool_uploads_of_session() -> None:
    """As `configure_uploads`."""


@native
def upload_directory() -> None:
    return None


@native
def remove_upload_directory() -> None:
    """As `configure_uploads`."""


# --- Browser storage, from the server's side: the page has its own.


@native
def client_storage_configure(prefix: str, preload: bool) -> None:
    """The page reads and writes its storage itself."""


@native
def client_storage_mark_used() -> None:
    """As `client_storage_configure`."""


@native
def client_storage_send(session_id: str, batch: str, operations: int) -> None:
    """As `client_storage_configure`."""


@native
def client_storage_take_reports(session_id: str) -> list[str]:
    return []


@native
def client_storage_grant(session_id: str, set_cookie: str) -> str:
    return ""


@native
def client_storage_report(session_id: str, report: str) -> None:
    """As `client_storage_configure`."""


# --- Sign-in, stores and caches, which need a server.


def _needs_server(what: str) -> Callable[..., Any]:
    def call(*args: Any, **kwargs: Any) -> Any:
        raise _not_in_browser(what)

    return call


class _NeedsServer:
    what = "this"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise _not_in_browser(self.what)


@native
class StorageClient(_NeedsServer):
    what = "bn.ext.storage"


@native
class StorageWriter(_NeedsServer):
    what = "bn.ext.storage"


@native
class RedisCacheStore(_NeedsServer):
    what = "the shared cache"


@native
class ObjectCacheStore(_NeedsServer):
    what = "the shared cache"


@native
class RedisStateStore(_NeedsServer):
    what = "bn.ext.server_state"


@native
class RedisStateSubscription(_NeedsServer):
    what = "bn.ext.server_state"


@native
class TestSession(_NeedsServer):
    what = "AppTest"


@native
def set_storage_timeout(seconds: float) -> None:
    """No store to time out."""


@native
def auth_set_max_hashes(max: int) -> None:  # noqa: A002 (the server's name)
    """No passwords are hashed in the browser."""


@native
def auth_hash_waiting() -> int:
    return 0


@native
def auth_viewer_sessions() -> list[tuple[str, str]]:
    return []


@native
def auth_set_viewer(session_id: str, user_info: str) -> bool:
    return False


@native
def auth_close_session(session_id: str, url: str) -> bool:
    return False


@native
def auth_forget_identities() -> None:
    """No identities are kept."""


_SERVER_ONLY = {
    "auth_hash_password": "password sign-in",
    "auth_verify_password": "password sign-in",
    "ldap_authenticate": "directory sign-in",
    "ldap_lookup": "directory sign-in",
    "ldap_probe": "directory sign-in",
}


def install() -> None:
    """Writes these names on `blitnoi._blitnoi`, for those it lacks; with
    `BLITNOI_BROWSER` on the host, over the server's."""
    import os  # noqa: PLC0415

    force = bool(os.environ.get("BLITNOI_BROWSER"))
    names = dict(_natives)
    for name, what in _SERVER_ONLY.items():
        names[name] = _needs_server(what)
    for name, value in names.items():
        if force or not hasattr(_blitnoi, name):
            setattr(_blitnoi, name, value)
