# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The base of Blitnoï's extensions: the `bn.ext` namespace and the
`blitnoi.*` configuration options (docs/specs/extensions_policy.md)."""

import pytest

import blitnoi as bn
from blitnoi import _config, _config_extensions


def test_ext_is_a_namespace_of_its_own():
    import blitnoi.ext

    assert bn.ext is blitnoi.ext
    assert "ext" in dir(bn)
    # __all__ lists Streamlit's names.
    assert "ext" not in bn.__all__


def test_options_are_named_and_set_as_streamlit_s_are():
    key, entry = _config_extensions.option("blitnoi.layout.marginLeft", None, str)

    assert key == "blitnoi.layout.marginLeft"
    assert entry == (
        None,
        str,
        False,
        False,
        False,
        "STREAMLIT_BLITNOI_LAYOUT_MARGIN_LEFT",
    )


@pytest.mark.parametrize(
    "key",
    [
        "layout.marginLeft",
        "blitnoi.marginLeft",
        "blitnoi.Layout.top",
        "blitnoi.layout.Top",
    ],
)
def test_names_outside_blitnoi_sections_are_refused(key):
    with pytest.raises(ValueError, match=r"blitnoi\.<section>\.<option>"):
        _config_extensions.option(key, None, str)


def test_every_option_follows_the_policy():
    for key, entry in _config_extensions.OPTIONS.items():
        assert _config_extensions.option(key, *entry[:2])[0] == key
        assert entry[5] == _config_extensions.env_var(key)
        assert _config.OPTIONS[key] == entry


@pytest.fixture
def option():
    """A Blitnoï option, as an extension would add one."""
    key, entry = _config_extensions.option(
        "blitnoi.test.someFlag", False, bool, scriptable=True
    )
    _config.OPTIONS[key] = entry
    _config._reset()
    yield key
    del _config.OPTIONS[key]
    _config._reset()


def test_a_table_of_the_config_file_sets_an_option(option):
    _config._update_config_with_toml("[blitnoi.test]\nsomeFlag = true\n", "config.toml")

    assert bn.get_option(option) is True


def test_the_environment_and_flags_set_an_option(option, monkeypatch):
    monkeypatch.setenv("STREAMLIT_BLITNOI_TEST_SOME_FLAG", "true")
    flags, rest = _config.options_from_command_line([])
    assert flags[option] is True

    flags, rest = _config.options_from_command_line(
        ["--blitnoi.test.someFlag", "false", "app.py"]
    )
    assert flags[option] is False
    assert rest == ["app.py"]


def test_a_script_sets_a_scriptable_option(option):
    bn.set_option(option, True)

    assert bn.get_option(option) is True


def test_an_unknown_option_is_reported_as_streamlit_does(monkeypatch):
    warnings = []
    monkeypatch.setattr(
        _config._LOGGER,
        "warning",
        lambda message, *args: warnings.append(message % args),
    )

    _config._update_config_with_toml("[blitnoi.test]\nnothing = 1\n", "config.toml")

    assert warnings == [
        (
            '"blitnoi.test.nothing" is not a valid config option. If you previously '
            "had this config option set, it may have been removed."
        )
    ]
