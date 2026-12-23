# Behind a gateway

A guide for whoever writes the program in front of many Blitnoï apps: a
**gateway**, which signs viewers in once and routes `/sales` to one process
and `/stock` to another, and a **supervisor**, which starts each process,
puts idle ones to sleep, and replaces them on a new version. Blitnoï is not
that program. It offers what it needs: an identity the gateway signs, a
control endpoint, an audit log and a ready file. The design is in the
[specification](specs/gateway_contract.md); the options are in
[Extensions](extensions/gateway.md).

Nothing changes until an option is set.

## The pieces

```
Browser ──► gateway: signs in, decides who may open which app
              │  X-Blitnoi-Assertion: <JWT, Ed25519, per app>
              ├─► blitnoi run sales.py   (127.0.0.1:40517, baseUrlPath sales)
              └─► blitnoi run stock.py   (127.0.0.1:40733, baseUrlPath stock)
supervisor ──► /_blitnoi/control/…  (bearer token), ready file, SIGTERM
```

[`examples/gateway/gateway.py`](../examples/gateway/gateway.py) is a short
gateway of both kinds in one file, which the walkthrough below runs; it is
not a product.

## The identity

```toml
# .streamlit/config.toml of the app
[blitnoi.gateway]
publicKey = "/etc/gateway/public.pem"   # or the PEM text itself
issuer = "https://gateway.example"
audience = "sales"                      # this app's, no other app's
loginUrl = "https://gateway.example/login"
logoutUrl = "https://gateway.example/logout"
```

With a key, every request needs the gateway's assertion: a request that
went around the gateway gets `401`, a WebSocket is refused before it is
accepted. The probes (`/_stcore/health`, `/healthz`,
`/_stcore/script-health-check`), `/_stcore/metrics` and the control
endpoint are the exceptions. `required = false` lets requests without the
header through, to the cookie and `server.trustedUserHeaders`, during a
migration; an invalid assertion is refused all the same.

The assertion is a JSON Web Token, signed with `EdDSA` over Ed25519, in
the header `X-Blitnoi-Assertion` (`blitnoi.gateway.header` changes it):

| Claim | |
|---|---|
| `iss`, `aud` | The issuer and the app's audience, as configured. `aud` may be a list that holds it |
| `iat`, `exp` | At most 300 seconds apart; 30 seconds of leeway for clocks |
| `sub` | The viewer's stable identifier; absent for an anonymous viewer |
| `preferred_username`, `name`, `email` | Strings |
| `roles` | A list of roles: 1 to 64 characters among letters, digits, `-`, `_`, `.`, `:` |
| `addr` | The viewer's address, which `st.context.ip_address` shows |

In Python, with PyJWT:

```python
claims = {
    "iss": "https://gateway.example",
    "aud": "sales",
    "iat": now,
    "exp": now + 120,
    "sub": "u-4821",
    "preferred_username": "alice",
    "email": "alice@example.org",
    "roles": ["analyst"],
    "addr": "10.0.4.17",
}
token = jwt.encode(claims, private_key, algorithm="EdDSA")
```

The app sees:

```python
st.user.is_logged_in  # True
st.user.provider  # "gateway"
st.user.sub, st.user.preferred_username, st.user.email, st.user.roles
st.context.ip_address  # "10.0.4.17"
```

`st.context.headers` never has the assertion. `bn.ext.auth.has_role()` and
`bn.ext.auth.require()` work as with the other providers; `st.login()`
sends the browser to `loginUrl?next=<path>`, and `st.logout()` to
`logoutUrl`, since the gateway holds the sign-in.

**What the gateway must do.**

- Sign every request it forwards: the page, the static files, the
  WebSocket, media, uploads. Reusing an assertion until shortly before it
  expires is cheaper for both: the app remembers the ones it verified.
- Sign **one assertion per app**, with that app's audience. An app's code
  can read its own traffic; an assertion it captured then opens nothing
  else.
- **Replace the header a browser sent**, or remove it: a browser cannot
  sign, but it could replay an assertion it caught until it expires.
- Keep the browser's `Host`, or rewrite the WebSocket's `Origin` to the
  app's, as the app compares them; pass the WebSocket's upgrade, as any
  proxy must ([Deploying](deploy.md#what-every-deployment-needs)).
- Keep its clock set.

**Keys.** The app holds the gateway's public key only: an app whose code
is hostile cannot sign anything. To change keys, list both blocks in
`publicKey`, replace the processes (see draining below), then remove the
old one. The app never fetches a key from the network.

## The supervisor

### Starting a process

```bash
blitnoi run sales.py --server.port 0 --server.address 127.0.0.1 \
    --server.baseUrlPath sales --server.headless true
```

```toml
[blitnoi.gateway]
readyFile = "/run/apps/sales.json"
```

```bash
export STREAMLIT_BLITNOI_GATEWAY_CONTROL_TOKEN="$(openssl rand -hex 32)"
```

Once the server listens, it writes the ready file, atomically, with mode
`0600`:

```json
{"contract": 1, "pid": 41237, "address": "127.0.0.1", "port": 40517,
 "baseUrlPath": "sales", "version": "0.31.0", "streamlit_version": "1.69.0",
 "started": "2026-10-06T08:12:03Z"}
```

Remove the file before starting the process, wait for it, then for
`/_stcore/health`. An orderly exit removes it; a killed process leaves it.

### The control endpoint

Below `server.baseUrlPath`, with `Authorization: Bearer <token>`; without
the token option it does not exist (`404`). It answers whatever the
`Host`, as the probes do: the supervisor calls the process by its address.
Do not route it from browsers.

| Route | |
|---|---|
| `GET /_blitnoi/control/status` | The process's state |
| `POST /_blitnoi/control/drain` | Turn new sessions away |
| `POST /_blitnoi/control/undrain` | Take them again |
| `GET /_blitnoi/control/sessions/{id}` | Whether this process has the session: `connected`, `parked` or `evicted`; `404` otherwise |
| `POST /_blitnoi/control/sessions/identity` | `{"assertion": "…"}`: the open sessions of its `sub` get its identity, and one rerun |
| `POST /_blitnoi/control/sessions/end` | `{"sub": "…"}` or `{"all": true}`, and `"url"`: end the sessions, send their browsers there |
| `POST /_blitnoi/control/check` | `{"assertion": "…"}`: run the script once, for no browser, as that viewer; `{"ok": true}`, or `{"ok": false, "error": "…"}` |

```bash
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:40517/sales/_blitnoi/control/status
```

```json
{"contract": 1, "pid": 41237, "version": "0.31.0",
 "started": "2026-10-06T08:12:03Z", "draining": false,
 "sessions": {"connected": 3, "parked": 1, "evicted": 12},
 "runs": {"executing": 1, "waiting": 0}, "tasks": 0,
 "last_activity": "2026-10-06T09:40:51Z", "idle_seconds": 0}
```

- **Sleep.** Put a process to sleep when `connected` is 0 and
  `idle_seconds` is past your delay: `SIGTERM`, then start it again on the
  next request. `idle_seconds` stays 0 while a run or a background task
  executes. `evicted` is there only with a session store; with one, the
  sessions of a sleeping process wait there for their browsers.
- **Replacing a version.** Start the new process; route new browsers to
  it, and keep on the old one those that name a session it has; drain the
  old one; `SIGTERM` it once `connected` is 0, or after a deadline. A
  browser the gateway still sends to a draining process gets `503` and
  `Retry-After: 1`, tries again, and lands on the new one. With a session
  store, the old process writes its sessions there, and their browsers
  resume them in the new one. On Windows, which has no `SIGTERM`, send
  `Ctrl-C` to the process's console, as [service
  managers](deploy.md#windows) do; ending the process any other way skips
  the orderly stop, so drain it first and end it once `connected` is 0.
- **Checking a version before it takes viewers.** Once the new process
  listens, post `check` with an assertion for a viewer who may open the
  app: the script runs once, for no browser, and the answer says whether
  it ended without an exception, and which, `ModuleNotFoundError: No
  module named 'altair'`. A missing package is found there, not by a
  viewer; the process has then imported its libraries and filled its
  caches. `"timeout"` is how long to wait, 60 seconds by default.
  `/_stcore/script-health-check` is not for this: it answers anyone on
  the machine, and runs the script as a viewer who is not signed in.
- **Two processes of one app**, as during a replacement: a session's
  uploads, whose path names the session, and the WebSocket that comes
  back to it go to the process whose `sessions/{id}` answers `connected`
  or `parked`; the files of a page are in the process the page came from,
  which answers `404` for another's.
- **Rights.** When a viewer's roles change, sign their new identity and
  post it to `sessions/identity` on each process of an app they may have
  open: their sessions rerun with the new `st.user`, widget values kept.
  When they may no longer open the app, `sessions/end`: their browsers go
  to `url`, by default the app's root, and come back through the gateway.
  A browser that reconnects always gets the identity the gateway signs at
  that moment.
- **Versions.** `contract` changes only when a field is removed or changes
  meaning; ignore the keys you do not know.

### Metrics

`/_stcore/metrics` adds, with a gateway:

- `blitnoi_gateway_refusals_total{reason}`: requests refused for their
  assertion, by `missing`, `malformed`, `signature`, `issuer`, `audience`,
  `expired` and `not-yet-valid`; each reason is also logged once a minute
  on the logger `blitnoi.gateway`, with the path, never the token;
- `blitnoi_sessions_drained_total`: new sessions turned away while
  draining.

## The audit log

```toml
[blitnoi.audit]
enabled = true
```

writes on the logger `blitnoi.audit`, on standard error:

| `event` | When | Fields |
|---|---|---|
| `session-start` | A session's first run in the process | `user`, `username`, `address`, `page`, `resumed` |
| `page` | A navigation to another page | `user`, `page` |
| `identity` | A session got a new `st.user` | `user`, `username`, `roles` |
| `session-end` | The session leaves the process | `user`, `username`, `reason`, `seconds` |
| `control` | A control route that changed something | `action`, and `sub` or `all` |

With `blitnoi.observability.logFormat = "json"`, a record is a line whose
`audit` key holds the event and its fields, and whose `session_id` names
the session:

```json
{"time":"2026-10-06T09:40:51.204Z","level":"INFO","logger":"blitnoi.audit","message":"session-start","session_id":"d0bf…","audit":{"event":"session-start","user":"u-4821","username":"alice","address":"10.0.4.17","page":"/","resumed":false}}
```

In the text format, the line is `event=session-start user=u-4821 …`; a value
with a space, a quote or a newline is written as a JSON string, so that no
value starts a line of its own. The sign-ins of [accounts](authentication.md)
stay on `blitnoi.auth`: an audit trail is both loggers.

The app adds what only it knows:

```python
bn.ext.audit.record("margins-exported", rows=len(frame), region="north")
```

with the session's `user` and `username`. Without the option, the call
checks its arguments and writes nothing.

## Walkthrough

From the root of the checkout, with `pip install starlette uvicorn httpx
websockets pyjwt cryptography`:

```bash
python examples/gateway/gateway.py keygen keys/
mkdir -p .streamlit
cat > .streamlit/config.toml <<'EOF'
[blitnoi.gateway]
publicKey = "keys/public.pem"
issuer = "https://gateway.example"
audience = "sales"
readyFile = "ready.json"
EOF
export STREAMLIT_BLITNOI_GATEWAY_CONTROL_TOKEN=secret BLITNOI_CONTROL_TOKEN=secret
export GATEWAY_ADMIN_TOKEN=admin
blitnoi run examples/hello.py --server.port 8501 &
python examples/gateway/gateway.py serve --app http://127.0.0.1:8501 \
    --key keys/private.pem --audience sales --port 8000
```

http://localhost:8000 is the app, as `alice`; http://localhost:8501 answers
`401`. Then:

```bash
curl -X POST -H "Authorization: Bearer admin" "localhost:8000/_gateway/roles?roles=admin"
curl -X POST -H "Authorization: Bearer admin" localhost:8000/_gateway/drain
curl -X POST -H "Authorization: Bearer admin" localhost:8000/_gateway/end
```

[`tests/test_gateway_example.py`](../tests/test_gateway_example.py) runs
these steps.

## What Blitnoï does not do

SAML, Kerberos, group lookup; starting, sleeping and waking processes,
building their environments, deploying from Git; quotas of memory or CPU
(cgroups do); rights per app (the gateway refuses before the app sees the
request). Waking is not shortened by importing the app's libraries ahead:
measured, it saves under a tenth of the wait ([specification](specs/gateway_contract.md#6-waking-fast)).
