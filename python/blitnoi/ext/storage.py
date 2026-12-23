# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï extension: files in object storage (docs/specs/speci_issue_10827.md).

Reads and writes the objects of S3 and of the stores compatible with it
(MinIO, Ceph), of a local directory, and of an in-memory store for tests.
Transfers run without the interpreter lock, and large objects are read by
ranges and written by parts, never whole in memory.

A location is a URL: ``s3://bucket/prefix`` (with ``?endpoint=…`` and
``region=…`` for S3-compatible stores), ``file:///directory`` or
``memory://name``. Credentials come from each provider's environment, or
from a :class:`StorageConnection`, whose secrets live in ``secrets.toml``::

    import blitnoi as bn
    from blitnoi.ext.storage import StorageConnection

    uploads = bn.connection("uploads", type=StorageConnection)
    df = uploads.read("sales/2025.csv", input_format="csv", ttl="1h")
    with uploads.open("exports/big.bin", "wb") as f:
        for part in parts:
            f.write(part)
"""

from __future__ import annotations

import builtins
import datetime
import io
import os
from collections.abc import Callable
from dataclasses import dataclass
from types import TracebackType
from typing import IO, Any, TypeVar

from blitnoi import _blitnoi, _config
from blitnoi.connections.base_connection import BaseConnection
from blitnoi.errors import StreamlitAPIException

__all__ = [
    "ObjectExistsError",
    "ObjectInfo",
    "ObjectNotFoundError",
    "StorageConnection",
    "StorageError",
    "StorageLocation",
    "StoredObject",
    "StoredUploadedFile",
    "delete",
    "exists",
    "file",
    "list",
    "open",
    "read",
    "stat",
    "url",
    "write",
]

# Reads go by ranges of this size, and writes by parts of the store's size.
_READ_AHEAD = 1 << 20
_WRITE_BUFFER = 1 << 20
_PART_SIZE = 8 << 20
_INPUT_FORMATS = ("csv", "parquet", "json", "jsonl", "text")
_CREDENTIAL_KEYS = ("access_key_id", "secret_access_key", "session_token")
_LOCATION_KEYS = ("endpoint", "region")


class StorageError(OSError):
    """Blitnoï extension: a store refused or failed an operation."""


class ObjectNotFoundError(StorageError, FileNotFoundError):
    """Blitnoï extension: the object does not exist."""


class ObjectExistsError(StorageError, FileExistsError):
    """Blitnoï extension: the object exists, and may not be replaced."""


_T = TypeVar("_T")


def _call(function: Callable[..., _T], *args: Any) -> _T:
    """Calls a native storage function, raising this module's exceptions."""
    try:
        return function(*args)
    except FileNotFoundError as error:
        raise ObjectNotFoundError(str(error)) from None
    except FileExistsError as error:
        raise ObjectExistsError(str(error)) from None
    except ValueError as error:
        raise StreamlitAPIException(
            str(error), error_id="storage-location-invalid"
        ) from None
    except StorageError:
        raise
    except OSError as error:
        raise StorageError(str(error)) from None


def _timeout() -> float:
    """`blitnoi.storage.timeout`, in seconds."""
    value = _config.get_option("blitnoi.storage.timeout")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise StreamlitAPIException(
            "blitnoi.storage.timeout must be a number of seconds above 0, "
            f"not {value!r}.",
            error_id="storage-option-invalid",
        )
    return float(value)


def _client(url: str, **credentials: str | None) -> _blitnoi.StorageClient:
    # For the stores opened from now on.
    _blitnoi.set_storage_timeout(_timeout())
    return _call(
        _blitnoi.StorageClient, url, *(credentials.get(k) for k in _CREDENTIAL_KEYS)
    )


def _split(url: str) -> tuple[str, str]:
    """A URL as the location of its bucket and the path in it."""
    base, separator, query = url.partition("?")
    query = separator + query
    for scheme in ("s3://", "memory://"):
        if base.startswith(scheme):
            bucket, _, path = base[len(scheme) :].partition("/")
            return scheme + bucket + query, path
    if base.startswith("file:///"):
        root, path = _file_root(base)
        return root + query, path
    # The native parser gives the message.
    return url, ""


def _file_root(base: str, *, windows: bool = os.name == "nt") -> tuple[str, str]:
    """A `file:///` URL as its root and the path under it. The root is the
    drive on Windows, where `file:///C:/data` is `data` under `C:/`."""
    path = base[len("file:///") :]
    if windows and path[1:2] == ":" and path[2:3] in {"", "/"}:
        return f"file:///{path[:2]}/", path[3:]
    return "file:///", path


@dataclass(frozen=True)
class ObjectInfo:
    """Blitnoï extension: what a store tells of an object."""

    size: int
    content_type: str | None
    last_modified: datetime.datetime | None
    etag: str | None


def _info(client: _blitnoi.StorageClient, path: str) -> ObjectInfo:
    size, content_type, millis, etag = _call(client.stat, path)
    last_modified = (
        None
        if millis is None
        else datetime.datetime.fromtimestamp(millis / 1000, datetime.UTC)
    )
    return ObjectInfo(size, content_type, last_modified, etag)


def _parse(data: bytes, input_format: str | None) -> Any:
    """The content of an object, as `input_format` reads it."""
    if input_format is None:
        return data
    if input_format == "text":
        return data.decode("utf-8")
    if input_format not in _INPUT_FORMATS:
        raise StreamlitAPIException(
            f"input_format must be one of {', '.join(repr(f) for f in _INPUT_FORMATS)}, "
            f"not {input_format!r}.",
            error_id="storage-input-format-invalid",
        )
    import pandas as pd  # noqa: PLC0415 (only when data needs it)

    buffer = io.BytesIO(data)
    if input_format == "csv":
        return pd.read_csv(buffer)
    if input_format == "parquet":
        return pd.read_parquet(buffer)
    return pd.read_json(buffer, lines=input_format == "jsonl")


class _RawReader(io.RawIOBase):
    """An object's bytes, fetched by ranges as they are read."""

    def __init__(self, client: _blitnoi.StorageClient, path: str, size: int) -> None:
        self._client, self._path, self._size, self._position = client, path, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        length = min(len(buffer), self._size - self._position)
        if length <= 0:
            return 0
        data = _call(self._client.read_range, self._path, self._position, length)
        buffer[: len(data)] = data
        self._position += len(data)
        return len(data)

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._position, io.SEEK_END: self._size}
        self._position = max(0, base[whence] + offset)
        return self._position

    def tell(self) -> int:
        return self._position


class _RawWriter(io.RawIOBase):
    """Sends what is written to the store, part by part."""

    def __init__(self, writer: _blitnoi.StorageWriter) -> None:
        self._writer = writer

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        _call(self._writer.write, bytes(data))
        return len(data)

    def close(self) -> None:
        if not self.closed:
            try:
                _call(self._writer.close)
            finally:
                super().close()

    def abort(self) -> None:
        if not self.closed:
            try:
                _call(self._writer.abort)
            finally:
                super().close()


class _BufferedWriter(io.BufferedWriter):
    """Commits the object when its `with` block ends normally, and discards
    it when the block raises."""

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if exc_type is None:
            self.close()
        else:
            # pylint: disable-next=no-member
            self.raw.abort()  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]


class _TextWriter(io.TextIOWrapper):
    """A `_BufferedWriter` as text: its `with` block commits or discards
    the object the same way."""

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if exc_type is None:
            self.close()
        else:
            # The text not yet encoded is dropped with the object.
            self.buffer.raw.abort()  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]


def _open(
    client: _blitnoi.StorageClient, path: str, mode: str, encoding: str
) -> IO[Any]:
    if mode in {"rb", "r"}:
        raw = _RawReader(client, path, _info(client, path).size)
        reader = io.BufferedReader(raw, buffer_size=_READ_AHEAD)
        return reader if mode == "rb" else io.TextIOWrapper(reader, encoding=encoding)
    if mode in {"wb", "w"}:
        writer = _BufferedWriter(
            _RawWriter(_call(client.writer, path, None, _PART_SIZE, 2)),
            buffer_size=_WRITE_BUFFER,
        )
        # The ends of line the app writes, on every system: an object is not
        # a file of the server's.
        return (
            writer
            if mode == "wb"
            else _TextWriter(writer, encoding=encoding, newline="")
        )
    raise StreamlitAPIException(
        f'mode must be "rb", "r", "wb" or "w", not {mode!r}.',
        error_id="storage-mode-invalid",
    )


def _write(client: _blitnoi.StorageClient, path: str, data: Any) -> None:
    if isinstance(data, str):
        data = data.encode("utf-8")
    if isinstance(data, (bytes, bytearray, memoryview)):
        _call(client.write, path, bytes(data))
        return
    if isinstance(data, os.PathLike):
        # An app's path: open("") fails as Streamlit's does; Path("") is the
        # current directory.
        with builtins.open(os.fspath(data), "rb") as source:  # noqa: PTH123
            _write(client, path, source)
        return
    if hasattr(data, "read"):
        with _open(client, path, "wb", "utf-8") as target:
            while chunk := data.read(_PART_SIZE):
                target.write(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
        return
    raise StreamlitAPIException(
        "data must be bytes, str, a path or a readable file object, "
        f"not {type(data).__name__}.",
        error_id="storage-data-invalid",
    )


class StoredObject:
    """Blitnoï extension: an object of a store, by reference. Making one
    sends no request; the object is read when it is used."""

    def __init__(self, client: _blitnoi.StorageClient, path: str) -> None:
        self._client, self._path = client, path

    @property
    def url(self) -> str:
        """The object's URL, without credentials."""
        return self._client.url_of(self._path)

    @property
    def path(self) -> str:
        """The object's path, relative to the location it was found in."""
        return self._path

    def stat(self) -> ObjectInfo:
        return _info(self._client, self._path)

    def read(self, *, input_format: str | None = None) -> Any:
        return _parse(_call(self._client.read, self._path), input_format)

    def open(self, mode: str = "rb", *, encoding: str = "utf-8") -> IO[Any]:
        return _open(self._client, self._path, mode, encoding)

    def presign(self, expires: int = 3600) -> str:
        """A URL that lets its bearer read the object for `expires` seconds."""
        return _call(self._client.presign, self._path, int(expires))

    def __repr__(self) -> str:
        return f"StoredObject(url={self.url!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, StoredObject) and other.url == self.url

    def __hash__(self) -> int:
        return hash(self.url)

    def __reduce__(self) -> tuple[Any, tuple[str]]:
        # As a reference, without the credentials of a connection.
        return file, (self.url,)


def _key_of(url: str) -> str:
    """An object's key in its bucket, from its URL."""
    base = url.partition("?")[0]
    for scheme in ("s3://", "memory://"):
        if base.startswith(scheme):
            return base[len(scheme) :].partition("/")[2]
    if base.startswith("file:///"):
        return _file_root(base)[1]
    return base


class StoredUploadedFile(io.BufferedIOBase):
    """Blitnoï extension: a file uploaded with ``st.file_uploader(...,
    destination=...)``, in its store.

    It has the `name`, `type`, `size` and `file_id` of an `UploadedFile`,
    the `url` and `key` of its object, and `presign()`. It is a read-only
    binary file that reads from the store by ranges, never whole unless
    `getvalue()` asks. Unlike `UploadedFile`, it is not an `io.BytesIO`;
    unlike `DiskUploadedFile`, it has no local path.
    """

    def __init__(
        self,
        file_id: str,
        name: str,
        type: str,  # noqa: A002
        size: int,
        client: _blitnoi.StorageClient,
        path: str,
        digest: str,
        file_urls: Any = None,
    ) -> None:
        super().__init__()
        self.file_id = file_id
        self.name = name
        self.type = type
        self.size = size
        self._client = client
        self._path = path
        self._digest = digest
        self._file_urls = file_urls
        self._reader: io.BufferedReader | None = None

    @property
    def path(self) -> str:
        """The object's path, relative to the uploader's destination."""
        return self._path

    @property
    def url(self) -> str:
        """The object's URL, without credentials."""
        return self._client.url_of(self._path)

    @property
    def key(self) -> str:
        """The object's key in its bucket."""
        return _key_of(self.url)

    def _opened(self) -> io.BufferedReader:
        # pylint: disable-next=using-constant-test
        if self.closed:
            raise ValueError("I/O operation on closed file.")
        if self._reader is None:
            raw = _RawReader(self._client, self._path, self.size)
            self._reader = io.BufferedReader(raw, buffer_size=_READ_AHEAD)
        return self._reader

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

    def readlines(self, hint: int = -1) -> builtins.list[bytes]:
        return self._opened().readlines(hint)

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        return self._opened().seek(offset, whence)

    def tell(self) -> int:
        return self._opened().tell()

    def write(self, data: Any) -> int:
        raise io.UnsupportedOperation("a StoredUploadedFile is read-only")

    def writelines(self, lines: Any) -> None:
        raise io.UnsupportedOperation("a StoredUploadedFile is read-only")

    def truncate(self, size: int | None = None) -> int:
        raise io.UnsupportedOperation("a StoredUploadedFile is read-only")

    def close(self) -> None:
        if self._reader is not None:
            self._reader.close()
        super().close()

    def getvalue(self) -> bytes:
        """The whole content, read from the store into memory."""
        return _call(self._client.read, self._path)

    def open(self, mode: str = "rb", *, encoding: str = "utf-8") -> IO[Any]:
        """A new, independent reader ("rb" or "r")."""
        if mode not in ("rb", "r"):
            raise StreamlitAPIException(
                f'A StoredUploadedFile opens as "rb" or "r", not {mode!r}.',
                error_id="storage-mode-invalid",
            )
        return _open(self._client, self._path, mode, encoding)

    def presign(self, expires: int = 3600) -> str:
        """A URL that lets its bearer read the object for `expires` seconds."""
        return _call(self._client.presign, self._path, int(expires))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, StoredUploadedFile) and other.file_id == self.file_id

    def __hash__(self) -> int:
        return hash(self.file_id)

    def __repr__(self) -> str:
        return (
            f"StoredUploadedFile(file_id={self.file_id!r}, name={self.name!r}, "
            f"type={self.type!r}, size={self.size!r}, url={self.url!r})"
        )

    def __reduce__(self) -> tuple[Any, ...]:
        # As a reference, without the credentials of a connection.
        urls = self._file_urls._fields() if self._file_urls is not None else None
        return (
            _restore_stored,
            (
                self.file_id,
                self.name,
                self.type,
                self.size,
                self.url,
                self._digest,
                urls,
            ),
        )


def _restore_stored(
    file_id: str,
    name: str,
    type_: str,
    size: int,
    url: str,
    digest: str,
    urls: Any = None,
) -> StoredUploadedFile:
    from blitnoi._files import FileURLs  # noqa: PLC0415 (import cycle)

    root, path = _split(url)
    file_urls = FileURLs(*urls) if urls else None
    return StoredUploadedFile(
        file_id, name, type_, size, _client(root), path, digest, file_urls
    )


class _Objects:
    """The operations of a location, on paths relative to it."""

    def _root(self) -> _blitnoi.StorageClient:
        raise NotImplementedError

    def _cache_name(self) -> str:
        # The location, not a connection's name: two connections of one name
        # may reach different buckets.
        import hashlib  # noqa: PLC0415

        return hashlib.blake2b(self._root().url.encode(), digest_size=8).hexdigest()

    def location(self, path: str = "") -> StorageLocation:
        """The location of `path` under this one, for `destination` and
        exports."""
        return StorageLocation(self._root().join(path))

    def file(self, path: str) -> StoredObject:
        return StoredObject(self._root(), path)

    def read(
        self,
        path: str,
        *,
        input_format: str | None = None,
        ttl: float | datetime.timedelta | str | None = None,
    ) -> Any:
        """The object's content: bytes, or with `input_format` ("csv",
        "parquet", "json", "jsonl", "text") a DataFrame or a string. With
        `ttl`, the result is cached with `st.cache_data`."""
        if ttl is None:
            return _parse(_call(self._root().read, path), input_format)
        from blitnoi._caching import cache_data  # noqa: PLC0415 (import cycle)

        root = self._root()

        def _read(path: str, input_format: str | None) -> Any:
            return _parse(_call(root.read, path), input_format)

        ttl_name = str(ttl).replace(".", "_").replace(" ", "_")
        _read.__qualname__ = f"{_read.__qualname__}_{self._cache_name()}_{ttl_name}"
        return cache_data(show_spinner=False, ttl=ttl)(_read)(path, input_format)

    def open(self, path: str, mode: str = "rb", *, encoding: str = "utf-8") -> IO[Any]:
        """A file object that reads by ranges ("rb", "r") or writes by parts
        ("wb", "w"). A `with` block that raises discards what it wrote."""
        return _open(self._root(), path, mode, encoding)

    def write(self, path: str, data: Any) -> StoredObject:
        """Writes bytes, str, a path or a readable file object, streaming
        from files."""
        _write(self._root(), path, data)
        return StoredObject(self._root(), path)

    def exists(self, path: str) -> bool:
        return _call(self._root().exists, path)

    def stat(self, path: str) -> ObjectInfo:
        return _info(self._root(), path)

    def list(self, prefix: str = "") -> builtins.list[StoredObject]:
        """The objects under `prefix`, a directory of this location."""
        root = self._root()
        return [StoredObject(root, path) for path in _call(root.list, prefix)]

    def delete(self, path: str) -> None:
        _call(self._root().delete, path)

    def url(self, path: str, *, expires: int = 3600) -> str:
        """A URL that lets its bearer read the object for `expires` seconds,
        for stores that can sign."""
        return _call(self._root().presign, path, int(expires))


class StorageLocation(_Objects):
    """Blitnoï extension: a store, a bucket and a prefix, with the
    credentials to reach them."""

    def __init__(self, client: _blitnoi.StorageClient) -> None:
        self._client = client

    def _root(self) -> _blitnoi.StorageClient:
        return self._client

    @property
    def location_url(self) -> str:
        """The location's URL, without credentials."""
        return self._client.url

    def __repr__(self) -> str:
        return f"StorageLocation(url={self.location_url!r})"


class StorageConnection(BaseConnection[_blitnoi.StorageClient], _Objects):
    """Blitnoï extension: a connection to a storage location, made with
    ``st.connection(name, type=StorageConnection)`` from the
    ``[connections.<name>]`` table of ``secrets.toml`` and the arguments of
    ``st.connection``: ``url``, and for S3 ``access_key_id``,
    ``secret_access_key``, ``session_token``, ``region`` and ``endpoint``.
    Settings left out come from the provider's environment."""

    def _connect(self, **kwargs: Any) -> _blitnoi.StorageClient:
        settings = {**self._secrets.to_dict(), **kwargs}
        location = settings.pop("url", None)
        if not location:
            raise StreamlitAPIException(
                f'StorageConnection "{self._connection_name}" needs a url: set it in '
                f"[connections.{self._connection_name}] of secrets.toml, or pass it "
                "to st.connection.",
                error_id="storage-location-invalid",
            )
        unknown = sorted(set(settings) - set(_CREDENTIAL_KEYS) - set(_LOCATION_KEYS))
        if unknown:
            raise StreamlitAPIException(
                f'StorageConnection "{self._connection_name}" does not take '
                f"{', '.join(unknown)}.",
                error_id="storage-location-invalid",
            )
        parameters = [
            f"{key}={settings[key]}"
            for key in _LOCATION_KEYS
            if settings.get(key) and f"{key}=" not in location
        ]
        if parameters:
            location += ("&" if "?" in location else "?") + "&".join(parameters)
        return _client(location, **{key: settings.get(key) for key in _CREDENTIAL_KEYS})

    def _root(self) -> _blitnoi.StorageClient:
        return self._instance

    @property
    def location_url(self) -> str:
        """The connection's location URL, without credentials."""
        return self._instance.url

    def __repr__(self) -> str:
        return (
            f"StorageConnection(name={self._connection_name!r}, "
            f"url={self.location_url!r})"
        )


# Functions on URLs, with the credentials of each provider's environment.

_LOCATIONS: dict[str, StorageLocation] = {}


def _location(url: str) -> tuple[StorageLocation, str]:
    root, path = _split(url)
    location = _LOCATIONS.get(root)
    if location is None:
        location = _LOCATIONS[root] = StorageLocation(_client(root))
    return location, path


def read(
    url: str,
    *,
    input_format: str | None = None,
    ttl: float | datetime.timedelta | str | None = None,
) -> Any:
    """Blitnoï extension: the content of the object at `url` (see
    `StorageConnection.read`)."""
    location, path = _location(url)
    return location.read(path, input_format=input_format, ttl=ttl)


def open(url: str, mode: str = "rb", *, encoding: str = "utf-8") -> IO[Any]:  # noqa: A001
    """Blitnoï extension: a file object on the object at `url`."""
    location, path = _location(url)
    return location.open(path, mode, encoding=encoding)


def write(url: str, data: Any) -> StoredObject:
    """Blitnoï extension: writes `data` at `url`."""
    location, path = _location(url)
    return location.write(path, data)


def exists(url: str) -> bool:
    """Blitnoï extension: whether an object is at `url`."""
    location, path = _location(url)
    return location.exists(path)


def stat(url: str) -> ObjectInfo:
    """Blitnoï extension: the size, type, time and ETag of the object at `url`."""
    location, path = _location(url)
    return location.stat(path)


def list(url: str) -> builtins.list[StoredObject]:  # noqa: A001
    """Blitnoï extension: the objects under `url`, a directory."""
    location, path = _location(url)
    return location.list(path)


def delete(url: str) -> None:
    """Blitnoï extension: deletes the object at `url`."""
    location, path = _location(url)
    location.delete(path)


def file(url: str) -> StoredObject:
    """Blitnoï extension: a reference to the object at `url`."""
    location, path = _location(url)
    return location.file(path)


def url(url: str, *, expires: int = 3600) -> str:
    """Blitnoï extension: a presigned URL to read the object at `url`."""
    location, path = _location(url)
    return location.url(path, expires=expires)
