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
# Parts adapted from Streamlit 1.66's `streamlit.elements.write`,
# `streamlit.elements.exception` and `streamlit.elements.markdown` for Blitnoï.
"""Element commands, with the signatures and argument rules of Streamlit 1.66.

Each command checks its arguments as Streamlit does, then hands them to the
native module, which builds the protobuf element; the DeltaGenerator the
command is called on places it on the page. As in Streamlit, commands are
methods of DeltaGenerator, and return the DeltaGenerator of their element.
"""

from __future__ import annotations

import dataclasses
import inspect
import logging
import re
import textwrap
import traceback
import types
from collections import ChainMap, UserDict, UserList
from collections.abc import Generator, ItemsView, KeysView, Mapping, ValuesView
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from blitnoi import _agent_spec, _async, _blitnoi, _config, _docs
from blitnoi._branding import blitnoized
from blitnoi._dataframe_util import is_dataframe_like
from blitnoi._dataframe_util import is_namedtuple as _is_namedtuple
from blitnoi._dataframe_util import is_pydantic_model as _is_pydantic_model
from blitnoi.errors import (
    Error,
    MarkdownFormattedException,
    StreamlitAPIException,
    StreamlitAPIWarning,
    StreamlitIncompatibleParametersError,
    StreamlitInvalidHeightError,
    StreamlitInvalidParameterTypeError,
    StreamlitInvalidWidthError,
    StreamlitValueError,
    StreamlitValueOutOfRangeError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator

# GapSize numbers, as in GapSize.proto, in Streamlit's order.
_GAP_SIZES = {
    "xxsmall": 5,
    "xsmall": 6,
    "small": 1,
    "medium": 2,
    "large": 3,
    "xlarge": 7,
    "xxlarge": 8,
}
_NO_GAP = 4

_DIVIDER_COLORS = (
    "red",
    "orange",
    "yellow",
    "blue",
    "green",
    "violet",
    "gray",
    "grey",
    "rainbow",
)
_TEXT_ALIGNMENTS = ("left", "center", "right", "justify")
# Streamlit tells emojis from words by the characters words do not have.
_ALPHANUMERIC = re.compile(r"^[a-zA-Z0-9_&\-\. ]+$")
_MATERIAL_ICON = re.compile(r"^\s*:(.+)\/(.+):\s*$")
# GitHub-style shortcodes, such as ":rocket:", which are not icons.
_EMOJI_SHORTCODE = re.compile(r":[a-zA-Z0-9_+-]+:")
# A zero-width space keeps Markdown from rewriting the slash in the example.
_ICON_FORMAT_HINT = (
    "Please use a single emoji or a Material icon shortcode "
    "like `:material\u200b/thumb_up:`."
)
_MEM_ADDRESS = re.compile(r"^\<[a-zA-Z_]+[a-zA-Z0-9<>._ ]* at 0x[0-9a-fA-F]+\>$")

# What st.write() shows with st.json.
_JSON_TYPES = (
    dict,
    list,
    map,
    enumerate,
    types.MappingProxyType,
    UserDict,
    ChainMap,
    UserList,
    ItemsView,
    KeysView,
    ValuesView,
)
# Numbers, which st.write() shows as inline code.
_PLAIN_NUMBERS = (int, float)
# What st.write() shows with st.help.
_HELP_TYPES = (
    types.BuiltinFunctionType,
    types.BuiltinMethodType,
    types.FunctionType,
    types.MethodType,
    types.ModuleType,
)
_PILLOW = re.compile(r"^PIL\..*")
# What st.write() shows as a Graphviz chart of its layers.
_KERAS_MODELS = {
    "keras.engine.sequential.Sequential",
    "keras.engine.training.Model",
    "tensorflow.python.keras.engine.sequential.Sequential",
    "tensorflow.python.keras.engine.training.Model",
}


def title(
    self: DeltaGenerator,
    body: Any,
    anchor: str | bool | None = None,
    *,
    help: str | None = None,
    icon: str | None = None,
    width: int | str = "stretch",
    text_alignment: str = "left",
    wrap: bool = True,
) -> DeltaGenerator:
    return _heading(
        self,
        "h1",
        "title",
        body,
        anchor,
        help=help,
        icon=icon,
        divider=False,
        width=width,
        text_alignment=text_alignment,
        wrap=wrap,
    )


def header(
    self: DeltaGenerator,
    body: Any,
    anchor: str | bool | None = None,
    *,
    help: str | None = None,
    icon: str | None = None,
    divider: bool | str = False,
    width: int | str = "stretch",
    text_alignment: str = "left",
    wrap: bool = True,
) -> DeltaGenerator:
    return _heading(
        self,
        "h2",
        "header",
        body,
        anchor,
        help=help,
        icon=icon,
        divider=divider,
        width=width,
        text_alignment=text_alignment,
        wrap=wrap,
    )


def subheader(
    self: DeltaGenerator,
    body: Any,
    anchor: str | bool | None = None,
    *,
    help: str | None = None,
    icon: str | None = None,
    divider: bool | str = False,
    width: int | str = "stretch",
    text_alignment: str = "left",
    wrap: bool = True,
) -> DeltaGenerator:
    return _heading(
        self,
        "h3",
        "subheader",
        body,
        anchor,
        help=help,
        icon=icon,
        divider=divider,
        width=width,
        text_alignment=text_alignment,
        wrap=wrap,
    )


def markdown(
    self: DeltaGenerator,
    body: Any,
    unsafe_allow_html: bool = False,
    *,
    help: str | None = None,
    width: int | str = "auto",
    text_alignment: str = "left",
    anchors: bool = True,
    wrap: bool = True,
) -> DeltaGenerator:
    return _markdown(
        self,
        body,
        unsafe_allow_html,
        help=help,
        width=width,
        text_alignment=text_alignment,
        anchors=anchors,
        wrap=wrap,
    )


def _markdown(
    self: DeltaGenerator,
    body: Any,
    unsafe_allow_html: bool = False,
    *,
    help: str | None = None,  # noqa: A002
    width: int | str = "auto",
    text_alignment: str = "left",
    unterminated_parsing: bool = False,
    anchors: bool = True,
    wrap: bool = True,
    agent_props: str | None = None,
) -> DeltaGenerator:
    """`st.markdown`, and for streamed text, the frontend completing markdown
    left open, such as `**bold`. `agent_props` lets a command that renders
    itself as markdown describe itself under its own name (Streamlit 1.67)."""
    _check_markdown_wrap(wrap, unsafe_allow_html)
    if width != "auto":
        _check_width(width, allow_content=True)
    _check_text_alignment(text_alignment)
    body_text = _clean_text(body)
    help_text = _help_text(help)
    return self._enqueue(
        _blitnoi.markdown(
            body_text,
            caption=False,
            allow_html=bool(unsafe_allow_html),
            help=help_text,
            hide_anchors=not anchors,
            wrap=wrap,
            width=None if width == "auto" else width,
            text_alignment=text_alignment,
            unterminated_parsing=unterminated_parsing,
        ),
        agent_props=agent_props
        or (
            _agent_spec.element(
                "markdown",
                body=body_text,
                help=help_text or None,
                # Omitted when false, which is the documented default.
                unsafe_allow_html=unsafe_allow_html or None,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


# Markdown.Type numbers.
_NATIVE, _LATEX, _DIVIDER = 1, 4, 5


def latex(
    self: DeltaGenerator,
    body: Any,
    *,
    help: str | None = None,  # noqa: A002
    width: int | str = "stretch",
) -> DeltaGenerator:
    if _is_sympy_expression(body):
        import sympy  # noqa: PLC0415 (optional)

        body = sympy.latex(body)
    body_text = _clean_text(body)
    text = f"$$\n{body_text}\n$$"
    _check_width(width, allow_content=True)
    help_text = _help_text(help) if help else ""
    return self._enqueue(
        _blitnoi.markdown_element(
            text,
            element_type=_LATEX,
            help=help_text,
            width=width,
        ),
        # The dedented LaTeX source, not the `$$`-delimited form.
        agent_props=(
            _agent_spec.element("latex", body=body_text, help=help_text or None)
            if _agent_spec.ACTIVE
            else None
        ),
    )


def divider(
    self: DeltaGenerator, *, gap: Any = "medium", width: int | str = "stretch"
) -> DeltaGenerator:
    gap_size, pixel_gap = _gap(gap)
    _check_width(width, allow_content=False)
    return self._enqueue(
        _blitnoi.markdown_element(
            "---",
            element_type=_DIVIDER,
            help="",
            width=width,
            gap_size=gap_size,
            pixel_gap=pixel_gap,
        ),
        # The agent spec omits width, gap and the body: they only affect
        # presentation.
        agent_props=(_agent_spec.element("divider") if _agent_spec.ACTIVE else None),
    )


def badge(
    self: DeltaGenerator,
    label: str,
    *,
    icon: str | None = None,
    color: str = "blue",
    width: int | str = "content",
    help: str | None = None,  # noqa: A002
) -> DeltaGenerator:
    # As in Streamlit, the color is not checked: the browser ignores others.
    validated_icon = _icon(icon)
    icon_text = f"{validated_icon} " if validated_icon else ""
    escaped_label = label.replace("[", "\\[").replace("]", "\\]")
    body = f":{color}-badge[{icon_text}{escaped_label}]"
    help_text = _help_text(help) if help is not None else ""
    _check_width(width, allow_content=True)
    return self._enqueue(
        _blitnoi.markdown_element(
            body, element_type=_NATIVE, help=help_text, width=width
        ),
        agent_props=(
            _agent_spec.element(
                "badge", label=label, icon=icon, color=color, help=help_text or None
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def _is_sympy_expression(value: Any) -> bool:
    if not type(value).__module__.startswith("sympy"):
        return False
    try:
        import sympy  # noqa: PLC0415 (optional)
    except ImportError:  # pragma: no cover
        return False
    return isinstance(value, sympy.Expr)


def caption(
    self: DeltaGenerator,
    body: Any,
    unsafe_allow_html: bool = False,
    *,
    help: str | None = None,
    width: int | str = "stretch",
    text_alignment: str = "left",
    wrap: bool = True,
) -> DeltaGenerator:
    _check_markdown_wrap(wrap, unsafe_allow_html)
    _check_width(width, allow_content=True)
    _check_text_alignment(text_alignment)
    body_text = _clean_text(body)
    help_text = _help_text(help)
    return self._enqueue(
        _blitnoi.markdown(
            body_text,
            caption=True,
            allow_html=bool(unsafe_allow_html),
            help=help_text,
            hide_anchors=False,
            wrap=wrap,
            width=width,
            text_alignment=text_alignment,
        ),
        agent_props=(
            _agent_spec.element(
                "caption",
                body=body_text,
                help=help_text or None,
                unsafe_allow_html=unsafe_allow_html or None,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def text(
    self: DeltaGenerator,
    body: Any,
    *,
    help: str | None = None,
    width: int | str = "content",
    text_alignment: str = "left",
    wrap: bool = True,
) -> DeltaGenerator:
    _check_wrap(wrap)
    _check_width(width, allow_content=True)
    _check_text_alignment(text_alignment)
    body_text = _clean_text(body)
    help_text = _help_text(help)
    return self._enqueue(
        _blitnoi.text(
            body_text,
            help=help_text,
            wrap=wrap,
            width=width,
            text_alignment=text_alignment,
        ),
        agent_props=(
            _agent_spec.element("text", body=body_text, help=help_text or None)
            if _agent_spec.ACTIVE
            else None
        ),
    )


def code(
    self: DeltaGenerator,
    body: Any,
    language: str | None = "python",
    *,
    line_numbers: bool = False,
    wrap_lines: bool = False,
    height: int | str | None = "content",
    width: int | str = "stretch",
) -> DeltaGenerator:
    code_text = re.sub(r"\n\Z", "", re.sub(r"\A\n", "", str(body)))
    if height is None:
        height = "content"
    _check_height(height, allow_content=True)
    _check_width(width, allow_content=True)
    return self._enqueue(
        _blitnoi.code(
            code_text,
            language or "plaintext",
            show_line_numbers=bool(line_numbers),
            wrap_lines=bool(wrap_lines),
            height=height,
            width=width,
        ),
        agent_props=(
            _agent_spec.element(
                "code",
                body=code_text if _agent_spec.is_recording() else None,
                language=language or "plaintext",
                line_numbers=line_numbers,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def exception(
    self: DeltaGenerator, exception: BaseException, width: int | str = "stretch"
) -> DeltaGenerator:
    _check_width(width, allow_content=False)
    # Some errors show under another name, such as a user's hash function's.
    name = getattr(exception, "alternate_name", None) or type(exception).__name__
    return _exception(self, exception, name, width)


def write(self: DeltaGenerator, *args: Any, unsafe_allow_html: bool = False) -> None:
    if len(args) == 1 and isinstance(args[0], str):
        self.markdown(args[0], unsafe_allow_html=unsafe_allow_html)
        return

    if self._provided_cursor is not None and len(args) > 1:
        raise StreamlitAPIException(
            "Cannot replace a single element with multiple elements.\n\n"
            "The `write()` method only supports multiple elements when "
            "inserting elements rather than replacing. That is, only "
            "when called as `st.write()` or `st.sidebar.write()`."
        )

    # Consecutive strings and values shown as text share one markdown element.
    buffer: list[str] = []

    def flush() -> None:
        if buffer:
            self.markdown(" ".join(buffer), unsafe_allow_html=unsafe_allow_html)
            buffer.clear()

    for arg in args:
        if isinstance(arg, str):
            buffer.append(arg)
        elif type(arg) in _PLAIN_NUMBERS:
            # What the checks below end with for them, without the checks.
            buffer.append(_as_inline_code(str(arg)))
        elif isinstance(arg, StreamingOutput):
            flush()
            for item in arg:
                if callable(item):
                    flush()
                    item()
                else:
                    self.write(item, unsafe_allow_html=unsafe_allow_html)
        elif isinstance(arg, Exception):
            flush()
            self.exception(arg)
        elif _is_delta_generator(arg):
            flush()
            self.help(arg)
        elif is_dataframe_like(arg):
            flush()
            self.dataframe(arg)
        elif _ALTAIR_CHART.match(_qualified_type_name(arg)):
            flush()
            self.altair_chart(arg)
        elif _qualified_type_name(arg) == "matplotlib.figure.Figure":
            flush()
            self.pyplot(arg)
        elif _is_plotly_chart(arg):
            flush()
            self.plotly_chart(arg)
        elif _is_graphviz_chart(arg):
            flush()
            self.graphviz_chart(arg)
        elif _is_sympy_expression(arg):
            flush()
            self.latex(arg)
        elif _PILLOW.match(_qualified_type_name(arg)):
            flush()
            self.image(arg)
        elif _qualified_type_name(arg) in _KERAS_MODELS:
            from tensorflow.python.keras.utils import vis_utils  # noqa: PLC0415

            flush()
            self.graphviz_chart(vis_utils.model_to_dot(arg).to_string())
        elif _is_json_like(arg):
            flush()
            self.json(arg)
        elif _qualified_type_name(arg) == "pydeck.bindings.deck.Deck":
            flush()
            self.pydeck_chart(arg)
        elif isinstance(arg, StringIO):
            flush()
            self.markdown(arg.getvalue())
        elif (
            inspect.isgenerator(arg)
            or inspect.isgeneratorfunction(arg)
            or inspect.isasyncgenfunction(arg)
            or inspect.isasyncgen(arg)
            or _qualified_type_name(arg) == "openai.Stream"
        ):
            flush()
            self.write_stream(arg)
        elif (
            isinstance(arg, _HELP_TYPES)
            or dataclasses.is_dataclass(arg)
            or inspect.isclass(arg)
        ):
            flush()
            self.help(arg)
        elif unsafe_allow_html and callable(getattr(arg, "_repr_html_", None)):
            # As in Streamlit, before the text still buffered.
            self.html(arg._repr_html_())
        elif callable(getattr(arg, "to_pandas", None)) or callable(
            getattr(arg, "__dataframe__", None)
        ):
            flush()
            self.dataframe(arg)
        else:
            value = str(arg)
            if _MEM_ADDRESS.match(value):
                flush()
                self.help(arg)
            else:
                buffer.append(_as_inline_code(value))
    flush()


class StreamingOutput(list[Any]):  # noqa: FURB189 (Streamlit's class)
    """What `st.write_stream` returns for several chunks, which `st.write`
    shows again."""


@_docs.extends(
    """
    stream : async iterable
        In a script that awaits at top level, an async iterable returns a
        Task: ``await st.write_stream(source)`` gives its result. Its
        container is reserved at once, and the run completes the streams
        left unawaited. In a plain script, with
        `blitnoi.runner.currentEventLoop`, the session's loop consumes it.
    """
)
def write_stream(
    self: DeltaGenerator, stream: Any, *, cursor: str | None = None
) -> list[Any] | str:
    """Write chunks of a stream and return its text or list of chunks."""
    if isinstance(stream, str) or is_dataframe_like(stream):
        raise StreamlitInvalidParameterTypeError(
            "stream",
            type(stream).__name__,
            ["generator", "stream-like object"],
            detail="Please use `st.write` instead for this data type.",
        )
    if inspect.isgeneratorfunction(stream) or inspect.isasyncgenfunction(stream):
        stream = stream()
    if hasattr(stream, "__aiter__") and _async.enabled():
        import asyncio

        from blitnoi._state import current

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            running = False
        else:
            running = True
        if running or _config.get_option("blitnoi.runner.currentEventLoop"):
            # Reserve the whole stream at the call, including mixed chunks.
            # The same renderer below handles sync and async chunk protocols.
            target = self.container() if running else self._active_dg
            consume = _consume_async_stream(target, stream, cursor)
            if running:
                return cast(
                    "list[Any] | str",
                    _async.start(consume, current(), "`st.write_stream`"),
                )
            return cast("list[Any] | str", _async.run_now(consume, "`st.write_stream`"))
    if inspect.isasyncgen(stream) or (
        _async.enabled() and hasattr(stream, "__aiter__")
    ):
        stream = _async_generator_to_sync(aiter(stream))
    try:
        iter(stream)
    except TypeError as exc:
        raise StreamlitAPIException(
            f"The provided input (type: {type(stream)}) cannot be iterated. "
            "Please make sure that it is a generator, generator function or iterable.",
            error_id="write-stream-not-iterable",
        ) from exc

    renderer = _stream_renderer(self, cursor)
    next(renderer)
    try:
        for chunk in stream:
            renderer.send(chunk)
        return cast("list[Any] | str", renderer.send(_STREAM_END))
    finally:
        renderer.close()


def _stream_renderer(
    self: DeltaGenerator, cursor: str | None
) -> Generator[Any, Any, None]:
    cursor_text = cursor or ""
    # The element that text chunks stream into, until another kind of chunk.
    container: DeltaGenerator | None = None
    response = ""
    written: list[Any] = StreamingOutput()

    def flush_response() -> None:
        nonlocal container, response
        if response and container is not None:
            container.markdown(response)
            written.append(response)
            container = None
            response = ""

    while True:
        chunk = yield
        if chunk is _STREAM_END:
            break
        text = _stream_chunk(chunk)
        if isinstance(text, str):
            if not text:
                continue
            first_text = container is None
            if container is None:
                container = self.empty()
            response += text
            # The cursor shows from the second chunk on.
            container._markdown(  # ty: ignore[missing-union-attribute]
                response + ("" if first_text else cursor_text),
                unterminated_parsing=True,
            )
        elif callable(text):
            flush_response()
            text()
        else:
            flush_response()
            self.write(text)
            written.append(text)
    flush_response()
    if not written:
        yield ""
    elif len(written) == 1 and isinstance(written[0], str):
        yield written[0]
    else:
        yield written


_STREAM_END = object()


async def _consume_async_stream(
    self: DeltaGenerator, stream: Any, cursor: str | None
) -> Any:
    renderer = _stream_renderer(self, cursor)
    next(renderer)
    iterator = aiter(stream)
    try:
        with self:
            async for chunk in iterator:
                renderer.send(chunk)
            return renderer.send(_STREAM_END)
    finally:
        renderer.close()
        close = getattr(iterator, "aclose", None)
        if close is not None:
            await close()


_OPENAI_CHUNK = re.compile(r"^openai\..+\.ChatCompletionChunk$")
_OPENAI_RESPONSE_EVENT = re.compile(r"^openai\..+\.Response.+Event$")
# Responses API events that carry text; the others are protocol metadata.
_OPENAI_RESPONSE_TEXT_EVENT_TYPES = frozenset(
    {"response.output_text.delta", "response.refusal.delta"}
)
_PARSE_FAILURE = (
    "Failed to parse the {what}. The most likely cause is a change of the "
    "{kind} object structure due to a recent {library} update. You might be able "
    "to fix this by downgrading the {library} library or upgrading Streamlit. "
    "Also, please report this issue to: "
    "https://github.com/streamlit/streamlit/issues."
)


def _stream_chunk(chunk: Any) -> Any:
    """A chunk of an OpenAI or LangChain stream as its text; other chunks as
    they are."""
    type_name = _qualified_type_name(chunk)
    if _OPENAI_CHUNK.match(type_name):
        try:
            if len(chunk.choices) == 0 or chunk.choices[0].delta is None:
                # The first chunk of AzureOpenAI streams has no choice.
                chunk = ""
            else:
                chunk = chunk.choices[0].delta.content or ""
        except AttributeError as err:
            raise StreamlitAPIException(
                _PARSE_FAILURE.format(
                    what="OpenAI ChatCompletionChunk", kind="chunk", library="OpenAI"
                ),
                error_id="write-stream-openai-chat-parse-failed",
            ) from err
    elif _OPENAI_RESPONSE_EVENT.match(type_name):
        try:
            if chunk.type in _OPENAI_RESPONSE_TEXT_EVENT_TYPES:
                chunk = chunk.delta or ""
            else:
                chunk = ""
        except AttributeError as err:
            raise StreamlitAPIException(
                _PARSE_FAILURE.format(
                    what="OpenAI Response stream event", kind="event", library="OpenAI"
                ),
                error_id="write-stream-openai-response-parse-failed",
            ) from err
    if _qualified_type_name(chunk) == "langchain_core.messages.ai.AIMessageChunk":
        try:
            chunk = chunk.content or ""  # ty: ignore[missing-union-attribute]
        except AttributeError as err:
            raise StreamlitAPIException(
                _PARSE_FAILURE.format(
                    what="LangChain AIMessageChunk", kind="chunk", library="LangChain"
                ),
                error_id="write-stream-langchain-parse-failed",
            ) from err
    return chunk


def _async_generator_to_sync(async_gen: Any) -> Any:
    """Runs an async generator in an event loop of its own, as Streamlit does:
    the script thread has none."""
    import asyncio  # noqa: PLC0415 (only for async streams)

    loop = asyncio.new_event_loop()
    try:
        while True:
            yield loop.run_until_complete(anext(async_gen))
    except StopAsyncIteration:
        pass
    finally:
        loop.close()


def _is_delta_generator(value: Any) -> bool:
    from blitnoi._delta_generator import DeltaGenerator  # noqa: PLC0415 (import cycle)

    return isinstance(value, DeltaGenerator)


_ALTAIR_CHART = re.compile(r"^altair\.vegalite\.v\d+\.api\.\w*Chart$")


def _qualified_type_name(value: Any) -> str:
    return f"{type(value).__module__}.{type(value).__qualname__}"


def _is_plotly_chart(value: Any) -> bool:
    from blitnoi._plotly_chart import is_plotly_chart  # noqa: PLC0415 (import cycle)

    return is_plotly_chart(value)


def _is_graphviz_chart(value: Any) -> bool:
    from blitnoi._graphviz_chart import (
        is_graphviz_chart,  # noqa: PLC0415 (import cycle)
    )

    return is_graphviz_chart(value)


# What an uncaught exception says when client.showErrorDetails hides it.
# The package's own directory: the frames under it are dropped from the
# traces a browser is shown.
_PACKAGE_DIR = Path(__file__).resolve().parent
# The bounds CPython's traceback module uses for an ExceptionGroup.
_EXCEPTION_GROUP_MAX_DEPTH = 10
_EXCEPTION_GROUP_MAX_WIDTH = 15
_GENERIC_UNCAUGHT_EXCEPTION_TEXT = (
    "This app has encountered an error. The original error message is redacted "
    "to prevent data leaks. Full error details have been recorded in the logs "
    "(if you're on Streamlit Cloud, click on 'Manage app' in the lower right of "
    "your app)."
)


_LOGGER = logging.getLogger(__name__)

# The `on_script_error` handler of the `st.App` serving the script, if any.
on_script_error: Any = None


def handle_user_script_exception(exception: Exception) -> None:
    """Streamlit's `handle_user_script_exception`: logs an exception the
    script raised, gives it to the `on_script_error` of `st.App`, and shows
    it unless the handler returns True."""
    _LOGGER.error("Uncaught app execution", exc_info=exception)
    if isinstance(exception, Error):
        from blitnoi import _skills  # noqa: PLC0415 (only once an error shows)

        _skills.recommend_after(exception)
    suppress_ui_display = False
    if on_script_error is not None:
        from blitnoi._state import RerunScript  # noqa: PLC0415 (import cycle)

        try:
            if on_script_error(exception) is True:
                suppress_ui_display = True
        except (RerunScript, _blitnoi.StopScript):
            _LOGGER.warning(
                "on_script_error handler raised a control-flow exception "
                "(st.stop/st.rerun); falling back to default error UI",
                exc_info=True,
            )
        except Exception:
            _LOGGER.exception("on_script_error handler raised an exception")
    if not suppress_ui_display:
        show_uncaught_exception(exception)


def show_uncaught_exception(exception: BaseException) -> None:
    """Shows an exception raised by the script, as Streamlit does."""
    from blitnoi._delta_generator import main_dg  # noqa: PLC0415 (import cycle)

    show_message, show_trace, show_type = _config.error_details_shown()
    # The type name is qualified by its module, except for builtins.
    type_name = str(type(exception)).replace("<class '", "").replace("'>", "")
    _exception(
        main_dg,
        exception,
        type_name if show_type else "",
        "stretch",
        show_message=show_message,
        show_trace=show_trace,
        uncaught=True,
    )


def _heading(
    dg: DeltaGenerator,
    tag: str,
    command: str,
    body: Any,
    anchor: Any,
    *,
    help: Any,
    icon: str | None,
    divider: Any,
    width: Any,
    text_alignment: Any,
    wrap: Any,
) -> DeltaGenerator:
    _check_width(width, allow_content=True)
    _check_text_alignment(text_alignment)
    _check_wrap(wrap)
    if anchor is True:
        raise _invalid_value("anchor", ["None", "False", "any string"])
    if not (anchor is None or anchor is False or isinstance(anchor, str)):
        raise StreamlitInvalidParameterTypeError(
            "anchor", type(anchor).__name__, ["str", "None", "False"]
        )
    body_text = _clean_text(body)
    help_text = _help_text(help)
    validated_icon = _icon(icon)
    return dg._enqueue(
        _blitnoi.heading(
            tag,
            body_text,
            anchor=anchor if isinstance(anchor, str) else "",
            hide_anchor=anchor is False,
            help=help_text,
            divider=_divider_color(divider),
            icon=validated_icon,
            wrap=wrap,
            width=width,
            text_alignment=text_alignment,
        ),
        # As Streamlit 1.67 describes a heading: `divider` is styling, left out.
        agent_props=(
            _agent_spec.element(
                command,
                body=body_text,
                anchor=anchor,
                help=help_text or None,
                icon=validated_icon or None,
            )
            if _agent_spec.ACTIVE
            else None
        ),
    )


def _divider_color(divider: Any) -> str:
    if not divider:
        return ""
    if divider is True:
        return "auto"
    if divider in _DIVIDER_COLORS:
        return cast("str", divider)
    raise _invalid_value(
        "divider", ["True", *(f"'{color}'" for color in _DIVIDER_COLORS)]
    )


def _exception(
    dg: DeltaGenerator,
    exception: BaseException,
    type_name: str,
    width: int | str,
    *,
    show_message: bool = True,
    show_trace: bool = True,
    uncaught: bool = False,
) -> DeltaGenerator:
    """An exception element; an empty `type_name` hides the type. `uncaught`
    for the runtime's own error display, which the agent API tells from an
    app showing an exception it caught (Streamlit 1.67)."""
    try:
        if isinstance(exception, SyntaxError):
            message = _syntax_error_message(exception)
        else:
            message = str(exception).strip()
    except Exception:  # noqa: BLE001
        # A broken __str__ must not hide the exception itself.
        message = ""
    if not show_message:
        message = _GENERIC_UNCAUGHT_EXCEPTION_TEXT
    if isinstance(exception, Error):
        message = blitnoized(message)
    stack_trace = (
        _stack_trace(exception, include_exception_message=show_message)
        if show_trace
        else []
    )
    is_warning = isinstance(exception, Warning)
    agent_props = (
        _agent_spec.element(
            "exception",
            type=type_name or None,
            message=message or None,
            stack_trace=(
                list(stack_trace) or None if _agent_spec.is_recording() else None
            ),
            is_warning=is_warning,
            uncaught=uncaught,
        )
        if _agent_spec.ACTIVE
        else None
    )
    return dg._enqueue(
        _blitnoi.exception(
            type_name,
            message,
            stack_trace,
            is_warning=is_warning,
            is_streamlit_exception=bool(type_name) and isinstance(exception, Error),
            message_is_markdown=not isinstance(exception, SyntaxError)
            and isinstance(exception, MarkdownFormattedException),
            width=width,
        ),
        agent_props=agent_props,
    )


def compile_error(exception: BaseException) -> _blitnoi.Delta:
    """The exception of a script that does not compile, which Streamlit shows
    in a dialog: with its type's short name and all its details, whatever
    `client.showErrorDetails` says."""
    try:
        if isinstance(exception, SyntaxError):
            message = _syntax_error_message(exception)
        else:
            message = str(exception).strip()
    except Exception:  # noqa: BLE001
        message = ""
    if isinstance(exception, Error):
        message = blitnoized(message)
    return _blitnoi.exception(
        type(exception).__name__,
        message,
        _stack_trace(exception),
        is_warning=isinstance(exception, Warning),
        is_streamlit_exception=isinstance(exception, Error),
        message_is_markdown=not isinstance(exception, SyntaxError)
        and isinstance(exception, MarkdownFormattedException),
        width="stretch",
    )


def _syntax_error_message(exception: SyntaxError) -> str:
    if not exception.text:
        return str(exception)
    caret_indent = (
        " " * max(exception.offset - 1, 0) if exception.offset is not None else ""
    )
    return (
        f'File "{exception.filename}", line {exception.lineno}\n'
        f"  {exception.text.rstrip()}\n"
        f"  {caret_indent}^\n"
        f"{type(exception).__name__}: {exception.msg}"
    )


def _stack_trace(
    exception: BaseException, *, include_exception_message: bool = True
) -> list[str]:
    """The stack trace a browser is shown, with the rules of Streamlit 1.66.

    The frames of the package itself are dropped, so that the runtime, the
    caches and the widgets do not clutter the trace. When that would leave
    the whole chain without a frame, the frames stay: a failure inside
    Blitnoï has to stay readable. The chained exceptions are included, since
    the browser's header shows only the outermost one.

    A trace that cannot be formatted must not hide the exception itself, so
    it comes back empty instead of raising.
    """
    try:
        if isinstance(exception, StreamlitAPIWarning):
            # A warning is not raised: it carries the stack where it arose.
            stack = exception.tacked_on_stack
            if not stack:
                return []
            frames = _drop_package_frames(stack) or list(stack)
            return [line.strip() for line in traceback.format_list(frames)]
        rows = _traceback_rows(
            _user_facing_traceback(exception),
            include_exception_line=False,
            include_exception_message=include_exception_message,
        )
        # What Blitnoï has to say about an error of Python's own, under the
        # trace: only an exception Blitnoï marked has one
        # (docs/specs/speci_issue_8488.md, FR-7).
        note = getattr(exception, "_blitnoi_note", None)
        if isinstance(note, str):
            rows.append(note)
    except Exception:
        _LOGGER.exception("Failed to format traceback for %s", type(exception).__name__)
        return []
    return rows


def _is_in_package(filename: str) -> bool:
    """Whether `filename` is a file of the Blitnoï package."""
    try:
        return Path(filename).resolve().is_relative_to(_PACKAGE_DIR)
    except (OSError, ValueError, RuntimeError):
        # A frame that cannot be placed stays rather than disappears.
        return False


def _drop_package_frames(
    frames: traceback.StackSummary,
) -> list[traceback.FrameSummary]:
    """The frames outside the package; possibly none."""
    return [frame for frame in frames if not _is_in_package(frame.filename)]


def _user_facing_traceback(exception: BaseException) -> traceback.TracebackException:
    """The exception with the package's frames dropped from the whole chain.

    Keeping the frames when nothing is left applies to the chain, not to
    each stack: a cause raised inside Blitnoï must not bring its frames back
    just because that one stack held no user code. A frame of the standard
    library or of a third-party package counts as user-facing.
    """
    filtered = traceback.TracebackException.from_exception(exception)
    _filter_traceback(filtered)
    if _has_frames(filtered):
        return filtered
    return traceback.TracebackException.from_exception(exception)


def _has_frames(tbe: traceback.TracebackException) -> bool:
    """Whether any stack `_traceback_rows` would show still has a frame. The
    walk follows `__cause__` over `__context__`, as the formatting does."""
    if tbe.stack:
        return True
    if tbe.__cause__ is not None:
        if _has_frames(tbe.__cause__):
            return True
    elif (
        tbe.__context__ is not None
        and not tbe.__suppress_context__
        and _has_frames(tbe.__context__)
    ):
        return True
    # An ExceptionGroup keeps its children in `exceptions`, since 3.11.
    return any(_has_frames(sub) for sub in getattr(tbe, "exceptions", None) or ())


def _filter_traceback(tbe: traceback.TracebackException) -> None:
    """Drops the package's frames from this exception and every one it chains to."""
    tbe.stack[:] = _drop_package_frames(tbe.stack)
    if tbe.__cause__ is not None:
        _filter_traceback(tbe.__cause__)
    if tbe.__context__ is not None:
        _filter_traceback(tbe.__context__)
    for sub in getattr(tbe, "exceptions", None) or ():
        _filter_traceback(sub)


def _exception_only_rows(
    tbe: traceback.TracebackException, *, include_message: bool
) -> list[str]:
    """The `Type: message` line of a cause, a context or a child of a group.

    Without `include_message`, only the type is shown, so that an inner
    message cannot go around what the header withholds."""
    if include_message:
        return [
            line.rstrip("\n") for line in tbe.format_exception_only() if line.strip()
        ]
    # Since 3.13, `exc_type_str` is qualified for anything but a builtin,
    # where the older `exc_type.__name__` is bare: the last segment keeps
    # the trace the same on every version.
    # The traceback is of an exception: it has a type.
    exc_type = tbe.exc_type
    type_name = getattr(tbe, "exc_type_str", None) or exc_type.__name__  # type: ignore[union-attr]
    return [type_name.rpartition(".")[2]]


def _traceback_rows(
    tbe: traceback.TracebackException,
    *,
    include_exception_line: bool,
    include_exception_message: bool,
    group_depth: int = _EXCEPTION_GROUP_MAX_DEPTH,
    group_width: int = _EXCEPTION_GROUP_MAX_WIDTH,
) -> list[str]:
    """The rows of a chained traceback, without repeating the type and the
    message of the outermost exception, which the browser's header shows.

    `include_exception_line` adds an exception's own line after its frames,
    which a cause, a context and a child of a group each need."""
    rows: list[str] = []
    chain: list[str] = []
    separator: str | None = None
    if tbe.__cause__ is not None:
        chain.extend(
            _traceback_rows(
                tbe.__cause__,
                include_exception_line=True,
                include_exception_message=include_exception_message,
                group_depth=group_depth,
                group_width=group_width,
            )
        )
        separator = (
            "The above exception was the direct cause of the following exception:"
        )
    elif tbe.__context__ is not None and not tbe.__suppress_context__:
        chain.extend(
            _traceback_rows(
                tbe.__context__,
                include_exception_line=True,
                include_exception_message=include_exception_message,
                group_depth=group_depth,
                group_width=group_width,
            )
        )
        separator = (
            "During handling of the above exception, another exception occurred:"
        )

    own = [row.strip() for row in tbe.stack.format()]
    if include_exception_line:
        own.extend(_exception_only_rows(tbe, include_message=include_exception_message))

    rows.extend(chain)
    # No dangling sentence when this stack shows neither a frame nor a line.
    if chain and own and separator is not None:
        rows.append(separator)
    rows.extend(own)

    children = getattr(tbe, "exceptions", None) or ()
    if children:
        # As CPython does: format through `group_depth` nested groups, then
        # cut the children short.
        if group_depth <= 0:
            rows.append(f"... ({len(children)} nested exceptions not shown)")
        else:
            shown = children[:group_width]
            for number, child in enumerate(shown, start=1):
                rows.append(f"+---------------- {number} ----------------")
                rows.extend(
                    _traceback_rows(
                        child,
                        include_exception_line=True,
                        include_exception_message=include_exception_message,
                        group_depth=group_depth - 1,
                        group_width=group_width,
                    )
                )
            omitted = len(children) - len(shown)
            if omitted:
                rows.append(f"... and {omitted} more exceptions")
    return rows


def _is_custom_dict(arg: Any) -> bool:
    """Streamlit's `is_custom_dict`: the mappings of the package with a
    `to_dict` method, as `st.session_state`, `st.query_params`, `st.user`
    and `st.secrets`."""
    return (
        isinstance(arg, Mapping)
        and arg.__class__.__module__.startswith("blitnoi")
        and callable(getattr(arg, "to_dict", None))
        and not _is_delta_generator(arg)
    )


def _is_json_like(arg: Any) -> bool:
    """Whether st.write() shows `arg` with st.json."""
    return (
        isinstance(arg, _JSON_TYPES)
        or _is_custom_dict(arg)
        or _is_namedtuple(arg)
        or _is_pydantic_model(arg)
        or (
            isinstance(arg, (list, tuple, set, frozenset))
            and len(arg) > 0
            and _is_pydantic_model(next(iter(arg)))
        )
    )


def _as_inline_code(value: str) -> str:
    """Wraps `value` in enough backticks to show it verbatim in markdown."""
    longest = max((len(run) for run in re.findall(r"`+", value)), default=0)
    if "\n" in value:
        fence = "`" * max(3, longest + 1)
        return f"{fence}\n{value}\n{fence}"
    fence = "`" * (longest + 1)
    return f"{fence}{value}{fence}"


def _clean_text(text: Any) -> str:
    if type(text) is not str:
        text = str(text)
    # Dedenting one line takes nothing off it that stripping does not.
    if "\n" not in text:
        return cast("str", text.strip())
    return textwrap.dedent(text).strip()


def _icon(icon: Any) -> str:
    """An icon as Streamlit accepts it: an emoji, a Material icon such as
    ":material/thumb_up:", or "spinner". None and blank mean no icon."""
    if icon is None:
        return ""
    if not isinstance(icon, str):
        raise StreamlitInvalidParameterTypeError(
            "icon", type(icon).__name__, ["str", "None"]
        )
    icon = icon.strip()
    if not icon:
        return ""
    if icon == "spinner":
        return "spinner"
    # Only a value starting with ":" can be a Material or an emoji shortcode.
    if icon.startswith(":"):
        if icon.lower().startswith(":material"):
            return _material_icon(icon)
        if _EMOJI_SHORTCODE.fullmatch(icon):
            raise StreamlitAPIException(
                f'The value "{icon}" is not a valid icon. Emoji shortcodes are '
                f"not supported. {_ICON_FORMAT_HINT}",
                error_id="invalid-emoji-shortcode",
            )
    if _looks_like_url(icon):
        shown = icon if len(icon) <= 60 else f"{icon[:60]}\u2026"
        raise StreamlitAPIException(
            f'The value "{shown}" looks like a URL. Images are not supported '
            f"for `icon`. {_ICON_FORMAT_HINT} To follow support for image icons, "
            "see https://github.com/streamlit/streamlit/issues/9770.",
            error_id="invalid-image",
        )
    # What is left in ASCII cannot be an emoji; say so without looking.
    if icon.isascii():
        raise StreamlitAPIException(
            f'The value "{icon}" is not a valid icon. {_ICON_FORMAT_HINT}',
            error_id="invalid-icon",
        )
    if _blitnoi.is_emoji(icon):
        return cast("str", icon)
    raise StreamlitAPIException(
        f'The value "{icon}" is not a valid emoji. Please use a single emoji.',
        error_id="invalid-emoji",
    )


def _looks_like_url(icon: str) -> bool:
    """True of "scheme://", "data:" and scheme-relative "//" values."""
    return "://" in icon or icon[:5].lower() == "data:" or icon.startswith("//")


def _material_icon(icon: str) -> str:
    # A zero-width space keeps the frontend from showing the icon itself.
    shown = icon.replace("/", "\u200b/")
    match = _MATERIAL_ICON.match(icon)
    if not match:
        raise StreamlitAPIException(
            f'The value `"{shown}"` is not a valid Material icon. Please use a '
            "Material icon shortcode like **`:material\u200b/thumb_up:`**",
            error_id="invalid-material-icon",
        )
    pack, name = match.groups()
    if pack != "material" or not name or not _blitnoi.is_material_icon(name):
        raise StreamlitAPIException(
            f'The value `"{shown}"` is not a valid Material icon. Please use a '
            "Material icon shortcode like **`:material\u200b/thumb_up:`**.",
            error_id="invalid-material-icon",
        )
    return f":{pack}/{name}:"


def _help_text(help: Any) -> str:
    return textwrap.dedent(str(help)) if help else ""


# The largest value of a protobuf uint32, where pixels and spans travel.
_PROTO_UINT32_MAX = 2**32 - 1


def _validate_uint32_max(parameter: str, value: int, *, min_value: int = 1) -> None:
    """Raises when `value` does not fit the protobuf uint32 it travels in;
    `min_value` is the lower bound the error names."""
    if value < min_value or value > _PROTO_UINT32_MAX:
        raise StreamlitValueOutOfRangeError(
            parameter, value, min_value, _PROTO_UINT32_MAX
        )


def _gap(
    gap: Any, *, parameter: str = "gap", detail: str | None = None
) -> tuple[int | None, int | None]:
    """The GapSize number of `gap`, or its pixels."""
    if isinstance(gap, int) and not isinstance(gap, bool) and gap >= 0:
        # Pixel gaps travel in a protobuf uint32.
        _validate_uint32_max(parameter, gap, min_value=0)
        return None, gap
    if gap is None:
        return _NO_GAP, None
    if isinstance(gap, str) and gap.lower() in _GAP_SIZES:
        return _GAP_SIZES[gap.lower()], None
    raise StreamlitValueError(
        parameter,
        [
            *(f"'{size}'" for size in _GAP_SIZES),
            "None",
            "a non-negative integer (pixels)",
        ],
        detail=f"Got {gap!r}." if detail is None else detail,
    )


# ButtonLikeSize numbers; 0 is unset, which the frontend tells from "large".
_BUTTON_LIKE_SIZES = {"small": 1, "medium": 2, "large": 3}


def _button_size(size: Any) -> int:
    """The ButtonLikeSize number of a button's `size` (Streamlit 1.69)."""
    if size is None:
        return 0
    if not isinstance(size, str) or size not in _BUTTON_LIKE_SIZES:
        raise StreamlitValueError(
            "size",
            [f"'{name}'" for name in _BUTTON_LIKE_SIZES],
            detail=f"Got {size!r}.",
        )
    return _BUTTON_LIKE_SIZES[size]


def _check_width(width: Any, *, allow_content: bool) -> None:
    if isinstance(width, str):
        valid = width == "stretch" or (allow_content and width == "content")
    else:
        valid = isinstance(width, int) and width > 0
    if not valid:
        raise StreamlitInvalidWidthError(width, allow_content)
    if not isinstance(width, str):
        _validate_uint32_max("width", width)


def _check_height(
    height: Any, *, allow_content: bool, also: tuple[str, ...] = ()
) -> None:
    """Checks a height; `also` names keywords a command accepts besides
    Streamlit's usual ones, such as "auto"."""
    if isinstance(height, str):
        valid = (
            height == "stretch"
            or (allow_content and height == "content")
            or height in also
        )
    else:
        valid = isinstance(height, int) and height > 0
    if not valid:
        raise StreamlitInvalidHeightError(height, allow_content)
    if not isinstance(height, str):
        _validate_uint32_max("height", height)


def _check_text_alignment(text_alignment: Any) -> None:
    if text_alignment not in _TEXT_ALIGNMENTS:
        raise _invalid_value("text_alignment", [f"'{a}'" for a in _TEXT_ALIGNMENTS])


def _check_wrap(wrap: Any) -> None:
    if not isinstance(wrap, bool):
        raise _invalid_value("wrap", ["True", "False"])


def _check_markdown_wrap(wrap: Any, unsafe_allow_html: Any) -> None:
    _check_wrap(wrap)
    if wrap is False and unsafe_allow_html:
        raise StreamlitIncompatibleParametersError(
            "wrap=False",
            "unsafe_allow_html=True",
            explanation=(
                "One-line markdown cannot ellipsize raw HTML. Pass `wrap=True` "
                "to render HTML, or omit `unsafe_allow_html` to truncate."
            ),
        )


def _invalid_value(parameter: str, valid_values: list[str]) -> StreamlitValueError:
    return StreamlitValueError(parameter, valid_values)
