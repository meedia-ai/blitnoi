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
# Parts adapted from Streamlit 1.66's `streamlit.runtime.scriptrunner.magic`
# for Blitnoï.
"""Magic: the script's bare expressions are shown with `st.write`, as
Streamlit 1.66 rewrites them when `runner.magicEnabled` is on.

The script's syntax tree gets an import of this module under Streamlit's
name, `__streamlitmagic__`, and each expression statement that magic shows
becomes a call to `transparent_write`, which returns its value.
"""

from __future__ import annotations

import ast
import sys
from typing import Any, cast

from blitnoi import _config

MAGIC_MODULE_NAME = "__streamlitmagic__"


def transparent_write(*args: Any) -> Any:
    """Shows `args` with `st.write`; returns the value of the expression."""
    import blitnoi as bn  # noqa: PLC0415 (import cycle)

    bn.write(*args)
    if len(args) == 1:
        return args[0]
    return args


def add_magic(code: str | bytes, script_path: str) -> ast.Module:
    """The syntax tree of `code`, with magic added."""
    tree = ast.parse(code, script_path, "exec")
    text = code.decode("utf-8") if isinstance(code, bytes) else code
    file_ends_in_semicolon = _does_file_end_in_semicolon(tree, text)
    _modify_ast_subtree(
        tree, is_root=True, file_ends_in_semicolon=file_ends_in_semicolon
    )
    return tree


# The bytecode of each script, with the source and magic setting it came from.
_compiled: dict[str, tuple[bytes, bool, bool, Any]] = {}


def compile_script(code: bytes, script_path: str) -> Any:
    """The bytecode of a script, with magic when `runner.magicEnabled` is on.

    As Streamlit's script cache does, a script is compiled once: again only
    when its source or the magic setting changed.
    """
    magic = bool(_config.get_option("runner.magicEnabled"))
    # docs/specs/speci_issue_8488.md, FR-5: with the flag, a script that
    # awaits at top level compiles to a coroutine, which `_runner` runs on
    # the session's loop. One that does not compiles to the same bytecode as
    # without it, which `tests/test_async.py` checks.
    top_level_await = bool(_config.get_option("blitnoi.runner.nativeAsyncio"))
    cached = _compiled.get(script_path)
    if cached is not None and cached[:3] == (code, magic, top_level_await):
        return cached[3]
    source: Any = add_magic(code, script_path) if magic else code
    bytecode = compile(
        source,
        script_path,
        "exec",
        flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT if top_level_await else 0,
        dont_inherit=True,
    )
    _compiled[script_path] = (code, magic, top_level_await, bytecode)
    return bytecode


def _modify_ast_subtree(
    tree: Any,
    body_attr: str = "body",
    is_root: bool = False,
    file_ends_in_semicolon: bool = False,
) -> None:
    body = getattr(tree, body_attr)
    for i, node in enumerate(body):
        node_type = type(node)
        if node_type in {
            ast.FunctionDef,
            ast.With,
            ast.AsyncFunctionDef,
            ast.AsyncWith,
        }:
            _modify_ast_subtree(node)
        elif node_type in {ast.For, ast.While, ast.AsyncFor}:
            _modify_ast_subtree(node)
            _modify_ast_subtree(node, "orelse")
        elif node_type is ast.ClassDef:
            # Only the methods: expressions in a class body are not shown.
            for inner_node in node.body:
                if type(inner_node) in {ast.FunctionDef, ast.AsyncFunctionDef}:
                    _modify_ast_subtree(inner_node)
        elif node_type is ast.Try or (
            sys.version_info >= (3, 11) and node_type is ast.TryStar
        ):
            _modify_ast_subtree(node)
            _modify_ast_subtree(node, body_attr="finalbody")
            _modify_ast_subtree(node, body_attr="orelse")
            for handler_node in node.handlers:
                _modify_ast_subtree(handler_node)
        elif node_type is ast.If:
            _modify_ast_subtree(node)
            _modify_ast_subtree(node, "orelse")
        elif node_type is ast.Match:
            for case_node in node.cases:
                _modify_ast_subtree(case_node)
        elif node_type is ast.Expr:
            value = _get_st_write_from_expr(
                node,
                i,
                parent_type=type(tree),
                is_root=is_root,
                is_last_expr=i == len(body) - 1,
                file_ends_in_semicolon=file_ends_in_semicolon,
            )
            if value is not None:
                node.value = value
    if is_root:
        _insert_import_statement(tree)
    ast.fix_missing_locations(tree)


def _insert_import_statement(tree: Any) -> None:
    """Imports this module after the script's first import, or its module
    docstring and first import, so that `from __future__` imports stay first."""
    st_import = ast.Import(
        names=[ast.alias(name="blitnoi._magic", asname=MAGIC_MODULE_NAME)]
    )
    if tree.body and type(tree.body[0]) in {ast.ImportFrom, ast.Import}:
        tree.body.insert(1, st_import)
    elif (
        len(tree.body) > 1
        and type(tree.body[0]) is ast.Expr
        and _is_string_constant_node(tree.body[0].value)
        and type(tree.body[1]) in {ast.ImportFrom, ast.Import}
    ):
        tree.body.insert(2, st_import)
    else:
        tree.body.insert(0, st_import)


def _build_st_write_call(nodes: list[Any]) -> ast.Call:
    return ast.Call(
        func=ast.Attribute(
            attr="transparent_write",
            value=ast.Name(id=MAGIC_MODULE_NAME, ctx=ast.Load()),
            ctx=ast.Load(),
        ),
        args=nodes,
        keywords=[],
    )


def _get_st_write_from_expr(
    node: Any,
    i: int,
    parent_type: Any,
    is_root: bool,
    is_last_expr: bool,
    file_ends_in_semicolon: bool,
) -> ast.Call | None:
    # Calls are not shown, but for the script's last expression, as in a
    # notebook, when `magic.displayLastExprIfNoSemicolon` is on.
    if type(node.value) is ast.Call and not _is_displayable_last_expr(
        is_root, is_last_expr, file_ends_in_semicolon
    ):
        return None
    if _is_docstring_node(
        node.value, i, parent_type
    ) and not _should_display_docstring_like_node_anyway(is_root):
        return None
    if type(node.value) in {ast.Yield, ast.YieldFrom, ast.Await}:
        return None
    # A tuple is shown as its items, side by side.
    args = node.value.elts if type(node.value) is ast.Tuple else [node.value]
    return _build_st_write_call(args)


def _is_string_constant_node(node: Any) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _is_docstring_node(node: Any, node_index: int, parent_type: Any) -> bool:
    return (
        node_index == 0
        and _is_string_constant_node(node)
        and parent_type in {ast.FunctionDef, ast.AsyncFunctionDef, ast.Module}
    )


def _does_file_end_in_semicolon(tree: Any, code: str) -> bool:
    if not _config.get_option("magic.displayLastExprIfNoSemicolon"):
        return False
    if len(tree.body) == 0:
        return False
    last_line_num = getattr(tree.body[-1], "end_lineno", None)
    if last_line_num is None:
        return False
    # The ends of line as Streamlit reads them, each a "\n": a Windows one
    # would leave its "\r" after the semicolon.
    lines = code.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return cast("bool", lines[last_line_num - 1].strip(" ").endswith(";"))


def _is_displayable_last_expr(
    is_root: bool, is_last_expr: bool, file_ends_in_semicolon: bool
) -> bool:
    return (
        is_last_expr
        and is_root
        and not file_ends_in_semicolon
        and _config.get_option("magic.displayLastExprIfNoSemicolon")
    )


def _should_display_docstring_like_node_anyway(is_root: bool) -> bool:
    return _config.get_option("magic.displayRootDocString") and is_root
