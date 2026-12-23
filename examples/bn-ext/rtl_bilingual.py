# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""One app in English, Hebrew and Arabic, whose page changes direction with
the language (Blitnoï extension, docs/specs/speci_issue_552.md).

    uv run blitnoi run examples/bn-ext/rtl_bilingual.py \\
        --blitnoi.i18n.setHtmlLang true \\
        --blitnoi.i18n.setHtmlDir true \\
        --blitnoi.i18n.queryParam lang

The translations are dicts given to bn.ext.i18n.add_translations, no
catalog file. The picker switches the language; so does ?lang=he in the
URL. Choosing Hebrew or Arabic reloads the page as <html dir="rtl">, and
choosing English gives it back its stock attributes.
"""

import numpy as np
import pandas as pd

import blitnoi as bn

i18n = bn.ext.i18n
_ = i18n.gettext

LOCALES = ["en", "he", "ar"]
PRODUCTS = ["apples", "pears", "figs", "dates"]

i18n.add_translations(
    "he",
    {
        "Language": "שפה",
        "Fruit sales": "מכירות פירות",
        "Product": "מוצר",
        "Boxes": "ארגזים",
        "Boxes sold this week": "ארגזים שנמכרו השבוע",
        "This paragraph is laid out by the script, with the direction it asks for.": (
            "פסקה זו מסודרת על ידי הסקריפט, בכיוון שהוא מבקש."
        ),
        ("product", "apples"): "תפוחים",
        ("product", "pears"): "אגסים",
        ("product", "figs"): "תאנים",
        ("product", "dates"): "תמרים",
    },
)
i18n.add_translations(
    "ar",
    {
        "Language": "اللغة",
        "Fruit sales": "مبيعات الفواكه",
        "Product": "المنتج",
        "Boxes": "الصناديق",
        "Boxes sold this week": "الصناديق المباعة هذا الأسبوع",
        "This paragraph is laid out by the script, with the direction it asks for.": (
            "هذه الفقرة يرتّبها السكريبت، بالاتجاه الذي يطلبه."
        ),
        ("product", "apples"): "تفاح",
        ("product", "pears"): "كمثرى",
        ("product", "figs"): "تين",
        ("product", "dates"): "تمر",
    },
)

with bn.sidebar:
    i18n.locale_selector(_("Language"), locales=LOCALES)

bn.title(_("Fruit sales"))

rng = np.random.default_rng(3)
boxes = pd.DataFrame(
    {
        _("Product"): [i18n.pgettext("product", product) for product in PRODUCTS],
        _("Boxes"): rng.integers(40, 160, len(PRODUCTS)),
    }
)
bn.table(boxes, alt=_("Boxes sold this week"))
bn.bar_chart(boxes, x=_("Product"), y=_("Boxes"), alt=_("Boxes sold this week"))

# For content the script lays out itself, `direction` gives the attribute.
bn.html(
    f'<p dir="{i18n.direction}" style="border:1px solid #ccc;padding:.5rem">'
    f"{_('This paragraph is laid out by the script, with the direction it asks for.')}"
    "</p>"
)

if hasattr(bn, "ext"):
    bn.caption(
        f"Locale `{i18n.locale}`, direction `{i18n.direction}`. Pick Hebrew or "
        "Arabic: the whole page flips, the sidebar included, because the "
        'server sent it with `dir="rtl"`. `?lang=he` in the URL picks the '
        "language too."
    )
