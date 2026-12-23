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
# `streamlit.web.skills` for Blitnoï.
"""`blitnoi skills`, as `streamlit skills`: installs the skill that teaches AI
agents to build apps on Blitnoï.

The skill, `developing-with-blitnoi`, is Streamlit's `developing-with-streamlit`
adapted to Blitnoï, with a reference of Blitnoï's extensions
(`scripts/sync-streamlit-skills.py` writes it into `blitnoi/_agents/`).

- **Project mode** (the default) links `.agents/skills/developing-with-blitnoi`
  to the skill of this installation, and `.claude/skills/` too when Claude
  Code is installed, so that the skill follows Blitnoï's upgrades; where links
  cannot be made, as on Windows without developer mode, it copies it.
- **Global mode** (`--global`) copies a meta-skill into `~/.agents/skills/`
  (and `~/.claude/skills/`), whose script finds each project's Blitnoï and
  sends the agent to its skill. An app that starts, unless headless, brings
  an unmodified copy an older Blitnoï installed up to date, as Streamlit
  1.68 does (`update_global_skills`).

A file, a folder or a link that is not Blitnoï's is never replaced: it is
reported, and left as it is.

The page offers the project mode too, as Streamlit 1.66's does: a card, and
a callout under an error of the framework, which install the skill in one
click when an app runs locally for a developer with an AI agent and without
the skill (`nudge_suppression_reason`, `install_from_page`). The console
recommends the skill too, as Streamlit 1.69's does, at startup and after the
first error of the framework (`recommended_in_console`): agents read it, and
start apps headless.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import hashlib
import logging
import os
import shutil
import stat
import sys
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)

SKILL = "developing-with-blitnoi"
_AGENTS = Path(__file__).resolve().parent / "_agents"
# What tells a copy of Blitnoï's skill, or of its meta-skill, from anything
# else a folder of that name could hold.
_MARK = "adapted to Blitnoï by"


def source_skill() -> Path:
    return _AGENTS / "skills" / SKILL


def source_meta_skill() -> Path:
    return _AGENTS / "meta-skill" / SKILL


def claude_code_present() -> bool:
    """Whether Claude Code is installed, which reads `.claude/skills/`."""
    return shutil.which("claude") is not None or (Path.home() / ".claude").is_dir()


def project_root(start: Path | None = None) -> Path:
    """Where the project's skills go: the nearest folder, below the home
    folder, that has `.agents` or `.claude`; else the repository's root; else
    the current folder."""
    start = (start or Path.cwd()).resolve()
    home = Path.home().resolve()
    ancestors = [start, *start.parents]
    for folder in ancestors:
        if folder == home:
            break
        if (folder / ".agents").is_dir() or (folder / ".claude").is_dir():
            return folder
    for folder in ancestors:
        if (folder / ".git").exists():
            return folder
    return start


def _targets(root: Path) -> list[Path]:
    targets = [root / ".agents" / "skills"]
    if claude_code_present():
        targets.append(root / ".claude" / "skills")
    return targets


def _is_blitnoi_copy(path: Path) -> bool:
    notice = path / "NOTICE.md"
    try:
        return notice.is_file() and _MARK in notice.read_text(encoding="utf-8")
    except OSError:
        return False


def _is_blitnoi_link(path: Path) -> bool:
    """A link to the skill of some installation of Blitnoï, this one or
    another, which an install may point at this one."""
    return path.readlink().parts[-3:] == ("_agents", "skills", SKILL)


@dataclass
class Result:
    installed: list[str] = field(default_factory=list)
    up_to_date: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    # The targets a write failed for, with the cause of each.
    errored: list[tuple[str, OSError]] = field(default_factory=list)


def _shown(path: Path) -> str:
    try:
        return str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def _copy(source: Path, target: Path, result: Result) -> None:
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
    result.installed.append(f"{_shown(target)} (a copy)")


def _install_link(source: Path, folder: Path, result: Result) -> None:
    target = folder / SKILL
    folder.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        if target.resolve() == source.resolve():
            result.up_to_date.append(_shown(target))
            return
        if not _is_blitnoi_link(target):
            result.skipped.append(f"{_shown(target)} (a link that is not Blitnoï's)")
            return
        target.unlink()
    elif target.exists():
        if not _is_blitnoi_copy(target):
            result.skipped.append(f"{_shown(target)} (a folder that is not Blitnoï's)")
            return
        shutil.rmtree(target)
    try:
        relative = os.path.relpath(os.path.realpath(source), os.path.realpath(folder))
    except ValueError:  # another drive, on Windows
        relative = os.path.realpath(source)
    try:
        target.symlink_to(relative, target_is_directory=True)
    except (OSError, NotImplementedError):
        _copy(source, target, result)
        return
    result.installed.append(_shown(target))


def _install_copy(source: Path, folder: Path, result: Result) -> None:
    target = folder / SKILL
    folder.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or (target.exists() and not _is_blitnoi_copy(target)):
        result.skipped.append(f"{_shown(target)} (not Blitnoï's)")
        return
    _copy(source, target, result)


def _safe_print(message: str = "", *, file: Any = None) -> None:
    """Prints a line of install output without ever raising, as Streamlit 1.67
    (#17802): characters the stream cannot encode become "?", and a line the
    stream refuses (a closed pipe) is dropped. The output only describes the
    install, which must not fail for it."""
    stream = sys.stdout if file is None else file
    try:
        try:
            print(message, file=stream)
        except UnicodeEncodeError:
            encoding = getattr(stream, "encoding", None) or "ascii"
            print(message.encode(encoding, "replace").decode(encoding), file=stream)
    except Exception as error:
        _LOGGER.debug("Could not print skills install output", exc_info=error)


def _confirm(question: str) -> bool:
    if not sys.stdin.isatty():
        _safe_print(
            "Not a terminal: pass --yes to install without asking.", file=sys.stderr
        )
        return False
    return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}


def install(*, global_mode: bool = False, yes: bool = False) -> int:
    """`blitnoi skills`: installs the skill, and says what it did."""
    if global_mode:
        targets = _targets(Path.home())
        source = source_meta_skill()
        what = "the meta-skill, which finds each project's Blitnoï"
    else:
        targets = _targets(project_root())
        source = source_skill()
        what = "the skill of this Blitnoï installation"
    if not (source / "SKILL.md").is_file():
        _safe_print(
            f"No skill in this installation of Blitnoï ({source}).", file=sys.stderr
        )
        return 1
    _safe_print(f"Installing {what}, {SKILL}, into:")
    for folder in targets:
        _safe_print(f"  {_shown(folder)}")
    if not yes and not _confirm("Install?"):
        _safe_print("Aborted.")
        return 1
    result = _install_into(targets, source, global_mode=global_mode)
    skipped = result.skipped + [
        f"{path} ({error.strerror or error})" for path, error in result.errored
    ]
    for label, paths in (
        ("Installed", result.installed),
        ("Up to date", result.up_to_date),
        ("Skipped", skipped),
    ):
        for path in paths:
            _safe_print(f"{label}: {path}")
    return 1 if skipped and not (result.installed or result.up_to_date) else 0


def _install_into(targets: list[Path], source: Path, *, global_mode: bool) -> Result:
    result = Result()
    for folder in targets:
        try:
            if global_mode:
                _install_copy(source, folder, result)
            else:
                _install_link(source, folder, result)
        except OSError as error:
            result.errored.append((_shown(folder / SKILL), error))
    return result


# The page's offer to install the skill, as Streamlit 1.66 makes it
# (`streamlit.web.skills`, `streamlit.runtime.backend_operation_handler`).

# (harness, project's skills folder, home's skills folder, home's folder of
# the agent), as Streamlit lists them: the skill's SKILL.md is looked for in
# the skills folders, and an agent is there when its home folder is.
_HARNESSES = (
    ("agents", ".agents/skills", ".agents/skills", ".agents"),
    ("claude", ".claude/skills", ".claude/skills", ".claude"),
    ("codex", ".codex/skills", ".codex/skills", ".codex"),
    ("copilot", ".github/skills", ".copilot/skills", ".copilot"),
    ("cortex", ".cortex/skills", ".snowflake/cortex/skills", ".snowflake/cortex"),
    ("cursor", ".cursor/skills", ".cursor/skills", ".cursor"),
    # Devin Desktop, formerly Windsurf, still makes ~/.codeium/windsurf, but
    # reads its global skills in ~/.config/devin/skills.
    ("devin", ".devin/skills", ".config/devin/skills", ".codeium/windsurf"),
    ("gemini", ".gemini/skills", ".gemini/skills", ".gemini"),
    ("opencode", ".opencode/skills", ".config/opencode/skills", ".config/opencode"),
)
# The causes of a failed write, by Streamlit's names for them.
_WRITE_REASONS = {
    getattr(errno, name): reason
    for names, reason in (
        (("EACCES", "EPERM", "EROFS"), "write_denied"),
        (("ENOSPC", "EDQUOT"), "write_no_space"),
        (("EBUSY", "EAGAIN", "ETXTBSY"), "write_locked"),
        (("ENAMETOOLONG",), "write_name_too_long"),
    )
    for name in names
    if hasattr(errno, name)
}


class InstallError(Exception):
    """An install from the page that failed: its message, which the page
    shows as it is and so never holds a path of the server, and its cause,
    by Streamlit's name for it."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def _dismissed_marker() -> Path:
    """The file "Don't show again" writes, where Streamlit writes it, in
    the configuration folder both share: one choice for both."""
    return Path(os.path.expanduser("~")) / ".streamlit" / ".skills_nudge_dismissed"


def dismiss_nudge(locality: str) -> None:
    """The page's "Don't show again": the page no longer offers the skill.

    Raises:
        InstallError: refused where the page never offers it.
    """
    from blitnoi import _config  # noqa: PLC0415

    if _config.get_option("server.headless") or locality != "loopback":
        raise InstallError("Skills nudge is not available in this environment.", "")
    marker = _dismissed_marker()
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch(exist_ok=True)
    except OSError as error:
        _LOGGER.warning("Failed to persist skills nudge dismissal: %s", error)
        raise InstallError("Failed to save your preference.", "") from error


def harness_present() -> bool:
    """Whether some AI agent would read the skill once installed."""
    home = Path(os.path.expanduser("~"))
    return claude_code_present() or any(
        (home / agent_home).is_dir() for *_, agent_home in _HARNESSES
    )


def _git_root(start: Path) -> Path | None:
    for folder in [start, *start.parents][:20]:
        if (folder / ".git").exists():
            return folder
    return None


@functools.lru_cache(maxsize=2)
def _skill_found(app_dir: str) -> bool:
    """Whether the skill's SKILL.md is in the skills folder of some agent:
    in the home folder, the app's, its repository's or its project's root.
    Cached, as in Streamlit: an install from the page clears it."""
    home = Path(os.path.expanduser("~"))
    app = Path(app_dir).resolve()
    roots = {app, project_root(app)}
    if (repo := _git_root(app)) is not None:
        roots.add(repo)
    for _, project_dir, home_dir, agent_home in _HARNESSES:
        if (home / agent_home).is_dir() and (
            home / home_dir / SKILL / "SKILL.md"
        ).is_file():
            return True
        if any((root / project_dir / SKILL / "SKILL.md").is_file() for root in roots):
            return True
    return False


def _present(path: Path) -> bool | None:
    """Whether something is at `path`, a dangling link included; None when
    it cannot be told."""
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None
    return True


def _completeness(app_dir: str) -> str:
    """How far the skill is installed: "complete" when every target of the
    project, or of the home folder, has the skill; "partial" when some only
    do; "unknown" when none could be read; else "absent"."""
    partial = read = False
    for targets in (_targets(project_root(Path(app_dir))), _targets(Path.home())):
        known = [p for p in (_present(t / SKILL) for t in targets) if p is not None]
        if not known:
            continue
        read = True
        if all(known):
            return "complete"
        partial = partial or any(known)
    if partial:
        return "partial"
    return "absent" if read else "unknown"


def recommended_in_console() -> bool:
    """Whether the console recommends the skill, as Streamlit 1.69's
    `should_recommend_skills_in_console` (#18468): on a headless server too,
    which agents start to do without the browser, but on Linux and BSD, where
    deployed apps run; not in the browser, which has no terminal, nor with
    the welcome message hidden, nor once `blitnoi skills`, run here, would
    find the skill installed, or could not tell."""
    from blitnoi import _config  # noqa: PLC0415

    if sys.platform == "emscripten":
        return False
    if sys.platform.startswith(
        ("linux", "freebsd", "openbsd", "netbsd")
    ) and _config.get_option("server.headless"):
        return False
    if _config.get_option("logger.hideWelcomeMessage"):
        return False
    return _completeness(os.getcwd()) not in {"complete", "unknown"}


def print_recommendation() -> None:
    """The console's recommendation, when an app starts. Never raises."""
    try:
        if recommended_in_console():
            _safe_print("  Help agents write better Blitnoï apps?")
            _safe_print(
                "  Install the Blitnoï skills by running `blitnoi skills` in your "
                "terminal."
            )
            _safe_print()
    except Exception:
        _LOGGER.debug("Could not check for the Blitnoï skills", exc_info=True)


# Whether an error of the framework took the one look the process has at
# whether to recommend the skill.
_error_recommendation_checked = False


def recommend_after(exception: BaseException) -> None:
    """The console's recommendation after an error the script let through, at
    most once per process, for the first error of the framework: mostly a
    misuse of its API, which the skill helps an agent mend. Never raises."""
    global _error_recommendation_checked  # noqa: PLW0603
    from blitnoi.errors import Error  # noqa: PLC0415

    if _error_recommendation_checked or not isinstance(exception, Error):
        return
    _error_recommendation_checked = True
    try:
        if recommended_in_console():
            # Streamlit logs it at INFO, which its own handler shows. Blitnoï
            # sets none up, and Python shows warnings alone.
            _LOGGER.warning(
                "Install the Blitnoï skills so coding agents can fix errors like "
                "this one: run `blitnoi skills` in your terminal."
            )
    except Exception:
        # Never in the way of the error itself.
        _LOGGER.debug("Could not check for the Blitnoï skills", exc_info=True)


def _blocks(target: Path) -> bool:
    """Whether a link or a folder that is not Blitnoï's is at `target`,
    which an install leaves as it is."""
    if target.is_symlink():
        return not (
            target.resolve() == source_skill().resolve() or _is_blitnoi_link(target)
        )
    return target.exists() and not _is_blitnoi_copy(target)


def _install_would_be_refused(app_dir: str) -> bool:
    """Whether what is not Blitnoï's blocks every target of the project."""
    try:
        blocked = [t / SKILL for t in _targets(project_root(Path(app_dir)))]
        if not all(_blocks(path) for path in blocked):
            return False
    except (OSError, RuntimeError):
        return False
    _LOGGER.warning(
        "Not recommending the 'install skills' nudge: %s already exist(s) and "
        "would block a one-click install. Remove to enable it.",
        ", ".join(str(path) for path in blocked),
    )
    return True


def _is_hello(main_script_path: str) -> bool:
    from blitnoi import _cli_init  # noqa: PLC0415

    demo = _cli_init.hello_script().parent
    return Path(main_script_path).resolve().is_relative_to(demo)


def nudge_suppression_reason(main_script_path: str) -> str:
    """Why the page does not offer the skill, "" when it does, by
    Streamlit's names for the reasons, checked in its order. "hello",
    "headless" and "welcome_hidden" hold for as long as the server runs."""
    from blitnoi import _config  # noqa: PLC0415

    try:
        # Never in the demo, which lives inside the package.
        if _is_hello(main_script_path):
            return "hello"
        if _config.get_option("server.headless"):
            return "headless"
        if _config.get_option("logger.hideWelcomeMessage"):
            return "welcome_hidden"
        if _dismissed_marker().exists():
            return "dismissed"
        if not harness_present():
            return "no_agent"
        app_dir = os.path.dirname(os.path.abspath(main_script_path))
        completeness = _completeness(app_dir)
        if _skill_found(app_dir) and completeness != "partial":
            return "installed"
        if completeness == "unknown":
            return "check_unreadable"
        if _install_would_be_refused(app_dir):
            return "conflict"
    except Exception:
        _LOGGER.debug("Failed to compute skills nudge state", exc_info=True)
        return "check_failed"
    return ""


def _concise(paths: list[str]) -> list[str]:
    """`<harness>/skills/<skill>`, which the page may show: never a path of
    the server."""
    return [Path(*Path(path).parts[-3:]).as_posix() for path in paths]


def _summary(result: Result) -> str:
    """What the page tells of an install, as Streamlit's
    `summarize_install`."""
    parts = []
    if result.installed:
        folders = {
            Path(*Path(path.removesuffix(" (a copy)")).parent.parts[-2:]).as_posix()
            for path in result.installed
        }
        parts.append("Installed to " + ", ".join(sorted(folders)) + ".")
    elif result.up_to_date:
        parts.append("Skills are already up to date.")
    if skipped := len(result.skipped) + len(result.errored):
        noun = "skill" if skipped == 1 else "skills"
        parts.append(f"{skipped} {noun} skipped due to conflicts.")
    return " ".join(parts)


def install_from_page(main_script_path: str, locality: str) -> str:
    """The page's Install: installs the skill in project mode, in the root
    of the app's project, as `blitnoi skills` does; returns what to tell.

    Refused, as in Streamlit, on a headless server, without an agent, or for
    a browser not on the server's machine (`locality`, the class of its
    address): the page never offers it there. An install that the page
    asks for again, after a lost connection, finds the skill up to date.

    Raises:
        InstallError: what to tell, and why, when nothing was installed.
    """
    from blitnoi import _config  # noqa: PLC0415

    if _config.get_option("server.headless"):
        gate = "headless"
    elif not harness_present():
        gate = "no_agent"
    elif locality != "loopback":
        gate = "non_loopback"
    else:
        gate = None
    if gate is not None:
        raise InstallError(
            "Skills install is not available in this environment.", f"refused:{gate}"
        )
    source = source_skill()
    if not (source / "SKILL.md").is_file():
        _LOGGER.warning("No skill in this installation of Blitnoï (%s)", source)
        raise InstallError(
            "The skill was not found in your Blitnoï installation. "
            "Reinstall Blitnoï and try again.",
            "source_missing",
        )
    app_dir = os.path.dirname(os.path.abspath(main_script_path))
    targets = _targets(project_root(Path(app_dir)))
    result = _install_into(targets, source, global_mode=False)
    _skill_found.cache_clear()
    if result.installed or result.up_to_date:
        return _summary(result)
    if result.errored:
        for path, error in result.errored:
            _LOGGER.warning("Could not install the skill into %s: %s", path, error)
        reasons = {
            _WRITE_REASONS.get(error.errno or 0, "write_failed")
            for _, error in result.errored
        }
        written = ", ".join(_concise([path for path, _ in result.errored]))
        raise InstallError(
            f"Could not write {written}. Check folder permissions and free disk "
            "space, then try again.",
            reasons.pop() if len(reasons) == 1 else "write_failed",
        )
    paths = _concise([entry.rsplit(" (", 1)[0] for entry in result.skipped])
    plural = len(paths) != 1
    raise InstallError(
        f"{', '.join(paths)} already exist{'' if plural else 's'}. "
        f"Remove {'them' if plural else 'it'} and try again.",
        "conflict",
    )


def answer_install(main_script_path: str, locality: str) -> tuple[str, str, str]:
    """The server's answer to the page's Install: what to tell of the
    install, or the error to show and its cause."""
    try:
        return install_from_page(main_script_path, locality), "", ""
    except InstallError as error:
        return "", str(error), error.reason
    except Exception as error:
        _LOGGER.warning("One-click skills install failed", exc_info=True)
        if isinstance(error, OSError):
            reason = _WRITE_REASONS.get(error.errno or 0, "write_failed")
        else:
            reason = f"unexpected_{type(error).__name__}"[:52]
        return "", "Failed to install skills.", reason


def answer_dismiss(locality: str) -> str:
    """The server's answer to the page's "Don't show again": the error to
    show, "" when done."""
    try:
        dismiss_nudge(locality)
    except InstallError as error:
        return str(error)
    return ""


# The global meta-skill brought up to date when an app starts, as Streamlit
# 1.68 does (`streamlit.web.skills.update_global_skills`, #18019).

# SHA-256 digests of every file of every meta-skill Blitnoï released, hashed
# with their line endings made LF, by path in the skill's folder. A copy is
# replaced only when all its files are listed, so that what is left alone is:
# - a copy the user edited;
# - another author's skill of the same name;
# - a copy of the full skill;
# - a copy from a later release, which an older Blitnoï never downgrades.
# A meta-skill file that changes, as `scripts/sync-streamlit-skills.py`
# writes them at each upgrade, adds its digest here, the old ones kept:
# `test_shipped_meta_skill_files_are_listed_as_official` names it. A file
# removed keeps its digests, since the update never deletes a file. A file
# never goes back to an earlier release's content, which an older Blitnoï
# would take for an outdated one.
_META_SKILL_DIGESTS: dict[str, frozenset[str]] = {
    "NOTICE.md": frozenset(
        {
            # Blitnoï 0.16.0 to 0.18.10 (Streamlit 1.65.0).
            "a41a5fabfa286f9e5a8472b3bb8375008ba3ac471b3ad941fad8a668eac55e42",
            # 0.18.11 (Streamlit 1.66.0).
            "0985308a8c011fe64dacd52d35d4e44f24013fb7ce96d820518acdea6d5060ef",
            # 0.19.0 to 0.19.4 (Streamlit 1.66.1).
            "975ae7e9aad1c446eaff172673248efc4fde777ec3576295de53553e5f10f3d1",
            # 0.20.0 to 0.28.1 (Streamlit 1.67.0).
            "97686024169303ea6889f89af4164110aa564b5f9bd8ecdf7b3f63a7f533a0b4",
            # 0.29.0 to 0.29.2 (Streamlit 1.68.0).
            "c9eb67e47fb65ffdc859eee05b55debeaab049ae1c1f9705dadef6daba526695",
            # 0.30.0 (Streamlit 1.69.0).
            "55689be092e03b5e8237306c9c4a1802b62d690c2cf7459ec3e1269fb71a9517",
        }
    ),
    "SKILL.md": frozenset(
        {
            # 0.16.0 to 0.19.4.
            "9751a8693664d00beab3a12b601fb975f1adba0bf17d3c353b7f7339c4564fc7",
            # 0.20.0 to 0.28.1.
            "216ce3f896054cad913c6998506633bc3f9d3aa2a754bd4fc89842830c299b50",
            # 0.29.0 to 0.29.2 (Streamlit 1.68.0).
            "093202d2a73b96a305c1d48482fbd5fa3d452837f8e1d6f9e1bebea99fc0abbe",
            # 0.30.0 (Streamlit 1.69.0).
            "f51f7e87d96d5b123f834716f34917fee03ee135dac6d533240b9cef59ece024",
        }
    ),
    "scripts/discover.py": frozenset(
        {
            # 0.16.0 to 0.18.10.
            "89c7336e6bd0927cf349e1f3b06eb1e7d841fa60a5f7f17cfea02e7b250306db",
            # 0.18.11 to 0.19.4.
            "8837e30cd07eced9c35f34d3954f805d77834a5b8e8b23bf0cf1b1e05eb1dbb7",
            # 0.20.0 to 0.29.2.
            "382df2861234761cbb1dcb2273ef9fc00869db577e75fa0d56d2fdea5e7b1de2",
            # 0.30.0 (Streamlit 1.69.0).
            "9c0cd65636d94273cbb46dea6b8b8f394c1e1dc193eae99857a83f6ba3cab050",
        }
    ),
}

# No meta-skill file released is this large: a copy with a larger file is
# not one, and is not read.
_MAX_META_SKILL_FILE_BYTES = 256 * 1024


def _skill_files(folder: Path) -> Iterator[Path]:
    """The paths of a skill folder's files, relative to it: sorted in each
    folder, a folder's files before its subfolders'. Hidden files and
    folders and `__pycache__` are no part of a skill. Symlinked folders are
    not entered, Windows junctions are (`_writes_follow_no_symlinks` refuses
    them). Raises OSError when a folder cannot be listed, so that a partial
    listing never passes for the whole skill."""

    def raise_error(error: OSError) -> None:
        raise error

    for root, dirs, names in os.walk(folder, onerror=raise_error):
        dirs[:] = sorted(
            name for name in dirs if not name.startswith(".") and name != "__pycache__"
        )
        for name in sorted(names):
            if not name.startswith("."):
                yield Path(root, name).relative_to(folder)


def _meta_skill_digest(path: Path) -> str:
    """The SHA-256 digest of a file, its line endings made LF."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _is_real_directory_stat(info: os.stat_result) -> bool:
    """Whether an `lstat` is a directory's, not a link's: a Windows junction
    has a directory's mode, and a reparse tag."""
    return stat.S_ISDIR(info.st_mode) and not getattr(info, "st_reparse_tag", 0)


def _is_real_directory(path: Path) -> bool:
    """Whether `path` is a directory, not a link to one; False when it is
    missing or cannot be read."""
    try:
        return _is_real_directory_stat(path.lstat())
    except OSError:
        return False


def _digests_if_official(folder: Path) -> dict[str, str] | None:
    """The digest of each file of an installed copy, if all are a release's;
    None at the first file that is not a regular file, is too large, or is
    no release's, so that another folder is never read whole. Raises OSError
    when a file or a folder cannot be read: a copy partly seen is never
    taken for a release's."""
    digests: dict[str, str] = {}
    for relative in _skill_files(folder):
        name = relative.as_posix()
        official = _META_SKILL_DIGESTS.get(name)
        if official is None:
            return None
        path = folder / relative
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_META_SKILL_FILE_BYTES:
            return None
        digest = _meta_skill_digest(path)
        if digest not in official:
            return None
        digests[name] = digest
    return digests


def _writes_follow_no_symlinks(target: Path, files: list[Path]) -> bool:
    """Whether writing `files` into `target` follows no link nor junction:
    each file missing or a regular file, each folder above it missing or a
    real directory, so that an update never writes outside the skill."""
    for relative in files:
        parts = relative.parts
        for depth in range(1, len(parts) + 1):
            try:
                info = target.joinpath(*parts[:depth]).lstat()
            except FileNotFoundError:
                # Nothing below either: the update makes it.
                break
            if depth == len(parts):
                if not stat.S_ISREG(info.st_mode):
                    return False
            elif not _is_real_directory_stat(info):
                return False
    return True


def _replace_file(source: Path, destination: Path) -> None:
    """Replaces `destination` with a copy of `source` in one rename, so that
    a reader sees the old file or the new one, never a part. A file keeps
    its permissions; a new one gets the source's, and its owner's write."""
    try:
        mode = stat.S_IMODE(destination.lstat().st_mode)
    except FileNotFoundError:
        mode = stat.S_IMODE(source.stat().st_mode) | stat.S_IWUSR
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    try:
        with os.fdopen(fd, "wb") as temp_file:
            temp_file.write(source.read_bytes())
        os.chmod(temp_name, mode)  # noqa: PTH101
        os.replace(temp_name, destination)  # noqa: PTH105
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp_name)  # noqa: PTH108
        raise


def _update_meta_skill_copy(
    source: Path, target: Path, bundled: dict[str, str]
) -> bool:
    """Brings the copy at `target` up to date if it is an older release's;
    returns whether it did. `bundled` maps each file of this installation's
    meta-skill to its digest, in the order they are written. A copy that is,
    or holds, a link or a junction is left to whoever made it; a linked
    folder above it, such as a `~/.claude/skills` kept in a dotfiles
    repository, is followed as a real one."""
    if not _is_real_directory(target):
        return False
    # Each file's digests are listed apart, so a copy an interrupted update
    # left half replaced is still a release's: the next start finishes it.
    installed = _digests_if_official(target)
    if installed is None or "SKILL.md" not in installed:
        return False
    if all(installed.get(name) == digest for name, digest in bundled.items()):
        return False
    files = [Path(name) for name in bundled]
    if not _writes_follow_no_symlinks(target, files):
        return False
    for relative in files:
        _replace_file(source / relative, target / relative)
    return True


def update_global_skills() -> None:
    """Brings up to date the copies of the meta-skill an older Blitnoï
    installed in the home folder: `developing-with-blitnoi` in the home's
    skills folder of every agent (`~/.agents/skills`, `~/.claude/skills`,
    and so on), replaced with this installation's when each of its files is
    a release's (`_META_SKILL_DIGESTS`). Says so in one line, unless
    `logger.hideWelcomeMessage` is set.

    Never raises: a failure is logged at debug level, and leaves that copy
    as it was for the next start to try again.
    """
    try:
        source = source_meta_skill()
        names = [relative.as_posix() for relative in _skill_files(source)]
        if "SKILL.md" not in names:
            return
        bundled = {
            name: _meta_skill_digest(source / name)
            for name in names
            if name != "SKILL.md"
        }
        # SKILL.md last: agents see the new instructions only once the
        # scripts they call are in place.
        bundled["SKILL.md"] = _meta_skill_digest(source / "SKILL.md")
        home = Path.home()
    except Exception as error:
        _LOGGER.debug("Could not read the bundled Blitnoï meta-skill", exc_info=error)
        return
    if any(
        digest not in _META_SKILL_DIGESTS.get(name, frozenset())
        for name, digest in bundled.items()
    ):
        # Files no release lists, such as a meta-skill edited in a checkout,
        # would leave copies no later release could update.
        _LOGGER.debug("Not updating global Blitnoï skills: unlisted bundled files")
        return

    updated: list[Path] = []
    for _harness, _project_dir, home_skills_dir, _agent_home_dir in _HARNESSES:
        skills_dir = home / home_skills_dir
        try:
            if _update_meta_skill_copy(source, skills_dir / SKILL, bundled):
                updated.append(skills_dir)
        except Exception as error:
            _LOGGER.debug(
                "Could not update the Blitnoï skill in %s", skills_dir, exc_info=error
            )

    if not updated:
        return
    try:
        from blitnoi import _config  # noqa: PLC0415

        if _config.get_option("logger.hideWelcomeMessage"):
            return
        locations = ", ".join(
            str(Path("~", path.relative_to(home))) for path in updated
        )
        _safe_print(f"  Updated the global Blitnoï agent skills ({locations}).")
        _safe_print()
    except Exception as error:
        _LOGGER.debug("Could not report the updated Blitnoï skills", exc_info=error)


def update_global_skills_in_background(*, headless: bool) -> None:
    """Brings the global meta-skill up to date without delaying the start,
    in a thread; not on a headless server, such as a deployment or CI. A
    failure, even to start the thread, is logged at debug level."""

    def update() -> None:
        try:
            update_global_skills()
        except Exception:
            _LOGGER.debug("Could not update global Blitnoï skills", exc_info=True)

    try:
        if headless:
            return
        threading.Thread(target=update, name="GlobalSkillsUpdate", daemon=True).start()
    except Exception:
        # The process may have no thread left; the next start tries again.
        _LOGGER.debug("Could not start the global skills update", exc_info=True)
