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
# `streamlit` for Blitnoï.
"""blitnoi: the Streamlit API on a Rust runtime.

Use it as a drop-in replacement for Streamlit::

    import blitnoi as bn
"""

import os as _os

# As Streamlit does, before any import of Matplotlib: scripts run on a thread
# that is not the main thread, where the default GUI backends fail.
_os.environ["MPLBACKEND"] = "Agg"

import sys as _sys
import types as _types
from typing import TYPE_CHECKING as _TYPE_CHECKING

# In the browser (docs/specs/wasm_spike.md), the native module is built
# without the server: the names it lacks are written on it, in Python,
# before anything reads them.
if _sys.platform == "emscripten" or _os.environ.get("BLITNOI_BROWSER"):
    from blitnoi import _browser_native as _browser_native

    _browser_native.install()

# The version of Streamlit whose API Blitnoï has, which apps check. Blitnoï's
# own version is `importlib.metadata.version("blitnoi")`.
__version__ = "1.69.0"

from blitnoi import column_config, errors
from blitnoi import components as components
from blitnoi import config as config
from blitnoi import runtime as runtime
from blitnoi._bottom import BottomContainerProxy as _BottomContainerProxy
from blitnoi._caching import cache_data, cache_resource
from blitnoi._config import get_option, set_option
from blitnoi._context import ContextProxy as _ContextProxy
from blitnoi._delta_generator import bottom_dg as _bottom_dg
from blitnoi._delta_generator import event_dg as _event_dg
from blitnoi._delta_generator import main_dg as _main
from blitnoi._delta_generator import sidebar_dg as sidebar
from blitnoi._echo import echo
from blitnoi._execution import rerun, stop
from blitnoi._fragment import dialog, fragment
from blitnoi._logo import logo
from blitnoi._navigation import Page, navigation, switch_page
from blitnoi._page_config import set_page_config
from blitnoi._query_params import QueryParamsProxy as _QueryParamsProxy
from blitnoi._secrets import secrets_singleton as secrets
from blitnoi._state import SessionStateProxy as _SessionStateProxy
from blitnoi._user import UserInfoProxy as _UserInfoProxy
from blitnoi._user import login, logout

# As in Streamlit, commands write to the main area, or to the innermost
# container entered with `with`.
button = _main.button
caption = _main.caption
checkbox = _main.checkbox
code = _main.code
color_picker = _main.color_picker
columns = _main.columns
container = _main.container
grid = _main.grid
card = _main.card
date_input = _main.date_input
exception = _main.exception
expander = _main.expander
form = _main.form
form_submit_button = _main.form_submit_button
header = _main.header
markdown = _main.markdown
multiselect = _main.multiselect
number_input = _main.number_input
pills = _main.pills
popover = _main.popover
radio = _main.radio
segmented_control = _main.segmented_control
select_slider = _main.select_slider
selectbox = _main.selectbox
slider = _main.slider
subheader = _main.subheader
tabs = _main.tabs
text = _main.text
text_area = _main.text_area
text_input = _main.text_input
time_input = _main.time_input
title = _main.title
toggle = _main.toggle
write = _main.write

dataframe = _main.dataframe
error = _main.error
info = _main.info
json = _main.json
metric = _main.metric
success = _main.success
spinner = _main.spinner
table = _main.table
progress = _main.progress
empty = _main.empty
latex = _main.latex
divider = _main.divider
badge = _main.badge
status = _main.status
chat_message = _main.chat_message
chat_input = _main.chat_input
# As in Streamlit, toasts go to the event root container.
toast = _event_dg.toast
line_chart = _main.line_chart
area_chart = _main.area_chart
bar_chart = _main.bar_chart
scatter_chart = _main.scatter_chart
altair_chart = _main.altair_chart
vega_lite_chart = _main.vega_lite_chart
plotly_chart = _main.plotly_chart
graphviz_chart = _main.graphviz_chart
map = _main.map  # noqa: A001 (Streamlit's name)
pydeck_chart = _main.pydeck_chart
page_link = _main.page_link
link_button = _main.link_button
menu_button = _main.menu_button
feedback = _main.feedback
pagination = _main.pagination
audio_input = _main.audio_input
camera_input = _main.camera_input
datetime_input = _main.datetime_input
data_editor = _main.data_editor
image = _main.image
pyplot = _main.pyplot
audio = _main.audio
video = _main.video
download_button = _main.download_button
echarts_chart = _main.echarts_chart
file_uploader = _main.file_uploader
warning = _main.warning
write_stream = _main.write_stream
help = _main.help  # noqa: A001 (Streamlit's name)
balloons = _main.balloons
snow = _main.snow
html = _main.html
iframe = _main.iframe
pdf = _main.pdf
space = _main.space
skeleton = _main.skeleton
mermaid_chart = _main.mermaid_chart
_bidi_component = _main._bidi_component

session_state = _SessionStateProxy()
query_params = _QueryParamsProxy()
context = _ContextProxy()
user = _UserInfoProxy()

# As in Streamlit, `st.components.v1` works without importing it.
import blitnoi.components.v1  # noqa: E402, F401 (imported for the `st.components.v1` attribute)
import blitnoi.components.v2  # noqa: E402, F401 (imported for the `st.components.v2` attribute)
import blitnoi.typing  # noqa: E402, F401

# As in Streamlit, checked where it is used.
bottom = _BottomContainerProxy(_bottom_dg)

if "altair.utils.schemapi" in _sys.modules:
    from blitnoi import _vega_charts as _vc

    _vc.ensure_altair_fast_validation()

# The ASGI app and the connections, whose modules take a while to import,
# load when an app first uses them.
_LAZY = {
    "App": ("blitnoi._app", "App"),
    # Blitnoï's extensions, a namespace Streamlit does not have; not in
    # __all__, which lists Streamlit's names.
    "ext": ("blitnoi.ext", None),
    "connection": ("blitnoi._connection_factory", "connection_factory"),
    "connections": ("blitnoi.connections", None),
}


class _MissingAttributeMessage:
    """The message of the `AttributeError` for a missing `st.*` name: the
    successors of a removed name, or the close matches of a typo, as in
    Streamlit. Written only when shown, as Streamlit 1.66 does (#17311), so
    that `hasattr` and `getattr` with a default import nothing, which
    changed `sys.modules` while code iterated over it."""

    __slots__ = ("_module", "_name")

    def __init__(self, name: str, module: _types.ModuleType) -> None:
        self._name = name
        self._module = module

    def __str__(self) -> str:
        try:
            from blitnoi._command_suggestions import message  # noqa: PLC0415

            return message(self._name, self._module, _LAZY)
        except Exception:  # noqa: BLE001 (the plain message, whatever went wrong)
            return f"module {self._module.__name__!r} has no attribute {self._name!r}"


if _TYPE_CHECKING:
    # The lazy names, with their types, for the type checkers and the editors.
    from blitnoi import connections as connections
    from blitnoi import ext as ext
    from blitnoi._app import App as App

    # A stub alone, which pylint does not read.
    # pylint: disable-next=import-error,no-name-in-module
    from blitnoi._overloads import connection_factory as connection
else:
    # Not shown to them: it would make a name that does not exist an object.
    def __getattr__(name: str) -> object:
        lazy = _LAZY.get(name)
        if lazy is None:
            this = _sys.modules[__name__]
            raise AttributeError(
                _MissingAttributeMessage(name, this), name=name, obj=this
            )
        import importlib  # noqa: PLC0415

        module, attribute = lazy
        value = importlib.import_module(module)
        if attribute is not None:
            value = getattr(value, attribute)
        globals()[name] = value
        _docs.document(__name__, (name,))
        return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_LAZY})


__all__ = [
    "Page",
    "__version__",
    "altair_chart",
    "area_chart",
    "audio",
    "audio_input",
    "badge",
    "balloons",
    "bar_chart",
    "bottom",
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
    "column_config",
    "columns",
    # Given by the lazy __getattr__ above.
    # pylint: disable-next=undefined-all-variable
    "connection",
    "connections",
    "container",
    "context",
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
    "errors",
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
    "help",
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
    "query_params",
    "radio",
    "rerun",
    "scatter_chart",
    "secrets",
    "segmented_control",
    "select_slider",
    "selectbox",
    "session_state",
    "set_option",
    "set_page_config",
    "sidebar",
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
    "user",
    "vega_lite_chart",
    "video",
    "warning",
    "write",
    "write_stream",
]

# Streamlit's docstrings, for what Streamlit documents (blitnoi/_docs.py); the
# attributes that load when first used get theirs then.
from blitnoi import _docs, _focus, _form_rules  # noqa: E402
from blitnoi._delta_generator import DeltaGenerator as _DeltaGenerator  # noqa: E402

_form_rules.document(_DeltaGenerator)
_focus.document(_DeltaGenerator)
_docs.document(__name__)
