# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Streamlit's configuration, in-process."""

import logging

import pytest

import blitnoi as bn
from blitnoi import _config
from blitnoi.errors import StreamlitAPIException, StreamlitInvalidThemeSectionError


@pytest.fixture(autouse=True)
def default_options():
    yield
    _config.load(None, {})


def test_flags_are_typed_and_environment_variables_fill_in(monkeypatch):
    monkeypatch.setenv("STREAMLIT_SERVER_HEADLESS", "yes")
    monkeypatch.setenv("STREAMLIT_SERVER_PORT", "9000")

    flags, rest = _config.options_from_command_line(
        [
            "run",
            "--server.port",
            "8600",
            "app.py",
            "--client.showErrorDetails=none",
            "--",
            "--server.port",
            "1",
        ]
    )

    assert flags["server.port"] == 8600
    assert flags["client.showErrorDetails"] == "none"
    assert flags["server.headless"] is True
    assert rest == ["run", "app.py", "--", "--server.port", "1"]


@pytest.mark.parametrize(
    ("variable", "key", "raw", "value"),
    [
        ("STREAMLIT_SERVER_MAX_UPLOAD_SIZE", "server.maxUploadSize", "300", 300),
        ("STREAMLIT_SERVER_RUN_ON_SAVE", "server.runOnSave", "yes", True),
        ("STREAMLIT_SERVER_ENABLE_XSRF_PROTECTION", "server.enableXsrfProtection",
         "0", False),
        ("STREAMLIT_SERVER_FILE_WATCHER_TYPE", "server.fileWatcherType", "none",
         "none"),
        ("STREAMLIT_SERVER_FOLDER_WATCH_LIST", "server.folderWatchList", "/a  /b",
         ("/a", "/b")),
        # Sensitive: the text as it is.
        ("STREAMLIT_SERVER_COOKIE_SECRET", "server.cookieSecret", "12345", "12345"),
        # Blitnoï's own options too.
        ("STREAMLIT_BLITNOI_USERS_HASH_TIME", "blitnoi.users.hashTime", "4", 4),
    ],
)  # fmt: skip
def test_an_environment_variable_is_typed_without_a_command_line(
    monkeypatch, variable, key, raw, value
):
    """Streamlit 1.69 (#18176): for an `st.App` an ASGI server runs."""
    monkeypatch.setenv(variable, raw)

    _config.load(None, {})

    assert _config.get_option(key) == value
    assert _config._where[key] == _config._DEFINED_BY_ENV_VAR


def test_environment_variables_go_between_files_and_flags(tmp_path, monkeypatch):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        "[server]\nmaxUploadSize = 700\n", encoding="utf-8"
    )
    monkeypatch.setenv("STREAMLIT_SERVER_MAX_UPLOAD_SIZE", "300")
    script = str(tmp_path / "app.py")

    _config.load(script, {})
    assert _config.get_option("server.maxUploadSize") == 300
    _config.load(script, {"server.maxUploadSize": 900})
    assert _config.get_option("server.maxUploadSize") == 900

    # An empty one is not set.
    monkeypatch.setenv("STREAMLIT_SERVER_MAX_UPLOAD_SIZE", "")
    _config.load(script, {})
    assert _config.get_option("server.maxUploadSize") == 700


def test_a_wrong_environment_variable_is_logged_and_left_out(monkeypatch, caplog):
    monkeypatch.setenv("STREAMLIT_SERVER_MAX_UPLOAD_SIZE", "abc")

    _config.load(None, {})

    assert _config.get_option("server.maxUploadSize") == 200
    [record] = caplog.records
    assert "STREAMLIT_SERVER_MAX_UPLOAD_SIZE" in record.getMessage()
    assert "not a valid integer" in record.getMessage()

    # One a flag overrides is not read.
    caplog.clear()
    _config.load(None, {"server.maxUploadSize": 900})
    assert caplog.records == []


def test_environment_variables_are_validated_at_startup(monkeypatch):
    monkeypatch.setenv("STREAMLIT_SERVER_RUN_ON_SAVE", "")
    monkeypatch.setenv("STREAMLIT_SERVER_COOKIE_SECRET", "not-validated")
    _config.validate_env_vars()

    monkeypatch.setenv("STREAMLIT_SERVER_RUN_ON_SAVE", "maybe")
    with pytest.raises(ValueError, match="STREAMLIT_SERVER_RUN_ON_SAVE"):
        _config.validate_env_vars()
    _config.validate_env_vars({"server.runOnSave"})
    _config.load(None, {"server.runOnSave": True})
    _config.validate_env_vars()


def test_bad_flags_are_refused():
    with pytest.raises(ValueError, match="is not a valid boolean"):
        _config.options_from_command_line(["--server.headless", "maybe"])
    with pytest.raises(ValueError, match="is not a valid integer"):
        _config.options_from_command_line(["--server.port", "x"])
    with pytest.raises(SystemExit, match="STREAMLIT_SERVER_COOKIE_SECRET"):
        _config.options_from_command_line(["--server.cookieSecret", "secret"])


def test_config_files_then_flags(tmp_path, monkeypatch, caplog):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        "[server]\nport = 8700\nmaxUploadSize = 10\nnope = 1\n"
        '[theme]\nprimaryColor = "env:COLOR"\n[theme.dark.sidebar]\ntextColor = "#fff"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("COLOR", "#123456")

    with caplog.at_level(logging.WARNING):
        _config.load(str(tmp_path / "app.py"), {"server.port": 8800})

    assert _config.get_option("server.port") == 8800
    assert _config.get_option("server.maxUploadSize") == 10
    assert _config.get_option("theme.primaryColor") == "#123456"
    assert '"server.nope" is not a valid config option' in caplog.text
    assert _config.custom_theme() == {
        "primary_color": "#123456",
        "dark": {"sidebar": {"text_color": "#fff"}},
    }


def test_a_config_file_that_cannot_be_read_stops_the_command(tmp_path):
    import subprocess
    import sys

    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        "[blitnoi.auth]\nrequired = true\nproviders = [password\n", encoding="utf-8"
    )

    # Rather than going on with the defaults, without the gate the file asked
    # for.
    with pytest.raises(StreamlitAPIException) as raised:
        _config.load(str(tmp_path / "app.py"), {})
    assert raised.value.error_id == "config-toml-invalid"
    assert "config.toml cannot be read" in str(raised.value)

    result = subprocess.run(
        [sys.executable, "-m", "blitnoi", "config", "show"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 2
    assert "Error: The config file" in result.stderr
    assert "Fix its syntax" in result.stderr


def test_theme_sections_are_checked(tmp_path):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[theme.sidebar.dark]\nprimaryColor = "#fff"\n', encoding="utf-8"
    )

    with pytest.raises(
        StreamlitInvalidThemeSectionError, match=r"theme\.sidebar\.dark"
    ):
        _config.load(str(tmp_path / "app.py"), {})


def test_themes_can_inherit_from_a_theme_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "base.toml").write_text(
        '[theme]\nbase = "dark"\nprimaryColor = "#aaaaaa"\ntextColor = "#bbbbbb"\n',
        encoding="utf-8",
    )
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[theme]\nbase = "base.toml"\ntextColor = "#cccccc"\n', encoding="utf-8"
    )

    _config.load(None, {})

    assert _config.get_option("theme.base") == "dark"
    assert _config.get_option("theme.primaryColor") == "#aaaaaa"
    assert _config.get_option("theme.textColor") == "#cccccc"


def test_only_client_options_can_be_set_by_scripts():
    _config.set_option("client.toolbarMode", "minimal")

    assert _config.get_option("client.toolbarMode") == "minimal"
    assert _config.client_config()["toolbar_mode"] == 3
    with pytest.raises(StreamlitAPIException, match="cannot be set on the fly"):
        _config.set_option("server.port", 1)
    with pytest.raises(StreamlitAPIException, match="Unrecognized config option"):
        _config.set_option("nope.nope", 1)
    with pytest.raises(RuntimeError, match=r'Config key "nope\.nope" not defined\.'):
        _config.get_option("nope.nope")


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("full", (True, True, True)),
        (True, (True, True, True)),
        ("stacktrace", (False, True, True)),
        ("False", (False, True, True)),
        ("type", (False, False, True)),
        ("none", (False, False, False)),
    ],
)
def test_error_details(value, shown):
    _config.set_option("client.showErrorDetails", value)

    assert _config.error_details_shown() == shown


def test_two_defaults_are_blitnoi_s_own():
    # What goes on the wire, and nothing an app sees
    # (docs/compatibility.md): every other default is Streamlit's.
    streamlit_config = pytest.importorskip("streamlit.config")
    from blitnoi import _config_options

    own = {
        "global.minCachedMessageSize": (1000.0, 10000.0),
        "server.enableWebsocketCompression": (True, False),
    }
    for key, (blitnoi_default, streamlit_default) in own.items():
        assert bn.get_option(key) == blitnoi_default
        assert streamlit_config.get_option(key) == streamlit_default
        assert _config.is_default(key)
    assert {
        key
        for key, option in _config_options.OPTIONS.items()
        if _config.OPTIONS[key] != option
    } == set(own)

    # Set, even to its default, the option is no longer a default: a
    # browser beside the server is then compressed for too.
    _config._set_option("server.enableWebsocketCompression", True, "config.toml")
    assert not _config.is_default("server.enableWebsocketCompression")


# The options whose default Streamlit computes when they are read.
COMPUTED_DEFAULTS = [
    "global.developmentMode",
    "logger.level",
    "logger.messageFormat",
    "logger.enableRich",
    "server.headless",
    "browser.serverPort",
]


@pytest.mark.parametrize("key", COMPUTED_DEFAULTS)
def test_a_computed_default_is_streamlit_s(key):
    streamlit_config = pytest.importorskip("streamlit.config")

    assert bn.get_option(key) == streamlit_config.get_option(key)


def test_the_server_port_s_browser_port_follows_it():
    _config._set_option("server.port", 9001, "flag")

    assert bn.get_option("browser.serverPort") == 9001
    _config._set_option("browser.serverPort", 443, "flag")
    assert bn.get_option("browser.serverPort") == 443


def test_the_cookie_secret_is_random_and_kept_by_the_process():
    secret = bn.get_option("server.cookieSecret")

    assert len(secret) == 64
    assert bn.get_option("server.cookieSecret") == secret
    _config._set_option("server.cookieSecret", "mine", "flag")
    assert bn.get_option("server.cookieSecret") == "mine"


# The XSRF cookie's options, checked as Streamlit 1.68 checks them (#17886).


def _xsrf_config(tmp_path, body):
    (tmp_path / ".streamlit").mkdir(exist_ok=True)
    (tmp_path / ".streamlit" / "config.toml").write_text(
        f"[server]\n{body}\n", encoding="utf-8"
    )
    _config.load(str(tmp_path / "app.py"), {})


def test_xsrf_cookie_partitioned_is_off_by_default(tmp_path):
    _xsrf_config(tmp_path, "")
    assert _config.get_option("server.xsrfCookiePartitioned") is False


def test_xsrf_cookie_partitioned_goes_with_same_site_none(tmp_path):
    _xsrf_config(tmp_path, 'xsrfCookieSameSite = "none"\nxsrfCookiePartitioned = true')
    assert _config.get_option("server.xsrfCookiePartitioned") is True


@pytest.mark.parametrize("same_site", ["lax", "strict"])
def test_xsrf_cookie_partitioned_requires_same_site_none(tmp_path, same_site):
    with pytest.raises(
        RuntimeError, match=r"server.xsrfCookiePartitioned=true' requires"
    ):
        _xsrf_config(
            tmp_path,
            f'xsrfCookieSameSite = "{same_site}"\nxsrfCookiePartitioned = true',
        )


def test_xsrf_cookie_partitioned_is_a_bool(tmp_path):
    with pytest.raises(
        RuntimeError,
        match=r"Invalid value for config option server.xsrfCookiePartitioned",
    ):
        _xsrf_config(
            tmp_path, 'xsrfCookieSameSite = "none"\nxsrfCookiePartitioned = "yes"'
        )


@pytest.mark.parametrize("same_site", ['"sometimes"', "1"])
def test_xsrf_cookie_same_site_is_one_of_three(tmp_path, same_site):
    with pytest.raises(
        RuntimeError, match=r'Valid values are "lax", "strict", and "none"'
    ):
        _xsrf_config(tmp_path, f"xsrfCookieSameSite = {same_site}")


def test_the_server_gets_the_partitioned_cookie(tmp_path, monkeypatch, caplog):
    from blitnoi import cli

    monkeypatch.chdir(tmp_path)
    _xsrf_config(tmp_path, 'xsrfCookieSameSite = "none"\nxsrfCookiePartitioned = true')

    with caplog.at_level(logging.WARNING, logger="blitnoi.cli"):
        http = cli._http_options("app.py", 8501)

    assert http["xsrf_cookie_same_site"] == "None"
    assert http["xsrf_cookie_partitioned"] is True
    # Streamlit's warning: SameSite=None marks the cookie Secure.
    assert "must be served over HTTPS" in caplog.text


def test_same_site_none_without_xsrf_protection_is_warned_of(
    tmp_path, monkeypatch, caplog
):
    from blitnoi import cli

    monkeypatch.chdir(tmp_path)
    _xsrf_config(tmp_path, 'xsrfCookieSameSite = "none"\nenableXsrfProtection = false')

    with caplog.at_level(logging.WARNING, logger="blitnoi.cli"):
        http = cli._http_options("app.py", 8501)

    assert http["xsrf_cookie_partitioned"] is False
    assert "has no effect because XSRF protection is disabled" in caplog.text
