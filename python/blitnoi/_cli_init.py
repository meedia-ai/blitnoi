# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`blitnoi init` and `blitnoi hello`, as `streamlit init` and `streamlit
hello`: a new project, and Streamlit's demo, which Blitnoï carries in
`blitnoi/hello/` (scripts/sync-streamlit-hello.py).
"""

from __future__ import annotations

import sys
from pathlib import Path

APP = "streamlit_app.py"
APP_SOURCE = """\
import blitnoi as st

st.title("🎈 My new app")
st.write(
    "Let's start building! For help and inspiration, head over to "
    "[docs.streamlit.io](https://docs.streamlit.io/)."
)
"""


def hello_script() -> Path:
    """The entry point of Streamlit's demo, as Blitnoï carries it."""
    return Path(__file__).resolve().parent / "hello" / APP


def _writable(text: str) -> str:
    """`text` as the output can write it: a character its encoding lacks
    becomes "?". A redirected output on Windows takes the ANSI code page,
    which has no emoji, and the message would end the command."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    return text.encode(encoding, "replace").decode(encoding)


def init(directory: str | None) -> Path | None:
    """Writes a new project in `directory`, the current folder by default:
    `requirements.txt` and `streamlit_app.py`, as `streamlit init` does.
    Returns the app to run when the user asks to, else None."""
    project = Path(directory) if directory else Path.cwd()
    try:
        project.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        print(f"Error: Failed to create directory: {error}", file=sys.stderr)
        raise SystemExit(1) from error
    shown = directory or "."
    taken = [name for name in ("requirements.txt", APP) if (project / name).exists()]
    if taken:
        # A project is already there: nothing of it is replaced.
        print(
            f"Error: {' and '.join(taken)} already exist{'s' if len(taken) == 1 else ''} "
            f"in {shown}; nothing written. Name an empty folder.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    (project / "requirements.txt").write_text("blitnoi\n", encoding="utf-8")
    (project / APP).write_text(APP_SOURCE, encoding="utf-8")
    print(_writable(f"✨ Created new Blitnoï app in {shown}"))
    print(_writable(f"🚀 Run it with: blitnoi run {shown}/{APP}"))
    if not sys.stdin.isatty():
        return None
    answer = input(_writable("❓ Run the app now? [Y/n]: ")).strip().lower()
    if answer not in {"", "y", "yes"}:
        return None
    print("\nStarting Blitnoï...")
    return project / APP
