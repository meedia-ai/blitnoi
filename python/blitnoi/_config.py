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
# Parts adapted from Streamlit 1.66's `streamlit.config` and
# `streamlit.runtime.app_session` for Blitnoï.
"""Streamlit's configuration, with its options and rules as of 1.66.

Options come, from the lowest precedence to the highest, from their
defaults, from the `.streamlit/config.toml` files of the user, of the
working directory and of the script's directory, from environment variables
such as `STREAMLIT_SERVER_PORT`, and from the flags of `blitnoi run`. The
server takes its options when it starts; browsers get the client options
and the theme with each run, which `st.set_option` can change.
"""

from __future__ import annotations

import copy
import logging
import os
import re
import sys
import threading
import tomllib
from collections.abc import Collection
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from blitnoi import _blitnoi, _config_extensions, _json
from blitnoi._config_options import OPTIONS as _STREAMLIT_OPTIONS
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidThemeError,
    StreamlitInvalidThemeOptionError,
    StreamlitInvalidThemeSectionError,
)

_LOGGER = logging.getLogger(__name__)

# The defaults Blitnoï does not take from Streamlit, which change what goes
# on the wire and nothing an app or its browser sees
# (docs/compatibility.md):
#
# - The browser keeps the elements of 1,000 encoded bytes or more, not of
#   10,000, and gets references to them at the next runs: a rerun of a
#   dashboard that changes nothing sends a fifth of the bytes, for 34 bytes
#   more per kept element on the way up. Below 1,000 the references cost
#   more than they save.
# - The WebSocket is compressed for the browsers that offer it, which
#   divides what a rerun sends by three to eight. A browser on the server's
#   own machine, which has no network to spare, is compressed for only when
#   the option is set, not by this default.
_OWN_DEFAULTS: dict[str, Any] = {
    "global.minCachedMessageSize": 1000.0,
    "server.enableWebsocketCompression": True,
}

# Streamlit's options, with those defaults, then Blitnoï's own, under
# `blitnoi.`.
OPTIONS = {
    **_STREAMLIT_OPTIONS,
    **{
        key: (default, *_STREAMLIT_OPTIONS[key][1:])
        for key, default in _OWN_DEFAULTS.items()
    },
    **_config_extensions.OPTIONS,
}

# Where an option was set, as Streamlit names the places.
_DEFAULT_DEFINITION = "<default>"
_USER_DEFINED = "<user defined>"
_DEFINED_BY_FLAG = "command-line argument or environment variable"
_DEFINED_BY_ENV_VAR = "environment variable"
_CONFIG_FILE_SCOPES = ("global", "project", "script")
_THEME_CATEGORIES = ("sidebar", "light", "dark")
_MAX_THEME_FILE_SIZE_BYTES = 1024 * 1024
# Theme options that do not map to a protobuf field of the same name.
_SPECIAL_THEME_OPTIONS = frozenset(
    {
        "base",
        "font",
        "fontFaces",
        "codeFont",
        "headingFont",
        "headingFontSizes",
        "headingFontWeights",
        "chartCategoricalColors",
        "chartSequentialColors",
        "chartDivergingColors",
    }
)
# The theme's page paddings (Streamlit 1.66, #17350), strings in the message.
_PADDING_THEME_OPTIONS = frozenset({"paddingTop", "paddingBottom"})
# Config.ToolbarMode numbers.
_TOOLBAR_MODES = {"auto": 0, "developer": 1, "viewer": 2, "minimal": 3}
# Config.ShowErrorLinks numbers.
_SHOW_ERROR_LINKS = {"auto": 1, "true": 2, "false": 3}
# What click, which parses Streamlit's flags, takes as booleans.
_TRUE_STRINGS = frozenset({"1", "true", "t", "yes", "y", "on"})
_FALSE_STRINGS = frozenset({"0", "false", "f", "no", "n", "off"})
_FONT_FACE_FIELDS = {
    "url": "url",
    "family": "family",
    "weight_range": "weight_range",
    "weightRange": "weight_range",
    "style": "style",
    "unicode_range": "unicode_range",
    "unicodeRange": "unicode_range",
}

_lock = threading.RLock()
_values: dict[str, Any] = {}
_where: dict[str, str] = {}
# Whether the config files were read: by `blitnoi run`, or else the first
# time an option is used, as Streamlit reads them.
_loaded = False


def _reset(script_path: str | None = None) -> None:
    _values.clear()
    _where.clear()
    for key, (default, *_) in OPTIONS.items():
        _values[key] = copy.deepcopy(default)
        _where[key] = _DEFAULT_DEFINITION
    # Streamlit computes this default: the secrets.toml files next to the
    # config files.
    _values["secrets.files"] = config_files(script_path, "secrets.toml")


# Reading and setting options.

# Streamlit's default `server.cookieSecret`: random, once per process.
_generated_cookie_secret: str | None = None


def generated_cookie_secret() -> str:
    """The process's random cookie secret, made the first time it is read,
    as Streamlit's default `server.cookieSecret` is."""
    global _generated_cookie_secret  # noqa: PLW0603
    with _lock:
        if _generated_cookie_secret is None:
            import secrets  # noqa: PLC0415

            _generated_cookie_secret = secrets.token_hex()
        return _generated_cookie_secret


def _rich_installed() -> bool:
    import importlib.util  # noqa: PLC0415

    return importlib.util.find_spec("rich") is not None


# The options whose default Streamlit computes when they are read, as its
# `_get_val_func`s do; Blitnoï is never a development install of Streamlit.
_COMPUTED: dict[str, Any] = {
    "global.developmentMode": lambda: False,
    "logger.level": lambda: "debug" if get_option("global.developmentMode") else "info",
    "logger.messageFormat": lambda: (
        "%(asctime)s %(levelname) -7s %(name)s: %(message)s"
        if get_option("global.developmentMode")
        else "%(asctime)s %(message)s"
    ),
    "logger.enableRich": _rich_installed,
    "server.cookieSecret": generated_cookie_secret,
    "server.headless": lambda: (
        sys.platform.startswith(("linux", "freebsd", "openbsd", "netbsd"))
        and not os.getenv("DISPLAY")
        and not os.getenv("WAYLAND_DISPLAY")
    ),
    "browser.serverPort": lambda: int(get_option("server.port")),
}


def is_default(key: str) -> bool:
    """Whether nothing set the option: no file, flag, environment variable
    or call."""
    _ensure_loaded()
    with _lock:
        return _where.get(key) == _DEFAULT_DEFINITION


def get_option(key: str) -> Any:
    _ensure_loaded()
    with _lock:
        if key not in _values:
            raise RuntimeError(f'Config key "{key}" not defined.')
        compute = _COMPUTED.get(key)
        if compute is not None and _where.get(key) == _DEFAULT_DEFINITION:
            return compute()
        return _values[key]


def is_manually_set(key: str) -> bool:
    """Whether the user set an option, rather than leaving its default."""
    _ensure_loaded()
    with _lock:
        return _where.get(key, _DEFAULT_DEFINITION) != _DEFAULT_DEFINITION


def set_in_code(key: str) -> bool:
    """Whether code set an option, as a test does, rather than a config
    file, the environment, a flag, or its default."""
    _ensure_loaded()
    with _lock:
        where = _where.get(key, _DEFAULT_DEFINITION)
    return where not in (
        _DEFAULT_DEFINITION,
        _DEFINED_BY_ENV_VAR,
        _DEFINED_BY_FLAG,
    ) and not where.endswith(".toml")


def set_option(key: str, value: Any) -> None:
    """`st.set_option`: sets one of the options a script may set."""
    try:
        scriptable = OPTIONS[key][2]
    except KeyError as error:
        raise StreamlitAPIException(
            f"Unrecognized config option: {key}",
            error_id="unrecognized-config-option",
        ) from error
    if not scriptable:
        raise StreamlitAPIException(
            f"{key} cannot be set on the fly. Set as command line option, e.g. "
            f"streamlit run script.py --{key}, or in config.toml instead.",
            error_id="config-option-not-scriptable",
        )
    _ensure_loaded()
    with _lock:
        _set_option(key, value, _USER_DEFINED)
    push_client_settings()


# As Streamlit's st.set_option, which Python's errors name.
set_option.__qualname__ = "set_user_option"


def get_options_for_section(section: str) -> dict[str, Any]:
    """The options of a section, such as "theme.sidebar", by their names."""
    _ensure_loaded()
    with _lock:
        options = {}
        for key in _values:
            option_section, name = key.rsplit(".", 1)
            if option_section == section:
                options[name] = get_option(key)
        return options


def _set_option(key: str, value: Any, where_defined: str) -> None:
    if key in _config_extensions.REMOVED:
        raise _config_extensions.removed(key, where_defined)
    if key not in _values:
        _LOGGER.warning(
            '"%s" is not a valid config option. If you previously had this config '
            "option set, it may have been removed.",
            key,
        )
        return
    _values[key] = value
    _where[key] = where_defined


# Loading.


def load(script_path: str | None, flags: dict[str, Any]) -> list[str]:
    """Loads the options, from their defaults up to `flags`, the options of
    the command line and of environment variables; returns the config files
    it looked for."""
    global _loaded
    with _lock:
        _loaded = True
        _reset(script_path)
        return _read(script_path, flags)


def _ensure_loaded() -> None:
    """Without `blitnoi run`, as in `AppTest`, Streamlit reads the config
    files the first time an option is used: the user's and those of the
    current directory. They go over the values already set."""
    global _loaded
    if _loaded:
        return
    with _lock:
        if not _loaded:
            _loaded = True
            _read(None, {})


def _read(script_path: str | None, flags: dict[str, Any]) -> list[str]:
    """Reads the config files, the environment variables and `flags` over the
    current values; returns the files it looked for."""
    files = config_files(script_path)
    for filename in files:
        if Path(filename).exists():
            _update_config_with_toml(
                Path(filename).read_text(encoding="utf-8"), filename
            )
    # Sensitive options, such as tokens, only come from files and
    # environment variables, never from flags.
    # The others come from both, for an app no command line starts, such as an
    # `st.App` an ASGI server runs, too (Streamlit 1.69, #18176). A value of
    # the wrong type is left out and logged here; `validate_env_vars` refuses
    # it at startup.
    for key, (_, _, _, sensitive, _, env_var) in OPTIONS.items():
        raw = os.environ.get(env_var)
        if sensitive:
            if raw is not None:
                _set_option(key, raw, _DEFINED_BY_ENV_VAR)
        elif raw and key not in flags:
            try:
                value = _convert_env_var_value(key, raw)
            except ValueError as error:
                _LOGGER.error(  # noqa: TRY400 (the message says it all)
                    "Invalid environment variable, not applying it: %s", error
                )
                continue
            # Blanks alone, for an option of several values, are none.
            if value != ():
                _set_option(key, value, _DEFINED_BY_ENV_VAR)
    for key, value in flags.items():
        _set_option(key, value, _DEFINED_BY_FLAG)
    _process_theme_inheritance(files)
    _check_max_cache_data_size()
    _check_xsrf_cookie()
    return files


def _check_max_cache_data_size() -> None:
    """As Streamlit 1.67 checks it when it parses the config: a wrong
    `server.maxCacheDataSize` is a config error, rather than a failure when
    the server starts."""
    from blitnoi import _byte_util  # noqa: PLC0415 (import cycle)

    try:
        _byte_util.config_max_cache_data_size_to_bytes(
            _values.get("server.maxCacheDataSize")
        )
    except StreamlitAPIException as exc:
        raise RuntimeError(str(exc)) from exc


def _check_xsrf_cookie() -> None:
    """Streamlit's checks of the XSRF cookie's options, when it parses the
    config: `server.xsrfCookieSameSite` is one of its three values, and
    `server.xsrfCookiePartitioned` a bool that asks for `SameSite=None`
    (Streamlit 1.68, #17886). A value that is not a string or a bool is
    refused rather than read as one."""
    same_site = _values.get("server.xsrfCookieSameSite")
    if not isinstance(same_site, str) or same_site.lower() not in {
        "lax",
        "strict",
        "none",
    }:
        raise RuntimeError(
            "Invalid value for config option server.xsrfCookieSameSite: "
            f'"{same_site}". '
            'Valid values are "lax", "strict", and "none".'
        )
    partitioned = _values.get("server.xsrfCookiePartitioned")
    if not isinstance(partitioned, bool):
        raise RuntimeError(  # noqa: TRY004 (Streamlit's error)
            "Invalid value for config option server.xsrfCookiePartitioned: "
            f'"{partitioned}". Valid values are true and false.'
        )
    if partitioned and same_site.lower() != "none":
        raise RuntimeError(
            "The config option 'server.xsrfCookiePartitioned=true' requires "
            "'server.xsrfCookieSameSite=\"none\"'. Browsers never send a Lax "
            "or Strict cookie in a cross-site context, so a partitioned cookie "
            "would have no effect."
        )


def config_files(script_path: str | None, file_name: str = "config.toml") -> list[str]:
    """The config files, or the secrets files, read in this order: later
    ones win."""
    files = [
        os.path.join(os.path.expanduser("~"), ".streamlit", file_name),
        os.path.join(os.getcwd(), ".streamlit", file_name),
    ]
    if script_path is not None:
        script_dir = os.path.dirname(os.path.abspath(script_path))
        script_level = os.path.join(script_dir, ".streamlit", file_name)
        if script_level not in files:
            files.append(script_level)
    return files


def _update_config_with_toml(raw_toml: str, where_defined: str) -> None:
    try:
        parsed = tomllib.loads(raw_toml)
    except tomllib.TOMLDecodeError as error:
        # Streamlit logs this and goes on with the defaults; a file that set
        # `blitnoi.auth.required` would then serve the app without its gate.
        # The command stops instead.
        raise StreamlitAPIException(
            f"The config file {where_defined} cannot be read: {error}. Fix its "
            "syntax, then try again.",
            error_id="config-toml-invalid",
        ) from None

    def process_section(section_path: str, section_data: dict[str, Any]) -> None:
        for name, value in section_data.items():
            option_name = f"{section_path}.{name}"
            if section_path.startswith("theme") and name in _THEME_CATEGORIES:
                if not _is_valid_theme_section(option_name):
                    raise StreamlitInvalidThemeSectionError(option_name)
                process_section(option_name, value)
            elif section_path == "blitnoi" and isinstance(value, dict):
                # Blitnoï's options are in [blitnoi.<section>] tables.
                process_section(option_name, value)
            else:
                _set_option(option_name, _maybe_read_env_variable(value), where_defined)

    for section, options in parsed.items():
        process_section(section, options)


def _is_valid_theme_section(section_path: str) -> bool:
    """theme.sidebar, theme.light, theme.dark, and the sidebars of the last
    two are the theme's sections."""
    parts = section_path.split(".")
    if len(parts) == 2:
        return parts[1] in _THEME_CATEGORIES
    if len(parts) == 3:
        return parts[1] in {"light", "dark"} and parts[2] == "sidebar"
    return False


def _maybe_read_env_variable(value: Any) -> Any:
    """The value of the environment variable `foo` for "env:foo"."""
    if isinstance(value, str) and value.startswith("env:"):
        var_name = value[len("env:") :]
        env_var = os.environ.get(var_name)
        if env_var is None:
            _LOGGER.error("No environment variable called %s", var_name)
        else:
            return _maybe_convert_to_number(env_var)
    return value


def _maybe_convert_to_number(value: Any) -> Any:
    for convert in (int, float):
        try:
            return convert(value)
        except Exception:  # noqa: BLE001, S110 (not a number)
            pass
    return value


def options_from_command_line(args: list[str]) -> tuple[dict[str, Any], list[str]]:
    """The config options that `blitnoi run`'s flags and environment variables
    set, typed as Streamlit's command line types them; and the arguments that
    are not config options.

    Raises ValueError for a value of the wrong type, and SystemExit for a
    sensitive option given as a flag, as Streamlit does.
    """
    flags: dict[str, Any] = {}
    rest: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            rest.extend(args[index:])
            break
        name, equals, value = arg[2:].partition("=")
        if arg.startswith("--") and name in _config_extensions.REMOVED:
            raise _config_extensions.removed(name, "a command-line flag")
        if not arg.startswith("--") or name not in OPTIONS:
            rest.append(arg)
            index += 1
            continue
        if not equals:
            if index + 1 >= len(args):
                raise ValueError(f"Option '--{name}' requires an argument.")
            index += 1
            value = args[index]
        _, _, _, sensitive, multiple, env_var = OPTIONS[name]
        if sensitive:
            raise SystemExit(
                f"Setting {name!r} option using the CLI flag is not allowed. Set "
                "this option in the configuration file or environment variable: "
                f"{env_var!r}"
            )
        converted = _convert_flag_value(name, value)
        if multiple:
            flags[name] = (*flags.get(name, ()), converted)
        else:
            flags[name] = converted
        index += 1
    _refuse_removed_env_vars()
    for key, (_, _, _, sensitive, _, env_var) in OPTIONS.items():
        # As click reads them, an empty variable is one that is not set.
        raw = os.environ.get(env_var)
        if key in flags or sensitive or not raw:
            continue
        value = _convert_env_var_value(key, raw)
        if value != ():
            flags[key] = value
    return flags, rest


def _refuse_removed_env_vars() -> None:
    for key in _config_extensions.REMOVED:
        if (name := _config_extensions.env_var(key)) in os.environ:
            raise _config_extensions.removed(key, f"the environment variable {name}")


def validate_env_vars(overridden: Collection[str] = ()) -> None:
    """Refuses the first environment variable whose value its option cannot
    take, as `blitnoi run` does; not those of the options in `overridden` or
    already set by a flag, over which it has no effect.

    Raises:
        ValueError: what `blitnoi run` prints.
    """
    _refuse_removed_env_vars()
    for key, (_, _, _, sensitive, _, env_var) in OPTIONS.items():
        raw = os.environ.get(env_var)
        if raw and not sensitive and key not in overridden:
            with _lock:
                by_flag = _where.get(key) == _DEFINED_BY_FLAG
            if not by_flag:
                _convert_env_var_value(key, raw)


def _convert_env_var_value(key: str, raw: str) -> Any:
    """The value of an option's environment variable, typed as Streamlit's
    command line types it; a ValueError names the variable."""
    _, _, _, _, multiple, env_var = OPTIONS[key]
    source = f"'--{key}' (env var: '{env_var}')"
    if multiple:
        return tuple(_convert_flag_value(key, part, source) for part in raw.split())
    return _convert_flag_value(key, raw, source)


def _convert_flag_value(key: str, raw: str, source: str | None = None) -> Any:
    source = source or f"'--{key}'"
    option_type = OPTIONS[key][1]
    if option_type is bool:
        lowered = raw.strip().lower()
        if lowered in _TRUE_STRINGS:
            return True
        if lowered in _FALSE_STRINGS:
            return False
        raise ValueError(f"Invalid value for {source}: {raw!r} is not a valid boolean.")
    if option_type in (int, float):
        try:
            return option_type(raw)
        except ValueError:
            kind = "integer" if option_type is int else "float"
            raise ValueError(
                f"Invalid value for {source}: {raw!r} is not a valid {kind}."
            ) from None
    return raw


# Themes that inherit from a theme file.


def _process_theme_inheritance(config_files: list[str]) -> None:
    """With a `theme.base` naming a theme file or URL, the options of that
    theme, below those of the config files, flags and environment."""
    base = _values.get("theme.base")
    if base is None or base in {"light", "dark"}:
        return
    try:
        theme_file = _load_theme_file(base)
        file_base = theme_file.get("theme", {}).get("base")
        if file_base and file_base not in {"light", "dark"}:
            raise StreamlitInvalidThemeError(  # noqa: TRY301 (the except below re-raises it)
                f"Theme file {base} cannot reference another theme file in its base "
                "property. Only 'light' and 'dark' are allowed in referenced theme "
                "files."
            )
        merged = _deep_merge(theme_file, {"theme": _current_theme_config()})
        theme_keys = [
            key for key in _values if key.startswith("theme.") and key != "theme.base"
        ]
        high_precedence = {
            key: (_values[key], _where[key])
            for key in theme_keys
            if _where[key] in {_DEFINED_BY_ENV_VAR, _DEFINED_BY_FLAG}
        }
        from_config_files = {}
        for key in theme_keys:
            label = _config_file_label(_where[key], config_files)
            if label is not None:
                from_config_files[key] = (_values[key], label)
        for key in theme_keys:
            _set_option(key, None, "reset for theme inheritance")
        if file_base:
            _set_option("theme.base", file_base, f"base theme file: {base}")
        else:
            _set_option("theme.base", "light", "default light theme")
        _set_theme_options(merged.get("theme", {}), "theme", f"base theme file: {base}")
        for key, (value, where_defined) in (
            *from_config_files.items(),
            *high_precedence.items(),
        ):
            _set_option(key, value, where_defined)
    except (StreamlitInvalidThemeError, FileNotFoundError):
        raise
    except Exception as error:
        _LOGGER.exception("Error processing theme inheritance")
        raise StreamlitInvalidThemeError(
            f"Failed to process theme inheritance from {base}: {error}"
        ) from error


def _config_file_label(where_defined: str, config_files: list[str]) -> str | None:
    for index, path in enumerate(config_files):
        if where_defined == path:
            if index < len(_CONFIG_FILE_SCOPES):
                return f"config.toml ({_CONFIG_FILE_SCOPES[index]}): {path}"
            return f"config.toml: {path}"
    return None


def _current_theme_config() -> dict[str, Any]:
    """The theme options set, but for the base, nested by section."""
    options: dict[str, Any] = {}
    for key, value in _values.items():
        if not key.startswith("theme.") or value is None:
            continue
        parts = key.split(".")[1:]
        if parts == ["base"]:
            continue
        target = options
        for part in parts[:-1]:
            target = target.setdefault(part, {})
        target[parts[-1]] = value
    return options


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _set_theme_options(options: dict[str, Any], prefix: str, source: str) -> None:
    for name, value in options.items():
        if name == "base" and prefix == "theme":
            continue
        key = f"{prefix}.{name}"
        if isinstance(value, dict):
            _set_theme_options(value, key, source)
        else:
            _set_option(key, value, source)


def _load_theme_file(path_or_url: str) -> dict[str, Any]:
    import urllib.error  # noqa: PLC0415 (slow to import; themes come from files, mostly)
    import urllib.request  # noqa: PLC0415

    try:
        if _is_http_url(path_or_url):
            with urllib.request.urlopen(path_or_url, timeout=30) as response:  # noqa: S310
                content = response.read().decode("utf-8")
        else:
            if not os.path.isabs(path_or_url):
                path_or_url = os.path.join(os.getcwd(), path_or_url)
            if not Path(path_or_url).exists():
                raise FileNotFoundError(f"Theme file not found: {path_or_url}")  # noqa: TRY301 (the except below re-raises it)
            content = Path(path_or_url).read_text(encoding="utf-8")
        size = len(content.encode("utf-8"))
        if size > _MAX_THEME_FILE_SIZE_BYTES:
            raise StreamlitInvalidThemeError(  # noqa: TRY301 (the except below re-raises it)
                f"Theme file {path_or_url} is too large ({size:,} bytes). Maximum "
                f"allowed size is {_MAX_THEME_FILE_SIZE_BYTES:,} bytes (1MB). Theme "
                "files should contain only configuration options, not large data."
            )
        parsed = tomllib.loads(content)
        if "theme" not in parsed:
            raise StreamlitInvalidThemeSectionError(  # noqa: TRY301 (the except below re-raises it)
                f"Theme file {path_or_url} must contain a [theme] section"
            )
        return _validate_theme_file(parsed, path_or_url)
    except (StreamlitInvalidThemeError, FileNotFoundError):
        raise
    except urllib.error.URLError as error:
        raise StreamlitInvalidThemeError(
            f"Could not load theme file from URL {path_or_url}: {error}"
        ) from error
    except Exception as error:
        raise StreamlitInvalidThemeError(
            f"Error loading theme file {path_or_url}: {error}"
        ) from error


def _validate_theme_file(content: dict[str, Any], source: str) -> dict[str, Any]:
    """The theme file without the options Streamlit does not know, which it
    warns about."""
    main_options = {
        key.split(".")[1]
        for key in OPTIONS
        if key.count(".") == 1 and key[:6] == "theme."
    }
    section_options = {
        key.split(".")[2] for key in OPTIONS if key.startswith("theme.sidebar.")
    }
    filtered = copy.deepcopy(content)
    filtered_theme = filtered.get("theme", {})
    for name, value in content["theme"].items():
        if isinstance(value, dict):
            if name not in _THEME_CATEGORIES:
                raise StreamlitInvalidThemeSectionError(name, source)
            filtered_theme[name] = {}
            _validate_theme_section(
                value,
                name,
                source,
                section_options,
                filtered_theme[name],
                allow_sidebar=name in {"light", "dark"},
            )
        elif name not in main_options:
            _warn_invalid_theme_option(name, source, main_options, "theme")
            filtered_theme.pop(name, None)
        elif "color" in name.lower():
            _check_color_value(value, f"theme.{name}")
    return filtered


def _validate_theme_section(
    section: dict[str, Any],
    path: str,
    source: str,
    valid_options: set[str],
    filtered: dict[str, Any],
    allow_sidebar: bool,
) -> None:
    for name, value in section.items():
        if isinstance(value, dict):
            if not allow_sidebar or name != "sidebar":
                raise StreamlitInvalidThemeSectionError(f"theme.{path}.{name}", source)
            filtered.setdefault(name, {})
            _validate_theme_section(
                value, f"{path}.{name}", source, valid_options, filtered[name], False
            )
        elif name not in valid_options:
            _warn_invalid_theme_option(name, source, valid_options, path)
            filtered.pop(name, None)
        else:
            filtered[name] = value
            if "color" in f"theme.{path}.{name}".lower():
                _check_color_value(value, f"theme.{path}.{name}")


def _warn_invalid_theme_option(
    name: str, source: str, valid_options: set[str], section: str
) -> None:
    full_name = f"theme.{name}" if section == "theme" else f"theme.{section}.{name}"
    listed = "\n".join(f"  • {option}" for option in sorted(valid_options))
    _LOGGER.warning(
        "Theme file %s contains invalid theme option: '%s'.\n\nValid '%s' options "
        "are:\n%s",
        source,
        full_name,
        section,
        listed,
    )


def _check_color_value(value: Any, name: str) -> None:
    colors = value if isinstance(value, list) else [value]
    if isinstance(value, list) and not value:
        raise StreamlitInvalidThemeOptionError(
            f"Theme option '{name}' cannot be an empty array"
        )
    for index, color in enumerate(colors):
        label = f"{name}[{index}]" if isinstance(value, list) else name
        if not isinstance(color, str):
            raise StreamlitInvalidThemeOptionError(
                f"Theme option '{label}' must be a string"
                + (" or array of strings" if not isinstance(value, list) else "")
                + f", got {type(color).__name__}: {color}"
            )
        if not color.strip():
            raise StreamlitInvalidThemeOptionError(
                f"Theme option '{label}' cannot be empty"
            )
        stripped = color.strip()
        if not (
            (stripped.startswith("#") and stripped[1:].isalnum())
            or stripped.startswith(("rgb(", "rgba("))
        ):
            _LOGGER.warning(
                "Theme option '%s' may be an invalid color: %s. Expected formats: "
                "hex, rgb, and rgba colors",
                label,
                stripped,
            )


def _is_http_url(url: str) -> bool:
    try:
        result = urlparse(str(url))
    except ValueError:
        return False
    return result.scheme in {"http", "https"} and bool(result.netloc)


# What browsers get.


def push_client_settings() -> None:
    """Hands the client options and the theme to the server, which sends
    them to browsers with each run."""
    _blitnoi.set_client_config(_json.dumps(client_config()))
    theme = custom_theme()
    _blitnoi.set_custom_theme(None if theme is None else _json.dumps(theme))


def client_config() -> dict[str, Any]:
    """The fields of the `Config` message browsers get."""
    from blitnoi import _app  # noqa: PLC0415 (import cycle)

    return {
        # Blitnoï apps send no usage statistics, whatever
        # browser.gatherUsageStats says.
        "gather_usage_stats": False,
        "max_cached_message_age": get_option("global.maxCachedMessageAge"),
        # The source of a callable entrypoint is not watched: no "Auto rerun".
        "allow_run_on_save": not _app.serves_callable()
        and bool(get_option("server.allowRunOnSave")),
        "hide_top_bar": bool(get_option("ui.hideTopBar")),
        "hide_sidebar_nav": get_option("client.showSidebarNavigation") is False,
        "toolbar_mode": _toolbar_mode(),
        "show_error_links": _show_error_links(),
        "disable_data_export": bool(get_option("client.disableDataExport")),
    }


def _toolbar_mode() -> int:
    value = get_option("client.toolbarMode")
    mode = _TOOLBAR_MODES.get(str(value).lower())
    if mode is None:
        raise ValueError(
            "Config 'client.toolbarMode' expects to have one of the following "
            f"values: {', '.join(_TOOLBAR_MODES)}. Current value: {value}"
        )
    return mode


def _show_error_links() -> int:
    value = get_option("client.showErrorLinks")
    if value is True or value is False:
        return _SHOW_ERROR_LINKS[str(value).lower()]
    if value not in _SHOW_ERROR_LINKS:
        raise ValueError(
            "Config 'client.showErrorLinks' expects to have one of the following "
            f"values: {', '.join(_SHOW_ERROR_LINKS)}. Current value: {value}"
        )
    return _SHOW_ERROR_LINKS[value]


def error_details_shown() -> tuple[bool, bool, bool]:
    """Whether uncaught exceptions show their message, their stack trace and
    their type, as `client.showErrorDetails` allows."""
    value = get_option("client.showErrorDetails")
    show_message = value == "full" or value in {"true", "True", True}
    show_trace = (
        show_message or value == "stacktrace" or value in {"false", "False", False}
    )
    show_type = show_trace or value == "type"
    return show_message, show_trace, show_type


def custom_theme() -> dict[str, Any] | None:
    """The fields of the `CustomThemeConfig` message browsers get, by
    protobuf field name; None without theme options."""
    theme = _theme_message("theme") or {}
    for category in _THEME_CATEGORIES:
        section = _theme_message(f"theme.{category}") or {}
        if category != "sidebar":
            sidebar = _theme_message(f"theme.{category}.sidebar")
            if sidebar:
                section["sidebar"] = sidebar
        if section:
            theme[category] = section
    return theme or None


def _theme_message(section: str) -> dict[str, Any] | None:
    options = get_options_for_section(section)
    if all(value is None for value in options.values()):
        return None
    message: dict[str, Any] = {}
    for name, value in options.items():
        if name in _SPECIAL_THEME_OPTIONS or value is None:
            continue
        # As in Streamlit 1.66, an unquoted TOML number for a padding, which
        # the message's string field cannot take, is left out with a warning
        # rather than stopping the session.
        if name in _PADDING_THEME_OPTIONS and not isinstance(value, str):
            _LOGGER.warning(
                'Theme option %s.%s must be a quoted string (for example "0" or '
                '"1rem"), got %r. Ignoring.',
                section,
                name,
                value,
            )
            continue
        message[_to_snake_case(name)] = value
    base = options.get("base")
    if base is not None:
        if base not in {"light", "dark"}:
            _LOGGER.warning(
                '"%s" is an invalid value for theme.base. Allowed values include %s. '
                'Setting theme.base to "light".',
                base,
                ["light", "dark"],
            )
        else:
            message["base"] = 0 if base == "light" else 1
    _add_fonts(message, options, section)
    _add_font_faces(message, options.get("fontFaces"))
    _add_heading_font_sizes(message, options.get("headingFontSizes"))
    _add_heading_font_weights(message, options.get("headingFontWeights"))
    _add_chart_colors(message, options, "chartCategoricalColors", None)
    _add_chart_colors(message, options, "chartSequentialColors", 10)
    _add_chart_colors(message, options, "chartDivergingColors", 10)
    return message


def _to_snake_case(camel_case: str) -> str:
    snake = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", camel_case)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", snake).lower()


def _add_fonts(message: dict[str, Any], options: dict[str, Any], section: str) -> None:
    """The fonts of the theme; "Name:URL" also names where to load them."""
    for option, field in (
        ("font", "body_font"),
        ("codeFont", "code_font"),
        ("headingFont", "heading_font"),
    ):
        name, source_url = _parse_font_config(options.get(option), option)
        if name:
            message[field] = name
        if source_url:
            config_name = option if section == "theme" else f"{option}-sidebar"
            message.setdefault("font_sources", []).append(
                {"config_name": config_name, "source_url": source_url}
            )


def _parse_font_config(font_config: Any, property_name: str) -> tuple[str, str | None]:
    if not font_config:
        return "", None
    font_config = font_config.strip()
    if ":" not in font_config:
        return font_config, None
    name, source_url = (part.strip() for part in font_config.split(":", 1))
    if source_url.count("family=") > 1:
        raise StreamlitInvalidThemeOptionError(
            f"The source URL specified in the {property_name} property of "
            "config.toml contains multiple fonts. Please specify only one font in "
            "the source URL."
        )
    if _is_http_url(source_url):
        if not name:
            raise StreamlitInvalidThemeOptionError(
                "A font family name is required when specifying a source URL for "
                f"the {property_name} property in config.toml."
            )
        return name, source_url
    return name, None


def _add_font_faces(message: dict[str, Any], font_faces: Any) -> None:
    if isinstance(font_faces, str):
        try:
            font_faces = _json.loads(font_faces)
        except Exception as error:
            _LOGGER.warning(
                "Failed to parse the theme.fontFaces config option with json.loads: "
                "%s.",
                font_faces,
                exc_info=error,
            )
            font_faces = None
    if font_faces is None:
        return
    faces = []
    for font_face in font_faces:
        try:
            faces.append(_font_face(font_face))
        except Exception as error:
            _LOGGER.warning(
                "Failed to parse the theme.fontFaces config option: %s.",
                font_face,
                exc_info=error,
            )
    if faces:
        message["font_faces"] = faces


def _font_face(font_face: Any) -> dict[str, str]:
    """A FontFace message's fields, as protobuf's ParseDict reads them."""
    if not isinstance(font_face, dict):
        raise TypeError(f"expected a table, got {type(font_face).__name__}")
    font_face = dict(font_face)
    # Older configs name the weight "weight", and may give a number.
    if "weight" in font_face:
        font_face.setdefault("weight_range", font_face["weight"])
        del font_face["weight"]
    if "weight_range" in font_face and not isinstance(font_face["weight_range"], str):
        font_face["weight_range"] = str(font_face["weight_range"])
    fields = {}
    for key, value in font_face.items():
        field = _FONT_FACE_FIELDS.get(key)
        if field is None:
            raise ValueError(f'FontFace has no field named "{key}"')
        if not isinstance(value, str):
            raise TypeError(f"FontFace.{field} must be a string")
        fields[field] = value
    return fields


def _add_heading_font_sizes(message: dict[str, Any], sizes: Any) -> None:
    if isinstance(sizes, str):
        sizes = sizes.strip().lower()
        if sizes.endswith(("px", "rem")):
            sizes = [sizes] * 6
        else:
            try:
                sizes = _json.loads(sizes)
            except Exception as error:
                _LOGGER.warning(
                    "Failed to parse the theme.headingFontSizes config option with "
                    "json.loads: %s.",
                    sizes,
                    exc_info=error,
                )
                sizes = None
    if sizes is None:
        return
    if not sizes or len(sizes) > 6:
        raise ValueError(
            "Config theme.headingFontSizes should have 1-6 values corresponding to "
            f"h1-h6, but got {len(sizes)}"
        )
    message["heading_font_sizes"] = _valid_items(sizes, str, "headingFontSizes")


def _add_heading_font_weights(message: dict[str, Any], weights: Any) -> None:
    if isinstance(weights, str):
        try:
            weights = _json.loads(weights)
        except Exception as error:
            _LOGGER.warning(
                "Failed to parse the theme.headingFontWeights config option with "
                "json.loads: %s.",
                weights,
                exc_info=error,
            )
            weights = None
    if isinstance(weights, int):
        message["heading_font_weights"] = [weights] * 6
    elif isinstance(weights, list):
        if not weights or len(weights) > 6:
            raise ValueError(
                "Config theme.headingFontWeights should have 1-6 values "
                f"corresponding to h1-h6, but got {len(weights)}"
            )
        padded = weights[:6] + [600] * (6 - len(weights))
        message["heading_font_weights"] = _valid_items(
            padded, int, "headingFontWeights"
        )


def _add_chart_colors(
    message: dict[str, Any],
    options: dict[str, Any],
    key: str,
    required_length: int | None,
) -> None:
    colors = options.get(key)
    if isinstance(colors, str):
        try:
            colors = _json.loads(colors)
        except _json.JSONDecodeError as error:
            _LOGGER.warning(
                "Failed to parse the theme.%s config option: %s.",
                key,
                colors,
                exc_info=error,
            )
            colors = None
    if colors is None:
        return
    if required_length is not None and len(colors) != required_length:
        _LOGGER.error(
            "Config theme.%s should have %s color values, but got %s. Defaulting "
            "to Streamlit's default colors.",
            key,
            required_length,
            len(colors),
        )
        return
    valid = _valid_items(colors, str, key)
    if valid:
        message[_to_snake_case(key)] = valid


def _valid_items(items: list[Any], item_type: type, key: str) -> list[Any]:
    """The items a protobuf repeated field of this type takes; the others
    are logged, as protobuf refuses them."""
    valid = []
    for item in items:
        if isinstance(item, item_type) and not (
            item_type is int and isinstance(item, bool)
        ):
            valid.append(item)
        else:
            _LOGGER.warning(
                "Failed to parse the theme.%s config option: %s.", key, item
            )
    return valid


# The defaults, until `load` reads the config.
_reset()
