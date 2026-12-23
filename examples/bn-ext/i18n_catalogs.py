# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A dashboard in English, French and German, with gettext catalogs
(Blitnoï extension, docs/specs/speci_issue_1353.md).

    uv run blitnoi run examples/bn-ext/i18n_catalogs.py

The page follows the browser's language, and the picker switches it. The
translations are in locales/<language>/LC_MESSAGES/messages.po, next to this
script: edit one while the app runs, and the next rerun uses it.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

i18n = bn.ext.i18n
_ = i18n.gettext

REGIONS = ["north", "south", "east", "west"]


@bn.cache_data
def orders_by_region() -> pd.DataFrame:
    """Made-up orders. The labels are translated inside the cached function:
    the cache keeps one entry per language."""
    rng = np.random.default_rng(5)
    return pd.DataFrame(
        {
            _("Region"): [i18n.pgettext("region", region) for region in REGIONS],
            _("Orders"): rng.integers(20, 90, len(REGIONS)),
        }
    )


with bn.sidebar:
    i18n.locale_selector(_("Language"))
    bn.caption(_("Locale: {locale}", locale=i18n.locale))

bn.title(_("Sales dashboard"))
# The option values stay stable; only their labels are translated.
region = bn.selectbox(
    _("Region"),
    REGIONS,
    format_func=lambda value: i18n.pgettext("region", value),
    key="region",
)
orders = orders_by_region()
count = int(orders[_("Orders")].sum())
first, second = bn.columns(2)
first.metric(_("Revenue"), i18n.format_currency(count * 48.5, "EUR"))
second.metric(_("Orders"), i18n.format_number(count))
bn.write(
    i18n.ngettext("{n} order waits for shipping", "{n} orders wait for shipping", 3)
)
bn.write(
    i18n.ngettext("{n} order waits for shipping", "{n} orders wait for shipping", 1)
)
bn.bar_chart(orders, x=_("Region"), y=_("Orders"), alt=_("Orders by region"))
