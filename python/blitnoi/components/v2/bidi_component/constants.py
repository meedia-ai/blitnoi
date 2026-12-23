# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Constants of components v2, shared with Streamlit's frontend."""

from __future__ import annotations

from typing import Final

INTERNAL_COMPONENT_NAME: Final[str] = "bidi_component"
# Delimits the base widget ID from the event suffix.
EVENT_DELIM: Final[str] = "__"
# Identifies the references to Arrow tables in mixed data.
ARROW_REF_KEY: Final[str] = "__streamlit_arrow_ref__"
