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
# `lib/tests/streamlit/web/skills_auto_update_test.py` for Blitnoï.
"""The global meta-skill brought up to date when an app starts, as Streamlit
1.68 does (#18019): Streamlit's `skills_auto_update_test.py`, with Blitnoï's
names. The home folder is a temporary one."""

from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from blitnoi import _config, _skills
from blitnoi.errors import StreamlitAPIException

_SKILL = _skills.SKILL
_OLD_SKILL_MD = f"---\nname: {_SKILL}\n---\n\nold router\n"
_OLD_DISCOVER = "print('old')\n"
_NEW_SKILL_MD = f"---\nname: {_SKILL}\n---\n\nnew router\n"
_NEW_DISCOVER = "print('new')\n"
_OLD_FILES = {"SKILL.md": _OLD_SKILL_MD, "scripts/discover.py": _OLD_DISCOVER}
_NEW_FILES = {"SKILL.md": _NEW_SKILL_MD, "scripts/discover.py": _NEW_DISCOVER}


def _digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _write_skill_folder(
    root: Path, skills_dir: str, files: dict[str, str], newline: str = "\n"
) -> Path:
    """A meta-skill copy under `root / skills_dir`; its folder."""
    copy = root / skills_dir / _SKILL
    for name, content in files.items():
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        (copy / name).write_bytes(content.replace("\n", newline).encode("utf-8"))
    return copy


def _files(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def bundled(tmp_path):
    """A fake meta-skill bundled, it and an old one listed as releases'."""
    skill = _write_skill_folder(tmp_path / "package" / "meta-skill", "", _NEW_FILES)
    (skill / "scripts" / "__pycache__").mkdir()
    (skill / "scripts" / "__pycache__" / "discover.cpython-312.pyc").write_text(
        "x", encoding="utf-8"
    )
    official = {
        "SKILL.md": frozenset({_digest(_OLD_SKILL_MD), _digest(_NEW_SKILL_MD)}),
        "scripts/discover.py": frozenset(
            {_digest(_OLD_DISCOVER), _digest(_NEW_DISCOVER)}
        ),
    }
    with (
        patch.object(_skills, "source_meta_skill", return_value=skill),
        patch.object(_skills, "_META_SKILL_DIGESTS", official),
    ):
        yield skill


@pytest.fixture
def home(tmp_path, monkeypatch):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("USERPROFILE", str(home_dir))  # Windows
    with patch.object(Path, "home", return_value=home_dir):
        yield home_dir


@pytest.fixture(autouse=True)
def _welcome_message_shown(monkeypatch):
    monkeypatch.setitem(_config._values, "logger.hideWelcomeMessage", False)


@pytest.mark.usefixtures("bundled")
def test_updates_official_copies_in_home_skills_dirs(home, capsys):
    """A release's copy in any agent's home skills folder is replaced,
    without the bytecode cache, keeping hidden files, and one line says
    where."""
    agents_copy = _write_skill_folder(home, ".agents/skills", _OLD_FILES)
    cursor_copy = _write_skill_folder(home, ".cursor/skills", _OLD_FILES)
    (cursor_copy / ".DS_Store").write_text("finder", encoding="utf-8")

    _skills.update_global_skills()

    assert _files(agents_copy) == _NEW_FILES
    assert _files(cursor_copy) == {**_NEW_FILES, ".DS_Store": "finder"}
    locations = f"{Path('~', '.agents', 'skills')}, {Path('~', '.cursor', 'skills')}"
    assert capsys.readouterr().out == (
        f"  Updated the global Blitnoï agent skills ({locations}).\n\n"
    )


@pytest.mark.usefixtures("bundled")
def test_hide_welcome_message_updates_copies_without_printing(
    home, capsys, monkeypatch
):
    copy = _write_skill_folder(home, ".claude/skills", _OLD_FILES)
    monkeypatch.setitem(_config._values, "logger.hideWelcomeMessage", True)

    _skills.update_global_skills()

    assert _files(copy) == _NEW_FILES
    assert capsys.readouterr().out == ""


@pytest.mark.usefixtures("bundled")
def test_updates_official_copy_with_crlf_line_endings(home):
    copy = _write_skill_folder(home, ".claude/skills", _OLD_FILES, newline="\r\n")

    _skills.update_global_skills()

    assert _files(copy) == _NEW_FILES


@pytest.mark.usefixtures("bundled")
def test_adds_bundled_files_missing_from_an_official_copy(home):
    copy = _write_skill_folder(home, ".claude/skills", {"SKILL.md": _OLD_SKILL_MD})

    _skills.update_global_skills()

    assert _files(copy) == _NEW_FILES


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(
            {**_OLD_FILES, "SKILL.md": "edited or newer router\n"},
            id="unknown-skill-md",
        ),
        pytest.param({"scripts/discover.py": _OLD_DISCOVER}, id="no-skill-md"),
        pytest.param(
            {**_OLD_FILES, "scripts/discover.py": "print('edited')\n"},
            id="unknown-script",
        ),
        pytest.param(
            {**_OLD_FILES, "references/theme.md": "# Theme\n"}, id="extra-file"
        ),
    ],
)
@pytest.mark.usefixtures("bundled")
def test_leaves_unofficial_copies_untouched(home, capsys, files):
    """Edited copies, copies of a later release, and others' skills are
    never overwritten."""
    copy = _write_skill_folder(home, ".claude/skills", files)

    _skills.update_global_skills()

    assert _files(copy) == files
    assert capsys.readouterr().out == ""


@pytest.mark.usefixtures("bundled")
def test_up_to_date_copy_is_not_rewritten(home, capsys):
    copy = _write_skill_folder(home, ".agents/skills", _NEW_FILES, newline="\r\n")

    _skills.update_global_skills()

    assert (copy / "SKILL.md").read_bytes() == _NEW_SKILL_MD.replace(
        "\n", "\r\n"
    ).encode("utf-8")
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("linked", ["skill-folder", "scripts-folder", "skill-md"])
@pytest.mark.usefixtures("bundled")
def test_symlinked_copies_are_not_written_through(home, tmp_path, linked):
    """A copy that is, or holds, a link is left alone: the update never
    writes through a link into files something else manages."""
    elsewhere = _write_skill_folder(tmp_path / "elsewhere", "skills", _OLD_FILES)
    if linked == "skill-folder":
        link = home / ".claude" / "skills" / _SKILL
        link.parent.mkdir(parents=True)
        link.symlink_to(elsewhere, target_is_directory=True)
    elif linked == "scripts-folder":
        copy = _write_skill_folder(home, ".claude/skills", {"SKILL.md": _OLD_SKILL_MD})
        (copy / "scripts").symlink_to(elsewhere / "scripts", target_is_directory=True)
    else:
        copy = _write_skill_folder(
            home, ".claude/skills", {"scripts/discover.py": _OLD_DISCOVER}
        )
        (copy / "SKILL.md").symlink_to(elsewhere / "SKILL.md")

    _skills.update_global_skills()

    assert _files(elsewhere) == _OLD_FILES
    skill_file = home / ".claude" / "skills" / _SKILL / "SKILL.md"
    assert skill_file.read_text(encoding="utf-8") == _OLD_SKILL_MD


@pytest.mark.parametrize("junction", ["skill-folder", "scripts-folder"])
@pytest.mark.usefixtures("bundled")
def test_junctioned_copies_are_not_written_through(home, junction):
    """A Windows junction counts as a link."""
    copy = _write_skill_folder(home, ".claude/skills", _OLD_FILES)
    linked = copy if junction == "skill-folder" else copy / "scripts"
    real_lstat = Path.lstat

    def lstat(path):
        info = real_lstat(path)
        if path != linked:
            return info
        # IO_REPARSE_TAG_MOUNT_POINT, as Windows reports a junction.
        return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=0xA0000003)

    with patch.object(Path, "lstat", autospec=True, side_effect=lstat):
        _skills.update_global_skills()

    assert _files(copy) == _OLD_FILES


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="Needs folder permissions that apply to the current user",
)
@pytest.mark.usefixtures("bundled")
def test_copy_with_an_unlistable_folder_is_left_untouched(home):
    files = {**_OLD_FILES, "scripts/discover.py": "print('edited')\n"}
    copy = _write_skill_folder(home, ".claude/skills", files)
    scripts = copy / "scripts"
    scripts.chmod(0o300)
    try:
        _skills.update_global_skills()
    finally:
        scripts.chmod(0o755)

    assert _files(copy) == files


@pytest.mark.usefixtures("bundled")
def test_copy_with_an_oversized_file_is_left_untouched(home):
    oversized = "#" * (_skills._MAX_META_SKILL_FILE_BYTES + 1) + "\n"
    files = {**_OLD_FILES, "scripts/discover.py": oversized}
    copy = _write_skill_folder(home, ".claude/skills", files)
    official = _skills._META_SKILL_DIGESTS["scripts/discover.py"] | {_digest(oversized)}

    with patch.dict(_skills._META_SKILL_DIGESTS, {"scripts/discover.py": official}):
        _skills.update_global_skills()

    assert _files(copy) == files


@pytest.mark.usefixtures("bundled")
def test_failed_write_keeps_old_skill_md_until_the_next_start(home, capsys):
    """A failed SKILL.md write keeps the old one and no temporary file,
    does not stop other copies, and the next start finishes it."""
    agents_copy = _write_skill_folder(home, ".agents/skills", _OLD_FILES)
    claude_copy = _write_skill_folder(home, ".claude/skills", _OLD_FILES)
    real_replace = os.replace

    def replace(source, destination):
        if Path(destination) == claude_copy / "SKILL.md":
            raise PermissionError(errno.EACCES, "Permission denied")
        real_replace(source, destination)

    with patch.object(_skills.os, "replace", side_effect=replace):
        _skills.update_global_skills()

    assert _files(agents_copy) == _NEW_FILES
    assert _files(claude_copy) == {**_NEW_FILES, "SKILL.md": _OLD_SKILL_MD}
    assert str(Path("~", ".claude", "skills")) not in capsys.readouterr().out

    _skills.update_global_skills()

    assert _files(claude_copy) == _NEW_FILES


def test_unlisted_bundled_files_are_never_written(bundled, home, capsys):
    """A bundled meta-skill with a file no release lists, as in a checkout,
    updates no copy: no later release could update the result."""
    (bundled / "SKILL.md").write_text("work in progress\n", encoding="utf-8")
    copy = _write_skill_folder(home, ".claude/skills", _OLD_FILES)

    _skills.update_global_skills()

    assert _files(copy) == _OLD_FILES
    assert capsys.readouterr().out == ""


@pytest.mark.skipif(os.name == "nt", reason="Windows only keeps a read-only flag")
def test_replaced_files_keep_their_mode_and_new_files_stay_writable(tmp_path):
    source = tmp_path / "source.md"
    source.write_text("new", encoding="utf-8")
    source.chmod(0o444)
    existing = tmp_path / "copy" / "existing.md"
    existing.parent.mkdir()
    existing.write_text("old", encoding="utf-8")
    existing.chmod(0o640)
    added = tmp_path / "copy" / "scripts" / "added.md"

    _skills._replace_file(source, existing)
    _skills._replace_file(source, added)

    assert existing.read_text(encoding="utf-8") == "new"
    assert stat.S_IMODE(existing.stat().st_mode) == 0o640
    assert added.read_text(encoding="utf-8") == "new"
    assert stat.S_IMODE(added.stat().st_mode) == 0o644


@pytest.mark.usefixtures("bundled")
def test_missing_bundled_meta_skill_is_a_silent_no_op(home, tmp_path, capsys):
    copy = _write_skill_folder(home, ".claude/skills", _OLD_FILES)

    with patch.object(_skills, "source_meta_skill", return_value=tmp_path / "gone"):
        _skills.update_global_skills()

    assert _files(copy) == _OLD_FILES
    assert capsys.readouterr().out == ""


@pytest.mark.usefixtures("bundled")
def test_unresolvable_home_directory_is_a_silent_no_op(capsys):
    with patch.object(Path, "home", side_effect=RuntimeError("no home")):
        _skills.update_global_skills()

    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "relative_path",
    [
        relative.as_posix()
        for relative in _skills._skill_files(_skills.source_meta_skill())
    ],
)
def test_shipped_meta_skill_files_are_listed_as_official(relative_path):
    """Every file of the meta-skill shipped is listed as a release's, so
    that the next release can update copies installed from this one."""
    digest = _skills._meta_skill_digest(_skills.source_meta_skill() / relative_path)

    assert digest in _skills._META_SKILL_DIGESTS.get(relative_path, frozenset()), (
        f"Add {digest!r} for {relative_path!r} to _META_SKILL_DIGESTS in "
        "python/blitnoi/_skills.py, and keep the digests already there."
    )


@pytest.mark.parametrize(
    "skill_file",
    [_skills.source_meta_skill() / "SKILL.md", _skills.source_skill() / "SKILL.md"],
    ids=["meta-skill", "bundled-skill"],
)
def test_shipped_skills_declare_license_and_author(skill_file):
    _, frontmatter, _ = skill_file.read_text(encoding="utf-8").split("---\n", 2)

    assert re.search(r"^license: Apache-2\.0$", frontmatter, flags=re.MULTILINE)
    assert re.search(
        r"^metadata:\n  author: streamlit$", frontmatter, flags=re.MULTILINE
    )


# Where an app starts: Streamlit's bootstrap tests of the update.


def test_the_update_runs_in_a_thread(monkeypatch):
    started = []

    class _Thread:
        def __init__(self, *, target, name, daemon):
            started.append((name, daemon))
            self.target = target

        def start(self):
            self.target()

    ran = []
    monkeypatch.setattr(_skills.threading, "Thread", _Thread)
    monkeypatch.setattr(_skills, "update_global_skills", lambda: ran.append(1))

    _skills.update_global_skills_in_background(headless=False)

    assert started == [("GlobalSkillsUpdate", True)]
    assert ran == [1]


def test_a_headless_start_skips_the_update(monkeypatch):
    monkeypatch.setattr(
        _skills.threading,
        "Thread",
        lambda **kwargs: pytest.fail("no thread on a headless start"),
    )

    _skills.update_global_skills_in_background(headless=True)


def test_a_failing_update_never_reaches_the_app(monkeypatch, caplog):
    class _Thread:
        def __init__(self, *, target, name, daemon):
            self.target = target

        def start(self):
            self.target()

    def fail():
        raise RuntimeError("boom")

    monkeypatch.setattr(_skills.threading, "Thread", _Thread)
    monkeypatch.setattr(_skills, "update_global_skills", fail)

    with caplog.at_level("DEBUG", logger="blitnoi._skills"):
        _skills.update_global_skills_in_background(headless=False)

    assert "Could not update global Blitnoï skills" in caplog.text


def test_a_thread_that_cannot_start_never_reaches_the_app(monkeypatch, caplog):
    def no_thread(**kwargs):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(_skills.threading, "Thread", no_thread)

    with caplog.at_level("DEBUG", logger="blitnoi._skills"):
        _skills.update_global_skills_in_background(headless=False)

    assert "Could not start the global skills update" in caplog.text


# The console's recommendation, as Streamlit 1.69's (#18468).


@pytest.mark.parametrize(
    ("system", "headless", "hidden", "state", "expected"),
    [
        ("linux", False, False, "missing", True),
        ("darwin", True, False, "missing", True),
        ("win32", True, False, "missing", True),
        # Where deployed apps run.
        ("linux", True, False, "missing", False),
        ("freebsd14", True, False, "missing", False),
        ("emscripten", False, False, "missing", False),
        ("darwin", False, True, "missing", False),
        ("darwin", False, False, "complete", False),
        ("darwin", False, False, "unknown", False),
    ],
)
def test_the_console_recommends_the_skill(
    monkeypatch, system, headless, hidden, state, expected
):
    monkeypatch.setattr(_skills.sys, "platform", system)
    monkeypatch.setitem(_config._values, "server.headless", headless)
    monkeypatch.setitem(_config._where, "server.headless", _config._USER_DEFINED)
    monkeypatch.setitem(_config._values, "logger.hideWelcomeMessage", hidden)
    monkeypatch.setattr(_skills, "_completeness", lambda _dir: state)

    assert _skills.recommended_in_console() is expected


def test_the_startup_s_recommendation_names_the_command(monkeypatch, capsys):
    monkeypatch.setattr(_skills, "recommended_in_console", lambda: True)
    _skills.print_recommendation()
    assert "`blitnoi skills`" in capsys.readouterr().out

    monkeypatch.setattr(_skills, "recommended_in_console", lambda: False)
    _skills.print_recommendation()
    monkeypatch.setattr(_skills, "recommended_in_console", _unreadable)
    _skills.print_recommendation()
    assert not capsys.readouterr().out


def _unreadable() -> bool:
    raise OSError("unreadable")


@pytest.fixture
def first_error(monkeypatch):
    monkeypatch.setattr(_skills, "_error_recommendation_checked", False)


@pytest.mark.usefixtures("first_error")
def test_the_first_error_of_the_framework_recommends_the_skill_once(
    monkeypatch, caplog
):
    monkeypatch.setattr(_skills, "recommended_in_console", lambda: True)

    # Another error does not use the recommendation up.
    _skills.recommend_after(ZeroDivisionError("boom"))
    assert caplog.records == []
    _skills.recommend_after(StreamlitAPIException("boom"))
    _skills.recommend_after(StreamlitAPIException("boom again"))

    [record] = caplog.records
    assert "`blitnoi skills`" in record.getMessage()


@pytest.mark.usefixtures("first_error")
@pytest.mark.parametrize("check", [lambda: False, _unreadable])
def test_no_recommendation_after_an_error(monkeypatch, caplog, check):
    monkeypatch.setattr(_skills, "recommended_in_console", check)

    _skills.recommend_after(StreamlitAPIException("boom"))

    assert caplog.records == []
