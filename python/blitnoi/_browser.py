# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï in the browser (docs/specs/wasm_spike.md): the session of the page,
which drives the script's runs as the server's session does, on the one
thread. The runs build ForwardMsg and read BackMsg as the server's do; the
shared Rust reducer (`BrowserProtocol`) turns them into the session
protocol's bounded frames over the local transport.

    session = start("/app/app.py", send)   # `send` takes a session frame
    session.handle(frame_bytes)            # a session frame the page sent

`_browser_assets/shim.js` connects the frontend to the worker holding Pyodide,
and `_browser_assets/worker.js` calls this module.
"""

from __future__ import annotations

import hashlib
import platform
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from google.protobuf import json_format

from blitnoi import _blitnoi, _config, _runner, runtime
from blitnoi import _browser_native as native
from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.Common_pb2 import FileURLsResponse
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg, RunIdentity
from blitnoi.proto.NewSession_pb2 import Config, CustomThemeConfig, NewSession

STREAMLIT_VERSION = "1.66.0"
UPLOAD_ENDPOINT = "/_stcore/upload_file"
_FINISHED_SUCCESSFULLY = ForwardMsg.FINISHED_SUCCESSFULLY
_FINISHED_EARLY_FOR_RERUN = ForwardMsg.FINISHED_EARLY_FOR_RERUN
_FINISHED_FRAGMENT_RUN_SUCCESSFULLY = ForwardMsg.FINISHED_FRAGMENT_RUN_SUCCESSFULLY
_FINISHED_WITH_COMPILE_ERROR = ForwardMsg.FINISHED_WITH_COMPILE_ERROR


def _calc_hash(text: str) -> str:
    """Streamlit's `calc_md5` of a script path, as widget IDs include it."""
    return hashlib.blake2b(text.encode(), digest_size=16).hexdigest()


class RunRequest:
    """A run the page or the script asked for, as the server's `RerunRequest`."""

    def __init__(
        self,
        *,
        widget_states: list[tuple[Any, ...]] | None,
        query_string: str | None,
        page_script_hash: str,
        page_name: str,
        fragment_ids: list[str],
        from_browser: bool,
        context_info: tuple[Any, ...] | None,
        replay_trigger_states: list[tuple[Any, ...]] | None = None,
    ) -> None:
        self.widget_states = widget_states
        self.query_string = query_string
        self.page_script_hash = page_script_hash
        self.page_name = page_name
        self.fragment_ids = fragment_ids
        self.from_browser = from_browser
        self.context_info = context_info
        self.replay_trigger_states = replay_trigger_states


class Session:
    """The one session of the page."""

    def __init__(
        self,
        script_path: str,
        send: Callable[[bytes], None],
        *,
        media_cache_policy: str = "private",
        media_max_bytes: int = 67108864,
    ) -> None:
        self.id = uuid.uuid4().hex
        self.script_path = script_path
        self.name = Path(script_path).stem
        self.main_script_hash = _calc_hash(script_path)
        self.protocol = _blitnoi.BrowserProtocol(self.id)
        self._post = send
        self.send = self._record
        self.run_on_save = False
        self.running = False
        self.pages: list[Any] | None = None
        self.current_page_script_hash = self.main_script_hash
        native.set_session(
            self.id,
            media_cache_policy=media_cache_policy,
            media_max_bytes=media_max_bytes,
        )

    # --- Messages from the page.

    def handle(self, data: bytes) -> bool:
        """Receive a frame; report executed work that may need filesystem sync."""
        self.protocol.receive(bytes(data), self._now())
        self._drain()
        executed = False
        while (request := self.protocol.next_request(self._now())) is not None:
            executed = True
            try:
                self._handle_back(request)
            except BaseException:
                self.protocol.finish_request(False, self._now())
                self._drain()
                raise
            self.protocol.finish_request(True, self._now())
            self._drain()
        self._drain()
        return executed

    @staticmethod
    def _now() -> int:
        return int(time.monotonic() * 1000)

    def _record(self, data: bytes) -> None:
        """A ForwardMsg of the runs, which the reducer turns into frames."""
        self.protocol.ingest(data, self._now())
        self._drain()

    def _drain(self) -> None:
        while (frame := self.protocol.next_frame()) is not None:
            self._post(frame)

    def _handle_back(self, data: bytes) -> None:
        """A `BackMsg` the page sent."""
        message = BackMsg()
        message.ParseFromString(bytes(data))
        kind = message.WhichOneof("type")
        if kind == "rerun_script":
            self._rerun_from_page(message.rerun_script)
        elif kind == "app_heartbeat":
            self._send(ForwardMsg(heartbeat_ack=True))
        elif kind == "set_run_on_save":
            self.run_on_save = message.set_run_on_save
            self._send_status()
        elif kind == "backend_operation_request":
            self._backend_operation(message.backend_operation_request)
        elif kind == "file_urls_request":
            request = message.file_urls_request
            response = FileURLsResponse(response_id=request.request_id)
            for _ in request.file_names:
                file_id = uuid.uuid4().hex
                url = f"{UPLOAD_ENDPOINT}/{self.id}/{file_id}"
                response.file_urls.add(file_id=file_id, upload_url=url, delete_url=url)
            self._send(ForwardMsg(file_urls_response=response))
        # stop_script: the one run has ended by the time a message is read.

    def upload(self, file_id: str, name: str, mimetype: str, data: bytes) -> None:
        """A file the page uploaded, which its uploader's next value names."""
        native.add_uploaded_file(self.id, file_id, name, mimetype, bytes(data))

    def remove_upload(self, file_id: str) -> None:
        """A file the page's uploader dropped."""
        native.remove_uploaded_files([file_id])

    def _backend_operation(self, request: Any) -> None:
        """A download made when its button was clicked, as the server's
        `make_deferred_file`: the file's URL, or why there is none."""
        from blitnoi.proto.ForwardMsg_pb2 import (
            BackendOperationResponse,  # noqa: PLC0415
        )

        response = BackendOperationResponse(request_id=request.request_id)
        kind = request.WhichOneof("payload")
        if kind == "dataframe_chunk":
            self._dataframe_chunk(request.dataframe_chunk, response)
        elif kind != "deferred_file":
            response.error_msg = "This operation needs a server."
        else:
            from blitnoi import _media  # noqa: PLC0415

            try:
                response.deferred_file.url = _media.execute_deferred(
                    request.deferred_file.file_id
                )
            except Exception as error:  # noqa: BLE001
                response.error_msg = str(error)
        self._send(ForwardMsg(backend_operation_response=response))

    def _dataframe_chunk(self, chunk: Any, response: Any) -> None:
        """Rows of a lazy dataframe, as the server's resolver serves them: a
        versioned source is verified before and after, with the server's
        bounds; an unversioned one is read as its author serves it."""
        from blitnoi import _lazy_dataframe as lazy  # noqa: PLC0415
        from blitnoi.proto.Dataframe_pb2 import SortState  # noqa: PLC0415

        sort = None
        if chunk.HasField("sort"):
            sort = (
                chunk.sort.column,
                chunk.sort.direction == SortState.SortDirection.DESCENDING,
            )
        try:
            entry = lazy.source_manager._entry(chunk.source_id)
            load = (
                lazy.load_chunk
                if entry is not None and entry.revision is None
                else lazy.load_revision_chunk
            )
            data, offset = load(
                self.id, chunk.source_id, chunk.offset, chunk.limit, sort
            )
        except lazy.DataframeSourceError as error:
            response.error_msg = str(error)
            return
        response.dataframe_chunk.source_id = chunk.source_id
        response.dataframe_chunk.offset = offset
        response.dataframe_chunk.end_of_stream = False
        response.dataframe_chunk.arrow_data.data = data

    def media(self, file_id: str) -> tuple[bytes, str] | None:
        """A media file the page asks for, as `(data, mimetype)`."""
        return native.media_file(file_id)

    # --- Runs.

    def _rerun_from_page(self, state: Any) -> None:
        context = state.context_info
        # What the page did not send is None, as on Streamlit 1.67.
        context_info = tuple(
            getattr(context, name) if context.HasField(name) else None
            for name in (
                "timezone",
                "timezone_offset",
                "locale",
                "url",
                "is_embedded",
                "color_scheme",
            )
        )
        fragment_ids = [state.fragment_id] if state.fragment_id else []
        request = RunRequest(
            widget_states=[_widget_tuple(w) for w in state.widget_states.widgets],
            query_string=state.query_string,
            page_script_hash=state.page_script_hash,
            page_name=state.page_name,
            fragment_ids=fragment_ids,
            from_browser=bool(fragment_ids),
            context_info=context_info,
        )
        self._run_until_settled(request)

    def _run_until_settled(self, request: RunRequest | None) -> None:
        """Runs, and runs again while the script asks for it."""
        while request is not None:
            request = self._run(request)

    def _run(self, request: RunRequest) -> RunRequest | None:
        fragment_ids = request.fragment_ids
        if fragment_ids:
            planned = _runner.plan_fragment_run(
                self.id, fragment_ids, request.from_browser
            )
            if planned is None:
                return None
            fragment_ids = planned
        page_script_hash = request.page_script_hash or self.main_script_hash
        self.current_page_script_hash = page_script_hash
        # The run's identity travels in the metadata of its start and of its
        # finish, as Streamlit 1.67 sends it.
        identity = RunIdentity(
            script_run_id=str(uuid.uuid4()), fragment_ids=fragment_ids or []
        )
        started = ForwardMsg(
            new_session=self._new_session(page_script_hash, request.page_name)
        )
        started.metadata.run.CopyFrom(identity)
        self._send(started)
        if not self.running:
            self.running = True
            self._send_status()

        run = native.Run(
            send=self.send,
            session_id=self.id,
            main_script_hash=self.main_script_hash,
            widget_states=request.widget_states,
            active_script_hash=page_script_hash,
            current_page_script_hash=page_script_hash,
            protocol=self.protocol,
            flush=self._drain,
        )
        # As the server's runner: a whole run refers again to the media it
        # shows, and what it did not show again goes once it ends.
        if not fragment_ids:
            native.clear_media_refs()
        native.begin_run(run)
        try:
            error: BaseException | None = None
            try:
                _runner.run_script(
                    self.script_path,
                    self.id,
                    self.main_script_hash,
                    request.widget_states,
                    fragment_ids or None,
                    request.query_string,
                    # As the server: the hash the page asked for, if any, else
                    # its name, which st.navigation resolves.
                    request.page_script_hash,
                    request.page_name,
                    [],
                    None,
                    request.context_info,
                    None,
                    replay_trigger_states=request.replay_trigger_states,
                )
            except Exception as exception:  # noqa: BLE001
                error = exception
            except BaseException as exception:
                # A panic of a native package (`pyo3_runtime.PanicException`)
                # is not an Exception: the page gets it as the server's
                # dialog, and the session goes on.
                if isinstance(exception, KeyboardInterrupt | SystemExit):
                    raise
                # Declared BaseException | None above.
                # pylint: disable-next=redefined-variable-type
                error = exception
        finally:
            run = native.end_run()
            native.remove_orphaned_media()
        if run.pages is not None:
            self.pages = run.pages
        if run.current_page_script_hash:
            self.current_page_script_hash = run.current_page_script_hash

        compile_error = run.compile_error
        if compile_error is None and error is not None:
            from blitnoi.proto.Exception_pb2 import (
                Exception as ExceptionProto,  # noqa: PLC0415
            )

            compile_error = ExceptionProto(
                type="ScriptRunnerError",
                message=str(error),
                is_streamlit_exception=True,
            )
        if compile_error is not None:
            finished = ForwardMsg(script_finished=_FINISHED_WITH_COMPILE_ERROR)
            finished.metadata.run.CopyFrom(identity)
            self._send(finished)
            event = ForwardMsg()
            event.session_event.script_compilation_exception.CopyFrom(compile_error)
            self._send(event)
            self.running = False
            self._send_status()
            return None

        rerun = run.rerun
        if rerun is not None:
            status = _FINISHED_EARLY_FOR_RERUN
        elif fragment_ids:
            status = _FINISHED_FRAGMENT_RUN_SUCCESSFULLY
        else:
            status = _FINISHED_SUCCESSFULLY
        finished = ForwardMsg(script_finished=status)
        finished.metadata.run.CopyFrom(identity)
        self._send(finished)
        self.running = False
        self._send_status()
        if rerun is None:
            return None
        return RunRequest(
            widget_states=None,
            query_string=None,
            page_script_hash=rerun.page_script_hash or self.current_page_script_hash,
            page_name="",
            fragment_ids=rerun.fragment_ids,
            from_browser=False,
            context_info=request.context_info,
            replay_trigger_states=rerun.replay_trigger_states,
        )

    def _new_session(self, page_script_hash: str, page_name: str) -> NewSession:
        message = NewSession(
            name=self.name,
            main_script_path=self.script_path,
            page_script_hash=page_script_hash,
            main_script_hash=self.main_script_hash,
        )
        initialize = message.initialize
        initialize.user_info.SetInParent()
        initialize.environment_info.streamlit_version = STREAMLIT_VERSION
        initialize.environment_info.python_version = platform.python_version()
        initialize.environment_info.server_os = "browser"
        initialize.environment_info.has_display = True
        # A Blitnoï field, which the Python protos may lack.
        if hasattr(initialize.environment_info, "blitnoi_version"):
            initialize.environment_info.blitnoi_version = _blitnoi_version()
        initialize.session_status.run_on_save = self.run_on_save
        initialize.session_status.script_is_running = True
        initialize.session_id = self.id
        message.config.CopyFrom(_client_config())
        theme = _custom_theme()
        if theme is not None:
            message.custom_theme.CopyFrom(theme)
        if self.pages is not None:
            message.app_pages.extend(self.pages)
        else:
            message.app_pages.add(
                page_script_hash=self.main_script_hash,
                page_name=page_name.replace("_", " "),
                url_pathname=page_name,
            )
        return message

    def _send_status(self) -> None:
        message = ForwardMsg()
        message.session_status_changed.run_on_save = self.run_on_save
        message.session_status_changed.script_is_running = self.running
        self._send(message)

    def _send(self, message: ForwardMsg) -> None:
        self.send(message.SerializeToString())


def _blitnoi_version() -> str:
    return str(getattr(_blitnoi, "__version__", ""))


def _client_config() -> Config:
    if native.client_config_json is None:
        return Config(
            gather_usage_stats=False,
            max_cached_message_age=2,
            allow_run_on_save=True,
            toolbar_mode=Config.AUTO,
            show_error_links=Config.SHOW_ERROR_LINKS_AUTO,
        )
    return json_format.Parse(native.client_config_json, Config())


def _custom_theme() -> CustomThemeConfig | None:
    if native.custom_theme_json is None:
        return None
    return json_format.Parse(native.custom_theme_json, CustomThemeConfig())


def _file_info(info: Any) -> tuple[Any, ...]:
    """`(file_id, name, size, file_urls)`, the URLs being `(file_id,
    upload_url, delete_url)`, if any, as the server hands them."""
    urls = None
    if info.HasField("file_urls"):
        urls = (
            info.file_urls.file_id,
            info.file_urls.upload_url,
            info.file_urls.delete_url,
        )
    return (info.file_id, info.name, info.size, urls)


def _widget_tuple(state: Any) -> tuple[Any, ...]:
    """A widget value as `(id, kind, value)`, where `kind` names the
    `WidgetState` field set, as the server hands them to `run_script`."""
    kind = state.WhichOneof("value")
    if kind is None:
        return (state.id, None, None)
    value = getattr(state, kind)
    if kind in {"double_array_value", "int_array_value", "string_array_value"}:
        value = list(value.data)
    elif kind == "arrow_value":
        value = (bytes(value.data), bytes(value.index), bytes(value.columns))
    elif kind == "file_uploader_state_value":
        value = [_file_info(info) for info in value.uploaded_file_info]
    elif kind == "string_trigger_value":
        value = value.data if value.HasField("data") else None
    elif kind == "chat_input_value":
        files = None
        if value.HasField("file_uploader_state"):
            files = [
                _file_info(info)
                for info in value.file_uploader_state.uploaded_file_info
            ]
        audio = (
            _file_info(value.audio_file_info)
            if value.HasField("audio_file_info")
            else None
        )
        value = (value.data if value.HasField("data") else None, files, audio)
    elif kind == "bytes_value":
        value = bytes(value)
    return (state.id, kind, value)


def start(
    script_path: str,
    send: Callable[[bytes], None],
    media: Callable[[str, bytes, str, str | None], None] | None = None,
    *,
    media_cache_policy: str = "private",
    media_cache_max_age: int = 300,
    media_max_bytes: int = 67108864,
    media_reset: Callable[[], None] | None = None,
    media_remove: Callable[[str], None] | None = None,
) -> Session:
    """Prepares the runtime for `script_path`, as `blitnoi run` does, and
    gives its session; `send` takes each session frame for the page, `media`
    each media file the script registers, with its URL, and `media_remove`
    the URL of each one the page stops showing."""
    native.media_sink = media
    native.media_reset_sink = media_reset
    native.media_remove_sink = media_remove
    _config.load(
        script_path,
        {
            "blitnoi.protocol.cachePolicy": media_cache_policy,
            "blitnoi.protocol.cacheMaxAge": media_cache_max_age,
            "blitnoi.protocol.localMediaMaxBytes": media_max_bytes,
        },
    )
    _config.push_client_settings()
    runtime._set_exists(True)
    # As Streamlit's runtime does: the components v2 installed packages
    # declare (blitnoi.cli.prepare_environment).
    from blitnoi.components.v2.component_manager import (  # noqa: PLC0415
        get_bidi_component_manager,
    )

    get_bidi_component_manager().discover_and_register_components()
    return Session(
        script_path,
        send,
        media_cache_policy=media_cache_policy,
        media_max_bytes=media_max_bytes,
    )
