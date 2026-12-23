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
# Parts adapted from Streamlit's
# `streamlit.commands.logo` for Blitnoï.
"""`st.logo`, with the signature and rules of Streamlit 1.68: the app's
logo, sent to the browser as a message of its own rather than an element."""

from __future__ import annotations

import numbers
from typing import Any
from urllib.parse import urlparse

from blitnoi import _blitnoi, _media
from blitnoi._commands import _icon, _validate_uint32_max
from blitnoi._state import current
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidParameterTypeError,
    StreamlitInvalidURLError,
    StreamlitValueError,
)

# Logo.ImageType numbers.
_IMAGE, _EMOJI, _ICON = 0, 1, 2
_SIZES = ("small", "medium", "large")
_SIZE_VALID_VALUES = [
    "'small'",
    "'medium'",
    "'large'",
    "a positive integer (pixels)",
]


def _invalid_logo_text(field_name: str) -> str:
    return (
        f"The {field_name} passed to st.logo is invalid - See "
        "[documentation](https://docs.streamlit.io/develop/api-reference/media/"
        "st.logo) for more information on valid types"
    )


def _process_logo_image(image: Any, image_id: str) -> tuple[int, str]:
    if isinstance(image, str) and image.startswith(":material"):
        return _ICON, _icon(image)
    if isinstance(image, str) and _blitnoi.is_emoji(image):
        return _EMOJI, image
    return _IMAGE, _media._image_to_url(
        image, "content", False, "RGB", "auto", image_id
    )


def _validate_logo_size(parameter: str, size: Any) -> tuple[str, int]:
    """`(preset, 0)` for a preset size, `("", pixels)` for a pixel size, as
    Streamlit 1.68 checks them."""
    if isinstance(size, str):
        preset = size.lower()
        if preset in _SIZES:
            return preset, 0
        raise StreamlitValueError(parameter, _SIZE_VALID_VALUES)
    if isinstance(size, numbers.Integral) and not isinstance(size, bool):
        size_px = int(size)
        _validate_uint32_max(parameter, size_px)
        return "", size_px
    raise StreamlitInvalidParameterTypeError(
        parameter, type(size).__name__, ["str", "int"]
    )


def is_url(url: str, allowed_schemas: tuple[str, ...] = ("http", "https")) -> bool:
    """Whether `url` looks like a URL with one of these schemes, as Streamlit
    checks it; it may still be unreachable."""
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


def logo(
    image: Any,
    *,
    size: str | int = "medium",
    link: str | None = None,
    icon_image: Any = None,
    icon_size: str | int | None = None,
) -> None:
    if current() is None:
        return
    try:
        image_type, image_value = _process_logo_image(image, "logo")
    except Exception as error:
        raise StreamlitAPIException(
            _invalid_logo_text("image"), error_id="logo-invalid-image"
        ) from error
    link_value = ""
    if link:
        if not is_url(link, ("http", "https")):
            raise StreamlitInvalidURLError(link, ("http", "https"))
        link_value = link
    icon_type, icon_value = _IMAGE, ""
    if icon_image:
        try:
            icon_type, icon_value = _process_logo_image(icon_image, "icon-image")
        except Exception as error:
            raise StreamlitAPIException(
                _invalid_logo_text("icon_image"), error_id="logo-invalid-icon-image"
            ) from error
    size_preset, size_px = _validate_logo_size("size", size)
    icon_size_preset, icon_size_px = "", 0
    if icon_size is not None:
        icon_size_preset, icon_size_px = _validate_logo_size("icon_size", icon_size)
    _blitnoi.logo(
        image=image_value,
        image_type=image_type,
        link=link_value,
        icon_image=icon_value,
        icon_image_type=icon_type,
        size=size_preset,
        size_px=size_px,
        icon_size=icon_size_preset,
        icon_size_px=icon_size_px,
    )
