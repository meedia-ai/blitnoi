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
# Parts adapted from Streamlit 1.66's `streamlit.elements.iframe`,
# `streamlit.elements.html` and `streamlit.elements.pdf` for Blitnoï.
"""Commands that are neither text nor widgets: balloons and snow, raw HTML,
iframes, PDFs, spaces, skeletons and Mermaid charts, with the signatures and
argument rules of Streamlit 1.66."""

from __future__ import annotations

import contextvars
import importlib.util
import logging
import mimetypes
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from blitnoi import _agent_spec, _alt, _blitnoi, _config, _skeleton_slot
from blitnoi._commands import (
    _check_height,
    _check_width,
    _clean_text,
    _gap,
    _markdown,
)
from blitnoi._logo import is_url
from blitnoi._media import add_media, is_media_source
from blitnoi._state import current
from blitnoi.components._registry import is_windows_unc_path
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidParameterTypeError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from typing import Self

    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)

# Deprecation warnings shown once per process.
_shown_warnings: set[str] = set()


def show_deprecation_warning(message: str, *, show_once: bool = False) -> None:
    """Logs a deprecation warning, and shows it in the app when
    `client.showErrorDetails` shows full details, as Streamlit does."""
    if show_once:
        if message in _shown_warnings:
            return
        _shown_warnings.add(message)
    show_message, _, _ = _config.error_details_shown()
    if show_message:
        from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)

        main_dg.warning(message)
    _LOGGER.warning(message)


def balloons(self: DeltaGenerator) -> DeltaGenerator:
    return self._enqueue(
        _blitnoi.balloons(),
        agent_props=(_agent_spec.element("balloons") if _agent_spec.ACTIVE else None),
    )


def snow(self: DeltaGenerator) -> DeltaGenerator:
    return self._enqueue(
        _blitnoi.snow(),
        agent_props=(_agent_spec.element("snow") if _agent_spec.ACTIVE else None),
    )


_MAX_PATH_LENGTH = 4096


def _is_file(value: str) -> bool:
    """Whether a string names a local file, rather than holding HTML."""
    if len(value) > _MAX_PATH_LENGTH or "<" in value:
        return False
    # Asking Windows about a network or device path contacts that location.
    if os.name == "nt" and is_windows_unc_path(value):
        return False
    try:
        return Path(value).is_file()
    except (TypeError, OSError, ValueError):
        return False


_HTML_FILE_PATH_WARNING = (
    "Passing a local file path as a string to `st.html` is no longer supported. "
    "To load a local file, pass a `pathlib.Path` object instead."
)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_STYLE_TAG = re.compile(r"<style[^>]*>.*?</style>", re.DOTALL | re.IGNORECASE)


def html(
    self: DeltaGenerator,
    body: Any,
    *,
    width: int | str = "stretch",
    unsafe_allow_javascript: bool = False,
) -> DeltaGenerator:
    if callable(getattr(body, "_repr_html_", None)):
        content = body._repr_html_()
    elif isinstance(body, Path):
        if os.name == "nt" and is_windows_unc_path(str(body)):
            raise StreamlitAPIException(
                "Network paths and device paths are not supported for HTML "
                "files. "
                "Use a local path or the HTML content instead.",
                error_id="html-network-path-not-supported",
            )
        content = body.read_text(encoding="utf-8")
        if body.suffix.lower() == ".css":
            content = f"<style>{content}</style>"
    elif isinstance(body, str) and _is_file(body):
        show_deprecation_warning(_HTML_FILE_PATH_WARNING)
        content = _clean_text(body)
    else:
        content = _clean_text(body)
    if content == "":
        raise StreamlitMissingRequiredParameterError("body")
    _check_width(width, allow_content=True)
    if _STYLE_TAG.sub("", _HTML_COMMENT.sub("", content)).strip() == "":
        # Styles alone take no room: they go to the event container.
        from blitnoi._delta_generator import event_dg  # noqa: PLC0415 (import cycle)

        return event_dg._enqueue(
            _blitnoi.html(content, unsafe_allow_javascript=False, width=None),
            # Renders nothing: the snapshot leaves it out (Streamlit 1.67).
            agent_props=(_agent_spec.element("html") if _agent_spec.ACTIVE else None),
        )
    return self._enqueue(
        _blitnoi.html(
            content,
            unsafe_allow_javascript=bool(unsafe_allow_javascript),
            width=width,
        ),
        agent_props=(
            _agent_spec.element(
                "html",
                support="browser_required" if unsafe_allow_javascript else None,
                body=content,
                unsafe_allow_javascript=unsafe_allow_javascript,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


_IFRAME_FILE_PATH_WARNING = (
    "Passing a local file path as a string to `st.iframe` is no longer supported. "
    "To load a local file, pass a `pathlib.Path` object instead."
)
_HTML_EXTENSIONS = frozenset({".html", ".htm", ".xhtml"})


def iframe(
    self: DeltaGenerator,
    src: str | Path,
    *,
    width: int | Literal["stretch", "content"] = "stretch",
    height: int | Literal["stretch", "content"] = "content",
    tab_index: int | None = None,
    alt: str | None = None,
) -> DeltaGenerator:
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True)
    url: str | None = None
    srcdoc: str | None = None
    source = str(src) if isinstance(src, Path) else src
    if isinstance(src, Path):
        url, srcdoc = _local_file_source(source, self._get_delta_path_str())
    elif is_url(source, allowed_schemas=("http", "https", "data")):
        url = source
    elif _is_file(source):
        show_deprecation_warning(_IFRAME_FILE_PATH_WARNING)
        srcdoc = source
    elif source.startswith("/"):
        url = source
    else:
        srcdoc = source
    if tab_index is not None:
        if isinstance(tab_index, bool) or not isinstance(tab_index, int):
            raise StreamlitInvalidParameterTypeError(
                "tab_index", type(tab_index).__name__, ["int"]
            )
        if tab_index < -1:
            raise StreamlitValueError(
                "tab_index", ["None", "-1", "a non-negative integer"]
            )
    if srcdoc is None:
        # A page has no size of its own to fit.
        if width == "content":
            width = "stretch"
        if height == "content":
            height = 400
    normalized_alt = _alt.normalize_alt(alt)
    return self._enqueue(
        _blitnoi.iframe(
            src=url,
            srcdoc=srcdoc,
            tab_index=tab_index,
            width=width,
            height=height,
            alt=normalized_alt,
        ),
        # Only inline HTML, whose scripts run in the browser, can render
        # differently from what is reported (Streamlit 1.67).
        agent_props=(
            _agent_spec.element(
                "iframe",
                support="browser_required" if srcdoc is not None else None,
                src=(url or srcdoc or None) if _agent_spec.is_recording() else None,
                alt=normalized_alt or None,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def _local_file_source(
    file_path: str, coordinates: str
) -> tuple[str | None, str | None]:
    """The URL or the inline HTML of an iframe showing a local file: HTML
    files go inline, others are served as media files."""
    if os.name == "nt" and is_windows_unc_path(file_path):
        raise StreamlitAPIException(
            "Network paths and device paths are not supported for iframes. "
            "Use a local path or a URL instead.",
            error_id="iframe-network-path-not-supported",
        )
    if Path(file_path).suffix.lower() in _HTML_EXTENSIONS:
        try:
            with open(file_path, encoding="utf-8") as file:  # noqa: PTH123 (an app's path: open("") fails as Streamlit's does; Path("") is the current directory)
                return None, file.read()
        except (OSError, UnicodeDecodeError) as e:
            raise StreamlitAPIException(
                f"Unable to read file '{file_path}': {e}",
                error_id="iframe-unable-to-read-html-file",
            ) from e
    try:
        with open(file_path, "rb") as file:  # noqa: PTH123 (an app's path: open("") fails as Streamlit's does; Path("") is the current directory)
            data = file.read()
    except OSError as e:
        raise StreamlitAPIException(
            f"Unable to read file '{file_path}': {e}",
            error_id="iframe-unable-to-read-file",
        ) from e
    mimetype, _ = mimetypes.guess_type(file_path)
    return add_media(data, mimetype or "application/octet-stream", coordinates), None


def pdf(
    self: DeltaGenerator,
    data: Any,
    *,
    height: int | Literal["stretch"] = 500,
    key: str | None = None,
    alt: str | None = None,
) -> None:
    if data is None:
        raise StreamlitMissingRequiredParameterError(
            "data",
            detail="Please provide a valid PDF file path, URL, bytes data, or "
            "file-like object.",
        )
    if importlib.util.find_spec("streamlit_pdf") is None:
        raise StreamlitAPIException(
            "The PDF viewer requires the `streamlit-pdf` component to be installed.\n\n"
            "Please run `pip install streamlit[pdf]` to install it.\n\n"
            "For more information, see the Streamlit PDF documentation at "
            "https://docs.streamlit.io/develop/api-reference/media/st.pdf.",
            error_id="pdf-component-not-installed",
        )
    alt = _alt.normalize_alt(alt)
    _check_height(height, allow_content=False)

    # What `streamlit_pdf.pdf_viewer` does, without importing the package,
    # which imports `streamlit`: bytes become a media file, placed where
    # the main container's next element goes, and the viewer mounts from
    # the main container, whichever container `self` is.
    from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)
    from blitnoi.components import v2  # noqa: PLC0415 (import cycle)

    file: str | bytes
    if is_media_source(data):
        # A file uploaded to disk or to a store, served from where it is
        # (Blitnoï extension, 904 FR-4 and 10827 FR-9).
        file = add_media(data, "application/pdf", main_dg._get_delta_path_str())
    elif isinstance(data, (str, Path)):
        data_str = str(data).strip()
        if is_url(data_str, allowed_schemas=("http", "https")):
            file = data_str
        elif os.name == "nt" and is_windows_unc_path(data_str):
            raise StreamlitAPIException(
                "Network paths and device paths are not supported for PDFs. "
                "Use a local path, a URL, or the PDF data instead.",
                error_id="pdf-network-path-not-supported",
            )
        else:
            try:
                with open(data_str, "rb") as opened:  # noqa: PTH123 (an app's path: open("") fails as Streamlit's does; Path("") is the current directory)
                    file = opened.read()
            except (FileNotFoundError, PermissionError) as e:
                raise StreamlitAPIException(
                    f"Unable to read file '{data_str}': {e}",
                    error_id="pdf-unable-to-read-file",
                ) from e
    elif isinstance(data, bytes):
        file = data
    elif hasattr(data, "read") and hasattr(data, "getvalue"):
        file = data.getvalue()
    elif hasattr(data, "read"):
        file = data.read()
    else:
        raise StreamlitInvalidParameterTypeError(
            "data",
            type(data).__name__,
            ["str", "Path", "bytes", "file-like object"],
            detail="A str can be a file path or a URL.",
        )

    if isinstance(file, bytes):
        file = add_media(file, "application/pdf", main_dg._get_delta_path_str())
    viewer = v2.component(
        _PDF_COMPONENT,
        js="assets/index-*.js",
        css="assets/index-*.css",
        html='<div class="react-root"></div>',
    )
    viewer_data = {
        "file": file,
        "height": "stretch" if height == "stretch" else str(height),
    }
    # Only when set, as Streamlit does for the builds that do not know it.
    if alt is not None:
        viewer_data["alt"] = alt
    viewer(key=key, data=viewer_data)


# The component of the streamlit-pdf package, which `st.pdf` shows, and the
# package's installed assets serve.
_PDF_COMPONENT = "streamlit-pdf.pdf_viewer"


_SPACE_SIZES = (
    "stretch",
    "xxsmall",
    "xsmall",
    "small",
    "medium",
    "large",
    "xlarge",
    "xxlarge",
)


def space(self: DeltaGenerator, size: int | str = "small") -> DeltaGenerator:
    if not (
        (isinstance(size, str) and size in _SPACE_SIZES)
        or (isinstance(size, int) and size > 0)
    ):
        raise StreamlitValueError(
            "size",
            [*(f"'{name}'" for name in _SPACE_SIZES), "a positive integer"],
            detail=f"Got {size!r}.",
        )
    return self._enqueue(
        _blitnoi.space(size),
        agent_props=(_agent_spec.element("space") if _agent_spec.ACTIVE else None),
    )


def skeleton(
    self: DeltaGenerator,
    height: int | Literal["stretch"] | None = None,
    *,
    width: int | Literal["stretch"] = "stretch",
) -> SkeletonPlaceholder:
    _check_width(width, allow_content=False)
    if height is not None:
        _check_height(height, allow_content=False)
    return SkeletonPlaceholder(self, width, height)


# FlexContainer's direction, justify and align numbers for a vertical
# container whose elements go to the top left, as `st.container()`'s.
_VERTICAL, _TOP, _LEFT = 1, 1, 1


def _loading_block(
    *, skeleton_height: int | str | None, width: int | str, show_skeleton: bool
) -> _blitnoi.Delta:
    """A loading block (Streamlit 1.68's `make_loading_block_proto`): a
    vertical container, laid out like `st.container()`, that shows a skeleton
    until content arrives. Without `show_skeleton`, the cleared block, hidden
    while empty like `st.container()`."""
    gap_size, pixel_gap = _gap("small")
    return _blitnoi.flex_container(
        direction=_VERTICAL,
        wrap=False,
        border=False,
        gap_size=gap_size,
        pixel_gap=pixel_gap,
        scale=0.0,
        justify=_TOP,
        align=_LEFT,
        # A loading block renders while empty, so its skeleton reserves space.
        allow_empty=show_skeleton,
        width=width,
        height="stretch" if skeleton_height == "stretch" else "content",
        id=None,
        autoscroll=None,
        loading=show_skeleton,
        skeleton_height=skeleton_height,
    )


class SkeletonPlaceholder:
    """What `st.skeleton` returns: its place, to replace with an element, and
    with `with`, a container for the elements written in the block, whose
    skeleton stays until the first visible one is drawn (Streamlit 1.68). In
    both modes, the previous run's content stays mounted until new content
    replaces it, and the skeleton covers it only after a short grace period."""

    def __init__(
        self, parent: DeltaGenerator, width: int | str, height: int | str | None
    ) -> None:
        self._width = width
        self._height = height
        # In context manager mode: the loading block that replaces the
        # skeleton, and the token that restores the enclosing slot state.
        self._block_dg: DeltaGenerator | None = None
        self._slot_token: contextvars.Token[bool] | None = None
        # Held back: `with`, or the placeholder's first command, may replace
        # it before it goes (see _skeleton_slot).
        self._dg = parent._enqueue(
            _blitnoi.skeleton(width=width, height=height),
            agent_props=(
                _agent_spec.element("skeleton") if _agent_spec.ACTIVE else None
            ),
            hold=True,
        )
        # The skeleton held is the last of the run's, at this element's place.
        context = current()
        held = (
            context.held_skeletons[-1] if context and context.held_skeletons else None
        )
        cursor = self._dg._cursor
        self._held = (
            held if held and cursor and held.path == cursor.delta_path else None
        )

    def __getattr__(self, name: str) -> Any:
        # Element commands replace the skeleton; inside the `with` block, they
        # write into the loading block that fills the slot.
        if name.startswith("_"):
            raise AttributeError(
                f"'{type(self).__name__}' object has no attribute '{name}'"
            )
        target = self._block_dg if self._block_dg is not None else self._dg
        return getattr(target, name)

    def __dir__(self) -> list[str]:
        from blitnoi._delta_generator import (
            DeltaGenerator,  # noqa: PLC0415 (import cycle)
        )

        return dir(DeltaGenerator)

    def _skeleton_height(self) -> int | str | None:
        """The pixel or "stretch" skeleton height, or None for the default."""
        height = self._height
        return height if isinstance(height, int) or height == "stretch" else None

    def _skeleton_width(self) -> int | str:
        """The loading block's width: the pixel width, otherwise "stretch"."""
        return self._width if isinstance(self._width, int) else "stretch"

    def __enter__(self) -> Self:
        if self._held is not None:
            self._held.drop()
            self._held = None
        self._block_dg = self._dg._block(
            _loading_block(
                skeleton_height=self._skeleton_height(),
                width=self._skeleton_width(),
                show_skeleton=True,
            ),
            "flex_container",
            # The agent API reports a plain container; the skeleton is
            # presentation.
            agent_props=(
                _agent_spec.block("container") if _agent_spec.ACTIVE else None
            ),
        )
        self._block_dg.__enter__()
        if current() is not None:
            self._slot_token = _skeleton_slot.enter()
        return self

    def __exit__(
        self, typ: type[BaseException] | None, exc: object, tb: object
    ) -> Literal[False]:
        block_dg = self._block_dg
        if block_dg is None:
            raise RuntimeError("__exit__ called without __enter__")
        self._block_dg = None
        block_dg.__exit__(typ, exc, tb)
        if self._slot_token is not None:
            _skeleton_slot.leave(self._slot_token)
            self._slot_token = None
        # The frontend clears the skeleton on the block's first visible
        # element. When nothing was written, or the block raised, the block is
        # sent again without `loading`: the frontend keeps the children of a
        # re-sent block of the same type.
        cursor = block_dg._cursor
        context = current()
        if cursor is not None and (cursor.index == 0 or typ is not None):
            delta = _loading_block(
                skeleton_height=self._skeleton_height(),
                width=self._skeleton_width(),
                show_skeleton=False,
            )
            path = block_dg._block_delta_path
            fragment_id = (context.fragment_id or "") if context is not None else ""
            script_hash = context.script_hash if context is not None else None
            if _agent_spec.ACTIVE:
                _blitnoi.enqueue(
                    delta,
                    path,
                    fragment_id,
                    script_hash,
                    _agent_spec.block("container"),
                )
            else:
                _blitnoi.enqueue(delta, path, fragment_id, script_hash)
        return False


def mermaid_chart(
    self: DeltaGenerator,
    body: str,
    *,
    width: int | str = "stretch",
    alt: str | None = None,
) -> DeltaGenerator:
    authored_body = body
    alt = _alt.normalize_alt(alt)
    if alt is not None:
        body = _alt.with_mermaid_alt(body, alt)
    # A fence longer than any run of backticks in the chart.
    longest = max((len(run) for run in re.findall(r"`+", body)), default=0)
    fence = "`" * max(4, longest + 1)
    return _markdown(
        self,
        f"{fence}mermaid\n{body}\n{fence}",
        width=width,
        # The author's diagram, under the command's name (Streamlit 1.67).
        agent_props=(
            _agent_spec.element("mermaid_chart", body=authored_body, alt=alt)
            if _agent_spec.ACTIVE
            else None
        ),
    )
