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
# Adapted from Streamlit 1.66's `streamlit.commands.echo` for Blitnoï.
"""`st.echo`: runs a `with` block and shows its code, as Streamlit 1.66 does."""

from __future__ import annotations

import ast
import contextlib
import logging
import textwrap
import tokenize
import traceback
from collections.abc import Generator
from typing import Any, Literal

_LOGGER = logging.getLogger(__name__)


@contextlib.contextmanager
def echo(
    code_location: Literal["above", "below"] = "above",
) -> Generator[None]:
    import blitnoi as bn  # noqa: PLC0415 (import cycle)

    if code_location == "below":
        show_code = bn.code
        show_warning = bn.warning
    else:
        # The code goes above the block's elements, in a place kept for it.
        placeholder = bn.empty()
        show_code = placeholder.code
        show_warning = placeholder.warning
    code_string: str | None = None
    error_message: str | None = None
    try:
        # The frame of the `with` statement: this generator's caller's caller.
        frame = traceback.extract_stack()[-3]
        filename, start_line = frame.filename, frame.lineno or 0
        with tokenize.open(filename) as source_file:
            source_lines = source_file.readlines()
        root_node = ast.parse("".join(source_lines))
        line_to_node_map: dict[int, Any] = {}

        def collect_body_statements(node: ast.AST) -> None:
            if not hasattr(node, "body"):
                return
            for child in ast.iter_child_nodes(node):
                if hasattr(child, "lineno"):
                    line_to_node_map[child.lineno] = child  # ty: ignore[invalid-assignment]
                    collect_body_statements(child)

        collect_body_statements(root_node)
        first_body_node = line_to_node_map[start_line].body[0]
        # A decorated function starts at its first decorator.
        first_body_lineno = min(
            [
                first_body_node.lineno,
                *(d.lineno for d in getattr(first_body_node, "decorator_list", [])),
            ]
        )
        echo_block_start_line = first_body_lineno - 1
        echo_block_end_line = line_to_node_map[start_line].end_lineno
        lines_to_display = source_lines[echo_block_start_line:echo_block_end_line]
        code_string = textwrap.dedent("".join(lines_to_display))
    except OSError as err:
        error_message = f"Unable to display code. {err}"
        _LOGGER.warning("%s", error_message, stack_info=True)
    yield  # noqa: RUF075 (as Streamlit: a block that raises shows no code)
    if code_string is not None:
        show_code(code_string, "python")
    elif error_message is not None:
        show_warning(error_message)
