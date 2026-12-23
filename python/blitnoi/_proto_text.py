# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The protobuf text format of the few messages whose text Streamlit hashes
into element IDs, or shows in a repr, written without protobuf."""

from __future__ import annotations

from typing import Any

# The escapes of protobuf's `text_encoding.CEscape`, for bytes.
_ESCAPES = {
    ord("\n"): r"\n",
    ord("\r"): r"\r",
    ord("\t"): r"\t",
    ord('"'): r"\"",
    ord("'"): r"\'",
    ord("\\"): r"\\",
}


def _escape_bytes(data: bytes) -> str:
    """Bytes as the text format writes them: printable ASCII as is, the
    rest as C escapes, in octal."""
    out = []
    for byte in data:
        if byte in _ESCAPES:
            out.append(_ESCAPES[byte])
        elif byte < 0x20 or byte >= 0x7F:
            out.append(f"\\{byte:03o}")
        else:
            out.append(chr(byte))
    return "".join(out)


def _escape_string(text: str) -> str:
    """A string as the text format writes it: UTF-8, with the same escapes
    as bytes."""
    return _escape_bytes(text.encode("utf-8"))


def _special_arg_text(key: str, data: bytes | None, arrow: Any) -> str:
    lines = [f'key: "{_escape_string(key)}"']
    if data is not None:
        lines.append(f'bytes: "{_escape_bytes(data)}"')
    elif arrow is not None:
        table, index, columns, styler = arrow
        lines.append("arrow_dataframe {")
        lines.append("  data {")
        for name, value in (("data", table), ("index", index), ("columns", columns)):
            if value:
                lines.append(f'    {name}: "{_escape_bytes(value)}"')
        if styler is not None:
            uuid, caption, styles, display_values = styler
            lines.append("    styler {")
            for name, value in (
                ("uuid", uuid),
                ("caption", caption),
                ("styles", styles),
            ):
                if value:
                    lines.append(f'      {name}: "{_escape_string(value)}"')
            if display_values:
                lines.append(f'      display_values: "{_escape_bytes(display_values)}"')
            lines.append("    }")
        lines.append("  }")
        lines.append("}")
    return "\n".join(lines) + "\n"


def special_args_repr(special_args: list[tuple[str, Any, Any]]) -> str:
    """`str()` of the list of SpecialArg messages of a component, whose
    `repr` is their text format."""
    return "[" + ", ".join(_special_arg_text(*arg) for arg in special_args) + "]"


# Block.Expandable's enums, by number.
_EXPANDABLE_TYPES = ("DEFAULT", "COMPACT", "STEP")
_EXPANDABLE_STATES = ("STATE_UNDEFINED", "RUNNING", "COMPLETE", "ERROR")


def status_block_text(
    *,
    label: str,
    expanded: bool | None,
    icon: str,
    expandable_type: int,
    state: int,
    width: int | str,
) -> str:
    """The text of the `Block` of an `st.status`, which Streamlit's
    `StatusContainer` shows in its repr, as `str()` of the message gives it."""
    lines = ["expandable {", f'  label: "{_escape_string(label)}"']
    if expanded is not None:
        lines.append(f"  expanded: {str(expanded).lower()}")
    if icon:
        lines.append(f'  icon: "{_escape_string(icon)}"')
    if expandable_type:
        lines.append(f"  type: {_EXPANDABLE_TYPES[expandable_type]}")
    if state:
        lines.append(f"  state: {_EXPANDABLE_STATES[state]}")
    lines += ["}", "allow_empty: true", "width_config {"]
    if isinstance(width, int):
        lines.append(f"  pixel_width: {width}")
    else:
        lines.append(f"  use_{width}: true")
    lines.append("}")
    return "\n".join(lines) + "\n"
