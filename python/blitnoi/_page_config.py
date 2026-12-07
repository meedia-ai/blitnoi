"""`st.set_page_config`, with the signature and rules of Streamlit 1.66: the
page's title, icon, layout, sidebar and menu, sent to the browser as a
message of its own."""

from __future__ import annotations

import random
from pathlib import Path
from textwrap import dedent
from typing import Any

from blitnoi import _blitnoi, _docs, _margins, _media
from blitnoi._commands import _icon
from blitnoi._logo import is_url
from blitnoi._state import current
from blitnoi.errors import (
    StreamlitAPIException,
    StreamlitInvalidURLError,
    StreamlitValueError,
)

_GET_HELP, _REPORT_A_BUG, _ABOUT = "get help", "report a bug", "about"
# PageConfig.Layout and PageConfig.SidebarState numbers.
_CENTERED, _WIDE, _LAYOUT_UNSET = 0, 1, 2
_AUTO, _EXPANDED, _COLLAPSED, _SIDEBAR_UNSET, _LOCKED = 0, 1, 2, 3, 4
_VALID_SIDEBAR_STATE_VALUES = [
    "'auto'",
    "'expanded'",
    "'collapsed'",
    "'locked'",
    "a positive integer (width in pixels)",
]
_MENU_ITEM_URL_PROTOCOLS = ("http", "https", "mailto")
# The icons of page_icon="random", as Streamlit picks them.
_RANDOM_EMOJIS = list(
    "🔥™🎉🚀🌌💣✨🌙🎆🎇💥🤩🤙🌛🤘⬆💡🤪🥂⚡💨🌠🎊🍿😛🔮🤟🌃🍃🍾💫▪🌴🎈🎬🌀🎄😝☔⛽🍂💃😎🍸🎨🥳☀😍🅱🌞😻🌟😜💦💅🦄😋😉👻🍁🤤👯🌻‼🌈👌🎃💛😚🔫🙌👽🍬🌅☁🍷👭☕🌚💁👅🥰🍜😌🎥🕺❕🧡☄💕🍻✅🌸🚬🤓🍹®☺💪😙☘🤠✊🤗🍵🤞😂💯😏📻🎂💗💜🌊❣🌝😘💆🤑🌿🦋😈⛄🚿😊🌹🥴😽💋😭🖤🙆👐⚪💟☃🙈🍭💻🥀🚗🤧🍝💎💓🤝💄💖🔞⁉⏰🕊🎧☠♥🌳🏾🙉⭐💊🍳🌎🙊💸❤🔪😆🌾✈📚💀🏠✌🏃🌵🚨💂🤫🤭😗😄🍒👏🙃🖖💞😅🎅🍄🆓👉💩🔊🤷⌚👸😇🚮💏👳🏽💘💿💉👠🎼🎶🎤👗❄🔐🎵🤒🍰👓🏄🌲🎮🙂📈🚙📍😵🗣❗🌺🙄👄🚘🥺🌍🏡♦💍🌱👑👙☑👾🍩🥶📣🏼🤣☯👵🍫➡🎀😃✋🍞🙇😹🙏👼🐝⚫🎁🍪🔨🌼👆👀😳🌏📖👃🎸👧💇🔒💙😞⛅🏻🍴😼🗿🍗♠🦁✔🤖☮🐢🐎💤😀🍺😁😴📺☹😲👍🎭💚🍆🍋🔵🏁🔴🔔🧐👰☎🏆🤡🐠📲🙋📌🐬✍🔑📱💰🐱💧🎓🍕👟🐣👫🍑😸🍦👁🆗🎯📢🚶🦅🐧💢🏀🚫💑🐟🌽🏊🍟💝💲🐍🍥🐸☝♣👊⚓❌🐯🏈📰🌧👿🐳💷🐺📞🆒🍀🤐🚲🍔👹🙍🌷🙎🐥💵🔝📸⚠❓🎩✂🍼😑⬇⚾🍎💔🐔⚽💭🏌🐷🍍✖🍇📝🍊🐙👋🤔🥊🗽🐑🐘🐰💐🐴♀🐦🍓✏👂🏴👇🆘😡🏉👩💌😺✝🐼🐒🐶👺🖕👬🍉🐻🐾⬅⏬▶👮🍌♂🔸👶🐮👪⛳🐐🎾🐕👴🐨🐊🔹©🎣👦👣👨👈💬⭕📹📷"
)


@_docs.extends(
    """
    margin_left, margin_right : float, str, or None
        The space between the left and right edges of the main area and its
        content: a non-negative number of pixels, a length in px or rem such
        as "20px" or "1.5rem", or "auto" for Streamlit's own space. None
        leaves the side as it is. They override the
        `blitnoi.layout.marginLeft` and `marginRight` options for this run
        only: a run that sets none gets the options', so a multipage app
        sets them in its entrypoint, before `pg.run()`, for every page. In
        the centered layout, the column keeps its width, the side margins
        around it. The space above and below the content is the theme's:
        `theme.paddingTop` and `theme.paddingBottom`.
    """
)
def set_page_config(
    page_title: str | None = None,
    page_icon: Any = None,
    layout: str | None = None,
    initial_sidebar_state: str | int | None = None,
    menu_items: Any = None,
    *,
    margin_left: float | str | None = None,
    margin_right: float | str | None = None,
) -> None:
    """Configures the page: its title, icon, layout, sidebar and menu, as in
    Streamlit, and its margins (docs/specs/speci_issue_6336.md)."""
    margins = {
        side: _margins.normalize(f"margin_{side}", value)
        for side, value in zip(
            _margins.SIDES,
            (margin_left, margin_right),
            strict=True,
        )
    }
    favicon = "" if page_icon is None else _get_favicon_string(page_icon)
    if layout == "centered":
        layout_value = _CENTERED
    elif layout == "wide":
        layout_value = _WIDE
    elif layout is None:
        layout_value = _LAYOUT_UNSET
    else:
        raise StreamlitValueError("layout", ["'centered'", "'wide'"])
    sidebar_width = None
    if initial_sidebar_state == "auto":
        sidebar_state = _AUTO
    elif initial_sidebar_state == "expanded":
        sidebar_state = _EXPANDED
    elif initial_sidebar_state == "collapsed":
        sidebar_state = _COLLAPSED
    elif initial_sidebar_state == "locked":
        sidebar_state = _LOCKED
    elif initial_sidebar_state is None:
        sidebar_state = _SIDEBAR_UNSET
    elif isinstance(initial_sidebar_state, int):
        if initial_sidebar_state <= 0:
            raise StreamlitValueError(
                "initial_sidebar_state",
                _VALID_SIDEBAR_STATE_VALUES,
                detail=f"Got {initial_sidebar_state}.",
            )
        # A width opens the sidebar as "auto" does, that wide.
        sidebar_state, sidebar_width = _AUTO, initial_sidebar_state
    else:
        raise StreamlitValueError(
            "initial_sidebar_state",
            _VALID_SIDEBAR_STATE_VALUES,
            detail=f"Got {initial_sidebar_state!r}.",
        )
    items = None if menu_items is None else _menu_items(menu_items)
    if current() is None:
        return
    _blitnoi.page_config_changed(
        title="" if page_title is None else page_title,
        favicon=favicon,
        layout=layout_value,
        initial_sidebar_state=sidebar_state,
        sidebar_width=sidebar_width,
        menu_items=items,
    )
    given = {side: value for side, value in margins.items() if value is not None}
    if given:
        _margins.set_for_run(given)


def _get_favicon_string(page_icon: Any) -> str:
    if page_icon == "random":
        return random.choice(_RANDOM_EMOJIS)  # noqa: S311 (a page icon)
    if isinstance(page_icon, str) and _blitnoi.is_emoji(page_icon):
        return f"emoji:{page_icon}"
    if isinstance(page_icon, str) and page_icon.startswith(":material"):
        return _icon(page_icon)
    if isinstance(page_icon, Path):
        page_icon = str(page_icon)
    try:
        return _media._image_to_url(
            page_icon, "stretch", False, "RGB", "auto", "favicon"
        )
    except StreamlitAPIException:
        # An image Streamlit refuses shows why, rather than being a URL.
        raise
    except Exception:
        # A string that is no image is taken as the favicon's URL.
        if isinstance(page_icon, str):
            return page_icon
        raise


def _menu_items(menu_items: Any) -> tuple[str, bool, str, bool, str, bool] | None:
    """The fields of the MenuItems message; None when no item was given."""
    items = {str(key).lower().strip(): value for key, value in menu_items.items()}
    for key, value in items.items():
        if key not in {_GET_HELP, _REPORT_A_BUG, _ABOUT}:
            raise StreamlitValueError(
                "menu_items",
                ["'Get help'", "'Report a bug'", "'About'"],
                detail=f"`{key}` is not a supported menu item key.",
            )
        if (
            value is not None
            and key != _ABOUT
            and not is_url(value, _MENU_ITEM_URL_PROTOCOLS)
        ):
            raise StreamlitInvalidURLError(value, _MENU_ITEM_URL_PROTOCOLS)
    if not items:
        return None
    get_help_url, hide_get_help = "", False
    if _GET_HELP in items:
        if items[_GET_HELP] is not None:
            get_help_url = items[_GET_HELP]
        else:
            hide_get_help = True
    report_a_bug_url, hide_report_a_bug = "", False
    if _REPORT_A_BUG in items:
        if items[_REPORT_A_BUG] is not None:
            report_a_bug_url = items[_REPORT_A_BUG]
        else:
            hide_report_a_bug = True
    about_section_md, clear_about_md = "", False
    if _ABOUT in items:
        if items[_ABOUT] is not None:
            about_section_md = dedent(items[_ABOUT] or "")
        else:
            clear_about_md = True
    return (
        get_help_url,
        hide_get_help,
        report_a_bug_url,
        hide_report_a_bug,
        about_section_md,
        clear_about_md,
    )
