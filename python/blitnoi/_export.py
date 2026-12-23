# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Static snapshots of an app page, a Blitnoï extension
(docs/specs/speci_issue_611.md): the page as the app showed it, which any
static web server serves, with no Python and no app server.

The frontend installs a rendering-only Snapshot through the same reducer as
a live page. Exports package their media and disable server interactions.
A folder loads `data/protos.pb` from the export's own folder; standalone
HTML embeds it alongside the required modules and assets.
"""

from __future__ import annotations

import base64
import gzip
import io
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import zipfile
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote

from google.protobuf import unknown_fields

from blitnoi import _blitnoi, _json, _report
from blitnoi.errors import StreamlitAPIException
from blitnoi.proto.Alert_pb2 import Alert
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg, ForwardMsgList
from blitnoi.proto.Navigation_pb2 import Navigation

FORMATS = ("site", "zip", "html", "pdf", "png", "xlsx")
# The formats a browser renders (docs/specs/speci_issue_11832.md).
RENDERED = ("pdf", "png")
# Where the snapshot's data sits, under its folder.
DATA = "data"
_SIDEBAR = 1
_PLACEHOLDER = "snapshot"
COMPONENT_WARNING = "This custom component cannot be shown in a snapshot."
# Blitnoï's field of `ForwardMsg` that carries a run's operations on browser
# storage (docs/specs/speci_issue_5105.md, FR-12): a snapshot has no session,
# so it shows the page as it was, and writes nothing in the browser.
_CLIENT_STORAGE_FIELD = 1003
CLIENT_STORAGE_WARNING = (
    "This page used browser storage (bn.ext.local_storage or bn.ext.cookies): "
    "the snapshot shows it as it was, and writes nothing in the browser."
)
_COMPONENTS = frozenset({"component_instance", "bidi_component"})
# The component of an arrangeable grid (docs/specs/speci_issue_11101.md,
# FR-10), whose name `blitnoi.ext.grid.COMPONENT` also gives.
_GRID_COMPONENT = "blitnoi.grid"
# Messages that make no sense without a server.
_LEFT_OUT = frozenset(
    {
        "file_urls_response",
        "heartbeat_ack",
        "backend_operation_response",
        "auth_redirect",
        "auto_rerun",
        "stop_auto_rerun",
        "page_profile",
    }
)
_MEDIA_URL = re.compile(rb"/media/[A-Za-z0-9_.-]+")
_STATIC_URL = re.compile(rb"/app/static/[A-Za-z0-9_./%+~-]+")
_REMOTE_URL = re.compile(rb"https?://([A-Za-z0-9.-]+)(/[\x21-\x7e]*)?")
# The zip's entries all have this date, so that the same page gives the same
# bytes.
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
_SCRIPT = """<script>
      // A Blitnoï snapshot (docs/specs/speci_issue_611.md): the frontend's
      // static mode replays data/protos.pb, from this snapshot's folder only.
      (function () {
        var id = location.pathname.replace(/[^/]*$/, "").replace(/^\\/+/, "") + "data";
        var params = new URLSearchParams(location.search);
        if (params.get("staticAppId") !== id) {
          params.set("staticAppId", id);
          history.replaceState(
            history.state, "", location.pathname + "?" + params.toString() + location.hash
          );
        }
        try {
          localStorage.setItem("stStaticAssetUrl", location.origin);
        } catch (error) {
          var fetchFirst = window.fetch;
          window.fetch = function (input, init) {
            var url = typeof input === "string" ? input : input && input.url;
            if (url === "https://data.streamlit.io/static.json") {
              return Promise.resolve(new Response(
                JSON.stringify({ static_url: location.origin }),
                { headers: { "Content-Type": "application/json" } }
              ));
            }
            return fetchFirst.apply(this, arguments);
          };
        }
      })();
    </script>"""


SIGN_IN_WARNING = (
    "The script sent its viewer to sign in, as bn.ext.auth.require() does, and "
    "stopped there: an export runs the script with no viewer."
)


@dataclass
class Snapshot:
    """A page, ready to write: its messages, the files they refer to, and
    what the snapshot cannot hold."""

    protos: bytes
    files: dict[str, bytes] = field(default_factory=dict)
    replaced_components: int = 0
    hosts: list[str] = field(default_factory=list)
    page_name: str = ""
    # Whether the page's runs wrote in the browser, which the snapshot
    # leaves out.
    used_client_storage: bool = False
    # Whether a run sent the viewer to sign in, as bn.ext.auth.require()
    # does for the viewer an export does not have.
    sent_to_sign_in: bool = False
    # The dataframes the report layout cut (docs/specs/speci_issue_11832.md,
    # FR-4): their rank on their page, the rows shown, the rows they had,
    # and their page's name.
    cuts: list[tuple[int, int, int, str]] = field(default_factory=list)
    # The names of the app's pages a snapshot holds, when it holds several
    # (docs/specs/speci_issue_11832.md, FR-19).
    page_names: list[str] = field(default_factory=list)
    # A rendered export's sheets, or its pixels; a workbook's sheets.
    pages: int | None = None
    pixels: tuple[int, int] | None = None
    sheets: int | None = None
    # The rows of each lazy dataframe, by its delta path, when it holds
    # fewer (docs/specs/speci_issue_12325.md, FR-6).
    row_counts: dict[tuple[int, ...], int] = field(default_factory=dict)
    # What a workbook could not hold (docs/specs/speci_issue_12325.md, FR-8).
    workbook_warnings: list[str] = field(default_factory=list)
    # Values captured atomically with the last complete in-app page.
    widgets: bytes | None = None


def format_of(path: str | os.PathLike[str], format: str | None) -> str:  # noqa: A002
    """The format asked for, or the one the path's name implies."""
    if format is None:
        suffix = Path(path).suffix.lower()
        format = {  # noqa: A001
            ".zip": "zip",
            ".html": "html",
            ".htm": "html",
            ".pdf": "pdf",
            ".png": "png",
            ".xlsx": "xlsx",
        }.get(suffix, "site")
    if format not in FORMATS:
        raise StreamlitAPIException(
            "`format` must be one of 'site', 'zip', 'html', 'pdf', 'png', "
            f"'xlsx', not {format!r}.",
            error_id="export-invalid-format",
        )
    return format


def snapshot(
    messages: list[ForwardMsg],
    *,
    script_path: str | None,
    sidebar: bool = True,
    report: bool = False,
    max_rows: int = 0,
    include_assets: bool = True,
) -> Snapshot:
    """The snapshot of the page these messages made; the page's script,
    whose `static/` folder the app serves, is the one they name when
    `script_path` is None. `report` rewrites it into the report layout of a
    PDF or PNG (docs/specs/speci_issue_11832.md, FR-4), its dataframes cut to
    `max_rows` rows, 0 for all; lazy dataframes load that many rows at most
    in any case. Workbook exports can omit asset collection because all cell
    values are carried by the messages."""
    if not messages:
        raise StreamlitAPIException(
            "There is no page to export yet: the app has not completed a run.",
            error_id="export-no-page",
        )
    replayed = ForwardMsgList()
    replaced = 0
    page_name = ""
    used_client_storage = False
    sent_to_sign_in = False
    cuts: list[tuple[int, int, int, str]] = []
    row_counts: dict[tuple[int, ...], int] = {}
    dataframes = 0
    for message in messages:
        kind = message.WhichOneof("type")
        sent_to_sign_in |= kind == "auth_redirect"
        if kind in _LEFT_OUT:
            continue
        # Build the private copy in its final container: append(message)
        # would deep-copy it again, including large Arrow payloads.
        copy = replayed.messages.add()
        copy.CopyFrom(message)
        _offline_media_urls(copy)
        used_client_storage |= _without_client_storage(copy)
        # The run's identity, which the start and the finish of a run carry
        # in their metadata since Streamlit 1.67, is the same in every export.
        if copy.HasField("metadata") and copy.metadata.HasField("run"):
            copy.metadata.run.script_run_id = _PLACEHOLDER
        if kind == "new_session":
            page_name = _page_name(copy)
            if script_path is None:
                script_path = copy.new_session.main_script_path
            _hide_the_server(copy)
        elif kind == "delta":
            if not sidebar and copy.metadata.delta_path[:1] == [_SIDEBAR]:
                del replayed.messages[-1]
                continue
            if report and copy.delta.WhichOneof("type") == "add_block":
                _report.rewrite_block(copy.delta.add_block)
            if copy.delta.WhichOneof("type") == "new_element":
                element = copy.delta.new_element
                if (
                    element.WhichOneof("type") == "bidi_component"
                    and element.bidi_component.component_name == _GRID_COMPONENT
                ):
                    # A grid's handles: the snapshot keeps the layout the
                    # tiles' styles give, and nothing moves them.
                    element.ClearField("bidi_component")
                    element.empty.SetInParent()
                elif element.WhichOneof("type") in _COMPONENTS:
                    element.ClearField(element.WhichOneof("type"))
                    element.alert.body = COMPONENT_WARNING
                    element.alert.format = Alert.WARNING
                    replaced += 1
                elif element.WhichOneof("type") == "dataframe":
                    total = None
                    if element.dataframe.HasField("lazy_data"):
                        total = _embed_rows(element.dataframe, max_rows)
                        if total is not None:
                            row_counts[tuple(copy.metadata.delta_path)] = total
                    if report:
                        dataframes += 1
                        total = _report.as_table(element, max_rows, total)
                        if max_rows and total > max_rows:
                            cuts.append((dataframes, max_rows, total, ""))
        elif (
            kind == "navigation"
            and not sidebar
            and copy.navigation.position == Navigation.SIDEBAR
        ):
            copy.navigation.position = Navigation.HIDDEN
    _end_the_run(replayed)
    protos = replayed.SerializeToString(deterministic=True)
    files = {}
    hosts = []
    if include_assets:
        files = _files(protos, Path(script_path or ".").parent)
        hosts = sorted(
            {
                host.decode()
                for host, path in _REMOTE_URL.findall(protos)
                # A schema's URL names it; nothing loads it.
                if not path.startswith(b"/schema/")
            }
        )
    return Snapshot(
        protos,
        files,
        replaced,
        hosts,
        page_name,
        used_client_storage,
        sent_to_sign_in,
        [(rank, shown, total, page_name) for rank, shown, total, _ in cuts],
        row_counts=row_counts,
    )


def _end_the_run(replayed: ForwardMsgList) -> None:
    """Ends the page with the status of a finished run: the page a session
    keeps stops at `script_finished`, before it, and the frontend would show
    the run as going on, which a renderer waits for the end of
    (docs/specs/speci_issue_11832.md, FR-10)."""
    last = None
    for message in replayed.messages:
        if message.WhichOneof("type") == "session_status_changed":
            last = message
    if last is None or not last.session_status_changed.script_is_running:
        return
    status = replayed.messages.add()
    status.session_status_changed.CopyFrom(last.session_status_changed)
    status.session_status_changed.script_is_running = False


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, at
        shift += 7


def _without_client_storage(message: ForwardMsg) -> bool:
    """Drops the operations on browser storage `message` carries, which
    Streamlit's messages know only as an unknown field; returns whether it
    carried any."""
    if not any(
        known.field_number == _CLIENT_STORAGE_FIELD
        for known in unknown_fields.UnknownFieldSet(message)
    ):
        return False
    encoded = message.SerializeToString()
    kept = bytearray()
    at = 0
    while at < len(encoded):
        start = at
        key, at = _varint(encoded, at)
        wire_type = key & 7
        if wire_type == 0:
            _, at = _varint(encoded, at)
        elif wire_type == 1:
            at += 8
        elif wire_type == 2:
            length, at = _varint(encoded, at)
            at += length
        elif wire_type == 5:
            at += 4
        else:
            raise ValueError(f"unexpected wire type {wire_type}")
        if key >> 3 != _CLIENT_STORAGE_FIELD:
            kept += encoded[start:at]
    message.ParseFromString(bytes(kept))
    return True


def _embed_rows(dataframe: Any, limit: int = 0) -> int | None:
    """A lazy dataframe with its rows, all of them or the first `limit`, as
    an eager one: a snapshot has no server to ask for them. Returns how many
    rows it has, when its source knows."""
    from blitnoi import _dataframe_util, _lazy_dataframe  # noqa: PLC0415

    source = _lazy_dataframe.source_manager.source(dataframe.lazy_data.source_id)
    if source is None:
        return None
    rows = source.row_count
    wanted = rows if rows is not None else sys.maxsize
    if limit:
        # One more than the limit tells a cut table from a whole one.
        wanted = min(wanted, limit + 1)
    table = source.load_rows(0, wanted)
    dataframe.arrow_data.data = _dataframe_util.arrow_table_bytes(table)
    dataframe.ClearField("lazy_data")
    return rows if rows is not None else table.num_rows


def _page_name(message: ForwardMsg) -> str:
    session = message.new_session
    for page in session.app_pages:
        if page.page_script_hash == session.page_script_hash and page.page_name:
            return cast("str", page.page_name)
    # The main page of an app without pages goes by its script's name.
    return Path(session.main_script_path).stem


def _hide_the_server(message: ForwardMsg) -> None:
    """Leaves out what the page's messages tell of the server."""
    session = message.new_session
    session.main_script_path = Path(session.main_script_path).name
    session.initialize.session_id = _PLACEHOLDER
    user = session.initialize.user_info
    user.installation_id = ""
    user.installation_id_v3 = ""
    user.installation_id_v4 = ""
    environment = session.initialize.environment_info
    environment.python_version = ""
    environment.server_os = ""


def _offline_media_urls(message: Any) -> None:
    """Flatten scoped media URLs and remove their live access proofs for export."""

    def local(url: str) -> str:
        match = re.fullmatch(
            r"/media/[A-Za-z0-9_-]+/([a-f0-9]{64}(?:\.[A-Za-z0-9_.-]+)?)(?:\?[^\s]*)?",
            url,
        )
        return f"/media/{match[1]}" if match else url

    for descriptor, value in message.ListFields():
        if descriptor.type == descriptor.TYPE_STRING:
            if descriptor.is_repeated:
                for index, url in enumerate(value):
                    value[index] = local(url)
            else:
                setattr(message, descriptor.name, local(value))
        elif (
            descriptor.type == descriptor.TYPE_MESSAGE
            and not descriptor.message_type.GetOptions().map_entry
        ):
            for child in value if descriptor.is_repeated else [value]:
                _offline_media_urls(child)


def _files(protos: bytes, script_directory: Path) -> dict[str, bytes]:
    """The media and static files the page refers to, by their path under
    the snapshot's data."""
    files = {}
    for url in sorted(set(_MEDIA_URL.findall(protos))):
        name = url[len(b"/media/") :].decode()
        found = _blitnoi.media_file(name.split(".", 1)[0])
        if found is not None:
            files[f"media/{name}"] = found[0]
    static = (script_directory / "static").resolve()
    for url in sorted(set(_STATIC_URL.findall(protos))):
        relative = url[len(b"/app/static/") :].decode()
        path = (static / unquote(relative)).resolve()
        if path.is_relative_to(static) and path.is_file():
            files[f"app/static/{relative}"] = path.read_bytes()
    return files


def _frontend() -> Path:
    """The frontend an export carries, which installs a Snapshot."""
    from blitnoi.cli import (  # noqa: PLC0415 (import cycle)
        _MISSING_FRONTEND,
        _SESSION_FRONTEND_DIR,
    )

    frontend = Path(_SESSION_FRONTEND_DIR)
    try:
        build = _json.loads((frontend / "BUILD.json").read_bytes())
    except (OSError, ValueError):
        build = None
    if not isinstance(build, dict) or build.get("snapshot_format") != 1:
        raise SystemExit(_MISSING_FRONTEND.format(frontend))
    return frontend


def _entries(page: Snapshot) -> dict[str, bytes | Path]:
    """The files of the snapshot, by their path in it."""
    frontend = _frontend()
    index = (frontend / "index.html").read_text(encoding="utf-8")
    # The bundle's files as they are, but the page, which gets the script.
    entries: dict[str, bytes | Path] = {
        path.relative_to(frontend).as_posix(): path
        for path in sorted(frontend.rglob("*"))
        if path.is_file() and path != frontend / "index.html"
    }
    index = index.replace(
        "<head>", '<head><meta name="blitnoi-snapshot-format" content="1">', 1
    )
    entries["index.html"] = index.replace(
        "<head>", f"<head>\n    {_SCRIPT}", 1
    ).encode()
    entries[f"{DATA}/protos.pb"] = _blitnoi.render_snapshot(page.protos, page.widgets)
    for name, content in page.files.items():
        entries[f"{DATA}/{name}"] = content
    return entries


def _zip(entries: dict[str, bytes | Path], target: Any) -> None:
    """The entries in a zip file, in a fixed order, with fixed dates."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(entries):
            content = entries[name]
            info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(
                info, content.read_bytes() if isinstance(content, Path) else content
            )


def to_bytes(
    page: Snapshot,
    format: str = "zip",  # noqa: A002
    options: Any = None,
    *,
    remote: bool = True,
) -> bytes:
    """The snapshot as the bytes of a zip file, of a single HTML file, or of
    a PDF or PNG with the render `options` (docs/specs/speci_issue_11832.md);
    `remote` lets the renderer fetch what is outside the snapshot."""
    if format == "html":
        return _html(page)
    if format == "xlsx":
        from blitnoi import _workbook  # noqa: PLC0415

        return _workbook.write(page)
    if format in RENDERED:
        from blitnoi import _render  # noqa: PLC0415

        rendered = _render.render(
            _entries(page),
            format,
            options or _render.DEFAULTS,
            remote=remote,
        )
        page.pages, page.pixels = rendered.pages, rendered.pixels
        return rendered.data
    buffer = io.BytesIO()
    _zip(_entries(page), buffer)
    return buffer.getvalue()


# What the page of a site says of itself, in `_SCRIPT`.
_SITE_MARKER = "// A Blitnoï snapshot"


def _is_site(path: Path) -> bool:
    """Whether `path` holds a site an export wrote."""
    index = path / "index.html"
    try:
        return (
            index.is_file()
            and (path / DATA / "protos.pb").is_file()
            and _SITE_MARKER in index.read_text(encoding="utf-8", errors="replace")
        )
    except OSError:
        return False


def check_replaceable(output: Path, format: str) -> None:  # noqa: A002
    """Raises unless the existing `output` is what an export of `format`
    writes: `--force` replaces a snapshot, never a folder or a file the user
    keeps for something else (`-o . --force` would remove the project)."""
    output = Path(output)
    if not (output.exists() or output.is_symlink()):
        return
    if format == "site":
        if output.is_symlink() or not output.is_dir():
            what = "a link" if output.is_symlink() else "a file"
            raise StreamlitAPIException(
                f"{output} is {what}, not a site that an export wrote: --force "
                "replaces one of those only. Name another output.",
                error_id="export-output-not-replaceable",
            )
        if not _is_site(output):
            raise StreamlitAPIException(
                f"{output} is not a site that an export wrote: --force replaces "
                "one of those only, not a folder of yours. Name another output.",
                error_id="export-output-not-replaceable",
            )
    elif output.is_dir() and not output.is_symlink():
        raise StreamlitAPIException(
            f"{output} is a folder, which a {format} export does not replace. "
            "Name a file.",
            error_id="export-output-not-replaceable",
        )


def write(
    page: Snapshot,
    output: Path,
    format: str,  # noqa: A002
    options: Any = None,
) -> int:
    """Writes the snapshot, replacing `output` when it is an export's;
    returns its size in bytes."""
    output = Path(output)
    check_replaceable(output, format)
    if format == "xlsx":
        from blitnoi import _workbook  # noqa: PLC0415

        # Close the ZIP archive successfully before publishing the workbook.
        with tempfile.TemporaryDirectory(dir=output.parent) as directory:
            staged = Path(directory) / "workbook.xlsx"
            _workbook.write_to(page, staged)
            size = staged.stat().st_size
            staged.replace(output)
            return size
    partial = output.with_name(f".{output.name}.partial-{os.getpid()}")
    _remove(partial)
    if format in {"html", *RENDERED}:
        partial.write_bytes(to_bytes(page, format, options))
        size = partial.stat().st_size
    elif format == "zip":
        _zip(_entries(page), partial)
        size = partial.stat().st_size
    else:
        size = 0
        for name, content in _entries(page).items():
            target = partial / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, Path):
                shutil.copyfile(content, target)
            else:
                target.write_bytes(content)
            size += target.stat().st_size
    _remove(output)
    partial.rename(output)
    return size


# The types of the objects that hold a whole snapshot.
_CONTENT_TYPES = {
    "zip": "application/zip",
    "html": "text/html; charset=utf-8",
    "pdf": "application/pdf",
    "png": "image/png",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


@dataclass(frozen=True)
class StoreOutput:
    """An export's output in a store (Blitnoï extension,
    docs/specs/speci_issue_10827.md, FR-14): the location's client, the
    object's path or the site's prefix in it, the format, and the URL,
    without credentials."""

    client: Any
    path: str
    format: str
    url: str


def store_output(path: Any, format: str | None) -> StoreOutput | None:  # noqa: A002
    """`path` as an output in a store: a location URL, a `StorageLocation`
    or a `StorageConnection`; None for a local path."""
    from blitnoi.ext import storage  # noqa: PLC0415 (import cycle)

    if isinstance(path, (storage.StorageLocation, storage.StorageConnection)):
        client, key = path._root(), ""
    elif isinstance(path, str) and "://" in path:
        root, key = storage._split(path)
        client = storage._client(root)
    else:
        return None
    kind = format_of(key, format)
    url = client.url_of(key) if key else client.url
    if kind == "site":
        # --force replaces the objects under the prefix: never a bucket's.
        if not storage._split(url)[1].strip("/"):
            raise StreamlitAPIException(
                f"A site is written under a prefix, not at the root of {url}: "
                "add one, as in s3://bucket/site/.",
                error_id="export-invalid-output",
            )
    elif not key or key.endswith("/"):
        raise StreamlitAPIException(
            f"A {kind} export is one object: name it in the URL, as in "
            f"s3://bucket/report.{kind}.",
            error_id="export-invalid-output",
        )
    return StoreOutput(client, key, kind, url)


def _listed(output: StoreOutput) -> set[str]:
    """The objects under a site's prefix."""
    from blitnoi.ext import storage  # noqa: PLC0415 (import cycle)

    try:
        return set(storage._call(output.client.list, output.path.strip("/")))
    except storage.ObjectNotFoundError:
        return set()


def store_exists(output: StoreOutput) -> bool:
    """Whether the object is there, or the site's prefix holds objects."""
    from blitnoi.ext import storage  # noqa: PLC0415 (import cycle)

    if output.format != "site":
        return cast("bool", storage._call(output.client.exists, output.path))
    return bool(_listed(output))


def max_rows_of(format: str, options: Any) -> int:  # noqa: A002
    """The rows a page's dataframes keep: those of the report layout, and
    Excel's limit for a workbook, which a lazy dataframe then loads at most;
    0 for all."""
    if format == "xlsx":
        from blitnoi import _workbook  # noqa: PLC0415

        return _workbook.EXCEL_ROWS
    if options is not None and options.layout == "report":
        return cast("int", options.max_rows)
    return 0


def write_to_store(page: Snapshot, output: StoreOutput, options: Any = None) -> int:
    """Writes the snapshot to its store, replacing what is there: an object,
    or a site's objects, the stale ones deleted once the new ones are
    written; returns its size in bytes."""
    from blitnoi.ext import storage  # noqa: PLC0415 (import cycle)

    client = output.client
    if output.format != "site":
        data = to_bytes(page, output.format, options)
        storage._call(client.write, output.path, data, _CONTENT_TYPES[output.format])
        return len(data)
    stale = _listed(output)
    prefix = output.path.strip("/")
    size = 0
    for name, content in _entries(page).items():
        path = f"{prefix}/{name}" if prefix else name
        data = content.read_bytes() if isinstance(content, Path) else content
        storage._call(client.write, path, data, mimetypes.guess_type(name)[0])
        size += len(data)
        stale.discard(path)
    for path in sorted(stale):
        storage._call(client.delete, path)
    return size


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def warn(page: Snapshot) -> None:
    """What the snapshot could not hold, and what it needs to show."""
    for _ in range(page.replaced_components):
        print(f"Warning: {COMPONENT_WARNING}", file=sys.stderr)
    if page.used_client_storage:
        print(f"Warning: {CLIENT_STORAGE_WARNING}", file=sys.stderr)
    if page.sent_to_sign_in:
        print(f"Warning: {SIGN_IN_WARNING}", file=sys.stderr)
    for warning in page.workbook_warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    for rank, shown, total, name in page.cuts:
        print(
            f'Warning: Dataframe {rank} of page "{name}" was cut to '
            f"{shown:,} of {total:,} rows (--max-rows).",
            file=sys.stderr,
        )
    if page.hosts:
        print(
            f"Viewing this snapshot needs access to: {', '.join(page.hosts)}.",
            file=sys.stderr,
        )


def export(
    messages: list[ForwardMsg],
    path: Any,
    *,
    script_path: str,
    format: str | None = None,  # noqa: A002
    sidebar: bool = True,
    render: dict[str, Any] | None = None,
    flags: bool = False,
    more_pages: list[list[ForwardMsg]] | None = None,
) -> tuple[Path | str, Snapshot, int]:
    """Writes the snapshot of the page these messages made to `path`, a
    local path or a location in a store, whose URL is then returned.
    `render` holds the options of a PDF or PNG, None for their defaults
    (docs/specs/speci_issue_11832.md, FR-3); `flags` names them as the
    command line does in errors. `more_pages` holds the messages of the
    app's other pages that follow in one PDF (FR-19)."""
    from blitnoi import _render  # noqa: PLC0415

    stored = store_output(path, format)
    kind = stored.format if stored is not None else format_of(Path(path), format)
    options = _render.options(kind, render or {}, flags=flags)
    if more_pages:
        check_several_pages(kind, flags=flags)
    report = options is not None and options.layout == "report"
    page = combine(
        [
            snapshot(
                page_messages,
                script_path=script_path,
                sidebar=sidebar and index == 0,
                report=report,
                max_rows=max_rows_of(kind, options),
                include_assets=kind != "xlsx",
            )
            for index, page_messages in enumerate([messages, *(more_pages or [])])
        ]
    )
    if kind == "xlsx":
        # Components do not contribute worksheets.
        page.replaced_components = 0
    if stored is not None:
        size = write_to_store(page, stored, options)
        warn(page)
        return stored.url, page, size
    output = Path(path)
    size = write(page, output, kind, options)
    warn(page)
    return output, page, size


# The key of the block that holds one page of several in a snapshot: the
# frontend gives the block the class `st-key-blitnoipage<n>`, before which
# the print stylesheet breaks the sheet (docs/specs/speci_issue_11832.md,
# FR-20).
PAGE_KEY = "blitnoipage"
# The containers a delta path starts with: the main area and the sidebar.
_MAIN = 0


def combine(snapshots: list[Snapshot]) -> Snapshot:
    """One snapshot of several pages of an app, one below the other: each
    page's main area in a block of its own, in order. The first page gives
    the session, the page's config, its sidebar and its dialogs; the others
    give their main areas (FR-19)."""
    from blitnoi._state import ID_PREFIX  # noqa: PLC0415

    if len(snapshots) == 1:
        return snapshots[0]
    lists = [ForwardMsgList.FromString(page.protos) for page in snapshots]
    first = lists[0].messages
    deltas = [index for index, message in enumerate(first) if message.HasField("delta")]
    last_delta = deltas[-1] if deltas else len(first) - 1
    script_hash = next(
        (
            message.new_session.page_script_hash
            for message in first
            if message.HasField("new_session")
        ),
        "",
    )
    combined = ForwardMsgList()

    def add(message: ForwardMsg) -> ForwardMsg:
        copy = combined.messages.add()
        copy.CopyFrom(message)
        if copy.HasField("navigation"):
            # Its links lead nowhere in a document.
            copy.navigation.position = Navigation.HIDDEN
        return copy

    for message in first[: last_delta + 1]:
        if not message.HasField("delta"):
            add(message)
    row_counts: dict[tuple[int, ...], int] = {}
    for rank, (page, listed) in enumerate(zip(snapshots, lists, strict=True)):
        block = combined.messages.add()
        block.metadata.delta_path[:] = [_MAIN, rank]
        block.metadata.active_script_hash = script_hash
        block.delta.add_block.vertical.SetInParent()
        block.delta.add_block.allow_empty = True
        block.delta.add_block.id = f"{ID_PREFIX}-page-{PAGE_KEY}{rank + 1}"
        for message in listed.messages:
            if not message.HasField("delta"):
                continue
            path = list(message.metadata.delta_path)
            if path[:1] == [_MAIN]:
                path = [_MAIN, rank, *path[1:]]
            elif rank:
                # The sidebar and the dialogs are the first page's.
                continue
            copy = add(message)
            copy.metadata.delta_path[:] = path
            copy.metadata.active_script_hash = script_hash
        for key, count in page.row_counts.items():
            moved = (_MAIN, rank, *key[1:]) if key[:1] == (_MAIN,) else key
            row_counts[moved] = count
    for message in first[last_delta + 1 :]:
        add(message)
    protos = combined.SerializeToString(deterministic=True)
    files: dict[str, bytes] = {}
    for page in snapshots:
        files.update(page.files)
    return Snapshot(
        protos,
        files,
        sum(page.replaced_components for page in snapshots),
        sorted({host for page in snapshots for host in page.hosts}),
        snapshots[0].page_name,
        any(page.used_client_storage for page in snapshots),
        any(page.sent_to_sign_in for page in snapshots),
        [cut for page in snapshots for cut in page.cuts],
        page_names=[page.page_name for page in snapshots],
        row_counts=row_counts,
    )


def kind_of(path: Any, format: str | None) -> str:  # noqa: A002
    """The format an export to `path` has."""
    stored = store_output(path, format)
    return stored.format if stored is not None else format_of(Path(path), format)


def check_several_pages(kind: str, *, flags: bool = False) -> None:
    """Several pages go in one PDF only (FR-19)."""
    if kind != "pdf":
        raise StreamlitAPIException(
            f"{'--page' if flags else '`pages`'} names several pages for the pdf "
            f"format only, not {kind}.",
            error_id="export-pages-format",
        )


def run_pages(at: Any, names: list[str]) -> list[list[ForwardMsg]]:
    """Runs each of the app's pages `names` in `at`, as a viewer going from
    one to the next would, and returns their messages; `at` has run once.
    The names are those of their URL paths, "" for the main page."""
    known = pages(at._last_messages)
    for name in names:
        if name not in known:
            listed = ", ".join(f'"{page}"' for page in known)
            raise StreamlitAPIException(
                f'No page named "{name}". Pages: {listed}.',
                error_id="export-unknown-page",
            )
    runs = []
    for name in names:
        at._page_hash = known[name]
        at.run()
        runs.append(list(at._last_messages))
    return runs


def pages(messages: list[Any]) -> dict[str, str]:
    """The app's pages, by the name of their URL path."""
    found: dict[str, str] = {}
    for message in messages:
        kind = message.WhichOneof("type")
        listed = (
            message.new_session.app_pages
            if kind == "new_session"
            else message.navigation.app_pages
            if kind == "navigation"
            else []
        )
        for page in listed:
            found[page.url_pathname] = page.page_script_hash
    return found


# The single HTML file: one file that opens from disk, or from an email.
#
# Browsers load no module and fetch nothing for a page opened from disk. So
# the file holds the bundle's modules, which a loader in it turns into blob:
# URLs: each relative import becomes a bare name, which an import map gives
# the module's blob, so that modules can import each other in any order; the
# bundle's media become data: URLs, and so do the page's. Vite's preload
# helper, which resolves a module's dependencies against its URL, asks the
# loader first. The loader answers the static mode's request for the page's
# messages itself. The modules of a kind of element the page does not show
# stay out, to keep the file small.

_JS_IMPORT = re.compile(r'(["`])\./([\w.$-]+\.js)\1')
_STATIC_IMPORT = re.compile(r'(?:from|import)\s*["`]\./([\w.$-]+\.js)["`]')
_DYNAMIC_IMPORT = re.compile(r'import\(\s*["`]\./([\w.$-]+\.js)["`]')
_ASSET_URL = re.compile(r'new URL\((["`])\.\./media/([^"`]+)\1,\s*import\.meta\.url\)')
_CSS_URL = re.compile(r'url\((["\']?)\.\./media/([^)"\']+)\1\)')
_ENTRY = re.compile(
    r'\s*<script type="module" crossorigin src="\./static/(js[\w-]*)/([^"]+)"></script>'
)
_STYLESHEET = re.compile(
    r'<link rel="stylesheet" crossorigin href="\./static/css/([^"]+)">'
)
# Every browser that runs the frontend reads woff2 fonts: the fallbacks in
# older formats are dead weight.
_FONT_FALLBACKS = re.compile(
    r'(format\("woff2"\))(?:,url\([^)]*\)format\("(?:woff|truetype)"\))+'
)
# Source Serif shows only the text of a theme that asks for a serif font.
_SERIF_FACES = re.compile(r"@font-face\{font-family:Source Serif;[^}]*\}")
_SERIF = re.compile(r"(?i)(?<!sans[- ])serif")
# Vite's preload helper, whatever name the minifier gave it ("var e=" or,
# in a chunk it shares with other modules, "hs=").
_PRELOAD_HELPER = re.compile(r"([\w$]+)=function\(e,t\)\{return new URL\(e,t\)\.href\}")
_PRELOAD_HELPER_ASKING = (
    r"\1=function(e,t){return window.__blitnoiURL(e)||new URL(e,t).href}"
)
# Since Streamlit 1.66, the helper tells a stylesheet by the end of its URL's
# path, where a blob: URL has none: its fragment, which the loader gives the
# name of the stylesheet, says it too.
_PRELOAD_STYLESHEET = re.compile(
    r"([\w$]+)=function\((\w)\)\{return \2\.pathname\.endsWith\(`\.css`\)\}"
)
_PRELOAD_STYLESHEET_BY_FRAGMENT = (
    r"\1=function(\2){return \2.pathname.endsWith(`.css`)||\2.hash.endsWith(`.css`)}"
)
# The modules only an element of these kinds needs, by the name of the
# module that shows it: whether the page needs them, from the kinds of its
# elements and its messages.
_FAMILIES: dict[str, Callable[[set[str | None], bytes], bool]] = {
    "PlotlyChart": lambda kinds, protos: "plotly_chart" in kinds,
    "DeckGlJsonChart": lambda kinds, protos: "deck_gl_json_chart" in kinds,
    "GraphVizChart": lambda kinds, protos: "graphviz_chart" in kinds,
    "EChartsChart": lambda kinds, protos: "echarts_chart" in kinds,
    # Markdown shows a `mermaid` code block as a diagram.
    "MermaidChart": lambda kinds, protos: b"mermaid" in protos,
}
_LOADER = """<script>
      // A Blitnoï snapshot in one file (docs/specs/speci_issue_611.md): the
      // loader turns the modules it holds into blob: URLs, and the
      // frontend's static mode replays the page's messages.
      (function () {
        var id = "snapshot";
        if (new URLSearchParams(location.search).get("staticAppId") !== id) {
          try {
            history.replaceState(history.state, "", "?staticAppId=" + id + location.hash);
          } catch (error) {
            location.search = "?staticAppId=" + id;
            return;
          }
        }
        function bytes(text) {
          return Uint8Array.from(atob(text), function (c) { return c.charCodeAt(0); });
        }
        var packed = document.getElementById("blitnoi-snapshot").textContent;
        new Response(new Blob([bytes(packed)]).stream().pipeThrough(new DecompressionStream("gzip")))
          .json()
          .then(function (files) {
            var urls = {}, imports = {};
            // The preload helper tells a stylesheet by the end of its URL,
            // which a fragment gives a blob: URL.
            Object.keys(files.css).forEach(function (name) {
              urls["../css/" + name] = URL.createObjectURL(
                new Blob([files.css[name]], { type: "text/css" })
              ) + "#" + name;
            });
            Object.keys(files.js).forEach(function (name) {
              var url = URL.createObjectURL(new Blob([files.js[name]], { type: "text/javascript" }));
              urls["./" + name] = urls["bnjs/" + name] = imports["bnjs/" + name] = url;
            });
            // A module left out, which only an element the page lacks needs.
            window.__blitnoiURL = function (dep) {
              if (urls[dep]) return urls[dep];
              if (!/^(\\.\\.?\\/|bnjs\\/)/.test(dep)) return undefined;
              return /\\.css$/.test(dep) ? "data:text/css,#left-out.css" : "data:text/javascript,";
            };
            var protos = bytes(files.protos);
            var fetchFirst = window.fetch;
            window.fetch = function (input, init) {
              var url = typeof input === "string" ? input : input && input.url;
              if (url && url.slice(-10) === "/protos.pb") {
                return Promise.resolve(new Response(protos));
              }
              if (url === "https://data.streamlit.io/static.json") {
                return Promise.resolve(new Response(
                  JSON.stringify({ static_url: id }),
                  { headers: { "Content-Type": "application/json" } }
                ));
              }
              return fetchFirst.apply(this, arguments);
            };
            try { localStorage.setItem("stStaticAssetUrl", id); } catch (error) {}
            var map = document.createElement("script");
            map.type = "importmap";
            map.textContent = JSON.stringify({ imports: imports });
            document.head.appendChild(map);
            var main = document.createElement("script");
            main.type = "module";
            main.textContent = 'import "bnjs/' + files.entry + '";';
            document.head.appendChild(main);
          });
      })();
    </script>"""


def _data_url(content: bytes, name: str) -> str:
    kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return f"data:{kind};base64,{base64.b64encode(content).decode()}"


def _replace_strings(message: Any, replace: Any) -> None:
    """Replaces, in a message and in those it holds, the strings `replace`
    changes."""
    for field_, value in message.ListFields():
        repeated = field_.is_repeated
        if field_.type == field_.TYPE_MESSAGE:
            if field_.message_type.GetOptions().map_entry:
                for key in list(value):
                    if isinstance(value[key], str):
                        value[key] = replace(value[key])
                    else:
                        _replace_strings(value[key], replace)
            elif repeated:
                for item in value:
                    _replace_strings(item, replace)
            else:
                _replace_strings(value, replace)
        elif field_.type == field_.TYPE_STRING:
            if repeated:
                for index, item in enumerate(value):
                    value[index] = replace(item)
            else:
                replaced = replace(value)
                if replaced != value:
                    setattr(message, field_.name, replaced)


def _needed_modules(
    modules: Collection[str],
    entry: str,
    protos: bytes,
    read_module: Callable[[str], str],
) -> set[str]:
    """The modules the page may load: all those the entry reaches, but for
    the modules of kinds of elements it does not show."""
    kinds = {
        message.delta.new_element.WhichOneof("type")
        for message in ForwardMsgList.FromString(protos).messages
        if message.HasField("delta") and message.delta.HasField("new_element")
    }
    left_out = {
        name
        for family, needed in _FAMILIES.items()
        if not needed(kinds, protos)
        for name in modules
        if name.startswith(f"{family}.")
    }
    kept: set[str] = set()
    todo = [entry]
    while todo:
        name = todo.pop()
        if name in kept or name in left_out:
            continue
        kept.add(name)
        text = read_module(name)
        todo += [
            found
            for found in _STATIC_IMPORT.findall(text) + _DYNAMIC_IMPORT.findall(text)
            if found in modules
        ]
    return kept


def _html(page: Snapshot) -> bytes:
    """The snapshot as one HTML file, which opens from disk."""
    frontend = _frontend()
    media = frontend / "static" / "media"
    page_files = {f"/{name}": content for name, content in page.files.items()}
    replayed = ForwardMsgList.FromString(page.protos)
    serif = False

    def replaced(text: str) -> str:
        nonlocal serif
        serif = serif or bool(_SERIF.search(text))
        return _data_url(page_files[text], text) if text in page_files else text

    for message in replayed.messages:
        _replace_strings(message, replaced)
    protos = replayed.SerializeToString(deterministic=True)
    index = (frontend / "index.html").read_text(encoding="utf-8")
    # The patched bundle's modules are in a folder of their own.
    found = _ENTRY.search(index)
    if found is None:
        raise RuntimeError("the frontend's index.html loads no entry module")
    directory, entry = found.groups()
    modules = {
        path.name: path
        for path in sorted((frontend / "static" / directory).glob("*.js"))
    }

    @cache
    def read_module(name: str) -> str:
        # Read each reachable module once, and never load excluded chunks.
        # This cache belongs to one export, so rebuilds cannot leave stale JS.
        return modules[name].read_text(encoding="utf-8")

    assets: dict[str, str] = {}

    def asset(name: str) -> str:
        if name not in assets:
            assets[name] = _data_url((media / name).read_bytes(), name)
        return assets[name]

    def rewired(text: str) -> str:
        text = _JS_IMPORT.sub(
            lambda match: (
                f"{match[1]}bnjs/{match[2]}{match[1]}"
                if match[2] in modules
                else match[0]
            ),
            text,
        )
        text = _ASSET_URL.sub(lambda match: f'new URL("{asset(match[2])}")', text)
        text = _PRELOAD_STYLESHEET.sub(_PRELOAD_STYLESHEET_BY_FRAGMENT, text)
        return _PRELOAD_HELPER.sub(_PRELOAD_HELPER_ASKING, text)

    def style(text: str) -> str:
        text = _FONT_FALLBACKS.sub(r"\1", text)
        if not serif:
            text = _SERIF_FACES.sub("", text)
        return _CSS_URL.sub(lambda match: f'url("{asset(match[2])}")', text)

    styles = {
        path.name: style(path.read_text(encoding="utf-8"))
        for path in sorted((frontend / "static" / "css").glob("*.css"))
    }
    inline = set(_STYLESHEET.findall(index))
    payload = {
        "entry": entry,
        "js": {
            name: rewired(read_module(name))
            for name in sorted(_needed_modules(modules, entry, protos, read_module))
        },
        # The page's own stylesheets are in it.
        "css": {name: text for name, text in styles.items() if name not in inline},
        "protos": base64.b64encode(
            _blitnoi.render_snapshot(protos, page.widgets)
        ).decode(),
    }
    packed = base64.b64encode(
        gzip.compress(_json.dumpb(payload, sort_keys=True), 9, mtime=0)
    ).decode()
    index = index.replace(
        "<head>", '<head><meta name="blitnoi-snapshot-format" content="1">', 1
    )
    index = _ENTRY.sub("", index)
    index = _STYLESHEET.sub(lambda match: f"<style>{styles[match[1]]}</style>", index)
    index = re.sub(r'\s*<link rel="modulepreload"[^>]*>', "", index)
    index = re.sub(r'\s*<link\s+rel="preload"[^>]*>', "", index)
    favicon = _data_url((frontend / "favicon.png").read_bytes(), "favicon.png")
    index = index.replace('href="./favicon.png"', f'href="{favicon}"')
    index = index.replace(
        "</head>",
        '    <script type="application/octet-stream" id="blitnoi-snapshot">'
        f"{packed}</script>\n    {_LOADER}\n  </head>",
        1,
    )
    # The notices of the bundle it redistributes (docs/specs/speci_issue_611.md,
    # C-6), which hold neither `<!--` nor `-->`.
    notices = (frontend / "NOTICES").read_text(encoding="utf-8")
    return f"<!--\n{notices}\n-->\n{index}".encode()
