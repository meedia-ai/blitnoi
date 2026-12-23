# Security

What Blitnoï does to protect an app and its viewers, what it leaves to the
deployment, and what a security review usually asks: the WebSocket, the
HTTP surface, the frontend and its dependencies, a Content-Security-Policy,
and the risks the app's own code carries. Sign-in has a guide of its own:
[Accounts and sign-in](authentication.md#security); so do
[durable sessions](sessions.md) and the [shared cache](shared-cache.md#security).

Blitnoï serves Streamlit's frontend, built from its sources, over a
[session protocol](session-protocol.md) of its own: what follows holds
unless a section says it differs from Streamlit.

## The WebSocket

The page talks to the server over one WebSocket, `/_blitnoi/session`, which
carries protobuf messages under the `blitnoi.session.v1` subprotocol; a
handshake without it is refused with 400. Streamlit's, `/_stcore/stream`, is
not served: it answers 404.

| Protection | What Blitnoï does | Option |
|---|---|---|
| Cross-site WebSocket hijacking | The `Origin` of the handshake is checked before the upgrade: the page's own origin, the machine's addresses, and the origins allowed pass; another site's page is refused with 403. An origin listed with its scheme allows that scheme, host and port alone, where Streamlit lets in any origin of its host name; one listed without a scheme still allows its host name | `server.enableCORS` (on), `server.corsAllowedOrigins` |
| DNS rebinding | With a list of host names, a request whose `Host` is not in it is refused with 403, the WebSocket's handshake included; `*.example.org` allows the subdomains. The probes (`/_stcore/health`, `/healthz`, `/_stcore/script-health-check`, `/_stcore/metrics`) answer any `Host`, as load balancers and Prometheus ask by the server's address: set `blitnoi.observability.metricsToken` too, or a page that DNS rebinding brought to the server reads the metrics, which the server warns of at startup | `server.allowedHosts` (empty: any) |
| Oversized messages | A WebSocket message larger than the limit ends the connection; with compression, a message is inflated no further than the limit, so a small compressed message cannot expand into a large one. A larger widget value goes apart, over HTTP, and is refused with 413 beyond its own limit | `blitnoi.protocol.pendingCommandBytes` (2 MiB) for a message; the lower of `server.maxWidgetStateSize` (25 MB) and `server.maxMessageSize` (200 MB) for a value |
| Malformed messages | A text frame ends the connection, and so does a message that is not a protobuf, after a protocol error the page can read | — |
| Dead peers | The server pings, and closes a connection that answers none in time | `server.websocketPingInterval` (30 s) |
| Encryption | TLS on the server itself, or, more often, on the proxy in front of it | `server.sslCertFile`, `server.sslKeyFile` |
| Session identifiers | Random (UUID version 4); a browser that names a session it does not own, under sign-in, gets a new one. Resuming a session also takes its ticket, 256 random bits, which the page keeps in its tab's `sessionStorage` | — |
| Authentication | With the gate, the handshake needs an identity, which the auth cookie gives only to a connection that carries the XSRF token, from a page with an origin: any other is refused with 401, rather than run as no one out of reach of the recheck that closes the sessions of ended sign-ins | `blitnoi.auth.required` |

The WebSocket hardening guides security teams cite, such as websocket.org's,
ask for the same: `wss://` in production, a check
of `Origin`, limits on message size, timeouts, and authentication before the
socket carries anything. Put TLS in front, keep `server.enableCORS` on, set
`server.allowedHosts`, and use the [gate](authentication.md) for an app that
is not public.

## The HTTP surface

| Path | What it serves | Protection |
|---|---|---|
| `/`, `/static/…` | The page and the frontend's files | The [response headers](#response-headers) below, as on every path; paths that could leave the app's folders (`..`, absolute paths, `//`, `\\`) get 400 |
| `/_stcore/upload_file/…` | Uploads | An XSRF token (cookie and header, masked each time it is written) on every upload and deletion; the session must be active; only under the file IDs its WebSocket gave the browser, and, for a session of a viewer who signed in, from that viewer alone; the size limit, and the quota of the session and of the process |
| `/media/…` | Images, audio, video the app shows | Files are named by a hash of their content, as on Streamlit, which nobody computes without the file; stored objects and files on disk by a hash keyed with a secret of the process, not by their URL. A page's media URLs carry a proof bound to its session and tab: a file is served only while that session is live, and only to a request with the session's viewer, or with none when the session has none; any other gets 404. `blitnoi.protocol.cachePolicy` sets their `Cache-Control`, `private, no-cache` by default; with `public`, neither the proof nor the viewer is checked. A download whose file a function makes is made only for the session that showed its button. Files are dropped when no session shows them |
| `/component/…` | Custom components' files | Only the files of the components registered in the process, below their own folder |
| `/app/static/…` | The app's `static/` folder | Off unless `server.enableStaticServing`; the same path checks |
| `/_stcore/health`, `/healthz` | Health checks | Open, as monitoring needs |
| `/_stcore/agent/interact`, `/_stcore/agent/mcp`, `/_stcore/agent/openapi.json` | Streamlit's agent API, for programs and AI agents ([compatibility](compatibility.md)) | Off unless `server.enableAgentApi`: the interact and MCP routes answer `not_available`, and the description says so. When on, a caller gets what a browser of the app gets, no more: `server.allowedHosts` applies; a request with an `Origin` outside `server.corsAllowedOrigins` is refused, so a web page cannot drive the app; the body is bounded by `server.maxWidgetStateSize`; a session's handle is an unguessable bearer token tied to the identity that created it (`server.trustedUserHeaders`, or the gateway's assertion), never to a cookie; the gate of `blitnoi.auth.required` applies, and a request that names nobody is refused behind it; `Cookie` and `Authorization` never reach `st.context.headers`; at most `server.agentMaxSessions` sessions, each ended after `server.agentSessionTTL` idle seconds. A proxy that strips identity headers from browsers' requests must strip them from these too |
| `/_stcore/metrics` | Metrics | With `blitnoi.observability.metricsToken`, a bearer token is required |
| `/_blitnoi/…` | Blitnoï's own: the session's WebSocket, its data (`blob/`), cookies, the sign-in pages, the manifest, the preview, the control endpoint | The data is served only to the session that shows it, unless `blitnoi.protocol.cachePolicy` is `public`; a cookie is set only for a request of the page itself, with a token of its session. The sign-in pages, the manifest, the preview and the control endpoint exist only when an option asks for them; the sign-in pages carry their own strict Content-Security-Policy |

Options to review:

- `server.maxUploadSize` (200 MB): the largest upload.
- `blitnoi.uploads.maxSessionSize` (2000 MB), `maxSessionFiles` (10,000)
  and `maxTotalSize` (no limit): what the uploads of a session, and of
  every session, may hold, those under way included. Set `maxTotalSize`
  to what the memory or the disk can spare.
- `server.enableXsrfProtection` (on): keep it on.
- `server.xsrfCookieSameSite`: `Lax` by default. The XSRF cookie is
  `Secure` when the server itself has TLS or `SameSite=None`, as on
  Streamlit: behind a TLS proxy, set `server.sslCertFile` there or rely on
  the proxy to add `Secure`. `server.xsrfCookiePartitioned` (off) adds
  `Partitioned`, and `Secure` with it, for an app a cross-site frame
  embeds in a browser that blocks third-party cookies; it requires
  `SameSite=None`, or the server does not start, as on Streamlit.
  The cookies of signing in, `st.login`'s and
  the sign-in pages', are `Secure` whenever the request came over HTTPS:
  TLS on the server, `X-Forwarded-Proto: https` from the proxy, or an
  `https://` `Origin`. An `st.App` that its ASGI server serves over HTTPS
  tells the server so itself.
- `blitnoi.overload.maxSessions` and `blitnoi.overload.maxWait`: a server
  that cannot keep up turns new sessions away with 503 and `Retry-After`
  instead of slowing every viewer ([overload](specs/overload.md)).
- `blitnoi.auth.maxAttempts`, `lockoutTime` and `maxAttemptsPerAddress`:
  the throttling of the sign-in pages; passwords are hashed with Argon2id.

Sensitive options (store URLs, signing keys, tokens) cannot be passed as
command-line flags, where `ps` would show them: use the environment or
`config.toml`.

## Response headers

Every response the server sends, the page, its files, the endpoints and
the refusals, carries the headers that protect the viewer's browser, where
Streamlit sends none:

| Header | What it does | Option |
|---|---|---|
| `X-Content-Type-Options: nosniff` | The browser takes a file for what its `Content-Type` says, never for a script or a style it guessed | Always |
| `Content-Security-Policy: frame-ancestors 'self'` | Only the app's own origin may show it in a frame: another site cannot lay its page over the app to steer the viewer's clicks (clickjacking) | `blitnoi.security.frameAncestors` (`["self"]`) |
| `X-Frame-Options: SAMEORIGIN` | The same, for browsers that predate CSP; sent for `self` or `none` alone, as it cannot name an origin | The same |
| `Strict-Transport-Security: max-age=…` | The browser comes back over HTTPS only, and no network can bring it to an `http://` copy of the app (SSL stripping) | `blitnoi.security.hstsMaxAge` (0, none), `blitnoi.security.hstsIncludeSubDomains` (off) |

```toml
[blitnoi.security]
# The pages that may show the app in a frame: the app's own, and the
# intranet's portal. "none" for no page, "*" for any, as on Streamlit.
frameAncestors = ["self", "https://portal.example.org"]
# A year of HTTPS, once the app is served over HTTPS for good.
hstsMaxAge = 31536000
```

- **`frameAncestors`** takes the sources of CSP's `frame-ancestors`:
  `self` and `none`, with their quotes or without, origins such as
  `https://portal.example.org` or `https://*.example.org`, and schemes such
  as `https:`. The origins of `client.allowedOrigins`, whose pages talk to
  the app they frame, are added, unless the option says `none`. A value that
  is no source stops the server at startup. An app embedded in another
  site, with `?embed=true` or not, needs that site's origin here.
- **HSTS** is sent only in answer to a request over HTTPS: TLS on the
  server itself, or a proxy that says `X-Forwarded-Proto: https`. A
  browser keeps to HTTPS for `max-age` seconds, for the whole host name,
  and for its subdomains with `hstsIncludeSubDomains`: set it once the app
  is to stay on HTTPS. It is off by default for that reason. A proxy that
  sets HSTS itself can leave it off.
- **A route that sets its own policy keeps it**: the sign-in pages send
  their strict Content-Security-Policy, `frame-ancestors 'none'` included,
  instead of this one, and a header a proxy adds goes with Blitnoï's. Two
  policies both apply: a stricter `frame-ancestors` of the proxy's wins.

## What the page tells

A review that reads the page and its scripts finds what any copy of
Streamlit's frontend shows, which says which framework serves the app but
no secret of it:

- **The licence notices** of Streamlit and of the bundle's libraries, in
  the scripts: their licences (Apache 2.0, MIT) require them to stay.
- **`<meta name="blitnoi-session-build">`**: the digest of the frontend's
  sources, by which the page tells, after a deployment, that its chunks are
  from another build and reloads. It names no version of Blitnoï or of
  Python.
- **The agent API's paths** (`/_stcore/agent/openapi.json`, `interact`,
  `mcp`), as in Streamlit: the description answers on every app, and
  says whether the API is on; it is off unless `server.enableAgentApi`
  ([the HTTP surface](#the-http-surface)).

## The frontend and its dependencies

The page is Streamlit's frontend, built from the source archive of the
pinned release (`frontend/SOURCE`), fetched from GitHub and checked against
its SHA-256 digest, with Blitnoï's patches applied
(`frontend/patches/series`, [policy](specs/extensions_policy.md)). The build
installs the frontend's packages with yarn, `--immutable`, from Streamlit's
lock file as the patches leave it: they add one dependency, `@noble/hashes`
2.0.1, pinned, for the session protocol's hashing, and patch the data
grid's package through yarn. `BUILD.json`, next to the
built frontend, records the digest of the sources, the Node and yarn
versions, and the digest of every file built.

- **A vulnerability in a library of the bundle** (React, an HTTP client, a
  chart library) is Streamlit's to fix, in a release; Blitnoï takes it with
  the next upgrade of its baseline, which re-ports the patches. Most advisories about libraries of a browser
  bundle concern their use on a server, or with input the frontend never
  gives them: check the advisory against how the bundle uses the library
  before treating it as exposed.
- **Python dependencies** are your environment's: pin them, and audit them
  with `pip-audit` or your scanner, as for any Python service.
- **The native extension** is Rust, built from this repository; its own
  dependencies are listed in `Cargo.lock`, and `cargo audit` checks them.

## A Content-Security-Policy

Blitnoï sets no Content-Security-Policy on the app's page but its
`frame-ancestors` ([response headers](#response-headers)), as Streamlit
sets none: the rest of the policy depends on what the app shows. A proxy
can add one, which applies with Blitnoï's. This
policy was tested on Blitnoï with text, Markdown, dataframes, Vega-Lite,
Plotly, deck.gl and Graphviz charts, images, widgets, `st.html` and a
component, in Chromium, with no violation but those listed below:

```text
default-src 'self';
script-src 'self' 'wasm-unsafe-eval' 'sha256-…' 'sha256-…';
style-src 'self' 'unsafe-inline';
img-src 'self' data: blob:;
font-src 'self' data:;
connect-src 'self';
worker-src 'self' blob:;
frame-src 'self';
object-src 'none';
base-uri 'self';
form-action 'self';
frame-ancestors 'self'
```

- **The two hashes** are those of the page's two inline scripts: Streamlit's
  `window.prerenderReady = false`, and Blitnoï's reload of a page whose
  chunks a proxy refused, whose text is constant. They change with the
  baseline; compute them from the page the server serves:

  ```bash
  curl -s http://localhost:8501/ | python -c '
  import base64, hashlib, re, sys
  for script in re.findall(r"<script>(.*?)</script>", sys.stdin.read(), re.S):
      print("sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode())'
  ```

- **`'wasm-unsafe-eval'`** lets the deck.gl and Graphviz charts compile
  their WebAssembly. It allows no `eval` of JavaScript; without it, those
  two charts fail and the rest of the page works.
- **`'unsafe-inline'` for styles** is needed: the frontend styles its
  elements at runtime.
- **Maps** (`st.map`, `st.pydeck_chart`) load their base map from the map
  provider: add its hosts, such as `https://basemaps.cartocdn.com` and
  `https://tiles.basemaps.cartocdn.com`, to `connect-src` and `img-src`, or
  configure a provider of your own.
- **Inline scripts of the app are blocked**, as they should be:
  `st.html(..., unsafe_allow_javascript=True)` and the scripts of
  `components.html` do not run under this policy. Allow them by their hash,
  or leave them out of an app that needs a strict policy.
- **`frame-ancestors`** decides who may embed the app in a frame: `'self'`
  here; `'none'` forbids it, a list of origins allows them.
- **A policy written for Streamlit's paths** may need widening. The
  frontend's scripts are in `static/js/`, as Streamlit's, but the page
  connects to `/_blitnoi/session` and fetches `/_blitnoi/blob/`, and its
  socket and its hashing run in workers from `static/`: allow them in
  `connect-src` and `worker-src`.

## What the app's code risks

Blitnoï runs the script as Streamlit does: with the server's rights. The
risks are the app's, and Streamlit's documentation describes them; the
ones reviews ask about:

- **HTML and Markdown.** `st.html` sanitizes with DOMPurify and ignores
  JavaScript unless `unsafe_allow_javascript=True`; `st.markdown(...,
  unsafe_allow_html=True)` shows HTML as it is. Never pass what a viewer
  typed, or what a database returns, to either without escaping it.
- **Components.** A custom component is code from its package, in an
  iframe of the app's origin: install the components you trust, as any
  dependency.
- **Secrets.** `st.secrets` reads `.streamlit/secrets.toml` and the secret
  directories; keep them out of the repository and out of the image,
  mounted at runtime. A secret printed with `st.write` is shown to the
  viewer.
- **Uploads.** An uploaded file is the viewer's data: check its type and
  size before parsing it, and never use its name as a path.
  `blitnoi.uploads.directory` puts the spooled files where you choose.
- **Shared state between viewers.** `st.cache_resource`,
  `st.cache_data` and `bn.ext.server_state` are shared by every session:
  never key them by something a viewer controls when the value belongs to
  another viewer.
- **Logs.** Uncaught exceptions are shown on the page with their details
  unless `client.showErrorDetails` says otherwise; set it to `"none"` in
  production, where the server's log keeps them.

## A deployment checklist

- TLS in front, with HSTS: on the proxy, or `blitnoi.security.hstsMaxAge`.
- `blitnoi.security.frameAncestors` naming the sites that embed the app, if
  any; left as it is, only the app's own origin may frame it.
- `server.enableCORS` and `server.enableXsrfProtection` on;
  `server.allowedHosts` set to the app's host names.
- `client.showErrorDetails = "none"` and `client.toolbarMode = "viewer"`.
- An app that is not public behind the gate (`blitnoi.auth.required`) or the
  proxy's authentication; `blitnoi.meta.robots = "noindex"` for an internal
  tool that crawlers may reach.
- `blitnoi.observability.metricsToken` when `/_stcore/metrics` is reachable
  from outside.
- `blitnoi.overload.maxSessions` sized for the machine.
- A Content-Security-Policy from the proxy, as above.
- The baseline kept current: each Blitnoï release says which Streamlit
  release its frontend comes from.
