# Functional specification: signing in with passwords the app manages, and with a company LDAP directory

| | |
|---|---|
| Source request | [streamlit/streamlit#8518](https://github.com/streamlit/streamlit/issues/8518), "Native authentication support for Streamlit", closed on 2025-01-08 by an `st.login` that speaks OpenID Connect only; its section "Other authentication protocols" names what this specification covers |
| Related requests | [#10161](https://github.com/streamlit/streamlit/issues/10161) (configure the expiration of the authentication cookie, 16 👍), [#10162](https://github.com/streamlit/streamlit/issues/10162) (come back to the last viewed page after a login, 16 👍), [#10160](https://github.com/streamlit/streamlit/issues/10160) (expose login errors, 15 👍), [#13002](https://github.com/streamlit/streamlit/issues/13002) (the sidebar is rendered before the authentication is known, closed), [#12518](https://github.com/streamlit/streamlit/issues/12518) (a login fails for users with many AD groups, closed), [Streamlit-Authenticator](https://github.com/mkhorasani/Streamlit-Authenticator) (2,086 ★, 148,000 downloads a month), [streamlit-ldap-authenticator](https://github.com/NathanChen198/streamlit-ldap-authenticator) (48 ★, 3,100 downloads a month) |
| Status | **Delivered on 2026-09-19** ([Extensions](../extensions/accounts-and-sign-in.md), [guide](../authentication.md), [directory guide](../directory.md)), the five steps of §7.3. §10 records how the delivery reads the open points, and what AC-9 was checked against |
| Date | 2026-09-19 |
| Baseline | Streamlit 1.68.0 |
| Written against | Streamlit 1.64.0, and Blitnoï at `94d294a` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | Blitnoï's `st.login`, `st.logout` and `st.user` (the signed identity cookie, [compatibility](../compatibility.md)); [5105](speci_issue_5105.md) (the `/_blitnoi/` prefix, reserved cookies); [6602](speci_issue_6602.md) (its FR-9 compares identities at a resume); [1353](speci_issue_1353.md) (catalogs, for the texts of the sign-in pages); [overload](overload.md); B4 (rustls on `ring`) |

---

## 1. Summary

Streamlit 1.42 brought `st.login`, and it speaks one protocol: OpenID
Connect. The proposal that led to it, #8518, says so on purpose, and names
what it leaves out: "looking up a username / password in a database (e.g.
Streamlit-Authenticator), or more complex delegated authentication schemes
like SAML / LDAP".

Those are the two cases of an app that runs inside a company:

- a small team, with no identity provider to register an app with, that
  wants ten accounts and a password each;
- a company whose accounts live in an LDAP directory or in Active Directory,
  on a network where no OpenID Connect provider is reachable, or none will
  be set up for one dashboard.

Both install a third-party package today. The password travels through a
widget to the script, the cookie is written by a JavaScript component, and
nothing stands between an anonymous visitor and the script: the app runs,
then decides what to hide.

Blitnoï adds, as an extension:

- **Two sign-in providers**, `"password"` and `"ldap"`, turned on by
  `blitnoi.auth.providers`. The first checks a password against a user store
  Blitnoï keeps; the second binds to the company's directory.
- **A sign-in page the server serves**, at `/_blitnoi/auth/login`. In a
  browser, a password is typed there and nowhere else: it never reaches a
  widget, the script, `st.session_state`, a log or a store.
- **The identity `st.login` already gives.** A viewer who signed in is
  `st.user`, with `is_logged_in`, `name`, `email` and `roles`, in the signed
  cookie `st.login` uses. `st.logout()` signs out. A script written for
  `st.login` needs no change.
- **A gate**, `blitnoi.auth.required`: no page, no WebSocket, no media and no
  upload for a visitor who has not signed in. The script never runs for
  them.
- **Accounts managed in the app**: `bn.ext.auth.users`, a ready-made
  `bn.ext.auth.admin_panel()`, invitation and reset links, a page where
  viewers change their own password, and the `blitnoi auth` command.
- **Roles**, local or mapped from directory groups, with
  `bn.ext.auth.require()`.

An app that sets none of these options keeps today's behavior exactly.

---

## 2. Understanding the need

### 2.1 Demand signals

Counted on 2026-09-19.

- **#8518**, opened 2024-04-17 by sfc-gh-jcarroll for the Streamlit team,
  206 👍, 47 comments, "one of the top most requested community features".
  Its second goal is "standardizing on OAuth2 & OpenID Connect as the
  natively supported protocols". On the rest: "In some cases, the existing
  plugins / components for these can work pretty well. We'd like to provide
  some hooks to make them more consistent with the native support (maybe
  similar to `st.connection`), but it may not be in the initial launch."
  No such hook has shipped. The issue was closed on 2025-01-08 when PR
  #8786 merged.
- **The same issue declines to be the gate**: "Non-goal: Replace the use of
  reverse proxy in higher security environments […] or build extremely
  hardened security into Streamlit, since it isn't our expertise."
- **Roles**: sayala-edison, 2024-05-24, 6 👍: "while SSO protects access to
  the app, it does not support role-based page access", with the
  workarounds tried, one configuration file per role among them.
  sfc-gh-jcarroll answered that roles in `st.user` plus `st.navigation`
  make it "fairly trivial", which holds only for providers that put roles in
  a claim.
- **Passwords**: kaizen63, 2024-05-29: "Please ensure that no user password
  is stored anywhere in the code. Not like in the IMHO broken ldap3 module."
  bartnaaijkens, 2024-09-27, wants "username/password with 2fa or
  google/microsoft login" on one page.
- **Custom schemes**: arkpope, 2025-01-12, asked to override the
  authentication handlers, "supporting SSO and other custom enterprise Auth
  schemes while increasing Streamlit's adoption in enterprise settings".
  jrieke, 2025-01-14: "We are not planning to do this right now."
- **Streamlit-Authenticator**: 2,086 stars, 289 forks, 148,492 downloads in
  the last month. It keeps users in a YAML file with bcrypt hashes, renders
  the login form with widgets, and writes its cookie through
  `extra-streamlit-components`. #9224 records one of the times a Streamlit
  release broke it.
- **streamlit-ldap-authenticator**: 48 stars, 3,145 downloads in the last
  month, last pushed on 2024-04-30. It depends on `ldap3` (LGPL v3), on
  `streamlit-cookies-controller` for its cookie, and on
  `streamlit-rsa-auth-ui`, a component, for its form.
- **#13002**, closed: "Unauthenticated users can briefly see and click
  sidebar navigation links before `st.stop()` halts the script". That is
  what a login the script performs costs.
- **#10161**, **#10162** and **#10160**, opened by jrieke on 2025-01-10 and
  still open: the cookie's 30 days cannot be changed, a login lands on the
  main page, and its errors are not shown.
- **#12518**, closed, 5 👍: a user in more than 50 AD groups could not log
  in, because "the cookie size was above the browser limit": the groups
  "are all stored in the cookie".

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **App developer** in a small team | Ten accounts with passwords, without registering an app with an identity provider, and without a third-party component. |
| **App developer** in a company | The accounts people already have, from LDAP or Active Directory, and roles from the groups they are already in. |
| **Administrator of the app** | Create, disable and unlock accounts, grant roles and reset a password from the app, without ever knowing anyone's password. |
| **Viewer** | One sign-in page, a password manager that fills it, a way to change the password, and the page they asked for once signed in. |
| **Operator** | Nothing served to a visitor who has not signed in; several replicas; a command line to bootstrap and to repair. |
| **Security reviewer** | Password hashes that resist an offline attack, throttling that protects the directory's lockout policy, revocation that takes effect, an audit trail, and no password anywhere but the hash. |

### 2.3 Needs derived from the discussion

- **N1. Sign in with a username and a password** the app's own store holds.
- **N2. Sign in with the company's directory**, LDAP or Active Directory,
  over TLS.
- **N3. The same identity API.** `st.user`, `st.logout()` and the cookie
  behave as after `st.login`, so that scripts and the rest of Blitnoï
  (6602's identity check) see one kind of viewer.
- **N4. A password is never in the script's reach** (kaizen63).
- **N5. A gate before the script** (#13002, the reverse proxy of #8518).
- **N6. Roles**, from the store and from directory groups, that do not
  travel in a cookie (#12518).
- **N7. Accounts managed in the app**, by people with a role for it.
- **N8. Revocation that works**: disabling an account, changing a password
  and signing out end what they should end, open pages included.
- **N9. Resistance to guessing**, without letting an attacker lock the
  company's directory accounts through the app.
- **N10. Several replicas** share users, sign-ins and throttling.
- **N11. Nothing changes** for an app that does not ask for it.

### 2.4 What Streamlit 1.64 and Blitnoï do today

**Streamlit 1.64.0**:

- `st.login(provider)` reads `[auth]` in `secrets.toml` and redirects to an
  OpenID Connect provider through Authlib. `validate_auth_credentials`
  (`streamlit/auth_util.py`) raises `StreamlitAuthError` unless the section
  has `redirect_uri`, `cookie_secret`, `client_id`, `client_secret` and
  `server_metadata_url`. There is no other provider type, and no hook for
  one.
- The identity is the signed cookie `_streamlit_user`, valid 30 days
  (#10161), read when the WebSocket connects, and only when the connection
  carries the XSRF token. `server.trustedUserHeaders` adds what a proxy
  vouches for.
- Nothing is refused to an anonymous visitor. The script runs, and chooses
  what to show: `if not st.user.is_logged_in: … st.stop()`.
- There is no user store, no role, no page of Streamlit's own, and no
  `AppTest` way to be someone.

**Blitnoï today** has all of that, as Streamlit has it:

- `python/blitnoi/_auth.py` is adapted from `streamlit.auth_util`: the cookie
  names (`USER_COOKIE_NAME`, line 41), the 30 days
  (`AUTH_COOKIE_MAX_AGE_SECONDS`, line 44), the signed values, and
  `user_info_for_connection` (line 595), which tells who the viewer of a new
  connection is.
- `python/blitnoi/_auth_routes.py` answers `/auth/login`, `/auth/logout` and
  `/oauth2callback` (`_ROUTES`, line 658), which
  `crates/blitnoi-server/src/lib.rs` routes to it (lines 123–125).
- `python/blitnoi/_user.py` has `login` (line 44), `logout` (line 56) and
  `st.user`, which reports `is_logged_in = False` only when `secrets.toml`
  has an `[auth]` section (line 82).
- `crates/blitnoi-server/src/ws.rs` trusts the cookie under Streamlit's rule
  (`cookie_trusted`, line 105).
- A script sends the browser to a URL with `_blitnoi.auth_redirect`
  (`crates/blitnoi-py/src/runner.rs:502`).

What this specification needs is therefore a second way to obtain the same
cookie, a store behind it, and a check before the routes.

---

## 3. Goals and non-goals

### Goals

- **G1.** A `"password"` provider: a user store, password hashing, a
  password policy (N1).
- **G2.** An `"ldap"` provider: search and bind, or direct bind, over TLS,
  with attributes and groups mapped to `st.user` (N2, N6).
- **G3.** Sign-in pages Blitnoï serves, which give the identity `st.login`
  gives (N3, N4).
- **G4.** `blitnoi.auth.required`, the gate (N5).
- **G5.** Roles, `bn.ext.auth.require()` and `bn.ext.auth.has_role()` (N6).
- **G6.** `bn.ext.auth.users`, `bn.ext.auth.admin_panel()`, invitation and
  reset links, and the `blitnoi auth` command (N7).
- **G7.** Sign-ins the server can revoke, and throttling (N8, N9).
- **G8.** A store several replicas share, and a custom store (N10).
- **G9.** Every valid Streamlit 1.64 script behaves exactly as on Streamlit
  when no option is set (P-1, P-2).

### Non-goals

- **Replacing OpenID Connect.** `st.login(provider)` is unchanged, and an
  app may offer both (FR-5).
- **SAML, Kerberos, SPNEGO and NTLM.** Single sign-on without a form stays
  the job of a proxy and of `server.trustedUserHeaders` (§9, Q7).
- **Sending e-mail.** Blitnoï makes invitation and reset links; delivering
  them is the administrator's, or the app's (§9, Q5).
- **Self-registration.** An account exists because an administrator, the
  command line or the directory made it.
- **A second factor** (§9, Q4).
- **Writing to the directory.** Blitnoï never changes an LDAP password or
  entry.
- **Permissions finer than roles.** What a role may do is the script's
  decision, with `has_role`.
- **A login form made of widgets** (§9, Q1).

---

## 4. Functional requirements

### 4.1 Providers and the identity

**FR-1. `blitnoi.auth.providers`** lists the providers in use: `"password"`,
`"ldap"`, or both. The default, an empty list, leaves everything below
inert (C-1).

**FR-2. One store record per username.**

- A username is compared after Unicode NFKC normalization and case folding,
  and is 1 to 128 characters with no control character.
- Each record names its provider. A record of `"password"` is never checked
  against the directory, and a record of `"ldap"` has no hash and is never
  checked against one: neither provider can answer for the other's
  accounts.
- A username with no record is tried against the directory, when `"ldap"`
  is in use. If the directory accepts it, a record is made (FR-16).
- With both providers, local accounts keep working when the directory is
  unreachable. This is how an administrator gets in to find out why.

**FR-3. The cookie.** A sign-in sets `_streamlit_user`, signed as
`st.login` signs it, with the attributes `st.login` gives it and a
`Max-Age` of `blitnoi.auth.sessionTtl`. Its payload is small and fixed:

| Key | Value |
|---|---|
| `is_logged_in` | `true` |
| `provider` | `"password"` or `"ldap"` |
| `sub` | For `"password"`, the record's identifier, a UUID. For `"ldap"`, the entry's distinguished name (§9, Q8). |
| `preferred_username` | The username, as the record holds it. |
| `sid` | The identifier of the sign-in (FR-20), 256 random bits. |
| `iat`, `exp` | When the sign-in was made, and when it ends. |
| `origin` | The origin the sign-in page was served on, which `_parse_decoded_user_cookie` compares with the WebSocket's, as for `st.login`. |

No name, e-mail address, role or group is in the cookie (N6, #12518). No
`_streamlit_user_tokens` cookie is set: there is no token to expose.

**FR-4. `st.user`.** When a connection presents such a cookie, the server
checks the sign-in (FR-20), reads the record, and gives the script:

| `st.user` key | Value |
|---|---|
| `is_logged_in`, `provider`, `sub`, `preferred_username` | From the cookie. |
| `name`, `email` | From the record; for `"ldap"`, as the directory gave them at the last sign-in or refresh (FR-17). |
| `roles` | A sorted list of strings (FR-22). |

- `st.user.is_logged_in` is `False`, not missing, for an anonymous viewer
  once `blitnoi.auth.providers` is set, as it is once `[auth]` is set.
- `st.user.tokens` is empty.
- `server.trustedUserHeaders` still overrides, as today.

**FR-5. Signing in and out from a script.**

| Call | Meaning |
|---|---|
| `bn.ext.auth.login(next=None)` | Sends the browser to the sign-in page. After the sign-in it comes back to `next`, by default the page and the query parameters it was on (#10162). |
| `st.login()` | With no argument, when `blitnoi.auth.providers` is set and `[auth]` has no default provider: the same. Streamlit raises `StreamlitAuthError` there, so no valid script changes (§9, Q2). |
| `st.login("google")` | Unchanged. |
| `st.logout()` | Unchanged for the script. `/auth/logout` also ends the sign-in (FR-20), and asks no provider for a logout URL when the identity is not OpenID Connect's. |
| `bn.ext.auth.change_password()` | Sends the browser to the page of FR-12. Raises `auth-not-local` for a directory identity. |

A script that uses only `st.user`, `st.login()` and `st.logout()` therefore
runs on Streamlit with OpenID Connect and on Blitnoï with a directory.

### 4.2 The sign-in pages

**FR-6. Endpoints**, below `/_blitnoi/auth/` (A-10), under
`server.baseUrlPath`:

| Endpoint | Methods | Purpose |
|---|---|---|
| `login` | `GET`, `POST` | The sign-in form, and its submission. |
| `password` | `GET`, `POST` | A signed-in local viewer changes their password (FR-12). |
| `reset` | `GET`, `POST` | Choosing a password from an invitation or a reset link (FR-13). |

Signing out stays at Streamlit's `/auth/logout`.

**FR-7. What the pages are.**

- Documents of Blitnoï's own, not the app: plain HTML and an inline
  `<style>`, **without any script**, or resource from another origin. They
  work with JavaScript disabled.
- They look like a form of the app: the colors, sizes and spacings the
  frontend gives `st.form`, `st.text_input`, a primary
  `st.form_submit_button`, `st.error`, `st.info` and `st.caption`, at its
  light and dark themes. They follow the app's theme options (`theme.base`,
  `theme.primaryColor`, `theme.backgroundColor`,
  `theme.secondaryBackgroundColor`, `theme.textColor`, `theme.font`), and
  show `blitnoi.auth.title` and `blitnoi.auth.message`.
- All they load is the font of `theme.font`, which the server sends from
  the frontend bundle at `/_blitnoi/auth/font/{sans-serif,serif,monospace}`:
  the gate keeps `/static/` from a visitor with no identity, and leaves
  these three paths open. Without the pages they are 404.
- Their texts come from the catalogs of 1353, in the language
  `blitnoi.i18n` chooses, English otherwise.
- Every field has a `<label>`; the fields carry `autocomplete="username"`,
  `"current-password"` and `"new-password"`, so that password managers
  work; an error is in an element with `role="alert"` that the field names
  with `aria-describedby`, and the keyboard focus goes to the first field in
  error. The texts of the pages meet WCAG 2.2 AA contrasts at both themes,
  captions included, which the frontend fades further. Two things are the
  frontend's, below AA at its default theme, so that the pages look like
  the app behind them: the primary button's white text on
  `theme.primaryColor` (3.3:1 on `#ff4b4b`; black where white is below
  3:1), and fields that a background marks, without a border until they
  have the focus (1.4.11).
- Responses carry `Cache-Control: no-store`,
  `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, and
  `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline';
  font-src 'self'; form-action 'self'; frame-ancestors 'none';
  base-uri 'none'`.
- When `[auth]` names OpenID Connect providers and
  `blitnoi.auth.showOidcProviders` is set, the sign-in page lists them as
  links to `/auth/login`, below the form. With no provider of this
  specification in use but the gate on, the page is that list alone.

**FR-8. Submitting the sign-in form.** In order:

1. The request is refused with 403 unless it is same-origin (`Origin`, and
   `Sec-Fetch-Site` when present) and carries the form's token: a random
   value in the cookie `blitnoi_auth_csrf` (`HttpOnly`, `SameSite=Strict`,
   `Path` of the endpoints) whose HMAC is a hidden field. This stops a
   cross-site sign-in.
2. A username or a password that is empty, or longer than 128 characters
   or 1,024 bytes, fails without any check. **An empty password never
   reaches the directory**: most directories answer such a bind with
   success (RFC 4513, §5.1.2).
3. Throttling (FR-21) may refuse the attempt.
4. The record's provider, or the directory (FR-2), checks the password.
5. On success: a sign-in is recorded (FR-20), the cookie is set (FR-3), and
   the browser is sent, with 303, to `next`.
6. On failure: the form again, with 200, the username kept, the password
   not, and one message for every cause: **"Incorrect username or
   password."** An unknown username, a wrong password, a disabled account,
   a directory entry outside `requiredGroup`: nothing tells them apart, in
   the text or in the time it takes (FR-10). A directory that cannot be
   reached gives **"Signing in is unavailable. Try again in a moment."**,
   which answers #10160 for this provider.

**FR-9. `next`** is kept only if it is a path below `server.baseUrlPath`,
with no scheme, host, backslash or leading `//`. Anything else is replaced
by the app's main page, silently.

### 4.3 Local passwords

**FR-10. Hashing.**

- Argon2id, stored as a PHC string with its parameters and a 16-byte random
  salt. The defaults are OWASP's: 19 MiB of memory, 2 passes, 1 lane
  (`blitnoi.users.hashMemory`, `blitnoi.users.hashTime`).
- Hashing runs outside the interpreter lock, and at most
  `blitnoi.users.maxConcurrentHashes` at once, so that a burst of sign-ins
  costs a known amount of memory. Attempts beyond wait, then get 503 with
  `Retry-After`, as [overload](overload.md) answers.
- A hash made with other parameters is remade at the next successful
  sign-in.
- bcrypt hashes (`$2a$`, `$2b$`, `$2y$`) are verified, never made: they come
  from an import (FR-19), and are replaced by Argon2id at the next sign-in.
- An unknown username costs a verification against a fixed hash, so that
  time tells nothing.

**FR-11. Password policy**, as NIST SP 800-63B has it.

- At least `blitnoi.users.minLength` characters (12 by default), at most
  128, counted in code points after NFKC normalization. Every character is
  allowed, spaces included.
- No composition rule, and no expiry.
- Refused: the username, the e-mail address, `blitnoi.auth.title`, and the
  entries of a list of common passwords shipped with Blitnoï
  (`blitnoi.users.denyCommon`).
- The page says which rule failed.

**FR-12. Changing one's password.** `/_blitnoi/auth/password` asks for the
current password and the new one, twice. On success it ends the account's
other sign-ins (FR-20), keeps this one, and records the change. A record
with `must_change` set is sent there after signing in, before anything
else.

**FR-13. Invitation and reset links.**

- `users.invite()` and `users.reset_link()` (FR-18) return a URL to
  `/_blitnoi/auth/reset?token=…`. An administrator hands over a link, never
  a password: only the account's owner types it.
- The token is 256 random bits. The store keeps its SHA-256 only. It works
  once, until `blitnoi.users.inviteTtl` (7 days) or `blitnoi.users.resetTtl`
  (1 hour), and making a new one cancels the old ones.
- Choosing a password through a link ends every sign-in of the account and
  unlocks it.
- The token is never logged, and the page's `Referrer-Policy` keeps it out
  of other sites' logs.

### 4.4 The directory

**FR-14. Connection.**

- `blitnoi.ldap.url` holds one URL or several, tried in order.
- `ldaps://` is TLS from the start; `ldap://` requires
  `blitnoi.ldap.startTls`. A connection in clear is refused unless
  `blitnoi.ldap.allowPlaintext` is set, which logs a warning at startup.
- Certificates are verified against the system's trust store, or
  `blitnoi.ldap.caFile`. There is no option to skip the verification.
- `blitnoi.ldap.timeout` (5 seconds) bounds the connection and each
  operation. Referrals are not followed.

**FR-15. Finding and checking the user.** Two modes:

| Mode | Set | How |
|---|---|---|
| **Search, then bind** | `bindDn`, `bindPassword`, `userBase`, `userFilter` | The service account searches `userBase` with `userFilter`, `(uid={username})` by default, `(sAMAccountName={username})` for Active Directory. Exactly one entry must match. Blitnoï then binds as that entry with the password, on a connection of its own, closed afterwards. |
| **Direct bind** | `userDnTemplate` | Blitnoï binds as `uid={username},ou=people,dc=example,dc=org`, or as `{username}@example.org` for Active Directory, then reads the entry with that connection. |

- `{username}` is escaped as RFC 4515 says in a filter and as RFC 4514 says
  in a name. A username cannot change the filter.
- `blitnoi.ldap.requiredGroup`, when set, refuses entries that are not
  members.
- An Active Directory entry whose `userAccountControl` says it is disabled
  is refused.
- The password is held for the bind and dropped. It is never cached: every
  sign-in asks the directory.

**FR-16. Attributes and groups.**

- `blitnoi.ldap.attributes` maps `st.user` keys to attributes. Its default is
  `{name = "displayName", email = "mail"}`, with `cn` when `displayName` is
  missing.
- Groups are read from the entry's `memberOf`, or, when
  `blitnoi.ldap.groupBase` is set, by searching it with
  `blitnoi.ldap.groupFilter` (`(member={dn})` by default).
  `blitnoi.ldap.nestedGroups` follows nested groups with Active Directory's
  matching rule `1.2.840.113556.1.4.1941`.
- `blitnoi.ldap.roleMap` maps group names to roles:
  `{"cn=bi-admins,ou=groups,dc=example,dc=org" = "admin"}`. Names are
  compared as distinguished names, case-insensitively. **A group the map
  does not name gives nothing**: a viewer in four hundred groups has the
  roles the app knows (#12518).
- The first sign-in makes the record, with the provider `"ldap"`, the name,
  the e-mail address and the mapped roles. Each sign-in updates them.

**FR-17. Refresh.** With a service account, a signed-in directory viewer is
looked up again at most every `blitnoi.ldap.refreshInterval` (1 hour), at a
connection or at a recheck (FR-20). An entry that is gone, disabled or out
of `requiredGroup` ends the account's sign-ins; changed attributes and
groups update the record. With direct bind there is nothing to look up
with, and the documentation recommends a short `sessionTtl` (D-4).

### 4.5 Managing accounts

**FR-18. `bn.ext.auth.users`.**

```python
import blitnoi as bn

users = bn.ext.auth.users
user = users.create(
    "alice", name="Alice Martin", email="alice@example.org", roles=["analyst"]
)
link = users.invite("alice")  # a URL to give to Alice
```

| Member | Meaning |
|---|---|
| `users.list()`, `users.get(username)` | `User` values: `username`, `provider`, `name`, `email`, `roles`, `local_roles`, `enabled`, `locked_until`, `must_change`, `created_at`, `last_login_at`, `password_changed_at`. Never a hash. |
| `users.create(username, *, name=None, email=None, roles=())` | A local account with no password: nobody can sign in to it until its owner follows an invitation. |
| `users.update(username, *, name=…, email=…)` | For local accounts. A directory account's name and address are the directory's. |
| `users.set_roles(username, roles)` | The account's local roles (FR-22). |
| `users.disable(username)`, `users.enable(username)` | Disabling ends the account's sign-ins. |
| `users.unlock(username)` | Clears throttling (FR-21). |
| `users.delete(username)` | Removes the record, its sign-ins and its links. |
| `users.invite(username)`, `users.reset_link(username)` | FR-13. `reset_link` raises `auth-not-local` for a directory account. |
| `users.sign_ins(username)`, `users.revoke_sign_ins(username)` | When and from where an account is signed in, and ending it everywhere. |

- **No member takes or returns a password.**
- In a session, the members need a viewer whose roles include one of
  `blitnoi.auth.adminRoles` (`["admin"]`), and raise `auth-admin-required`
  otherwise. Outside a session (a lifespan, a script of the operator's,
  the command line) they are not restricted: whoever runs code in the
  server's process already has the store.
- An administrator cannot disable, delete or take the last administrator
  role from the last enabled administrator: `auth-last-admin`.
- Every change is an audit event (FR-26).

**FR-19. The admin panel and the command line.**
`bn.ext.auth.admin_panel()` renders account management with Streamlit's own
elements: the list of accounts with their state, and
dialogs to create, invite, grant roles, disable, unlock, reset and end
sign-ins. It shows a link once, in an `st.code` block, for the
administrator to copy. It follows FR-18's rules, and shows
`bn.ext.auth.require`'s message (FR-23) to anyone else.

**`blitnoi auth`** (A-8) does the same from a terminal, on the store the
configuration names:

| Command | Meaning |
|---|---|
| `blitnoi auth user add <name> [--role …] [--invite]` | Creates an account; asks for a password twice without echo, or prints an invitation. This is how the first administrator is made. |
| `blitnoi auth user list`, `show`, `roles`, `disable`, `enable`, `unlock`, `delete`, `passwd`, `invite`, `reset`, `revoke` | As FR-18. |
| `blitnoi auth ldap check [<username>]` | Connects, binds the service account, and says what it found: the entry, its attributes, its groups and the roles they map to. With a username, asks for the password and tries the bind. It prints each step, since a directory that says no says little. |
| `blitnoi auth import --from streamlit-authenticator <config.yaml>` | Creates the accounts of a Streamlit-Authenticator file: usernames, names, addresses, roles and bcrypt hashes (FR-10). Reports what it skipped. |

### 4.6 Sign-ins, throttling and roles

**FR-20. Sign-ins the server knows.**

- Each sign-in is a row: the SHA-256 of `sid`, the username, when it was
  made, when it ends, the address and the user agent it came from.
- A cookie whose `sid` names no live row is no identity: the viewer is
  anonymous, and the cookie is cleared at the next HTTP response. Since a
  copy of a cookie dies with its row, signing out is signing out.
- A row ends at `/auth/logout`, at `exp`, when its account is disabled or
  deleted, when its password changes (FR-12, FR-13), and at
  `revoke_sign_ins`.
- A session whose browser is connected is checked again every
  `blitnoi.auth.recheckInterval` (5 minutes), and at once in the process
  where the change was made. A session whose sign-in ended is closed, and
  its browser is sent to the sign-in page, or, without the gate, run again
  as an anonymous viewer. A session whose roles or name changed gets the
  new `st.user` and one rerun.
- `blitnoi.auth.sessionTtl` is 30 days by default, Streamlit's (#10161, §9,
  Q3). It applies to the sign-ins of this specification only.

**FR-21. Throttling.**

- **Per username**, as submitted and normalized, whether or not it exists:
  after `blitnoi.auth.maxAttempts` (5) failures in a row, attempts are
  refused for `blitnoi.auth.lockoutTime` (60 seconds), doubling at each
  further failure, up to 15 minutes. A success, `users.unlock()` and a reset
  clear it. Nothing is locked for good, so that guessing at a username does
  not take its owner's account away.
- **Per address**: at most `blitnoi.auth.maxAttemptsPerAddress` (30) attempts
  a minute, behind a proxy the address `st.context.ip_address` reports.
- A refused attempt gets **"Too many attempts. Try again in <time>."**, with
  429 and `Retry-After`, and **never reaches the directory**: a company's
  lockout policy is then out of reach through the app (N9).
- The counters live in the user store, so that replicas share them.

**FR-22. Roles.** A role is a string of 1 to 64 characters among letters,
digits, `-`, `_`, `.` and `:`. An account's roles are its local roles
(`users.set_roles`) and, for a directory account, those its groups map to
(FR-16). `admin` has no meaning of its own beyond `blitnoi.auth.adminRoles`.

**FR-23. `bn.ext.auth.require` and `has_role`.**

```python
bn.ext.auth.require()  # anyone signed in
bn.ext.auth.require("analyst", "admin")  # one of these roles

pages = [st.Page("home.py")]
if bn.ext.auth.has_role("admin"):
    pages.append(st.Page("admin.py"))
st.navigation(pages).run()
```

- `require(*roles, message=None)`: an anonymous viewer is sent to the
  sign-in page, as `bn.ext.auth.login()` does. A viewer without any of the
  roles sees `message`, by default "You do not have access to this page.",
  and the run stops, as `st.stop()` stops it.
- `has_role(*roles)` is `True` when the viewer has one of them.
- Both read `st.user.roles`, so they also work with an OpenID Connect
  provider that puts a `roles` claim there.

### 4.7 The gate

**FR-24. `blitnoi.auth.required`.** When it is set, the server answers a
visitor with no identity (FR-20, or `st.login`'s cookie):

| Request | Answer |
|---|---|
| A page (`GET`, `Accept: text/html`) | 303 to the sign-in page, with `next`. |
| The WebSocket `/_stcore/stream` | 401 at the handshake. No session is made, and no script runs. |
| `/media/`, `/_stcore/upload_file/`, `/component/`, `/_stcore/bidi-components/`, `/_stcore/host-config`, `/app/static/`, `/static/`, the rest of `/_blitnoi/`, and the routes of an `st.App` | 401. |
| `/_blitnoi/auth/`, `/auth/`, `/oauth2callback`, the health checks (`/_stcore/health`, `/healthz`, `/_stcore/script-health-check`), `/_stcore/metrics`, which monitoring reads without a cookie, and the prefixes in `blitnoi.auth.publicPaths` | As without the gate. |

- The gate needs `server.enableXsrfProtection`, since the cookie counts
  only under it (§2.4). Without it, the server refuses to start:
  `auth-required-needs-xsrf`.
- An identity from `server.trustedUserHeaders` does not open the gate: a
  deployment that trusts its proxy for identities trusts it for access.
- A refused visitor does not count for [overload](overload.md), holds no
  session, and is one `debug` log line.
- With the gate on and no enabled account, the server starts, and logs once
  how to make the first administrator.

### 4.8 The store

**FR-25. `blitnoi.users.backend`.**

| Value | Store |
|---|---|
| `"sqlite"` (default) | A file, `.blitnoi/users.db` beside the app's main script unless `blitnoi.users.url` names another, created with mode `0600`, through Python's `sqlite3`. One server. |
| `"sql"` | Any database SQLAlchemy reaches, named by `blitnoi.users.url`, with the `sql` extra. For several replicas. |
| `"custom"` | `blitnoi.users.store = "package.module:factory"`, a callable that returns a `bn.ext.auth.UserStore`, as 5849's FR-24 does for caches. |

- The store holds accounts, sign-ins, links and throttling counters. Its
  schema carries a version, and a server migrates an older one at startup,
  under a lock.
- `UserStore` is the interface the two built-in stores implement, published
  in `bn.ext.auth` (A-2). Its operations are atomic where FR-13 and FR-21
  need them: using a link up, and counting a failure.
- A store that cannot be reached fails sign-ins with FR-8's "unavailable"
  message. Sessions already connected go on until a recheck finds the store
  again.

**FR-26. Audit and metrics.**

- The logger `blitnoi.auth` writes one `info` line per event: sign-in,
  failure, refusal by throttling, sign-out, password change, link made and
  used, each change of FR-18, and each ended sign-in, with the time, the
  address, the provider and the username.
- **A username that matches no record is logged as the first 8 hexadecimal
  digits of its SHA-256**: people type passwords into username fields.
- No line ever holds a password, a hash, a token, a `sid` or a cookie.
- `/_stcore/metrics` gains `blitnoi_auth_sign_ins` by `provider` and
  `result`, `blitnoi_auth_throttled`, `blitnoi_auth_active_sign_ins`,
  `blitnoi_auth_hash_waiting`, `blitnoi_auth_ldap_seconds` and
  `blitnoi_auth_gate_refusals`, once a provider or the gate is in use.

### 4.9 Configuration

**FR-27.** Three tables (K-1), set like Streamlit's options (K-3), not
scriptable (K-4). The environment variables are derived as K-3 says
(`STREAMLIT_BLITNOI_AUTH_PROVIDERS`, and so on).

`[blitnoi.auth]`:

| Option | Type | Default | Meaning |
|---|---|---|---|
| `blitnoi.auth.providers` | `list[str]` | `[]` | `"password"`, `"ldap"` (FR-1). |
| `blitnoi.auth.required` | `bool` | `false` | The gate (FR-24). |
| `blitnoi.auth.publicPaths` | `list[str]` | `[]` | Path prefixes the gate lets through. |
| `blitnoi.auth.sessionTtl` | `float`, seconds | `2592000.0` | How long a sign-in lasts (FR-20). |
| `blitnoi.auth.recheckInterval` | `float`, seconds | `300.0` | How often a connected session's sign-in is checked (FR-20). |
| `blitnoi.auth.adminRoles` | `list[str]` | `["admin"]` | Who may manage accounts (FR-18). |
| `blitnoi.auth.maxAttempts` | `int` | `5` | Failures before a username is throttled (FR-21). |
| `blitnoi.auth.lockoutTime` | `float`, seconds | `60.0` | The first refusal's length. |
| `blitnoi.auth.maxAttemptsPerAddress` | `int` | `30` | Attempts a minute from one address. |
| `blitnoi.auth.title`, `blitnoi.auth.message` | `str` | `""` | What the sign-in page shows above and below its heading. |
| `blitnoi.auth.showOidcProviders` | `bool` | `true` | List `[auth]`'s providers on the page (FR-7). |

`[blitnoi.users]`:

| Option | Type | Default | Meaning |
|---|---|---|---|
| `blitnoi.users.backend` | `str` | `"sqlite"` | FR-25. |
| `blitnoi.users.url` | `str`, *sensitive* | `""` | A file for `"sqlite"`, a database URL for `"sql"`. |
| `blitnoi.users.store` | `str` | `""` | The factory of a `"custom"` store. |
| `blitnoi.users.minLength` | `int` | `12` | FR-11. At least 8. |
| `blitnoi.users.denyCommon` | `bool` | `true` | Refuse common passwords. |
| `blitnoi.users.hashMemory` | `int`, KiB | `19456` | FR-10. At least 8192. |
| `blitnoi.users.hashTime` | `int` | `2` | Argon2id passes. |
| `blitnoi.users.maxConcurrentHashes` | `int` | `4` | FR-10. |
| `blitnoi.users.inviteTtl`, `blitnoi.users.resetTtl` | `float`, seconds | `604800.0`, `3600.0` | FR-13. |

`[blitnoi.ldap]`:

| Option | Type | Default | Meaning |
|---|---|---|---|
| `blitnoi.ldap.url` | `str` or `list[str]` | `""` | FR-14. |
| `blitnoi.ldap.startTls`, `blitnoi.ldap.allowPlaintext` | `bool` | `false` | FR-14. |
| `blitnoi.ldap.caFile` | `str` | `""` | A PEM file of authorities. |
| `blitnoi.ldap.timeout` | `float`, seconds | `5.0` | FR-14. |
| `blitnoi.ldap.bindDn` | `str` | `""` | The service account (FR-15). |
| `blitnoi.ldap.bindPassword` | `str`, *sensitive* | `""` | Its password. |
| `blitnoi.ldap.userBase`, `blitnoi.ldap.userFilter` | `str` | `""`, `"(uid={username})"` | Search, then bind. |
| `blitnoi.ldap.userDnTemplate` | `str` | `""` | Direct bind. |
| `blitnoi.ldap.attributes` | `dict` | `{name = "displayName", email = "mail"}` | FR-16. |
| `blitnoi.ldap.groupBase`, `blitnoi.ldap.groupFilter` | `str` | `""`, `"(member={dn})"` | FR-16. |
| `blitnoi.ldap.nestedGroups` | `bool` | `false` | FR-16. |
| `blitnoi.ldap.roleMap` | `dict` | `{}` | Group names to roles. |
| `blitnoi.ldap.requiredGroup` | `str` | `""` | FR-15. |
| `blitnoi.ldap.refreshInterval` | `float`, seconds | `3600.0` | FR-17. |

The cookie is signed with `server.cookieSecret`, as `st.login`'s is when
`[auth]` gives none. Replicas must share it, as they already must.

### 4.10 Validation and errors

**FR-28.** Invalid use raises `StreamlitAPIException` with a stable
`error_id` (A-9); invalid configuration stops the server at startup with
the same message.

| Condition | Message | `error_id` |
|---|---|---|
| An unknown provider | ``Invalid value in blitnoi.auth.providers: "<value>". Expected "password" or "ldap".`` | `auth-provider-invalid` |
| `bn.ext.auth.login()`, or `st.login()` with no argument and no `[auth]`, without providers | ``bn.ext.auth.login() needs blitnoi.auth.providers.`` For `st.login()`, Streamlit's `StreamlitAuthError`, unchanged. | `auth-no-provider` |
| `"ldap"` without `blitnoi.ldap.url` | ``blitnoi.auth.providers has "ldap" but blitnoi.ldap.url is not set.`` | `auth-ldap-url-missing` |
| Neither mode of FR-15, or both | ``Set either blitnoi.ldap.userDnTemplate, or blitnoi.ldap.bindDn with blitnoi.ldap.userBase.`` | `auth-ldap-mode` |
| A clear-text URL | ``blitnoi.ldap.url "<url>" is not encrypted. Use ldaps://, or set blitnoi.ldap.startTls.`` | `auth-ldap-plaintext` |
| A filter or a template without `{username}` | ``<option> must contain {username}.`` | `auth-ldap-template` |
| The gate without XSRF protection | ``blitnoi.auth.required needs server.enableXsrfProtection.`` | `auth-required-needs-xsrf` |
| A management call by a viewer without the role | ``Managing accounts needs one of the roles <roles>.`` | `auth-admin-required` |
| The last administrator | ``"<username>" is the last administrator.`` | `auth-last-admin` |
| A username that exists, or does not | ``The account "<username>" already exists.`` / ``There is no account "<username>".`` | `auth-user-exists`, `auth-user-unknown` |
| An invalid username or role | ``Invalid username`` / ``Invalid role: "<value>".`` and the rule | `auth-username-invalid`, `auth-role-invalid` |
| A password operation on a directory account | ``"<username>" signs in with the directory, which holds its password.`` | `auth-not-local` |
| `"sql"` without SQLAlchemy, or without a URL | ``blitnoi.users.backend is "sql": install blitnoi[sql] and set blitnoi.users.url.`` | `auth-store-sql` |
| `"custom"` without a factory, or a factory that returns something else | as 5849's `cache-storage-manager-missing` and `-invalid`, naming `blitnoi.users.store` | `auth-store-missing`, `auth-store-invalid` |
| `minLength` below 8, `hashMemory` below 8192 | ``<option> must be at least <minimum>.`` | `auth-policy-invalid` |

### 4.11 Interaction with existing behavior

**FR-29.**

- **`st.login` with OpenID Connect.** Unchanged, and usable beside these
  providers. Its identities open the gate, have no row in FR-20's table, and
  keep Streamlit's 30 days.
- **Durable sessions (6602).** Its FR-9 compares `provider` and `sub`: a
  session is not resumed by another account, and a session whose sign-in
  ended is not resumed.
- **Browser storage (5105).** `blitnoi_auth_csrf` joins the reserved cookie
  names of its FR-10.
- **Overload.** Hashing has its own cap (FR-10); the sign-in pages are
  served when the server turns new sessions away, and say so after the
  sign-in, as the app's page does.
- **Shared state (10067), background tasks (6687).** A task started by a
  viewer goes on when their sign-in ends; its results reach no one, as when
  a session ends.
- **`st.App`.** The endpoints are mounted as `/auth/*` are. An `st.App`
  with routes or middleware is a Starlette application in front of Blitnoï's
  server, which it reaches over the loopback interface
  (`python/blitnoi/_app.py`): the gate applies in that front, to the App's
  own routes too (FR-24), and throttling counts the browser's address, not
  the loopback's. An `st.App` in another ASGI app keeps the gate for the
  paths it serves.
- **Static snapshots (611).** `blitnoi export` runs the script with no
  viewer; `bn.ext.auth.require()` stops such a run, and the export says why.
- **`AppTest`** (A-3). The `st.user` of the next run, without a store, is
  Streamlit's `AppTest.user` (1.67, #17611), a dict such as
  `{"is_logged_in": True, "provider": "password", "preferred_username":
  "alice", "roles": ["analyst"]}`; `bn.ext.auth.users` works on a store in
  memory that the test fills. Blitnoï's `AppTest.login()` and
  `AppTest.logout()`, which set the same dict, were removed at the 1.67
  upgrade, without an alias (policy A-5).

---

## 5. Compatibility requirements

- **C-1. Inert until used** (P-2). With the defaults, no endpoint below
  `/_blitnoi/auth/` exists (404), no store file is created, no cookie is set,
  `st.user` and `st.login()` behave as today, and the protobufs, logs and
  `index.html` are those of today.
- **C-2. Ambient** (P-3). `blitnoi.auth.required` changes the environment
  without the script asking. What a script could observe is: `st.user` is
  always a signed-in viewer, and a session can be closed by the server
  (FR-20). Neither changes the outcome of a valid Streamlit script, each
  has a parity scenario, and the option turns them off.
- **C-3. `st.login()` with no argument** (FR-5) changes only a call that
  raises on Streamlit, and only when `blitnoi.auth.providers` is set.
- **C-4. Portability** (A-7). A script that uses `st.user`, `st.login()` and
  `st.logout()` runs on both. `bn.ext.auth` raises `AttributeError` on
  Streamlit; the documentation gives the `hasattr(st, "ext")` pattern for
  `require` and `has_role`.
- **C-5. Frontend: Tier 0.** The bundle, the protobufs and `index.html` are
  untouched. The browser is sent to the sign-in page as `st.login` sends it
  to a provider, and `admin_panel` is made of Streamlit's elements.
- **C-6. An exception to state** (policy §1). The sign-in pages are
  documents Blitnoï serves that are not the app, which the policy's tiers do
  not cover. This specification holds them to a stricter rule than Tier 1:
  below `/_blitnoi/`, no script at all, no resource from elsewhere (all a
  page loads is the theme's font, from the server itself), and a
  `Content-Security-Policy` that enforces both (FR-7). The policy should
  record this as the rule for any page of Blitnoï's own.
- **C-7. Convergence** (A-5). If Streamlit ships the hooks #8518 mentions,
  or a provider type in `[auth]`, Blitnoï takes its names and semantics at
  the baseline upgrade, keeps `bn.ext.auth` as an alias for one minor
  release, and keeps the store, whose format does not depend on the API.

---

## 6. Documentation requirements

- **D-1.** An "Accounts and sign-in" section of `docs/extensions.md`: the
  two providers, the gate, the options that matter, and the script of
  FR-23.
- **D-2.** A page `docs/authentication.md`, as `docs/sessions.md` does for
  6602: choosing between OpenID Connect, passwords, the directory and a
  proxy; the first administrator; roles and `st.navigation`; the admin
  panel; links.
- **D-3.** A directory guide: OpenLDAP and Active Directory examples of
  `[blitnoi.ldap]`, the service account's minimal rights, nested groups,
  TLS and authorities, and `blitnoi auth ldap check` as the first thing to
  run.
- **D-4.** Security: what the store holds, how to back it up, `sessionTtl`
  and direct bind, the cookie secret and replicas, what the audit log
  records, and what the gate does not replace (network rules, TLS).
- **D-5.** Moving from Streamlit-Authenticator and from
  streamlit-ldap-authenticator: the import, and what replaces
  `st.session_state["authentication_status"]`, `["username"]` and
  `["roles"]`.
- **D-6.** `docs/compatibility.md` and the README's extension list gain
  their lines, and the [extensions policy](extensions_policy.md) records
  C-6, and `auth`, `users` and `ldap` among the sections of K-1.

---

## 7. Delivery (non-normative)

### 7.1 Server side

- A crate `blitnoi-auth`: Argon2id with the `argon2` crate (MIT or
  Apache-2.0), bcrypt verification with `bcrypt` (MIT), and the directory
  client with `ldap3` 0.12 (MIT or Apache-2.0) and its `tls-rustls-ring`
  feature, which is B4's TLS stack. All three run on the runtime, outside
  the interpreter lock (§9, Q6).
- The gate is one layer before the router of
  `crates/blitnoi-server/src/lib.rs`, which asks the same question
  `user_info_for_connection` answers, from the request's cookies.
- `/_blitnoi/auth/*` are routed as `/auth/*` are (`lib.rs:123`), to a Python
  handler beside `_auth_routes.handle`.
- The recheck of FR-20 is one timer per process, not per session, that
  reads the sign-ins of connected sessions in one query.

### 7.2 Python

- `blitnoi/_auth_local.py`: the store interface, the SQLite and SQLAlchemy
  stores, the policy, the links, throttling and the audit logger.
- `blitnoi/_auth_pages.py`: the three pages, as templates with every value
  escaped, their texts in the catalogs of 1353.
- `blitnoi/ext/auth.py`: `login`, `change_password`, `require`, `has_role`,
  `users`, `admin_panel`, `UserStore`, `User`.
- `_auth.user_info_for_connection` gains the sign-in check and the record's
  name, address and roles; `_user._get_user_info` reports
  `is_logged_in = False` with providers set; `_auth_routes._auth_logout`
  ends the sign-in and skips the provider's logout URL.

### 7.3 Suggested delivery order

1. **Local passwords** (FR-1 to FR-11, FR-25's SQLite, FR-28):
   the store, hashing, the sign-in page, the cookie, `st.user`,
   `st.logout()`, `blitnoi auth user`, the audit log.
2. **Sign-ins, throttling and the gate** (FR-20, FR-21, FR-24): revocation,
   the recheck, `blitnoi.auth.required`.
3. **Roles and management** (FR-12, FR-13, FR-18, FR-19, FR-22, FR-23):
   `require`, `users`, the admin panel, links, the password page, the
   import.
4. **The directory** (FR-14 to FR-17): both modes, groups, refresh,
   `blitnoi auth ldap check`.
5. **Replicas** (FR-25's `"sql"` and `"custom"`, FR-26's metrics, FR-29's
   `AppTest`), and the documentation.

---

## 8. Acceptance criteria

- **AC-1. Inert.** With the defaults, the parity tests and
  `compat/run_e2e.py` give today's results, `/_blitnoi/auth/login` is 404,
  and no file is created.
- **AC-2. A local sign-in.** An account made with `blitnoi auth user add`
  signs in; the script sees `st.user.is_logged_in`, `name`, `email` and
  `roles`; `st.logout()` makes the viewer anonymous, and a copy of the
  cookie taken before no longer identifies anyone.
- **AC-3. The password stays out.** After a sign-in with a marker password,
  the marker appears in no log at `debug` level, in no store, in no
  `st.session_state`, and in no message sent on the WebSocket; the store
  holds an Argon2id PHC string.
- **AC-4. One failure.** An unknown username, a wrong password, a disabled
  account and an entry outside `requiredGroup` give the same page, byte for
  byte but for the form's token, and response times whose distributions
  overlap.
- **AC-5. The gate.** With `required`, an anonymous `GET /` is a 303 to the
  sign-in page, the WebSocket handshake is 401, a media URL copied from a
  signed-in page is 401, and the script has not run. After the sign-in, the
  browser is on the page and the query parameters it asked for.
- **AC-6. `next`.** `next=https://example.org/`, `next=//example.org` and
  `next=/\example.org` all land on the app's main page.
- **AC-7. Cross-site.** A sign-in form posted from another origin is 403,
  and sets no cookie.
- **AC-8. Throttling.** The sixth attempt in a row on one username is 429
  with `Retry-After`, whether or not the username exists, and a fake
  directory records no bind for it. The right password works again once
  the time has passed.
- **AC-9. The directory.** Against an OpenLDAP container and a Samba Active
  Directory container: search-then-bind and direct bind sign in; the entry's
  name, address and mapped roles are in `st.user`; a group outside
  `roleMap` gives nothing; nested groups map with `nestedGroups`.
- **AC-10. The directory, refused.** An empty password, a username of
  `*)(uid=*`, a certificate signed by an unknown authority, and a clear-text
  URL without `allowPlaintext` each fail, the first two without a bind.
- **AC-11. Break-glass.** With the directory stopped, a local administrator
  signs in, and a directory user gets the "unavailable" message.
- **AC-12. Revocation.** Disabling an account closes its connected sessions
  in the same process at once, and on another replica within
  `recheckInterval`; changing a password ends the other sign-ins and keeps
  the current one.
- **AC-13. Roles.** `require("admin")` stops a viewer without the role with
  its message, and sends an anonymous viewer to the sign-in page; a role
  granted while the viewer is connected reaches `st.user` and reruns the
  session within `recheckInterval`.
- **AC-14. Management.** A viewer without an administrator role gets
  `auth-admin-required` from every member of `users`; the last
  administrator cannot be disabled; an invitation works once, and not after
  its time.
- **AC-15. Import.** A Streamlit-Authenticator file with three accounts
  gives three accounts that sign in with their passwords, whose hashes are
  Argon2id after the first sign-in.
- **AC-16. The pages.** They render and submit with JavaScript disabled,
  pass an automated WCAG 2.2 AA check at both themes but for FR-7's two
  exceptions, are filled by a
  password manager, and carry FR-7's headers.
- **AC-17. Replicas.** Two servers on one `"sql"` store and one cookie
  secret: a sign-in on one is an identity on the other, and failures on both
  add up to one throttling count.
- **AC-18. Errors.** Each row of FR-28 gives its message and `error_id`.

---

## 9. Open questions

- **Q1. A page of the server's, or a form of widgets?** Streamlit-
  Authenticator renders `st.text_input`s; migrating apps expect to place
  the form in their own layout. But a widget's value is the script's: the
  password is in `st.session_state`, in the script's reach and in whatever
  it logs; an `HttpOnly` cookie cannot be set from a WebSocket without the
  detour of 5105; and the script has to run for an anonymous visitor, which
  is what the gate exists to prevent.
  - **Recommendation:** the server's page only. It is what makes N4 and N5
    true rather than promised. Revisit if apps ask for the form in a
    sidebar, with a components v2 form that posts to the same endpoint.
- **Q2. `st.login()` with no argument** leading to Blitnoï's page (FR-5): it
  makes scripts portable, and it gives a Streamlit name a meaning Streamlit
  does not give it.
  - **Recommendation:** keep it. The call raises on Streamlit in that
    configuration, the meaning is the one the name has (sign the viewer
    in), and A-5 already says what happens if Streamlit defines it.
- **Q3. `sessionTtl`'s default.** Streamlit's 30 days (P-2's spirit), or the
  8 to 12 hours a company's policy usually asks?
  - **Recommendation:** 30 days, since revocation works here where it does
    not for `st.login`, and D-4 says what to set for a directory without a
    service account. Apply the option to OpenID Connect sign-ins only when
    Streamlit settles #10161, under its name.
- **Q4. A second factor.** TOTP needs a secret per account, an enrolment
  page and recovery codes; WebAuthn needs a script on the page.
  - **Recommendation:** a specification of its own, for TOTP. The sign-in
    flow (FR-8) leaves room for a step between 4 and 5, and the store's
    schema is versioned.
- **Q5. "I forgot my password."** Without e-mail, the viewer asks an
  administrator, who makes a link.
  - **Recommendation:** that, in this specification. Then an option naming
    a callable, `blitnoi.users.resetMailer = "package.module:send"`, that
    receives the account and the link; Blitnoï would show "If the account
    exists, a link was sent" and never send anything itself.
- **Q6. The LDAP client: Rust's `ldap3` or Python's `ldap3`?** Python's is
  the one every Streamlit package uses, is LGPL v3, which an Apache-2.0
  project can depend on but not bundle lightly, and holds the interpreter
  lock while it waits. Rust's shares B4's TLS stack and its certificates'
  handling, and adds a crate to follow at each of its releases.
  - **Recommendation:** Rust's, behind the `auth` extra's Python API, so
    that the choice is not visible. Check first that it passes AC-9 against
    Samba's Active Directory, nested groups included.
- **Q7. Kerberos and single sign-on on a Windows domain.** A browser can
  sign in without a form through SPNEGO.
  - **Recommendation:** a non-goal. A proxy that speaks it and
    `server.trustedUserHeaders` already give that, and the gate does not
    get in their way when it is off.
- **Q8. `sub` for a directory account.** The distinguished name changes when
  a person moves in the tree; `entryUUID` and Active Directory's
  `objectGUID` do not, but are not always readable.
  - **Recommendation:** the distinguished name, since the record is found
    by username and `sub` only has to differ between two people. Add
    `blitnoi.ldap.idAttribute` when a deployment shows a rename that
    matters, for instance to 6602's identity check.
- **Q9. Where the SQLite file lives.** `.blitnoi/` beside the script is
  simple and is inside the app's folder, which deployments often rebuild.
  - **Recommendation:** keep the default for a first run, log the path at
    startup, and have D-4 tell operators to set `blitnoi.users.url` to a
    volume.

---

## 10. Delivery notes

What the delivery of 2026-09-19 settled where this specification left room.

- **The open questions.** Q1: the server's page only. Q2: `st.login()` with
  no argument leads to it, when `blitnoi.auth.providers` is set and `[auth]`
  has no default provider. Q3: 30 days. Q4, Q5, Q7: left out, as
  recommended. Q6: Rust's `ldap3`, in a crate `blitnoi-auth` with `argon2`
  and `bcrypt`; the build has no `native-tls`, OpenSSL or aws-lc. Q8: the
  distinguished name. Q9: `.blitnoi/users.db`, its location logged at
  startup.
- **Modules** (§7.2). `_auth_local.py` is the service; the store is a module
  of its own, `_auth_store.py`, the directory's options and role mapping
  `_auth_directory.py`, and the command line `_auth_cli.py`. The two
  built-in stores share their SQL, written for any database: `SqliteStore`
  runs it through `sqlite3`, `SqlAlchemyStore` through SQLAlchemy, and
  `":memory:"` is `AppTest`'s.
- **What names a sign-in in a session** (FR-4, FR-20). `st.user` has neither
  `sid`, `iat` nor `exp`. The session's identity carries the SHA-256 of
  `sid` under `_sign_in`, which `st.user` leaves out: the recheck reads it,
  and no process keeps a `sid` beyond the request that brought it. 6602's
  identity check compares `provider` and `sub` for such identities, so a
  role granted while a browser was away does not cost it its session.
- **`sessionTtl`** is clamped to 31 days, the age until which Streamlit's
  signed cookies are read, and the cookie's `Max-Age` with it.
- **The gate** (FR-24) is a layer after path security and before the router.
  It does not ask the runner for a request without the identity cookie, and
  remembers what the runner said of a `Cookie` header for 2 seconds, which
  a sign-in, a sign-out and any change made in the process forget at once:
  a page's media cost no store read each. A preflight (`OPTIONS`) passes:
  it carries no cookie, and says nothing of the app. In an `st.App` with
  routes, a middleware of the front applies the gate to the App's own
  routes, and the front gives the server the browser's address, never one
  a request names.
- **Same-origin** (FR-8). FR-7's `Referrer-Policy: no-referrer` makes
  browsers send `Origin: null` with the pages' own forms, which the browser
  tests showed. So `Sec-Fetch-Site`, when present, must be `same-origin`;
  an `Origin` that names an origin must be the page's; and a browser that
  sends `Origin: null` without `Sec-Fetch-Site` is left to the form's token,
  whose `SameSite=Strict` cookie no cross-site request carries. The origin
  the cookie records is then the request's `Host` and scheme.
- **What the gate leaves open** (FR-24) is the endpoints themselves
  (`/_blitnoi/auth/login`, `password` and `reset`, `/auth/login`,
  `/auth/logout`, `/oauth2callback`), not the prefixes `/_blitnoi/auth/` and
  `/auth/`: any other path below `/auth/` is the page's fallback, which
  serves `index.html`, and a page is what the gate answers with 303.
  `publicPaths` are prefixes, as written, and the operator's to choose.
- **A refused visitor** (FR-24) is counted in `blitnoi_auth_gate_refusals`.
  The Rust server has no logger of its own, so there is no `debug` line.
- **A closed session** (FR-20) gets an `AuthRedirect` to the sign-in page,
  then a normal close, and is not parked. Without the gate, its identity
  becomes anonymous and it gets one rerun.
- **`must_change`** (FR-12). An account that must change its password is no
  identity until it has: the gate and `st.user` do not know it, and only the
  password page reads its sign-in. `blitnoi auth user add --must-change` and
  `passwd --must-change` set it.
- **Time and one failure** (FR-8, FR-10). Every attempt costs one hash
  verification, against a fixed hash when there is none to check: an unknown
  username, a disabled account, an account with no password yet, and a
  directory account. A directory attempt adds the directory's time, which
  tells a local account from a directory one; checking local passwords
  against the directory to hide that would send them there.
- **Passwords are hashed after NFKC normalization** (FR-11). An imported
  bcrypt hash was made of the password as typed: it is tried that way too.
- **The common-passwords list** (FR-11) is Blitnoï's own, 3,400 entries of 8
  characters and more, with no source to license. One character repeated,
  and runs of digits, of the alphabet and of the keyboard's first row are
  refused whatever their length.
- **Throttling** (FR-21). Failures in a row are counted over a day; the
  refusal is `lockoutTime × 2^(failures − maxAttempts)`, 15 minutes at most.
  A refused attempt counts for nothing, so nobody extends a refusal. A
  directory that cannot be reached counts against no one.
- **Direct bind** (FR-15). In a distinguished name the username is escaped
  as RFC 4514 says; a user principal name (`{username}@example.org`) takes
  no username with a character that could change it, and such an attempt
  binds as no one. With `userBase` too, the entry is found with
  `userFilter` on the user's connection. A search the directory does not
  let the user make (result codes 32 and 50) gives no group rather than an
  unavailable directory: many directories let people read their own entry
  only.
- **`nestedGroups`** uses the matching rule when `groupFilter` is the
  default, and searches `groupBase`, or `userBase` without one.
- **The audit log** (FR-26). Blitnoï configures no logging; unless the
  operator did, the server gives the logger `blitnoi.auth` a handler on
  standard error, at `info`, with `logger.messageFormat`.
- **`blitnoi_auth_ldap_seconds`** counts whole seconds, as the other
  durations of `/_stcore/metrics` do.
- **The OpenID Connect providers** the page lists (FR-7) are links to
  `/_blitnoi/auth/login?oidc=<name>`, which answers with a redirect to
  `/auth/login`: the provider token `st.login` puts in that URL lasts two
  minutes, less than a page stays open.
- **A cookie whose sign-in ended** (FR-20) is cleared by the sign-in page,
  the next response Blitnoï's Python side writes for such a browser: with the
  gate, where it is sent at once.
- **`blitnoi.ldap.attributes`** (FR-16) maps any key of `st.user` but those
  the sign-in gives (`auth-ldap-attributes` otherwise); keys other than
  `name` and `email` are kept with the account, never in the cookie.
- **Usernames** (FR-2) take no character of Unicode's category C: control
  characters, as written, and format, private-use and unassigned ones too,
  which look like nothing. Spaces around a username are dropped, and the
  normalized form must fit the store's column.
- **`change_password()`** (FR-5) sends an anonymous viewer to the password
  page too, which sends them to sign in first; `auth-not-local` is for an
  identity of the directory or of an OpenID Connect provider.
- **`blitnoi auth ldap check <username>`** (FR-19) asks for the password and
  tries the bind, as written; `--no-bind`, or an empty password, only looks
  the entry up with the service account.
- **AC-10's `*)(uid=*`** leaves no bind with search-then-bind, where the
  escaped filter finds no entry. Direct bind has nothing but a bind to
  check anyone with: it binds as one name, `uid=*)(uid\3d*,…`, escaped as
  RFC 4514 says, which the directory refuses.
- **The pages' texts** (FR-7) are in `docs/i18n/blitnoi-builtins.pot`, in the
  context `blitnoi`; the language is the one `blitnoi.i18n.queryParam`
  carries, on the page's URL or on `next`'s, else the one `Accept-Language`
  matches among the app's catalogs, whether or not `blitnoi.i18n.translateBuiltins` is
  set, since the pages are Blitnoï's own.
- **The import** (FR-19) reads YAML with PyYAML, which
  Streamlit-Authenticator installs and Blitnoï does not require, or JSON.
- **The policy** records C-6 as "Pages of Blitnoï's own", and `auth`, `ldap`
  and `users` among K-1's sections.

**What the acceptance criteria were checked against.**

- AC-1 to AC-8, AC-10 to AC-18: the test suite, on a running server where
  the criterion is about one (`tests/test_auth_*.py`). AC-4's "response
  times whose distributions overlap" is by construction (one hash per
  attempt), not measured. AC-5 and AC-16 also run in Chromium
  (`tests/test_auth_browser.py`), with JavaScript disabled: the pages
  render, submit, load nothing but themselves and the theme's font, and
  bring the viewer back to
  the page and the query parameters they asked for. AC-16's WCAG check is
  of contrasts, labels, `aria-describedby`, `role="alert"` and focus, in the
  tests; no accessibility tool was run, and no password manager was tried.
- **AC-9.** The Rust client was checked against a directory of the tests'
  own (`tests/ldap_server.py`: binds, the filters Blitnoï sends, the
  matching rule for nested groups, TLS, StartTLS), and against **OpenLDAP
  2.4 in a container** (`tests/test_auth_ldap_openldap.py`, skipped without
  Docker and the image): search-then-bind, direct bind, StartTLS, groups by
  search, an unknown authority. **Samba's Active Directory was not run**:
  `sAMAccountName`, user principal names, `userAccountControl` and the
  matching rule are exercised against the tests' directory only. Q6 asked
  for that check before choosing the client; it remains to do before a
  deployment on Active Directory.

---

## Appendix A. Evidence

- streamlit/streamlit, counted on 2026-09-19:
  - #8518, sfc-gh-jcarroll, 2024-04-17, closed 2025-01-08, 206 👍 (245
    reactions), 47 comments, labels `type:enhancement`, `area:server`,
    `area:backend`; its sections "Why OpenID Connect (OIDC)?", "Non-goal:
    Replace the use of reverse proxy in higher security environments" and
    "Other authentication protocols"; comments by sayala-edison 2024-05-24
    (6 👍), sfc-gh-jcarroll 2024-05-24, kaizen63 2024-05-29,
    bartnaaijkens 2024-09-27, jrieke 2025-01-08 ("Closing this because we
    just merged #8786"), arkpope 2025-01-12, jrieke 2025-01-14;
  - PR #8786, kajarenc, "Auth feature", merged 2025-01-08: "arbitrary OIDC
    providers";
  - #10161, #10162 and #10160, jrieke, 2025-01-10, open, 16, 16 and 15 👍;
    #13002, andrejunior201, 2025-11-12, closed 2025-11-14; #12518, closed,
    5 👍, 8 comments; #9224, closed (Streamlit-Authenticator on 1.37);
    #10378 (access token in `st.login`, 165 👍, closed) and #10543 (`[auth]`
    from environment variables, 98 👍, closed), for the appetite for
    authentication features after the launch.
- mkhorasani/Streamlit-Authenticator: 2,086 stars, 289 forks, MIT, pushed
  2026-07-01; version 0.4.2 requires `bcrypt`, `captcha`, `cryptography`,
  `extra-streamlit-components`, `PyJWT`, `PyYAML`, `streamlit>=1.37.0`;
  148,492 downloads in the last month (pypistats). Its README: users in a
  YAML file, `failed_login_attempts` and `logged_in` kept there, identity
  in `st.session_state`, two-factor authentication "phased out".
- NathanChen198/streamlit-ldap-authenticator: 48 stars, pushed 2024-04-30;
  version 0.2.6 requires `ldap3`, `pyjwt`, `streamlit-cookies-controller`,
  `streamlit-rsa-auth-ui`; 3,145 downloads in the last month.
- `ldap3` 2.9.1 on PyPI: "LGPL v3". Crates: `ldap3` 0.12.1, MIT/Apache-2.0,
  features `tls-rustls-ring`, `gssapi`, `ntlm`; `argon2` 0.6.0 and
  `password-hash` 0.6.1, MIT OR Apache-2.0; `bcrypt` 0.19.3, MIT.
- Streamlit 1.64.0, as installed: `streamlit/auth_util.py`
  (`validate_auth_credentials`, the required keys `client_id`,
  `client_secret`, `server_metadata_url`).
- Blitnoï at `94d294a`: `python/blitnoi/_auth.py` (`USER_COOKIE_NAME` line 41,
  `AUTH_COOKIE_MAX_AGE_SECONDS` line 44, `validate_auth_credentials`
  line 429, `user_info_for_connection` line 595);
  `python/blitnoi/_auth_routes.py` (`_get_provider_logout_url` line 541,
  `_auth_logout` line 597, `_ROUTES` line 658); `python/blitnoi/_user.py`
  (`login` line 44, `logout` line 56, `is_logged_in` line 82);
  `crates/blitnoi-server/src/lib.rs` (the routes, lines 123–125);
  `crates/blitnoi-server/src/ws.rs` (`cookie_trusted`, line 105);
  `crates/blitnoi-py/src/runner.rs` (`auth_redirect`, line 502);
  `pyproject.toml` (the `auth` and `sql` extras).
- Standards: RFC 4513 §5.1.2 (unauthenticated bind), RFC 4514 and RFC 4515
  (escaping), NIST SP 800-63B (password policy), the OWASP Password Storage
  Cheat Sheet (Argon2id parameters).

## Appendix B. Glossary

- **Provider:** a way to check who a viewer is: `"password"`, `"ldap"`, or
  one of `st.login`'s OpenID Connect providers.
- **User store:** where Blitnoï keeps accounts, sign-ins, links and
  throttling counters (FR-25).
- **Record:** an account in the store. A directory account has one too,
  without a hash (FR-16).
- **Sign-in:** one successful authentication in one browser, a row the
  cookie's `sid` names, which the server can end (FR-20).
- **Gate:** `blitnoi.auth.required`, the refusal of everything but the
  sign-in pages to a visitor with no identity (FR-24).
- **Search, then bind / direct bind:** the two ways to find a directory
  entry and check its password (FR-15).
- **Link:** an invitation or a reset URL, whose token lets the account's
  owner, once, choose a password (FR-13).
- **Local roles / mapped roles:** those an administrator grants in the
  store, and those `roleMap` derives from directory groups (FR-22).
