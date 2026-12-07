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
# Adapted from Streamlit 1.66's `streamlit.errors` for Blitnoï.
"""Exceptions raised by Blitnoï commands, named as in `streamlit.errors`."""

import os
from collections.abc import Collection
from typing import Any


def _repr(self: Any) -> str:
    """Streamlit's repr of its exceptions: the class and the attributes that
    are not empty."""
    defaults: list[Any] = [None, "", False, [], set(), {}]
    fields = ", ".join(
        f"{name}={value!r}"
        for name, value in self.__dict__.items()
        if value not in defaults
    )
    return f"{self.__class__.__name__}({fields})"


class Error(Exception):
    """Base class of the errors raised by Blitnoï."""


class StreamlitComponentRegistryError(Error):
    """Exceptions raised while discovering or registering Streamlit components."""


class FragmentStorageKeyError(Error, KeyError):
    """A KeyError raised when a fragment cannot be found in a session's fragments."""


class FragmentHandledException(Exception):  # noqa: N818 (Streamlit's name)
    """An exception a fragment raised, which it already showed."""


class NoSessionContext(Error):  # noqa: N818 (Streamlit's name)
    """Raised when a command that needs a session runs outside of one."""


class MarkdownFormattedException(Error):
    """An error whose message the browser shows as markdown."""


class StreamlitMaxRetriesError(Error):
    """Raised when a file or folder cannot be accessed after multiple retries."""


class StreamlitAPIException(MarkdownFormattedException):
    """Raised when a command is called with invalid arguments."""

    def __init__(self, *args: Any, error_id: str | None = None) -> None:
        super().__init__(*args)
        self.error_id = error_id

    def __repr__(self) -> str:
        return _repr(self)


class StreamlitDataframeConversionError(StreamlitAPIException):
    """Raised when a value cannot be converted to a DataFrame or an Arrow table."""


class DuplicateWidgetID(StreamlitAPIException):
    """Raised when two widgets of a run would have the same ID or key."""


class StreamlitAuthError(StreamlitAPIException):
    """Raised when Streamlit authentication fails."""


class StreamlitMissingAuthlibError(StreamlitAuthError):
    """Raised when authentication features are used but Authlib is not installed
    (or is older than the minimum supported version).
    """

    def __init__(self) -> None:
        super().__init__(
            "Authentication requires Authlib>=1.3.2. "
            "Install it via `pip install streamlit[auth]`."
        )


class StreamlitDuplicateElementId(DuplicateWidgetID):
    """Raised when two elements of a run have the same auto-generated ID."""

    def __init__(self, element_type: str) -> None:
        super().__init__(
            f"There are multiple `{element_type}` elements with the same "
            "auto-generated ID. When this element is created, it is assigned an "
            "internal ID based on the element type and provided parameters. Multiple "
            "elements with the same type and parameters will cause this error.\n\n"
            "To fix this error, please pass a unique `key` argument to the "
            f"`{element_type}` element."
        )


class StreamlitDuplicateElementKey(DuplicateWidgetID):
    """Raised when two elements or forms of a run have the same key."""

    def __init__(self, user_key: str) -> None:
        super().__init__(
            f"There are multiple elements with the same `key='{user_key}'`. "
            "To fix this, please make sure that the `key` argument is unique for "
            "each element you create."
        )


class UnserializableSessionStateError(StreamlitAPIException):
    """Raised when a session state value cannot be pickled."""


class StreamlitAPIWarning(StreamlitAPIException, Warning):
    """A warning shown in the app, with the stack where it arose."""

    def __init__(self, *args: Any) -> None:
        import inspect
        import traceback

        super().__init__(*args)
        self.tacked_on_stack = traceback.extract_stack(inspect.currentframe())

    def __repr__(self) -> str:
        return _repr(self)


class LocalizableStreamlitException(StreamlitAPIException):
    """An error whose message is a format string, whose arguments are kept.

    As in Streamlit, the message is formatted with the keyword arguments,
    which `exec_kwargs` gives, and `error_id` is not one of them.
    """

    def __init__(self, message: str, **kwargs: Any) -> None:
        error_id = kwargs.pop("error_id", None)
        super().__init__(message.format(**kwargs), error_id=error_id)
        self._exec_kwargs = kwargs

    @property
    def exec_kwargs(self) -> dict[str, Any]:
        return self._exec_kwargs


class StreamlitInvalidURLError(LocalizableStreamlitException):
    """Raised when a URL is malformed or uses an unsupported protocol."""

    def __init__(
        self, url: str, protocols: Collection[str] = ("http", "https", "mailto")
    ) -> None:
        # mailto: has no authority, so it is written without slashes.
        prefixes = [
            f'"{protocol}:"' if protocol == "mailto" else f'"{protocol}://"'
            for protocol in protocols
        ]
        if len(prefixes) <= 2:
            protocols_text = " or ".join(prefixes)
        else:
            protocols_text = f"{', '.join(prefixes[:-1])}, or {prefixes[-1]}"
        super().__init__(
            '"{url}" is not a valid URL. '
            "You must use a fully qualified domain beginning with {protocols}.",
            url=url,
            protocols=protocols_text,
        )


class StreamlitInvalidColumnSpecError(LocalizableStreamlitException):
    """Raised when `st.columns` gets no column, or a weight that is not positive."""

    def __init__(self) -> None:
        super().__init__(
            "The `spec` argument to `st.columns` must be either a positive integer "
            "(number of columns) or a list of positive numbers (width ratios of the "
            "columns). See [documentation](https://docs.streamlit.io/develop/"
            "api-reference/layout/st.columns) for more information."
        )


class StreamlitSelectionCountExceedsMaxError(LocalizableStreamlitException):
    """Raised when a multiselect has more options selected than `max_selections`."""

    def __init__(
        self, current_selections_count: int, max_selections_count: int
    ) -> None:
        super().__init__(
            "Multiselect has {current_selections_count} {current_selections_noun} "
            "selected but `max_selections` is set to {max_selections_count}. "
            "This happened because you either gave too many options to `default` "
            "or you manipulated the widget's state through `st.session_state`. "
            "Note that the latter can happen before the line indicated in the "
            "traceback. Please select at most {max_selections_count} {options_noun}.",
            current_selections_count=current_selections_count,
            current_selections_noun="option"
            if current_selections_count == 1
            else "options",
            max_selections_count=max_selections_count,
            options_noun="option" if max_selections_count == 1 else "options",
        )


class StreamlitMixedNumericTypesError(LocalizableStreamlitException):
    """Raised when the numbers given to `st.number_input` mix ints and floats."""

    def __init__(self, value: Any, min_value: Any, max_value: Any, step: Any) -> None:
        message = "All numerical arguments must be of the same type."
        types: dict[str, str | None] = {}
        for name, argument in (
            ("value", value),
            ("min_value", min_value),
            ("max_value", max_value),
            ("step", step),
        ):
            types[f"{name}_type"] = None
            if argument is not None:
                types[f"{name}_type"] = type(argument).__name__
                message += f"\n`{name}` has {{{name}_type}} type."
        super().__init__(message, **types)


class StreamlitValueBelowMinError(LocalizableStreamlitException):
    """Raised when a widget's value is below its `min_value`."""

    def __init__(self, value: Any, min_value: Any) -> None:
        super().__init__(
            "The `value` {value} is less than the `min_value` {min_value}.",
            value=value,
            min_value=min_value,
        )


class StreamlitValueAboveMaxError(LocalizableStreamlitException):
    """Raised when a widget's value is above its `max_value`."""

    def __init__(self, value: Any, max_value: Any) -> None:
        super().__init__(
            "The `value` {value} is greater than the `max_value` {max_value}.",
            value=value,
            max_value=max_value,
        )


class StreamlitInvalidMinMaxError(LocalizableStreamlitException):
    """Raised when `min_value` is greater than `max_value`, or equal for a slider."""

    def __init__(self, min_value: Any, max_value: Any) -> None:
        if min_value == max_value:
            message = (
                "The `min_value` and `max_value` parameters are both set to "
                "{min_value}. They must not be equal."
            )
        else:
            message = (
                "The `min_value`, set to {min_value}, cannot be greater than "
                "the `max_value`, set to {max_value}."
            )
        super().__init__(message, min_value=min_value, max_value=max_value)


class StreamlitValueOutOfRangeError(LocalizableStreamlitException):
    """Raised when a parameter is outside a closed range."""

    def __init__(
        self,
        parameter: str,
        value: Any,
        min_value: Any,
        max_value: Any,
        *,
        detail: str | None = None,
    ) -> None:
        message = (
            "The `{parameter}` parameter, set to {value}, is outside the "
            "required range [{min_value}, {max_value}]."
        )
        if detail:
            message += " {detail}"
        super().__init__(
            message,
            parameter=parameter,
            value=value,
            min_value=min_value,
            max_value=max_value,
            detail=detail,
        )


class StreamlitJSNumberBoundsError(LocalizableStreamlitException):
    """Raised when a number exceeds what the browser's JavaScript can hold."""

    # Streamlit's signature: a message, and no arguments to format it with.
    # pylint: disable-next=useless-parent-delegation
    def __init__(self, message: str) -> None:
        super().__init__(message)


class StreamlitInvalidNumberFormatError(LocalizableStreamlitException):
    """Raised when the format of `st.number_input` cannot format a number."""

    def __init__(self, format: str) -> None:
        super().__init__(
            "Format string for `st.number_input` contains invalid characters: {format}",
            format=format,
        )


class StreamlitMissingRequiredParameterError(LocalizableStreamlitException):
    """Raised when a required parameter is missing, None, or empty."""

    def __init__(self, parameter: str, *, detail: str | None = None) -> None:
        message = "The `{parameter}` parameter is required."
        if detail:
            message += " {detail}"
        super().__init__(message, parameter=parameter, detail=detail)


class StreamlitIncompatibleParametersError(LocalizableStreamlitException):
    """Raised when parameters that cannot go together are used together."""

    def __init__(
        self,
        first_use: str,
        second_use: str,
        *other_uses: str,
        explanation: str | None = None,
    ) -> None:
        uses = (first_use, second_use, *other_uses)
        quoted = [f"`{use}`" for use in uses]
        if len(quoted) == 2:
            uses_text = f"{quoted[0]} and {quoted[1]}"
        else:
            uses_text = ", ".join(quoted[:-1]) + f", and {quoted[-1]}"
        message = "{uses_text} cannot be used together."
        if explanation:
            message += " {explanation}"
        super().__init__(
            message, uses_text=uses_text, uses=list(uses), explanation=explanation
        )


class StreamlitQueryParamDictValueError(LocalizableStreamlitException):
    """Raised when a query parameter is set to a dictionary."""

    def __init__(self, key: str) -> None:
        super().__init__(
            "Query param value for `{key}` cannot be set to a dictionary. "
            "Provide a string or iterable of strings instead.",
            key=key,
        )


class StreamlitPageNotFoundError(LocalizableStreamlitException):
    """Raised when a page of a multipage app cannot be found."""

    def __init__(
        self,
        page: str,
        main_script_directory: str | None = None,
        uses_pages_directory: bool = False,
    ) -> None:
        if main_script_directory is None:
            super().__init__(
                "Unable to create Page. The file `{page}` could not be found.",
                page=page,
            )
            return
        directory = os.path.basename(main_script_directory)
        if uses_pages_directory:
            message = (
                "Could not find page: `{page}`. You must provide a file path "
                "relative to the entrypoint file (from the directory `{directory}`). "
                "Only the entrypoint file and files in the `pages/` directory are "
                "supported."
            )
        else:
            message = (
                "Could not find page: `{page}`. You must provide a `Page` object "
                "or file path relative to the entrypoint file. Only pages "
                "previously defined by `st.Page` and passed to `st.navigation` are "
                "allowed."
            )
        super().__init__(message, page=page, directory=directory)


class BidiComponentError(LocalizableStreamlitException):
    """Base class for bidirectional (custom components v2) component errors."""


class BidiComponentInvalidIdError(BidiComponentError):
    """Exception raised when an invalid ID component is provided."""

    def __init__(self, part: str, delimiter: str) -> None:
        super().__init__(
            "The `{part}` of a bidirectional component's ID must not contain "
            "the delimiter sequence `{delimiter}`.",
            part=part,
            delimiter=delimiter,
        )


class BidiComponentInvalidCallbackNameError(BidiComponentError):
    """Exception raised when a callback with an invalid name is provided."""

    def __init__(self, callback_name: str) -> None:
        super().__init__(
            "The callback name `'{callback_name}'` is not allowed. "
            "Callback names must follow the pattern `on_{{event_name}}_change` "
            "where `event_name` is not empty.",
            callback_name=callback_name,
        )


class BidiComponentInvalidDefaultKeyError(BidiComponentError):
    """Exception raised when an invalid key is provided in the default dict."""

    def __init__(self, state_key: str, available_keys: list[str]) -> None:
        super().__init__(
            "Key `'{state_key}'` in `default` is not a valid state name. "
            "Valid state names are those with corresponding "
            "`on_{{state_name}}_change` callbacks. Available state names: "
            "`{available_keys}`",
            state_key=state_key,
            available_keys=available_keys or "none",
        )


class BidiComponentUnserializableDataError(BidiComponentError):
    """Exception raised when data provided to a bidirectional component cannot be serialized."""

    def __init__(self) -> None:
        super().__init__(
            "The `data` provided to the bidirectional component could not be serialized. "
            "Please ensure the data is JSON-serializable, or is a supported data structure "
            "like a pandas DataFrame."
        )


class StreamlitInvalidFormCallbackError(LocalizableStreamlitException):
    """Raised when a widget of a form, other than a submit button, has a callback."""

    def __init__(self) -> None:
        super().__init__(
            "Within a form, callbacks can only be defined on `st.form_submit_button`. "
            "Defining callbacks on other widgets inside a form is not allowed."
        )


class StreamlitInvalidLayoutContextError(StreamlitAPIException):
    """Raised when a command is used where it cannot be, such as in a form."""


def _markdown_code_span(text: str) -> str:
    """`text` as a Markdown code span, whose fence is longer than any run of
    backticks inside it, which would otherwise end it early."""
    fence = "`"
    while fence in text:
        fence += "`"
    return f"{fence}{text}{fence}"


def _session_state_item(key: str) -> str:
    """`st.session_state[key]`, with brackets, which any key allows, as a
    code span."""
    return _markdown_code_span(f"st.session_state[{key!r}]")


class StreamlitValueAssignmentNotAllowedError(LocalizableStreamlitException):
    """Raised when `st.session_state` sets a key that cannot be set."""

    def __init__(self, key: str) -> None:
        super().__init__(
            "{session_state_item} is read-only and cannot be "
            "assigned through session state. Use a different session state key "
            "for values you need to set.",
            session_state_item=_session_state_item(key),
            key=key,
        )


class StreamlitWidgetAlreadyInstantiatedError(LocalizableStreamlitException):
    """Raised when `st.session_state` sets the key of a widget already shown."""

    def __init__(self, key: str) -> None:
        super().__init__(
            "{session_state_item} cannot be modified after the widget with "
            "that key is instantiated. Assign {session_state_item} before "
            "creating the widget, or update it from an `on_change` or "
            "`on_click` callback, which runs before the widget is instantiated. "
            "If this is a read-only session state key (buttons, file and media "
            "inputs, `st.data_editor`, forms, chart or `ButtonColumn` "
            "selections), store the value under a different session state key.",
            session_state_item=_session_state_item(key),
            key=key,
        )


class StreamlitInvalidColorError(LocalizableStreamlitException):
    """Raised when a color is not a valid hex string or RGB(A) sequence."""

    def __init__(self, color: Any) -> None:
        super().__init__(
            "This does not look like a valid color: {color}.\n\n"
            "Colors must be in one of the following formats:\n\n"
            "* Hex string with 3, 4, 6, or 8 digits. Example: `'#00ff00'`\n"
            "* List or tuple with 3 or 4 components. Example: `[1.0, 0.5, 0, 0.2]`",
            color=repr(color),
        )


class StreamlitBadTimeStringError(LocalizableStreamlitException):
    """Raised when a duration such as a cache `ttl` cannot be read."""

    def __init__(self, time_string: str) -> None:
        super().__init__(
            "Time string doesn't look right. It should be formatted as `'1d2h34m'` "
            "or `2 days`, for example. Got: {time_string}",
            time_string=time_string,
        )


# Streamlit's hierarchy.
# pylint: disable-next=too-many-ancestors
class StreamlitSecretNotFoundError(LocalizableStreamlitException, FileNotFoundError):
    """Raised when a secret cannot be found or a secrets source cannot be read."""


class StreamlitInvalidWidthError(LocalizableStreamlitException):
    """Raised when a `width` is neither a keyword nor a positive number of pixels."""

    def __init__(self, width: Any, allow_content: bool = False) -> None:
        valid_values = "a positive integer (pixels) or 'stretch'"
        if allow_content:
            valid_values = "a positive integer (pixels), 'stretch', or 'content'"
        super().__init__(
            "Invalid width value: {width}. Width must be either {valid_values}.",
            width=repr(width),
            valid_values=valid_values,
        )


class StreamlitInvalidHeightError(LocalizableStreamlitException):
    """Raised when a `height` is neither a keyword nor a positive number of pixels."""

    def __init__(self, height: Any, allow_content: bool = False) -> None:
        valid_values = "a positive integer (pixels) or 'stretch'"
        if allow_content:
            valid_values = "a positive integer (pixels), 'stretch', or 'content'"
        super().__init__(
            "Invalid height value: {height}. Height must be either {valid_values}.",
            height=repr(height),
            valid_values=valid_values,
        )


class StreamlitValueError(LocalizableStreamlitException):
    """Raised when a parameter receives a value outside a known set of options."""

    def __init__(
        self,
        parameter: str,
        valid_values: Collection[str],
        *,
        detail: str | None = None,
    ) -> None:
        message = "Invalid `{parameter}` value. Supported values: {valid_values}."
        if detail:
            message += " {detail}"
        super().__init__(
            message,
            parameter=parameter,
            valid_values=", ".join(valid_values),
            detail=detail,
        )


class StreamlitInvalidParameterTypeError(LocalizableStreamlitException):
    """Raised when a parameter has an unsupported type."""

    def __init__(
        self,
        parameter: str,
        provided_type: str,
        expected_types: list[str],
        *,
        detail: str | None = None,
    ) -> None:
        message = (
            "Invalid `{parameter}` type. Expected one of: {expected_types}. "
            "Provided type: {provided_type}."
        )
        if detail:
            message += " {detail}"
        super().__init__(
            message,
            parameter=parameter,
            expected_types=", ".join(expected_types),
            provided_type=provided_type,
            detail=detail,
        )


class StreamlitDefaultNotInOptionsError(LocalizableStreamlitException):
    """Raised when a default value of a selection widget is not among its options."""

    def __init__(self, value: Any) -> None:
        super().__init__(
            "The default value '{value}' is not part of the options. "
            "Please make sure that every default value also exists in the options.",
            value=value,
        )


class StreamlitInvalidThemeError(LocalizableStreamlitException):
    """Raised when the theme of the config cannot be loaded."""


class StreamlitInvalidThemeOptionError(StreamlitInvalidThemeError):
    """Raised when a theme option has an invalid value."""


class StreamlitInvalidThemeSectionError(StreamlitInvalidThemeError):
    """Raised when the config has a theme section Streamlit does not know."""

    def __init__(self, option_name: str, file_path_or_url: str = "config.toml") -> None:
        super().__init__(
            "Invalid theme section: `{option_name}` found in {file_path_or_url}. "
            "Valid sections are: `theme`, `theme.light`, `theme.dark`, "
            "`theme.sidebar`, `theme.light.sidebar`, and `theme.dark.sidebar`.",
            option_name=option_name,
            file_path_or_url=file_path_or_url,
        )


# Streamlit's docstrings, for what Streamlit documents (blitnoi/_docs.py).
from blitnoi import _docs  # noqa: E402

_docs.document(__name__)
