# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A report whose sections depend on the viewer's roles (Blitnoï extension,
docs/specs/speci_issue_8518.md): viewers sign in on a page Blitnoï serves,
with a password the app's user store holds, and the script reads who they
are in `st.user`, as after `st.login`. The password never reaches the
script.

Make two accounts, then run the app with the "password" provider:

    uv run blitnoi auth --script examples/bn-ext/auth_roles.py \\
        user add alice --name "Alice Martin" --role analyst
    uv run blitnoi auth --script examples/bn-ext/auth_roles.py \\
        user add root --role admin --role analyst
    uv run blitnoi run examples/bn-ext/auth_roles.py \\
        --blitnoi.auth.providers password

Add `--blitnoi.auth.required true` and nobody reaches the app, its WebSocket
or its media before signing in: the script never runs for them.
"""

import blitnoi as bn

SALES = {"North": 1240, "South": 980, "East": 1115, "West": 1370}
MARGINS = {"North": 0.31, "South": 0.27, "East": 0.22, "West": 0.35}

bn.title("Quarterly report")

if not bn.get_option("blitnoi.auth.providers"):
    bn.info(
        "This example needs a sign-in provider: run it with "
        "`--blitnoi.auth.providers password`, as its docstring shows."
    )
    bn.stop()

# An anonymous viewer goes to the sign-in page, and comes back here, with
# the query parameters they had.
bn.ext.auth.require()

with bn.sidebar:
    bn.write(f"Signed in as **{bn.user.name or bn.user.preferred_username}**")
    bn.caption(", ".join(bn.user.roles) or "no role")
    if bn.user.provider == "password" and bn.button("Change password"):
        bn.ext.auth.change_password()
    if bn.button("Sign out"):
        bn.logout()

bn.subheader("Sales")
bn.bar_chart(SALES, alt="Sales by region: West leads, South trails.")

if bn.ext.auth.has_role("analyst", "admin"):
    bn.subheader("Margins")
    bn.dataframe(
        [
            {"Region": region, "Margin": f"{margin:.0%}"}
            for region, margin in MARGINS.items()
        ],
        hide_index=True,
    )
else:
    bn.caption("Margins are for analysts.")

if bn.ext.auth.has_role("admin"):
    bn.subheader("Accounts")
    count = len(bn.ext.auth.users.list())
    bn.write(
        f"{count} account{'' if count == 1 else 's'}: `auth_admin.py` manages them."
    )
