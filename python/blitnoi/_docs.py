# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The documentation of Streamlit's API as Blitnoï has it: each object Streamlit
documents takes Streamlit's docstring, which `help()`, the editors and
`st.help` show, followed by a "Blitnoï extensions" section for the parameters
and behaviors Blitnoï adds (docs/specs/extensions_policy.md, A-6).

The docstrings are Streamlit's, generated into `_streamlit_docstrings` by
scripts/generate-streamlit-docstrings.py, by the module of Blitnoï's API that
reaches the object: each such module documents its objects when it loads,
with `document`. The docstrings in Blitnoï's sources tell how the code works;
they give way to Streamlit's.

What Blitnoï adds registers with `extends`, in numpydoc: one entry per
parameter, as in a "Parameters" section.
"""

from __future__ import annotations

import inspect
import textwrap
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")

_EXTENSIONS = "__blitnoi_extensions__"
_STREAMLIT_DOC = "__blitnoi_streamlit_doc__"
_HEADING = "Blitnoï extensions\n-----------------\n"


def extends(*entries: str) -> Callable[[T], T]:
    """Decorates a command with the entries of its "Blitnoï extensions"
    section."""

    def decorate(obj: T) -> T:
        extend(obj, *entries)
        return obj

    return decorate


def extend(obj: Any, *entries: str) -> None:
    """Adds entries to the "Blitnoï extensions" section of `obj`'s
    documentation, once each."""
    target = _target(obj)
    known = vars(target).get(_EXTENSIONS)
    if known is None:
        known = []
        setattr(target, _EXTENSIONS, known)
    for item in entries:
        entry = _entry(item)
        if entry not in known:
            known.append(entry)
    base = vars(target).get(_STREAMLIT_DOC)
    if base is not None:
        # Documented already: the section follows.
        target.__doc__ = _with_extensions(base, target)


def _entry(text: str) -> str:
    """An entry in numpydoc: its first line names it, the others, indented,
    describe it, wrapped as Streamlit wraps its docstrings."""
    name, _, description = textwrap.dedent(text).strip("\n").partition("\n")
    words = " ".join(description.split())
    return "\n".join(
        [
            name,
            *textwrap.wrap(
                words,
                76,
                initial_indent="    ",
                subsequent_indent="    ",
                break_on_hyphens=False,
            ),
        ]
    )


def callback(parameter: str) -> str:
    """The entry of a callback parameter that may be async
    (docs/specs/speci_issue_8488.md)."""
    return f"""
        {parameter} : callable
            May also be an async function. Its coroutine is awaited on the
            session's loop before the script runs, in the callbacks' order.
            What the command returns does not change.
        """


def document(module: str, names: tuple[str, ...] | None = None) -> None:
    """Gives the objects that `module` of Blitnoï's API reaches Streamlit's
    docstrings, and their extensions; with `names`, only the objects under
    those names, such as a module's attributes that load when first used."""
    import importlib  # noqa: PLC0415

    from blitnoi._streamlit_docstrings import DOCSTRINGS  # noqa: PLC0415

    root = importlib.import_module(module)
    for path, doc in DOCSTRINGS.get(module, {}).items():
        if not path:
            if names is None:
                root.__doc__ = doc  # The module's own.
            continue
        head = path.partition(".")[0]
        if names is None:
            if head not in vars(root):
                continue  # Not loaded yet: `document` runs again when it is.
        elif head not in names:
            continue
        target = _resolve(root, path)
        if target is None:
            continue
        if not isinstance(target, property):
            setattr(target, _STREAMLIT_DOC, doc)
        target.__doc__ = _with_extensions(doc, target)


def _with_extensions(doc: str, target: Any) -> str:
    entries = None if isinstance(target, property) else vars(target).get(_EXTENSIONS)
    if not entries:
        return doc
    return f"{doc}\n\n{_HEADING}" + "\n".join(entries)


def _resolve(root: Any, path: str) -> Any:
    """The object at `path` under `root` that holds its docstring: a
    function, a class or a property of Blitnoï's."""
    head, *members = path.split(".")
    obj = vars(root).get(head)
    for member in members:
        owner = obj if inspect.isclass(obj) else type(obj)
        try:
            obj = inspect.getattr_static(owner, member)
        except AttributeError:
            return None
    target = _target(obj)
    module = getattr(getattr(target, "fget", target), "__module__", None) or ""
    return target if module.partition(".")[0] == "blitnoi" else None


def _target(obj: Any) -> Any:
    """What holds the docstring of `obj`: its function, for a method, or
    its class, for an instance."""
    if isinstance(obj, (staticmethod, classmethod)) or inspect.ismethod(obj):
        return obj.__func__
    if isinstance(obj, property) or inspect.isroutine(obj) or inspect.isclass(obj):
        return obj
    return type(obj)
