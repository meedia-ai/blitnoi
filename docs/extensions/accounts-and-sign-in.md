# Accounts and sign-in

Viewers sign in with a password the app manages, or with the company's LDAP
directory or Active Directory ([specification](../specs/speci_issue_8518.md),
[guide](../authentication.md), [directory guide](../directory.md)), where
`st.login` speaks OpenID Connect only. Who signed in is `st.user`, as after
`st.login`, and `st.logout()` signs out: a script written for `st.login`
needs no change.

```toml
[blitnoi.auth]
providers = ["password", "ldap"]   # either, or both
required = true                    # the gate: nothing before signing in

[blitnoi.ldap]
url = "ldaps://directory.example.org"
bindDn = "cn=blitnoi,ou=services,dc=example,dc=org"   # bindPassword: in the environment
userBase = "ou=people,dc=example,dc=org"
roleMap = { "cn=bi-admins,ou=groups,dc=example,dc=org" = "admin" }
```

```python
import blitnoi as bn

bn.ext.auth.require()  # anyone signed in
bn.ext.auth.require("analyst", "admin")  # one of these roles

pages = [bn.Page("home.py")]
if bn.ext.auth.has_role("admin"):
    pages.append(bn.Page("admin.py"))
bn.navigation(pages).run()
```

```bash
blitnoi auth user add root --role admin     # the first administrator
blitnoi auth ldap check alice               # what the directory answers, step by step
```

- **The sign-in page is the server's**, at `/_blitnoi/auth/login`: plain HTML
  without any script, which looks like a form of the app, in its theme,
  font and language, with the labels and
  `autocomplete` values password managers read. A password is typed there
  and nowhere else: it never reaches a widget, the script,
  `st.session_state`, a log or a store. `/_blitnoi/auth/password` is where a
  signed-in local viewer changes theirs, and `/_blitnoi/auth/reset` where an
  invitation or a reset link leads.
- **The identity is `st.login`'s.** The signed cookie `_streamlit_user`
  holds `provider`, `sub`, `preferred_username`, and the identifier of the
  sign-in: no name, e-mail address, role or group, so a viewer in four
  hundred groups still fits in a cookie. `st.user` gets `name`, `email` and
  `roles` from the user store, and `is_logged_in` is `False`, not missing,
  for an anonymous viewer. `st.login()` with no argument, which raises on
  Streamlit without a default provider in `[auth]`, leads to the sign-in
  page, as `bn.ext.auth.login(next=...)` does; `st.login("google")` is
  unchanged, and the page lists `[auth]`'s providers below its form
  (`showOidcProviders`).
- **The gate.** With `required`, a visitor who has not signed in gets a 303
  to the sign-in page for a page, which brings them back where they were
  going, 401 at the WebSocket handshake, and 401 for media, uploads,
  components, static files, `/_stcore/host-config`, the rest of `/_blitnoi/`
  and the routes of an `st.App`. No session is made, and the script never
  runs. The health checks, `/_stcore/metrics`, the sign-in pages, the
  endpoints of `st.login` (`/auth/login`, `/auth/logout`,
  `/oauth2callback`) and the prefixes of `publicPaths` stay open. It needs
  `server.enableXsrfProtection`, and an identity from
  `server.trustedUserHeaders` does not open it.
- **Passwords** are hashed with Argon2id (19 MiB, 2 passes), outside the
  interpreter lock, `maxConcurrentHashes` at once; a hash made with other
  parameters, or a bcrypt hash an import brought, is remade at the next
  sign-in. The policy is NIST SP 800-63B's: a minimum length, 12 by
  default, no composition rule, no expiry, and neither the username, the
  e-mail address, the app's title nor a common password.
- **One failure.** An unknown username, a wrong password, a disabled
  account and a directory entry outside `requiredGroup` give the same page:
  "Incorrect username or password." A directory or a store that cannot be
  reached gives "Signing in is unavailable. Try again in a moment."
- **Throttling.** After `maxAttempts` failures in a row a username is
  refused for `lockoutTime`, doubling up to 15 minutes, whether or not it
  exists; an address gets `maxAttemptsPerAddress` attempts a minute. A
  refused attempt gets 429 with `Retry-After` and **never reaches the
  directory**: the company's lockout policy is out of reach through the
  app. Nothing is locked for good.
- **Sign-ins the server can end.** Each sign-in is a row of the store.
  `st.logout()`, disabling or deleting an account, changing its password
  and `revoke_sign_ins` end rows, and a copy of a cookie dies with its row.
  Connected sessions are checked every `recheckInterval`, and at once in
  the process where the change was made: a session whose sign-in ended is
  closed and its browser sent to the sign-in page, or, without the gate,
  run again as an anonymous viewer; one whose name or roles changed gets
  the new `st.user` and one rerun.
- **The directory.** Search, then bind, with a service account, or direct
  bind, with `userDnTemplate`; over `ldaps://` or StartTLS, with
  certificates always verified; an empty password never reaches it, and a
  username cannot change the filter. `attributes` fills `name`, `email`
  and any other key of `st.user` you map (`department = "departmentNumber"`),
  and `roleMap` maps groups to roles: **a group the map does not name gives
  nothing**. With a service account, a signed-in viewer is looked up again
  every `refreshInterval`, and one who left the directory is signed out.
  The client is Rust's, on Blitnoï's TLS stack.
- **Accounts.** `bn.ext.auth.users` creates, updates, grants roles,
  disables, unlocks, deletes, makes invitation and reset links, and lists
  and ends sign-ins; `bn.ext.auth.admin_panel()` is all of it in Streamlit's
  own elements. No member takes or returns a password: an administrator
  hands over a link, and only the account's owner types the password. In a
  session they need one of `adminRoles`; the last administrator cannot be
  disabled, deleted or demoted.
- **The store** is a SQLite file, `.blitnoi/users.db` beside the main script
  (mode `0600`) unless `blitnoi.users.url` names another; `"sql"` is any
  database SQLAlchemy reaches, which replicas share with the cookie secret;
  `"custom"` is a `bn.ext.auth.UserStore` of your own.
- **Audit and metrics.** The logger `blitnoi.auth` writes one `info` line per
  event, never with a password, a hash, a token or a cookie, and a username
  that matches no account as 8 digits of its SHA-256: people type passwords
  into username fields. `/_stcore/metrics` gains `blitnoi_auth_sign_ins`,
  `blitnoi_auth_throttled`, `blitnoi_auth_active_sign_ins`,
  `blitnoi_auth_hash_waiting`, `blitnoi_auth_ldap_seconds` and
  `blitnoi_auth_gate_refusals`.
- **Inert until used.** With the defaults, `/_blitnoi/auth/login` is 404, no
  file is made, and `st.user` and `st.login()` behave as on Streamlit.

| API | Meaning |
|---|---|
| `bn.ext.auth.login(next=None)` | Sends the browser to the sign-in page; it comes back to `next`, by default the page and query parameters it was on |
| `bn.ext.auth.change_password(next=None)` | Sends a local viewer to the password page, through the sign-in page when they have not signed in; `auth-not-local` for an identity of the directory or of an OpenID Connect provider |
| `bn.ext.auth.require(*roles, message=None)` | Sends an anonymous viewer to sign in; shows `message` to one without any of `roles`, and stops the run |
| `bn.ext.auth.has_role(*roles)` | Whether `st.user.roles` has one of them; also with an OpenID Connect `roles` claim |
| `bn.ext.auth.users` | `list`, `get`, `create`, `update`, `set_roles`, `disable`, `enable`, `unlock`, `delete`, `invite`, `reset_link`, `sign_ins`, `revoke_sign_ins` |
| `bn.ext.auth.admin_panel()` | Account management, for a viewer with one of `adminRoles` |
| `bn.ext.auth.UserStore`, `User`, `SignIn`, `SqliteStore`, `SqlAlchemyStore` | The store's interface and the built-in stores; what `users` returns |
| `at.users` | In `AppTest`: `users` on a store in memory; the `st.user` of the next runs is Streamlit's `at.user` (1.67), which replaced Blitnoï's `at.login()` and `at.logout()` |

| Command | Meaning |
|---|---|
| `blitnoi auth [--script app.py] user add <name> [--role …] [--name …] [--email …] [--invite] [--must-change]` | Creates a local account; asks for a password twice without echo, or prints an invitation |
| `blitnoi auth user list`, `show`, `roles`, `disable`, `enable`, `unlock`, `delete`, `passwd`, `invite`, `reset`, `revoke` | As `bn.ext.auth.users` |
| `blitnoi auth ldap check [<username>] [--no-bind]` | Connects, binds the service account, and prints each step. With a username, asks for its password and tries the bind, then prints the entry, its attributes, its groups and the roles they map to; `--no-bind`, or an empty password, only looks the entry up |
| `blitnoi auth import --from streamlit-authenticator <config.yaml>` | The accounts of a Streamlit-Authenticator file, with their bcrypt hashes |

| Option | Default | Meaning |
|---|---|---|
| `blitnoi.auth.providers` | `[]` | `"password"`, `"ldap"` |
| `blitnoi.auth.required` | `false` | The gate |
| `blitnoi.auth.publicPaths` | `[]` | Path prefixes the gate lets through, by whole segments: `pub` opens `/pub/...`, not `/public` |
| `blitnoi.auth.sessionTtl` | `2592000.0` | How long a sign-in lasts, in seconds; at most 31 days, the age Streamlit's signed cookies are read until |
| `blitnoi.auth.recheckInterval` | `300.0` | How often a connected session's sign-in is checked |
| `blitnoi.auth.adminRoles` | `["admin"]` | Who may manage accounts |
| `blitnoi.auth.maxAttempts`, `lockoutTime`, `maxAttemptsPerAddress` | `5`, `60.0`, `30` | Throttling |
| `blitnoi.auth.title`, `message` | `""` | What the sign-in page shows above and below its heading |
| `blitnoi.auth.showOidcProviders` | `true` | List `[auth]`'s providers on the page |
| `blitnoi.users.backend` | `"sqlite"` | `"sqlite"`, `"sql"` or `"custom"` |
| `blitnoi.users.url` | `""` | A file for `"sqlite"`, a database URL for `"sql"`. Sensitive |
| `blitnoi.users.store` | `""` | `"package.module:factory"`, for `"custom"` |
| `blitnoi.users.minLength`, `denyCommon` | `12`, `true` | The password policy; at least 8 |
| `blitnoi.users.hashMemory`, `hashTime`, `maxConcurrentHashes` | `19456`, `2`, `4` | Argon2id's KiB and passes, and the hashes at once |
| `blitnoi.users.inviteTtl`, `resetTtl` | `604800.0`, `3600.0` | How long links work |
| `blitnoi.ldap.url` | `""` | One URL or several, tried in order |
| `blitnoi.ldap.startTls`, `allowPlaintext`, `caFile`, `timeout` | `false`, `false`, `""`, `5.0` | The connection |
| `blitnoi.ldap.bindDn`, `bindPassword`, `userBase`, `userFilter` | `""`, `""`, `""`, `"(uid={username})"` | Search, then bind. `bindPassword` is sensitive |
| `blitnoi.ldap.userDnTemplate` | `""` | Direct bind |
| `blitnoi.ldap.attributes` | `{name = "displayName", email = "mail"}` | `st.user` keys and their attributes; any key but those the sign-in gives (`provider`, `sub`, `roles`…) |
| `blitnoi.ldap.groupBase`, `groupFilter`, `nestedGroups` | `""`, `"(member={dn})"`, `false` | Groups: `memberOf` unless searched |
| `blitnoi.ldap.roleMap`, `requiredGroup` | `{}`, `""` | Groups to roles; the group an entry must be in |
| `blitnoi.ldap.refreshInterval` | `3600.0` | How often a signed-in viewer is looked up again |

Each is set by its environment variable, as `STREAMLIT_BLITNOI_AUTH_PROVIDERS`;
the sensitive ones by their variable or `config.toml` only, never by a flag.
A table (`attributes`, `roleMap`) given by a variable or a flag is a JSON
object.

| Error | When |
|---|---|
| `auth-provider-invalid`, `auth-ldap-url-missing`, `auth-ldap-mode`, `auth-ldap-plaintext`, `auth-ldap-template`, `auth-ldap-attributes`, `auth-required-needs-xsrf`, `auth-policy-invalid`, `auth-store-sql`, `auth-store-missing`, `auth-store-invalid` | A wrong option, at startup |
| `auth-no-provider` | `bn.ext.auth.login()` or `change_password()` without providers |
| `auth-admin-required` | A member of `users` by a viewer without an administrator role |
| `auth-last-admin` | Disabling, deleting or demoting the last administrator |
| `auth-user-exists`, `auth-user-unknown`, `auth-username-invalid`, `auth-role-invalid` | A wrong account, username or role |
| `auth-not-local` | A password operation on a directory account |

[`auth_roles.py`](../../examples/bn-ext/auth_roles.py) is a report whose
sections follow the viewer's roles, and
[`auth_admin.py`](../../examples/bn-ext/auth_admin.py) the accounts page of an
administrator.
