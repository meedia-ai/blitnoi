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
# Parts adapted from Streamlit's
# `streamlit.connections.base_connection` for Blitnoï.
"""The base class of connections, as Streamlit 1.66 has it."""

from __future__ import annotations

import hashlib
import uuid
from abc import ABC, abstractmethod
from typing import Any, Generic, Literal, TypeVar

from blitnoi import _json
from blitnoi._secrets import AttrDict, secrets_singleton

RawConnectionT = TypeVar("RawConnectionT")


def _calc_hash(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).hexdigest()


class BaseConnection(ABC, Generic[RawConnectionT]):
    """A connection to a data source, made from the `[connections.<name>]`
    section of the secrets and the arguments of `st.connection`.

    Subclasses implement `_connect`, which returns the underlying connection;
    `_instance` makes it again after `reset`.
    """

    def __init__(self, connection_name: str, **kwargs: Any) -> None:
        self._connection_name = connection_name
        self._kwargs = kwargs
        self._connection_instance_id = uuid.uuid4()
        self._config_section_hash = _calc_hash(_json.dumps(self._secrets.to_dict()))
        secrets_singleton.file_change_listener.connect(self._on_secrets_changed)
        self._raw_instance: RawConnectionT | None = self._connect(**kwargs)

    def __del__(self) -> None:
        secrets_singleton.file_change_listener.disconnect(self._on_secrets_changed)

    def __getattribute__(self, name: str) -> Any:
        try:
            return object.__getattribute__(self, name)
        except AttributeError:
            # A method of the underlying connection, called on this one.
            if hasattr(self._instance, name):
                raise AttributeError(
                    f"`{name}` doesn't exist here, but you can call "
                    f"`._instance.{name}` instead"
                ) from None
            raise

    def _on_secrets_changed(self, _: str) -> None:
        """Reconnects when this connection's secrets changed."""
        new_hash = _calc_hash(_json.dumps(self._secrets.to_dict()))
        if new_hash != self._config_section_hash:
            self._config_section_hash = new_hash
            self.reset()

    @property
    def _secrets(self) -> AttrDict:
        """The `[connections.<name>]` section of the secrets, maybe empty."""
        connections_section: AttrDict | None = None
        if secrets_singleton.load_if_toml_exists():
            connections_section = secrets_singleton.get("connections")
        if connections_section is None or type(connections_section) is not AttrDict:
            return AttrDict({})
        section: AttrDict = connections_section.get(self._connection_name, AttrDict({}))
        return section

    def reset(self) -> None:
        """Forgets the underlying connection, to make it again when next used."""
        self._raw_instance = None

    @property
    def _instance(self) -> RawConnectionT:
        if self._raw_instance is None:
            self._raw_instance = self._connect(**self._kwargs)
        return self._raw_instance

    @abstractmethod
    def _connect(self, **kwargs: Any) -> RawConnectionT:
        raise NotImplementedError

    @classmethod
    def scope(cls) -> Literal["global", "session"]:
        """Whether sessions share a connection ("global") or each has its own."""
        return "global"

    def close(self) -> None:
        """Closes the underlying connection, when the cache lets it go."""
