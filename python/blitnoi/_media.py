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
# Parts adapted from Streamlit 1.66's `streamlit.elements.media`,
# `streamlit.elements.lib.image_utils` and `streamlit.elements.pyplot` for
# Blitnoï.
"""Media elements, with the signatures and rules of Streamlit 1.66:
`st.image`, `st.pyplot`, `st.audio` and `st.video`.

Their files go to the server, which keeps them in memory and serves them at
`/media/<id><extension>`, the URLs the elements carry, as Streamlit's media
file manager does. The ID is a hash of the file, as in Streamlit, so the
URLs are the same. Images are encoded with Pillow, as in Streamlit.
"""

from __future__ import annotations

import base64
import hashlib
import io
import logging
import mimetypes
import os
import re
import secrets
import threading
import urllib.parse
import uuid
import wave
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlparse

from blitnoi import _agent_spec, _alt, _blitnoi, _caching, _config
from blitnoi._caching import time_to_seconds
from blitnoi._commands import _check_width
from blitnoi._disk_files import DiskUploadedFile
from blitnoi._state import element_id
from blitnoi.components._registry import is_windows_unc_path
from blitnoi.deprecation_util import show_deprecation_warning
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitIncompatibleParametersError,
    StreamlitInvalidParameterTypeError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)
_MEDIA_ENDPOINT = "/media"
# As in Streamlit 1.67: an Arrow stream, which the agent API serves, has no
# extension whatever the platform's MIME tables say.
_PREFERRED_EXTENSIONS = {
    "audio/wav": ".wav",
    "text/vtt": ".vtt",
    "application/vnd.apache.arrow.stream": "",
}
# Larger files are hashed from their head, middle and tail.
_PARTIAL_HASH_THRESHOLD = 1_048_576
_PARTIAL_HASH_SAMPLE_SIZE = 65_536
_STATIC_SERVING_ENDPOINT = "/app/static/"
# Images wider than this are scaled down, unless given a width.
_MAXIMUM_CONTENT_WIDTH = 2 * 730
_WAV_BLOCK_SAMPLES = 32 * 1024
# Video.Type numbers.
_NATIVE, _YOUTUBE_IFRAME = 1, 2
_YOUTUBE_RE = r"^((https?://(?:www\.)?(?:m\.)?youtube\.com))/((?:oembed\?url=https?%3A//(?:www\.)youtube.com/watch\?(?:v%3D)(?P<video_id_1>[\w\-]{10,20})&format=json)|(?:attribution_link\?a=.*watch(?:%3Fv%3D|%3Fv%3D)(?P<video_id_2>[\w\-]{10,20}))(?:%26feature.*))|(https?:)?(\/\/)?((www\.|m\.)?youtube(-nocookie)?\.com\/((watch)?\?(app=desktop&)?(feature=\w*&)?v=|embed\/|v\/|e\/)|youtu\.be\/)(?P<video_id_3>[\w\-]{10,20})"
_SRT_VALIDATION_REGEX = r"\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}"
_SRT_CONVERSION_REGEX = r"(\d{2}:\d{2}:\d{2}),(\d{3})"
_SUBTITLE_ALLOWED_FORMATS = (".srt", ".vtt")
_TIMEDELTA_PARSE_ERROR_MESSAGE = (
    "Failed to convert '{param_name}' to a timedelta. "
    "Please use a string in a format supported by "
    "[Pandas Timedelta constructor]"
    "(https://pandas.pydata.org/docs/reference/api/pandas.Timedelta.html), "
    'e.g. `"10s"`, `"15 seconds"`, or `"1h23s"`. Got: {param_value}'
)
_DEFAULT_SAVEFIG_OPTIONS = {"bbox_inches": "tight", "dpi": 200, "format": "png"}
_SAVEFIG_KWARGS_DEPRECATION = """
Passing Matplotlib `savefig` keyword arguments to `st.pyplot` is
deprecated and will be removed in a future version.

`st.pyplot` already uses `bbox_inches="tight"` and `dpi=200` by
default. For other `savefig` options (for example `transparent=True`
or a custom `dpi`), save the figure yourself and display it with
`st.image`:

```python
import io

buf = io.BytesIO()
fig.savefig(buf, format="png", transparent=True, dpi=300)
st.image(buf)
```
"""
_USE_COLUMN_WIDTH_REMOVED_WARNING = (
    "`use_column_width` was removed and has no effect. "
    "Use `width='stretch'`, `width='content'`, or an integer pixel value instead."
)
_NOT_A_FIGURE_DETAIL = (
    "For a Matplotlib Axes, such as the one `DataFrame.plot()` returns, pass "
    "`ax.get_figure()`. For a Plotly figure, use `st.plotly_chart`."
)
_FIG_REQUIRED = """
Passing `None` is not supported because Matplotlib's global figure object
is not thread-safe.

Pass a figure explicitly:

```python
fig, ax = plt.subplots()
ax.scatter([1, 2, 3], [1, 2, 3])
# other plotting actions...
st.pyplot(fig)
```
"""


class MediaFileStorageError(Exception):
    """Raised when a media file cannot be read."""


def image(
    self: DeltaGenerator,
    image: Any,
    caption: str | list[str] | None = None,
    width: int | str = "content",
    clamp: bool = False,
    channels: str = "RGB",
    output_format: str = "auto",
    *,
    use_container_width: bool | None = None,
    link: str | None = None,
    use_column_width: Any = None,
    alt: str | Sequence[str | None] | None = None,
) -> DeltaGenerator:
    if use_column_width is not None:
        # Kept so that the calls from before 1.61 do not raise; the width
        # parameters decide.
        show_deprecation_warning(_USE_COLUMN_WIDTH_REMOVED_WARNING)
    if use_container_width is not None:
        _warn_use_container_width()
        if use_container_width is True:
            width = "stretch"
        elif not isinstance(width, int):
            width = "content"
    _check_width(width, allow_content=True)
    images = _marshall_images(
        self._get_delta_path_str(),
        image,
        caption,
        width,
        clamp,
        channels,
        output_format,
        alt,
    )
    if link and len(images) > 1:
        raise StreamlitAPIException(
            "The `link` parameter is only supported when displaying a single image. "
            f"You passed {len(images)} images.",
            error_id="image-link-requires-single-image",
        )
    delta = _blitnoi.image_list(images, link=link or "", width=width)
    return self._enqueue(
        delta,
        # st.image and st.pyplot both send an ImageList (Streamlit 1.67).
        agent_props=_describe_images(image, delta, link)
        if _agent_spec.is_recording()
        else None,
    )


def _describe_images(image: Any, delta: _blitnoi.Delta, link: str | None) -> Any:
    """Streamlit 1.67's description of `st.image`: one image as single
    values, several as parallel lists; `""` alt text is kept (decorative)."""
    from blitnoi import _agent_data  # noqa: PLC0415

    imgs = _agent_data.element_proto(delta).imgs
    several = isinstance(image, (list, set, tuple)) or (
        _qualified_type_name(image) == "numpy.ndarray" and len(image.shape) == 4
    )

    def as_authored(values: list[Any]) -> Any:
        if several:
            return values if any(value is not None for value in values) else None
        return values[0] if values else None

    return _agent_spec.element(
        "image",
        caption=as_authored([img.caption or None for img in imgs]),
        url=as_authored([img.url for img in imgs]),
        alt=as_authored([img.alt if img.HasField("alt") else None for img in imgs]),
        link=link,
    )


def pyplot(
    self: DeltaGenerator,
    fig: Any,
    clear_figure: bool = False,
    *,
    width: int | str = "stretch",
    use_container_width: bool | None = None,
    alt: str | None = None,
    **kwargs: Any,
) -> DeltaGenerator:
    if fig is None:
        raise StreamlitMissingRequiredParameterError(
            "fig", detail=_FIG_REQUIRED.strip()
        )
    # Told by what it does, so that Seaborn's grids pass.
    if not callable(getattr(fig, "savefig", None)):
        raise StreamlitInvalidParameterTypeError(
            "fig",
            type(fig).__name__,
            ["matplotlib.figure.Figure"],
            detail=_NOT_A_FIGURE_DETAIL,
        )
    if use_container_width is not None:
        _warn_use_container_width()
        width = "stretch" if use_container_width else "content"
    if kwargs:
        # Streamlit shows this deprecation in the app.
        from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)

        main_dg.warning(_SAVEFIG_KWARGS_DEPRECATION)
        _LOGGER.warning(_SAVEFIG_KWARGS_DEPRECATION)
    _check_width(width, allow_content=True)
    coordinates = self._get_delta_path_str()
    try:
        import matplotlib.pyplot as plt
    except ImportError as error:  # pragma: no cover
        raise ImportError("pyplot() command requires matplotlib") from error
    buffer = io.BytesIO()
    # pyplot's state is global: sessions draw one figure at a time.
    with _pyplot_lock:
        plt.ioff()
        fig.savefig(buffer, **{**_DEFAULT_SAVEFIG_OPTIONS, **kwargs})
        if clear_figure:
            fig.clf()
    payload = buffer.getvalue()
    stripped = payload.lstrip()
    is_svg = stripped.startswith(b"<svg") or (
        stripped.startswith(b"<?xml") and b"<svg" in stripped[:2048]
    )
    images = _marshall_images(
        coordinates,
        payload.decode("utf-8") if is_svg else buffer,
        None,
        width,
        clamp=False,
        channels="RGB",
        output_format="PNG",
        alt=alt,
    )
    delta = _blitnoi.image_list(images, link="", width=width)
    agent_props = None
    if _agent_spec.is_recording():
        from blitnoi import _agent_data  # noqa: PLC0415

        imgs = _agent_data.element_proto(delta).imgs
        # A bitmap by now, reported as st.image is: by its URL.
        agent_props = (
            _agent_spec.element(
                "pyplot",
                url=imgs[0].url if imgs else None,
                alt=next((img.alt for img in imgs if img.HasField("alt")), None),
            )
            if _agent_spec.ACTIVE
            else None
        )
    return self._enqueue(delta, agent_props=agent_props)


def audio(
    self: DeltaGenerator,
    data: Any,
    format: str = "audio/wav",  # noqa: A002
    start_time: Any = 0,
    *,
    sample_rate: int | None = None,
    end_time: Any = None,
    loop: bool = False,
    autoplay: bool = False,
    alt: str | None = None,
    width: int | str = "stretch",
) -> DeltaGenerator:
    start_time, end_time = _parse_start_time_end_time(start_time, end_time)
    _check_width(width, allow_content=False)
    is_numpy = _qualified_type_name(data) == "numpy.ndarray"
    if is_numpy and sample_rate is None:
        raise StreamlitMissingRequiredParameterError(
            "sample_rate", detail="Must be specified when `data` is a numpy array."
        )
    if not is_numpy and sample_rate is not None:
        _LOGGER.warning(
            "`sample_rate` will be ignored since data is not a numpy array.",
            stack_info=True,
        )
    coordinates = self._get_delta_path_str()
    _refuse_network_path(data)
    if isinstance(data, Path):
        data = str(data)
    if _is_remote_url(data):
        url = data
    else:
        if is_numpy and sample_rate is not None:
            data = _make_wav(data, sample_rate)
        url = _marshall_av_media(coordinates, data, format)
    alt = _alt.normalize_alt(alt)
    widget_id = ""
    if autoplay:
        widget_id = element_id(
            "audio",
            user_key=None,
            key_as_main_identity=False,
            dg=self,
            url=url,
            mimetype=format,
            start_time=start_time,
            sample_rate=sample_rate,
            end_time=end_time,
            loop=loop,
            autoplay=autoplay,
            alt=alt,
            width=width,
        )
    return self._enqueue(
        _blitnoi.audio(
            url,
            start_time=start_time,
            end_time=end_time or 0,
            loop_=loop,
            autoplay=autoplay,
            id=widget_id,
            width=width,
            alt=alt,
        ),
        # The registered media URL, which is what a client can act on.
        agent_props=(
            _agent_spec.element(
                "audio",
                url=url or None,
                alt=alt or None,
                format=format,
                start_time=start_time,
                end_time=end_time,
                loop=loop,
                autoplay=autoplay,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def video(
    self: DeltaGenerator,
    data: Any,
    format: str = "video/mp4",  # noqa: A002
    start_time: Any = 0,
    *,
    subtitles: Any = None,
    end_time: Any = None,
    loop: bool = False,
    autoplay: bool = False,
    muted: bool = False,
    alt: str | None = None,
    width: int | str = "stretch",
) -> DeltaGenerator:
    start_time, end_time = _parse_start_time_end_time(start_time, end_time)
    _check_width(width, allow_content=False)
    coordinates = self._get_delta_path_str()
    if start_time < 0 or (end_time is not None and end_time <= start_time):
        raise StreamlitAPIException(
            "Invalid start_time and end_time combination.",
            error_id="media-invalid-start-end-time",
        )
    video_type = _NATIVE
    _refuse_network_path(data)
    if isinstance(data, Path):
        data = str(data)
    if _is_remote_url(data):
        if youtube_url := _reshape_youtube_url(data):
            url = youtube_url
            video_type = _YOUTUBE_IFRAME
            if subtitles:
                raise StreamlitIncompatibleParametersError(
                    "subtitles",
                    "data=<YouTube URL>",
                    explanation="Subtitles are not supported for YouTube videos.",
                )
        else:
            url = data
    else:
        url = _marshall_av_media(coordinates, data, format)

    tracks = []
    if subtitles:
        if isinstance(subtitles, (str, bytes, io.BytesIO, Path)):
            items = [("default", subtitles)]
        elif isinstance(subtitles, dict):
            items = list(subtitles.items())
        else:
            raise StreamlitInvalidParameterTypeError(
                "subtitles",
                type(subtitles).__name__,
                ["str", "bytes", "BytesIO", "Path", "dict"],
            )
        for label, subtitle_data in items:
            try:
                track_url = _process_subtitle_data(
                    f"{coordinates}[subtitle{label}]", subtitle_data, label
                )
            except (TypeError, ValueError, StreamlitAPIException) as original_err:
                raise StreamlitAPIException(
                    f"Failed to process the provided subtitle {label!r}: "
                    f"{original_err}",
                    error_id="video-failed-processing-subtitle",
                ) from original_err
            tracks.append((label or "", track_url))

    alt = _alt.normalize_alt(alt)
    widget_id = ""
    if autoplay:
        widget_id = element_id(
            "video",
            user_key=None,
            key_as_main_identity=False,
            dg=self,
            url=url,
            mimetype=format,
            start_time=start_time,
            end_time=end_time,
            loop=loop,
            autoplay=autoplay,
            muted=muted,
            alt=alt,
            width=width,
        )
    return self._enqueue(
        _blitnoi.video(
            url,
            video_type=video_type,
            start_time=start_time,
            end_time=end_time or 0,
            subtitles=tracks,
            loop_=loop,
            autoplay=autoplay,
            muted=muted,
            id=widget_id,
            width=width,
            alt=alt,
        ),
        agent_props=(
            _agent_spec.element(
                "video",
                url=url or None,
                alt=alt or None,
                format=format,
                start_time=start_time,
                end_time=end_time,
                loop=loop,
                autoplay=autoplay,
                muted=muted,
                # Labels in player order.
                subtitles=[label for label, _ in tracks] or None,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


# Media files.


def add_media(
    path_or_data: Any,
    mimetype: str,
    coordinates: str,
    file_name: str | None = None,
) -> str:
    """The URL of a file an element shows at `coordinates`, which the server
    keeps; "" outside a script run. Cached functions keep it to show again."""
    # A cached element must replay the bytes captured now, even if its local
    # file changes or disappears before another session replays the element.
    if isinstance(path_or_data, str):
        path_or_data = _read_file(path_or_data)
    url = store_media(path_or_data, mimetype, coordinates, file_name)
    if url:
        if (
            _caching.in_cached_function.get()
            and is_media_source(path_or_data)
            and url.startswith(f"{_MEDIA_ENDPOINT}/")
        ):
            file_id = urlparse(url).path.rsplit("/", 1)[1].split(".", 1)[0]
            retained = _blitnoi.retain_media_file(file_id)
            if retained is not None:
                path_or_data = retained
        _caching.save_media_data(path_or_data, mimetype, coordinates, file_name, url)
    return url


def add_download(
    data: bytes, mimetype: str, coordinates: str, file_name: str | None
) -> str:
    """The URL of a file to download, which the server keeps and serves as an
    attachment; "" outside a script run."""
    file_id = _blitnoi.add_media_file(
        _calculate_file_id(data, mimetype, file_name),
        data,
        mimetype,
        coordinates,
        _download_name(file_name, mimetype),
    )
    if file_id is None:
        return ""
    return _blitnoi.media_file_url(file_id, _extension_for_mimetype(mimetype))


# Downloads whose data a function gives, made when their button is clicked:
# the function, the MIME type and the file name, by file ID.
_deferred: dict[str, tuple[Callable[[], Any], str | None, str | None]] = {}
_deferred_sessions: dict[str | None, set[str]] = {}
_deferred_lock = threading.Lock()
_pyplot_lock = threading.Lock()


def add_deferred(
    data_callable: Callable[[], Any],
    mimetype: str | None,
    coordinates: str,
    file_name: str | None,
) -> str:
    """The ID of a download whose file `data_callable` makes when clicked."""
    file_id = uuid.uuid4().hex
    session_id = _blitnoi.session_of_caller()
    with _deferred_lock:
        _deferred[file_id] = (data_callable, mimetype, file_name)
        _deferred_sessions.setdefault(session_id, set()).add(file_id)
    _blitnoi.add_media_reference(file_id, coordinates)
    return file_id


def execute_deferred(file_id: str) -> str:
    """Makes the file of a download that was clicked; returns its URL.
    Called by the server, outside script runs."""
    # Only the session that showed the button may click it: the function
    # makes its viewer's file, which no other viewer may get.
    session_id = _blitnoi.session_of_caller()
    with _deferred_lock:
        owned = file_id in _deferred_sessions.get(session_id, ())
        entry = _deferred.get(file_id) if owned else None
    if entry is None:
        raise MediaFileStorageError(f"Deferred file {file_id} not found")
    data_callable, mimetype, file_name = entry
    try:
        data = data_callable()
    except Exception as error:
        raise MediaFileStorageError(f"Callable execution failed: {error}") from error
    if is_media_source(data):
        file_name = file_name or source_name(data)
        mimetype = mimetype or source_mimetype(file_name)
        actual_id = _source_file_id(data, mimetype, file_name)
        download_name = _download_name(file_name, mimetype)
        presigned = _presigned(data, mimetype, download_name)
        if presigned is not None:
            return presigned
        if isinstance(data, DiskUploadedFile):
            actual_id = _blitnoi.add_unreferenced_media_path(
                actual_id, str(data.path), mimetype, download_name
            )
        else:
            actual_id = _blitnoi.add_unreferenced_media_object(
                actual_id, data._client, data.path, mimetype, download_name
            )
        return _blitnoi.media_file_url(actual_id, _extension_for_mimetype(mimetype))
    data_as_bytes, inferred_mime_type = convert_data_to_bytes_and_infer_mime(
        data,
        unsupported_error=MediaFileStorageError(
            f"Callable returned unsupported type: {type(data)}"
        ),
    )
    mimetype = mimetype or inferred_mime_type
    actual_id = _blitnoi.add_unreferenced_media_file(
        _calculate_file_id(data_as_bytes, mimetype, file_name),
        data_as_bytes,
        mimetype,
        _download_name(file_name, mimetype),
    )
    return _blitnoi.media_file_url(actual_id, _extension_for_mimetype(mimetype))


def prune_deferred(session_id: str | None = None) -> None:
    """Rechecks only this session's downloads at the end of its run."""
    with _deferred_lock:
        ids = list(
            _deferred if session_id is None else _deferred_sessions.get(session_id, ())
        )
    unused = {file_id for file_id in ids if not _blitnoi.media_file_shown(file_id)}
    with _deferred_lock:
        retired = [_deferred.pop(file_id, None) for file_id in unused]
        owners = list(_deferred_sessions) if session_id is None else [session_id]
        for owner in owners:
            owned = _deferred_sessions.get(owner)
            if owned is not None:
                owned.difference_update(unused)
                if not owned:
                    _deferred_sessions.pop(owner, None)
    del retired


def forget_deferred(session_id: str) -> None:
    """Release a departing session's callbacks outside the shared lock."""
    with _deferred_lock:
        retired = [
            _deferred.pop(file_id, None)
            for file_id in _deferred_sessions.pop(session_id, ())
        ]
    del retired


def convert_data_to_bytes_and_infer_mime(
    data: object, unsupported_error: Exception
) -> tuple[bytes, str]:
    """Download data as bytes, with the MIME type it implies."""
    if isinstance(data, str):
        return data.encode(), "text/plain"
    if isinstance(data, io.TextIOWrapper):
        return data.read().encode(), "text/plain"
    if isinstance(data, io.StringIO):
        return data.getvalue().encode(), "text/plain"
    if isinstance(data, bytes):
        return data, "application/octet-stream"
    if isinstance(data, io.BytesIO):
        data.seek(0)
        return data.getvalue(), "application/octet-stream"
    if isinstance(data, DiskUploadedFile):
        return data.getvalue(), "application/octet-stream"
    if isinstance(data, io.BufferedReader):
        data.seek(0)
        return data.read(), "application/octet-stream"
    if isinstance(data, io.RawIOBase):
        data.seek(0)
        return data.read() or b"", "application/octet-stream"
    raise unsupported_error


# Files served from where they are, never read into memory (Blitnoï
# extension, docs/specs/speci_issue_10827.md, FR-9 to FR-11).


def is_media_source(value: Any) -> bool:
    """Whether `value` is served from where it is: a file uploaded to disk,
    or an object of a store."""
    if isinstance(value, DiskUploadedFile):
        return True
    from blitnoi.ext.storage import (  # noqa: PLC0415 (import cycle)
        StoredObject,
        StoredUploadedFile,
    )

    return isinstance(value, (StoredObject, StoredUploadedFile))


def _source_bytes(source: Any) -> bytes:
    """A source's whole content, from its start: an upload in a store keeps
    its position, an object has none."""
    return cast(
        "bytes", source.getvalue() if hasattr(source, "getvalue") else source.read()
    )


def source_name(source: Any) -> str:
    """The name a download of `source` is saved as, unless given."""
    # An upload's name, or an object's path.
    name = getattr(source, "name", None) or source.path
    return cast("str", os.path.basename(name))


def source_mimetype(file_name: str) -> str:
    """The type of a download of a source, unless given: its name's."""
    return mimetypes.guess_type(file_name)[0] or "application/octet-stream"


# What the IDs of sources are keyed with: without it, anyone who knows an
# object's URL would know the URL of its media file.
_SOURCE_ID_KEY = secrets.token_bytes(32)


def _source_file_id(source: Any, mimetype: str, file_name: str | None) -> str:
    """The ID of a source's media file, without reading it: an upload's
    digest, or an object's URL, keyed with a secret of the process, so that
    no one guesses it."""
    hasher = hashlib.blake2b(key=_SOURCE_ID_KEY, digest_size=16)
    if isinstance(source, DiskUploadedFile):
        hasher.update(f"file:{source._digest}:{source.size}".encode())
    else:
        hasher.update(f"object:{source.url}".encode())
    hasher.update(mimetype.encode())
    if file_name is not None:
        hasher.update(file_name.encode())
    return hasher.hexdigest()


# The longest expiry S3 signs: seven days.
_MAX_EXPIRY = 7 * 24 * 3600

# The locations whose objects Blitnoï serves in the presigned mode, as their
# store cannot sign: logged once each.
_UNSIGNED: set[str] = set()


def _attachment(name: str) -> str:
    """`attachment` with the file's name, as the server's downloads give it."""
    if all(" " <= char <= "~" for char in name) and not set(name) & {'"', "\\"}:
        return f'attachment; filename="{name}"'
    return f"attachment; filename*=utf-8''{urllib.parse.quote(name)}"


def _presigned(source: Any, mimetype: str, download_name: str | None) -> str | None:
    """In the presigned mode, a signed URL of a stored object, which the
    browser fetches from its store, signed again at each run (Blitnoï
    extension, docs/specs/speci_issue_10827.md, FR-12); None otherwise, and
    when the store cannot sign: Blitnoï then serves the object."""
    if isinstance(source, DiskUploadedFile) or not _config.get_option(
        "blitnoi.storage.presignDownloads"
    ):
        return None
    if _config.get_option("blitnoi.protocol.cachePolicy") not in (
        "public",
        "private-fresh",
    ):
        # A presigned URL is a bearer capability the store honors without the
        # session's authorization or the viewer's identity, for its expiry.
        # That is the explicit freshness-window or public promise of S-27, not
        # the private or sensitive one: those are served by Blitnoï, which
        # captures the object and checks possession on every request
        # (docs/specs/session_protocol.md, S-27 and S-31).
        return None
    expiry = _config.get_option("blitnoi.storage.presignExpiry")
    if (
        isinstance(expiry, bool)
        or not isinstance(expiry, int)
        or not 1 <= expiry <= _MAX_EXPIRY
    ):
        raise StreamlitAPIException(
            "blitnoi.storage.presignExpiry must be a whole number of seconds "
            f"from 1 to {_MAX_EXPIRY}, not {expiry!r}.",
            error_id="storage-option-invalid",
        )
    disposition = None if download_name is None else _attachment(download_name)
    client = source._client
    try:
        return cast(
            "str | None", client.presign(source.path, expiry, disposition, mimetype)
        )
    except OSError as error:
        if client.url not in _UNSIGNED:
            _UNSIGNED.add(client.url)
            _LOGGER.debug("Blitnoï serves the objects of %s: %s", client.url, error)
        return None


def _store_source(
    source: Any,
    mimetype: str,
    coordinates: str,
    file_name: str | None,
    download_name: str | None,
) -> str:
    presigned = _presigned(source, mimetype, download_name)
    if presigned is not None:
        return presigned
    file_id = _source_file_id(source, mimetype, file_name)
    if isinstance(source, DiskUploadedFile):
        stored_id = _blitnoi.add_media_path(
            file_id, str(source.path), mimetype, coordinates, download_name
        )
    else:
        stored_id = _blitnoi.add_media_object(
            file_id, source._client, source.path, mimetype, coordinates, download_name
        )
    if stored_id is None:
        return ""
    return _blitnoi.media_file_url(stored_id, _extension_for_mimetype(mimetype))


def add_download_source(
    source: Any, mimetype: str, coordinates: str, file_name: str
) -> str:
    """The URL of a download served from where `source` is."""
    return _store_source(
        source, mimetype, coordinates, file_name, _download_name(file_name, mimetype)
    )


def _download_name(file_name: str | None, mimetype: str) -> str:
    """The name a download is saved as."""
    return file_name or f"streamlit_download{_extension_for_mimetype(mimetype)}"


def store_media(
    path_or_data: Any,
    mimetype: str,
    coordinates: str,
    file_name: str | None = None,
) -> str:
    if isinstance(path_or_data, _blitnoi.CachedMedia):
        file_id = path_or_data.register(coordinates)
        return (
            ""
            if file_id is None
            else _blitnoi.media_file_url(file_id, _extension_for_mimetype(mimetype))
        )
    if is_media_source(path_or_data):
        return _store_source(path_or_data, mimetype, coordinates, file_name, None)
    data = _read_file(path_or_data) if isinstance(path_or_data, str) else path_or_data
    file_id = _blitnoi.add_media_file(
        _calculate_file_id(data, mimetype, file_name), data, mimetype, coordinates
    )
    if file_id is None:
        return ""
    return _blitnoi.media_file_url(file_id, _extension_for_mimetype(mimetype))


def _read_file(filename: str) -> bytes:
    try:
        with open(filename, "rb") as file:  # noqa: PTH123 (an app's path: open("") fails as Streamlit's does; Path("") is the current directory)
            return file.read()
    except Exception as error:
        raise MediaFileStorageError(f"Error opening '{filename}'") from error


def _calculate_file_id(data: bytes, mimetype: str, filename: str | None) -> str:
    """Streamlit's ID of a file: of a sample of a large one. The server
    gives a file whose ID another content has an ID of its whole bytes."""
    hasher = _caching._fast_hasher()
    hasher.update(f"{len(data)}:".encode())
    if len(data) > _PARTIAL_HASH_THRESHOLD:
        hasher.update(data[:_PARTIAL_HASH_SAMPLE_SIZE])
        middle = (len(data) - _PARTIAL_HASH_SAMPLE_SIZE) // 2
        hasher.update(data[middle : middle + _PARTIAL_HASH_SAMPLE_SIZE])
        hasher.update(data[-_PARTIAL_HASH_SAMPLE_SIZE:])
    else:
        hasher.update(data)
    hasher.update(mimetype.encode())
    if filename is not None:
        hasher.update(filename.encode())
    return hasher.hexdigest()


def _extension_for_mimetype(mimetype: str) -> str:
    if mimetype in _PREFERRED_EXTENSIONS:
        return _PREFERRED_EXTENSIONS[mimetype]
    return mimetypes.guess_extension(mimetype, strict=False) or ""


def _is_url(url: str, allowed_schemas: tuple[str, ...]) -> bool:
    try:
        result = urlparse(str(url))
    except ValueError:
        return False
    if result.scheme not in allowed_schemas:
        return False
    if result.scheme in {"http", "https"}:
        return bool(result.netloc)
    if result.scheme in {"mailto", "data"}:
        return bool(result.path)
    return False


def _refuse_network_path(data: Any) -> None:
    """Asking Windows whether a network or device path is a file contacts
    that location: such paths are refused before any file access."""
    if (
        isinstance(data, (str, Path))
        and os.name == "nt"
        and is_windows_unc_path(str(data))
    ):
        raise StreamlitAPIException(
            "Network paths and device paths are not supported for audio and video. "
            "Use a local path, a URL, or the media data instead.",
            error_id="media-network-path-not-supported",
        )


def _is_remote_url(data: Any) -> bool:
    """Whether `data` is a URL the browser loads itself, not a local file."""
    return (
        isinstance(data, str)
        # os.path, not pathlib: `data` may be content, too long a name for
        # Path.is_file, which raises where os.path.isfile says False.
        and not os.path.isfile(data)  # noqa: PTH113
        and (
            _is_url(data, ("http", "https", "data"))
            or data.startswith(_STATIC_SERVING_ENDPOINT)
        )
    )


def _qualified_type_name(value: Any) -> str:
    return f"{type(value).__module__}.{type(value).__qualname__}"


def _warn_use_container_width() -> None:
    _LOGGER.warning(
        "Please replace `use_container_width` with `width`.\n\n`use_container_width` "
        "will be removed after 2025-12-31.\n\nFor `use_container_width=True`, use "
        "`width='stretch'`. For `use_container_width=False`, use `width='content'`."
    )


# Images.


def _marshall_images(
    coordinates: str,
    image: Any,
    caption: Any,
    width: int | str,
    clamp: bool,
    channels: str = "RGB",
    output_format: str = "auto",
    alt: Any = None,
) -> list[tuple[str, str, str | None]]:
    """The images as `(url, caption, alt)` triples."""
    import numpy as np

    channels = channels.upper()
    from_set = isinstance(image, set)
    if isinstance(image, (list, set, tuple)):
        images = list(image)
    elif isinstance(image, np.ndarray) and len(image.shape) == 4:
        images = [image[i, :, :, :] for i in range(image.shape[0])]
    else:
        images = [image]
    if isinstance(caption, list):
        captions = caption
    elif isinstance(caption, str):
        captions = [caption]
    elif isinstance(caption, np.ndarray) and len(caption.shape) == 1:
        captions = caption.tolist()
    elif caption is None:
        captions = [None] * len(images)
    else:
        captions = [str(caption)]
    if len(captions) != len(images):
        raise StreamlitAPIException(
            f"Cannot pair {len(captions)} captions with {len(images)} images.",
            error_id="image-caption-count-mismatch",
        )
    alts = _image_alts(alt, len(images), from_set)
    return [
        (
            _image_to_url(
                single_image,
                width,
                clamp,
                channels,
                output_format,
                f"{coordinates}-{index}",
            ),
            "" if single_caption is None else str(single_caption),
            _alt.normalize_alt(single_alt, allow_empty=True),
        )
        for index, (single_image, single_caption, single_alt) in enumerate(
            zip(images, captions, alts, strict=False)
        )
    ]


def _image_alts(alt: Any, count: int, from_set: bool) -> list[Any]:
    """One `alt` per image: a sequence pairs with the images, a single value
    goes with a single image."""
    import numpy as np

    if alt is None:
        return [None] * count
    # Bytes are a sequence of ints, but one name.
    if isinstance(alt, (str, bytes, bytearray)) or not (
        isinstance(alt, Sequence) or (isinstance(alt, np.ndarray) and alt.ndim == 1)
    ):
        if count != 1:
            what = "string" if isinstance(alt, str) else "value"
            raise StreamlitAPIException(
                f"A single `alt` {what} can only be used with a single image. "
                f"You passed {count} images; provide a sequence of "
                f"{count} alt values (use None to skip an image).",
                error_id="image-alt-count-mismatch",
            )
        return [alt]
    if from_set:
        raise StreamlitAPIException(
            "A sequence-valued `alt` cannot be paired with a set of images "
            "because set order is undefined. Pass a list or tuple of images.",
            error_id="image-alt-with-set",
        )
    alts = alt.tolist() if isinstance(alt, np.ndarray) else list(alt)
    if len(alts) != count:
        raise StreamlitAPIException(
            f"Cannot pair {len(alts)} alt values with {count} images.",
            error_id="image-alt-count-mismatch",
        )
    return alts


def _image_too_large_error(size: tuple[int, int] | None = None) -> Exception:
    from PIL import Image

    dimensions = f" ({size[0]}x{size[1]} pixels)" if size else ""
    return StreamlitAPIException(
        f"The image is too large to display{dimensions}. Resize it to at most "
        f"{Image.MAX_IMAGE_PIXELS:,} pixels, or raise the limit by setting "
        "`PIL.Image.MAX_IMAGE_PIXELS`.",
        error_id="image-too-large",
    )


def _check_image_is_supported(pil_image: Any) -> None:
    """Raises for an image that would not convert the same everywhere: EPS,
    WMF and EMF, which Pillow renders on some systems only, and an image above
    Pillow's pixel limit. Reads the header alone, before any pixel."""
    from PIL import Image

    # Pillow reports EMF files with the format "WMF".
    if pil_image.format in {"EPS", "WMF"}:
        format_name = "WMF and EMF" if pil_image.format == "WMF" else "EPS"
        raise StreamlitAPIException(
            f"{format_name} images are not supported. Convert the image to a "
            "format such as PNG or JPEG first.",
            error_id="image-format-not-supported",
        )
    # Pillow only warns between this limit and twice it.
    max_pixels = Image.MAX_IMAGE_PIXELS
    width, height = pil_image.size
    if max_pixels is not None and width * height > max_pixels:
        raise _image_too_large_error(pil_image.size)


def _open_image_bytes(image_data: bytes) -> Any:
    """Encoded image bytes opened with Pillow, checked as supported."""
    from PIL import Image

    try:
        pil_image = Image.open(io.BytesIO(image_data))
    except Image.DecompressionBombError as error:
        # Pillow raises this itself above twice its pixel limit.
        raise _image_too_large_error() from error
    _check_image_is_supported(pil_image)
    return pil_image


def _image_to_url(
    image: Any,
    width: int | str,
    clamp: bool,
    channels: str,
    output_format: str,
    image_id: str,
) -> str:
    import numpy as np
    from PIL import Image, ImageFile

    if is_media_source(image) and not isinstance(image, DiskUploadedFile):
        # An image is decoded: the object is read.
        image = _source_bytes(image)
    if isinstance(image, DiskUploadedFile):
        image = image.path
    if isinstance(image, Path):
        image = str(image)
    if isinstance(image, str):
        # Checking whether a network or device path is a file makes Windows
        # contact that location: such paths are refused before any file access.
        if os.name == "nt" and is_windows_unc_path(image):
            raise StreamlitAPIException(
                "Network paths and device paths are not supported for images. "
                "Use a local path, a URL, or the image data instead.",
                error_id="image-network-path-not-supported",
            )
        if _is_remote_url(image):
            return image
        # `image` may be markup: os.path.isfile says False where a name is
        # too long, which Path.is_file raises for.
        if image.endswith(".svg") and os.path.isfile(image):  # noqa: PTH113
            with open(image, encoding="utf-8") as textfile:  # noqa: PTH123 (an app's path: open("") fails as Streamlit's does; Path("") is the current directory)
                image = textfile.read()
        if re.search(r"(^\s?(<\?xml[\s\S]*<svg\s)|^\s?<svg\s|^\s?<svg>\s)", image):
            if "xmlns" not in image:
                image = image.replace(
                    "<svg", '<svg xmlns="http://www.w3.org/2000/svg" ', 1
                )
            encoded = base64.b64encode(image.encode("utf-8")).decode("utf-8")
            return f"data:image/svg+xml;base64,{encoded}"
        try:
            with open(image, "rb") as file:  # noqa: PTH123 (an app's path: open("") fails as Streamlit's does; Path("") is the current directory)
                image_data = file.read()
        except Exception:  # noqa: BLE001
            # Not an image Pillow reads: the file as it is, if it exists.
            mimetype, _ = mimetypes.guess_type(image)
            return add_media(image, mimetype or "application/octet-stream", image_id)
    elif isinstance(image, (ImageFile.ImageFile, Image.Image)):
        _check_image_is_supported(image)
        image_format = _image_format(image, output_format)
        return _sized_image_url(image, image_format, width, image_id)
    elif isinstance(image, io.BytesIO):
        image.seek(0)
        image_data = image.getvalue()
    elif isinstance(image, np.ndarray):
        image = _verify_np_shape(image)
        plain_array = type(image) is np.ndarray
        if not plain_array or image.dtype != np.uint8 or not image.size:
            image = _clip_image(image, clamp)
        if channels == "BGR":
            if len(image.shape) == 3:
                image = image[:, :, 2::-1] if plain_array else image[:, :, [2, 1, 0]]
            else:
                raise StreamlitAPIException(
                    'When using `channels="BGR"`, the input image should '
                    "have exactly 3 color channels",
                    error_id="image-bgr-requires-three-channels",
                )
        pixels = (
            np.ascontiguousarray(image, dtype=np.uint8)
            if plain_array
            else image.astype(np.uint8)
        )
        pil_image = Image.fromarray(pixels)
        # Streamlit checks the array's size when it reopens the encoded image.
        _check_image_is_supported(pil_image)
        image_format = _image_format(pil_image, output_format)
        return _sized_image_url(pil_image, image_format, width, image_id)
    else:
        image_data = image
    image_format = _image_format(image_data, output_format)
    image_data = _ensure_image_size_and_format(image_data, width, image_format)
    return add_media(image_data, f"image/{image_format.lower()}", image_id)


def _sized_image_url(
    image: Any, image_format: str, width: int | str, image_id: str
) -> str:
    """Encode a Pillow image at the requested display width."""
    from PIL import Image

    target_width = width if isinstance(width, int) else _MAXIMUM_CONTENT_WIDTH
    resize = 0 < target_width < image.width
    if (
        resize
        and image_format == "PNG"
        and type(image) is Image.Image
        and image.mode in {"RGB", "RGBA", "L"}
        and not image.info
        and image.height > 0
        and (
            Image.MAX_IMAGE_PIXELS is None
            or image.width * image.height <= Image.MAX_IMAGE_PIXELS
        )
    ):
        # Reopening this lossless PNG would give the same pixels and metadata.
        # Keep Pillow's decoder checks for images above its pixel limit.
        image_data = _pil_to_bytes(
            _resize_image(image, target_width), image_format, quality=90
        )
    else:
        image_data = _pil_to_bytes(image, image_format)
        if resize:
            image_data = _ensure_image_size_and_format(image_data, width, image_format)
    return add_media(image_data, f"image/{image_format.lower()}", image_id)


def _image_format(image_data: Any, output_format: str) -> str:
    """JPEG or PNG as asked, or else GIF for GIFs, PNG for images that may
    have transparency, and JPEG for the others."""
    img_format = output_format.upper()
    if img_format in {"JPEG", "PNG"}:
        return img_format
    if img_format == "JPG":
        return "JPEG"
    if isinstance(image_data, bytes):
        pil_image = _open_image_bytes(image_data)
    else:
        pil_image = image_data
    if pil_image.format == "GIF":
        return "GIF"
    if pil_image.mode in {"RGBA", "LA", "P"}:
        return "PNG"
    return "JPEG"


def _pil_to_bytes(image: Any, format: str = "JPEG", quality: int = 100) -> bytes:  # noqa: A002
    buffer = io.BytesIO()
    if format == "JPEG" and image.mode in {"RGBA", "LA", "P"}:
        image = image.convert("RGB")
    image.save(buffer, format=format, quality=quality)
    return buffer.getvalue()


def _verify_np_shape(array: Any) -> Any:
    shape = array.shape
    if len(shape) not in {2, 3}:
        raise StreamlitValueError("image", ["a 2D or 3D NumPy array"])
    if len(shape) == 3 and shape[-1] not in {1, 3, 4}:
        raise StreamlitAPIException(
            f"Channel can only be 1, 3, or 4 got {shape[-1]}. Shape is {shape}",
            error_id="image-invalid-channel-count",
        )
    if len(shape) == 3 and shape[-1] == 1:
        array = array[:, :, 0]
    return array


def _resized_height(image: Any, width: int) -> int:
    # A very wide image would otherwise round down to a height of zero.
    return max(1, int(1.0 * image.height * width / image.width))


def _resize_image(image: Any, width: int) -> Any:
    from PIL import Image

    height = _resized_height(image, width)
    return image.resize((width, height), resample=Image.Resampling.BILINEAR)


def _ensure_image_size_and_format(
    image_data: bytes, width: int | str, image_format: str
) -> bytes:
    """The image scaled down to its width, and in `image_format`."""
    pil_image = _open_image_bytes(image_data)
    target_width = width if isinstance(width, int) else _MAXIMUM_CONTENT_WIDTH
    if 0 < target_width < pil_image.width:
        # The JPEG decoder skips the detail the resize discards; the decoded
        # image stays at least the target's size, and other formats ignore it.
        pil_image.draft(None, (target_width, _resized_height(pil_image, target_width)))
        return _pil_to_bytes(
            _resize_image(pil_image, target_width), format=image_format, quality=90
        )
    if pil_image.format != image_format:
        return _pil_to_bytes(pil_image, format=image_format, quality=90)
    return image_data


def _clip_image(image: Any, clamp: bool) -> Any:
    import numpy as np

    data = image
    if issubclass(image.dtype.type, np.floating):
        if clamp:
            data = np.clip(image, 0, 1.0)
        elif np.amin(image) < 0.0 or np.amax(image) > 1.0:
            raise StreamlitAPIException(
                "Data is outside [0.0, 1.0] and clamp is not set.",
                error_id="image-out-of-range",
            )
        # A new array: the app's own stays as it is.
        data = data * 255  # noqa: PLR6104
    elif clamp:
        data = np.clip(image, 0, 255)
    elif np.amin(image) < 0 or np.amax(image) > 255:
        raise StreamlitAPIException(
            "Data is outside [0, 255] and clamp is not set.",
            error_id="image-out-of-range",
        )
    return data


# Audio and video.


def _marshall_av_media(coordinates: str, data: Any, mimetype: str) -> str:
    if data is None:
        return ""
    if is_media_source(data):
        return add_media(data, mimetype, coordinates)
    if isinstance(data, (str, bytes)):
        data_or_filename = data
    elif isinstance(data, io.BytesIO):
        data.seek(0)
        data_or_filename = data.getvalue()
    elif isinstance(data, (io.RawIOBase, io.BufferedReader)):
        data.seek(0)
        read_data = data.read()
        if read_data is None:
            return ""
        data_or_filename = read_data
    elif _qualified_type_name(data) == "numpy.ndarray":
        data_or_filename = data.tobytes()
    else:
        raise StreamlitInvalidParameterTypeError(
            "data",
            type(data).__name__,
            ["str", "bytes", "Path", "BytesIO", "file-like", "ndarray"],
        )
    return add_media(data_or_filename, mimetype, coordinates)


def _reshape_youtube_url(url: str) -> str | None:
    match = re.match(_YOUTUBE_RE, url)
    if match:
        code = (
            match.group("video_id_1")
            or match.group("video_id_2")
            or match.group("video_id_3")
        )
        return f"https://www.youtube.com/embed/{code}"
    return None


def _parse_start_time_end_time(
    start_time: Any, end_time: Any
) -> tuple[int, int | None]:
    try:
        maybe_start_time = time_to_seconds(start_time, coerce_none_to_inf=False)
        if maybe_start_time is None:
            raise ValueError  # noqa: TRY301 (the except below handles it with the others)
        start_time = int(maybe_start_time)
    except (StreamlitAPIException, ValueError):
        raise StreamlitAPIException(
            _TIMEDELTA_PARSE_ERROR_MESSAGE.format(
                param_name="start_time", param_value=start_time
            ),
            error_id="media-invalid-start-time",
        ) from None
    try:
        end_seconds = time_to_seconds(end_time, coerce_none_to_inf=False)
    except StreamlitAPIException:
        raise StreamlitAPIException(
            _TIMEDELTA_PARSE_ERROR_MESSAGE.format(
                param_name="end_time", param_value=end_time
            ),
            error_id="media-invalid-end-time",
        ) from None
    return start_time, None if end_seconds is None else int(end_seconds)


def _make_wav(data: Any, sample_rate: int) -> bytes:
    """A NumPy array as a 16-bit WAV file, scaled to full range."""
    import numpy as np

    samples = np.asarray(data)
    # Cast unusual dtypes once, as in the original float64 conversion. Real
    # integer and floating-point arrays can be converted as each block is read.
    if samples.dtype.kind not in "biuf" or samples.dtype.itemsize > 8:
        samples = np.asarray(samples, dtype=float)
    if samples.ndim == 1:
        samples = samples.reshape(1, -1)
    elif samples.ndim != 2:
        raise StreamlitAPIException(
            "Numpy array audio input must be a 1D or 2D array.",
            error_id="audio-numpy-invalid-rank",
        )
    nchan, frames = samples.shape
    # Convert extrema before taking absolute values (signed integer minima
    # can overflow in their original dtype). NaNs propagate through both.
    peak = (
        max(abs(float(samples.min())), abs(float(samples.max())))
        if samples.size
        else 0.0
    )
    with io.BytesIO() as fp:
        with wave.open(fp, mode="wb") as waveobj:
            waveobj.setnchannels(nchan)
            waveobj.setframerate(sample_rate)
            waveobj.setsampwidth(2)
            waveobj.setnframes(frames)
            # Non-finite peaks use one division and cast so NumPy emits its usual warnings.
            block_frames = (
                max(1, _WAV_BLOCK_SAMPLES // nchan)
                if np.isfinite(peak)
                else max(1, frames)
            )
            pcm = None
            for start in range(0, frames, block_frames):
                # A silent recording repeats its first block, including a
                # possible short tail. Normalize it once, as NumPy warns on 0/0.
                count = min(frames - start, block_frames)
                if pcm is None or peak != 0:
                    block = samples[:, start : start + count].T
                    normalized = np.divide(block, peak, dtype=np.float64, order="C")
                    normalized *= 32767
                    pcm = normalized.astype(np.int16)
                waveobj.writeframesraw(pcm[:count])
        return fp.getvalue()


# Subtitles, which the browser takes as WebVTT.


def _is_srt(stream: str | io.BytesIO | bytes) -> bool:
    if isinstance(stream, bytes):
        stream = io.BytesIO(stream)
    if isinstance(stream, str):
        stream = io.BytesIO(stream.encode("utf-8"))
    stream.seek(0)
    header = stream.read(33)
    try:
        header_str = header.decode("utf-8").strip()
    except UnicodeDecodeError:
        return False
    lines = header_str.split("\n")
    return (
        len(lines) >= 2
        and lines[0].isdigit()
        and re.search(_SRT_VALIDATION_REGEX, lines[1]) is not None
    )


def _srt_to_vtt(srt_data: str | bytes) -> bytes:
    if isinstance(srt_data, bytes):
        try:
            srt_data = srt_data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise StreamlitAPIException(
                "Could not decode the input stream as UTF-8.",
                error_id="subtitle-invalid-utf8",
            ) from error
    if not isinstance(srt_data, str):
        raise StreamlitInvalidParameterTypeError(
            "subtitles", type(srt_data).__name__, ["str", "bytes"]
        )
    vtt_data = re.sub(_SRT_CONVERSION_REGEX, r"\1.\2", srt_data)
    return ("WEBVTT\n\n" + vtt_data).strip().encode("utf-8")


def _subtitle_bytes(data: Any) -> bytes:
    if isinstance(data, DiskUploadedFile):
        data = data.path
    elif is_media_source(data):
        data = _source_bytes(data)
    if isinstance(data, (str, Path)):
        # Asking whether a network path is a file contacts that location.
        if os.name == "nt" and is_windows_unc_path(str(data)):
            raise StreamlitAPIException(
                "Network paths and device paths are not supported for subtitles. "
                "Use a local path or the subtitle content instead.",
                error_id="subtitle-network-path-not-supported",
            )
        # `data` may be the subtitles themselves: os.path.isfile says False
        # where a name is too long, which Path.is_file raises for.
        if os.path.isfile(data):  # noqa: PTH113
            path = Path(data)
            extension = path.suffix.lower()
            if extension not in _SUBTITLE_ALLOWED_FORMATS:
                raise StreamlitValueError(
                    "subtitles",
                    list(_SUBTITLE_ALLOWED_FORMATS),
                    detail=f"Got {extension}.",
                )
            content = path.read_bytes()
            return _srt_to_vtt(content) if extension == ".srt" else content
        if isinstance(data, Path):
            raise StreamlitAPIException(
                f"File {data} does not exist.", error_id="subtitle-file-not-found"
            )
        content_string = data.strip()
        if content_string.startswith("WEBVTT") or content_string == "":
            return content_string.encode("utf-8")
        if _is_srt(content_string):
            return _srt_to_vtt(content_string)
        raise StreamlitValueError(
            "subtitles", ["VTT-formatted text", "SRT-formatted text"]
        )
    if isinstance(data, io.BytesIO):
        data.seek(0)
        value = data.getvalue()
        return _srt_to_vtt(value) if _is_srt(data) else value
    if isinstance(data, bytes):
        return _srt_to_vtt(data) if _is_srt(data) else data
    raise StreamlitInvalidParameterTypeError(
        "subtitles", type(data).__name__, ["str", "bytes", "Path", "BytesIO"]
    )


def _process_subtitle_data(coordinates: str, data: Any, label: str) -> str:
    subtitle_data = _subtitle_bytes(data)
    hasher = _caching._fast_hasher()
    hasher.update(label.encode())
    return add_media(
        subtitle_data, "text/vtt", coordinates, file_name=f"{hasher.hexdigest()}.vtt"
    )
