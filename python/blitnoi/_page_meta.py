# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The page's metadata, a Blitnoï extension (docs/specs/speci_issue_7648.md):
the title, the description and the preview that search engines and link
previews read, from the `blitnoi.meta.*` options.

Crawlers and the bots that draw a link's preview, in a chat or on a social
network, read the HTML the server sends and run no script. Streamlit's page
says nothing in it but its title, the framework's name: whatever the script
sets with `st.set_page_config` comes later, from a script. With these options,
the page Blitnoï serves carries the app's title, a description, the Open Graph
and Twitter card elements, the canonical URL and the robots' instructions
(Tier 1: elements of the head, never a script). Without them, the page stays
Streamlit's.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from pathlib import Path

from blitnoi import _config

TITLE = "blitnoi.meta.title"
DESCRIPTION = "blitnoi.meta.description"
URL = "blitnoi.meta.url"
IMAGE = "blitnoi.meta.image"
SITE_NAME = "blitnoi.meta.siteName"
AUTHOR = "blitnoi.meta.author"
ROBOTS = "blitnoi.meta.robots"
OPTIONS = (TITLE, DESCRIPTION, URL, IMAGE, SITE_NAME, AUTHOR, ROBOTS)
# Where a preview image of the app's own goes among the bundle's files.
IMAGE_STEM = "_blitnoi/preview"
ATTRIBUTE = "data-blitnoi-meta"
_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


@dataclass(frozen=True)
class Meta:
    """The checked `blitnoi.meta.*` options."""

    title: str = ""
    description: str = ""
    url: str = ""
    site_name: str = ""
    author: str = ""
    robots: str = ""
    # The preview: its absolute URL, and the file served for it, if the
    # app has one.
    image_url: str = ""
    image_file: Path | None = None
    image_path: str = ""


def _option(key: str) -> str:
    value = _config.get_option(key)
    return value.strip() if isinstance(value, str) else ""


def _is_web_url(value: str) -> bool:
    return value.startswith(("https://", "http://")) and len(value) > len("https://")


def configured(script_path: str | Path) -> Meta | None:
    """The metadata the options give the page; None when none is set, where
    the page stays Streamlit's. A wrong option stops the server (FR-2)."""
    values = {key: _option(key) for key in OPTIONS}
    if not any(values.values()):
        return None
    url = values[URL]
    if url and not _is_web_url(url):
        raise ValueError(
            f"Config {URL!r} expects the app's public address, starting with "
            f"https:// or http://. Current value: {url}"
        )
    image = values[IMAGE]
    image_url, image_file, image_path = "", None, ""
    if _is_web_url(image):
        image_url = image
    elif image:
        path = Path(image).expanduser()
        if not path.is_absolute():
            path = Path(script_path).resolve().parent / path
        suffix = path.suffix.lower()
        if suffix not in _IMAGE_TYPES:
            raise ValueError(
                f"Config {IMAGE!r} expects a PNG, JPEG, WebP or GIF image, or "
                f"its address. Current value: {image}"
            )
        if not path.is_file():
            raise ValueError(f"Config {IMAGE!r}: no file at {path}.")
        if not url:
            # Previews take an absolute address only.
            raise ValueError(
                f"Config {IMAGE!r} names a file, which needs {URL!r}: link "
                "previews fetch the image by its full address."
            )
        image_file, image_path = path, f"{IMAGE_STEM}{suffix}"
        image_url = f"{url.rstrip('/')}/{image_path}"
    return Meta(
        title=values[TITLE],
        description=values[DESCRIPTION],
        url=url,
        site_name=values[SITE_NAME],
        author=values[AUTHOR],
        robots=values[ROBOTS],
        image_url=image_url,
        image_file=image_file,
        image_path=image_path,
    )


def head_html(meta: Meta) -> str:
    """The elements of the page's head (FR-4), each value escaped."""

    def tag(kind: str, name: str, value: str) -> str:
        return (
            f'<meta {ATTRIBUTE} {kind}="{name}" content="{html.escape(value)}">'
            if value
            else ""
        )

    tags = [
        tag("name", "description", meta.description),
        tag("name", "author", meta.author),
        tag("name", "robots", meta.robots),
        tag("property", "og:type", "website"),
        tag("property", "og:title", meta.title),
        tag("property", "og:description", meta.description),
        tag("property", "og:url", meta.url),
        tag("property", "og:site_name", meta.site_name),
        tag("property", "og:image", meta.image_url),
        tag(
            "name",
            "twitter:card",
            "summary_large_image" if meta.image_url else "summary",
        ),
        tag("name", "twitter:title", meta.title),
        tag("name", "twitter:description", meta.description),
        tag("name", "twitter:image", meta.image_url),
    ]
    if meta.url:
        tags.append(
            f'<link {ATTRIBUTE} rel="canonical" href="{html.escape(meta.url)}">'
        )
    return "".join(tags)


def page_parts(
    script_path: str | Path,
) -> tuple[str | None, list[tuple[str, bytes]], str | None]:
    """What the page's head gets, the files the server serves, and the
    page's title, escaped; nothing without a `blitnoi.meta.*` option."""
    meta = configured(script_path)
    if meta is None:
        return None, [], None
    files = []
    if meta.image_file is not None:
        files.append((meta.image_path, meta.image_file.read_bytes()))
    return head_html(meta), files, html.escape(meta.title) if meta.title else None
