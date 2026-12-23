# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`st.graphviz_chart`, with the signature and rules of Streamlit 1.66: the
graph goes to the browser in the DOT language, which lays it out."""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _alt, _blitnoi
from blitnoi._commands import _check_height, _check_width
from blitnoi.errors import StreamlitInvalidParameterTypeError

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

_LOGGER = logging.getLogger(__name__)
_USE_CONTAINER_WIDTH_WARNING = (
    "Please replace `use_container_width` with `width`.\n\n`use_container_width` "
    "will be removed after 2025-12-31.\n\nFor `use_container_width=True`, use "
    "`width='stretch'`. For `use_container_width=False`, use `width='content'`."
)
# The graph classes of the graphviz package, before and since its 0.18.
_GRAPHVIZ_TYPES = frozenset(
    {
        "graphviz.dot.Graph",
        "graphviz.dot.Digraph",
        "graphviz.graphs.Graph",
        "graphviz.graphs.Digraph",
        "graphviz.sources.Source",
    }
)


def graphviz_chart(
    self: DeltaGenerator,
    figure_or_dot: Any,
    use_container_width: bool | None = None,
    *,
    width: int | str = "content",
    height: int | str = "content",
    alt: str | None = None,
) -> DeltaGenerator:
    if use_container_width is not None:
        _LOGGER.warning(_USE_CONTAINER_WIDTH_WARNING)
        width = "stretch" if use_container_width else "content"
    # As in Streamlit, the element's ID is its place on the page.
    delta_path = self._get_delta_path_str()
    element_id = hashlib.blake2b(delta_path.encode(), digest_size=16).hexdigest()
    if is_graphviz_chart(figure_or_dot):
        dot, engine = figure_or_dot.source, figure_or_dot.engine
    elif isinstance(figure_or_dot, str):
        dot, engine = figure_or_dot, "dot"
    else:
        raise StreamlitInvalidParameterTypeError(
            "figure_or_dot",
            type(figure_or_dot).__name__,
            ["graphviz.Graph", "graphviz.Digraph", "graphviz.Source", "str"],
        )
    _check_width(width, allow_content=True)
    _check_height(height, allow_content=True)
    normalized_alt = _alt.normalize_alt(alt)
    return self._enqueue(
        _blitnoi.graphviz_chart(
            dot,
            engine=engine,
            element_id=element_id,
            width=width,
            height=height,
            alt=normalized_alt,
        ),
        # As DOT source, whether the author passed DOT or a graph object
        # (Streamlit 1.67).
        agent_props=(
            _agent_spec.element(
                "graphviz_chart",
                figure_or_dot=dot if _agent_spec.is_recording() else None,
                engine=engine or None,
                alt=normalized_alt or None,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def is_graphviz_chart(value: Any) -> bool:
    """Whether `value` is a graph of the graphviz package."""
    return f"{type(value).__module__}.{type(value).__qualname__}" in _GRAPHVIZ_TYPES
