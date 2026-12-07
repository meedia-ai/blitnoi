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
def fresh(monkeypatch):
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


def test_cache_clear_removes_the_configured_folder_and_says_so(tmp_path):
    folder = tmp_path / "persist"
    folder.mkdir()
    (folder / "f-k.memo").write_bytes(b"x")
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
    assert f"Cleared the persistent cache in {folder}." in result.stdout
    assert not folder.exists()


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
