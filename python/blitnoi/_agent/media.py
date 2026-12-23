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
"""The media files the MCP endpoint's `get_data` tool reads, as Streamlit's
`MediaFileManager.read_file` gives them (Streamlit 1.67): the server's own
media storage, which holds every file an element of a session shows."""

from __future__ import annotations

from typing import NamedTuple


class MemoryFile(NamedTuple):
    """A stored file: its bytes and the type it was stored with."""

    content: bytes
    mimetype: str


class MediaFileManager:
    """Reads the server's media storage by file id."""

    # Blitnoï's storage holds every file it serves, so it reads them all.
    can_read_files = True

    @staticmethod
    def read_file(file_id: str) -> MemoryFile | None:
        """The file `file_id` names, or None once it is gone."""
        from blitnoi import _blitnoi  # noqa: PLC0415

        stored = _blitnoi.media_file(file_id)
        if stored is None:
            return None
        content, mimetype = stored
        return MemoryFile(content, mimetype)


MEDIA = MediaFileManager()
