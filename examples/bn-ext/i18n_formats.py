# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Numbers, dates and Streamlit's own texts in the viewer's language (Blitnoï
extension, docs/specs/speci_issue_1353.md).

    uv run blitnoi run examples/bn-ext/i18n_formats.py \
        --blitnoi.i18n.translateBuiltins true \
        --blitnoi.i18n.setHtmlLang true \
        --blitnoi.i18n.queryParam lang

The formats come from CLDR, compiled into Blitnoï: no locale needs to be
installed on the server. With the options, the page declares its language
in <html lang>, the URL carries it (?lang=fr), and Streamlit's own texts,
such as the select box's placeholder, the file uploader's and the main
menu's, follow it when a catalog translates them
(locales/*/LC_MESSAGES/messages.po, in the context "blitnoi").
"""

from datetime import UTC, date, datetime, time

import blitnoi as bn

i18n = bn.ext.i18n
_ = i18n.gettext

LOCALES = ["en-US", "fr-FR", "de-CH", "pt-BR", "ja-JP", "ar-EG"]

i18n.locale_selector(_("Language"), locales=LOCALES)
bn.title(_("Formats"))

moment = datetime(2026, 9, 12, 14, 5, tzinfo=UTC)
bn.table(
    {
        _("Kind"): [
            _("Number"),
            _("Percentage"),
            _("Amount"),
            _("Date"),
            _("Time"),
            _("Date and time"),
        ],
        _("Shown as"): [
            i18n.format_number(1234567.891),
            i18n.format_percent(0.256),
            i18n.format_currency(1234.5, "EUR"),
            i18n.format_date(date(2026, 9, 12), style="full"),
            i18n.format_time(time(14, 5)),
            # An aware datetime shows in the viewer's time zone.
            i18n.format_datetime(moment),
        ],
    },
    alt=_("Numbers and dates formatted for the chosen language"),
)
bn.html(
    f'<p dir="{i18n.direction}">{_("This paragraph follows the direction of the language.")}</p>'
)

bn.subheader(_("Streamlit's own texts"))
bn.selectbox(_("Fruit"), [_("Apple"), _("Pear")], index=None)
with bn.form("order"):
    bn.number_input(_("Quantity"), 1, 10)
    bn.form_submit_button()
bn.file_uploader(_("Receipts"), accept_multiple_files=True)
