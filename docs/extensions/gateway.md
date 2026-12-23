# Behind a gateway

A gateway in front of many apps signs who the viewer is, and a supervisor
starts, drains and replaces their processes
([specification](../specs/gateway_contract.md), [guide](../gateway.md)). Blitnoï
checks the signature with the gateway's public key, and makes that viewer
`st.user`:

```toml
[blitnoi.gateway]
publicKey = "/etc/gateway/public.pem"
issuer = "https://gateway.example"
audience = "sales"
```

```python
import blitnoi as bn

bn.ext.auth.require("analyst")  # roles the gateway signed
bn.write(bn.user.preferred_username, bn.user.provider)  # "alice", "gateway"
if bn.button("Export"):
    bn.ext.audit.record("exported", rows=120)  # with blitnoi.audit.enabled
```

- **The assertion** is a JSON Web Token signed with Ed25519, in
  `X-Blitnoi-Assertion`, on every request: `iss`, `aud` (the app's own),
  `iat` and `exp` at most 300 seconds apart, and `sub`, `preferred_username`,
  `name`, `email`, `roles`, `addr`. A request without one, or with one
  that does not hold, gets `401`, but for the probes, the metrics and the
  control endpoint. `st.context.headers` never has it.
- **`st.user`** is `is_logged_in`, `provider` `"gateway"`, `sub` and the
  other claims; without `sub`, an anonymous viewer. `addr` is
  `st.context.ip_address`. A viewer is their `sub`: new roles keep their
  sessions, their media files and their stored state.
- **`st.login()` and `st.logout()`** send the browser to `loginUrl` and
  `logoutUrl`. The gate of `blitnoi.auth.required` lets a signed viewer in.
- **The control endpoint**, below `/_blitnoi/control/`, with
  `controlToken`: `status`, `drain`, `undrain`, `sessions/{id}`,
  `sessions/identity`, `sessions/end` and `check`, which runs the script
  once for no browser. It exists only with its token, and answers
  whatever the `Host`.
- **The ready file**, with `readyFile`: where the server listens, once it
  does.
- **The audit log**, with `blitnoi.audit.enabled`: `session-start`, `page`,
  `identity`, `session-end` and `control` on the logger `blitnoi.audit`,
  and the app's own events with `bn.ext.audit.record(event, **fields)`,
  which checks its arguments and writes nothing without the option.

| Option | Default | |
|---|---|---|
| `blitnoi.gateway.publicKey` | `""` | PEM text, or the path of a file; several blocks for a rotation |
| `blitnoi.gateway.issuer`, `audience` | `""` | The `iss` and `aud` the assertions carry; required with a key |
| `blitnoi.gateway.header` | `"X-Blitnoi-Assertion"` | The header of the assertion |
| `blitnoi.gateway.required` | `true` with a key | Refuse what has no assertion; `false` for a migration |
| `blitnoi.gateway.loginUrl`, `logoutUrl` | `""` | Where `st.login()` and `st.logout()` send the browser |
| `blitnoi.gateway.controlToken` | `""` | The control endpoint's bearer token. Sensitive |
| `blitnoi.gateway.readyFile` | `""` | Where the server writes its address once it listens |
| `blitnoi.audit.enabled` | `false` | The audit log |

A wrong key, a key without its issuer or audience, `required` without a
key, or an empty token, stops the server at startup.
[`examples/gateway/`](../../examples/gateway/gateway.py) is a gateway of a
few hundred lines in front of one app, which
[`tests/test_gateway_example.py`](../../tests/test_gateway_example.py) runs
end to end.
