# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The commands Blitnoï added take the arguments Streamlit's take."""

import inspect

import pytest

streamlit = pytest.importorskip("streamlit")

# Ruff's isort files streamlit as first-party, beside blitnoi (pyproject.toml).
# pylint: disable=wrong-import-order
import streamlit.components.v1 as streamlit_components  # noqa: E402
from streamlit.components.v1.custom_component import (  # noqa: E402
    CustomComponent as StreamlitCustomComponent,
)
from streamlit.testing.v1 import app_test as streamlit_app_test  # noqa: E402
from streamlit.testing.v1 import (  # noqa: E402
    element_tree as streamlit_element_tree,
)

import blitnoi as bn  # noqa: E402
import blitnoi.components.v1 as components  # noqa: E402
from blitnoi.components.v1.custom_component import CustomComponent  # noqa: E402
from blitnoi.testing.v1 import app_test, element_tree  # noqa: E402


def parameters(func):
    # Annotations are strings in both, but may name other types.
    return [
        (p.name, p.kind, _default(p))
        for p in inspect.signature(func).parameters.values()
    ]


def _default(parameter):
    """A parameter's default; each library has its own sentinel for an
    argument left out (`st.set_page_config(run_every=<unset>)`)."""
    unset = repr(parameter.default) == "<unset>"
    return "<unset>" if unset else parameter.default


# The parameters each command may add to Streamlit's, from the
# specifications (extensions policy, A-6), such as
# "set_page_config": frozenset({"margin_left"}). Any other difference from
# Streamlit's signature fails.
EXTENSION_PARAMETERS: dict[str, frozenset[str]] = {
    # docs/specs/speci_issue_6336.md; top and bottom are the theme's (§10).
    "set_page_config": frozenset({"margin_left", "margin_right"}),
    # docs/specs/speci_issue_5370.md
    "table": frozenset({"sparsify"}),
    "dataframe": frozenset({"sparsify"}),
    # docs/specs/speci_issue_904.md and speci_issue_10827.md, and
    # speci_issue_3899.md (focus)
    "file_uploader": frozenset(
        {"on_disk", "destination", "required", "validator", "focus"}
    ),
    # docs/specs/speci_issue_7165.md: the rules a form checks at submission;
    # docs/specs/speci_issue_3899.md: the focus a widget takes as it appears.
    **dict.fromkeys(
        [
            "checkbox",
            "toggle",
            "radio",
            "multiselect",
        ],
        frozenset({"required", "validator", "focus"}),
    ),
    **dict.fromkeys(
        [
            "audio_input",
            "camera_input",
            "feedback",
        ],
        frozenset({"required", "validator", "focus"}),
    ),
    **dict.fromkeys(
        ["slider", "select_slider", "color_picker", "pills", "segmented_control"],
        frozenset({"validator", "focus"}),
    ),
    # Streamlit's own `required`: since 1.65 on text_input and number_input,
    # since 1.67 on text_area, selectbox and the date and time inputs.
    **dict.fromkeys(
        [
            "text_input",
            "number_input",
            "text_area",
            "selectbox",
            "time_input",
            "date_input",
            "datetime_input",
        ],
        frozenset({"validator", "focus"}),
    ),
    "form": frozenset({"validator"}),
    "form_submit_button": frozenset({"skip_validation", "focus"}),
    # docs/specs/speci_issue_3899.md
    **dict.fromkeys(["button", "download_button", "chat_input"], frozenset({"focus"})),
}
# The members Blitnoï's testing classes add to Streamlit's (policy A-3).
EXTENSION_MEMBERS: dict[str, frozenset[str]] = {
    # docs/specs/speci_issue_6336.md (page_config), speci_issue_611.md
    # (export), speci_issue_6687.md
    # (wait_for_tasks), speci_issue_11101.md (ext_grid), speci_issue_6602.md
    # (resume), speci_issue_8518.md (users), speci_issue_1628.md (expire)
    "AppTest": frozenset(
        {
            "page_config",
            "export",
            "wait_for_tasks",
            "ext_grid",
            "resume",
            "expire",
            "users",
        }
    ),
    # docs/specs/speci_issue_5370.md
    "Table": frozenset({"sparsify"}),
    "Dataframe": frozenset({"sparsify"}),
}
# What every widget wrapper says of the rules its form checks
# (docs/specs/speci_issue_7165.md), and of the focus it asked for
# (docs/specs/speci_issue_3899.md).
FORM_RULE_MEMBERS = frozenset({"required", "validation_error", "focus"})
# What every block gives of the bn.ext.grid grids in it
# (docs/specs/speci_issue_11101.md); `grid` is Streamlit's st.grid since 1.67.
GRID_MEMBERS = frozenset({"ext_grid"})


def extension_members(cls):
    members = set(EXTENSION_MEMBERS.get(cls.__name__, ()))
    if any(base.__name__ == "Widget" for base in cls.__mro__):
        members |= FORM_RULE_MEMBERS
    if any(base.__name__ == "Block" for base in cls.__mro__):
        members |= GRID_MEMBERS
    return members


def streamlit_parameters(name, func):
    """The parameters of a command without the extension parameters allowed
    for it, which are keyword-only, have a default, and come after
    Streamlit's (A-1)."""
    allowed = EXTENSION_PARAMETERS.get(name, frozenset())
    params = list(inspect.signature(func).parameters.values())
    names = [p.name for p in params]
    assert allowed <= set(names), f"{name} lacks {sorted(allowed - set(names))}"
    for param in params:
        if param.name in allowed:
            assert param.kind is inspect.Parameter.KEYWORD_ONLY, (name, param.name)
            assert param.default is not inspect.Parameter.empty, (name, param.name)
    if allowed:
        first = min(names.index(extension) for extension in allowed)
        assert all(
            param.name in allowed or param.kind is inspect.Parameter.VAR_KEYWORD
            for param in params[first:]
        ), f"{name}: an extension parameter comes before Streamlit's"
    return [(p.name, p.kind, _default(p)) for p in params if p.name not in allowed]


def _commands():
    """Blitnoï's commands that are Streamlit's, but st.help, which shows its
    own module when called without an argument."""
    return sorted(
        name
        for name in bn.__all__
        if callable(theirs := getattr(streamlit, name, None))
        and not isinstance(theirs, type)
        and name != "help"
    )


@pytest.mark.parametrize("name", _commands())
def test_commands_take_streamlit_arguments(name):
    assert streamlit_parameters(name, getattr(bn, name)) == parameters(
        getattr(streamlit, name)
    )


# Every command of the baseline. An upgrade that brings a new one fails the
# test below, so that whoever ports it decides what the extensions owe it
# before adding it here: `sparsify` for a table of multi-level labels
# (speci_issue_5370.md), `required` and `validator` for an input a form can
# refuse (speci_issue_7165.md).
BASELINE_COMMANDS = frozenset(
    {
        "altair_chart",
        "area_chart",
        "audio",
        "audio_input",
        "badge",
        "balloons",
        "bar_chart",
        "button",
        "cache_data",
        "cache_resource",
        "camera_input",
        "caption",
        "card",
        "chat_input",
        "chat_message",
        "checkbox",
        "code",
        "color_picker",
        "columns",
        "connection",
        "container",
        "data_editor",
        "dataframe",
        "date_input",
        "datetime_input",
        "dialog",
        "divider",
        "download_button",
        "echarts_chart",
        "echo",
        "empty",
        "error",
        "exception",
        "expander",
        "feedback",
        "file_uploader",
        "form",
        "form_submit_button",
        "fragment",
        "get_option",
        "graphviz_chart",
        "grid",
        "header",
        "html",
        "iframe",
        "image",
        "info",
        "json",
        "latex",
        "line_chart",
        "link_button",
        "login",
        "logo",
        "logout",
        "map",
        "markdown",
        "menu_button",
        "mermaid_chart",
        "metric",
        "multiselect",
        "navigation",
        "number_input",
        "page_link",
        "pagination",
        "pdf",
        "pills",
        "plotly_chart",
        "popover",
        "progress",
        "pydeck_chart",
        "pyplot",
        "radio",
        "rerun",
        "scatter_chart",
        "segmented_control",
        "select_slider",
        "selectbox",
        "set_option",
        "set_page_config",
        "skeleton",
        "slider",
        "snow",
        "space",
        "spinner",
        "status",
        "stop",
        "subheader",
        "success",
        "switch_page",
        "table",
        "tabs",
        "text",
        "text_area",
        "text_input",
        "time_input",
        "title",
        "toast",
        "toggle",
        "vega_lite_chart",
        "video",
        "warning",
        "write",
        "write_stream",
    }
)


def test_the_baseline_brings_no_command_the_extensions_ignore():
    commands = set(_commands())
    added = sorted(commands - BASELINE_COMMANDS)
    removed = sorted(BASELINE_COMMANDS - commands)

    assert not added, (
        f"the baseline brought {added}. Give each what the extensions owe it, "
        "or record that it needs nothing, then add it to BASELINE_COMMANDS."
    )
    assert not removed, f"the baseline no longer has {removed}"


def test_extension_parameters_name_commands():
    from blitnoi._delta_generator import DeltaGenerator

    assert set(EXTENSION_PARAMETERS) <= set(_commands()) | set(dir(DeltaGenerator))


def test_st_adds_no_name_but_ext():
    """New commands and modules live under bn.ext (A-2): st has no other
    public name Streamlit lacks, its submodules aside."""
    import types

    def public(module):
        return {
            name
            for name in dir(module)
            if not name.startswith("_")
            and not isinstance(getattr(module, name), types.ModuleType)
        }

    assert public(bn) - public(streamlit) == set()
    assert isinstance(bn.ext, types.ModuleType)


@pytest.mark.parametrize(
    ("ours", "theirs"),
    [
        (bn.login, streamlit.login),
        (bn.logout, streamlit.logout),
        (components.declare_component, streamlit_components.declare_component),
        (components.html, streamlit_components.html),
        (components.iframe, streamlit_components.iframe),
        (CustomComponent.__call__, StreamlitCustomComponent.__call__),
        (CustomComponent.create_instance, StreamlitCustomComponent.create_instance),
        (bn.App.__init__, streamlit.App.__init__),
        (bn.App.run, streamlit.App.run),
        (bn.App.lifespan, streamlit.App.lifespan),
    ],
)
def test_signatures_match_streamlit(ours, theirs):
    if ours is bn.App.__init__:
        # docs/specs/speci_issue_5849.md, FR-2: one keyword-only parameter,
        # last, whose default is Streamlit's behavior.
        *streamlits, added = inspect.signature(ours).parameters.values()
        assert (added.name, added.kind, added.default) == (
            "cache_storage_manager",
            inspect.Parameter.KEYWORD_ONLY,
            None,
        )
        assert [(p.name, p.kind, p.default) for p in streamlits] == parameters(theirs)
        return
    assert parameters(ours) == parameters(theirs)


def _testing_classes(module):
    return sorted(
        name
        for name, value in vars(module).items()
        if isinstance(value, type)
        and value.__module__ == module.__name__
        and not name.startswith("_")
    )


@pytest.mark.parametrize(
    ("ours", "theirs", "name"),
    [
        (app_test, streamlit_app_test, "AppTest"),
        *(
            (element_tree, streamlit_element_tree, name)
            for name in _testing_classes(streamlit_element_tree)
        ),
    ],
)
def test_apptest_classes_match_streamlit(ours, theirs, name):
    """AppTest and the classes of its element tree have Streamlit's members,
    whose methods take Streamlit's arguments."""
    ours, theirs = getattr(ours, name), getattr(theirs, name)

    def public(cls):
        return {member for member in dir(cls) if not member.startswith("_")}

    assert public(ours) - extension_members(ours) == public(theirs)
    for member in sorted(public(theirs) | {"__init__"}):
        theirs_member = inspect.getattr_static(theirs, member)
        ours_member = inspect.getattr_static(ours, member)
        assert type(ours_member) is type(theirs_member), member
        if callable(theirs_member) and not isinstance(theirs_member, type):
            assert parameters(getattr(ours, member)) == parameters(
                getattr(theirs, member)
            ), member


def test_delta_generator_has_streamlit_members():
    """Containers have Streamlit's commands, which take its arguments."""
    from streamlit.delta_generator import DeltaGenerator as StreamlitDeltaGenerator

    from blitnoi._delta_generator import DeltaGenerator

    def public(cls):
        return {member for member in dir(cls) if not member.startswith("_")}

    assert public(DeltaGenerator) == public(StreamlitDeltaGenerator)
    for member in sorted(public(StreamlitDeltaGenerator)):
        theirs = getattr(StreamlitDeltaGenerator, member)
        # st.help shows its own module when called without an argument.
        if callable(theirs) and member != "help":
            assert streamlit_parameters(
                member, getattr(DeltaGenerator, member)
            ) == parameters(theirs), member


def test_commands_have_streamlit_s_qualified_names():
    """Python's errors name a command by its qualified name, as in
    `ImageMixin.image() got an unexpected keyword argument`."""
    from streamlit.delta_generator import DeltaGenerator as StreamlitDeltaGenerator

    from blitnoi._delta_generator import DeltaGenerator

    for member in dir(StreamlitDeltaGenerator):
        theirs = getattr(StreamlitDeltaGenerator, member)
        if not member.startswith("_") and inspect.isfunction(theirs):
            ours = getattr(DeltaGenerator, member)
            assert ours.__qualname__ == theirs.__qualname__, member
    for name in _commands():
        ours, theirs = getattr(bn, name), getattr(streamlit, name)
        assert getattr(ours, "__qualname__", None) == getattr(
            theirs, "__qualname__", None
        ), name


def test_errors_name_commands_as_streamlit_does():
    with pytest.raises(TypeError, match=r"^ImageMixin\.image\(\) got an unexpected"):
        # pylint: disable-next=unexpected-keyword-arg
        bn.image(b"", use_columns_width=True)


@pytest.mark.parametrize(
    "name",
    [
        "get_option",
        "set_option",
        "get_options_for_section",
        "get_where_defined",
        "is_manually_set",
    ],
)
def test_config_functions_match_streamlit(name):
    import streamlit.config

    import blitnoi.config

    assert parameters(getattr(blitnoi.config, name)) == parameters(
        getattr(streamlit.config, name)
    )


def test_runtime_exists_matches_streamlit():
    import streamlit.runtime

    import blitnoi.runtime

    assert parameters(blitnoi.runtime.exists) == parameters(streamlit.runtime.exists)


def test_user_has_streamlit_members():
    public = {name for name in dir(streamlit.user) if not name.startswith("_")}
    ours = {name for name in dir(bn.user) if not name.startswith("_")}
    assert ours == public


def test_typing_has_streamlit_s_types():
    import types

    import streamlit.typing

    import blitnoi.typing

    def public(module):
        return {
            name
            for name, value in vars(module).items()
            if not name.startswith("_") and isinstance(value, type)
        }

    assert public(blitnoi.typing) == public(streamlit.typing)
    assert isinstance(bn.typing, types.ModuleType)
