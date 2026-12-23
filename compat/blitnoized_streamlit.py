# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Runs `streamlit` as the parity tests' reference: Streamlit, whose page
names Blitnoï where Streamlit names itself (docs/specs/extensions_policy.md,
P-4), as Blitnoï's does. The messages of Streamlit's own errors, and the
docstrings of its own objects that `st.help` shows, go to the page through
`blitnoi._branding.blitnoized`, the rule Blitnoï follows; nothing else changes.

Usage: python compat/blitnoized_streamlit.py run app.py [flags]
       python -m blitnoized_streamlit run app.py [flags], with compat/ on the path
"""

import importlib.util
import sys
from pathlib import Path
from typing import Any

import streamlit.elements.exception
import streamlit.elements.help
from streamlit.errors import Error


def _load_branding() -> Any:
    """Blitnoï's rule, from its file: importing the package would set up
    Blitnoï's runtime next to Streamlit's."""
    package = importlib.util.find_spec("blitnoi")
    if package is None or package.origin is None:
        sys.exit("blitnoized_streamlit needs Blitnoï installed, for its rule")
    path = Path(package.origin).parent / "_branding.py"
    spec = importlib.util.spec_from_file_location("_blitnoi_branding", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_branding = _load_branding()
_blitnoized = _branding.blitnoized
_marshall = streamlit.elements.exception.marshall


def _blitnoized_marshall(
    exception_proto: Any, exception: BaseException, *args: Any, **kwargs: Any
) -> None:
    """Streamlit's `marshall`, whose message of the framework's own errors
    names Blitnoï. Streamlit calls it through its module, for the elements,
    the compile errors and the messages too large to send."""
    _marshall(exception_proto, exception, *args, **kwargs)
    if isinstance(exception, Error):
        exception_proto.message = _blitnoized(exception_proto.message)


streamlit.elements.exception.marshall = _blitnoized_marshall  # ty: ignore[invalid-assignment]

_is_framework_object = _branding.is_framework_object
_get_docstring = streamlit.elements.help._get_docstring


def _blitnoized_docstring(obj: Any) -> str | None:
    """Streamlit's docstring of `obj` as `st.help` shows it, which names
    Blitnoï for Streamlit's own objects. `st.help` reads it through its
    module, for the object and its members."""
    doc = _get_docstring(obj)
    if doc and _is_framework_object(obj, "streamlit"):
        doc = _blitnoized(doc)
    return doc


streamlit.elements.help._get_docstring = _blitnoized_docstring  # ty: ignore[invalid-assignment]

from streamlit.web.cli import main  # noqa: E402

main(prog_name="streamlit")
