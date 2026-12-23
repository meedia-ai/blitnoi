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
# Parts adapted from Streamlit 1.66's `streamlit.elements.widgets.button`,
# `streamlit.elements.lib.file_uploader_utils` and
# `streamlit.elements.widgets.file_uploader` for Blitnoï.
"""File widgets, with the signatures and rules of Streamlit 1.66:
`st.download_button` and `st.file_uploader`.

A download is a media file the server serves as an attachment, or, when the
data comes from a function, a file made when the button is clicked. Uploads
go to the server, which keeps each session's files in memory, as Streamlit
does: the browser asks for upload URLs, puts each file there, then sends
the files' IDs as the uploader's value.
"""

from __future__ import annotations

import io
import logging
import mimetypes
import os
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from blitnoi import (
    _agent_spec,
    _blitnoi,
    _config,
    _disk_files,
    _docs,
    _focus,
    _form_rules,
    _media,
)
from blitnoi._commands import _button_size, _check_width, _help_text, _icon
from blitnoi._disk_files import DiskUploadedFile
from blitnoi._state import current, element_id, session_state, user_key
from blitnoi._widgets import (
    FORM_DOCS_INFO,
    _callback,
    _label_visibility,
    _normalize_shortcut,
    _register,
    save_for_app_testing,
)
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidLayoutContextError,
    StreamlitValueAssignmentNotAllowedError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator
    from blitnoi.ext.storage import StoredUploadedFile

_LOGGER = logging.getLogger(__name__)
_CATEGORY_SHORTCUTS = frozenset({"image", "audio", "video", "text"})
# Extensions that name the same kind of file: accepting one accepts both.
_TYPE_PAIRS = [
    (".jpg", ".jpeg"),
    (".mpg", ".mpeg"),
    (".mp4", ".mpeg4"),
    (".tif", ".tiff"),
    (".htm", ".html"),
]


@_docs.extends(_docs.callback("on_click"))
def download_button(
    self: DeltaGenerator,
    label: str,
    data: Any,
    file_name: str | None = None,
    mime: str | None = None,
    key: str | int | None = None,
    help: str | None = None,  # noqa: A002
    on_click: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    type: str = "secondary",  # noqa: A002
    icon: str | None = None,
    icon_position: str = "left",
    disabled: bool = False,
    use_container_width: bool | None = None,
    width: int | str = "content",
    shortcut: str | None = None,
    wrap: bool | None = None,
    size: str | None = None,
    focus: bool = False,
) -> bool:
    if use_container_width is not None:
        width = "stretch" if use_container_width else "content"
    if type not in {"primary", "secondary", "tertiary"}:
        raise StreamlitValueError("type", ["'primary'", "'secondary'", "'tertiary'"])
    if icon_position is None:
        icon_position = "left"
    elif icon_position not in {"left", "right"}:
        raise StreamlitValueError("icon_position", ["'left'", "'right'"])

    key = None if key is None else str(key)
    label = "" if label is None else str(label)
    callback, ignore_rerun = _callback(
        self, on_click, modes=True, param_name="on_click"
    )
    normalized_shortcut = None if shortcut is None else _normalize_shortcut(shortcut)
    size_number = _button_size(size)
    _check_state_writes(key)
    widget_id = element_id(
        "download_button",
        user_key=key,
        key_as_main_identity=True,
        dg=self,
        label=label,
        icon=icon,
        file_name=file_name,
        mime=mime,
        help=help,
        type=type,
        width=width,
        size=size,
        icon_position=icon_position,
        shortcut=normalized_shortcut,
    )
    if current() is not None and self._current_form_id():
        raise StreamlitInvalidLayoutContextError(
            f"`st.download_button()` can't be used in an `st.form()`.{FORM_DOCS_INFO}"
        )
    url, deferred_file_id = _marshall_file(
        self._get_delta_path_str(), data, mime, file_name, disabled=disabled
    )
    help_text = "" if help is None else _help_text(help)
    icon_value = "" if icon is None else _icon(icon)
    clicked, _ = _register(
        widget_id,
        key,
        lambda ui: ui or False,
        "trigger_value",
        callback,
        args,
        kwargs,
        disabled,
    )
    save_for_app_testing(widget_id, clicked)
    _check_width(width, allow_content=True)
    delta = _blitnoi.download_button(
        widget_id,
        label,
        help=help_text,
        url=url,
        deferred_file_id=deferred_file_id,
        button_type=type,
        disabled=disabled,
        icon=icon_value,
        icon_position=0 if icon_position == "left" else 1,
        ignore_rerun=ignore_rerun,
        shortcut=normalized_shortcut or "",
        wrap=wrap,
        width=width,
        size=size_number,
    )
    is_deferred = bool(deferred_file_id)
    self._enqueue(
        _focus.mark(delta, focus),
        agent_props=(
            _agent_spec.element(
                "download_button",
                key=widget_id,
                action=None if is_deferred or on_click == "ignore" else "trigger",
                support="action_unsupported" if is_deferred else None,
                label=label,
                help=help_text or None,
                icon=icon,
                type=type,
                disabled=disabled,
                url=url or None,
                file_name=file_name,
                mime=mime,
                on_click="ignore" if on_click == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    return cast("bool", clicked)


@_docs.extends(_docs.callback("on_change"))
def file_uploader(
    self: DeltaGenerator,
    label: str,
    type: str | Sequence[str] | None = None,  # noqa: A002
    accept_multiple_files: bool | str = False,
    key: str | int | None = None,
    help: str | None = None,  # noqa: A002
    on_change: Callable[..., Any] | str | None = "rerun",
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    *,
    max_upload_size: int | None = None,
    disabled: bool = False,
    label_visibility: str = "visible",
    width: int | str = "stretch",
    on_disk: bool = False,
    destination: Any = "memory",
    required: bool | str = False,
    validator: Callable[..., Any] | None = None,
    focus: bool = False,
) -> Any:
    key = None if key is None else str(key)
    if not isinstance(on_disk, bool):
        error = StreamlitValueError("on_disk", ["True", "False"])
        error.error_id = "file-uploader-invalid-on-disk"
        raise error
    target = _upload_destination(destination, on_disk)
    on_disk = isinstance(target, str) and target == "disk"
    storage_client = None if target is None or on_disk else target
    if max_upload_size is not None and (
        isinstance(max_upload_size, bool)
        or not isinstance(max_upload_size, int)
        or max_upload_size < 1
    ):
        raise StreamlitValueError(
            "max_upload_size",
            ["a positive integer"],
            detail=(
                "Set it to None to fall back to the `server.maxUploadSize` "
                "configuration option."
            ),
        )
    callback, ignore_rerun = _callback(self, on_change, modes=True)
    _check_state_writes(key)
    label = "" if label is None else str(label)
    if not label:
        _LOGGER.warning(
            "`label` got an empty value. This is discouraged for accessibility "
            "reasons and may be disallowed in the future by raising an exception. "
            "Please provide a non-empty label and hide it with label_visibility "
            "if needed.",
            stack_info=True,
        )
    visibility = _label_visibility(label_visibility)
    widget_id = element_id(
        "file_uploader",
        user_key=key,
        max_upload_size=max_upload_size,
        key_as_main_identity=frozenset(
            {"type", "accept_multiple_files", "max_upload_size"}
        ),
        dg=self,
        label=label,
        type=type,
        accept_multiple_files=accept_multiple_files,
        help=help,
        width=width,
    )
    normalized_type = normalize_upload_file_type(type) if type else None
    if on_disk or storage_client is not None:
        # The session's uploads over the threshold go to disk as they arrive,
        # before an uploader with a destination sends them on.
        _blitnoi.spool_uploads_of_session()
    multiple = accept_multiple_files is True or accept_multiple_files == "directory"
    serde = _FileUploaderSerde(
        multiple,
        normalized_type,
        on_disk=on_disk,
        destination=storage_client,
        widget_id=widget_id,
        directory=accept_multiple_files == "directory",
    )
    required_message, rule = _form_rules.rules_of(self, required, validator)
    files, _ = _register(
        widget_id,
        key,
        serde.deserialize,
        "file_uploader_state_value",
        callback,
        args,
        kwargs,
        disabled,
        serde.serialize,
        form_id=self._current_form_id(),
        required=required_message,
        validator=rule,
        label=str(label),
    )
    _check_width(width, allow_content=False)
    self._enqueue(
        _form_rules.marked(
            _blitnoi.file_uploader(
                widget_id,
                _form_rules.shown_label(str(label), required_message, label_visibility),
                types=list(normalized_type) if normalized_type is not None else [],
                max_upload_size_mb=(
                    max_upload_size
                    if max_upload_size is not None
                    else _config.get_option("server.maxUploadSize")
                ),
                multiple_files=multiple,
                accept_directory=accept_multiple_files == "directory",
                form_id=self._current_form_id(),
                disabled=disabled,
                label_visibility=visibility,
                help="" if help is None else _help_text(help),
                width=width,
                ignore_rerun=ignore_rerun,
            ),
            widget_id,
            required_message,
            focus=focus,
        ),
        agent_props=(
            _agent_spec.element(
                "file_uploader",
                key=widget_id,
                # A browser user can upload; the agent API cannot deliver bytes.
                support="action_unsupported",
                label=label,
                type=list(normalized_type) if normalized_type else None,
                accept_multiple_files=accept_multiple_files,
                # The cap the browser enforces, including the server default.
                max_upload_size=(
                    max_upload_size
                    if max_upload_size is not None
                    else _config.get_option("server.maxUploadSize")
                ),
                help=_help_text(help) or None,
                disabled=disabled,
                label_visibility=label_visibility,
                on_change="ignore" if on_change == "ignore" else "rerun",
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    conformed = serde.conform(files)
    if conformed is not files:
        files = conformed
        state = session_state()
        if widget_id in state._new_widget_state:  # noqa: SLF001
            # What st.session_state shows is what the widget returns.
            state._new_widget_state[widget_id] = files  # noqa: SLF001
    if isinstance(files, DeletedFile):
        return None
    if isinstance(files, list):
        return [file for file in files if not isinstance(file, DeletedFile)]
    _form_rules.error_after(self, widget_id)
    return files


_docs.extend(
    file_uploader,
    """
    on_disk : bool
        Whether the files are on the server's disk, as `DiskUploadedFile`
        objects with a `path`, instead of in memory as `UploadedFile`
        objects: for libraries and tools that take a path, and for large
        files. A `DiskUploadedFile` is a read-only binary file, and works
        wherever a path does. The files go when the viewer removes them or
        the session ends.
    """,
    """
    destination : "memory", "disk", str, StorageLocation or StorageConnection
        Where the files go: "memory", Streamlit's behavior; "disk", the same
        as `on_disk=True`; or a storage location, such as
        "s3://bucket/prefix", a `StorageLocation` or a `StorageConnection`,
        to which each upload goes, never whole in memory. The widget then
        returns `StoredUploadedFile` objects, which read from the store, and
        removing a file from the uploader deletes its object.
    """,
)


def _check_state_writes(key: str | None) -> None:
    """Refuses keys set through `st.session_state`, which these widgets do
    not take."""
    if key is not None:
        user_key(key)
        if current() is not None and session_state().is_set_this_run(key):
            raise StreamlitValueAssignmentNotAllowedError(key)


# Downloads.


def _marshall_file(
    coordinates: str,
    data: Any,
    mimetype: str | None,
    file_name: str | None,
    *,
    disabled: bool = False,
) -> tuple[str, str | None]:
    """The URL of the file to download, or the ID of the file a function
    makes when the button is clicked."""
    if callable(data):
        # As in Streamlit 1.66 (#17288), a disabled button leaves no function
        # to call behind it: a client may ask for the file whatever the page
        # shows. The ID an earlier run gave the button, no longer shown, goes
        # at the end of the run.
        if current() is None or disabled:
            return "", None
        return "", _media.add_deferred(data, mimetype, coordinates, file_name)
    if _media.is_media_source(data):
        # Served from its file or its store, never read (Blitnoï extension).
        file_name = file_name or _media.source_name(data)
        mimetype = mimetype or _media.source_mimetype(file_name)
        return _media.add_download_source(data, mimetype, coordinates, file_name), None
    file_name, mimetype = _maybe_infer_file_info(data, file_name, mimetype)
    data_as_bytes, inferred_mime_type = _media.convert_data_to_bytes_and_infer_mime(
        data,
        unsupported_error=StreamlitAPIException(
            f"Invalid binary data format: {type(data)}",
            error_id="download-button-invalid-binary-data-format",
        ),
    )
    if mimetype is None:
        mimetype = inferred_mime_type
    return _media.add_download(data_as_bytes, mimetype, coordinates, file_name), None


def _maybe_infer_file_info(
    data: Any, file_name: str | None, mimetype: str | None
) -> tuple[str | None, str | None]:
    """The name and type of a file object's file, unless given."""
    try:
        name = getattr(data, "name", None)
    except (AttributeError, ValueError, OSError):
        return file_name, mimetype
    if not isinstance(name, str) or not name:
        return file_name, mimetype
    if file_name is None:
        file_name = os.path.basename(name)
    if mimetype is None:
        mimetype = mimetypes.guess_type(file_name)[0]
    return file_name, mimetype


# Uploads.


class FileURLs:
    """Where the browser uploaded a file, and where it deletes it; shown as
    Streamlit shows its protobuf."""

    def __init__(
        self, file_id: str = "", upload_url: str = "", delete_url: str = ""
    ) -> None:
        self.file_id = file_id
        self.upload_url = upload_url
        self.delete_url = delete_url

    def _fields(self) -> tuple[str, str, str]:
        return self.file_id, self.upload_url, self.delete_url

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FileURLs) and self._fields() == other._fields()

    def __hash__(self) -> int:
        return hash(self._fields())

    def __repr__(self) -> str:
        names = ("file_id", "upload_url", "delete_url")
        return "".join(
            f'{name}: "{_c_escape(value)}"\n'
            for name, value in zip(names, self._fields(), strict=True)
            if value
        )


def _c_escape(text: str) -> str:
    """`text` as the protobuf text format writes strings: control characters
    in octal, quotes and backslashes escaped, other characters as they are."""
    special = {9: r"\t", 10: r"\n", 13: r"\r", 34: r"\"", 39: r"\'", 92: r"\\"}
    return "".join(
        special.get(ord(char))
        or (f"\\{ord(char):03o}" if ord(char) < 32 or ord(char) == 127 else char)
        for char in text
    )


class _UploadedFileRecord(NamedTuple):
    file_id: str
    name: str
    type: str
    data: bytes


class DeletedFile(NamedTuple):
    """A file the browser still names, but the server no longer has."""

    file_id: str


class UploadedFile(io.BytesIO):
    """A file uploaded with `st.file_uploader`: its bytes, and its `name`,
    `type`, `size` and `file_id`."""

    def __init__(self, record: _UploadedFileRecord, file_urls: FileURLs) -> None:
        super().__init__(record.data)
        self.file_id = record.file_id
        self.name = record.name
        self.type = record.type
        self.size = len(record.data)
        self._file_urls = file_urls

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, UploadedFile):
            return NotImplemented
        return self.file_id == other.file_id

    def __hash__(self) -> int:
        return hash(self.file_id)

    def __repr__(self) -> str:
        defaults: list[Any] = [None, "", False, [], set(), {}]
        fields = ", ".join(
            f"{name}={value!r}"
            for name, value in self.__dict__.items()
            if value not in defaults
        )
        return f"{type(self).__name__}({fields})"


def _get_upload_files(value: Any) -> list[UploadedFile | DeletedFile]:
    """The files the browser named, as the session uploaded them."""
    if not value or current() is None:
        return []
    records = {
        file_id: _UploadedFileRecord(file_id, name, mimetype, data)
        for file_id, name, mimetype, data in _blitnoi.uploaded_files_of_session(
            [file_id for file_id, *_ in value]
        )
    }
    files: list[UploadedFile | DeletedFile] = []
    for file_id, _name, _size, urls in value:
        record = records.get(file_id)
        if record is None:
            files.append(DeletedFile(file_id))
        else:
            files.append(UploadedFile(record, FileURLs(*urls) if urls else FileURLs()))
    return files


def _get_disk_files(
    value: Any, widget_id: str, directory: bool
) -> list[DiskUploadedFile | DeletedFile]:
    """The files the browser named, on disk (Blitnoï extension)."""
    if not value or current() is None:
        return []
    infos = {
        file_id: (name, mimetype)
        for file_id, name, mimetype, _size in _blitnoi.uploaded_files_info(
            [file_id for file_id, *_ in value]
        )
    }
    files: list[DiskUploadedFile | DeletedFile] = []
    for file_id, _name, _size, urls in value:
        info = infos.get(file_id)
        placed = (
            _disk_files.place(widget_id, file_id, info[0], directory=directory)
            if info is not None
            else None
        )
        if info is None or placed is None:
            files.append(DeletedFile(file_id))
            continue
        path, size, digest = placed
        files.append(
            DiskUploadedFile(
                file_id,
                info[0],
                info[1],
                size,
                path,
                digest,
                FileURLs(*urls) if urls else FileURLs(),
            )
        )
    return files


def _file_kinds() -> tuple[
    type[UploadedFile], type[DiskUploadedFile], type[StoredUploadedFile]
]:
    """The kinds of file uploaders return: in memory, on disk, in a store."""
    from blitnoi.ext.storage import StoredUploadedFile  # noqa: PLC0415 (import cycle)

    return (UploadedFile, DiskUploadedFile, StoredUploadedFile)


def _upload_destination(destination: Any, on_disk: bool) -> Any:
    """Where an uploader's files go: None for memory, "disk", or the client
    of a storage location (Blitnoï extension)."""
    if isinstance(destination, str) and destination in {"memory", "disk"}:
        return "disk" if destination == "disk" or on_disk else None
    from blitnoi.ext import storage  # noqa: PLC0415 (import cycle)

    if isinstance(destination, str):
        client = storage._client(destination)
    elif isinstance(destination, (storage.StorageLocation, storage.StorageConnection)):
        client = destination._root()
    else:
        raise StreamlitAPIException(
            'destination must be "memory", "disk", a storage location or a '
            f"StorageConnection, not {destination!r}.",
            error_id="storage-destination-invalid",
        )
    if on_disk:
        raise StreamlitAPIException(
            f"on_disk=True and destination={destination!r} cannot be used "
            'together: use destination="disk".',
            error_id="storage-destination-conflict",
        )
    return client


def _positive_option(key: str, minimum: int) -> int:
    value = _config.get_option(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise StreamlitAPIException(
            f"{key} must be a whole number of at least {minimum}, not {value!r}.",
            error_id="storage-option-invalid",
        )
    return value


def _get_stored_files(
    value: Any, widget_id: str, directory: bool, client: Any
) -> list[Any]:
    """The files the browser named, in their store (Blitnoï extension)."""
    if not value or current() is None:
        return []
    from blitnoi.ext import storage  # noqa: PLC0415 (import cycle)

    # S3 takes parts of at least 5 MB.
    chunk = _positive_option("blitnoi.storage.uploadChunkSize", 5) << 20
    concurrent = _positive_option("blitnoi.storage.uploadConcurrency", 1)
    delete_on_remove = bool(_config.get_option("blitnoi.storage.deleteOnRemove"))
    infos = {
        file_id: (name, mimetype)
        for file_id, name, mimetype, _size in _blitnoi.uploaded_files_info(
            [file_id for file_id, *_ in value]
        )
    }
    files: list[Any] = []
    for file_id, _name, _size, urls in value:
        info = infos.get(file_id)
        stored = None
        if info is not None:
            components = _disk_files.sanitize(info[0])
            if not directory:
                # Files uploaded side by side sit side by side.
                components = components[-1:]
            stored = storage._call(
                _blitnoi.store_uploaded_file,
                file_id,
                client,
                widget_id,
                components,
                chunk,
                concurrent,
                delete_on_remove,
            )
        if info is None or stored is None:
            files.append(DeletedFile(file_id))
            continue
        path, size, digest = stored
        files.append(
            storage.StoredUploadedFile(
                file_id,
                info[0],
                info[1],
                size,
                client,
                path,
                digest,
                FileURLs(*urls) if urls else FileURLs(),
            )
        )
    return files


class _FileUploaderSerde:
    def __init__(
        self,
        multiple: bool,
        allowed_types: Sequence[str] | None,
        *,
        on_disk: bool = False,
        destination: Any = None,
        widget_id: str = "",
        directory: bool = False,
    ) -> None:
        self.multiple = multiple
        self.allowed_types = allowed_types
        self.on_disk = on_disk
        self.destination = destination
        self.widget_id = widget_id
        self.directory = directory

    def deserialize(self, ui_value: Any) -> Any:
        files: list[Any]
        if self.destination is not None:
            files = _get_stored_files(
                ui_value, self.widget_id, self.directory, self.destination
            )
        elif self.on_disk:
            files = _get_disk_files(ui_value, self.widget_id, self.directory)
        else:
            files = _get_upload_files(ui_value)
        for file in files:
            if isinstance(file, _file_kinds()) and self.allowed_types:
                enforce_filename_restriction(file.name, self.allowed_types)
        if not files:
            return [] if self.multiple else None
        return files if self.multiple else files[0]

    def conform(self, files: Any) -> Any:
        """The files as this run's uploader returns them. Callbacks
        deserialize a value before the widget registers, as the widget did in
        its last run: files of the other kind, when `on_disk` changed, are
        made again (Blitnoï extension)."""
        items = files if isinstance(files, list) else [files]
        kinds = _file_kinds()
        wanted: type[UploadedFile | DiskUploadedFile | StoredUploadedFile]
        if self.destination is not None:
            wanted = kinds[2]
        else:
            wanted = DiskUploadedFile if self.on_disk else UploadedFile
        if all(
            not isinstance(file, kinds) or isinstance(file, wanted) for file in items
        ):
            return files
        return self.deserialize(self.serialize(files))

    def serialize(self, files: Any) -> list[tuple[Any, ...]]:
        if not files:
            return []
        if not isinstance(files, list):
            files = [files]
        return [
            (file.file_id, file.name, file.size, file._file_urls._fields())
            for file in files
            if not isinstance(file, DeletedFile)
        ]


def normalize_upload_file_type(file_type: str | Sequence[str]) -> list[str]:
    """The MIME types, then the extensions, that the uploader accepts."""
    if isinstance(file_type, str):
        file_type = [file_type]
    extensions: list[str] = []
    mime_types: list[str] = []
    for raw_entry in file_type:
        entry = raw_entry.strip()
        if not entry:
            continue
        if entry.lower() in _CATEGORY_SHORTCUTS:
            mime_types.append(f"{entry.lower()}/*")
        elif "/" in entry:
            mime_types.append(entry.lower())
        else:
            extension = entry.lower()
            if not extension.startswith("."):
                extension = f".{extension}"
            extensions.append(extension)
    for x, y in _TYPE_PAIRS:
        if x in extensions and y not in extensions:
            extensions.append(y)
        if y in extensions and x not in extensions:
            extensions.append(x)
    return mime_types + extensions


def enforce_filename_restriction(filename: str, allowed_types: Sequence[str]) -> None:
    """Refuses a file whose extension the uploader does not accept."""
    if "\0" in filename:
        raise StreamlitAPIException(
            "Filename cannot contain null bytes.",
            error_id="filename-contains-null-bytes",
        )
    has_mime_types = any("/" in t for t in allowed_types)
    extension_types = [t.lower() for t in allowed_types if t.startswith(".")]
    # The browser checks MIME types; the server only knows extensions.
    if has_mime_types or not extension_types:
        return
    main_filename, extension = filename, os.path.splitext(filename)[1]
    if os.name == "nt" and ":" in filename:
        # An alternate data stream: the file's own extension counts.
        stream_name, stream = filename.split(":", 1)
        if os.path.splitext(stream)[1]:
            main_filename, extension = stream_name, os.path.splitext(stream_name)[1]
    if not any(main_filename.lower().endswith(allowed) for allowed in extension_types):
        raise StreamlitAPIException(
            f"Invalid file extension: `{extension}`. Allowed: {extension_types}",
            error_id="file-uploader-invalid-extension",
        )
