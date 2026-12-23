#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Copy Streamlit's demo, `streamlit hello`, into Blitnoï, for `blitnoi hello`.

Usage:
    scripts/sync-streamlit-hello.py

The files of `streamlit/hello/` are read from the official wheel pinned in
frontend/SOURCE, checked against its digest, and written to
`python/blitnoi/hello/`, importing Blitnoï: `import streamlit as st` becomes
`import blitnoi as st`. The demo names Blitnoï, which runs it, where it names
Streamlit (docs/specs/extensions_policy.md, P-4), and its welcome page links
to the documentation of Streamlit's API, not to Streamlit's site and forum.
The mapping demo, which needs pydeck, a requirement of Streamlit that Blitnoï
does not have, says so when it is not installed. Each file keeps Streamlit's
license header, with a line that says it was changed, as the Apache License
2.0 asks. Each baseline upgrade runs the script again.
"""

import importlib.util
import io
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "python" / "blitnoi" / "hello"
PREFIX = "streamlit/hello/"
CHANGED = (
    "# Changed by Blitnoï (scripts/sync-streamlit-hello.py): it imports and names "
    "Blitnoï.\n"
)

# The welcome page's introduction and links.
WELCOME_INTRO = """\
    Streamlit is an open-source app framework built specifically for
    machine learning and data science projects.
"""
BLITNOI_INTRO = """\
    Blitnoï runs apps written with Streamlit's Python API, on an engine of
    its own.
"""
WELCOME_LINKS = """\
    - Check out [streamlit.io](https://streamlit.io)
    - Jump into our [documentation](https://docs.streamlit.io)
    - Ask a question in our [community
      forums](https://discuss.streamlit.io)
"""
BLITNOI_LINKS = """\
    - Jump into the [documentation](https://docs.streamlit.io) of
      Streamlit's API, which Blitnoï's apps are written with
"""

spec = importlib.util.spec_from_file_location(
    "pin_streamlit", ROOT / "scripts" / "pin-streamlit.py"
)
assert spec is not None
assert spec.loader is not None
pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin)

PYDECK = """
try:
    import pydeck as pdk
except ImportError:  # Streamlit requires pydeck; Blitnoï does not.
    pdk = None
"""
PYDECK_MISSING = """def mapping_demo() -> None:
    if pdk is None:
        st.info("Install pydeck to see this demo: `pip install pydeck`.")
        return

"""


def adapt(name: str, text: str) -> str:
    text = text.replace("import streamlit as st\n", "import blitnoi as st\n")
    text = text.replace("from streamlit.hello.", "from blitnoi.hello.")
    if name == "hello.py":
        for old, new in (
            (WELCOME_INTRO, BLITNOI_INTRO),
            (WELCOME_LINKS, BLITNOI_LINKS),
        ):
            if old not in text:
                raise SystemExit(f"hello.py no longer has {old!r}: re-port it")
            text = text.replace(old, new, 1)
    # The framework that runs the demo, after the license header, which keeps
    # the name of Streamlit Inc.
    body = 0
    if text.startswith("# Copyright"):
        body = text.find("\n\n") + 1 or len(text)
    text = text[:body] + re.sub(
        r"\bStreamlit\b(?!'s (?:Python )?API)", "Blitnoï", text[body:]
    )
    if name == "mapping_demo.py":
        for old, new in (
            ("import pydeck as pdk\n", PYDECK),
            ("def mapping_demo() -> None:\n", PYDECK_MISSING),
        ):
            if old not in text:
                raise SystemExit(f"mapping_demo.py no longer has {old!r}: re-port it")
            text = text.replace(old, new, 1)
    if "import streamlit" in text or "from streamlit" in text:
        raise SystemExit(f"{name} still imports Streamlit: re-port it")
    header_end = text.find("\n\n")
    if text.startswith("# Copyright") and header_end > 0:
        text = text[: header_end + 1] + "#\n" + CHANGED + text[header_end + 1 :]
    return text


def main() -> None:
    entries = pin.read_entries(pin.SOURCE)
    wheel = pin.download_verified(entries["WHEEL_URL"], entries["WHEEL_SHA256"])
    TARGET.mkdir(parents=True, exist_ok=True)
    for old in TARGET.glob("*.py"):
        old.unlink()
    written = 0
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        for member in archive.namelist():
            name = member.removeprefix(PREFIX)
            if not member.startswith(PREFIX) or "/" in name or not name.endswith(".py"):
                continue
            (TARGET / name).write_text(
                adapt(name, archive.read(member).decode()), encoding="utf-8"
            )
            written += 1
    print(f"wrote {written} files of Streamlit {entries['VERSION']}'s demo to {TARGET}")


if __name__ == "__main__":
    main()
