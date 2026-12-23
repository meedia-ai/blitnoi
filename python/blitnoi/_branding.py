# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The name the page shows (docs/specs/extensions_policy.md, P-4): Blitnoï,
where Streamlit names itself, and `blitnoi`, where it tells to run a
`streamlit` command or to install the `streamlit` package with an extra.

The framework's own errors keep Streamlit's messages, which `str()` gives a
script as Streamlit does, and its objects Streamlit's docstrings, which
`help()` gives; the page shows them with `blitnoized`, in its errors and in
`st.help`. The parity tests hold Streamlit to the same rule
(compat/blitnoized_streamlit.py), so that both show the same page.

This module imports nothing of Blitnoï's: the reference loads it on its own,
without the package.
"""

import re
import types
from typing import Any

# "Streamlit" as a word, "Streamlit's" included, where it names the framework
# that runs: not in a longer name such as `StreamlitAPIException`, nor where
# it names what Streamlit's company provides, and keeps its name: its cloud,
# its documentation and its bug tracker, which the messages link to.
_FRAMEWORK = re.compile(
    r"\bStreamlit\b(?!(?: Community)? Cloud| PDF documentation| bug| Component docs)"
)


# The commands a message tells to run, which Blitnoï's command line has under
# the same names: `streamlit run app.py` is `blitnoi run app.py`.
_COMMAND = re.compile(
    r"\bstreamlit (?=(?:run|hello|config show|cache clear|version|skills|init"
    r"|docs|help)\b)"
)
# The extras a message tells to install, which Blitnoï's package has under
# the same names: `pip install streamlit[pdf]` installs Streamlit, where
# `pip install blitnoi[pdf]` adds the viewer to Blitnoï. Other extras, such
# as `streamlit[snowflake]`, keep Streamlit's name.
_EXTRA = re.compile(r"\bstreamlit(?=\[(?:auth|charts|pdf|sql)\])")


def blitnoized(text: str) -> str:
    """`text`, a message of the framework, as the page shows it: with
    Blitnoï where it names Streamlit the framework, and Blitnoï's commands
    and package where it tells to run Streamlit's or to install it."""
    text = _COMMAND.sub("blitnoi ", text)
    text = _EXTRA.sub("blitnoi", text)
    return _FRAMEWORK.sub("Blitnoï", text)


def is_framework_object(obj: Any, package: str) -> bool:
    """Whether `obj`, which `st.help` documents, is the framework's own,
    from `package`: its docstring is then the framework's, which the page
    shows with `blitnoized`, where a script's objects keep theirs."""
    if isinstance(obj, types.ModuleType):
        name = obj.__name__
    else:
        if isinstance(obj, property):
            obj = obj.fget
        elif isinstance(obj, (types.MethodType, staticmethod, classmethod)):
            obj = obj.__func__
        module = getattr(obj, "__module__", None)
        name = module if isinstance(module, str) else type(obj).__module__
    return name == package or name.startswith(package + ".")
