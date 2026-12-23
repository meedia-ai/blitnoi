# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The app installed on a home screen, a Blitnoï extension
(docs/specs/speci_issue_16157.md): a web app manifest, from the
`blitnoi.manifest.*` options.

Streamlit's page declares no manifest: a phone that adds the app to its home
screen names it after the page's title as it loads, and shows a screenshot or
Streamlit's icon. With `blitnoi.manifest.name`, the server serves a manifest
and the app's icon below `_blitnoi/`, and the page links to them, with the
`<meta>` elements iOS reads instead (Tier 1: elements of the head, never a
script). Without it, the page stays Streamlit's.
"""

from __future__ import annotations

import html
import json
import re
import struct
from dataclasses import dataclass
from pathlib import Path

from blitnoi import _config

NAME = "blitnoi.manifest.name"
SHORT_NAME = "blitnoi.manifest.shortName"
DESCRIPTION = "blitnoi.manifest.description"
ICON = "blitnoi.manifest.icon"
THEME_COLOR = "blitnoi.manifest.themeColor"
BACKGROUND_COLOR = "blitnoi.manifest.backgroundColor"
DISPLAY = "blitnoi.manifest.display"
DISPLAYS = ("standalone", "fullscreen", "minimal-ui", "browser")
# Where the files go among the bundle's, and the page's links to them,
# relative as the bundle's own are: they resolve below server.baseUrlPath.
MANIFEST_PATH = "_blitnoi/manifest.webmanifest"
ICON_STEM = "_blitnoi/app-icon"
# The page's style attributes tell Blitnoï's additions apart; these elements
# carry the one of the manifest.
ATTRIBUTE = "data-blitnoi-manifest"
# A color as CSS writes it in a theme: a hexadecimal color, a name, or a
# function of numbers. Nothing that could end the attribute it goes in.
_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}|[a-zA-Z]+|[a-z]+\([0-9.,%/ a-z-]+\)")
_ICON_TYPES = {".png": "image/png", ".svg": "image/svg+xml"}
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class Manifest:
    """The checked `blitnoi.manifest.*` options."""

    name: str
    short_name: str
    description: str
    display: str
    theme_color: str
    background_color: str
    # The icon's file, its type, and its size as the manifest declares it.
    icon: Path | None = None
    icon_type: str = ""
    icon_sizes: str = ""

    @property
    def icon_path(self) -> str:
        suffix = ".svg" if self.icon_type == "image/svg+xml" else ".png"
        return f"{ICON_STEM}{suffix}"


def _option(key: str) -> str:
    value = _config.get_option(key)
    return value.strip() if isinstance(value, str) else ""


def _color(key: str) -> str:
    value = _option(key)
    if value and not _COLOR.fullmatch(value):
        raise ValueError(
            f"Config {key!r} expects a CSS color, such as '#0e1117'. "
            f"Current value: {value}"
        )
    return value


def _png_size(data: bytes, where: Path) -> tuple[int, int]:
    # The header chunk comes first: its width and height, big-endian.
    if len(data) < 24 or not data.startswith(_PNG_SIGNATURE) or data[12:16] != b"IHDR":
        raise ValueError(f"Config {ICON!r}: {where} is not a PNG image.")
    return struct.unpack(">II", data[16:24])


def _icon(script_path: str | Path) -> tuple[Path, str, str] | None:
    value = _option(ICON)
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path(script_path).resolve().parent / path
    icon_type = _ICON_TYPES.get(path.suffix.lower())
    if icon_type is None:
        raise ValueError(
            f"Config {ICON!r} expects a PNG or an SVG image. Current value: {value}"
        )
    if not path.is_file():
        raise ValueError(f"Config {ICON!r}: no file at {path}.")
    if icon_type == "image/svg+xml":
        return path, icon_type, "any"
    width, height = _png_size(path.read_bytes(), path)
    return path, icon_type, f"{width}x{height}"


def configured(script_path: str | Path) -> Manifest | None:
    """The manifest the options give the app; None without a name, where
    the page stays Streamlit's. A wrong option stops the server (FR-2)."""
    name = _option(NAME)
    others = (SHORT_NAME, DESCRIPTION, ICON, THEME_COLOR, BACKGROUND_COLOR)
    if not name:
        given = [key for key in others if _option(key)]
        if given:
            raise ValueError(
                f"Config {given[0]!r} needs {NAME!r}: the name the app is "
                "installed under."
            )
        return None
    display = _option(DISPLAY)
    if display not in DISPLAYS:
        raise ValueError(
            f"Config {DISPLAY!r} expects 'standalone', 'fullscreen', "
            f"'minimal-ui' or 'browser'. Current value: {display}"
        )
    icon = _icon(script_path)
    return Manifest(
        name=name,
        short_name=_option(SHORT_NAME) or name,
        description=_option(DESCRIPTION),
        display=display,
        theme_color=_color(THEME_COLOR),
        background_color=_color(BACKGROUND_COLOR),
        icon=icon[0] if icon else None,
        icon_type=icon[1] if icon else "",
        icon_sizes=icon[2] if icon else "",
    )


def document(manifest: Manifest) -> bytes:
    """The manifest, whose URLs are relative to its own, below `_blitnoi/`:
    the app is one level up, wherever server.baseUrlPath puts it (FR-3)."""
    fields: dict[str, object] = {
        "name": manifest.name,
        "short_name": manifest.short_name,
        "id": "../",
        "start_url": "../",
        "scope": "../",
        "display": manifest.display,
    }
    if manifest.description:
        fields["description"] = manifest.description
    if manifest.theme_color:
        fields["theme_color"] = manifest.theme_color
    if manifest.background_color:
        fields["background_color"] = manifest.background_color
    if manifest.icon is not None:
        fields["icons"] = [
            {
                "src": manifest.icon_path.removeprefix("_blitnoi/"),
                "sizes": manifest.icon_sizes,
                "type": manifest.icon_type,
                "purpose": "any",
            }
        ]
    return json.dumps(fields, ensure_ascii=False, indent=2).encode()


def head_html(manifest: Manifest) -> str:
    """What the page's head gets: the link to the manifest, and what iOS
    reads in its place, which ignores most of it (FR-4)."""
    name = html.escape(manifest.short_name)
    # The browser sends its cookies for the manifest: behind the gate of
    # blitnoi.auth.required, a viewer who signed in gets it.
    tags = [
        (
            f'<link {ATTRIBUTE} rel="manifest" href="./{MANIFEST_PATH}" '
            'crossorigin="use-credentials">'
        ),
        f'<meta {ATTRIBUTE} name="application-name" content="{name}">',
        f'<meta {ATTRIBUTE} name="apple-mobile-web-app-title" content="{name}">',
    ]
    if manifest.display in {"standalone", "fullscreen"}:
        tags.extend(
            f'<meta {ATTRIBUTE} name="{capable}" content="yes">'
            for capable in ("mobile-web-app-capable", "apple-mobile-web-app-capable")
        )
    if manifest.theme_color:
        color = html.escape(manifest.theme_color)
        tags.append(f'<meta {ATTRIBUTE} name="theme-color" content="{color}">')
    # iOS takes a PNG only.
    if manifest.icon is not None and manifest.icon_type == "image/png":
        tags.append(
            f'<link {ATTRIBUTE} rel="apple-touch-icon" href="./{manifest.icon_path}">'
        )
    return "".join(tags)


def page_parts(script_path: str | Path) -> tuple[str | None, list[tuple[str, bytes]]]:
    """What the page's head gets and the files the server serves; nothing
    without `blitnoi.manifest.name`."""
    manifest = configured(script_path)
    if manifest is None:
        return None, []
    files = [(MANIFEST_PATH, document(manifest))]
    if manifest.icon is not None:
        files.append((manifest.icon_path, manifest.icon.read_bytes()))
    return head_html(manifest), files
