# Signing in with a directory

A guide to the `"ldap"` sign-in provider: OpenLDAP and Active Directory,
the service account, groups and roles, TLS, and what to run first. The
options are in [Extensions](extensions/accounts-and-sign-in.md), accounts
and the gate in [Accounts and sign-in](authentication.md), and the design
in the [specification](specs/speci_issue_8518.md).

## First, `blitnoi auth ldap check`

A directory that says no says little. Before starting the app:

```bash
$ blitnoi auth --script app.py ldap check
ok    Connected to ldaps://directory.example.org, over TLS.
ok    Bound as the service account cn=blitnoi,ou=services,dc=example,dc=org.

$ blitnoi auth --script app.py ldap check alice --no-bind
ok    Connected to ldaps://directory.example.org, over TLS.
ok    Bound as the service account cn=blitnoi,ou=services,dc=example,dc=org.
ok    (uid=alice) below ou=people,dc=example,dc=org found uid=alice,ou=people,dc=example,dc=org.
ok    Attributes: email = "alice@example.org", name = "Alice Martin".
ok    2 groups.
ok    Group: cn=analysts,ou=groups,dc=example,dc=org
ok    Group: cn=coffee,ou=groups,dc=example,dc=org
ok    Roles, from blitnoi.ldap.roleMap: analyst.
```

With a username, the command first asks for that user's password and tries
the bind, which adds a line such as `ok    Bound as uid=alice,…: the
password is right.`; `--no-bind`, or an empty password, which never reaches
the directory, skips it. The command exits with 1 when a step says `FAIL`,
which names the result code the directory gave.

## OpenLDAP: search, then bind

```toml
[blitnoi.auth]
providers = ["password", "ldap"]

[blitnoi.ldap]
url = ["ldaps://ldap1.example.org", "ldaps://ldap2.example.org"]   # tried in order
bindDn = "cn=blitnoi,ou=services,dc=example,dc=org"
userBase = "ou=people,dc=example,dc=org"
userFilter = "(uid={username})"
groupBase = "ou=groups,dc=example,dc=org"        # memberOf when unset
groupFilter = "(member={dn})"                    # "(memberUid={username})" for posixGroup
attributes = { name = "displayName", email = "mail", department = "departmentNumber" }   # st.user.department
roleMap = { "cn=bi-admins,ou=groups,dc=example,dc=org" = "admin", "cn=analysts,ou=groups,dc=example,dc=org" = "analyst" }
requiredGroup = "cn=dashboards,ou=groups,dc=example,dc=org"
```

```bash
export STREAMLIT_BLITNOI_LDAP_BIND_PASSWORD='…'    # sensitive: never a flag
```

The service account searches `userBase` with `userFilter`; exactly one
entry must match. Blitnoï then binds as that entry with the password, on a
connection of its own, closed afterwards. The password is held for the bind
and dropped: it is never cached, and every sign-in asks the directory.

## Active Directory

```toml
[blitnoi.ldap]
url = "ldaps://dc1.corp.example.org"
bindDn = "CN=svc-blitnoi,OU=Service Accounts,DC=corp,DC=example,DC=org"
userBase = "OU=Staff,DC=corp,DC=example,DC=org"
userFilter = "(sAMAccountName={username})"
groupBase = "DC=corp,DC=example,DC=org"
nestedGroups = true
roleMap = { "CN=BI Admins,OU=Groups,DC=corp,DC=example,DC=org" = "admin" }
```

- An entry whose `userAccountControl` says it is disabled is refused.
- `nestedGroups` follows nested groups with the matching rule
  `1.2.840.113556.1.4.1941`: a member of `BI Analysts`, itself a member of
  `BI Admins`, maps to `admin`. It searches `groupBase`, or `userBase`
  without one.
- Referrals are not followed: point `userBase` at the domain the accounts
  are in, or at the global catalog (`ldaps://…:3269`).
- Group names are compared as distinguished names, case-insensitively, and
  whatever the spaces around their commas.

## Direct bind

Without a service account, Blitnoï binds as a name made from the username,
then reads the entry with that connection:

```toml
[blitnoi.ldap]
url = "ldaps://ldap.example.org"
userDnTemplate = "uid={username},ou=people,dc=example,dc=org"
# Active Directory: a user principal name, and where to find the entry
# userDnTemplate = "{username}@corp.example.org"
# userBase = "OU=Staff,DC=corp,DC=example,DC=org"
# userFilter = "(sAMAccountName={username})"
```

- Attributes and groups are what **the one who signs in** may read. Many
  directories let people read their own entry and not the groups: prefer
  `memberOf`, or give people read access to `groupBase`. `ldap check
  <username>` shows what they get.
- There is no service account to look a signed-in viewer up again with:
  someone who left the directory stays signed in until their sign-in ends.
  Set `blitnoi.auth.sessionTtl` to hours.

Set either `userDnTemplate`, or `bindDn` with `userBase`: not both.

## The service account's rights

Read-only, and as few as these: search below `userBase` and `groupBase`;
read, on user entries, the attributes of `blitnoi.ldap.attributes`, `cn`,
`memberOf` and, for Active Directory, `userAccountControl`; read `member`
on groups. Blitnoï never writes to the directory, and never changes a
password there.

## TLS and authorities

- `ldaps://` is TLS from the start; `ldap://` needs
  `blitnoi.ldap.startTls = true`. A connection in clear is refused unless
  `allowPlaintext` is set, which logs a warning at each start: passwords
  would cross the network as they are typed.
- Certificates are checked against the system's trust store, or against
  `blitnoi.ldap.caFile`, a PEM file of authorities, for a company's own.
  **There is no option to skip the check.** The name in the URL must be one
  the certificate carries.
- `blitnoi.ldap.timeout`, 5 seconds, bounds the connection and each
  operation; a directory that does not answer gives viewers "Signing in is
  unavailable. Try again in a moment.", and does not count against them.

## What the directory decides, and what the app does

| The directory | The app |
|---|---|
| Who exists, their password, their lockout policy | Which groups mean which roles (`roleMap`) |
| Names, addresses and groups, read at each sign-in and every `refreshInterval` | Local roles on top (`users.set_roles`), and disabling an account in the app |
| Whether an entry is disabled, or out of `requiredGroup` | When a sign-in ends (`sessionTtl`, `revoke_sign_ins`) |

- **A group the map does not name gives nothing**: a viewer in four hundred
  groups has the roles the app knows, and a cookie of the same size
  (streamlit/streamlit#12518).
- The first sign-in makes the account, with the provider `"ldap"`; it has no
  password of Blitnoï's, and `reset_link` raises `auth-not-local` for it.
- Throttling stands between guesses and the directory: after
  `blitnoi.auth.maxAttempts` failures, attempts are refused **without
  reaching the directory**, so that nobody locks a colleague's company
  account through the app.
- With both providers, a username that has a local account is never checked
  against the directory, and the other way round. Local accounts keep
  working when the directory is down: that is how an administrator gets in
  to find out why.
- With a service account, a signed-in viewer is looked up again at most
  every `refreshInterval` (1 hour): an entry that is gone, disabled or out
  of `requiredGroup` ends the account's sign-ins, and changed attributes
  and groups reach `st.user`.
