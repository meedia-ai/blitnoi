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
# Adapted from Streamlit 1.66's `streamlit.signal_util` for Blitnoï.
"""A signal that calls its receivers when sent, as Streamlit's `signal_util`
has it: `st.secrets.file_change_listener` is one."""

from __future__ import annotations

import inspect
import threading
import weakref
from collections.abc import Callable
from typing import Any

_Receiver = Callable[..., Any]
_ReceiverKey = int | tuple[int, int]


class Signal:
    """Receivers are held weakly by default, and go when they are collected."""

    def __init__(self) -> None:
        self._receivers: dict[_ReceiverKey, Any] = {}
        self._lock = threading.RLock()

    def connect(self, receiver: _Receiver, *, weak: bool = True) -> _Receiver:
        receiver_key = _get_receiver_key(receiver)
        stored_receiver: Any
        if weak:
            signal_ref = weakref.ref(self)

            def remove_receiver(receiver_ref: weakref.ReferenceType[Any]) -> None:
                signal = signal_ref()
                if signal is None:
                    return
                with signal._lock:
                    # A receiver connected again since is not this one.
                    if signal._receivers.get(receiver_key) is not receiver_ref:
                        return
                    del signal._receivers[receiver_key]

            if inspect.ismethod(receiver):
                stored_receiver = weakref.WeakMethod(receiver, remove_receiver)
            else:
                stored_receiver = weakref.ref(receiver, remove_receiver)
        else:
            stored_receiver = receiver
        with self._lock:
            self._receivers[receiver_key] = stored_receiver
        return receiver

    def disconnect(self, receiver: _Receiver) -> None:
        with self._lock:
            self._receivers.pop(_get_receiver_key(receiver), None)

    def send(self, sender: Any = None, /, **kwargs: Any) -> None:
        for receiver in self._get_live_receivers():
            receiver(sender, **kwargs)

    def has_receivers(self) -> bool:
        return bool(self._get_live_receivers())

    def _get_live_receivers(self) -> list[_Receiver]:
        live_receivers: list[_Receiver] = []
        with self._lock:
            for receiver_key, stored_receiver in list(self._receivers.items()):
                receiver = (
                    stored_receiver()
                    if isinstance(stored_receiver, weakref.ReferenceType)
                    else stored_receiver
                )
                if receiver is None:
                    self._receivers.pop(receiver_key, None)
                else:
                    live_receivers.append(receiver)
        return live_receivers


def _get_receiver_key(receiver: _Receiver) -> _ReceiverKey:
    # Bound methods are made anew on each access: key them by what they bind.
    if inspect.ismethod(receiver):
        return (id(receiver.__func__), id(receiver.__self__))
    return id(receiver)
