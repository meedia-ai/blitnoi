# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The commands for AI agents and for reading the API, as Streamlit's CLI has
them: `blitnoi docs`, `blitnoi config show` and `blitnoi skills`, and the skill
`scripts/sync-streamlit-skills.py` adapts from Streamlit's."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from blitnoi import _cli_docs, _config, _skills, cli

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "python" / "blitnoi" / "_agents"
SKILL = AGENTS / "skills" / "developing-with-blitnoi"
META = AGENTS / "meta-skill" / "developing-with-blitnoi"


@pytest.fixture(autouse=True)
def config():
    yield
    _config._reset()


def blitnoi(*args: str, cwd: Path | None = None, env: dict | None = None):
    return subprocess.run(
        [sys.executable, "-m", "blitnoi", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        env={**os.environ, **(env or {})},
        check=False,
    )


# `blitnoi docs`.


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("st.number_input", "st.number_input"),
        ("number_input", "st.number_input"),
        ("streamlit.number_input", "st.number_input"),
        ("blitnoi.number_input", "st.number_input"),
        ("st.column_config.NumberColumn", "st.column_config.NumberColumn"),
        ("bn.ext.end", "bn.ext.end"),
        ("bn.ext.sessions.on_start", "bn.ext.sessions.on_start"),
    ],
)
def test_docs_resolves_a_command(name, shown):
    resolved = _cli_docs.resolve(name)

    assert resolved is not None
    assert resolved[0] == shown


@pytest.mark.parametrize("name", ["", "st.", "nope", "st._private", "st.text.nope"])
def test_docs_refuses_what_is_not_public(name):
    assert _cli_docs.resolve(name) is None


def test_docs_prints_the_docstring_with_blitnoi_s_extensions():
    text = _cli_docs.format_docs(*_cli_docs.resolve("st.column_config.TextColumn"))

    assert text.startswith("st.column_config.TextColumn(label")
    assert "Configure a text column" in text
    assert "Blitnoï extensions\n-----------------\ntooltip_field" in text


def test_docs_prints_streamlit_s_docstring_as_streamlit_does():
    pytest.importorskip("streamlit")  # the reference

    ours = blitnoi("docs", "st.text").stdout
    theirs = subprocess.run(
        [sys.executable, "-m", "streamlit", "docs", "st.text"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    # The docstring, after the signature, whose annotations differ.
    assert ours.split("\n", 1)[1] == theirs.split("\n", 1)[1]


def test_docs_of_an_unknown_command_fails():
    result = blitnoi("docs", "nope")

    assert result.returncode == 2
    assert "No public Streamlit command found matching 'nope'" in result.stderr


# `blitnoi config show`.

# The one value that differs: a random secret, each process its own.
COMPUTED = {"# cookieSecret ="}


def test_config_show_lists_streamlit_s_options_as_streamlit_does():
    pytest.importorskip("streamlit")
    theirs = subprocess.run(
        [sys.executable, "-m", "streamlit", "config", "show"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.splitlines()
    ours = _cli_docs.show_config(color=False).splitlines()

    differing = [
        (mine, reference)
        for mine, reference in zip(ours, theirs, strict=False)
        if mine != reference
    ]
    # What Streamlit computes, then the one default shown that is Blitnoï's
    # own (docs/compatibility.md).
    assert [mine.split('"')[0].rstrip() for mine, _ in differing] == [
        *sorted(COMPUTED),
        "# enableWebsocketCompression = true",
    ]
    # Then Blitnoï's options, section by section.
    rest = "\n".join(ours[len(theirs) :])
    assert "[blitnoi.layout]" in rest
    assert '# density = "comfortable"' in rest


def test_config_show_marks_what_was_set():
    result = blitnoi("config", "show", "--server.port", "9123")

    assert result.returncode == 0
    lines = result.stdout.splitlines()
    index = lines.index("port = 9123")
    assert lines[index - 1].startswith("# The value below was set in")


# `blitnoi skills`.


@pytest.fixture
def project(tmp_path, monkeypatch):
    # The project lives in the home folder, where the search for the project's
    # root stops: an `.agents` or `.claude` above the temporary folder, as a
    # sandbox may leave in /tmp, is not the project's.
    home = tmp_path / "home"
    root = home / "project"
    (root / ".git").mkdir(parents=True)
    (root / "src").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows
    monkeypatch.chdir(root / "src")
    monkeypatch.setattr(_skills, "claude_code_present", lambda: True)
    return root


def test_skills_link_the_project_to_this_installation(project, capsys):
    assert _skills.install(yes=True) == 0

    for folder in (".agents", ".claude"):
        link = project / folder / "skills" / "developing-with-blitnoi"
        assert link.is_symlink()
        # Relative, unless from another drive on Windows: no path leads there.
        assert not link.readlink().is_absolute() or link.drive != SKILL.resolve().drive
        assert link.resolve() == SKILL.resolve()
    assert _skills.install(yes=True) == 0
    assert capsys.readouterr().out.count("Up to date:") == 2


def test_skills_leave_what_is_not_blitnoi_s(project, capsys):
    mine = project / ".agents" / "skills" / "developing-with-blitnoi"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("my own", encoding="utf-8")

    assert _skills.install(yes=True) == 0

    assert (mine / "SKILL.md").read_text(encoding="utf-8") == "my own"
    out = capsys.readouterr().out
    assert "Skipped: " in out
    folder = Path(".agents", "skills", "developing-with-blitnoi")
    assert f"{folder} (a folder that is not Blitnoï's)" in out


def test_skills_copy_where_links_cannot_be_made(project, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("no links here")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "symlink_to", refuse)
        assert _skills.install(yes=True) == 0

    copy = project / ".agents" / "skills" / "developing-with-blitnoi"
    assert not copy.is_symlink()
    assert (copy / "SKILL.md").read_text(encoding="utf-8") == (
        SKILL / "SKILL.md"
    ).read_text(encoding="utf-8")
    # A copy of Blitnoï's is Blitnoï's: the next install replaces it.
    assert Path.cwd() == project / "src"
    assert _skills.install(yes=True) == 0
    assert copy.is_symlink()


def test_skills_global_copies_the_meta_skill_home(project):
    assert _skills.install(global_mode=True, yes=True) == 0

    home = Path(os.environ["HOME"])
    for folder in (".agents", ".claude"):
        copy = home / folder / "skills" / "developing-with-blitnoi"
        assert (copy / "scripts" / "discover.py").is_file()
        assert "discover.py" in (copy / "SKILL.md").read_text(encoding="utf-8")


def test_skills_ask_before_installing(project, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)

    assert _skills.install() == 1

    assert "pass --yes" in capsys.readouterr().err
    assert not (project / ".agents").exists()


def test_skills_is_a_command(project, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["blitnoi", "skills", "-y"])

    with pytest.raises(SystemExit) as exit_info:
        cli.main()

    assert exit_info.value.code == 0
    assert (project / ".agents" / "skills" / "developing-with-blitnoi").is_symlink()


# The page's offer to install the skill (Streamlit 1.66's skills nudge).


@pytest.fixture
def offered(project, monkeypatch):
    """A developer's machine, as Streamlit's e2e tests make it: not
    headless, an agent at home, an app in the project, no skill."""
    _config.load(None, {"server.headless": False})
    (Path(os.environ["HOME"]) / ".claude").mkdir()
    app = project / "src" / "app.py"
    app.write_text("import streamlit as st\n", encoding="utf-8")
    _skills._skill_found.cache_clear()
    yield str(app)
    _skills._skill_found.cache_clear()


def test_the_page_offers_the_skill_to_a_developer_with_an_agent(offered):
    assert _skills.nudge_suppression_reason(offered) == ""


def test_the_page_never_offers_the_skill_on_a_headless_server(offered):
    _config.load(None, {"server.headless": True})

    assert _skills.nudge_suppression_reason(offered) == "headless"
    with pytest.raises(_skills.InstallError) as refused:
        _skills.install_from_page(offered, "loopback")
    assert refused.value.reason == "refused:headless"


def test_the_page_never_offers_the_skill_with_the_welcome_message_hidden(offered):
    _config.load(None, {"server.headless": False, "logger.hideWelcomeMessage": True})

    assert _skills.nudge_suppression_reason(offered) == "welcome_hidden"


def test_the_page_never_offers_the_skill_without_an_agent(offered, monkeypatch):
    monkeypatch.setattr(_skills, "claude_code_present", lambda: False)
    (Path(os.environ["HOME"]) / ".claude").rmdir()

    assert _skills.nudge_suppression_reason(offered) == "no_agent"
    with pytest.raises(_skills.InstallError) as refused:
        _skills.install_from_page(offered, "loopback")
    assert refused.value.reason == "refused:no_agent"


def test_the_page_never_offers_the_demo_the_skill(offered):
    from blitnoi import _cli_init

    assert _skills.nudge_suppression_reason(str(_cli_init.hello_script())) == "hello"


def test_the_page_installs_the_skill_into_the_app_s_project(offered, project):
    assert _skills.answer_install(offered, "loopback") == (
        "Installed to .agents/skills, .claude/skills.",
        "",
        "",
    )

    for folder in (".agents", ".claude"):
        link = project / folder / "skills" / "developing-with-blitnoi"
        assert link.resolve() == SKILL.resolve()
    assert _skills.nudge_suppression_reason(offered) == "installed"
    # Asked again, after a lost connection: the skill is there.
    assert _skills.install_from_page(offered, "loopback") == (
        "Skills are already up to date."
    )


def test_a_partial_install_is_offered_again(offered, project):
    assert _skills.install_from_page(offered, "loopback")
    (project / ".claude" / "skills" / "developing-with-blitnoi").unlink()

    assert _skills.nudge_suppression_reason(offered) == ""


def test_the_page_installs_for_a_browser_on_the_server_s_machine_alone(
    offered, project
):
    for locality in ("private", "other", "unknown"):
        detail, error, reason = _skills.answer_install(offered, locality)
        assert (detail, reason) == ("", "refused:non_loopback")
        assert error == "Skills install is not available in this environment."
        assert _skills.answer_dismiss(locality) == (
            "Skills nudge is not available in this environment."
        )
    assert not (project / ".agents").exists()
    assert not (Path(os.environ["HOME"]) / ".streamlit").exists()


def test_what_is_not_blitnoi_s_withholds_the_offer_and_fails_the_install(
    offered, project
):
    for folder in (".agents", ".claude"):
        (project / folder / "skills" / "developing-with-blitnoi").mkdir(parents=True)

    assert _skills.nudge_suppression_reason(offered) == "conflict"
    detail, error, reason = _skills.answer_install(offered, "loopback")
    assert (detail, reason) == ("", "conflict")
    # The page shows it as it is: no path of the server.
    assert error == (
        ".agents/skills/developing-with-blitnoi, "
        ".claude/skills/developing-with-blitnoi already exist. "
        "Remove them and try again."
    )


def test_don_t_show_again_writes_streamlit_s_marker(offered):
    assert _skills.answer_dismiss("loopback") == ""

    marker = Path(os.environ["HOME"]) / ".streamlit" / ".skills_nudge_dismissed"
    assert marker.is_file()
    assert _skills.nudge_suppression_reason(offered) == "dismissed"


# The skill, as the sync script writes it.


def test_the_skill_imports_blitnoi_never_streamlit():
    for path in AGENTS.rglob("*"):
        if path.suffix not in {".md", ".py", ".toml"}:
            continue
        text = path.read_text(encoding="utf-8")
        assert not re.search(
            r"^\s*(import streamlit|from streamlit\.)", text, re.MULTILINE
        ), path
        assert "streamlit run " not in text, path


def test_the_skill_has_blitnoi_s_section_and_reference():
    skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")

    assert skill.startswith("---\nname: developing-with-blitnoi\n")
    assert "## Blitnoï\n" in skill
    assert "[references/blitnoi.md](references/blitnoi.md)" in skill
    for folder in (SKILL, META):
        assert "adapted to Blitnoï by" in (folder / "NOTICE.md").read_text(
            encoding="utf-8"
        )


def test_every_extension_the_reference_names_exists():
    reference = (SKILL / "references" / "blitnoi.md").read_text(encoding="utf-8")
    names = set(re.findall(r"\bbn\.ext\.[a-z_0-9]+(?:\.[a-z_0-9]+)?", reference))

    # Values a run reads, which the module computes: documented in its
    # docstring, not on their own.
    names -= {f"bn.ext.sessions.{name}" for name in ("expired", "resumed", "ending")}
    assert len(names) > 10
    for name in sorted(names):
        assert _cli_docs.resolve(name) is not None, name


def test_the_meta_skill_finds_this_installation():
    result = subprocess.run(
        [
            sys.executable,
            str(META / "scripts" / "discover.py"),
            "--project-dir",
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).resolve() == (SKILL / "SKILL.md").resolve()


def test_llms_txt_links_to_files_that_exist():
    text = (ROOT / "llms.txt").read_text(encoding="utf-8")
    links = re.findall(r"\]\(([^)]+)\)", text)

    assert text.startswith("# Blitnoï\n\n> ")
    assert links
    for link in links:
        assert (ROOT / link).is_file(), link


@pytest.mark.parametrize(
    "value",
    [
        'a\tb\x00\n"\\\u2028é',
        1.5,
        True,
        3,
        [],
        ["/one/secrets.toml", "/two/secrets.toml"],
        [1, [2, "x"], {"a": 1, "b c": "d"}],
    ],
)
def test_config_show_writes_values_as_streamlit_s_toml_writer(value):
    """Streamlit 1.66 (#17342) writes `config show`'s values with a writer of
    its own: arrays one item per line, tables inline, strings on one line."""
    toml_writer = pytest.importorskip("streamlit.toml_writer")

    theirs = toml_writer.dumps({"key": value}).removeprefix("key = ").rstrip("\n")
    assert _cli_docs._toml_value(value) == theirs
