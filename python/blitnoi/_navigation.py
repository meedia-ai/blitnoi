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
# Parts adapted from Streamlit 1.66's `streamlit.navigation.page`,
# `streamlit.source_util` and `streamlit.commands.navigation` for Blitnoï.
"""Multipage apps, with the semantics of Streamlit 1.66: `st.Page`,
`st.navigation`, the `pages/` directory, `st.switch_page` and
`st.page_link`.

The main script runs on every page. `st.navigation` registers the pages and
picks the one the browser asked for, by its hash or its URL path; running
it gives its elements and widgets the page's hash. A `pages/` directory next
to the main script, without `st.navigation`, makes a page of each script in
it, the main script being the default page.
"""

from __future__ import annotations

import hashlib
import inspect
import math
import os
import re
import types
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from blitnoi import _agent_spec, _blitnoi, _config, _docs, _magic
from blitnoi._commands import _check_width, _help_text, _icon
from blitnoi._logo import is_url
from blitnoi._query_params import process_query_params
from blitnoi._state import RerunScript, active_script_hash, current, session_state
from blitnoi.components._registry import is_windows_unc_path
from blitnoi.errors import (
    NoSessionContext,
    StreamlitAPIException,
    StreamlitIncompatibleParametersError,
    StreamlitInvalidParameterTypeError,
    StreamlitMissingRequiredParameterError,
    StreamlitPageNotFoundError,
    StreamlitValueError,
)

if TYPE_CHECKING:
    from blitnoi._delta_generator import DeltaGenerator
    from blitnoi._state import RunContext

_PAGE_FILENAME_REGEX = re.compile(r"([0-9]*)[_ -]*(.*)\.py")
# Navigation.Position numbers.
_HIDDEN, _SIDEBAR, _TOP = 0, 1, 2
_SIDEBAR_ROOT = 1


def _calc_hash(text: str) -> str:
    return hashlib.blake2b(text.encode(), digest_size=16).hexdigest()


class PagesState:
    """What a session knows of its pages, as Streamlit's pages manager: the
    page the browser asked for, the pages `st.navigation` registered, and
    the page the session is on."""

    # Whether the app has a pages/ directory, until st.navigation says
    # otherwise; for the whole process, as in Streamlit.
    uses_pages_directory: bool | None = None

    def __init__(
        self,
        main_script_path: str,
        main_script_hash: str,
        *,
        disable_pages_directory: bool = False,
    ) -> None:
        self.main_script_path = main_script_path
        # A callable entrypoint of `st.App` has no pages/ directory.
        self._disable_pages_directory = disable_pages_directory
        self.main_script_hash = main_script_hash
        self.intended_page_script_hash: str | None = None
        self.intended_page_name: str | None = None
        self.current_page_script_hash = ""
        self.pages: dict[str, dict[str, str]] | None = None
        if not disable_pages_directory and PagesState.uses_pages_directory is None:
            PagesState.uses_pages_directory = (
                self.main_script_parent / "pages"
            ).exists()

    @property
    def is_pages_directory_enabled(self) -> bool:
        """Whether the pages of this session are those of a pages/
        directory."""
        return not self._disable_pages_directory and bool(
            PagesState.uses_pages_directory
        )

    @property
    def main_script_parent(self) -> Path:
        return Path(self.main_script_path).parent

    def set_script_intent(self, page_script_hash: str, page_name: str) -> None:
        self.intended_page_script_hash = page_script_hash
        self.intended_page_name = page_name

    def get_pages(self) -> dict[str, dict[str, str]]:
        if self.pages is not None:
            return dict(self.pages)
        # Before st.navigation ran, the main script is the only page.
        return {
            self.main_script_hash: {
                "page_script_hash": self.intended_page_script_hash or "",
                "page_name": self.intended_page_name or "",
                "icon": "",
                "script_path": self.main_script_path,
            }
        }

    def set_pages_and_resolve(
        self, pages: dict[str, dict[str, str]], fallback_page_hash: str
    ) -> dict[str, str] | None:
        """Registers the pages, which browsers get with the session's next
        runs; returns the page the browser asked for, if any."""
        self.pages = pages
        _blitnoi.set_session_pages(
            [
                (
                    page_script_hash,
                    info["page_name"].replace("_", " "),
                    info["page_name"],
                    info["icon"],
                )
                for page_script_hash, info in pages.items()
            ]
        )
        if self.intended_page_script_hash:
            return pages.get(
                self.intended_page_script_hash, pages.get(fallback_page_hash)
            )
        if self.intended_page_name:
            return next(
                (
                    page
                    for page in pages.values()
                    if page and page["url_pathname"] == self.intended_page_name
                ),
                None,
            )
        return pages.get(fallback_page_hash)

    def set_current_page_script_hash(self, page_script_hash: str) -> None:
        self.current_page_script_hash = page_script_hash


# Page names from file names.


def page_sort_key(script_path: Path) -> tuple[float, str]:
    """Pages of a pages/ directory sort by their leading number, then name."""
    matches = re.findall(_PAGE_FILENAME_REGEX, script_path.name)
    if len(matches) == 0:
        raise ValueError(
            f"{script_path} is not a Python file. This should never happen."
        )
    [(number, label)] = matches
    label = label.lower()
    if number == "":
        return math.inf, label
    return float(number), label


def page_icon_and_name(script_path: Path) -> tuple[str, str]:
    """The icon and name of a page file, such as "🎈" and "plot" for
    `1_🎈_plot.py`."""
    extraction = re.search(_PAGE_FILENAME_REGEX, script_path.name)
    if extraction is None:
        return "", ""
    icon_and_name = re.sub(
        r"[_ ]+", "_", extraction.group(2)
    ).strip() or extraction.group(1)
    return extract_leading_emoji(icon_and_name)


def extract_leading_emoji(text: str) -> tuple[str, str]:
    """The emoji `text` starts with, and the rest, without the separators
    between them."""
    emoji = _blitnoi.leading_emoji(text)
    if not emoji:
        return "", text
    return emoji, re.sub(r"^[_ -]*", "", text[len(emoji) :])


def _sanitize_url_path(title: str) -> str:
    path = re.sub(r"\s+", "_", title.lower())
    path = re.sub(r"[&#?/\\:*\"<>|']", "", path)
    path = path.strip("_")
    return re.sub(r"_+", "_", path)


# st.Page


def _normalize_page_help(help: str | None) -> str:
    """`help` dedented, or "" when it is None or only whitespace."""
    if help is None:
        return ""
    dedented = _help_text(help)
    return dedented if dedented.strip() else ""


def _describe_page_for_url_error(
    page: Page, section_header: str, main_script_parent: Path
) -> str:
    """A page by its source and its place in the navigation, for errors."""
    if page.external_url is not None:
        description = f"external URL `{page.external_url}`"
    elif isinstance(page._page, Path):
        page_path = page._page
        if page_path.is_relative_to(main_script_parent):
            page_path = page_path.relative_to(main_script_parent)
        description = f"`{page_path}`"
    else:
        # Every callable page has a title, while function names can be shared
        # (lambdas, methods) or missing.
        description = f'callable titled "{page.title}"'
    context = []
    if section_header:
        context.append(f'section "{section_header}"')
    if page.visibility == "hidden":
        context.append("hidden")
    if page._default:
        context.append("default page")
    if context:
        description += f" ({', '.join(context)})"
    return description


def _duplicate_url_pathname_error(
    first: tuple[str, Page], second: tuple[str, Page], main_script_parent: Path
) -> StreamlitAPIException:
    """Streamlit 1.67's error for two pages on one URL pathname, naming both."""
    first_section, first_page = first
    second_section, second_page = second
    first_description = _describe_page_for_url_error(
        first_page, first_section, main_script_parent
    )
    second_description = _describe_page_for_url_error(
        second_page, second_section, main_script_parent
    )
    # The default page is served at the app root, but still occupies its
    # inferred or declared pathname.
    default_page_note = (
        " The default page is served at the app root, but it still reserves "
        "this pathname."
        if first_page._default or second_page._default
        else ""
    )
    return StreamlitAPIException(
        f"Two pages resolve to the URL pathname `/{second_page._url_path}`: "
        f"{first_description} and {second_description}. Each page passed to "
        "`st.navigation` needs a unique URL pathname, including pages in "
        "different sections, hidden pages, and external URL pages. Streamlit "
        "infers the pathname from the filename, callable name, or the title of "
        f"an external URL page.{default_page_note} Set a unique `url_path` in "
        "`st.Page` for one of these pages.",
        error_id="navigation-duplicate-url-pathname",
    )


@_docs.extends(
    """
    page : str, Path, or callable
        A page's file may await at top level, and its function may be an
        async function. In a script that awaits at top level, await
        `pg.run()`, which returns a Task; in a plain script, `pg.run()`
        completes the page and returns None.
    """
)
class Page:
    """A page of a multipage app: a script file, a function, or an external
    URL, passed to `st.navigation`.
    """

    _created_outside_run: bool = False

    def __init__(
        self,
        page: str | Path | Callable[[], None],
        *,
        title: str | None = None,
        icon: str | None = None,
        url_path: str | None = None,
        default: bool = False,
        visibility: str = "visible",
        help: str | None = None,
    ) -> None:
        self._default = default
        self._external_url: str | None = None
        # st.navigation sets it on the page it returns.
        self._can_be_called: bool = False
        if visibility not in {"visible", "hidden"}:
            raise StreamlitValueError("visibility", ["visible", "hidden"])
        self._visibility = visibility
        self._help: str = _normalize_page_help(help)
        context = current()
        if context is None:
            self._created_outside_run = True
            return
        if isinstance(page, str) and is_url(page):
            self._init_external(page, title, icon, url_path, default)
            return
        if isinstance(page, (str, Path)):
            _raise_if_unsafe_page_path(
                str(page), error_prefix="Unable to create Page. "
            )
        if isinstance(page, str):
            page = Path(page)
        if isinstance(page, Path):
            path: Path = (context.pages.main_script_parent / page).resolve()
            if not path.is_file():
                raise StreamlitPageNotFoundError(path.name)
            page = path
        inferred_name = ""
        inferred_icon = ""
        if isinstance(page, Path):
            inferred_icon, inferred_name = page_icon_and_name(page)
        elif hasattr(page, "__name__"):
            inferred_name = str(page.__name__)
        elif title is None:
            raise StreamlitMissingRequiredParameterError(
                "title", detail="Streamlit cannot infer a title from this callable."
            )
        self._page: Path | Callable[[], None] | None = page
        self._title: str = title or inferred_name.replace("_", " ")
        if icon is not None:
            _icon(icon)
        self._icon: str = icon or inferred_icon
        if self._title.strip() == "":
            raise StreamlitMissingRequiredParameterError(
                "title",
                detail="It cannot be empty or consist of underscores/spaces only.",
            )
        self._url_path: str = inferred_name
        if url_path is not None:
            stripped = url_path.strip().strip("/")
            if stripped.strip() == "" and not default:
                raise StreamlitMissingRequiredParameterError(
                    "url_path", detail="It can only be empty for the default page."
                )
            self._url_path = stripped
            if "/" in self._url_path:
                raise StreamlitAPIException(
                    "The URL path cannot contain a nested path (e.g. foo/bar).",
                    error_id="page-nested-url-path",
                )
        if self._icon:
            _icon(self._icon)

    def _init_external(
        self,
        url: str,
        title: str | None,
        icon: str | None,
        url_path: str | None,
        default: bool,
    ) -> None:
        if title is None or title.strip() == "":
            raise StreamlitMissingRequiredParameterError(
                "title",
                detail="External URL pages require a non-empty title. Please "
                f"provide a title for the URL: {url}",
            )
        if default:
            raise StreamlitIncompatibleParametersError(
                "page=<external URL>",
                "default=True",
                explanation="External URL pages cannot be set as the default page.",
            )
        self._external_url = url
        self._page = None
        self._title = title
        if icon is not None:
            _icon(icon)
        self._icon = icon or ""
        self._url_path = _sanitize_url_path(title) if url_path is None else url_path
        self._url_path = self._url_path.strip().strip("/")
        if self._url_path == "":
            raise StreamlitMissingRequiredParameterError(
                "url_path",
                detail="Provide a non-empty `url_path`, or omit it and provide a "
                "`title` that can be converted to a valid URL path.",
            )
        if "/" in self._url_path:
            raise StreamlitAPIException(
                "The URL path cannot contain a nested path (e.g. foo/bar).",
                error_id="page-nested-url-path",
            )

    @property
    def title(self) -> str:
        _raise_if_page_created_outside_run(self)
        return self._title

    @property
    def icon(self) -> str:
        _raise_if_page_created_outside_run(self)
        return self._icon

    @property
    def url_path(self) -> str:
        _raise_if_page_created_outside_run(self)
        return "" if self._default else self._url_path

    @property
    def visibility(self) -> str:
        return self._visibility

    @property
    def help(self) -> str:
        """The page's summary, as Markdown; "" when it has none."""
        return self._help

    @property
    def is_external(self) -> bool:
        _raise_if_page_created_outside_run(self, raise_only_in_script_run=True)
        return self._external_url is not None

    @property
    def external_url(self) -> str | None:
        _raise_if_page_created_outside_run(self, raise_only_in_script_run=True)
        return self._external_url

    def run(self) -> Any:
        """Runs the page st.navigation returned, once.

        Blitnoï extension: an async page returns a Task in a running loop.
        Await it before writing elements that should follow the page.
        """
        # The page st.navigation returned without a run does nothing.
        _raise_if_page_created_outside_run(
            self, raise_only_in_script_run=self._can_be_called
        )
        if not self._can_be_called:
            raise StreamlitAPIException(
                "This page cannot be called directly. Only the page returned from "
                "st.navigation can be called once.",
                error_id="page-cannot-be-called-directly",
            )
        self._can_be_called = False
        context = current()
        if self.is_external or context is None:
            return None
        from blitnoi import _async  # noqa: PLC0415 (import cycle)
        from blitnoi._runner import run_body  # noqa: PLC0415 (import cycle)

        with active_script_hash(self._script_hash):
            if isinstance(self._page, Path):
                code = _magic.compile_script(self._page.read_bytes(), str(self._page))
                module = types.ModuleType("__main__")
                module.__dict__["__file__"] = str(self._page)
                # A page script may await at top level, as the app's script
                # may (docs/specs/speci_issue_8488.md, FR-5).
                if code.co_flags & inspect.CO_COROUTINE:
                    returned = eval(code, module.__dict__)  # noqa: S307
                else:
                    run_body(code, module, context.session_id or "")
                    return None
            elif self._page is not None:
                returned = self._page()
            else:
                return None
            if not _async.is_coroutine(returned):
                return None
            # An async page function runs to completion in a plain
            # script, and gives a Task to an async one, which the
            # documentation says to await (FR-12).
            _async.loop_of_run("`st.Page`")
            if _async.running_loop() is None:
                _async.run_now(returned, "`st.Page`")
                return None
            return _async.start(returned, context, "`st.Page`", page_title=self.title)

    @property
    def _script_hash(self) -> str:
        return _calc_hash(self._url_path)


StreamlitPage = Page


def _raise_if_page_created_outside_run(
    page: Page, *, raise_only_in_script_run: bool = False
) -> None:
    """Refuses a page made outside a run, as at the import of a module, which
    has no title, path nor script; with `raise_only_in_script_run`, not where
    there is no run either, as in a plain Python process."""
    if not page._created_outside_run:
        return
    if raise_only_in_script_run and current() is None:
        return
    raise StreamlitAPIException(
        "This `st.Page` object was created outside of a Streamlit script run. "
        "Create `st.Page` objects during a Streamlit script run, not at module "
        "import time. For `st.App(main)`, create them inside `main`.",
        error_id="page-created-outside-script-run",
    )


def _validate_registered_page(page: Page) -> None:
    """Refuses a page that another page registered with st.navigation
    under the same URL path."""
    if page.is_external:
        return
    context = current()
    if context is None:
        return
    registered = context.pages.get_pages().get(page._script_hash)
    if registered is None:
        return
    registered_path = registered.get("script_path", "")
    if isinstance(page._page, Path):
        if str(page._page) != registered_path:
            source = registered_path or "a callable"
            raise StreamlitAPIException(
                f"The page references `{page._page}`, but a different page is "
                "registered with `st.navigation` for URL pathname "
                f"`/{page.url_path}` (`{source}`). Pass the page object returned "
                "by `st.navigation` or re-create the page with the matching source.",
                error_id="page-source-mismatch-file",
            )
    elif callable(page._page) and registered_path:
        raise StreamlitAPIException(
            "The page is a callable, but a file-based page "
            f"(`{registered_path}`) is registered with `st.navigation` for URL "
            f"pathname `/{page.url_path}`. Pass the page object returned by "
            "`st.navigation` or re-create the page with the matching source.",
            error_id="page-source-mismatch-callable",
        )


# st.navigation


def _convert_to_page(page_input: Any) -> Page:
    if isinstance(page_input, Page):
        _raise_if_page_created_outside_run(page_input, raise_only_in_script_run=True)
        return page_input
    if isinstance(page_input, (str, Path)) or callable(page_input):
        return Page(page_input)
    raise StreamlitInvalidParameterTypeError(
        "pages", type(page_input).__name__, ["str", "Path", "callable", "st.Page"]
    )


def navigation(
    pages: Sequence[Any] | Mapping[str, Sequence[Any]],
    *,
    position: str = "sidebar",
    expanded: bool | int = False,
) -> Page:
    if not isinstance(position, str) or position not in {"sidebar", "hidden", "top"}:
        raise StreamlitValueError("position", ["'sidebar'", "'hidden'", "'top'"])
    PagesState.uses_pages_directory = False
    return _navigation(pages, position=position, expanded=expanded)


def _navigation(
    pages: Sequence[Any] | Mapping[str, Sequence[Any]],
    *,
    position: str,
    expanded: bool | int,
) -> Page:
    if isinstance(pages, Sequence):
        nav_sections = {"": [_convert_to_page(page) for page in pages]}
    else:
        nav_sections = {
            section: [_convert_to_page(page) for page in section_pages]
            for section, section_pages in pages.items()
        }
    page_list = [page for section in nav_sections.values() for page in section]
    if not page_list:
        raise StreamlitMissingRequiredParameterError(
            "pages", detail="Provide at least one `st.Page`."
        )
    default_page = None
    for page in page_list:
        if page._default:
            if default_page is not None:
                raise StreamlitAPIException(
                    "Multiple Pages specified with `default=True`. At most one Page "
                    "can be set to default.",
                    error_id="navigation-multiple-default-pages",
                )
            default_page = page
    if default_page is None:
        internal_pages = [page for page in page_list if not page.is_external]
        if not internal_pages:
            raise StreamlitAPIException(
                "At least one non-external page is required. External URL pages "
                "cannot be the default page.",
                error_id="navigation-external-only-pages",
            )
        default_page = internal_pages[0]
        default_page._default = True
    context = current()
    if context is None:
        default_page._can_be_called = True
        return default_page

    page_infos: dict[str, dict[str, str]] = {}
    pages_by_hash: dict[str, tuple[str, Page]] = {}
    for section, section_pages in nav_sections.items():
        for page in section_pages:
            script_hash = page._script_hash
            if script_hash in pages_by_hash:
                raise _duplicate_url_pathname_error(
                    pages_by_hash[script_hash],
                    (section, page),
                    context.pages.main_script_parent.resolve(),
                )
            pages_by_hash[script_hash] = (section, page)
            page_infos[script_hash] = {
                "page_script_hash": script_hash,
                "page_name": page.title,
                "icon": page.icon,
                "script_path": str(page._page) if isinstance(page._page, Path) else "",
                "url_pathname": page.url_path,
                "help": page.help,
            }

    if position == "hidden":
        position_value = _HIDDEN
    elif position == "top":
        position_value = _TOP
    elif _config.get_option("client.showSidebarNavigation") is False:
        position_value = _HIDDEN
    else:
        position_value = _SIDEBAR
    visible_items = None
    if isinstance(expanded, bool):
        expanded_value = expanded
    elif isinstance(expanded, int):
        if expanded < 0:
            raise StreamlitValueError(
                "expanded",
                ["True", "False", "a non-negative integer"],
                detail=f"Provided value: {expanded!r}.",
            )
        expanded_value = False
        if expanded > 0:
            visible_items = expanded
    else:
        raise StreamlitInvalidParameterTypeError(
            "expanded", type(expanded).__name__, ["bool", "int"]
        )
    app_pages = [
        (
            page._script_hash,
            page.title,
            f"emoji:{page.icon}" if _blitnoi.is_emoji(page.icon) else page.icon,
            page._default,
            section,
            page.url_path,
            page._visibility == "hidden",
            page.external_url,
            page.help,
        )
        for section, section_pages in nav_sections.items()
        for page in section_pages
    ]

    found = context.pages.set_pages_and_resolve(
        page_infos, fallback_page_hash=default_page._script_hash
    )
    page_to_return = None
    if found:
        page_to_return = next(
            (
                page
                for page in page_list
                if page._script_hash == found["page_script_hash"]
            ),
            None,
        )
    if page_to_return is not None and page_to_return.is_external:
        page_to_return = None
    if page_to_return is None:
        _blitnoi.page_not_found("")
        page_to_return = default_page
    page_to_return._can_be_called = True
    # The session is on this page; the elements outside it are the main
    # script's.
    context.pages.set_current_page_script_hash(page_to_return._script_hash)
    _blitnoi.set_current_page(page_to_return._script_hash)
    context.script_hash = context.main_script_hash
    _blitnoi.set_active_script_hash(context.main_script_hash)
    _blitnoi.navigation(
        sections=list(nav_sections),
        app_pages=app_pages,
        position=position_value,
        page_script_hash=page_to_return._script_hash,
        expanded=expanded_value,
        visible_items=visible_items,
    )
    return page_to_return


def mpa_v1(main_script_path: str) -> None:
    """Runs an app with a pages/ directory: the main script and each script
    of the directory are the pages, as Streamlit makes them."""
    main_path = Path(main_script_path).resolve()
    pages_folder = main_path.parent / "pages"
    scripts = sorted(
        (
            page
            for page in pages_folder.glob("*.py")
            if page.name.endswith(".py")
            and not page.name.startswith(".")
            and page.name != "__init__.py"
        ),
        key=page_sort_key,
    )
    main_page = Page(main_path, default=True)
    all_pages = [main_page] + [Page(pages_folder / page.name) for page in scripts]
    position = (
        "hidden"
        if _config.get_option("client.showSidebarNavigation") is False
        else "sidebar"
    )
    _navigation(all_pages, position=position, expanded=False).run()


# Moving between pages.


def _main_script_directory(main_script_path: str) -> str:
    return os.path.dirname(
        os.path.normpath(os.path.join(os.getcwd(), main_script_path))
    )


def _raise_if_unsafe_page_path(page_path: str, *, error_prefix: str = "") -> None:
    """Refuses a page path that is unsafe to resolve, before anything touches
    the file system, as Streamlit 1.66 does for st.Page, st.switch_page and
    st.page_link (#17301): null bytes, and on Windows network and device
    paths, whose resolution can open an SMB connection and give away the
    server's NTLM credentials. A drive-absolute path stays allowed."""
    if "\0" in page_path:
        raise StreamlitAPIException(
            f"{error_prefix}Page paths must not contain null bytes.",
            error_id="page-path-contains-null-bytes",
        )
    if os.name == "nt" and is_windows_unc_path(page_path):
        raise StreamlitAPIException(
            f"{error_prefix}Network paths and device paths are not supported. "
            "Use a path relative to the app entrypoint, or a local absolute path "
            r"such as 'C:\app\page.py'.",
            error_id="page-network-path-not-supported",
        )


def _page_from_path(page: str, main_script_directory: str) -> dict[str, str] | None:
    _raise_if_unsafe_page_path(page)
    # Its callers have a run.
    context = cast("RunContext", current())
    requested = os.path.realpath(
        os.path.normpath(os.path.join(main_script_directory, page))
    )
    return next(
        (
            info
            for info in context.pages.get_pages().values()
            if info["script_path"] == requested
        ),
        None,
    )


def switch_page(page: str | Path | Page, *, query_params: Any = None) -> None:
    from blitnoi._fragment import check_not_parallel_worker  # noqa: PLC0415

    check_not_parallel_worker("st.switch_page")
    context = current()
    if context is None:
        raise NoSessionContext
    if isinstance(page, Page):
        _raise_if_page_created_outside_run(page)
        if page.is_external:
            raise StreamlitAPIException(
                "Cannot use st.switch_page with external URL pages. Use st.page_link "
                "instead to create a link to external pages.",
                error_id="switch-page-external-url-not-supported",
            )
        _validate_registered_page(page)
        page_script_hash = page._script_hash
    else:
        if isinstance(page, Path):
            page = str(page)
        directory = _main_script_directory(context.main_script_path)
        found = _page_from_path(page, directory)
        if found is None:
            raise StreamlitPageNotFoundError(
                page=page,
                main_script_directory=directory,
                uses_pages_directory=context.pages.is_pages_directory_enabled,
            )
        page_script_hash = found["page_script_hash"]
    _set_query_params_for_switch(query_params)
    if context.in_callback:
        # As in Streamlit, the callback stops, and the change of page waits
        # for the interaction's other callbacks.
        raise RerunScript(([], False, page_script_hash))
    _blitnoi.request_rerun([], False, page_script_hash)
    raise RerunScript


def _set_query_params_for_switch(new_query_params: Any) -> None:
    """Replaces the unbound parameters ahead of a change of page, as
    Streamlit 1.68 does (#17982): embed parameters and those bound to widgets
    stay, then the caller's apply. The run of the target page drops the
    bindings that do not belong to it."""
    params = session_state().query_params
    if new_query_params is None:
        params.replace_unbound()
        return
    if isinstance(new_query_params, Mapping) or (
        isinstance(new_query_params, Iterable)
        and not isinstance(new_query_params, (str, bytes))
    ):
        params.replace_unbound(new_query_params)
        return
    raise StreamlitInvalidParameterTypeError(
        "query_params",
        type(new_query_params).__name__,
        ["mapping", "iterable of (key, value) pairs"],
    )


def _page_link_agent_props(page: str, fields: dict[str, Any]) -> str | None:
    """Describe a page link for the agent API, from what its proto holds, as
    Streamlit 1.67 does: `page` is the public `url_path` a client navigates
    to, and `query_params` has the shape a navigation request takes."""
    if not _agent_spec.is_recording():
        return None
    from urllib.parse import parse_qs  # noqa: PLC0415

    return _agent_spec.element(
        "page_link",
        label=fields["label"] or None,
        # `""` is the default page, so it is kept.
        page=page,
        query_params=parse_qs(fields["query_string"], keep_blank_values=True) or None,
        help=fields["help"] or None,
        icon=fields["icon"] or None,
        external=fields["external"],
        disabled=fields["disabled"],
    )


def page_link(
    self: DeltaGenerator,
    page: str | Path | Page,
    *,
    label: str | None = None,
    icon: str | None = None,
    icon_position: str = "left",
    help: str | None = None,  # noqa: A002
    disabled: bool = False,
    use_container_width: bool | None = None,
    width: int | str = "content",
    query_params: Any = None,
) -> DeltaGenerator:
    if use_container_width is not None:
        width = "stretch" if use_container_width else "content"
    if self._active_dg._root_container == _SIDEBAR_ROOT:
        width = "stretch"
    if icon_position is None:
        icon_position = "left"
    elif icon_position not in {"left", "right"}:
        raise StreamlitValueError("icon_position", ["'left'", "'right'"])
    fields: dict[str, Any] = {
        "label": "",
        "icon": "",
        "page_script_hash": "",
        "help": "",
        "disabled": False,
        "external": False,
        "query_string": process_query_params(query_params) if query_params else "",
        "icon_position": 1 if icon_position == "right" else 0,
    }
    _check_width(width, allow_content=True)
    context = current()
    if context is None:
        return self._enqueue(
            _blitnoi.page_link("", width=width, **fields),
            agent_props=_page_link_agent_props("", fields),
        )
    fields["disabled"] = disabled
    if label is not None:
        fields["label"] = str(label)
    if icon is not None:
        fields["icon"] = _icon(icon)
    if help is not None:
        fields["help"] = _help_text(help)
    if isinstance(page, Page):
        _raise_if_page_created_outside_run(page)
        if label is None:
            fields["label"] = page.title
        if icon is None:
            fields["icon"] = page.icon
        if help is None:
            # st.Page already dedented its help.
            fields["help"] = page.help
        if page.is_external:
            fields["external"] = True
            return self._enqueue(
                _blitnoi.page_link(page.external_url or "", width=width, **fields),
                agent_props=_page_link_agent_props(page.external_url or "", fields),
            )
        _validate_registered_page(page)
        fields["page_script_hash"] = page._script_hash
        return self._enqueue(
            _blitnoi.page_link(page.url_path, width=width, **fields),
            agent_props=_page_link_agent_props(page.url_path, fields),
        )
    if isinstance(page, Path):
        page = str(page)
    if is_url(page):
        if label is None or label == "":
            raise StreamlitMissingRequiredParameterError(
                "label", detail="Streamlit cannot infer a label for an external URL."
            )
        fields["external"] = True
        return self._enqueue(
            _blitnoi.page_link(page, width=width, **fields),
            agent_props=_page_link_agent_props(page, fields),
        )
    directory = _main_script_directory(context.main_script_path)
    found = _page_from_path(page, directory)
    link = ""
    if found is not None:
        if label is None:
            fields["label"] = found["page_name"]
        if help is None:
            fields["help"] = found.get("help", "")
        fields["page_script_hash"] = found["page_script_hash"]
        link = found.get("url_pathname") or ""
    if fields["page_script_hash"] == "":
        raise StreamlitPageNotFoundError(
            page=page,
            main_script_directory=directory,
            uses_pages_directory=context.pages.is_pages_directory_enabled,
        )
    return self._enqueue(
        _blitnoi.page_link(link, width=width, **fields),
        agent_props=_page_link_agent_props(link, fields),
    )
