# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`streamlit.runtime`'s `exists()`, which apps call to know whether they run
in a server rather than as a plain Python script.

Blitnoï's runtime is its own; the rest of `streamlit.runtime` is internal.
"""

_exists = False


def exists() -> bool:
    """True if the singleton Runtime instance has been created.

    When a Streamlit app is running in "raw mode" - that is, when the
    app is run via `python app.py` instead of `streamlit run app.py` -
    the Runtime will not exist, and various Streamlit functions need
    to adapt.
    """
    return _exists


def _set_exists(value: bool) -> None:
    """Records that the runtime exists: once `blitnoi run` or `st.App` start
    the server, and while `AppTest` runs a script, as in Streamlit."""
    global _exists  # noqa: PLW0603
    _exists = value


# Streamlit's docstrings, for what Streamlit documents (blitnoi/_docs.py).
from blitnoi import _docs  # noqa: E402

_docs.document(__name__)
