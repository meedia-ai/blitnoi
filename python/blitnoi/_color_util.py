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
# `streamlit.elements.lib.color_util` for Blitnoï.
"""Colors as Streamlit's chart commands read them: hex strings, and RGB(A)
tuples with components from 0 to 255 or from 0.0 to 1.0."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from blitnoi.errors import StreamlitInvalidColorError

# Names the browser resolves to the theme's colors.
BUILTIN_COLOR_NAMES = frozenset(
    {"red", "orange", "yellow", "green", "blue", "violet", "gray", "grey", "primary"}
)


def to_int_color_tuple(color: Any) -> tuple[int, ...]:
    """`color` as an RGBA tuple with components from 0 to 255, as deck.gl
    takes it."""
    if is_hex_color_like(color):
        digits = color[1:]
        if len(digits) in {3, 4}:
            components = [2 * digit for digit in digits]
        else:
            components = [digits[i : i + 2] for i in range(0, len(digits), 2)]
        if len(components) == 3:
            components.append("ff")
        try:
            return tuple(int(component, 16) for component in components)
        except Exception as error:
            raise StreamlitInvalidColorError(color) from error
    if is_color_tuple_like(color):
        return _normalize_tuple(color, _int_formatter, _int_formatter)
    raise StreamlitInvalidColorError(color)


def to_css_color(color: Any) -> Any:
    """`color` as a CSS color that Vega can use."""
    if is_css_color_like(color):
        return color
    if is_color_tuple_like(color):
        components = _normalize_tuple(color, _int_formatter, _float_formatter)
        if len(components) == 3:
            return f"rgb({components[0]}, {components[1]}, {components[2]})"
        if len(components) == 4:
            r, g, b, a = components
            return f"rgba({r}, {g}, {b}, {a})"
    raise StreamlitInvalidColorError(color)


def is_css_color_like(color: object) -> bool:
    return is_hex_color_like(color) or (
        isinstance(color, str) and color.startswith(("rgb(", "rgba("))
    )


def is_hex_color_like(color: object) -> bool:
    return (
        isinstance(color, str)
        and color.startswith("#")
        and color[1:].isalnum()
        and len(color) in {4, 5, 7, 9}
    )


def is_color_tuple_like(color: object) -> bool:
    return (
        isinstance(color, (tuple, list))
        and len(color) in {3, 4}
        and all(isinstance(c, (int, float)) for c in color)
    )


def is_builtin_color_name(color: object) -> bool:
    return isinstance(color, str) and color.lower() in BUILTIN_COLOR_NAMES


def is_color_like(color: object) -> bool:
    """Whether `color` looks like a color, not counting built-in names."""
    return is_css_color_like(color) or is_color_tuple_like(color)


def _normalize_tuple(
    color: Any,
    rgb_formatter: Callable[[Any, Any], Any],
    alpha_formatter: Callable[[Any, Any], Any],
) -> tuple[Any, ...]:
    if len(color) == 3:
        return tuple(rgb_formatter(c, color) for c in color)
    if len(color) == 4:
        *rgb, alpha = color
        return (*(rgb_formatter(c, color) for c in rgb), alpha_formatter(alpha, color))
    raise StreamlitInvalidColorError(color)


def _int_formatter(component: Any, color: Any) -> int:
    """A component from 0 to 255; floats are fractions of 255."""
    if isinstance(component, float):
        component = int(component * 255)
    if isinstance(component, int):
        return min(255, max(component, 0))
    raise StreamlitInvalidColorError(color)


def _float_formatter(component: Any, color: Any) -> float:
    """A component from 0.0 to 1.0; ints are out of 255."""
    if isinstance(component, int):
        component /= 255.0
    if isinstance(component, float):
        return min(1.0, max(component, 0.0))
    raise StreamlitInvalidColorError(color)
