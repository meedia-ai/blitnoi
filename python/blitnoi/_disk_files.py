# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Uploaded files on disk, a Blitnoï extension (docs/specs/speci_issue_904.md):
what `st.file_uploader(..., on_disk=True)` returns.

The server keeps the files, and writes each to a private directory the first
time an `on_disk` uploader returns it, under a name made safe from the one
the browser sent. They go when the browser deletes them, when the session
ends, and when the server stops.
"""

from __future__ import annotations

import atexit
import contextlib
import io
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from blitnoi import _blitnoi, _config
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)
DIRECTORY_OPTION = "blitnoi.uploads.directory"
THRESHOLD_OPTION = "blitnoi.uploads.spoolThreshold"
ALL_SESSIONS_OPTION = "blitnoi.uploads.spoolAllSessions"
QUOTA_OPTIONS = (
    "blitnoi.uploads.maxSessionSize",
    "blitnoi.uploads.maxSessionFiles",
    "blitnoi.uploads.maxTotalSize",
)
_SEPARATORS = re.compile(r"[/\\]")
_FORBIDDEN = re.compile(r'[\x00-\x1f\x7f<>:"|?*]')
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)
_MAX_NAME_BYTES = 255
_cleanup_registered = False


def sanitize(name: str) -> list[str]:
    """The components of a path under which a file the browser named `name`
    is stored: plain, portable names, never above the directory they go in."""
    components = []
    for raw in _SEPARATORS.split(name):
        if raw in {"", ".", ".."}:
            continue
        part = _FORBIDDEN.sub("", raw).rstrip(". ")
        if not part:
            continue
        if part.split(".", 1)[0].upper() in _RESERVED:
            components.append(_shorten(f"_{part}"))
        else:
            components.append(_shorten(part))
    return components or ["upload"]


def _shorten(part: str) -> str:
    """A name of at most 255 bytes, which keeps its extension."""
    if len(part.encode()) <= _MAX_NAME_BYTES:
        return part
    stem, extension = os.path.splitext(part)
    if len(extension.encode()) > 32:
        stem, extension = part, ""
    budget = _MAX_NAME_BYTES - len(extension.encode())
    return stem.encode()[:budget].decode("utf-8", "ignore") + extension


def configure() -> None:
    """Tells the server how uploads go to disk, and how much they may hold,
    as the options say, before it serves. An invalid threshold or quota
    stops it; a directory it cannot make leaves every upload in memory."""
    global _cleanup_registered  # noqa: PLW0603
    limits = []
    for name in QUOTA_OPTIONS:
        value = _config.get_option(name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"Invalid `{name}` value: expected 0 or more.")
        limits.append(value)
    _blitnoi.configure_upload_limits(*limits)
    threshold = _config.get_option(THRESHOLD_OPTION)
    if isinstance(threshold, str):
        with contextlib.suppress(ValueError):  # Refused below.
            threshold = int(threshold)
    if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < -1:
        raise ValueError(
            "Invalid `blitnoi.uploads.spoolThreshold` value: expected -1, 0 or a "
            "positive number of megabytes."
        )
    spool_all = bool(_config.get_option(ALL_SESSIONS_OPTION))
    base = _config.get_option(DIRECTORY_OPTION) or None
    # A directory the configuration asks for is made at once, so that a
    # mistake shows at startup.
    eager = base is not None or spool_all
    if eager and not _cleanup_registered:
        _cleanup_registered = True
        atexit.register(_blitnoi.remove_upload_directory)
    try:
        _blitnoi.configure_uploads(threshold, spool_all, base, eager)
    except OSError as error:
        _LOGGER.warning(
            "Uploaded files cannot be stored on disk under %s: %s. They stay in "
            "memory.",
            base or tempfile.gettempdir(),
            error,
        )


def place(
    widget_id: str, file_id: str, name: str, *, directory: bool
) -> tuple[str, int, str] | None:
    """The file on disk, as `(path, size, digest)`; None when the session no
    longer has it."""
    global _cleanup_registered  # noqa: PLW0603
    components = sanitize(name)
    if not directory:
        # Files uploaded side by side sit side by side.
        components = components[-1:]
    base = _config.get_option(DIRECTORY_OPTION) or None
    if not _cleanup_registered:
        _cleanup_registered = True
        atexit.register(_blitnoi.remove_upload_directory)
    try:
        return _blitnoi.place_uploaded_file(file_id, widget_id, components, base)
    except OSError as error:
        _LOGGER.warning(
            "Uploaded files cannot be stored on disk under %s: %s",
            base or tempfile.gettempdir(),
            error,
        )
        # The path stays in the log: the app shows no part of it.
        raise StreamlitAPIException(
            "Uploaded files cannot be stored on disk on this server. See the "
            "server log for details.",
            error_id="file-uploader-disk-unavailable",
        ) from None


class DiskUploadedFile(io.BufferedIOBase):
    """Blitnoï extension: a file uploaded with `st.file_uploader(...,
    on_disk=True)`, on the server's disk.

    It has the `name`, `type`, `size` and `file_id` of an `UploadedFile`,
    and its `path`. It is a read-only binary file, which reads from the
    disk, and it works wherever a path does: `open(f)`, `os.fspath(f)`,
    `pandas.read_csv(f)`, `subprocess.run([..., f])`. Unlike `UploadedFile`,
    it is not an `io.BytesIO`: it holds no content, and has no `getbuffer()`.
    The file goes when the viewer removes it or the session ends: copy it,
    with `shutil.copy(f.path, ...)`, to keep it.
    """

    def __init__(
        self,
        file_id: str,
        name: str,
        type: str,  # noqa: A002
        size: int,
        path: str | os.PathLike[str],
        digest: str,
        file_urls: Any = None,
    ) -> None:
        super().__init__()
        self.file_id = file_id
        self.name = name
        self.type = type
        self.size = size
        self.path = Path(path)
        self._digest = digest
        self._file_urls = file_urls
        self._file: io.BufferedReader | None = None

    def _opened(self) -> io.BufferedReader:
        # pylint: disable-next=using-constant-test
        if self.closed:
            raise ValueError("I/O operation on closed file.")
        if self._file is None:
            self._file = self.path.open("rb")
        return self._file

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def writable(self) -> bool:
        return False

    def read(self, size: int | None = -1) -> bytes:
        return self._opened().read(size)

    def read1(self, size: int = -1) -> bytes:
        return self._opened().read1(size)

    def readinto(self, buffer: Any) -> int:
        return self._opened().readinto(buffer)

    def readline(self, size: int | None = -1) -> bytes:
        return self._opened().readline(size)

    def readlines(self, hint: int = -1) -> list[bytes]:
        return self._opened().readlines(hint)

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        return self._opened().seek(offset, whence)

    def tell(self) -> int:
        if self._file is None and not self.closed:
            return 0
        return self._opened().tell()

    def write(self, data: Any) -> int:
        raise io.UnsupportedOperation("write")

    def writelines(self, lines: Any) -> None:
        raise io.UnsupportedOperation("writelines")

    def truncate(self, size: int | None = None) -> int:
        raise io.UnsupportedOperation("truncate")

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
        super().close()

    def getvalue(self) -> bytes:
        """The whole content, which this loads into memory: for a large file,
        read it in parts, or pass the file itself as a path."""
        return self.path.read_bytes()

    def open(self, mode: str = "rb", **kwargs: Any) -> Any:
        """A new file object of the file, independent of this one."""
        return self.path.open(mode, **kwargs)

    def __fspath__(self) -> str:
        return str(self.path)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, DiskUploadedFile):
            return NotImplemented
        return self.file_id == other.file_id

    def __hash__(self) -> int:
        return hash(self.file_id)

    def __repr__(self) -> str:
        return (
            f"DiskUploadedFile(file_id={self.file_id!r}, name={self.name!r}, "
            f"type={self.type!r}, size={self.size!r}, path={self.path!r})"
        )

    def __reduce__(self) -> tuple[Any, ...]:
        urls = self._file_urls._fields() if self._file_urls is not None else None
        return (
            _restore,
            (
                self.file_id,
                self.name,
                self.type,
                self.size,
                str(self.path),
                self._digest,
                urls,
            ),
        )


def _restore(
    file_id: str,
    name: str,
    type: str,  # noqa: A002
    size: int,
    path: str,
    digest: str,
    urls: tuple[str, str, str] | None,
) -> DiskUploadedFile:
    """A pickled DiskUploadedFile: the same file, not its content."""
    from blitnoi._files import FileURLs  # noqa: PLC0415 (import cycle)

    return DiskUploadedFile(
        file_id,
        name,
        type,
        size,
        path,
        digest,
        FileURLs(*urls) if urls is not None else FileURLs(),
    )
