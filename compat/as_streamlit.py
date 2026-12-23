# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Runs `blitnoi run` with `streamlit` imported as Blitnoï: `import streamlit`
and `import streamlit.<module>` give Blitnoï's modules of the same names, so
that apps run unchanged, from the same files as with Streamlit, including
code they import in strings.

`blitnoi run` does the same by itself (`blitnoi.runner.streamlitAlias`, on by
default); this script installs the alias whatever the option says, so that
the comparisons do not depend on the configuration of the app they run.

Usage: python compat/as_streamlit.py run app.py [flags]
"""

from blitnoi import _streamlit_alias

_streamlit_alias.install()

from blitnoi.cli import main  # noqa: E402

main()
