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
# Adapted from Streamlit 1.66's `streamlit.command_suggestions` for Blitnoï.
"""The message of an unknown `st.*` name, as Streamlit 1.66 writes it: the
successors of a removed name, or close matches of a typo.

The message names the `blitnoi` module, which is the one that lacks the
attribute; the names it suggests keep Streamlit's `st.` prefix, as every
other message of Blitnoï does.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from types import ModuleType
from typing import Final

# Former public names, and the `st.*` names that replace them. A retired name
# with several successors, such as `st.cache`, lists them all.
_REMOVED: Final[Mapping[str, tuple[str, ...]]] = {
    "beta_color_picker": ("color_picker",),
    "beta_columns": ("columns",),
    "beta_container": ("container",),
    "beta_expander": ("expander",),
    "beta_secrets": ("secrets",),
    "beta_set_page_config": ("set_page_config",),
    "cache": ("cache_data", "cache_resource"),
    "experimental_audio_input": ("audio_input",),
    "experimental_connection": ("connection",),
    "experimental_data_editor": ("data_editor",),
    "experimental_dialog": ("dialog",),
    "experimental_fragment": ("fragment",),
    "experimental_get_query_params": ("query_params",),
    "experimental_memo": ("cache_data",),
    "experimental_rerun": ("rerun",),
    "experimental_set_query_params": ("query_params",),
    "experimental_show": ("write",),
    "experimental_singleton": ("cache_resource",),
    "experimental_user": ("user",),
}

# The module namespaces a typo may be close to; other modules that end up in
# the package's namespace are not suggested.
_NAMESPACES: Final = frozenset({"column_config", "components", "typing"})

_CUTOFF: Final = 0.8
_MAX_MATCHES: Final = 3
# A suggestion is at most one character longer or shorter: a typo.
_MAX_LENGTH_DELTA: Final = 1


def public_names(module: ModuleType, lazy: Collection[str] = ()) -> frozenset[str]:
    """The public names of `module` a typo may be close to, with the names
    that load when first used (`lazy`), such as `st.connection`."""
    # A copy: a submodule imported meanwhile would change the dictionary.
    namespace = dict(vars(module))
    names = {
        key
        for key, value in namespace.items()
        if not key.startswith("_") and not isinstance(value, ModuleType)
    }
    names.update(name for name in _NAMESPACES if name in namespace)
    names.update(name for name in lazy if not name.startswith("_"))
    return frozenset(names)


def suggestions(name: str, catalog: Collection[str]) -> tuple[str, ...]:
    """The close matches of `name` in `catalog`, of nearly its length."""
    # Here, so that importing this module does not import difflib.
    import difflib  # noqa: PLC0415

    return tuple(
        match
        for match in difflib.get_close_matches(
            name, catalog, n=_MAX_MATCHES, cutoff=_CUTOFF
        )
        if abs(len(match) - len(name)) <= _MAX_LENGTH_DELTA
    )


def message(name: str, module: ModuleType, lazy: Collection[str] = ()) -> str:
    """The message of the `AttributeError` for `name`, missing on `module`."""
    prefix = f"module {module.__name__!r} has no attribute {name!r}"
    if name.startswith("_"):
        return prefix

    replacements = _REMOVED.get(name)
    if replacements is not None:
        return (
            f"{prefix}. st.{name} has been removed. "
            f"Use {_st_names(replacements)} instead."
        )
    # Its successor is a component, not an `st.*` name.
    if name == "bokeh_chart":
        return (
            f"{prefix}. st.{name} has been removed. "
            "Use the streamlit-bokeh component instead."
        )

    catalog = public_names(module, lazy)
    # Close to no name, and replaced by no single one: the input widgets.
    if name == "input":
        inputs = sorted(command for command in catalog if command.endswith("_input"))
        if not inputs:
            return prefix
        return f"{prefix}. Use a specific input command such as {_st_names(inputs)}."

    matches = suggestions(name, catalog)
    if matches:
        return f"{prefix}. Did you mean {_st_names(matches)}?"
    return prefix


def _st_names(names: Collection[str]) -> str:
    labeled = [f"st.{name}" for name in names]
    if len(labeled) <= 2:
        return " or ".join(labeled)
    return f"{', '.join(labeled[:-1])}, or {labeled[-1]}"
