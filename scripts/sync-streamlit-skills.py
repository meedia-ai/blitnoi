#!/usr/bin/env python3
# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Copy Streamlit's skills for AI agents into Blitnoï, adapted to it.

Usage:
    scripts/sync-streamlit-skills.py

Streamlit 1.64 ships a skill for agents, `developing-with-streamlit`, and a
meta-skill that finds the project's installed copy, which `streamlit skills`
installs. They are read from the official wheel pinned in frontend/SOURCE,
checked against its digest, and written to `python/blitnoi/_agents/` as
`developing-with-blitnoi`, which `blitnoi skills` installs. The API is
Streamlit's, so their guidance holds; what names the package or the command
is rewritten, since a script that imports `streamlit` does not run on Blitnoï:
`import streamlit as st` becomes `import blitnoi as st`, `streamlit run`
becomes `blitnoi run`, and so on. The links to Streamlit's documentation, the
`.streamlit/` folder, third-party packages and the components' toolchain
keep their names.

What Blitnoï adds is written here, not in Streamlit's text: a section of the
skill's SKILL.md, and `references/blitnoi.md`, which this script keeps. Each
baseline upgrade runs the script again, and its tests check that no
`import streamlit` is left.
"""

import importlib.util
import io
import re
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "python" / "blitnoi" / "_agents"
SKILL = "developing-with-blitnoi"
STREAMLIT_SKILL = "developing-with-streamlit"
# The files of Blitnoï's own in the skill, which a sync keeps.
OWN = {"skills/developing-with-blitnoi/references/blitnoi.md"}
TEXT = {".md", ".py", ".toml", ".txt"}

spec = importlib.util.spec_from_file_location(
    "pin_streamlit", ROOT / "scripts" / "pin-streamlit.py"
)
assert spec is not None
assert spec.loader is not None
pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin)


def _extra(match: re.Match[str]) -> str:
    return f"blitnoi[{match[1]}]" if match[1] else "blitnoi"


# What names the package, its modules and its command, in that order.
REWRITES = [
    # Streamlit's extras: Blitnoï's server needs no `performance` one, and has
    # no `snowflake` one, whose packages an app declares itself.
    (
        (
            r"prefer `streamlit\[performance\]` to install optional server-performance "
            r"dependencies\. Streamlit also provides"
        ),
        "declare `blitnoi`, whose server is native. It provides",
    ),
    (r"^- `streamlit\[(performance|snowflake)\]` — .*\n", ""),
    (r"\bstreamlit\[performance(?:,(\w+))?\]", _extra),
    (r"\bstreamlit\[(auth|charts|pdf|sql)\]", r"blitnoi[\1]"),
    # The project template's lint rules, which name the module.
    (r'^banned-from = \["streamlit"\]$', 'banned-from = ["blitnoi"]'),
    (r'^streamlit = "st"$', 'blitnoi = "st"'),
    (r'^"streamlit\.components\.v1\.', '"blitnoi.components.v1.'),
    (r"import `streamlit`", "import `blitnoi` or `streamlit`"),
    (
        r"(environment with|latest version of|Older|update the) `streamlit`",
        r"\1 `blitnoi`",
    ),
    (r"\bimport streamlit as st\b", "import blitnoi as st"),
    (r"'import streamlit\\\|from streamlit'", r"'import blitnoi\\|from blitnoi'"),
    (
        r"\bfrom streamlit\.(testing|typing|components|column_config|connections|delta_generator)\b",
        r"from blitnoi.\1",
    ),
    (r"`streamlit\.(testing|typing|components)\b", r"`blitnoi.\1"),
    (r"\(from `streamlit\.testing\.v1`\)", "(from `blitnoi.testing.v1`)"),
    (r'\["streamlit", "run"', '["blitnoi", "run"'),
    (r"\bstreamlit (run|docs|config show|cache clear|version|skills)\b", r"blitnoi \1"),
    (r"\b(uv add|uv pip install|pip install) streamlit\[pdf\]", r"\1 blitnoi[pdf]"),
    (r"\b(uv add|uv pip install|pip install) streamlit\b(?![\[_-])", r"\1 blitnoi"),
    (r'^(\s*#?\s*)"streamlit",$', r'\1"blitnoi",'),
    (r"\buvx --with streamlit\b", "uvx --with blitnoi"),
    (r"declare `streamlit` and", "declare `blitnoi` and"),
    (r'"streamlit\[(auth|pdf|charts|sql)\]"', r'"blitnoi[\1]"'),
    (r"with streamlit import", "with a `blitnoi` import"),
    (r"^- `streamlit`$", "- `blitnoi`"),
    (STREAMLIT_SKILL, SKILL),
    (r"`streamlit/\.agents/skills/", "`blitnoi/_agents/skills/"),
]

# The SKILL.md's front matter, and the section that comes after its title.
DESCRIPTION = (
    '"**[REQUIRED]** Use for ALL Streamlit and Blitnoï tasks: creating, editing, '
    "debugging, beautifying, styling, theming, or optimizing apps that run on "
    "Blitnoï (`import blitnoi as st`, `blitnoi run`), the Rust runtime for Streamlit "
    "apps; and Blitnoï's extensions (`bn.ext.*`, `blitnoi.*` options). Also required "
    "for building custom components (inline or packaged), using st.components.v2, "
    "or any HTML/JS/CSS component work. Triggers: blitnoi, bn.ext, streamlit, st., "
    "dashboard, app.py, beautify, style, CSS, color, background, theme, button, "
    "widget styling, custom component, st.components, packaged component, "
    'pyproject.toml, asset_dir, CCv2, HTML/JS component."'
)
SECTION = """\
## Blitnoï

This project runs on **Blitnoï**, which runs Streamlit apps on a Rust runtime.
Streamlit's API is Blitnoï's: everything below applies, with these rules.

- **Import Blitnoï**: `import blitnoi as st` (or `import blitnoi as bn`).
  Under `blitnoi run`, `import streamlit` gives Blitnoï too, so that the
  packages of components work, but new code names Blitnoï, and `bn.ext` is
  Blitnoï's only. Modules follow: `blitnoi.testing.v1`,
  `blitnoi.components.v1`, `blitnoi.typing`. `AppTest` does not alias: tests
  import `blitnoi.testing.v1`.
- **Run with `blitnoi run app.py`**, with Streamlit's flags and
  `.streamlit/config.toml`, unchanged.
- **Read the current API with `blitnoi docs st.<command>`**: Streamlit's
  docstring, then a "Blitnoï extensions" section for what Blitnoï adds to the
  command. `blitnoi docs bn.ext.<name>` documents an extension, and `blitnoi
  config show` lists every option, Blitnoï's `blitnoi.*` ones included.
- **Blitnoï's extensions** are keyword-only parameters of Streamlit's commands,
  names under `bn.ext`, and `blitnoi.*` options. Read
  [references/blitnoi.md](references/blitnoi.md) before writing code that waits
  on slow work, shares data between viewers, polls a service, signs viewers
  in, exports a page, or serves the app in production: an extension often does
  it in one line where Streamlit needs a workaround.
- **Commands Blitnoï has**: `run`, `hello`, `init`, `help`, `docs`,
  `config show`, `cache clear`, `version`, `skills`, and its own `export`,
  `pack`, `bundle` and `auth`. `streamlit test` and `activate` have no Blitnoï
  equivalent.

"""
NOTICE = """\
# Notice

This skill is Streamlit's `developing-with-streamlit` skill, from the
`streamlit` {version} wheel, adapted to Blitnoï by
`scripts/sync-streamlit-skills.py`: the names of the package, its modules
and its command are Blitnoï's, its SKILL.md has a section on Blitnoï, and
`references/blitnoi.md` is Blitnoï's own.

Streamlit's files are Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc.
(2022-2026), licensed under the Apache License, Version 2.0: see
http://www.apache.org/licenses/LICENSE-2.0.
"""


def adapt(text: str) -> str:
    for pattern, replacement in REWRITES:
        text = re.sub(pattern, replacement, text, flags=re.MULTILINE)
    return text


def adapt_skill_md(text: str) -> str:
    text = adapt(text)
    text, described = re.subn(
        r'^description: ".*"$',
        f"description: {DESCRIPTION}",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    if not described:
        raise SystemExit("SKILL.md has no quoted description to replace")
    title = "# Developing with Streamlit\n\n"
    if title not in text:
        raise SystemExit("SKILL.md has no title to put the Blitnoï section after")
    return text.replace(
        title, f"# Developing with Streamlit on Blitnoï\n\n{SECTION}", 1
    )


def adapt_meta_skill_md(text: str) -> str:
    """The meta-skill finds Blitnoï's copy of the skill."""
    replacements = [
        (
            "working on Streamlit apps (st., streamlit_app.py,",
            (
                "working on Streamlit apps that run on Blitnoï (blitnoi, bn.ext, st., "
                "streamlit_app.py,"
            ),
        ),
        ("# Developing with Streamlit\n", "# Developing with Streamlit on Blitnoï\n"),
        (
            "Streamlit (>=1.57) ships detailed reference documentation for building Streamlit apps inside its pip package.",
            "Blitnoï ships detailed reference documentation for building Streamlit apps on Blitnoï inside its package: Streamlit's, adapted, and Blitnoï's own.",
        ),
        (
            "where it would import Streamlit from",
            "where it would import Blitnoï from",
        ),
        ("It never imports Streamlit", "It never imports Blitnoï"),
        (
            "These docs match the user's installed Streamlit.",
            "These docs match the project's installed Blitnoï.",
        ),
        (
            "It is `streamlit/.agents/skills/developing-with-streamlit/SKILL.md` inside",
            "It is `blitnoi/_agents/skills/developing-with-streamlit/SKILL.md` inside",
        ),
        (
            "site-packages/streamlit/.agents/skills/",
            "site-packages/blitnoi/_agents/skills/",
        ),
        (
            "only when bundled docs are unavailable",
            "only when Blitnoï's bundled docs are unavailable",
        ),
        (
            "or an app pinned below Streamlit 1.57",
            "or an environment without Blitnoï",
        ),
    ]
    for old, new in replacements:
        if old not in text:
            raise SystemExit(f"the meta-skill no longer has {old!r}: re-port it")
        text = text.replace(old, new)
    return adapt(text)


def adapt_discover(text: str) -> str:
    """The meta-skill's script finds Blitnoï, and its skill, in the
    project's interpreter: the package it locates is `blitnoi`, its skills
    are in `_agents/skills`, and its messages name Blitnoï. The online
    documentation stays Streamlit's."""
    replacements = [
        ('find_spec("streamlit")', 'find_spec("blitnoi")'),
        ('version("streamlit")', 'version("blitnoi")'),
        ('(".agents", "skills",', '("_agents", "skills",'),
        ('package_dir / ".agents" / "skills"', 'package_dir / "_agents" / "skills"'),
        ('"site-packages" / "streamlit"', '"site-packages" / "blitnoi"'),
        ('"lib/*/site-packages/streamlit"', '"lib/*/site-packages/blitnoi"'),
        ("'name = \"streamlit\"'", "'name = \"blitnoi\"'"),
        ('requirement == "streamlit"', 'requirement == "blitnoi"'),
        (
            'f\'"streamlit>={_FIRST_VERSION_WITH_SKILLS}"\' if upgrade else "streamlit"',
            '"blitnoi"',
        ),
        (
            "`streamlit/.agents/skills/developing-with-streamlit/SKILL.md`",
            "`blitnoi/_agents/skills/developing-with-streamlit/SKILL.md`",
        ),
        ("`streamlit skills --global`", "`blitnoi skills --global`"),
        ('"streamlit`; for an existing repo', '"blitnoi`; for an existing repo'),
    ]
    for old, new in replacements:
        if old not in text:
            raise SystemExit(
                f"discover.py no longer has {old!r}: re-port the meta-skill"
            )
        text = text.replace(old, new)
    # Prose: the package the script looks for is Blitnoï's. The copyright,
    # the online documentation and Streamlit's own releases keep the name.
    text = re.sub(r"\bStreamlit\b(?! (?:Inc|documentation|releases))", "Blitnoï", text)
    text = re.sub(r"(?<![\w./-])\.agents/skills/", "_agents/skills/", text)
    text = re.sub(r"`streamlit(\.py)?`", r"`blitnoi\1`", text)
    text = re.sub(
        r"\b(pip install|conda install -c conda-forge|pipenv install|poetry add|pdm add|uv add) streamlit\b",
        r"\1 blitnoi",
        text,
    )
    return adapt(text)


def main() -> None:
    entries = pin.read_entries(pin.SOURCE)
    wheel = pin.download_verified(entries["WHEEL_URL"], entries["WHEEL_SHA256"])
    # Everything is adapted before the folder is emptied: a text to re-port
    # leaves it as it was.
    files = {}
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        for member in archive.namelist():
            if not member.startswith("streamlit/.agents/") or member.endswith("/"):
                continue
            relative = member.removeprefix("streamlit/.agents/").replace(
                STREAMLIT_SKILL, SKILL
            )
            data = archive.read(member)
            path = Path(relative)
            if path.suffix in TEXT or path.name == ".gitignore":
                text = data.decode()
                if path.name == "SKILL.md" and path.parts[0] == "skills":
                    text = adapt_skill_md(text)
                elif path.name == "SKILL.md":
                    text = adapt_meta_skill_md(text)
                elif path.name == "discover.py":
                    text = adapt_discover(text)
                else:
                    text = adapt(text)
                data = text.encode()
            files[relative] = data
    written = len(files)
    for name in OWN:
        if (TARGET / name).exists():
            files[name] = (TARGET / name).read_bytes()
    shutil.rmtree(TARGET, ignore_errors=True)
    for name, data in files.items():
        (TARGET / name).parent.mkdir(parents=True, exist_ok=True)
        (TARGET / name).write_bytes(data)
    version = entries["VERSION"]
    for folder in ("skills", "meta-skill"):
        (TARGET / folder / SKILL / "NOTICE.md").write_text(
            NOTICE.format(version=version), encoding="utf-8"
        )
    print(f"wrote {written} files of Streamlit {version}'s skills to {TARGET}")


if __name__ == "__main__":
    main()
