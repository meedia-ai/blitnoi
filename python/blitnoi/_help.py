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
# Parts adapted from Streamlit 1.66's `streamlit.elements.help` for Blitnoï.
"""st.help: the name, value, documentation and members of an object, read as
Streamlit 1.66 reads them."""

from __future__ import annotations

import ast
import contextlib
import inspect
import os
import re
import types
from typing import TYPE_CHECKING, Any

import blitnoi
from blitnoi import _agent_spec, _blitnoi
from blitnoi._branding import blitnoized, is_framework_object
from blitnoi._caching import CachedFunc
from blitnoi._commands import _MEM_ADDRESS, _check_width
from blitnoi._secrets import Secrets

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

# Frames in this directory are Blitnoï's; the caller is the first other one.
_PACKAGE_DIR = os.path.realpath(os.path.dirname(blitnoi.__file__))
# Signatures of commands that Streamlit shows without their first parameter.
_CONFUSING_SIG_PREFIXES = ("(element, ",)


def help(  # noqa: A001 (Streamlit's name)
    self: DeltaGenerator, obj: Any = blitnoi, *, width: int | str = "stretch"
) -> DeltaGenerator:
    _check_width(width, allow_content=False)
    name = _get_variable_name()
    obj_type = _get_type_as_str(obj)
    doc_string = _get_docstring(obj)
    value = _get_value(obj, name)
    members = _get_members(obj)
    return self._enqueue(
        _blitnoi.help_info(
            name=name or "",
            type=obj_type,
            doc_string=doc_string or "",
            value=value or "",
            members=members,
            width=width,
        ),
        agent_props=(
            _agent_spec.element(
                "help",
                name=name or None,
                type=obj_type or None,
                doc_string=doc_string or None,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def _get_name(obj: object) -> str | None:
    return getattr(obj, "__qualname__", None) or getattr(obj, "__name__", None)


def _get_signature(obj: object) -> str | None:
    if not inspect.isclass(obj) and not callable(obj):
        return None
    try:
        signature = str(inspect.signature(obj))
    except (ValueError, NameError):
        signature = "(...)"
    except TypeError:
        return None
    is_delta_generator = False
    with contextlib.suppress(AttributeError):
        is_delta_generator = obj.__module__ == "blitnoi._delta_generator"
    if is_delta_generator:
        for prefix in _CONFUSING_SIG_PREFIXES:
            if signature.startswith(prefix):
                signature = signature.replace(prefix, "(")
                break
    return signature


def _get_docstring(obj: object) -> str | None:
    doc_string = inspect.getdoc(obj)
    if doc_string is None:
        # An instance without documentation shows its class's.
        obj_type = type(obj)
        if (
            obj_type is not type
            and obj_type is not types.ModuleType
            and not inspect.isfunction(obj)
            and not inspect.ismethod(obj)
            and obj_type is not CachedFunc
        ):
            doc_string = inspect.getdoc(obj_type)
    if not doc_string:
        return None
    # The framework's docstrings name Blitnoï on the page (extensions policy,
    # P-4); a script's objects keep theirs.
    if is_framework_object(obj, "blitnoi"):
        doc_string = blitnoized(doc_string)
    return doc_string.strip()


def _get_variable_name() -> str | None:
    """The code the caller passed to st.help or st.write, such as `df.head`."""
    code = _get_current_line_of_code()
    return None if code is None else _get_variable_name_from_code(code)


def _get_variable_name_from_code(code: str) -> str | None:
    tree = ast.parse(code)
    if not _is_command(tree, "help") and not _is_command(tree, "write"):
        # A line such as `x,` in magic, as in Streamlit.
        return code.removesuffix(",")
    arg_node = _get_command_arg(tree)
    if not arg_node:
        return None
    if type(arg_node) is ast.NamedExpr:
        if type(arg_node.target) is ast.Name:
            return arg_node.target.id
    elif type(arg_node) is ast.Constant:
        return None
    code_lines = code.split("\n")
    start_offset = arg_node.col_offset
    if len(code_lines) > 1:
        first_line = code_lines[arg_node.lineno - 1]
        end_offset = None
    else:
        first_line = code_lines[0]
        end_offset = getattr(arg_node, "end_col_offset", -1)
    return first_line[start_offset:end_offset]


_NEWLINES = re.compile(r"[\n\r]+")


def _get_current_line_of_code() -> str | None:
    caller_frame = _get_caller_frame()
    if caller_frame is None or not caller_frame.code_context:
        return None
    code = "".join(caller_frame.code_context)
    return re.sub(_NEWLINES, "", code.strip())


def _get_caller_frame() -> inspect.FrameInfo | None:
    for frame in inspect.stack():
        if frame.code_context is None:
            return None
        if not _is_internal_frame(frame):
            return frame
    return None


def _is_internal_frame(frame: inspect.FrameInfo) -> bool:
    try:
        resolved = os.path.realpath(frame.filename)
    except (OSError, ValueError):
        return False
    return resolved.startswith(_PACKAGE_DIR + os.sep)


def _is_command(tree: Any, command_name: str) -> bool:
    root_node = tree.body[0].value
    if not isinstance(root_node, ast.Call):
        return False
    return (
        getattr(root_node.func, "id", None) == command_name
        or getattr(root_node.func, "attr", None) == command_name
    )


def _get_command_arg(tree: ast.Module) -> ast.expr | None:
    root_node = tree.body[0].value  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    return root_node.args[0] if root_node.args else None


def _get_type_as_str(obj: object) -> str:
    return "class" if inspect.isclass(obj) else type(obj).__name__


def _get_weight(value: Any) -> int:
    """Members sort modules last, then classes, then callables."""
    if inspect.ismodule(value):
        return 3
    if inspect.isclass(value):
        return 2
    if callable(value):
        return 1
    return 0


def _get_value(obj: object, var_name: str | None) -> str | None:
    value = _get_human_readable_value(obj)
    if value is not None:
        return value
    name = _get_name(obj)
    if name:
        name_obj = obj
    else:
        name_obj = type(obj)
        name = _get_name(name_obj)
    module = getattr(name_obj, "__module__", None)
    signature = _get_signature(name_obj) or ""
    if name:
        value = f"{module}.{name}{signature}" if module else f"{name}{signature}"
    return None if value == var_name else value


def _get_human_readable_value(value: Any) -> str | None:
    if isinstance(value, Secrets):
        # Never shows secrets.
        return None
    if inspect.isclass(value) or inspect.ismodule(value) or callable(value):
        return None
    value_str = repr(value)
    if isinstance(value, str):
        return _shorten(value_str)
    if _MEM_ADDRESS.match(value_str):
        return None
    return _shorten(value_str)


def _shorten(text: str, length: int = 300) -> str:
    text = text.strip()
    return text[:length] + "..." if len(text) > length else text


def _is_computed_property(obj: object, attr_name: str) -> bool:
    obj_class = getattr(obj, "__class__", None)
    if not obj_class:
        return False
    for parent_class in inspect.getmro(obj_class):
        class_attr = getattr(parent_class, attr_name, None)
        if class_attr is None:
            continue
        if isinstance(class_attr, property) or inspect.isgetsetdescriptor(class_attr):
            return True
    return False


def _get_members(
    obj: object,
) -> list[tuple[str, str, str | None, str | None]]:
    """The public members as (name, type, value, first line of doc), which
    Streamlit sorts by weight, then name; modules are left out."""
    members = []
    for attr_name in dir(obj):
        if attr_name.startswith("_"):
            continue
        try:
            if _is_computed_property(obj, attr_name):
                # Properties are not computed, only documented.
                parent_attr = getattr(obj.__class__, attr_name)
                member_type = "property"
                weight = 0
                member_docs = _get_docstring(parent_attr)
                member_value = None
            else:
                attr_value = getattr(obj, attr_name)
                weight = _get_weight(attr_value)
                member_value = _get_human_readable_value(attr_value)
                member_type = _get_type_as_str(attr_value)
                member_docs = (
                    _get_docstring(attr_value) if member_value is None else None
                )
        except AttributeError:
            continue
        if member_type == "module":
            continue
        first_line = None if member_docs is None else member_docs.partition("\n")[0]
        members.append((weight, (attr_name, member_type, member_value, first_line)))
    members.sort(key=lambda member: (member[0], member[1][0]))
    return [member for _, member in members]
