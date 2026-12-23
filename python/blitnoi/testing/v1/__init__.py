# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`AppTest`, which runs an app script without a browser and simulates its
widgets, as `streamlit.testing.v1`."""

from blitnoi.testing.v1.app_test import AppTest
from blitnoi.testing.v1.errors import AppTestError

__all__ = ["AppTest", "AppTestError"]

# Streamlit's docstrings, for what Streamlit documents (blitnoi/_docs.py).
from blitnoi import _docs

_docs.document(__name__)
