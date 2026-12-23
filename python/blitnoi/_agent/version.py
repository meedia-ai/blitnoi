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
"""The Streamlit release whose agent API Blitnoï serves, which the OpenAPI
document states as Streamlit's does, and Blitnoï's version, which the MCP
server gives with its name (docs/specs/extensions_policy.md, P-4)."""

from __future__ import annotations

from typing import Final

from blitnoi import __version__, _blitnoi

STREAMLIT_VERSION_STRING: Final = __version__
BLITNOI_VERSION_STRING: Final = _blitnoi.__version__
