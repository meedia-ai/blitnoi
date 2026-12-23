# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Accounts managed in the app (Blitnoï extension,
docs/specs/speci_issue_8518.md): an administrator creates accounts, hands
over invitation and reset links, grants roles, disables and unlocks, and
ends sign-ins, without ever knowing anyone's password. Only the account's
owner types it, on the page a link leads to.

Make the first administrator from a terminal, then run the app behind the
gate:

    uv run blitnoi auth --script examples/bn-ext/auth_admin.py \\
        user add root --role admin
    uv run blitnoi run examples/bn-ext/auth_admin.py \\
        --blitnoi.auth.providers password --blitnoi.auth.required true
"""

import blitnoi as bn

bn.title("Accounts")

if not bn.get_option("blitnoi.auth.providers"):
    bn.info(
        "This example needs a sign-in provider: run it with "
        "`--blitnoi.auth.providers password`, as its docstring shows."
    )
    bn.stop()

# Anyone else sees why they cannot go on, and the run stops there.
bn.ext.auth.require("admin", message="Managing accounts is for administrators.")

# pylint: disable-next=unbalanced-tuple-unpacking
panel, mine = bn.tabs(["Everyone", "My sign-ins"])
with panel:
    bn.ext.auth.admin_panel()
with mine:
    rows = [
        {
            "Since": f"{row.created_at:%Y-%m-%d %H:%M} UTC",
            "Until": f"{row.expires_at:%Y-%m-%d %H:%M} UTC",
            "Address": row.address,
            "Browser": row.user_agent,
        }
        for row in bn.ext.auth.users.sign_ins(bn.user.preferred_username)
    ]
    bn.dataframe(rows, hide_index=True)
    bn.caption(
        "Changing your password ends every one of these but the one you change it from."
    )
    if bn.button("Change my password"):
        bn.ext.auth.change_password()
