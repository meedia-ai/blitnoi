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
# Parts adapted from Streamlit 1.66's `streamlit.elements.widgets.chat` for
# Blitnoï.
"""Chat elements, with the signatures and rules of Streamlit 1.66:
`st.chat_message` and `st.chat_input`.

A chat message is a block with an avatar. A chat input is a widget whose
value, like a click, lasts one run; in the main area, outside containers,
it goes to the bottom root container. Files and recordings sent with a
message are uploads, which the session forgets once the message took them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, MutableMapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from blitnoi import _agent_spec, _blitnoi, _config, _docs, _focus, _i18n, _media
from blitnoi._commands import _check_height, _check_width, _icon
from blitnoi._files import (
    DeletedFile,
    FileURLs,
    UploadedFile,
    _UploadedFileRecord,
    enforce_filename_restriction,
    normalize_upload_file_type,
)
from blitnoi._state import current, element_id, session_state, user_key
from blitnoi._widgets import _callback, _register, save_for_app_testing
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidLayoutContextError,
    StreamlitMissingRequiredParameterError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

# Avatar names Streamlit draws itself, and the icon each gets.
_PRESETS = {
    "user": "user",
    "human": "user",
    "assistant": "assistant",
    "ai": "assistant",
}
# Block.ChatMessage.AvatarType numbers.
_IMAGE, _EMOJI, _ICON = 0, 1, 2
# ChatInput.SubmitMode numbers.
_SUBMIT_MODES = {"submit": 0, "disable": 1, "stop": 2}
_ALLOWED_SAMPLE_RATES = frozenset(
    {8000, 11025, 16000, 22050, 24000, 32000, 44100, 48000}
)
_ACCEPTED_AUDIO_EXTENSION = ".wav"
_ACCEPTED_AUDIO_MIME_TYPES = frozenset({"audio/wav", "audio/wave", "audio/x-wav"})
_MAIN = 0


def chat_message(
    self: DeltaGenerator,
    name: str,
    *,
    avatar: Any = None,
    width: int | str = "stretch",
) -> DeltaGenerator:
    if name is None:
        raise StreamlitMissingRequiredParameterError("name")
    if avatar is None and (name.lower() in _PRESETS or _blitnoi.is_emoji(name)):
        # A preset or an emoji name is its own avatar.
        avatar = name.lower()
    avatar_type, avatar_value = _avatar(avatar, self._get_delta_path_str())
    _check_width(width, allow_content=True)
    return self._block(
        _blitnoi.chat_message(
            name=name, avatar=avatar_value, avatar_type=avatar_type, width=width
        ),
        "chat_message",
        agent_props=(
            _agent_spec.block("chat_message", name=name, avatar=avatar_value)
            if _agent_spec.ACTIVE
            else None
        ),
    )


def _avatar(avatar: Any, delta_path: str) -> tuple[int, str]:
    if avatar is None:
        return _ICON, ""
    if isinstance(avatar, str) and avatar in _PRESETS:
        return _ICON, _PRESETS[avatar]
    if isinstance(avatar, str) and _blitnoi.is_emoji(avatar):
        return _EMOJI, avatar
    if isinstance(avatar, str) and avatar.startswith(":material"):
        return _ICON, _icon(avatar)
    try:
        return _IMAGE, _media._image_to_url(
            avatar, "content", False, "RGB", "auto", delta_path
        )
    except Exception as error:
        raise StreamlitAPIException(
            "Failed to load the provided avatar value as an image.",
            error_id="chat-failed-loading-avatar-image",
        ) from error


@_docs.extends(_docs.callback("on_submit"))
def chat_input(
    self: DeltaGenerator,
    placeholder: str = "Your message",
    *,
    key: str | int | None = None,
    max_chars: int | None = None,
    max_upload_size: int | None = None,
    accept_file: bool | str = False,
    file_type: str | Sequence[str] | None = None,
    accept_audio: bool = False,
    audio_sample_rate: int | None = 16000,
    disabled: bool = False,
    submit_mode: str = "submit",
    on_submit: Callable[..., Any] | None = None,
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    width: int | str = "stretch",
    height: int | str = "content",
    focus: bool = False,
) -> Any:
    from blitnoi._delta_generator import bottom_dg  # noqa: PLC0415 (import cycle)

    key = None if key is None else str(key)
    callback, _ = _callback(self, on_submit, param_name="on_submit")
    if key is not None:
        user_key(key)
    if accept_file not in {True, False, "multiple", "directory"}:
        raise StreamlitValueError(
            "accept_file",
            ["True", "False", "'multiple'", "'directory'"],
            detail=f"Got {accept_file!r}.",
        )
    if submit_mode not in _SUBMIT_MODES:
        raise StreamlitValueError("submit_mode", ["'submit'", "'disable'", "'stop'"])
    if max_upload_size is not None and (
        isinstance(max_upload_size, bool)
        or not isinstance(max_upload_size, int)
        or max_upload_size < 1
    ):
        raise StreamlitValueError(
            "max_upload_size",
            ["a positive integer"],
            detail=(
                "Set it to None to fall back to the `server.maxUploadSize` "
                "configuration option."
            ),
        )
    widget_id = element_id(
        "chat_input",
        user_key=key,
        key_as_main_identity=frozenset(
            {"accept_file", "file_type", "max_chars", "max_upload_size"}
        ),
        dg=self,
        placeholder=placeholder,
        max_chars=max_chars,
        max_upload_size=max_upload_size,
        accept_file=accept_file,
        file_type=file_type,
        accept_audio=accept_audio,
        audio_sample_rate=audio_sample_rate,
        submit_mode=submit_mode,
        width=width,
        height=height,
    )
    if file_type:
        file_type = normalize_upload_file_type(file_type)
    if audio_sample_rate is not None and audio_sample_rate not in _ALLOWED_SAMPLE_RATES:
        raise StreamlitValueError(
            "audio_sample_rate",
            [str(rate) for rate in sorted(_ALLOWED_SAMPLE_RATES)] + ["None"],
        )
    if current() is not None and self._current_form_id():
        raise StreamlitInvalidLayoutContextError(
            "`st.chat_input()` can't be used in a `st.form()`."
        )
    # In the main area, outside any container, the input sits at the bottom.
    active = self._active_dg
    at_bottom = active._root_container == _MAIN and not _in_block(active)
    accept_file_value = _accept_file_value(accept_file)
    serde = _ChatInputSerde(
        accept_file in {True, "multiple", "directory"},
        accept_audio,
        file_type,
        max_chars,
    )
    value, changed = _register(
        widget_id,
        key,
        serde.deserialize,
        "chat_input_value",
        callback,
        args,
        kwargs,
        disabled,
        serde.serialize,
    )
    _check_width(width, allow_content=False)
    _check_height(height, allow_content=True)
    # A message set through st.session_state goes to the browser, once.
    set_value = changed and isinstance(value, str)
    if set_value and key is not None:
        session_state().reset_state_value(key, None)
    save_for_app_testing(widget_id, value)
    target = bottom_dg if at_bottom else self
    delta = _blitnoi.chat_input(
        widget_id,
        _i18n.builtin_default(str(placeholder), "Your message"),
        max_chars=max_chars if max_chars is not None else 0,
        disabled=disabled,
        value=value if set_value else "",
        set_value=set_value,
        accept_file=accept_file_value,
        file_type=list(file_type) if file_type else [],
        max_upload_size_mb=(
            max_upload_size
            if max_upload_size is not None
            else _config.get_option("server.maxUploadSize")
        ),
        accept_audio=accept_audio,
        audio_sample_rate=audio_sample_rate,
        submit_mode=_SUBMIT_MODES[submit_mode],
        width=width,
        height=height,
        # Only the one moved to the bottom scrolls the page there.
        is_auto_positioned_at_bottom=at_bottom,
    )
    target._enqueue(
        _focus.mark(delta, focus),
        agent_props=(
            _agent_spec.element(
                "chat_input",
                key=widget_id,
                # A payload-bearing trigger: the request carries the prompt text
                # as the trigger's value.
                action="trigger",
                value_schema=_agent_spec.STRING,
                placeholder=placeholder,
                max_chars=max_chars,
                accept_file=accept_file,
                file_type=list(file_type) if file_type else None,
                # The cap the browser enforces, including the server default.
                max_upload_size=(
                    max_upload_size
                    if max_upload_size is not None
                    else _config.get_option("server.maxUploadSize")
                ),
                accept_audio=accept_audio,
                audio_sample_rate=audio_sample_rate,
                disabled=disabled,
                submit_mode=submit_mode,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )
    return value if not changed else None


def _in_block(dg: Any) -> bool:
    """Whether `dg` writes into a block rather than a root container."""
    while dg is not None:
        if dg._block_type is not None:
            return True
        dg = dg._parent
    return False


def _accept_file_value(accept_file: Any) -> int:
    """The ChatInput.AcceptFile number, as Streamlit picks it."""
    if accept_file is False:
        return 0
    if accept_file is True:
        return 1
    if accept_file == "multiple":
        return 2
    if accept_file == "directory":
        return 3
    raise StreamlitValueError(
        "accept_file",
        ["True", "False", "'multiple'", "'directory'"],
        detail=f"Got {accept_file!r}.",
    )


@dataclass(repr=False)
class ChatInputValue(MutableMapping[str, Any]):
    """What a chat input with files or audio returns: its `text`, `files`
    and `audio`, by attribute or key."""

    text: str
    files: list[UploadedFile] = field(default_factory=list)
    audio: UploadedFile | None = None
    _include_files: bool = field(default=False, repr=False, compare=False)
    _include_audio: bool = field(default=False, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        # The include flags are the allow-list; an attribute that `del`
        # removed drops out of the instance's own dictionary.
        stored = vars(self)
        result: dict[str, Any] = {}
        if "text" in stored:
            result["text"] = stored["text"]
        if self._include_files and "files" in stored:
            result["files"] = stored["files"]
        if self._include_audio and "audio" in stored:
            result["audio"] = stored["audio"]
        return result

    def __len__(self) -> int:
        return len(self.to_dict())

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_dict())

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self.to_dict()

    def __getitem__(self, item: str) -> Any:
        if item not in self:
            raise KeyError(f"Invalid key: {item}")
        return self.to_dict()[item]

    def __getattribute__(self, name: str) -> Any:
        if name == "files" and not object.__getattribute__(self, "_include_files"):
            raise AttributeError(
                "'ChatInputValue' object has no attribute 'files' (accept_file=False)"
            )
        if name == "audio" and not object.__getattribute__(self, "_include_audio"):
            raise AttributeError(
                "'ChatInputValue' object has no attribute 'audio' (accept_audio=False)"
            )
        return object.__getattribute__(self, name)

    def __setitem__(self, key: str, value: Any) -> None:
        allowed = {"text"}
        if self._include_files:
            allowed.add("files")
        if self._include_audio:
            allowed.add("audio")
        if key not in allowed:
            raise KeyError(f"Invalid key: {key}")
        setattr(self, key, value)

    def __delitem__(self, key: str) -> None:
        if key not in self:
            raise KeyError(f"Invalid key: {key}")
        delattr(self, key)

    def __repr__(self) -> str:
        # Built from to_dict(), so that an excluded key does not raise: the
        # generated repr always reads .files and .audio, which
        # __getattribute__ refuses when the input did not accept them.
        args = ", ".join(f"{key}={value!r}" for key, value in self.to_dict().items())
        return f"{type(self).__name__}({args})"


def _uploaded(file_id: str, urls: Any) -> UploadedFile | None:
    """The file the session uploaded with this ID, which it then forgets,
    as a message takes it."""
    records = _blitnoi.uploaded_files_of_session([file_id])
    if not records:
        return None
    _blitnoi.remove_uploaded_files([file_id])
    return UploadedFile(
        _UploadedFileRecord(*records[0]), FileURLs(*urls) if urls else FileURLs()
    )


def _pop_upload_files(state: Any) -> list[UploadedFile]:
    if not state or current() is None:
        return []
    files = []
    for file_id, _name, _size, urls in state:
        uploaded = _uploaded(file_id, urls)
        if uploaded is not None:
            files.append(uploaded)
    return files


def _pop_audio_file(info: Any) -> UploadedFile | None:
    if info is None or current() is None:
        return None
    file_id, _name, _size, urls = info
    records = _blitnoi.uploaded_files_of_session([file_id])
    if not records:
        return None
    uploaded = UploadedFile(
        _UploadedFileRecord(*records[0]), FileURLs(*urls) if urls else FileURLs()
    )
    if not uploaded.name.lower().endswith(_ACCEPTED_AUDIO_EXTENSION):
        raise StreamlitAPIException(
            f"Invalid file extension for audio input: `{uploaded.name}`. "
            f"Only WAV files ({_ACCEPTED_AUDIO_EXTENSION}) are accepted.",
            error_id="audio-input-invalid-file-extension",
        )
    if uploaded.type not in _ACCEPTED_AUDIO_MIME_TYPES:
        raise StreamlitAPIException(
            f"Invalid MIME type for audio input: `{uploaded.type}`. "
            f"Expected one of {_ACCEPTED_AUDIO_MIME_TYPES}.",
            error_id="audio-input-invalid-mime-type",
        )
    _blitnoi.remove_uploaded_files([file_id])
    return uploaded


class _ChatInputSerde:
    def __init__(
        self,
        accept_files: bool,
        accept_audio: bool,
        allowed_types: Sequence[str] | None,
        max_chars: int | None = None,
    ) -> None:
        self.accept_files = accept_files
        self.accept_audio = accept_audio
        self.allowed_types = allowed_types
        self.max_chars = max_chars

    def deserialize(self, ui_value: Any) -> Any:
        """The message the browser sent: (text, files, audio), where text is
        None when it sent none."""
        if ui_value is None or ui_value[0] is None:
            return None
        text, files_state, audio_info = ui_value
        # As Streamlit 1.67: a text longer than `max_chars`, which only a
        # client other than the browser's sends, is cut to it.
        if text is not None and self.max_chars:
            text = text[: self.max_chars]
        if not self.accept_files and not self.accept_audio:
            return text
        files = _pop_upload_files(files_state)
        for file in files:
            if self.allowed_types and not isinstance(file, DeletedFile):
                enforce_filename_restriction(file.name, self.allowed_types)
        return ChatInputValue(
            text=text,
            files=files,
            audio=_pop_audio_file(audio_info),
            _include_files=self.accept_files,
            _include_audio=self.accept_audio,
        )

    def serialize(self, value: Any) -> tuple[Any, None, None]:
        return (value.text if isinstance(value, ChatInputValue) else value, None, None)
