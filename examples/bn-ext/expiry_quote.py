# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A quote that says when it was lost: a viewer whose session expired, after
a long pause, a sleeping laptop or a restart, is told so, rather than finding
the form empty without a word (Blitnoï extension,
docs/specs/speci_issue_1628.md).

    uv run blitnoi run examples/bn-ext/expiry_quote.py \\
        --blitnoi.sessions.disconnectedTtl 30 \\
        --blitnoi.sessions.expiredNotice "Your session expired: the form starts over."

Fill the form, put the laptop to sleep or cut the network for more than 30
seconds, and come back: the browser reconnects, finds its session gone, and
the page says so twice, once as the option's toast and once as the script's
own warning, which `bn.ext.sessions.expired` shows in the first run only.
"""

import blitnoi as bn

bn.title("Freight quote")

if bn.ext.sessions.expired:
    # The first run of the new session: the inputs of the old one are gone.
    bn.warning(
        "We kept your session for 30 seconds after the connection dropped. "
        "The form below starts over.",
        icon=":material/history:",
    )

RATES = {"Road": 0.12, "Rail": 0.08, "Sea": 0.05}

with bn.form("quote"):
    origin = bn.text_input("From", placeholder="Lyon")
    destination = bn.text_input("To", placeholder="Rotterdam")
    mode = bn.segmented_control("Mode", list(RATES), default="Road", required=True)
    weight = bn.number_input("Weight, in kg", min_value=1, value=500)
    distance = bn.number_input("Distance, in km", min_value=1, value=900)
    submitted = bn.form_submit_button("Get a quote")

if submitted:
    bn.session_state.quote = round(RATES[mode] * weight * distance / 100, 2)
if "quote" in bn.session_state:
    bn.metric("Quote", f"{bn.session_state.quote:,.2f} €")

bn.caption(
    f"Sessions wait {bn.get_option('blitnoi.sessions.disconnectedTtl'):g} s "
    'for their browser. With `blitnoi.sessions.backend = "store"` they wait '
    "in a store, and survive a restart: expiries become rare, and this page "
    "tells about the rest."
)
