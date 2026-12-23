# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`streamlit.config`'s functions to read and set options, which apps use
beyond `st.get_option` and `st.set_option`."""

from dataclasses import dataclass
from typing import Any

from blitnoi import _config


def get_option(key: str) -> Any:
    """Return the current value of a given Streamlit configuration option."""
    return _config.get_option(key)


def set_option(
    key: str, value: Any, where_defined: str = _config._USER_DEFINED
) -> None:
    """Set config option.

    Unlike `st.set_option`, any option can be set, as with Streamlit's
    `config.set_option`.
    """
    _config._ensure_loaded()
    with _config._lock:
        _config._set_option(key, value, where_defined)


def get_options_for_section(section: str) -> dict[str, Any]:
    """The options of a section, such as "theme.sidebar", by their names."""
    return _config.get_options_for_section(section)


def get_where_defined(key: str) -> str:
    """Indicate where (e.g. in which file) this option was defined."""
    _config._ensure_loaded()
    with _config._lock:
        if key not in _config._values:
            msg = f'Config key "{key}" not defined.'
            raise RuntimeError(msg)
        return _config._where.get(key, _config._DEFAULT_DEFINITION)


@dataclass(frozen=True)
class _ConfigOptionView:
    """An option as `get_config_options` gives it: what packages of
    components read of Streamlit's `ConfigOption` (docs/specs/streamlit_imports.md)."""

    key: str
    value: Any
    default_val: Any
    where_defined: str

    @property
    def section(self) -> str:
        return self.key.rsplit(".", 1)[0]

    @property
    def name(self) -> str:
        return self.key.rsplit(".", 1)[1]


def get_config_options(
    force_reparse: bool = False, options_from_flags: dict[str, Any] | None = None
) -> dict[str, _ConfigOptionView]:
    """Every option, by its key, with its value, its default and where it
    was set."""
    from blitnoi._config_extensions import OPTIONS as BLITNOI_OPTIONS  # noqa: PLC0415
    from blitnoi._config_options import OPTIONS  # noqa: PLC0415

    _config._ensure_loaded()
    defaults = {key: entry[0] for key, entry in {**OPTIONS, **BLITNOI_OPTIONS}.items()}
    with _config._lock:
        keys = list(_config._values)
    return {
        key: _ConfigOptionView(
            key=key,
            value=_config.get_option(key),
            default_val=defaults.get(key),
            where_defined=_config._where.get(key, _config._DEFAULT_DEFINITION),
        )
        for key in keys
    }


def is_manually_set(option_name: str) -> bool:
    """Check if a given option was actually defined by the user."""
    return _config.is_manually_set(option_name)


# Streamlit's docstrings, for what Streamlit documents (blitnoi/_docs.py).
from blitnoi import _docs  # noqa: E402

_docs.document(__name__)
