# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""blitnoi.errors has Streamlit's exceptions, with their bases, arguments,
messages and the arguments of their messages."""

import inspect

import pytest

streamlit_errors = pytest.importorskip("streamlit.errors")

from blitnoi import errors  # noqa: E402


def _classes(module):
    return {
        name: value
        for name, value in vars(module).items()
        if isinstance(value, type)
        and issubclass(value, BaseException)
        and value.__module__ == module.__name__
    }


def _parameters(func):
    return [
        (p.name, p.kind, p.default) for p in inspect.signature(func).parameters.values()
    ]


def test_errors_have_streamlit_classes():
    assert set(_classes(errors)) == set(_classes(streamlit_errors))


@pytest.mark.parametrize("name", sorted(_classes(streamlit_errors)))
def test_error_bases_and_arguments_match_streamlit(name):
    ours, theirs = getattr(errors, name), getattr(streamlit_errors, name)
    assert [c.__name__ for c in ours.__mro__] == [c.__name__ for c in theirs.__mro__]
    assert _parameters(ours.__init__) == _parameters(theirs.__init__)


CASES = [
    ("StreamlitAPIException", ("Oops",), {"error_id": "oops"}),
    ("UnserializableSessionStateError", ("Cannot.",), {}),
    ("StreamlitMissingAuthlibError", (), {}),
    ("StreamlitDuplicateElementId", ("button",), {}),
    ("StreamlitDuplicateElementKey", ("k",), {}),
    ("StreamlitInvalidURLError", ("x",), {}),
    ("StreamlitInvalidURLError", ("x", ("http", "https", "ftp")), {}),
    ("StreamlitInvalidColumnSpecError", (), {}),
    ("StreamlitSelectionCountExceedsMaxError", (1, 1), {}),
    ("StreamlitSelectionCountExceedsMaxError", (3, 2), {}),
    ("StreamlitMixedNumericTypesError", (1, 0.5, None, 2), {}),
    ("StreamlitMixedNumericTypesError", (None, None, 1.0, None), {}),
    ("StreamlitValueBelowMinError", (1, 2), {}),
    ("StreamlitValueAboveMaxError", (3, 2), {}),
    ("StreamlitInvalidMinMaxError", (2, 2), {}),
    ("StreamlitInvalidMinMaxError", (3, 2), {}),
    ("StreamlitValueOutOfRangeError", ("index", 5, 0, 3), {}),
    ("StreamlitValueOutOfRangeError", ("index", 5, 0, 3), {"detail": "More."}),
    ("StreamlitJSNumberBoundsError", ("too big",), {}),
    ("StreamlitInvalidNumberFormatError", ("%q",), {}),
    ("StreamlitMissingRequiredParameterError", ("label",), {}),
    ("StreamlitMissingRequiredParameterError", ("label",), {"detail": "Why."}),
    ("StreamlitIncompatibleParametersError", ("a", "b"), {}),
    ("StreamlitIncompatibleParametersError", ("a", "b", "c"), {"explanation": "No."}),
    ("StreamlitQueryParamDictValueError", ("k",), {}),
    ("StreamlitPageNotFoundError", ("p.py",), {}),
    ("StreamlitPageNotFoundError", ("p.py", "/app/dir"), {}),
    ("StreamlitPageNotFoundError", ("p.py", "/app/dir", True), {}),
    ("BidiComponentError", ("Broken.",), {}),
    ("BidiComponentInvalidIdError", ("name", "__"), {}),
    ("BidiComponentInvalidCallbackNameError", ("on_x",), {}),
    ("BidiComponentInvalidDefaultKeyError", ("x", ["a", "b"]), {}),
    ("BidiComponentInvalidDefaultKeyError", ("x", []), {}),
    ("BidiComponentUnserializableDataError", (), {}),
    ("StreamlitInvalidFormCallbackError", (), {}),
    ("StreamlitValueAssignmentNotAllowedError", ("k",), {}),
    ("StreamlitWidgetAlreadyInstantiatedError", ("k",), {}),
    # Keys that are no identifier, or hold backticks, as in Streamlit 1.66.
    ("StreamlitValueAssignmentNotAllowedError", ("my key",), {}),
    ("StreamlitValueAssignmentNotAllowedError", ("a`b``c",), {}),
    ("StreamlitWidgetAlreadyInstantiatedError", ("it's",), {}),
    ("StreamlitWidgetAlreadyInstantiatedError", ("``",), {}),
    ("StreamlitInvalidColorError", ("#zz",), {}),
    ("StreamlitBadTimeStringError", ("1x",), {}),
    ("StreamlitSecretNotFoundError", ("No secrets.",), {"error_id": "no-secrets"}),
    ("StreamlitInvalidWidthError", (-1,), {}),
    ("StreamlitInvalidWidthError", ("x", True), {}),
    ("StreamlitInvalidHeightError", (0,), {}),
    ("StreamlitInvalidHeightError", ("x", True), {}),
    ("StreamlitValueError", ("width", ["a", "b"]), {}),
    ("StreamlitValueError", ("width", ["a"]), {"detail": "D."}),
    ("StreamlitInvalidParameterTypeError", ("p", "int", ["str", "list"]), {}),
    ("StreamlitInvalidParameterTypeError", ("p", "int", ["str"]), {"detail": "D."}),
    ("StreamlitDefaultNotInOptionsError", ("v",), {}),
    ("StreamlitInvalidThemeError", ("Bad theme.",), {}),
    ("StreamlitInvalidThemeOptionError", ("Bad option.",), {}),
    ("StreamlitInvalidThemeSectionError", ("theme.x",), {}),
    ("StreamlitInvalidThemeSectionError", ("theme.x", "theme.toml"), {}),
]


def test_cases_cover_the_localizable_errors():
    localizable = {
        name
        for name, value in _classes(streamlit_errors).items()
        if issubclass(value, streamlit_errors.LocalizableStreamlitException)
        and value is not streamlit_errors.LocalizableStreamlitException
    }
    assert localizable <= {name for name, _, _ in CASES}


@pytest.mark.parametrize(("name", "args", "kwargs"), CASES)
def test_errors_match_streamlit(name, args, kwargs):
    ours = getattr(errors, name)(*args, **kwargs)
    theirs = getattr(streamlit_errors, name)(*args, **kwargs)
    assert str(ours) == str(theirs)
    assert ours.args == theirs.args
    assert ours.error_id == theirs.error_id
    assert getattr(ours, "exec_kwargs", None) == getattr(theirs, "exec_kwargs", None)
    assert repr(ours) == repr(theirs)
