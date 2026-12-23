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
# `lib/tests/streamlit/runtime/secrets_test.py` for Blitnoï.
"""Secrets, in-process."""

import os
import sys

import pytest

from blitnoi import _config, _secrets, _watcher
from blitnoi._secrets import AttrDict, Secrets
from blitnoi.errors import StreamlitSecretNotFoundError


@pytest.fixture
def secrets_files(monkeypatch):
    def use(*paths):
        monkeypatch.setitem(_config._values, "secrets.files", [str(p) for p in paths])
        return Secrets()

    return use


def test_later_files_win_and_scalars_become_environment_variables(
    tmp_path, secrets_files, monkeypatch
):
    first = tmp_path / "first.toml"
    first.write_text('a = "1"\nb = "2"\n[t]\nx = 1\n', encoding="utf-8")
    second = tmp_path / "second.toml"
    second.write_text('b = "3"\n', encoding="utf-8")
    monkeypatch.delenv("a", raising=False)
    monkeypatch.delenv("b", raising=False)

    secrets = secrets_files(first, second, tmp_path / "missing.toml")

    assert secrets["b"] == "3"
    assert secrets.t.x == 1
    # The secret's own name, which is lowercase.
    assert os.environ["a"] == "1"  # noqa: SIM112
    assert "t" not in os.environ


def test_directories_hold_one_folder_per_secret(tmp_path, secrets_files):
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "key").write_text(" k \n", encoding="utf-8")
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "user").write_text("u", encoding="utf-8")
    (tmp_path / "db" / "password").write_text("p", encoding="utf-8")

    secrets = secrets_files(tmp_path)

    assert secrets["api"] == "k"
    assert secrets.db.to_dict() == {"user": "u", "password": "p"}


def test_missing_secrets(tmp_path, secrets_files):
    secrets = secrets_files(tmp_path / "missing.toml")

    assert not secrets.load_if_toml_exists()
    with pytest.raises(StreamlitSecretNotFoundError, match="No secrets found"):
        secrets["x"]
    with pytest.raises(AttributeError, match=r'st\.secrets has no attribute "x"'):
        secrets.x  # noqa: B018 (the access is the test)


def test_programmatic_secrets_are_checked(tmp_path, secrets_files):
    secrets = secrets_files(tmp_path / "missing.toml")

    secrets.merge_programmatic_secrets({"k": {"v": [1, "two"]}})

    assert secrets.k.v == [1, "two"]
    with pytest.raises(TypeError, match="Unsupported type 'bytes'"):
        secrets.merge_programmatic_secrets({"k": b"x"})


def test_tables_are_read_only():
    table = AttrDict({"a": {"b": 1}})

    assert table.a.b == 1
    with pytest.raises(TypeError, match="attribute assignment"):
        table.a = 2
    with pytest.raises(TypeError, match="item assignment"):
        table["a"] = 2  # type: ignore[assignment]
    with pytest.raises(TypeError, match="item deletion"):
        del table["a"]  # type: ignore[arg-type]


def test_secrets_are_read_only(tmp_path, secrets_files):
    """Streamlit 1.66 (#17460): writes and deletions raise, and are type
    errors."""
    path = tmp_path / "secrets.toml"
    path.write_text('a = "1"\n', encoding="utf-8")
    secrets = secrets_files(path)

    with pytest.raises(TypeError, match="item assignment"):
        secrets["a"] = "2"  # type: ignore[index]
    with pytest.raises(TypeError, match="item deletion"):
        del secrets["a"]  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="attribute assignment"):
        secrets.a = "2"
    assert secrets["a"] == "1"


def test_startup_logs_a_malformed_file_and_goes_on(tmp_path, secrets_files, caplog):
    """Streamlit 1.66 (#17428): the probe stays silent, and the server's
    startup logs the parser's message, once, without a traceback."""
    path = tmp_path / "secrets.toml"
    path.write_text("SMTP_PORT = ---\n", encoding="utf-8")
    secrets = secrets_files(path)

    assert not secrets.load_if_toml_exists()
    with caplog.at_level("ERROR", logger="blitnoi._secrets"):
        secrets.load_at_startup()
    [record] = caplog.records
    assert record.getMessage().startswith(
        f"Failed to load secrets: Error parsing secrets file at {path}"
    )
    assert record.exc_info is None
    with pytest.raises(StreamlitSecretNotFoundError, match="Error parsing"):
        secrets["SMTP_PORT"]


def test_startup_is_silent_without_secrets(tmp_path, secrets_files, caplog):
    secrets = secrets_files(tmp_path / "missing.toml")

    with caplog.at_level("ERROR", logger="blitnoi._secrets"):
        secrets.load_at_startup()
    assert not caplog.records


# Directory secrets that rotate (Streamlit 1.68, #17944).


class _Watches:
    """The watcher's polling, recorded instead of run in its thread: a poll
    checks every watch, in the order they were made."""

    def __init__(self) -> None:
        self.watches: list[_watcher._Watch] = []

    def watch(self, path, on_changed, glob_pattern=None, *, allow_nonexistent=False):
        self.watches.append(
            _watcher._Watch(
                path, on_changed, glob_pattern, allow_nonexistent=allow_nonexistent
            )
        )

    def paths(self, *, files_only: bool = True) -> list[str]:
        return [w.path for w in self.watches if not (files_only and w.is_directory)]

    def poll(self) -> None:
        for watch in list(self.watches):
            watch.check()


@pytest.fixture
def watches(monkeypatch):
    recorded = _Watches()
    monkeypatch.setattr(_watcher, "_poller", recorded)
    return recorded


@pytest.fixture
def polled_secrets(secrets_files, watches, monkeypatch):
    """Secrets read from a directory through recorded watches; the change
    signals they send, and the polling."""
    monkeypatch.setitem(_config._values, "server.fileWatcherType", "poll")
    notified = []
    monkeypatch.setattr(
        _secrets._blitnoi, "notify_source_changed", lambda hashes: notified.append(1)
    )

    def use(secret_root):
        secrets = secrets_files(secret_root)
        changes = []
        secrets.file_change_listener.connect(
            lambda *_: changes.append("changed"), weak=False
        )
        return secrets, changes, watches.poll

    return use


def _rotate_secret_file(field, value):
    """Replaces a secret file as platforms do: a file written beside the
    secret's folder, renamed over it, with a later time."""
    mtime = (field.stat().st_mtime if field.exists() else 0) + 10
    tmp = field.parent.parent / f".tmp-{field.parent.name}"
    tmp.write_text(value, encoding="utf-8")
    os.utime(tmp, (mtime, mtime))
    tmp.replace(field)


def _write_kubelet_secret_volume(volume, files, stamp):
    """Writes files as kubelet updates a secret volume: into a new
    `..<timestamp>` folder, then swaps the `..data` link to it. The keys are
    links into `..data`."""
    data_dir = volume / f"..{stamp}"
    data_dir.mkdir(parents=True)
    for name, value in files.items():
        (data_dir / name).write_text(value, encoding="utf-8")
    tmp_link = volume / "..data_tmp"
    tmp_link.symlink_to(data_dir.name)
    tmp_link.replace(volume / "..data")
    for name in files:
        if not (volume / name).is_symlink():
            (volume / name).symlink_to(f"..data/{name}")


@pytest.mark.skipif(sys.platform == "win32", reason="a kubelet volume's links")
def test_kubelet_entries_are_no_secrets(tmp_path):
    """Kubelet's `..data` and `..<timestamp>` entries are skipped, where
    single-dot keys, such as `.dockerconfigjson`, are secrets."""
    root = tmp_path / "secret_root"
    _write_kubelet_secret_volume(
        root / "api_key", {"secret_string": "v1"}, "2026_01_01_00_00_00.1"
    )
    _write_kubelet_secret_volume(
        root / "regcred", {".dockerconfigjson": "{}"}, "2026_01_01_00_00_00.2"
    )
    (root / ".dotted_secret").mkdir()
    (root / ".dotted_secret" / "value").write_text("kept", encoding="utf-8")

    mapping, found = Secrets()._parse_directory(str(root))

    assert found is True
    assert mapping == {"api_key": "v1", "regcred": "{}", ".dotted_secret": "kept"}


def _projected_volume(tmp_path):
    """One projected volume, its items mapped to `<secret>/<field>`, which
    puts kubelet's `..` folders at the top of the secrets directory."""
    volume = tmp_path / "secrets"
    data_dir = volume / "..2026_01_01_00_00_00.1"
    (data_dir / "api_key").mkdir(parents=True)
    (data_dir / "api_key" / "secret_string").write_text("v1", encoding="utf-8")
    (volume / "..data").symlink_to(data_dir.name)
    (volume / "api_key").symlink_to("..data/api_key")
    return volume


@pytest.mark.skipif(sys.platform == "win32", reason="a kubelet volume's links")
def test_kubelet_entries_of_a_projected_volume_are_no_secrets(tmp_path):
    mapping, found = Secrets()._parse_directory(str(_projected_volume(tmp_path)))

    assert found is True
    assert mapping == {"api_key": "v1"}


@pytest.mark.skipif(sys.platform == "win32", reason="a kubelet volume's links")
def test_a_projected_volume_watches_only_secret_files(tmp_path, secrets_files, watches):
    volume = _projected_volume(tmp_path)
    secrets = secrets_files(volume)

    assert secrets["api_key"] == "v1"
    assert watches.paths() == [str(volume / "api_key" / "secret_string")]


def test_each_secret_file_is_watched(tmp_path, secrets_files, watches):
    """A rotated value is read again though the directory itself does not
    change; a file that is removed later stays watched."""
    for folder, files in {"login": ("username", "password"), "token": ("t",)}.items():
        (tmp_path / folder).mkdir()
        for name in files:
            (tmp_path / folder / name).write_text(name, encoding="utf-8")
    secrets = secrets_files(tmp_path)

    assert secrets["token"] == "t"
    assert sorted(watches.paths()) == sorted(
        str(tmp_path / folder / name)
        for folder, name in (
            ("login", "username"),
            ("login", "password"),
            ("token", "t"),
        )
    )
    assert all(
        w.allow_nonexistent and w.on_changed == secrets._on_secrets_changed
        for w in watches.watches
        if not w.is_directory
    )
    # The directory itself, for secrets added or removed.
    assert watches.paths(files_only=False)[0] == str(tmp_path)


def test_a_reload_watches_the_files_of_a_secret_added(tmp_path, secrets_files, watches):
    (tmp_path / "token").mkdir()
    (tmp_path / "token" / "t").write_text("t", encoding="utf-8")
    secrets = secrets_files(tmp_path)
    assert secrets["token"] == "t"
    assert len(watches.paths()) == 1

    new_file = tmp_path / "new_secret" / "value"
    new_file.parent.mkdir()
    new_file.write_text("fresh", encoding="utf-8")
    secrets._on_secrets_changed(str(tmp_path))

    assert secrets["new_secret"] == "fresh"
    assert watches.paths() == [str(tmp_path / "token" / "t"), str(new_file)]


def test_a_file_that_cannot_be_watched_is_tried_at_the_next_reload(
    tmp_path, secrets_files, monkeypatch
):
    for name in ("bad", "good"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "value").write_text(name, encoding="utf-8")
    bad = str(tmp_path / "bad" / "value")
    tried = []

    def watch_path(path, on_changed, glob_pattern=None, *, allow_nonexistent=False):
        tried.append(path)
        return path != bad

    monkeypatch.setattr(_watcher, "watch_path", watch_path)
    secrets = secrets_files(tmp_path)

    assert secrets["good"] == "good"
    assert secrets._watched_directory_secret_files == {str(tmp_path / "good" / "value")}
    secrets._on_secrets_changed(str(tmp_path))
    assert tried.count(bad) == 2


def test_a_rotated_secret_file_is_read_again(tmp_path, polled_secrets):
    """Through the polling watches: a rotated file reloads the value and
    sends one signal, an identical rewrite none, and a removed file stays
    watched, so its return is seen."""
    root = tmp_path / "secrets"
    field = root / "rotated_api_key" / "secret_string"
    field.parent.mkdir(parents=True)
    field.write_text("v1", encoding="utf-8")
    (root / "other_secret").mkdir()
    (root / "other_secret" / "value").write_text("unchanged", encoding="utf-8")
    secrets, changes, poll = polled_secrets(root)
    assert secrets["rotated_api_key"] == "v1"

    _rotate_secret_file(field, "v2")
    poll()
    assert secrets["rotated_api_key"] == "v2"
    assert changes == ["changed"]

    _rotate_secret_file(field, "v2")
    poll()
    assert changes == ["changed"]

    field.unlink()
    poll()
    assert secrets["rotated_api_key"] == {}
    assert changes == ["changed", "changed"]

    _rotate_secret_file(field, "v3")
    poll()
    assert secrets["rotated_api_key"] == "v3"
    assert secrets["other_secret"] == "unchanged"
    assert changes == ["changed", "changed", "changed"]


def test_removing_the_last_secret_file_keeps_watching(tmp_path, polled_secrets):
    """The reload fails, which the app sees when it reads the secrets, and
    the watch goes on: the file restored is read again."""
    field = tmp_path / "secrets" / "only_secret" / "secret_string"
    field.parent.mkdir(parents=True)
    field.write_text("v1", encoding="utf-8")
    secrets, changes, poll = polled_secrets(tmp_path / "secrets")
    assert secrets["only_secret"] == "v1"

    field.unlink()
    poll()
    assert changes == []
    with pytest.raises(StreamlitSecretNotFoundError):
        secrets["only_secret"]

    _rotate_secret_file(field, "v2")
    poll()
    assert secrets["only_secret"] == "v2"
    assert changes == ["changed"]


def test_an_unreadable_secrets_directory_keeps_watching(
    tmp_path, polled_secrets, monkeypatch
):
    field = tmp_path / "secrets" / "api_key" / "secret_string"
    field.parent.mkdir(parents=True)
    field.write_text("v1", encoding="utf-8")
    secrets, changes, poll = polled_secrets(tmp_path / "secrets")
    assert secrets["api_key"] == "v1"

    _rotate_secret_file(field, "v2")
    with monkeypatch.context() as patched:
        patched.setattr(
            Secrets,
            "_parse_directory",
            lambda self, path: (_ for _ in ()).throw(PermissionError("denied")),
        )
        poll()
    assert changes == []

    _rotate_secret_file(field, "v3")
    poll()
    assert secrets["api_key"] == "v3"
    assert changes == ["changed"]


def test_a_secret_of_several_files_rotated_signals_once(tmp_path, polled_secrets):
    root = tmp_path / "secrets"
    fields = {name: root / "db" / name for name in ("username", "password")}
    fields["username"].parent.mkdir(parents=True)
    for name, field in fields.items():
        field.write_text(f"{name}1", encoding="utf-8")
    secrets, changes, poll = polled_secrets(root)
    assert secrets["db"] == {"username": "username1", "password": "password1"}

    for name, field in fields.items():
        _rotate_secret_file(field, f"{name}2")
    poll()
    assert secrets["db"] == {"username": "username2", "password": "password2"}
    assert changes == ["changed"]


@pytest.mark.skipif(sys.platform == "win32", reason="a kubelet volume's links")
def test_a_kubelet_update_is_seen_through_the_key_link(tmp_path):
    """The watch of a key link sees kubelet's update: the link leads to the
    new file, whose time and content differ."""
    volume = tmp_path / "secrets" / "api_key"
    _write_kubelet_secret_volume(
        volume, {"secret_string": "v1"}, "2026_01_01_00_00_00.1"
    )
    changed = []
    watch = _watcher._Watch(
        str(volume / "secret_string"), changed.append, None, allow_nonexistent=True
    )
    before = watch.modification_time

    _write_kubelet_secret_volume(
        volume, {"secret_string": "v2"}, "2026_01_01_00_01_00.2"
    )
    new_file = volume / "..2026_01_01_00_01_00.2" / "secret_string"
    os.utime(new_file, (before + 10, before + 10))
    watch.check()

    assert changed == [str(volume / "secret_string")]


@pytest.mark.parametrize("watcher_type", ["poll", "none"])
def test_sessions_learn_of_a_change_unless_file_watching_is_off(
    tmp_path, secrets_files, watches, monkeypatch, watcher_type
):
    """Streamlit 1.68 (#18087): with `server.fileWatcherType = "none"`,
    sessions do not listen to the secrets, which connections still do."""
    monkeypatch.setitem(_config._values, "server.fileWatcherType", watcher_type)
    notified = []
    monkeypatch.setattr(
        _secrets._blitnoi, "notify_source_changed", lambda hashes: notified.append(1)
    )
    path = tmp_path / "secrets.toml"
    path.write_text('a = "1"\n', encoding="utf-8")
    secrets = secrets_files(path)
    changes = []
    secrets.file_change_listener.connect(lambda *_: changes.append(1), weak=False)
    assert secrets["a"] == "1"

    path.write_text('a = "2"\n', encoding="utf-8")
    secrets._on_secrets_changed(str(path))

    assert changes == [1]
    assert notified == ([] if watcher_type == "none" else [1])
