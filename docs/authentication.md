# Accounts and sign-in

A guide to signing viewers in with passwords the app manages, or with the
company's directory. The options and the API are in
[Extensions](extensions/accounts-and-sign-in.md), the directory has a
[guide of its own](directory.md), and the design is in the
[specification](specs/speci_issue_8518.md).

In short: `blitnoi.auth.providers` turns on a sign-in page Blitnoï serves;
who signs in there is `st.user`, exactly as after `st.login`;
`blitnoi.auth.required` refuses everything else to a visitor who has not.
Nothing changes until an option is set.

## Choosing how viewers sign in

| You have | Use | Why |
|---|---|---|
| An OpenID Connect provider (Google, Microsoft Entra ID, Okta, Keycloak…) you can register the app with | `st.login`, as on Streamlit | The provider keeps the passwords and the second factor. Add `blitnoi.auth.required` for the gate. |
| A small team, and no identity provider | `providers = ["password"]` | Ten accounts, a password each, managed in the app |
| Accounts in an LDAP directory or Active Directory, and no OpenID Connect provider the app can reach | `providers = ["ldap"]`, or both | The accounts and groups people already have. With both, local administrators still get in when the directory is down. |
| A reverse proxy that already authenticates (SAML, Kerberos, a company portal) | `server.trustedUserHeaders`, without the gate | The proxy vouches for identities, and for access. Blitnoï speaks neither SAML nor Kerberos. |
| A gateway in front of many apps, which can sign what it vouches for | `[blitnoi.gateway]` ([guide](gateway.md)) | An Ed25519 signature on every request: no app, and no request that went around the gateway, can claim an identity. |

They combine: the sign-in page lists `[auth]`'s OpenID Connect providers
below its form, and an identity from any of them opens the gate.

## The first administrator

An account exists because an administrator, the command line or the
directory made it: there is no self-registration. The first one comes from a
terminal, in the app's folder or with `--script`:

```bash
blitnoi auth --script app.py user add root --role admin --name "Root"
Password:
Password, again:
Created the account "root".
```

```toml
# .streamlit/config.toml
[blitnoi.auth]
providers = ["password"]
required = true
title = "Sales dashboards"
message = "Ask the BI team for an account."
```

With the gate on and no enabled account, the server starts, and logs once
how to make one. `blitnoi auth user add … --invite` prints an invitation
instead of asking for a password, and `--must-change` has the owner choose a
new one at their first sign-in.

## In the script

```python
import blitnoi as bn

bn.ext.auth.require()  # anyone signed in
bn.write(f"Hello, {bn.user.name}")  # is_logged_in, name, email, roles, …

if bn.sidebar.button("Sign out"):
    bn.logout()
```

| `st.user` key | Value |
|---|---|
| `is_logged_in` | `True`; `False`, not missing, for an anonymous viewer |
| `provider` | `"password"` or `"ldap"` |
| `sub` | The account's identifier, a UUID; for `"ldap"`, the entry's distinguished name |
| `preferred_username` | The username, as the account holds it |
| `name`, `email` | From the account; for `"ldap"`, as the directory gave them at the last sign-in or refresh |
| `roles` | A sorted list of strings |

- A script that uses only `st.user`, `st.login()` and `st.logout()` runs on
  Streamlit with OpenID Connect, and on Blitnoï with passwords or a
  directory. `bn.ext.auth` raises `AttributeError` on Streamlit: a script
  meant for both tests `hasattr(st, "ext")` first.
- `st.user.tokens` is empty: there is no token to expose.
- Usernames are compared after Unicode NFKC normalization and case folding:
  `Alice`, `alice` and `ALICE` are one account.

## Roles and pages

A role is a string of 1 to 64 characters among letters, digits, `-`, `_`,
`.` and `:`. An account's roles are those an administrator grants it, and,
for a directory account, those its groups map to. `admin` means nothing but
what `blitnoi.auth.adminRoles` gives it: managing accounts.

```python
pages = [bn.Page("home.py", title="Home")]
if bn.ext.auth.has_role("analyst", "admin"):
    pages.append(bn.Page("margins.py", title="Margins"))
if bn.ext.auth.has_role("admin"):
    pages.append(bn.Page("accounts.py", title="Accounts"))
bn.navigation(pages).run()
```

A page a viewer has no role for is not in their navigation, and its URL
gives them Streamlit's "page not found". `bn.ext.auth.require("admin")` at
the top of `accounts.py` says why instead. With the gate, nobody sees the
navigation before signing in (streamlit/streamlit#13002).

A role granted or taken while its viewer is connected reaches their
`st.user`, and reruns their session, within `recheckInterval`; at once when
the change is made in the same server.

## The admin panel and links

```python
bn.ext.auth.require("admin")
bn.ext.auth.admin_panel()
```

The panel lists accounts with their state (`invited`, `active`, `locked`,
`disabled`, `must change password`) and has dialogs to create, grant roles,
invite, reset, list and end sign-ins, disable, unlock and delete.

An administrator never knows anyone's password. `users.invite()` and
`users.reset_link()` return a URL to `/_blitnoi/auth/reset?token=…`, shown
once, which the administrator hands over by the means they trust: Blitnoï
sends no e-mail. The token is 256 random bits, of which the store keeps the
SHA-256 only; it works once, for 7 days (an invitation) or 1 hour (a reset),
and making a new one cancels the old ones. Choosing a password through a
link ends every sign-in of the account and unlocks it. A viewer who forgot
their password asks an administrator for a link.

`bn.ext.auth.change_password()` sends a signed-in viewer to the page where
they change theirs: the account's other sign-ins end, and the one they are
in is kept.

## Security

- **What the store holds.** Accounts, with an Argon2id hash for local ones
  and none for directory ones; sign-ins, under the SHA-256 of their
  identifier; links, under the SHA-256 of their token; throttling counters.
  Never a password, a token or a cookie. Back it up as a database of
  password hashes: `.blitnoi/users.db` is created with mode `0600` in a
  folder of mode `0700`.
- **Where the store lives.** The default is inside the app's folder, which
  deployments often rebuild: set `blitnoi.users.url` to a file on a volume,
  or use `"sql"`. The server logs the store's location at startup.
- **Replicas** share a `"sql"` store, which carries the sign-ins and the
  throttling counters, and one `server.cookieSecret`, as they already must
  for `st.login`. A change made on one replica reaches the sessions of
  another within `recheckInterval`.
- **`sessionTtl`** is Streamlit's 30 days, which revocation makes safer than
  it is for `st.login`: signing out, disabling an account and changing a
  password end sign-ins at once, copies of the cookie included. With a
  directory and **direct bind** there is no service account to look a
  viewer up again with: someone who left the company stays signed in until
  their sign-in ends, so give it hours, not days
  (`sessionTtl = 28800.0`).
- **The cookie secret** signs the identity: set `server.cookieSecret` to a
  long random value. Without it, a restart signs everyone out.
- **The audit log** is the logger `blitnoi.auth`, one `info` line per event:
  sign-ins, failures, refusals by throttling, sign-outs, password changes,
  links made and used, every change to an account, and ended sign-ins, with
  the address, the provider and the username. Unless you configure logging
  yourself, the server writes it to its standard error.

  ```
  2026-09-19 10:12:03,412 event=sign-in provider=password username=alice address=10.0.4.17
  2026-09-19 10:12:41,020 event=sign-in-failed provider=none username=#5e884898 address=10.0.4.17
  ```

- **Throttling by address** counts the address `st.context.ip_address`
  reports. Behind a reverse proxy that is the proxy's, and every viewer
  shares its `maxAttemptsPerAddress` a minute: raise it there. Throttling by
  username does not depend on it. An `st.App` with routes gives the server
  its browser's address itself.
- **What the gate does not replace.** TLS (`server.sslCertFile`, or a proxy
  that terminates it): without it, passwords and cookies cross the network
  in clear. Network rules: the health checks and `/_stcore/metrics` stay
  open by design. A second factor: use an OpenID Connect provider that has
  one.

## Testing

```python
from blitnoi.testing.v1 import AppTest

at = AppTest.from_file("app.py")
at.users.create("root", roles=["admin"])  # a store in memory
at.user = {
    "is_logged_in": True,
    "provider": "password",
    "sub": "root",
    "preferred_username": "root",
    "name": "Root",
    "roles": ["admin"],
}
at.run()
assert at.dataframe[0].value["Username"].tolist() == ["root"]
at.user = {}  # anonymous again
at.run()
```

`at.user`, Streamlit's since 1.67, sets the `st.user` of the next runs
without a store (it replaced Blitnoï's `at.login()` and `at.logout()`);
`bn.ext.auth.users`, in the script, then works on the store in memory that
`at.users` fills.

## Coming from Streamlit-Authenticator

```bash
blitnoi auth import --from streamlit-authenticator config.yaml
```

creates the accounts of its file: usernames, names, addresses, roles and
bcrypt hashes. People keep their passwords; each hash becomes Argon2id at
its account's next sign-in. A password written in clear in the file is left
out, and the report says whom to invite. Reading YAML needs PyYAML, which
Streamlit-Authenticator installs.

| Streamlit-Authenticator | Blitnoï |
|---|---|
| `authenticator.login()`, a form of widgets in the script | The server's page: `bn.ext.auth.require()`, `bn.ext.auth.login()`, or the gate |
| `st.session_state["authentication_status"]` | `st.user.is_logged_in` |
| `st.session_state["username"]`, `["name"]`, `["email"]` | `st.user.preferred_username`, `.name`, `.email` |
| `st.session_state["roles"]` | `st.user.roles`, `bn.ext.auth.has_role()` |
| `authenticator.logout()` | `st.logout()` |
| `reset_password`, `forgot_password`, `register_user` widgets | `bn.ext.auth.change_password()`, a reset link, an invitation |
| `failed_login_attempts`, `logged_in` in the YAML file | Throttling counters and sign-ins, in the store |
| The cookie of `extra-streamlit-components`, set by JavaScript | `_streamlit_user`, `HttpOnly`, set by the server |

The form cannot be placed in the app's own layout: a widget's value is the
script's, which is what keeping passwords out of its reach rules out.

## Coming from streamlit-ldap-authenticator

Its `ldap` and `session_state_names` settings become `[blitnoi.ldap]` (see
the [directory guide](directory.md)); its `login()` form becomes the
server's page; what it kept in `st.session_state` is `st.user`; and its
cookie, its RSA-encrypted form and its `ldap3` dependency go away.
