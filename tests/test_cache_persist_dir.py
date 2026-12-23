# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Where the persistent cache lives, a Blitnoï extension
(docs/specs/speci_issue_3018.md): `blitnoi.cache.persistDir` names the folder
of `st.cache_data(persist="disk")`, and without it the folder is
Streamlit's ~/.streamlit/cache."""

import subprocess
import sys
from pathlib import Path

import pytest

import blitnoi as bn
from blitnoi import _caching, _config
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    _config._reset()
    monkeypatch.setattr(_caching, "_persist_dirs", {})
    yield
    bn.cache_data.clear()
    _config._reset()


def option(key: str, value) -> None:
    _config._ensure_loaded()
    _config._set_option(key, value, _config._USER_DEFINED)


def memos(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir() if path.name.endswith(".memo"))


def test_without_the_option_the_folder_is_streamlits(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows
    assert _caching._disk_cache_dir() == str(tmp_path / ".streamlit" / "cache")


def test_a_relative_folder_is_taken_from_the_working_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # Windows
    option("blitnoi.cache.persistDir", "cache")

    @bn.cache_data(persist="disk")
    def load(n):
        return [n]

    load(1)

    assert memos(tmp_path / "cache")
    assert not (tmp_path / "home" / ".streamlit").exists()
    # Resolved once (FR-2): a later change of directory changes nothing.
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    assert _caching._disk_cache_dir() == str(tmp_path / "cache")
    monkeypatch.chdir(tmp_path)


def test_a_home_folder_is_expanded(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows
    option("blitnoi.cache.persistDir", "~/x")

    @bn.cache_data(persist="disk")
    def load(n):
        return n

    load(1)

    assert memos(tmp_path / "x")


def test_the_environment_variable_sets_it(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows
    monkeypatch.setenv("STREAMLIT_BLITNOI_CACHE_PERSIST_DIR", "~/from-env")
    # The environment reaches the options as `blitnoi run` reads it (K-3).
    flags, _ = _config.options_from_command_line([])
    _config.load(None, flags)

    assert _caching._disk_cache_dir() == str(tmp_path / "from-env")


def test_a_folder_that_cannot_be_made_names_the_option(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    option("blitnoi.cache.persistDir", str(blocker / "cache"))

    @bn.cache_data(persist="disk")
    def load(n):
        return n

    with pytest.raises(Exception, match=r"blitnoi\.cache\.persistDir") as info:
        load(1)
    assert type(info.value).__name__ == "CacheStorageError"


def test_the_option_cannot_be_set_by_the_script():
    with pytest.raises(StreamlitAPIException) as info:
        bn.set_option("blitnoi.cache.persistDir", "x")
    assert info.value.error_id == "config-option-not-scriptable"
    assert _config.get_option("blitnoi.cache.persistDir") == ""


def test_apptest_writes_where_the_option_says(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # Windows
    option("blitnoi.cache.persistDir", str(tmp_path / "at"))
    at = AppTest.from_string(
        """
import blitnoi as bn

@bn.cache_data(persist="disk")
def load(n):
    return n

bn.write(load(3))
"""
    ).run()

    assert not at.exception
    assert memos(tmp_path / "at")
    assert not (tmp_path / "home" / ".streamlit").exists()


def test_cache_clear_removes_only_entries_and_reports_the_folder(tmp_path):
    folder = tmp_path / "persist"
    folder.mkdir()
    (folder / ("a" * 32 + "-" + "b" * 32 + ".memo")).touch()
    (folder / "f-k.memo").touch()
    app = tmp_path / "app.py"
    app.write_text("import blitnoi as bn\n", encoding="utf-8")
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        f'[blitnoi.cache]\npersistDir = "{folder.as_posix()}"\n', encoding="utf-8"
    )

    result = subprocess.run(
        [sys.executable, "-m", "blitnoi", "cache", "clear", str(app)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert f"Cleared persistent cache entries in {folder}." in result.stdout
    assert memos(folder) == ["f-k.memo"]


def _disk_cache():
    # A process that starts: nothing in memory, the folder as it is.
    return _caching._DataCache(None, None, "disk", function_key="f", display_name="f")


def test_an_entry_cut_short_is_computed_again(monkeypatch, tmp_path):
    option("blitnoi.cache.persistDir", str(tmp_path))
    _disk_cache().write_result("k", [1, 2], [])
    # A process stopped while it wrote, before the entries were written
    # aside: the file is empty.
    (memo,) = memos(tmp_path)
    (tmp_path / memo).write_bytes(b"")

    cache = _disk_cache()
    with pytest.raises(_caching.CacheKeyNotFoundError):
        cache.read_result("k")
    # Deleted: the next write replaces it, and reads find the value.
    assert not memos(tmp_path)
    cache.write_result("k", [3], [])
    assert _disk_cache().read_result("k").value == [3]


def test_entries_are_written_aside_then_put_in_place(monkeypatch, tmp_path):
    option("blitnoi.cache.persistDir", str(tmp_path))
    _disk_cache().write_result("k", [1], [])
    written = []
    write = _caching.os.replace

    def watched(source, target):
        # What a reader meets until the replace: the whole previous entry.
        written.append(Path(target).read_bytes())
        assert Path(source).stat().st_size > 0
        write(source, target)

    monkeypatch.setattr(_caching.os, "replace", watched)
    _disk_cache().write_result("k", [2], [])
    assert _caching.pickle.loads(written[0]).value == [1]
    assert _disk_cache().read_result("k").value == [2]
    assert [path.name for path in tmp_path.iterdir()] == memos(tmp_path)


def test_clear_preserves_foreign_files_and_subdirectories(tmp_path):
    option("blitnoi.cache.persistDir", str(tmp_path))

    @bn.cache_data(persist="disk")
    def load(n):
        return n

    load(1)
    (memo,) = memos(tmp_path)
    orphan = tmp_path / (memo + ".abcdefgh.tmp")
    orphan.touch()
    foreign = [
        tmp_path / "notes.txt",
        tmp_path / "other.memo",
        tmp_path / (load._function_key + "-other.memo"),
        tmp_path / (memo + ".backup.tmp"),
        tmp_path / "docs" / memo,
    ]
    (tmp_path / "docs").mkdir()
    for path in foreign:
        path.write_bytes(b"keep")
    load.clear()
    assert not orphan.exists()
    assert not (tmp_path / memo).exists()
    assert all(path.read_bytes() == b"keep" for path in foreign)
    load(2)
    bn.cache_data.clear()
    assert all(path.read_bytes() == b"keep" for path in foreign)
    assert sorted(tmp_path.rglob("*")) == sorted([*foreign, tmp_path / "docs"])


def test_clear_does_not_follow_links(tmp_path):
    folder = tmp_path / "cache"
    folder.mkdir()
    option("blitnoi.cache.persistDir", str(folder))
    target = tmp_path / "target"
    target.write_bytes(b"keep")
    link = folder / ("a" * 32 + "-" + "b" * 32 + ".memo")
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    bn.cache_data.clear()
    assert target.read_bytes() == b"keep"
    assert link.is_symlink()


def test_global_clear_scans_once_and_tolerates_concurrent_removal(
    tmp_path, monkeypatch
):
    option("blitnoi.cache.persistDir", str(tmp_path))

    @bn.cache_data(persist=True)
    def first():
        return 1

    @bn.cache_data(persist=True)
    def second():
        return 2

    first()
    second()
    scans = []
    scan = _caching.os.scandir
    unlink = Path.unlink

    def scanned(path):
        scans.append(path)
        return scan(path)

    def removed(path):
        unlink(path)
        raise FileNotFoundError

    with monkeypatch.context() as changes:
        changes.setattr(_caching.os, "scandir", scanned)
        changes.setattr(Path, "unlink", removed)
        bn.cache_data.clear()
    assert scans == [tmp_path]
    assert not memos(tmp_path)


def test_clear_during_atomic_write(tmp_path, monkeypatch):
    option("blitnoi.cache.persistDir", str(tmp_path))
    storage = _caching._DiskCacheStorage("a" * 32)
    replace = Path.replace

    def clearing(source, target):
        _caching._LocalCacheStorageManager().clear_all()
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", clearing)
    storage.set("b" * 32, b"entry")
    assert not list(tmp_path.iterdir())


def test_localized_clear_survives_restart(tmp_path):
    script = tmp_path / "localized.py"
    folder = tmp_path / "cache"
    script.write_text(
        """
import sys
from pathlib import Path
import blitnoi as bn
from blitnoi import _config

_config._ensure_loaded()
_config._set_option("blitnoi.cache.persistDir", sys.argv[1], _config._USER_DEFINED)

@bn.cache_data(persist="disk", show_spinner=False)
def title(n):
    return bn.ext.i18n.locale, n

if sys.argv[2] == "clear":
    title.clear(2)
else:
    _config._set_option("blitnoi.i18n.defaultLocale", sys.argv[2], _config._USER_DEFINED)
    title(1)
    print(next(Path(sys.argv[1]).glob("*.memo")).name)
    title(2)
""",
        encoding="utf-8",
    )

    def run(locale):
        return subprocess.check_output(
            [sys.executable, str(script), str(folder), locale], text=True, timeout=30
        ).strip()

    first = run("fr")
    run("pt-BR")
    before = memos(folder)
    assert len(before) == 4
    run("clear")
    remaining = memos(folder)
    assert first in remaining
    assert len(remaining) == 2
    assert len({name.split("-")[1] for name in remaining}) == 1
    run("clear")
    assert memos(folder) == remaining
    run("fr")
    assert len(memos(folder)) == 3


def test_linked_folder_is_cleared_where_it_points(tmp_path):
    # A cache folder mounted elsewhere: reads and writes go through the link,
    # so clears do too, and the link itself stays.
    folder = tmp_path / "volume"
    folder.mkdir()
    foreign = folder / "notes.txt"
    foreign.write_text("keep", encoding="utf-8")
    link = tmp_path / "cache"
    try:
        link.symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    option("blitnoi.cache.persistDir", str(link))

    @bn.cache_data(persist="disk")
    def double(x):
        return 2 * x

    @bn.cache_data(persist="disk")
    def triple(x):
        return 3 * x

    for x in (1, 2):
        double(x)
        triple(x)
    assert len(memos(folder)) == 4
    double.clear(1)
    assert len(memos(folder)) == 3
    double.clear()
    assert len(memos(folder)) == 2
    bn.cache_data.clear()
    assert memos(folder) == []
    assert link.is_symlink()
    assert foreign.read_text(encoding="utf-8") == "keep"


def test_permission_error_reaches_caller(tmp_path, monkeypatch):
    option("blitnoi.cache.persistDir", str(tmp_path))
    memo = tmp_path / ("a" * 32 + "-" + "b" * 32 + ".memo")
    memo.touch()

    def deny(path):
        raise PermissionError(str(path))

    with monkeypatch.context() as changes:
        changes.setattr(Path, "unlink", deny)
        with pytest.raises(PermissionError, match=memo.stem):
            bn.cache_data.clear()
    assert memo.exists()


def test_one_file_that_cannot_be_removed_does_not_stop_the_others(
    tmp_path, monkeypatch
):
    option("blitnoi.cache.persistDir", str(tmp_path))
    names = [c * 32 + "-" + "b" * 32 + ".memo" for c in "acdef"]
    for name in names:
        (tmp_path / name).touch()
    locked = tmp_path / names[2]
    unlink = Path.unlink

    def deny(path, *args, **kwargs):
        if path == locked:
            raise PermissionError(str(path))
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as changes:
        changes.setattr(Path, "unlink", deny)
        with pytest.raises(PermissionError, match=locked.stem):
            bn.cache_data.clear()
    assert memos(tmp_path) == [locked.name]


def test_other_process_clears_an_in_progress_write(tmp_path, monkeypatch):
    folder = tmp_path / "cache"
    option("blitnoi.cache.persistDir", str(folder))
    replace = Path.replace

    def before_commit(source, target):
        subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; from blitnoi import _caching as c; "
                    "c._disk_cache_dir = lambda: sys.argv[1]; c._clear_disk_entries()"
                ),
                str(folder),
            ],
            check=True,
            timeout=30,
        )
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", before_commit)
    _caching._DiskCacheStorage("a" * 32).set("b" * 32, b"entry")
    assert not list(folder.iterdir())
