# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`blitnoi docs` and `blitnoi config show`, as `streamlit docs` and `streamlit
config show`: the signature and docstring of a command, and every
configuration option with its description, its default and its value.

The agents' skills (`blitnoi skills`) send an assistant to both, to read the
current API before writing code. `blitnoi docs` resolves `bn.ext.*` too, and a
command's docstring ends with the "Blitnoï extensions" section of what Blitnoï
adds to it; `config show` lists the `blitnoi.*` options after Streamlit's.
"""

from __future__ import annotations

import inspect
import re
import sys
import webbrowser
from typing import Any

DOCS_URL = "https://docs.streamlit.io"
_PREFIXES = ("streamlit.", "blitnoi.", "st.", "bn.")


def resolve(command: str) -> tuple[str, Any] | None:
    """The public command `command` names, as Streamlit resolves it: with or
    without `st.`, `streamlit.`, `bn.` or `blitnoi.`, and through namespaces
    such as `st.column_config` and `bn.ext`. Returns the name to show and
    the object; None when nothing public has that name."""
    import blitnoi  # noqa: PLC0415 (the package imports this module's caller)

    name = command.strip()
    for prefix in _PREFIXES:
        if name.startswith(prefix):
            name = name.removeprefix(prefix)
            break
    if not name:
        return None
    obj: Any = blitnoi
    parts = name.split(".")
    for index, part in enumerate(parts):
        # As Streamlit: genuine public attributes only, and a computed one
        # only last, kept as its descriptor so that nothing runs.
        # A module's `__all__` names what it loads when first used, such as
        # `bn.ext.auth`.
        public = set(dir(obj)) | set(getattr(obj, "__all__", ()))
        if not part or part.startswith("_") or part not in public:
            return None
        try:
            static = inspect.getattr_static(obj, part)
        except AttributeError:
            try:
                obj = getattr(obj, part)
            except Exception:  # noqa: BLE001
                return None
            continue
        if isinstance(static, property) or inspect.isgetsetdescriptor(static):
            if index != len(parts) - 1:
                return None
            obj = static
            continue
        try:
            obj = getattr(obj, part)
        except Exception:  # noqa: BLE001
            return None
    prefix = "bn." if parts[0] == "ext" else "st."
    return f"{prefix}{name}", obj


def format_docs(display_name: str, obj: Any) -> str:
    """The signature and the docstring, as `streamlit docs` prints them."""
    from blitnoi import _help  # noqa: PLC0415

    signature = _help._get_signature(obj)
    docstring = _help._get_docstring(obj)
    header = f"{display_name}{signature}" if signature else display_name
    return f"{header}\n\n{docstring}" if docstring else header


def docs(command: str | None) -> int:
    """`blitnoi docs [COMMAND]`."""
    if command is None:
        print("Showing help page in browser...")
        webbrowser.open(DOCS_URL)
        return 0
    resolved = resolve(command)
    if resolved is None:
        print(
            f"Error: No public Streamlit command found matching {command!r}.\n"
            "Provide a command such as 'st.number_input', 'number_input', "
            "'st.column_config.NumberColumn' or 'bn.ext.end'.",
            file=sys.stderr,
        )
        return 2
    print(format_docs(*resolved))
    return 0


# `config show`.


_TOML_ESCAPES = {
    "\b": "\\b",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
    '"': '\\"',
    "\\": "\\\\",
}
_TOML_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
_TOML_LINE_SEPARATORS = frozenset({0x85, 0x2028, 0x2029})


def _toml_value(value: Any, *, nest_level: int = 0) -> str | None:
    """A value as Streamlit 1.66's TOML writer writes it for `streamlit
    config show` (#17342): an array one item per line, a table inline; None
    for a value it leaves out."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, list | tuple):
        if not value:
            return "[]"
        indent = "    " * (nest_level + 1)
        body = ",\n".join(
            indent + (_toml_value(item, nest_level=nest_level + 1) or "")
            for item in value
        )
        return f"[\n{body},\n{'    ' * nest_level}]"
    if isinstance(value, dict):
        if not value:
            return "{}"
        parts = [
            f"{_toml_key(key)} = {_toml_value(item)}" for key, item in value.items()
        ]
        return "{ " + ", ".join(parts) + " }"
    return _toml_string(str(value))


def _toml_key(key: str) -> str:
    return key if _TOML_BARE_KEY.fullmatch(key) else _toml_string(key)


def _toml_string(value: str) -> str:
    """A TOML basic string, on one line: the short escapes, a raw tab, and
    `\\uXXXX` for the other control characters and the line separators."""
    parts = ['"']
    for char in value:
        codepoint = ord(char)
        if char in _TOML_ESCAPES:
            parts.append(_TOML_ESCAPES[char])
        elif char == "\t" or (
            codepoint >= 0x20
            and codepoint != 0x7F
            and codepoint not in _TOML_LINE_SEPARATORS
        ):
            parts.append(char)
        else:
            parts.append(f"\\u{codepoint:04x}")
    parts.append('"')
    return "".join(parts)


def _clean(text: str) -> str:
    return re.sub(r" +", " ", text)


def _paragraphs(text: str) -> list[str]:
    text = text.strip("\n")
    return [
        "\n".join(_clean(line) for line in paragraph.split("\n"))
        for paragraph in text.split("\n\n")
    ]


def show_config(*, color: bool | None = None) -> str:
    """Every option, section by section: Streamlit's with their
    descriptions, then Blitnoï's, each with its default, and its value when
    it was set, as `streamlit config show` prints them."""
    from blitnoi import (  # noqa: PLC0415
        _config,
        _config_descriptions,
        _config_extensions,
        _config_options,
    )

    if color is None:
        color = sys.stdout.isatty()

    def style(text: str, *, bold: bool = False, green: bool = False) -> str:
        if not color:
            return text
        codes = ([1] if bold else []) + ([32] if green else [])
        return (
            f"\x1b[{';'.join(str(code) for code in codes)}m{text}\x1b[0m"
            if codes
            else text
        )

    out = [
        "",
        " # Below are all the sections and options you can have in",
        " ~/.streamlit/config.toml.",
        " ",
    ]

    def comment(text: str, *, bold: bool = False) -> None:
        out.append("# " + style(text, bold=bold))

    def option(key: str, description: str, default: Any) -> None:
        name = key.rsplit(".", 1)[-1]
        paragraphs = _paragraphs(description) if description else []
        for index, paragraph in enumerate(paragraphs):
            lines = paragraph.rstrip().split("\n")
            if lines and not lines[0].strip():
                lines = lines[1:]
            for line in lines:
                comment(line.lstrip(), bold=index == 0)
            if index != len(paragraphs) - 1:
                comment("")
        toml_default = _toml_value(default)
        if toml_default is not None:
            if out[-1] != "#":
                comment("")
            first, *rest = toml_default.splitlines()
            comment(f"Default: {first}")
            for line in rest:
                comment(line)
        where = _config._where.get(key, _config._DEFAULT_DEFINITION)
        manual = where != _config._DEFAULT_DEFINITION
        if manual:
            if out[-1] != "# ":
                comment("")
            comment(f"The value below was set in {where}")
        value = _toml_value(_config.get_option(key))
        setting = f"# {name} =" if value is None else f"{name} = {value}"
        if value is not None and not manual:
            # Each line, so that a value on several stays commented out.
            setting = "\n".join(f"# {line}" for line in setting.splitlines())
        out.append(style(setting + "\n", green=True))

    _config._ensure_loaded()
    for section in _config_descriptions.SECTIONS:
        keys = [
            key
            for key in _config_options.OPTIONS
            if key.rsplit(".", 1)[0] == section and key in _config_descriptions.OPTIONS
        ]
        if not keys:
            continue
        out.extend(["", style(f"[{section}]", bold=True, green=True), ""])
        for key in keys:
            option(
                key,
                _config_descriptions.OPTIONS[key],
                _config_options.OPTIONS[key][0],
            )
    # Blitnoï's options (docs/extensions/), section by section.
    sections: dict[str, list[str]] = {}
    for key in _config_extensions.OPTIONS:
        sections.setdefault(key.rsplit(".", 1)[0], []).append(key)
    for section, keys in sections.items():
        out.extend(["", style(f"[{section}]", bold=True, green=True), ""])
        for key in keys:
            option(
                key,
                "A Blitnoï extension: see docs/extensions/.",
                _config_extensions.OPTIONS[key][0],
            )
    return "\n".join(out)
